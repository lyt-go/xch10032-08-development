"""分段处置结案工作流的领域层回归测试。

可直接运行：
    cd backend && .venv/bin/python tests/test_segmented_workflow.py
若环境安装了 pytest，也可由 pytest 收集（函数名均为 test_*）。

测试使用独立临时 sqlite 库，不触碰 runtime/workbench.sqlite3。
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

# 必须在导入 app.store（其在模块加载时读取 WORKBENCH_DB）之前指定独立数据库。
_TMP_DIR = tempfile.mkdtemp(prefix="wb-segment-test-")
os.environ["WORKBENCH_DB"] = str(Path(_TMP_DIR) / "workbench-test.sqlite3")
os.environ.setdefault("APP_ENV", "test")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.basin_survey import BasinSurveyService  # noqa: E402
from app.services.pollution_event import PollutionEventService  # noqa: E402
from app.services.pollution_workflow import (  # noqa: E402
    JUNCTION_KEY,
    engine,
)

EVENT_ID = 9
OLD_SURVEY_ID = 9
KEY = "JUNCTION-CONCL-TEST"
EAST_SCOPE = "清河东段：东闸断面至东西交界断面，全长6.2km"
WEST_SCOPE = "清河西段：西源断面至东西交界断面，全长5.8km"
CONCLUSION = "交界断面达标，污染带未越过交界断面。"


def _reset() -> None:
    engine.bootstrap_scenario(reset=True)


def _junction_fu(snap: dict, key: str = KEY) -> dict:
    return next(f for f in snap["follow_ups"] if f["segment_key"] == JUNCTION_KEY and f["conclusion_key"] == key)


def test_seed_baseline_matches_narrative() -> None:
    _reset()
    snap = engine.snapshot(EVENT_ID)
    assert snap["event"]["事件编号"] == "POLL-2026-009"
    seg = {s["key"]: s for s in snap["segments"]}
    assert seg["east"]["status"] == "已解除"
    assert str(seg["east"]["eliminated_at"]).startswith("2026-12-06 10:00")
    assert seg["west"]["status"] == "处置中"
    assert seg["junction"]["status"] == "核查中"
    receipt = snap["receipts"][0]
    assert receipt["scope_snapshot"] == EAST_SCOPE
    assert receipt["immutable"] is True
    assert snap["follow_ups"] == []
    old = next(s for s in snap["surveys"] if s["id"] == OLD_SURVEY_ID)
    assert old["workflow"]["channel"] == "old_order"
    assert old["workflow"]["scope_keys"] == ["east"]
    assert snap["case_gate"]["can_close"] is False
    assert any("西段" in b for b in snap["case_gate"]["blockers"])


def test_west_open_blocks_whole_case_close() -> None:
    _reset()
    event, message = engine.close_case(EVENT_ID, {})
    assert event is None and "西段" in message
    # 通用动作入口（{action, values} 契约）同样拒绝且 ok=False。
    entry, msg = PollutionEventService().run_action(EVENT_ID, "结案归档", values={})
    assert entry is None and "西段" in msg
    assert engine.find_event(EVENT_ID)["status"] == "处置中"


def test_dedup_one_current_followup_for_same_junction_conclusion() -> None:
    _reset()
    engine.submit_survey_report(OLD_SURVEY_ID, {
        "conclusion_key": KEY, "conclusion": CONCLUSION, "segment_key": "junction",
        "coverage_keys": ["east", "junction"]})
    created = engine.open_junction_investigation(EVENT_ID, {
        "conclusion_key": KEY, "conclusion": CONCLUSION, "handler": "周监察"})
    assert created["follow_up_count"] == 1
    snap = engine.snapshot(EVENT_ID)
    junction_fus = [f for f in snap["follow_ups"] if f["conclusion_key"] == KEY]
    assert len(junction_fus) == 1
    fu = junction_fus[0]
    assert sorted(s["survey_id"] for s in fu["source_results"]) == [9, created["survey_id"]]
    # 旧单重复提交不产生第二来源/第二跟进。
    engine.submit_survey_report(OLD_SURVEY_ID, {
        "conclusion_key": KEY, "conclusion": CONCLUSION, "segment_key": "junction",
        "coverage_keys": ["east", "junction"]})
    snap = engine.snapshot(EVENT_ID)
    fu = _junction_fu(snap)
    assert len([s for s in fu["source_results"] if s["survey_id"] == 9]) == 1
    assert len([f for f in snap["follow_ups"] if f["conclusion_key"] == KEY]) == 1


def test_submit_derives_uncovered_segments_from_receipts() -> None:
    _reset()
    result = engine.submit_survey_report(OLD_SURVEY_ID, {
        "conclusion_key": KEY, "conclusion": CONCLUSION, "segment_key": "junction",
        "coverage_keys": ["east", "junction"]})
    before = result["uncovered_segments"]
    assert any(u["segment_key"] == "east" and u["segment_name"] == "东段" for u in before)
    snap = engine.snapshot(EVENT_ID)
    assert 9 in next(r for r in snap["receipts"] if r["id"] == 1)["linked_survey_ids"]
    # 调查单报告上也留存了回执缺口。
    survey = BasinSurveyService().get_entry(OLD_SURVEY_ID)
    assert survey["workflow"]["report"]["receipt_uncovered_at_submit"][0]["segment_key"] == "east"


def test_reconcile_before_review_keeps_followup_open_and_continues() -> None:
    _reset()
    engine.submit_survey_report(OLD_SURVEY_ID, {
        "conclusion_key": KEY, "conclusion": CONCLUSION, "segment_key": "junction",
        "coverage_keys": ["east", "junction"]})
    result = engine.reconcile_junction(EVENT_ID, {"operator": "值班员"})
    assert result["closed"] is False
    decision = result["reconciliation"]["decisions"][0]
    assert decision["verdict"] == "continued"
    assert _junction_fu(engine.snapshot(EVENT_ID))["status"] == "待核对"


def test_canonical_double_result_reconciliation_routing() -> None:
    _reset()
    engine.submit_survey_report(OLD_SURVEY_ID, {
        "conclusion_key": KEY, "conclusion": CONCLUSION, "segment_key": "junction",
        "coverage_keys": ["east", "junction"]})
    new_id = engine.open_junction_investigation(EVENT_ID, {
        "conclusion_key": KEY, "conclusion": "新调查复核结论一致", "handler": "周监察"})["survey_id"]
    BasinSurveyService().run_action(new_id, "开始调查")
    engine.submit_survey_report(new_id, {
        "conclusion_key": KEY, "conclusion": "新调查复核结论一致", "segment_key": "junction",
        "coverage_keys": ["junction"]})
    engine.review_survey(OLD_SURVEY_ID, {"reviewer": "复核员", "coverage_keys": ["east", "junction"]})
    engine.review_survey(new_id, {"reviewer": "复核员", "coverage_keys": ["junction"]})
    result = engine.reconcile_junction(EVENT_ID, {"operator": "值班员"})
    assert result["closed"] is True
    decisions = {d["survey_id"]: d for d in result["reconciliation"]["decisions"]}
    assert decisions[new_id]["verdict"] == "closer"
    assert decisions[OLD_SURVEY_ID]["verdict"] == "returned"
    fu = _junction_fu(engine.snapshot(EVENT_ID))
    assert fu["status"] == "已办结" and fu["closed_by_survey_id"] == new_id
    # 回写覆盖以专责交界新单为准。
    snap = engine.snapshot(EVENT_ID)
    assert snap["survey_coverage"]["junction"]["survey_id"] == new_id
    assert BasinSurveyService().get_entry(OLD_SURVEY_ID)["workflow"]["junction_route"]["verdict"] == "returned"


def test_old_order_only_valid_result_can_close() -> None:
    """核对规则是数据驱动的：若旧单是唯一合格结果，它同样能核销待办。"""
    _reset()
    engine.submit_survey_report(OLD_SURVEY_ID, {
        "conclusion_key": KEY, "conclusion": CONCLUSION, "segment_key": "junction",
        "coverage_keys": ["east", "junction"]})
    engine.review_survey(OLD_SURVEY_ID, {"coverage_keys": ["east", "junction"]})
    result = engine.reconcile_junction(EVENT_ID, {})
    assert result["closed"] is True
    assert _junction_fu(engine.snapshot(EVENT_ID))["closed_by_survey_id"] == OLD_SURVEY_ID


def test_receipt_snapshot_immutable_and_full_closure() -> None:
    _reset()
    engine.submit_survey_report(OLD_SURVEY_ID, {
        "conclusion_key": KEY, "conclusion": CONCLUSION, "segment_key": "junction",
        "coverage_keys": ["east", "junction"]})
    new_id = engine.open_junction_investigation(EVENT_ID, {
        "conclusion_key": KEY, "conclusion": CONCLUSION})["survey_id"]
    engine.submit_survey_report(new_id, {
        "conclusion_key": KEY, "conclusion": CONCLUSION, "segment_key": "junction",
        "coverage_keys": ["junction"]})
    engine.review_survey(OLD_SURVEY_ID, {"coverage_keys": ["east", "junction"]})
    engine.review_survey(new_id, {"coverage_keys": ["junction"]})
    engine.reconcile_junction(EVENT_ID, {})

    # 西段解除前结案仍被拒。
    _, msg = engine.close_case(EVENT_ID, {})
    assert "西段" in msg

    # 东段旧凭据范围在所有回写/核对后保持签收快照。
    assert engine.get_receipt(EVENT_ID, 1)["scope_snapshot"] == EAST_SCOPE

    west = engine.eliminate_segment(EVENT_ID, {
        "segment_key": "west", "operator": "刘值", "signed_at": "2026-12-06 15:30:00"})
    assert west["receipt"]["scope_snapshot"] == WEST_SCOPE
    assert engine.get_receipt(EVENT_ID, 1)["scope_snapshot"] == EAST_SCOPE
    # 幂等：重复解除不新增凭证。
    again = engine.eliminate_segment(EVENT_ID, {"segment_key": "west"})
    assert again.get("idempotent") is True
    snap = engine.snapshot(EVENT_ID)
    assert len(snap["receipts"]) == 2

    event, message = engine.close_case(EVENT_ID, {"operator": "经办人"})
    assert event is not None and event["status"] == "已结案"
    assert "整案结案" in message


def test_generic_action_contract_with_values() -> None:
    _reset()
    service = PollutionEventService()
    entry, message = service.run_action(EVENT_ID, "推进河段处置",
                                        values={"segment_key": "west", "note": "继续监测"})
    assert entry is not None and "推进" in message
    entry, message = service.run_action(EVENT_ID, "分段解除",
                                        values={"segment_key": "east"})
    # 东段基线已解除 -> 幂等回查原凭证。
    assert entry is not None and "已存在" in message
    # 调查服务的通用动作带 values 走联动引擎。
    survey_service = BasinSurveyService()
    entry, message = survey_service.run_action(OLD_SURVEY_ID, "提交报告", values={
        "conclusion_key": KEY, "conclusion": CONCLUSION, "segment_key": "junction",
        "coverage_keys": ["east", "junction"]})
    assert entry is not None and entry["status"] == "已报告" and "已提交" in message


def test_legacy_module_actions_unchanged() -> None:
    # 无工作流的旧事件仍走基础状态机。
    entry, message = PollutionEventService().run_action(1, "接报登记")
    assert entry is not None and entry["status"] == "处置中"
    # 未知动作保持原拒绝契约。
    entry, message = PollutionEventService().run_action(1, "不存在的动作")
    assert entry is None and "不属于" in message
    # 无联动的旧调查单走基础规则。
    entry, _ = BasinSurveyService().run_action(5, "开始调查")
    assert entry is not None and entry["status"] == "调查中"


def _run_all() -> int:
    tests = [(name, obj) for name, obj in sorted(globals().items()) if name.startswith("test_") and callable(obj)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS {name}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    print(f"\n{len(tests) - failed}/{len(tests)} engine tests passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(_run_all())
