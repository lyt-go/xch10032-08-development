"""污染事件「分段处置结案」领域引擎。

业务背景（污染事件分段处置 + 流域调查补查联动）：

- 一个污染事件的受影响河段被拆成若干「河段分段」（东段 / 西段 / 交界处），
  值班员对每个分段分别消除，每笔消除签发一张「消除凭证 / 处置回执」，
  凭证永久保留签收时刻的原河段范围快照（``scope_snapshot``），后续回写不得改写。
- 流域调查单（含调查员手里的东段整个复查旧单、经办人从事件工作台另一入口
  开办的交界处新一轮调查）提交报告时，从已签发的处置回执推导「尚未覆盖的河段」；
  复核通过后把实际调查覆盖范围回写到事件，触发事件继续办理未结项。
- 同一事件、同一交界结论的补查无论来自旧单还是新单，只合并形成一项
  「当前跟进」（交界待办）。
- 下一笔处置（交界核对）逐份比对结果：真正满足提交 + 复核通过 + 覆盖交界处 +
  结论一致且与跟进直接关联的结果核销待办；其余结果按其来路「转回」旧单或
  「接续」处理。
- 只要还有未消除的 reach 分段（如西段）或未办结的交界跟进，整案不得结案。

状态全部持久化在既有 sqlite 仓库的 JSON 记录里：
事件工作流聚合挂在 ``pollution_event`` 记录的 ``workflow`` 键下，
调查单挂在 ``basin_survey`` 记录的 ``workflow`` 键下，不新增模块表，
保持通用资源路由与 18 模块契约不变。
"""
from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any

from app.store import store

EVENT_MODULE = "pollution_event"
SURVEY_MODULE = "basin_survey"

SCENARIO_TAG = "segmented_junction"
SCENARIO_EVENT_CODE = "POLL-2026-009"
JUNCTION_KEY = "junction"
EAST_KEY = "east"
WEST_KEY = "west"

# 交界跟进的生命周期状态
FU_OPEN = "待核对"
FU_DONE = "已办结"
OPEN_FOLLOW_UP_STATUSES = {FU_OPEN}

# 核对结论
VERDICT_CLOSER = "closer"        # 真能结掉交界待办
VERDICT_RETURNED = "returned"   # 转回原单 / 原卷处理
VERDICT_CONTINUED = "continued"  # 接续处理

CHANNEL_OLD_ORDER = "old_order"            # 调查员持有的东段复查旧单
CHANNEL_WORKBENCH = "workbench_followup"   # 事件工作台另一入口开办的新调查


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _fingerprint(conclusion: str) -> str:
    return "CONCL-" + hashlib.sha1(conclusion.encode("utf-8")).hexdigest()[:10]


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


class WorkflowError(Exception):
    """业务校验失败：消息可直接回执给调用方。"""


