#!/usr/bin/env python3
"""分段处置结案端到端复验脚本（仅用标准库，直接打真实 HTTP 服务）。

用法：
    # 先用全新临时库启动后端：
    WORKBENCH_DB=/tmp/wb-verify.sqlite3 \
        .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8012 &
    python3 scripts/verify_segmented_scenario.py http://127.0.0.1:8012

脚本按任务叙述的顺序复演：
  东段10点已解除（种子凭证，范围快照）→ 西段处置中 → 整案结案被拒 →
  旧单提交交界处补报（从回执取得未覆盖河段、合并唯一跟进）→
  经办人从工作台另一入口开办新交界处调查（同结论去重）→
  复核通过回写覆盖并触发继续 → 下一笔处置核对哪份结果真能核销待办、
  哪份转回/接续 → 东段旧凭据仍可查、西段仍处置 → 西段解除后整案可结案。
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8012"
EVENT_ID = 9
OLD_SURVEY_ID = 9
KEY = "JUNCTION-CONCL-01"
EAST_SCOPE = "清河东段：东闸断面至东西交界断面，全长6.2km"
WEST_SCOPE = "清河西段：西源断面至东西交界断面，全长5.8km"
CONCL_OLD = "交界补报结论：交界断面氨氮与石油类均达标，污染带未越过交界断面，交界处风险可控。"
CONCL_NEW = "交界处新一轮跟进复核：污染带止于交界断面，交界水质达标，结论与旧单补报一致。"

_failures: list[str] = []
_passes = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global _passes
    if condition:
        _passes += 1
        print(f"  PASS  {name}")
    else:
        _failures.append(f"{name} {detail}")
        print(f"  FAIL  {name}  {detail}")


def call(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    url = BASE + path
    data = None
    headers = {"Content-Type": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, {"_raw": raw}


def action(module: str, entry_id: int, act: str, values: dict | None = None) -> dict:
    body: dict = {"action": act}
    if values:
        body["values"] = values
    status, data = call("POST", f"/api/{module}/{entry_id}/actions", body)
    assert status == 200, f"action {act} HTTP {status}: {data}"
    return data


def wf() -> dict:
    status, data = call("GET", f"/api/pollution_event/{EVENT_ID}/workflow")
    assert status == 200, f"workflow GET failed {status}: {data}"
    return data


def main() -> int:
    print(f"== 分段处置结案场景复验 @ {BASE} ==")

    status, health = call("GET", "/api/health")
    check("健康检查", status == 200 and health.get("ok") is True, str(health))

    # ---- 0. 种子基线：东段10点已解除且凭证保留原范围；西段处置中 ----
    snap = wf()
    check("基线事件为 POLL-2026-009", snap["event"]["事件编号"] == "POLL-2026-009", snap["event"].get("事件编号"))
    seg = {s["key"]: s for s in snap["segments"]}
    check("东段已解除", seg["east"]["status"] == "已解除", seg["east"]["status"])
    check("东段解除时间为10:00", str(seg["east"].get("eliminated_at", "")).startswith("2026-12-06 10:00"),
          str(seg["east"].get("eliminated_at")))
    check("西段仍处置中", seg["west"]["status"] == "处置中", seg["west"]["status"])
    check("交界处核查中", seg["junction"]["status"] == "核查中", seg["junction"]["status"])
    receipts = {r["id"]: r for r in snap["receipts"]}
    r1 = receipts.get(1, {})
    check("东段消除凭证存在", r1.get("receipt_no") == "XZ-POLL-2026-009-EAST-20261206-1000", r1.get("receipt_no"))
    check("凭证保留签收时原河段范围快照", r1.get("scope_snapshot") == EAST_SCOPE, r1.get("scope_snapshot"))
    check("凭证范围键快照为 east", r1.get("scope_keys_snapshot") == ["east"], str(r1.get("scope_keys_snapshot")))
    check("凭证标记不可变", r1.get("immutable") is True)
    check("基线无交界跟进", snap["follow_ups"] == [], str(snap["follow_ups"]))
    old = next(s for s in snap["surveys"] if s["id"] == OLD_SURVEY_ID)
    check("调查员持有整个东段复查旧单",
          old["workflow"]["order_no"] == "OLD-EAST-REVIEW-20261205-01"
          and old["workflow"]["channel"] == "old_order"
          and old["workflow"]["scope_keys"] == ["east"]
          and old["status"] == "调查中", str(old["workflow"]))
    gate = snap["case_gate"]
    check("西段未消除时整案不可结案", gate["can_close"] is False
          and any("西段" in b for b in gate["blockers"]), str(gate["blockers"]))

    # ---- 1. 西段继续处置（下一笔处置前的办理） ----
    res = action("pollution_event", EVENT_ID, "推进河段处置",
                 {"segment_key": "west", "note": "投加活性炭并加密监测", "operator": "刘值（值班员）"})
    check("西段推进处置回执 ok", res.get("ok") is True, str(res.get("message")))
    snap = wf()
    check("西段推进后仍处置中", next(s for s in snap["segments"] if s["key"] == "west")["status"] == "处置中")

    # ---- 2. 用调查员已持有的旧单提交交界处补报 ----
    res = action("basin_survey", OLD_SURVEY_ID, "提交报告", {
        "conclusion_key": KEY, "conclusion": CONCL_OLD, "segment_key": "junction",
        "coverage_keys": ["east", "junction"],
        "actual_coverage": "整个东段复查并补测交界处3个断面",
        "investigator": "陈查（调查员）", "submitted_at": "2026-12-06 11:05:00"})
    check("旧单交界补报提交 ok", res.get("ok") is True, str(res.get("message")))
    check("旧单状态→已报告", res["entry"]["status"] == "已报告", res["entry"]["status"])
    snap = wf()
    worklist = snap.get("last_submission_worklist") or {}
    before = worklist.get("uncovered_before", [])
    check("提交报告时从结案回执取得尚未覆盖河段（东段）",
          any(u.get("segment_key") == "east" and u.get("segment_name") == "东段" for u in before),
          json.dumps(before, ensure_ascii=False))
    check("补报结果与东段处置回执保持关联",
          OLD_SURVEY_ID in receipts[1].get("linked_survey_ids", [])
          or OLD_SURVEY_ID in next(r for r in snap["receipts"] if r["id"] == 1).get("linked_survey_ids", []),
          str(next(r for r in snap["receipts"] if r["id"] == 1).get("linked_survey_ids")))
    fus = [f for f in snap["follow_ups"] if f.get("conclusion_key") == KEY]
    check("同结论形成唯一一项当前跟进", len(fus) == 1, f"follow_ups={len(snap['follow_ups'])}")
    fu = fus[0]
    check("跟进初始待核对且仅旧单一来源",
          fu["status"] == "待核对" and [s["survey_id"] for s in fu["source_results"]] == [OLD_SURVEY_ID],
          json.dumps(fu["source_results"], ensure_ascii=False))
    status, s9 = call("GET", f"/api/basin_survey/{OLD_SURVEY_ID}")
    check("旧单报告内留存回执未覆盖清单",
          s9["workflow"]["report"]["receipt_uncovered_at_submit"]
          and s9["workflow"]["report"]["receipt_uncovered_at_submit"][0]["segment_key"] == "east",
          str(s9.get("workflow", {}).get("report"))[:200])

    # 重复提交同一旧单不产生第二项跟进
    res = action("basin_survey", OLD_SURVEY_ID, "提交报告", {
        "conclusion_key": KEY, "conclusion": CONCL_OLD, "segment_key": "junction",
        "coverage_keys": ["east", "junction"], "investigator": "陈查（调查员）"})
    check("旧单重复提交仍 ok（幂等更新）", res.get("ok") is True, str(res.get("message")))
    snap = wf()
    check("重复提交后交界跟进仍只有一项",
          len([f for f in snap["follow_ups"] if f.get("conclusion_key") == KEY]) == 1)
    fu = next(f for f in snap["follow_ups"] if f.get("conclusion_key") == KEY)
    check("同一旧单来源不重复计数",
          len([s for s in fu["source_results"] if s["survey_id"] == OLD_SURVEY_ID]) == 1)

    # ---- 3. 事件经办人从工作台另一入口开办新的交界处调查 ----
    status, created = call("POST", "/api/pollution_event/9/junction/new-investigation", {
        "conclusion_key": KEY, "conclusion": CONCL_NEW,
        "handler": "周监察（事件经办人）", "reason": "事件工作台交界处跟进入口，办理新一轮跟进请求"})
    check("开办新交界处调查 ok", status == 200 and created.get("ok") is True, str(created)[:200])
    new_id = created.get("survey_id")
    check("新调查单 id=10（种子1-9之后）", new_id == 10, str(new_id))
    check("新入口跟进计数仍为1", created.get("follow_up_count") == 1, str(created.get("follow_up_count")))
    snap = wf()
    fu = next(f for f in snap["follow_ups"] if f.get("conclusion_key") == KEY)
    check("唯一跟进合并两份结果（旧单+新单）",
          sorted(s["survey_id"] for s in fu["source_results"]) == [9, 10],
          json.dumps([s["survey_id"] for s in fu["source_results"]]))
    s10 = next(s for s in snap["surveys"] if s["id"] == new_id)
    check("新单为工作台入口、专责交界处 scope 并挂跟进",
          s10["workflow"]["channel"] == "workbench_followup"
          and s10["workflow"]["scope_keys"] == ["junction"]
          and s10["workflow"]["follow_up_id"] == fu["id"]
          and s10["status"] == "待调查", str(s10["workflow"]))

    # ---- 4. 新单开始调查并提交报告 ----
    res = action("basin_survey", new_id, "开始调查")
    check("新单开始调查→调查中", res.get("ok") and res["entry"]["status"] == "调查中", str(res.get("entry", {}).get("status")))
    res = action("basin_survey", new_id, "提交报告", {
        "conclusion_key": KEY, "conclusion": CONCL_NEW, "segment_key": "junction",
        "coverage_keys": ["junction"], "investigator": "林调（调查员）"})
    check("新单交界报告提交 ok", res.get("ok") is True, str(res.get("message")))
    check("新单状态→已报告", res["entry"]["status"] == "已报告", res["entry"]["status"])

    # ---- 5. 复核通过：回写实际覆盖范围，触发事件继续处理未结项 ----
    res = action("basin_survey", OLD_SURVEY_ID, "复核通过",
                 {"reviewer": "赵核（复核员）", "coverage_keys": ["east", "junction"],
                  "remark": "旧单复查+交界补报复核通过"})
    check("旧单复核通过→已复核", res.get("ok") and res["entry"]["status"] == "已复核",
          str(res.get("entry", {}).get("status")))
    snap = wf()
    cov = snap["survey_coverage"]
    check("回写覆盖：east 由旧单9覆盖", cov.get("east", {}).get("survey_id") == 9, json.dumps(cov, ensure_ascii=False))
    check("回写覆盖：junction 暂由旧单9覆盖", cov.get("junction", {}).get("survey_id") == 9, json.dumps(cov, ensure_ascii=False))
    check("回写触发继续处理未结项（日志）",
          any(l["action"] == "复核回写覆盖" and "继续处理未结项" in l["detail"] for l in snap["logs"]),
          str([l["action"] for l in snap["logs"]]))

    res = action("basin_survey", new_id, "复核通过",
                 {"reviewer": "赵核（复核员）", "coverage_keys": ["junction"], "remark": "新交界处调查复核通过"})
    check("新单复核通过→已复核", res.get("ok") and res["entry"]["status"] == "已复核",
          str(res.get("entry", {}).get("status")))
    snap = wf()
    check("交界覆盖最终回写到专责新单10", snap["survey_coverage"]["junction"]["survey_id"] == new_id,
          json.dumps(snap["survey_coverage"], ensure_ascii=False))

    # ---- 6. 西段未消除时整案仍不能结案（在核对前再验一次） ----
    res = action("pollution_event", EVENT_ID, "结案归档")
    check("核对前整案结案被拒", res.get("ok") is False and "西段" in res.get("message", ""), res.get("message", ""))

    # ---- 7. 下一笔处置：核对哪份结果真能结掉交界待办 ----
    res = action("pollution_event", EVENT_ID, "核对交界", {"operator": "刘值（值班员）"})
    check("交界核对动作执行 ok", res.get("ok") is True, str(res.get("message")))
    snap = wf()
    recon = snap["last_reconciliation"]
    check("核对判定存在且已核销", bool(recon and recon.get("closed") is True), json.dumps(recon, ensure_ascii=False)[:300])
    decisions = {d["survey_id"]: d for d in (recon or {}).get("decisions", [])}
    d9, d10 = decisions.get(9, {}), decisions.get(10, {})
    check("新单10结果真能结掉交界待办（closer）",
          d10.get("verdict") == "closer" and d10.get("action") == "结掉交界待办", json.dumps(d10, ensure_ascii=False)[:300])
    check("旧单9结果转回旧单（returned）",
          d9.get("verdict") == "returned" and "转回旧单" in d9.get("action", ""), json.dumps(d9, ensure_ascii=False)[:300])
    fu = next(f for f in snap["follow_ups"] if f.get("conclusion_key") == KEY)
    check("唯一交界待办已办结且由新单10核销",
          fu["status"] == "已办结" and fu["closed_by_survey_id"] == 10, json.dumps({k: fu.get(k) for k in ("status", "closed_by_survey_id")}))
    check("交界处分段状态→已核对", next(s for s in snap["segments"] if s["key"] == "junction")["status"] == "已核对")
    _, s9 = call("GET", f"/api/basin_survey/9")
    _, s10 = call("GET", f"/api/basin_survey/{new_id}")
    check("旧单留存转回路由判定", (s9.get("workflow", {}).get("junction_route") or {}).get("verdict") == "returned")
    check("新单留存核销路由判定", (s10.get("workflow", {}).get("junction_route") or {}).get("verdict") == "closer")

    # ---- 8. 东段旧解除凭据仍可查且范围快照未被回写改写 ----
    status, r1again = call("GET", f"/api/pollution_event/{EVENT_ID}/receipts/1")
    check("东段旧凭据详情可查", status == 200 and r1again["receipt"]["receipt_no"] == "XZ-POLL-2026-009-EAST-20261206-1000")
    check("东段旧凭据范围快照仍为签收原范围",
          r1again["receipt"]["scope_snapshot"] == EAST_SCOPE and r1again["receipt"]["immutable"] is True,
          r1again.get("receipt", {}).get("scope_snapshot"))
    status, receipts_resp = call("GET", f"/api/pollution_event/{EVENT_ID}/receipts")
    check("凭据清单仍含东段旧凭据", status == 200 and any(r["id"] == 1 for r in receipts_resp["items"]))

    # ---- 9. 西段继续处置、整案仍未结案 ----
    snap = wf()
    check("核对后西段仍处置中", next(s for s in snap["segments"] if s["key"] == "west")["status"] == "处置中")
    check("整案仍不可结案（西段阻塞）",
          snap["case_gate"]["can_close"] is False
          and any("西段" in b for b in snap["case_gate"]["blockers"]), str(snap["case_gate"]["blockers"]))
    res = action("pollution_event", EVENT_ID, "结案归档")
    check("再次整案结案仍被拒", res.get("ok") is False, res.get("message", ""))
    status, logs = call("GET", f"/api/pollution_event/{EVENT_ID}/logs")
    check("流转日志可查且含关键环节",
          status == 200 and any("核对交界待办" in l["action"] for l in logs["items"])
          and any("分段解除" in l["action"] for l in logs["items"]),
          str([l["action"] for l in logs.get("items", [])]))

    # ---- 10. 西段分段解除（第二张凭证，快照为西段原范围） ----
    res = action("pollution_event", EVENT_ID, "分段解除",
                 {"segment_key": "west", "operator": "刘值（值班员）", "signed_at": "2026-12-06 15:30:00"})
    check("西段分段解除 ok", res.get("ok") is True, str(res.get("message")))
    snap = wf()
    r2 = next(r for r in snap["receipts"] if r["segment_key"] == "west")
    check("西段凭证范围快照正确", r2["scope_snapshot"] == WEST_SCOPE, r2["scope_snapshot"])
    check("西段分段状态→已解除", next(s for s in snap["segments"] if s["key"] == "west")["status"] == "已解除")
    check("东段凭证快照在新增西段凭证后仍不变",
          next(r for r in snap["receipts"] if r["id"] == 1)["scope_snapshot"] == EAST_SCOPE)
    check("全部 reach 消除且跟进办结后闸门放行", snap["case_gate"]["can_close"] is True,
          str(snap["case_gate"]["blockers"]))

    # 幂等：重复解除西段不重复签发
    res = action("pollution_event", EVENT_ID, "分段解除", {"segment_key": "west"})
    check("西段重复解除幂等", res.get("ok") is True and "已存在" in res.get("message", ""), res.get("message", ""))
    snap = wf()
    check("凭证仍为2张", len(snap["receipts"]) == 2, str(len(snap["receipts"])))

    # ---- 11. 分段处置齐备后整案结案 ----
    res = action("pollution_event", EVENT_ID, "结案归档", {"operator": "周监察（事件经办人）"})
    check("整案结案 ok", res.get("ok") is True, str(res.get("message")))
    check("事件状态→已结案", res["entry"]["status"] == "已结案", res["entry"]["status"])
    snap = wf()
    check("工作流聚合显示已结案", snap["event_status"] == "已结案" and snap["case_gate"]["can_close"] is True)
    check("两张分段消除凭证最终均可查",
          {r["segment_key"] for r in snap["receipts"]} == {"east", "west"})

    print(f"\n== 结果：{_passes} 项通过，{len(_failures)} 项失败 ==")
    if _failures:
        for f in _failures:
            print("  -", f)
        return 1
    print("场景全部断言通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