class PollutionWorkflowEngine:
    """无状态服务对象；所有方法自行管理 store 事务。"""

    # ------------------------------------------------------------------
    # 读取 / 聚合
    # ------------------------------------------------------------------
    def find_event(self, event_id: int) -> dict[str, Any] | None:
        return store.find(EVENT_MODULE, int(event_id))

    def find_event_by_code(self, code: str) -> dict[str, Any] | None:
        return next(
            (row for row in store.rows(EVENT_MODULE) if row.get("事件编号") == code),
            None,
        )

    def scenario_event(self) -> dict[str, Any] | None:
        return self.find_event_by_code(SCENARIO_EVENT_CODE)

    def workflow_of(self, event: dict[str, Any]) -> dict[str, Any]:
        wf = event.get("workflow")
        if not isinstance(wf, dict):
            wf = {"version": 1, "segments": [], "receipts": [], "follow_ups": [],
                  "logs": [], "survey_coverage": {}, "last_reconciliation": None}
        wf.setdefault("segments", [])
        wf.setdefault("receipts", [])
        wf.setdefault("follow_ups", [])
        wf.setdefault("logs", [])
        wf.setdefault("survey_coverage", {})
        wf.setdefault("last_reconciliation", None)
        return wf

    def linked_surveys(self, event_id: int) -> list[dict[str, Any]]:
        result = []
        for row in store.rows(SURVEY_MODULE):
            wf = row.get("workflow") or {}
            if wf.get("event_id") == event_id:
                result.append(row)
        return sorted(result, key=lambda r: int(r.get("id", 0)))

    def snapshot(self, event_id: int) -> dict[str, Any]:
        event = self.find_event(event_id)
        if event is None:
            raise WorkflowError(f"污染事件 {event_id} 不存在")
        wf = self.workflow_of(event)
        surveys = self.linked_surveys(event_id)
        summary = self.case_gate(wf)
        return {
            "ok": True,
            "event": {k: event.get(k) for k in (
                "id", "事件编号", "发生河段", "污染物", "污染范围", "处置措施",
                "记录人", "发生日期", "备注说明", "status", "pending", "abnormal")},
            "event_status": event.get("status"),
            "segments": wf["segments"],
            "receipts": wf["receipts"],
            "follow_ups": wf["follow_ups"],
            "logs": wf["logs"],
            "survey_coverage": wf["survey_coverage"],
            "last_reconciliation": wf["last_reconciliation"],
            "last_submission_worklist": wf.get("last_submission_worklist"),
            "surveys": [
                {
                    "id": s.get("id"),
                    "status": s.get("status"),
                    "调查流域": s.get("调查流域"),
                    "调查内容": s.get("调查内容"),
                    "调查人": s.get("调查人"),
                    "调查日期": s.get("调查日期"),
                    "workflow": s.get("workflow"),
                }
                for s in surveys
            ],
            "case_gate": summary,
        }

    def case_gate(self, wf: dict[str, Any]) -> dict[str, Any]:
        """整案结案闸门：未消除 reach 分段 + 未办结交界跟进都是阻塞项。"""
        open_reaches = [
            {"id": seg.get("id"), "key": seg.get("key"), "name": seg.get("segment_name") or seg.get("name"),
             "status": seg.get("status")}
            for seg in wf["segments"]
            if seg.get("kind", "reach") == "reach" and seg.get("status") != "已解除"
        ]
        open_follow_ups = [
            {"id": fu.get("id"), "segment": fu.get("segment_name"),
             "conclusion_key": fu.get("conclusion_key"), "status": fu.get("status")}
            for fu in wf["follow_ups"]
            if fu.get("status") in OPEN_FOLLOW_UP_STATUSES
        ]
        blockers: list[str] = []
        if open_reaches:
            names = "、".join(str(item["name"]) for item in open_reaches)
            blockers.append(f"受影响河段尚未全部消除：{names}")
        if open_follow_ups:
            names = "、".join(str(item["segment"]) for item in open_follow_ups)
            blockers.append(f"交界处当前跟进尚未办结：{names}")
        return {
            "can_close": not blockers,
            "blockers": blockers,
            "open_reaches": open_reaches,
            "open_follow_ups": open_follow_ups,
            "eliminated_count": sum(1 for s in wf["segments"]
                                    if s.get("kind", "reach") == "reach" and s.get("status") == "已解除"),
            "reach_count": sum(1 for s in wf["segments"] if s.get("kind", "reach") == "reach"),
        }

    # ------------------------------------------------------------------
    # 基础变更工具
    # ------------------------------------------------------------------
    @staticmethod
    def _next_id(rows: list[dict[str, Any]]) -> int:
        return max((int(r.get("id", 0)) for r in rows), default=0) + 1

    def _append_log(self, wf: dict[str, Any], action: str, detail: str,
                    *, actor: str = "", role: str = "", target: str = "",
                    ts: str | None = None) -> dict[str, Any]:
        entry = {
            "id": self._next_id(wf["logs"]),
            "ts": ts or now_text(),
            "actor": actor or "系统",
            "role": role,
            "action": action,
            "target": target,
            "detail": detail,
        }
        wf["logs"].append(entry)
        return entry

    def _recompute_event(self, event: dict[str, Any], wf: dict[str, Any]) -> None:
        """根据分段与跟进状态回算事件级状态和列表投影（不直接处理结案动作）。"""
        gate = self.case_gate(wf)
        event["workflow_summary"] = {
            "分段总数": len(wf["segments"]),
            "已解除河段": gate["eliminated_count"],
            "应消除河段": gate["reach_count"],
            "未解除河段": [item["name"] for item in gate["open_reaches"]],
            "当前跟进数": sum(1 for fu in wf["follow_ups"]
                            if fu.get("status") in OPEN_FOLLOW_UP_STATUSES),
            "可整案结案": gate["can_close"],
            "结案阻塞": gate["blockers"],
        }
        if event.get("status") == "已结案":
            event["pending"] = False
            return
        if gate["can_close"] and wf["segments"]:
            event["status"] = "已消除"
        else:
            event["status"] = "处置中"
        event["pending"] = event["status"] != "已结案"

    def _save_event_mutation(self, event_id: int, mutate) -> dict[str, Any]:
        """在单个 pollution_event 事务内载入事件并执行 mutate(event, wf)。"""
        with store.edit(EVENT_MODULE):
            event = store.find(EVENT_MODULE, event_id)
            if event is None:
                raise WorkflowError(f"污染事件 {event_id} 不存在或已归档")
            wf = self.workflow_of(event)
            result = mutate(event, wf)
            self._recompute_event(event, wf)
            return result or event

    # ------------------------------------------------------------------
    # 分段登记 / 推进 / 解除（消除凭证）
    # ------------------------------------------------------------------
    def add_segment(self, event_id: int, values: dict[str, Any]) -> dict[str, Any]:
        def mutate(event: dict[str, Any], wf: dict[str, Any]):
            name = str(values.get("segment_name") or values.get("segment") or values.get("name") or "").strip()
            if not name:
                raise WorkflowError("缺少河段名称（segment_name / segment）")
            key = str(values.get("segment_key") or values.get("key") or "").strip() or f"seg-{self._next_id(wf['segments'])}"
            if any(s.get("key") == key or s.get("segment_name") == name for s in wf["segments"]):
                raise WorkflowError(f"河段「{name}」已存在分段，请勿重复登记")
            segment = {
                "id": self._next_id(wf["segments"]),
                "key": key,
                "segment_name": name,
                "kind": str(values.get("kind") or "reach"),
                "scope": str(values.get("scope") or values.get("scope_text") or name).strip(),
                "scope_keys": _as_list(values.get("scope_keys")) or [key],
                "status": str(values.get("status") or "待处置"),
                "owner_role": str(values.get("owner_role") or "值班员"),
                "eliminated_at": None,
                "receipt_id": None,
                "remark": str(values.get("remark") or ""),
                "created_at": now_text(),
            }
            wf["segments"].append(segment)
            self._append_log(
                wf, "登记河段分段", f"登记受影响河段分段「{name}」，范围：{segment['scope']}",
                actor=str(values.get("operator") or "值班员"), role="值班员",
                target=f"segment:{segment['id']}")
            return segment
        segment = self._save_event_mutation(event_id, mutate)
        return {"ok": True, "message": f"河段分段「{segment['segment_name']}」已登记", "segment": segment}

    def _find_segment(self, wf: dict[str, Any], values: dict[str, Any],
                      segment_id: int | None = None) -> dict[str, Any]:
        seg = None
        if segment_id is not None:
            seg = next((s for s in wf["segments"] if int(s.get("id", -1)) == int(segment_id)), None)
        if seg is None:
            sid = values.get("segment_id")
            if sid is not None:
                seg = next((s for s in wf["segments"] if int(s.get("id", -2)) == int(sid)), None)
        if seg is None:
            key = str(values.get("segment_key") or values.get("segment") or values.get("key") or "").strip()
            if key:
                seg = next((s for s in wf["segments"]
                            if s.get("key") == key or s.get("segment_name") == key), None)
        if seg is None:
            raise WorkflowError("未找到要操作的河段分段（请传 segment_id 或 segment_key）")
        return seg

    def progress_segment(self, event_id: int, values: dict[str, Any],
                         segment_id: int | None = None) -> dict[str, Any]:
        note = str(values.get("remark") or values.get("note") or "持续处置中").strip()

        def mutate(event: dict[str, Any], wf: dict[str, Any]):
            seg = self._find_segment(wf, values, segment_id)
            if seg.get("status") == "已解除":
                raise WorkflowError(f"河段「{seg['segment_name']}」已解除并签发凭证，无需继续处置")
            seg["status"] = "处置中"
            seg.setdefault("progress_log", []).append({"at": now_text(), "note": note,
                                                      "operator": str(values.get("operator") or "值班员")})
            self._append_log(wf, "推进河段处置", f"「{seg['segment_name']}」继续处置：{note}",
                             actor=str(values.get("operator") or "值班员"), role="值班员",
                             target=f"segment:{seg['id']}")
            return seg
        seg = self._save_event_mutation(event_id, mutate)
        return {"ok": True, "message": f"「{seg['segment_name']}」处置已推进，仍在办理", "segment": seg}

    def eliminate_segment(self, event_id: int, values: dict[str, Any],
                          segment_id: int | None = None) -> dict[str, Any]:
        """值班员对单个受影响河段分别消除，签发保留签收范围快照的消除凭证。"""
        def mutate(event: dict[str, Any], wf: dict[str, Any]):
            seg = self._find_segment(wf, values, segment_id)
            ts = str(values.get("signed_at") or values.get("eliminated_at") or now_text()).strip()
            operator = str(values.get("operator") or values.get("signed_by") or "值班员").strip()
            role = str(values.get("actor_role") or "值班员").strip()

            # 幂等：同一分段已有凭证时直接回查原凭证，不重复签发。
            if seg.get("status") == "已解除" and seg.get("receipt_id"):
                receipt = next((r for r in wf["receipts"] if r.get("id") == seg["receipt_id"]), None)
                return {"segment": seg, "receipt": receipt, "already": True}

            receipt_id = self._next_id(wf["receipts"])
            compact = ts.replace("-", "").replace(":", "").replace(" ", "")[:12]
            receipt_no = str(values.get("receipt_no") or
                             f"XZ-{event.get('事件编号', event_id)}-{seg['key']}-{compact}")
            # 关键不变量：凭证范围只取签收时刻分段范围的快照，之后回写不改它。
            scope_snapshot = str(seg.get("scope") or seg.get("segment_name") or "")
            scope_keys_snapshot = list(seg.get("scope_keys") or [seg.get("key")])
            receipt = {
                "id": receipt_id,
                "receipt_no": receipt_no,
                "receipt_type": "消除凭证",
                "document_kinds": ["消除凭证", "处置回执", "分段结案回执"],
                "title": f"{seg['segment_name']}污染河段消除凭证（处置回执 / 结案回执）",
                "event_id": event_id,
                "event_code": event.get("事件编号"),
                "segment_id": seg["id"],
                "segment_key": seg["key"],
                "segment_name": seg["segment_name"],
                "scope_snapshot": scope_snapshot,
                "scope_keys_snapshot": scope_keys_snapshot,
                "signed_at": ts,
                "signed_by_role": role,
                "signed_by": operator,
                "issued_via": str(values.get("action_label") or "分段解除"),
                "status": "已签收",
                "immutable": True,
                "linked_survey_ids": [],
                "remark": str(values.get("remark") or "河段消除，凭证范围按签收时原河段范围保留").strip(),
                "created_at": now_text(),
            }
            wf["receipts"].append(receipt)
            seg["status"] = "已解除"
            seg["eliminated_at"] = ts
            seg["receipt_id"] = receipt_id
            seg["scope_at_sign"] = scope_snapshot
            self._append_log(
                wf, "分段解除",
                f"值班员消除「{seg['segment_name']}」，{ts} 签收消除凭证 {receipt_no}；"
                f"原河段范围快照保留：{scope_snapshot}",
                actor=operator, role=role, target=f"receipt:{receipt_id}", ts=ts)
            return {"segment": seg, "receipt": receipt, "already": False}

        result = self._save_event_mutation(event_id, mutate)
        receipt = result["receipt"]
        if result.get("already"):
            return {"ok": True, "message": f"「{receipt['segment_name']}」解除凭证已存在（{receipt['receipt_no']}），原样可查",
                    "segment": result["segment"], "receipt": receipt, "idempotent": True}
        return {"ok": True,
                "message": f"「{receipt['segment_name']}」已分段解除，签发消除凭证 {receipt['receipt_no']}，"
                           f"签收范围快照已留存",
                "segment": result["segment"], "receipt": receipt}

    def get_receipt(self, event_id: int, receipt_id: int) -> dict[str, Any] | None:
        event = self.find_event(event_id)
        if event is None:
            return None
        wf = self.workflow_of(event)
        return next((r for r in wf["receipts"] if int(r.get("id", -1)) == int(receipt_id)), None)

    # ------------------------------------------------------------------
    # 整案结案闸门
    # ------------------------------------------------------------------
    def close_case(self, event_id: int, values: dict[str, Any] | None = None) -> tuple[dict[str, Any] | None, str]:
        values = values or {}
        event = self.find_event(event_id)
        if event is None:
            return None, f"污染事件 {event_id} 不存在或已归档"
        wf = self.workflow_of(event)
        gate = self.case_gate(wf)
        if not gate["can_close"]:
            return None, "分段处置结案校验未通过：" + "；".join(gate["blockers"]) + "（整案暂不能显示已结案）"

        def mutate(ev: dict[str, Any], w: dict[str, Any]):
            ts = now_text()
            ev["status"] = "已结案"
            ev["pending"] = False
            w["closed_at"] = ts
            w["closed_by"] = str(values.get("operator") or "事件经办人")
            self._append_log(w, "分段处置整案结案",
                             "全部受影响河段已分别消除且交界当前跟进均已办结，整案结案归档",
                             actor=str(values.get("operator") or "事件经办人"), role="事件经办人",
                             target=f"event:{event_id}", ts=ts)
            return ev
        saved = self._save_event_mutation(event_id, mutate)
        return saved, f"污染事件 {event.get('事件编号')} 已按分段处置结果整案结案归档"

    # ------------------------------------------------------------------
    # 流域调查：旧单交界补报
    # ------------------------------------------------------------------
    def _load_survey_for_workflow(self, survey_id: int) -> dict[str, Any]:
        survey = store.find(SURVEY_MODULE, int(survey_id))
        if survey is None:
            raise WorkflowError(f"调查报告/调查单 {survey_id} 不存在")
        wf = survey.get("workflow")
        if not isinstance(wf, dict) or not wf.get("event_id"):
            raise WorkflowError(f"调查单 {survey_id} 未关联污染事件分段流程")
        return survey

    def receipt_uncovered(self, wf: dict[str, Any], coverage_keys: list[str],
                          *, include_covered: bool = False) -> list[dict[str, Any]]:
        """从处置回执推导尚未被调查覆盖的河段（按本次给定覆盖键比对）。

        回执的 ``scope_keys_snapshot`` 是已消除/已结案河段；若覆盖键不含该河段，
        则它就是「尚未覆盖的河段」。
        """
        covered = set(coverage_keys)
        uncovered: list[dict[str, Any]] = []
        for receipt in wf["receipts"]:
            for key in receipt.get("scope_keys_snapshot") or [receipt.get("segment_key")]:
                if key and (include_covered or key not in covered):
                    seg = next((s for s in wf["segments"] if s.get("key") == key), None)
                    uncovered.append({
                        "segment_key": key,
                        "segment_name": (seg or {}).get("segment_name") or receipt.get("segment_name") or key,
                        "receipt_id": receipt.get("id"),
                        "receipt_no": receipt.get("receipt_no"),
                        "scope_snapshot": receipt.get("scope_snapshot"),
                    })
        return uncovered

    def receipt_uncovered_global(
        self,
        wf: dict[str, Any],
        surveys: list[dict[str, Any]],
        *,
        exclude_survey_id: int | None = None,
        extra_coverage: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """跨全部调查单 + 复核回写计算回执河段的覆盖缺口。

        覆盖来源：复核通过后回写的 ``wf.survey_coverage``，以及各调查单已提交
        报告申报的 ``report.coverage_keys``；``extra_coverage`` 用于把本次正在
        提交的报告覆盖并入后计算「提交后剩余缺口」。
        """
        covered: set[str] = set(extra_coverage or ())
        for key, info in (wf.get("survey_coverage") or {}).items():
            sid = int((info or {}).get("survey_id", -1))
            if exclude_survey_id is not None and sid == int(exclude_survey_id):
                continue
            covered.add(str(key))
        for survey in surveys:
            if exclude_survey_id is not None and int(survey.get("id", -1)) == int(exclude_survey_id):
                continue
            sw = survey.get("workflow") or {}
            report = sw.get("report") or {}
            for key in report.get("coverage_keys") or sw.get("coverage_keys") or []:
                covered.add(str(key))
        return self.receipt_uncovered(wf, list(covered))

    def _merge_follow_up(self, wf: dict[str, Any], *, event_id: int,
                         conclusion_key: str, conclusion: str,
                         segment_key: str, source: dict[str, Any]) -> dict[str, Any]:
        """同一事件 + 同一交界结论只保留一项当前跟进，新结果并入来源清单。"""
        fu = next((f for f in wf["follow_ups"]
                   if f.get("segment_key") == segment_key
                   and f.get("conclusion_key") == conclusion_key), None)
        if fu is None:
            segment_name = "交界处" if segment_key == JUNCTION_KEY else segment_key
            fu = {
                "id": self._next_id(wf["follow_ups"]),
                "event_id": event_id,
                "segment_key": segment_key,
                "segment_name": segment_name,
                "conclusion_key": conclusion_key,
                "conclusion": conclusion,
                "status": FU_OPEN,
                "source_results": [],
                "created_at": now_text(),
                "updated_at": now_text(),
                "closed_by_survey_id": None,
                "closed_at": None,
            }
            wf["follow_ups"].append(fu)
        # 同一调查单重复提交只更新其来源记录，不重复计数。
        sources = fu["source_results"]
        existing = next((s for s in sources if s.get("survey_id") == source["survey_id"]), None)
        if existing is None:
            sources.append(source)
        else:
            existing.update({k: v for k, v in source.items() if v not in (None, "")})
        fu["conclusion"] = conclusion or fu.get("conclusion")
        fu["updated_at"] = now_text()
        return fu

    def submit_survey_report(self, survey_id: int, values: dict[str, Any]) -> dict[str, Any]:
        """调查单提交报告；对交界补报同时完成回执未覆盖河段推导与跟进去重合并。"""
        survey = self._load_survey_for_workflow(survey_id)
        swf = survey.setdefault("workflow", {})
        event_id = int(swf["event_id"])
        conclusion = str(values.get("conclusion") or values.get("调查结论") or "").strip()
        segment_key = str(values.get("segment_key") or values.get("target_segment_key")
                          or swf.get("segment_key") or JUNCTION_KEY).strip()
        conclusion_key = str(values.get("conclusion_key") or "").strip() or _fingerprint(conclusion or segment_key)
        coverage_keys = [str(k) for k in (_as_list(values.get("coverage_keys"))
                                         or _as_list(values.get("覆盖河段"))
                                         or swf.get("scope_keys") or [segment_key]) if str(k).strip()]
        submitted_at = str(values.get("submitted_at") or now_text())
        investigator = str(values.get("investigator") or survey.get("调查人") or "调查员")

        # 提交前从结案回执取得「尚未覆盖的河段」（排除本单既有状态，按全局覆盖比对），
        # 并计算本报告并入后的剩余缺口。
        event_before = self.find_event(event_id)
        wf_before = self.workflow_of(event_before) if event_before else {"receipts": [], "segments": []}
        prior_surveys = self.linked_surveys(event_id)
        uncovered_before = self.receipt_uncovered_global(
            wf_before, prior_surveys, exclude_survey_id=survey_id)
        uncovered_after = self.receipt_uncovered_global(
            wf_before, prior_surveys, exclude_survey_id=survey_id,
            extra_coverage=set(coverage_keys))

        # 1) 调查单事务：落报告状态与实际申报覆盖。
        with store.edit(SURVEY_MODULE):
            row = store.find(SURVEY_MODULE, survey_id)
            row["status"] = "已报告"
            row["pending"] = False
            row["abnormal"] = False
            w = row.setdefault("workflow", {})
            w["conclusion_key"] = conclusion_key
            w["conclusion"] = conclusion
            w["segment_key"] = segment_key
            w["coverage_keys"] = coverage_keys
            w["report"] = {
                "submitted_at": submitted_at,
                "investigator": investigator,
                "conclusion": conclusion,
                "conclusion_key": conclusion_key,
                "segment_key": segment_key,
                "coverage_keys": coverage_keys,
                "actual_coverage": str(values.get("actual_coverage") or values.get("实际覆盖") or ""),
                "receipt_uncovered_at_submit": uncovered_before,
                "receipt_remaining_after_submit": uncovered_after,
                "remark": str(values.get("remark") or ""),
            }
            w.setdefault("history", []).append({"at": submitted_at, "action": "提交报告",
                                                 "by": investigator, "detail": conclusion[:120]})

        # 2) 事件事务：关联回执、记录回执推导结果、合并唯一跟进、记日志。
        def mutate(event: dict[str, Any], wf: dict[str, Any]):
            wf["last_submission_worklist"] = {
                "survey_id": survey_id, "order_no": swf.get("order_no"), "at": submitted_at,
                "uncovered_before": uncovered_before, "remaining_uncovered": uncovered_after,
            }
            # 补充结果与现有处置回执保持关联：覆盖键命中哪张回执就挂哪张。
            linked_receipts = []
            for receipt in wf["receipts"]:
                snap_keys = receipt.get("scope_keys_snapshot") or [receipt.get("segment_key")]
                if any(k in coverage_keys for k in snap_keys) or receipt.get("segment_key") in coverage_keys:
                    ids = receipt.setdefault("linked_survey_ids", [])
                    if survey_id not in ids:
                        ids.append(survey_id)
                    linked_receipts.append(receipt["receipt_no"])
            source = {
                "survey_id": survey_id,
                "order_no": swf.get("order_no"),
                "channel": swf.get("channel", CHANNEL_OLD_ORDER),
                "order_kind": swf.get("order_kind"),
                "submitted_at": submitted_at,
                "investigator": investigator,
                "conclusion_key": conclusion_key,
                "conclusion": conclusion,
                "coverage_keys": coverage_keys,
                "verdict": None,
            }
            fu = self._merge_follow_up(
                wf, event_id=event_id, conclusion_key=conclusion_key,
                conclusion=conclusion, segment_key=segment_key, source=source)
            self._append_log(
                wf, "提交调查结果",
                f"调查单 {swf.get('order_no', survey_id)}（{swf.get('channel')}）提交"
                f"「{segment_key}」结果；提交时从结案回执取得尚未覆盖河段："
                f"{('、'.join(u['segment_name'] for u in uncovered_before) or '无')}；"
                f"提交后剩余未覆盖：{('、'.join(u['segment_name'] for u in uncovered_after) or '无')}；"
                f"关联回执：{('、'.join(linked_receipts) or '无')}；"
                f"交界跟进 #{fu['id']} 现有 {len(fu['source_results'])} 份结果",
                actor=investigator, role="调查员", target=f"survey:{survey_id}", ts=submitted_at)
            return {"uncovered": uncovered_before, "remaining": uncovered_after,
                    "follow_up": fu, "linked_receipts": linked_receipts}

        context = self._save_event_mutation(event_id, mutate)
        return {
            "ok": True,
            "message": f"调查单 {survey_id} 报告已提交；提交时从处置回执取得尚未覆盖河段 "
                       f"{len(context['uncovered'])} 个，并合并到交界当前跟进 #{context['follow_up']['id']}",
            "survey_id": survey_id,
            "uncovered_segments": context["uncovered"],
            "remaining_uncovered": context["remaining"],
            "linked_receipts": context["linked_receipts"],
            "follow_up": context["follow_up"],
        }

    # ------------------------------------------------------------------
    # 事件工作台另一入口：开办新的交界处调查（新一轮跟进请求）
    # ------------------------------------------------------------------
    def open_junction_investigation(self, event_id: int, values: dict[str, Any]) -> dict[str, Any]:
        event = self.find_event(event_id)
        if event is None:
            raise WorkflowError(f"污染事件 {event_id} 不存在或已归档")
        conclusion = str(values.get("conclusion") or values.get("conclusion_text")
                         or "交界处污染结论复核（新一轮跟进）").strip()
        conclusion_key = str(values.get("conclusion_key") or "").strip() or _fingerprint(conclusion)
        handler = str(values.get("handler") or values.get("operator") or "事件经办人").strip()
        reason = str(values.get("reason") or values.get("remark") or "事件工作台交界处跟进入口开办新一轮调查").strip()
        ts = now_text()

        # 调查单 id 先按当前仓库分配；调查单写入独立事务。
        new_id = self._next_id(store.rows(SURVEY_MODULE))
        order_no = str(values.get("order_no") or f"NEW-JUNCTION-FOLLOWUP-{new_id:03d}")
        survey = {
            "id": new_id,
            "status": "待调查",
            "pending": True,
            "abnormal": False,
            "调查流域": str(values.get("basin") or "清河流域"),
            "调查内容": f"POLL-{event_id:03d} 交界处新一轮跟进调查（事件工作台第二入口）",
            "地貌特征": str(values.get("landform") or "冲积平原"),
            "植被覆盖": str(values.get("vegetation") or "农田80%"),
            "水土流失": str(values.get("erosion") or "轻度侵蚀"),
            "调查人": str(values.get("investigator") or "待分派调查员"),
            "调查日期": ts[:10],
            "备注说明": reason,
            "workflow": {
                "scenario": SCENARIO_TAG,
                "event_id": event_id,
                "event_code": event.get("事件编号"),
                "order_no": order_no,
                "order_kind": "交界处新一轮跟进调查",
                "channel": CHANNEL_WORKBENCH,
                "segment_key": JUNCTION_KEY,
                "scope": "交界处（东西段交界断面上下游各500米）",
                "scope_keys": [JUNCTION_KEY],
                "follow_up_id": None,  # 事件事务里合并到跟进后回填
                "conclusion_key": conclusion_key,
                "conclusion": conclusion,
                "requester": handler,
                "report": None,
                "review": None,
                "junction_route": None,
                "created_at": ts,
            },
        }
        with store.edit(SURVEY_MODULE):
            store.rows(SURVEY_MODULE).append(survey)

        def mutate(ev: dict[str, Any], w: dict[str, Any]):
            # 在事件事务内按去重键取得/创建唯一交界跟进。
            fu = next((f for f in w["follow_ups"]
                       if f.get("segment_key") == JUNCTION_KEY
                       and f.get("conclusion_key") == conclusion_key), None)
            if fu is None:
                fu = {
                    "id": self._next_id(w["follow_ups"]),
                    "event_id": event_id,
                    "segment_key": JUNCTION_KEY,
                    "segment_name": "交界处",
                    "conclusion_key": conclusion_key,
                    "conclusion": conclusion,
                    "status": FU_OPEN,
                    "source_results": [],
                    "created_at": ts,
                    "updated_at": ts,
                    "closed_by_survey_id": None,
                    "closed_at": None,
                }
                w["follow_ups"].append(fu)
            survey["workflow"]["follow_up_id"] = fu["id"]
            source = {
                "survey_id": new_id,
                "order_no": order_no,
                "channel": CHANNEL_WORKBENCH,
                "order_kind": "交界处新一轮跟进调查",
                "opened_at": ts,
                "requester": handler,
                "investigator": survey["调查人"],
                "conclusion_key": conclusion_key,
                "conclusion": conclusion,
                "coverage_keys": [JUNCTION_KEY],
                "verdict": None,
            }
            if not any(s.get("survey_id") == new_id for s in fu["source_results"]):
                fu["source_results"].append(source)
            fu["updated_at"] = now_text()
            self._append_log(
                w, "开办交界处新调查",
                f"事件经办人 {handler} 从事件工作台另一入口开办新交界处调查 {order_no}（调查单 #{new_id}）；"
                f"与同结论补报合并到唯一交界当前跟进 #{fu['id']}（现有 {len(fu['source_results'])} 份来源）",
                actor=handler, role="事件经办人", target=f"survey:{new_id}", ts=ts)
            return fu

        saved_fu = self._save_event_mutation(event_id, mutate)
        # 回填调查单上的 follow_up_id（调查单事务已提交，单独再写一次）。
        with store.edit(SURVEY_MODULE):
            row = store.find(SURVEY_MODULE, new_id)
            if row is not None:
                row["workflow"]["follow_up_id"] = saved_fu["id"]
        current = self.workflow_of(self.find_event(event_id))
        return {
            "ok": True,
            "message": f"已从事件工作台另一入口开办新交界处调查 {order_no}（调查单 #{new_id}），"
                       f"同结论只形成一项当前跟进 #{saved_fu['id']}",
            "survey_id": new_id,
            "survey": survey,
            "follow_up": saved_fu,
            "follow_up_count": len([f for f in current["follow_ups"]
                                    if f.get("segment_key") == JUNCTION_KEY]),
        }

    # ------------------------------------------------------------------
    # 复核通过：回写实际覆盖范围，触发事件继续处理未结项
    # ------------------------------------------------------------------
    def review_survey(self, survey_id: int, values: dict[str, Any]) -> dict[str, Any]:
        survey = self._load_survey_for_workflow(survey_id)
        swf = survey.setdefault("workflow", {})
        event_id = int(swf["event_id"])
        passed = bool(values.get("passed", True))
        reviewer = str(values.get("reviewer") or values.get("operator") or "复核员").strip()
        ts = now_text()
        coverage_keys = [str(k) for k in (_as_list(values.get("coverage_keys"))
                                          or (swf.get("report") or {}).get("coverage_keys")
                                          or swf.get("coverage_keys") or []) if str(k).strip()]
        remark = str(values.get("remark") or ("复核通过，回写实际调查覆盖范围" if passed else "复核退回补充")).strip()

        with store.edit(SURVEY_MODULE):
            row = store.find(SURVEY_MODULE, survey_id)
            w = row.setdefault("workflow", {})
            w["review"] = {"passed": passed, "reviewer": reviewer, "at": ts, "remark": remark,
                           "coverage_keys": coverage_keys}
            w["coverage_keys"] = coverage_keys
            if passed:
                row["status"] = "已复核"
                row["pending"] = False
                row["abnormal"] = False
            else:
                row["status"] = "需补充"
                row["pending"] = True
                row["abnormal"] = True
            w.setdefault("history", []).append({"at": ts, "action": "复核通过" if passed else "退回补充",
                                                 "by": reviewer, "detail": remark})

        def mutate(event: dict[str, Any], wf: dict[str, Any]):
            writeback = []
            if passed:
                # 回写实际调查覆盖范围（按河段键记录权威调查单），不动凭证快照。
                for key in coverage_keys:
                    wf["survey_coverage"][key] = {
                        "segment_key": key,
                        "survey_id": survey_id,
                        "order_no": swf.get("order_no"),
                        "coverage_keys": coverage_keys,
                        "reviewer": reviewer,
                        "reviewed_at": ts,
                    }
                    seg = next((s for s in wf["segments"] if s.get("key") == key), None)
                    if seg is not None and seg.get("kind") == "boundary" and seg.get("status") in ("核查中", "待核查"):
                        seg["status"] = "已调查"
                    writeback.append(key)
                self._append_log(
                    wf, "复核回写覆盖",
                    f"调查单 {swf.get('order_no', survey_id)} 复核通过（{reviewer}），"
                    f"回写实际调查覆盖范围：{('、'.join(writeback) or '无')}；"
                    f"触发污染事件继续处理未结项（西段等未结河段继续办理）",
                    actor=reviewer, role="复核员", target=f"survey:{survey_id}", ts=ts)
            else:
                self._append_log(wf, "复核退回补充",
                                 f"调查单 {swf.get('order_no', survey_id)} 复核未通过，退回补充：{remark}",
                                 actor=reviewer, role="复核员", target=f"survey:{survey_id}", ts=ts)
            return {"writeback": writeback}

        context = self._save_event_mutation(event_id, mutate)
        return {
            "ok": True,
            "message": ("复核通过，实际覆盖范围已回写并触发事件继续处理未结项"
                        if passed else "复核完成：调查单已退回补充"),
            "survey_id": survey_id,
            "review_passed": passed,
            "writeback_segments": context["writeback"],
            "coverage": self.workflow_of(self.find_event(event_id)).get("survey_coverage"),
        }

    # ------------------------------------------------------------------
    # 下一笔处置：核对交界待办，判定哪份结果真能结掉
    # ------------------------------------------------------------------
    def _assess_result(self, survey: dict[str, Any], fu: dict[str, Any]) -> dict[str, Any]:
        w = survey.get("workflow") or {}
        report = w.get("report") or {}
        review = w.get("review") or {}
        status = str(survey.get("status") or "")
        coverage = report.get("coverage_keys") or w.get("coverage_keys") or []
        target = report.get("segment_key") or w.get("segment_key") or JUNCTION_KEY
        conclusion = report.get("conclusion") or w.get("conclusion") or ""
        ckey = report.get("conclusion_key") or w.get("conclusion_key") or ""
        submitted = bool(report) or status in ("已报告", "已复核")
        reviewed = bool(review.get("passed")) or status == "已复核"
        covers_junction = JUNCTION_KEY in coverage or (target == JUNCTION_KEY and JUNCTION_KEY in coverage)
        key_match = (not fu.get("conclusion_key")) or ckey == fu.get("conclusion_key")
        conclusion_match = bool(conclusion) and (
            not fu.get("conclusion") or conclusion == fu.get("conclusion")
            or ckey == fu.get("conclusion_key"))
        eligible = submitted and reviewed and covers_junction and key_match and conclusion_match
        direct_link = w.get("follow_up_id") == fu.get("id") and w.get("channel") == CHANNEL_WORKBENCH
        scope_exact = list(w.get("scope_keys") or []) == [JUNCTION_KEY]
        return {
            "survey_id": survey.get("id"),
            "order_no": w.get("order_no"),
            "order_kind": w.get("order_kind"),
            "channel": w.get("channel"),
            "held_by": w.get("held_by") or survey.get("调查人"),
            "status": status,
            "submitted": submitted,
            "reviewed": reviewed,
            "coverage_keys": coverage,
            "target_segment_key": target,
            "covers_junction": covers_junction,
            "conclusion_key": ckey,
            "conclusion": conclusion,
            "direct_follow_up_link": bool(direct_link),
            "scope_exact_junction": bool(scope_exact),
            "eligible": eligible,
            "reviewed_at": (review or {}).get("at") or "",
            "submitted_at": (report or {}).get("submitted_at") or "",
        }

    def reconcile_junction(self, event_id: int, values: dict[str, Any]) -> dict[str, Any]:
        event = self.find_event(event_id)
        if event is None:
            raise WorkflowError(f"污染事件 {event_id} 不存在或已归档")
        operator = str(values.get("operator") or values.get("actor") or "值班员").strip()
        target_key = str(values.get("conclusion_key") or "").strip()
        wf = self.workflow_of(event)
        survey_by_id = {int(s["id"]): s for s in self.linked_surveys(event_id)}

        junction_fus = [f for f in wf["follow_ups"] if f.get("segment_key") == JUNCTION_KEY]
        if target_key:
            junction_fus = [f for f in junction_fus if f.get("conclusion_key") == target_key]
        if not junction_fus:
            raise WorkflowError("当前没有可核对的交界处跟进（请先提交交界结果或开办交界调查）")

        at = now_text()
        decisions_all: list[dict[str, Any]] = []
        plan_by_fu: dict[int, dict[str, Any]] = {}
        closed_any = False
        reconciled_fu_ids: list[int] = []

        # 纯计算：逐份结果评估，决定哪份核销、哪份转回/接续。
        for fu in junction_fus:
            assessments = []
            for src in fu.get("source_results", []):
                survey = survey_by_id.get(int(src["survey_id"]))
                if survey is None:
                    continue
                assessments.append(self._assess_result(survey, fu))
            eligible = [a for a in assessments if a["eligible"]]
            winner = None
            if eligible:
                winner = sorted(
                    eligible,
                    key=lambda a: (a["direct_follow_up_link"], a["scope_exact_junction"],
                                   a["reviewed"], a["reviewed_at"] or a["submitted_at"],
                                   int(a["survey_id"])),
                    reverse=True)[0]

            fu_decisions = []
            for a in assessments:
                if winner is not None and a["survey_id"] == winner["survey_id"]:
                    verdict, action, reason = (
                        VERDICT_CLOSER, "结掉交界待办",
                        f"结果 {a['order_no']} 已提交并复核通过，实际覆盖交界处，"
                        f"且与交界当前跟进直接关联，由它核销待办")
                elif not a["submitted"]:
                    verdict, action, reason = (
                        VERDICT_CONTINUED, "接续处理",
                        f"结果 {a['order_no']} 尚未提交报告，调查单继续办理")
                elif not a["reviewed"]:
                    verdict, action, reason = (
                        VERDICT_CONTINUED, "接续处理",
                        f"结果 {a['order_no']} 已提交但复核尚未通过，回写覆盖后再核对，接续处理")
                elif not a["covers_junction"]:
                    verdict, action, reason = (
                        VERDICT_RETURNED, "转回处理",
                        f"结果 {a['order_no']} 的实际覆盖不含交界处，转回其原任务范围核对")
                elif a["channel"] == CHANNEL_OLD_ORDER:
                    verdict, action, reason = (
                        VERDICT_RETURNED, "转回旧单",
                        f"旧单 {a['order_no']} 原领整个东段复查，东段消除凭证已按签收时原河段范围归档；"
                        f"其交界补报结论已并入同一项当前跟进，不重复核销，结果转回东段旧单卷留存/补充")
                else:
                    verdict, action, reason = (
                        VERDICT_CONTINUED, "接续处理",
                        f"结果 {a['order_no']} 与核销结论一致但非本次主结果，作为佐证接续留存")
                decision = {**a, "follow_up_id": int(fu["id"]),
                            "verdict": verdict, "action": action, "reason": reason, "decided_at": at}
                fu_decisions.append(decision)
                decisions_all.append(decision)

            if winner is not None:
                closed_any = True
                reconciled_fu_ids.append(int(fu["id"]))
            plan_by_fu[int(fu["id"])] = {
                "winner_id": winner["survey_id"] if winner else None,
                "decisions": fu_decisions,
            }

        reconciliation = {
            "at": at,
            "operator": operator,
            "conclusion_key": target_key or None,
            "closed": closed_any,
            "reconciled_follow_up_ids": reconciled_fu_ids,
            "decisions": decisions_all,
        }

        # 调查单事务：落每份结果的路由判定。
        route_by_survey = {d["survey_id"]: d for d in decisions_all}
        with store.edit(SURVEY_MODULE):
            for row in store.rows(SURVEY_MODULE):
                w = row.get("workflow") or {}
                d = route_by_survey.get(int(row["id"]))
                if d is None or w.get("event_id") != event_id:
                    continue
                w["junction_route"] = {
                    "verdict": d["verdict"], "action": d["action"], "reason": d["reason"],
                    "follow_up_id": d["follow_up_id"], "decided_at": at,
                }

        # 事件事务：把核对结果写回唯一跟进、工作流快照与日志。
        def mutate(ev: dict[str, Any], w: dict[str, Any]):
            w["last_reconciliation"] = reconciliation
            for fu_saved in w["follow_ups"]:
                plan = plan_by_fu.get(int(fu_saved["id"]))
                if plan is None:
                    continue
                if plan["winner_id"] is not None:
                    fu_saved["status"] = FU_DONE
                    fu_saved["closed_by_survey_id"] = plan["winner_id"]
                    fu_saved["closed_at"] = at
                else:
                    fu_saved["status"] = FU_OPEN
                    fu_saved["closed_by_survey_id"] = None
                for src_saved in fu_saved.get("source_results", []):
                    d = next((d for d in plan["decisions"]
                              if d["survey_id"] == int(src_saved["survey_id"])), None)
                    if d:
                        src_saved["verdict"] = d["verdict"]
                        src_saved["decision_reason"] = d["reason"]
                        src_saved["decided_at"] = at
            if closed_any:
                junction_seg = next((s for s in w["segments"] if s.get("key") == JUNCTION_KEY), None)
                if junction_seg is not None:
                    junction_seg["status"] = "已核对"
            self._append_log(
                w, "核对交界待办",
                "下一笔处置核对交界结果：" + "；".join(f"{d['order_no']}→{d['action']}" for d in decisions_all)
                + (f"；交界待办 #{reconciled_fu_ids} 已核销" if closed_any else "；暂无可核销结果，跟进继续"),
                actor=operator, role="值班员", target="follow_up:junction", ts=at)
            return reconciliation

        self._save_event_mutation(event_id, mutate)

        current_wf = self.workflow_of(self.find_event(event_id))
        return {
            "ok": True,
            "closed": closed_any,
            "message": ("交界待办已由结果 "
                        + "、".join(str(d["survey_id"]) for d in decisions_all if d["verdict"] == VERDICT_CLOSER)
                        + " 核销；其余结果已按核对结论转回或接续处理"
                        if closed_any else "本轮核对尚无满足核销条件的结果，交界跟进继续办理"),
            "reconciliation": reconciliation,
            "follow_ups": [f for f in current_wf["follow_ups"] if f.get("segment_key") == JUNCTION_KEY],
        }

    # ------------------------------------------------------------------
    # 场景引导：把标准叙事基线幂等写入当前数据库（供演示/复验/评测复位）
    # ------------------------------------------------------------------
    def bootstrap_scenario(self, reset: bool = False) -> dict[str, Any]:
        event = self.scenario_event()
        if event is None:
            event_id = self._next_id(store.rows(EVENT_MODULE))
            event = {
                "id": event_id,
                "status": "处置中", "pending": True, "abnormal": True,
                "事件编号": SCENARIO_EVENT_CODE,
                "发生河段": "清河东段—西段交界处",
                "污染物": "交界混合污染带（氨氮+石油类）",
                "污染范围": "清河东段6.2km、西段5.8km及东西交界断面上下各500m",
                "处置措施": "分段围控消除：东段已解除，西段持续处置",
                "记录人": "周监察（事件经办人）",
                "发生日期": "2026-12-06",
                "备注说明": "分段处置结案试点：东段10:00解除并留存消除凭证，西段处置中，"
                            "交界处补查与新一轮跟进合并为一项当前跟进",
            }
            with store.edit(EVENT_MODULE):
                store.rows(EVENT_MODULE).append(event)
            event = self.find_event(int(event["id"]))
        event_id = int(event["id"])

        baseline_wf = self._baseline_workflow(event_id)

        if reset:
            with store.edit(SURVEY_MODULE):
                rows = store.rows(SURVEY_MODULE)
                # 删除场景运行中由「工作台另一入口」开办的新调查单。
                rows[:] = [r for r in rows
                           if not ((r.get("workflow") or {}).get("scenario") == SCENARIO_TAG
                                   and (r.get("workflow") or {}).get("channel") == CHANNEL_WORKBENCH)]
                # 旧单在同一事务内恢复为基线「调查中」，保证复位可重复演练。
                old = next((r for r in rows
                            if int(r.get("id", -1)) == 9
                            or (r.get("workflow") or {}).get("order_no") == "OLD-EAST-REVIEW-20261205-01"),
                           None)
                if old is not None:
                    old["status"] = "调查中"
                    old["pending"] = True
                    old["abnormal"] = False
                    old["workflow"] = self._baseline_old_survey_wf(event_id)

        with store.edit(EVENT_MODULE):
            ev = store.find(EVENT_MODULE, event_id)
            ev["workflow"] = baseline_wf
            ev["status"] = "处置中"
            ev["pending"] = True
            ev["abnormal"] = True
            self._recompute_event(ev, baseline_wf)

        # 确保旧单存在且为基线状态。
        old_survey = next((r for r in store.rows(SURVEY_MODULE)
                           if (r.get("workflow") or {}).get("order_no") == "OLD-EAST-REVIEW-20261205-01"), None)
        if old_survey is None:
            sid = self._next_id(store.rows(SURVEY_MODULE))
            old_survey = {
                "id": sid, "status": "调查中", "pending": True, "abnormal": False,
                "调查流域": "清河流域",
                "调查内容": "POLL-2026-009 清河东段整个东段复查任务（调查员持有旧单）",
                "地貌特征": "冲积平原", "植被覆盖": "农田80%、岸带林20%", "水土流失": "轻度侵蚀",
                "调查人": "陈查（调查员）", "调查日期": "2026-12-05",
                "备注说明": "调查员原领任务为整个东段复查；办完东段解除后持此旧单提交交界处补报",
                "workflow": self._baseline_old_survey_wf(event_id),
            }
            with store.edit(SURVEY_MODULE):
                store.rows(SURVEY_MODULE).append(old_survey)

        return {"ok": True, "message": "标准分段处置场景基线已就绪", "event_id": event_id,
                "old_survey_id": int(old_survey["id"]), "snapshot": self.snapshot(event_id)}

    @staticmethod
    def _baseline_old_survey_wf(event_id: int) -> dict[str, Any]:
        return {
            "scenario": SCENARIO_TAG,
            "event_id": event_id,
            "event_code": SCENARIO_EVENT_CODE,
            "order_no": "OLD-EAST-REVIEW-20261205-01",
            "order_kind": "东段整个东段复查旧单",
            "channel": CHANNEL_OLD_ORDER,
            "segment_key": EAST_KEY,
            "scope": "整个东段（东闸断面至东西交界断面，全长6.2km）",
            "scope_keys": [EAST_KEY],
            "held_by": "陈查（调查员）",
            "conclusion_key": None,
            "conclusion": None,
            "coverage_keys": [EAST_KEY],
            "report": None,
            "review": None,
            "junction_route": None,
            "created_at": "2026-12-05 09:00:00",
        }

    def _baseline_workflow(self, event_id: int) -> dict[str, Any]:
        east_scope = "清河东段：东闸断面至东西交界断面，全长6.2km"
        west_scope = "清河西段：西源断面至东西交界断面，全长5.8km"
        junction_scope = "东西段交界断面上下游各500米"
        return {
            "version": 1,
            "mode": "segmented_disposal_closure",
            "segments": [
                {"id": 1, "key": EAST_KEY, "segment_name": "东段", "kind": "reach",
                 "scope": east_scope, "scope_keys": [EAST_KEY], "status": "已解除",
                 "owner_role": "值班员", "eliminated_at": "2026-12-06 10:00:00",
                 "receipt_id": 1, "scope_at_sign": east_scope,
                 "remark": "10点已经解除", "created_at": "2026-12-06 08:30:00"},
                {"id": 2, "key": WEST_KEY, "segment_name": "西段", "kind": "reach",
                 "scope": west_scope, "scope_keys": [WEST_KEY], "status": "处置中",
                 "owner_role": "值班员", "eliminated_at": None, "receipt_id": None,
                 "remark": "西段仍处置中", "created_at": "2026-12-06 08:30:00",
                 "progress_log": [{"at": "2026-12-06 11:20:00", "note": "投加活性炭并加密监测",
                                   "operator": "刘值（值班员）"}]},
                {"id": 3, "key": JUNCTION_KEY, "segment_name": "交界处", "kind": "boundary",
                 "scope": junction_scope, "scope_keys": [JUNCTION_KEY], "status": "核查中",
                 "owner_role": "流域调查", "eliminated_at": None, "receipt_id": None,
                 "remark": "东西段交界，补报与新一轮跟进同一结论", "created_at": "2026-12-06 08:30:00"},
            ],
            "receipts": [
                {"id": 1, "receipt_no": "XZ-POLL-2026-009-EAST-20261206-1000",
                 "receipt_type": "消除凭证",
                 "document_kinds": ["消除凭证", "处置回执", "分段结案回执"],
                 "title": "东段污染河段消除凭证（处置回执 / 结案回执）",
                 "event_id": event_id, "event_code": SCENARIO_EVENT_CODE,
                 "segment_id": 1, "segment_key": EAST_KEY, "segment_name": "东段",
                 "scope_snapshot": east_scope, "scope_keys_snapshot": [EAST_KEY],
                 "signed_at": "2026-12-06 10:00:00",
                 "signed_by_role": "值班员", "signed_by": "刘值（值班员）",
                 "issued_via": "分段解除", "status": "已签收", "immutable": True,
                 "linked_survey_ids": [9],
                 "remark": "东段10时解除；消除凭证保留签收时的原河段范围",
                 "created_at": "2026-12-06 10:00:00"},
            ],
            "follow_ups": [],
            "logs": [
                {"id": 1, "ts": "2026-12-06 10:00:00", "actor": "刘值（值班员）", "role": "值班员",
                 "action": "分段解除", "target": "receipt:1",
                 "detail": "东段受影响河段10点解除，签收消除凭证 XZ-POLL-2026-009-EAST-20261206-1000；"
                           "原河段范围按签收时刻快照保留，后续回写不改凭证"},
            ],
            "survey_coverage": {},
            "last_reconciliation": None,
            "closed_at": None,
            "closed_by": None,
        }


engine = PollutionWorkflowEngine()
