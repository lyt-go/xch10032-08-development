"""污染事件领域服务：基础状态流转来自业务配置；分段处置结案等跨模块流程
委托给 ``app.services.pollution_workflow`` 引擎，路由层不做业务判断。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.pollution_workflow import WorkflowError, engine


# 通用动作名 -> 分段工作流操作（同时保留业务叙事中的近义动作名，便于工作台/脚本调用）。
SEGMENT_ELIMINATE_ACTIONS = {
    "分段解除", "分段消除", "解除河段", "河段解除", "分段结案", "分段处置结案",
}
SEGMENT_PROGRESS_ACTIONS = {"推进河段处置", "分段推进", "推进分段处置", "西段继续处置"}
SEGMENT_ADD_ACTIONS = {"登记河段分段", "新增分段", "登记分段"}
RECONCILE_ACTIONS = {
    "核对交界", "交界核对", "核对交界待办", "交界核销", "处置核对", "核对交界结果",
}
NEW_JUNCTION_ACTIONS = {
    "开办交界调查", "新开交界调查", "新交界处调查", "发起交界跟进", "办理交界跟进请求",
}


class PollutionEventService(BaseModuleService):
    MODULE = "pollution_event"
    ENTITY = "事件档案"
    OPERATION_TERM = "接报登记"
    ACTION_HOLD = None
    LIST_FIELDS = ["事件编号", "发生河段", "污染物", "污染范围", "处置措施", "记录人", "发生日期", "备注说明"]
    REQUIRED_FIELDS = ["事件编号", "发生河段", "污染物"]
    STATUS_ORDER = ["新发生", "处置中", "已控制", "已消除", "已结案"]
    ACTION_RULES = {"接报登记": "处置中", "开展处置": "已控制", "解除警报": "已消除", "结案归档": "已结案"}
    NEGATIVE_ACTIONS = []

    def run_action(
        self,
        entry_id: int,
        action: str,
        values: dict[str, Any] | None = None,
        remark: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        values = dict(values or {})
        if remark and "remark" not in values:
            values["remark"] = remark

        # 分段处置结案相关动作由工作流引擎处理（引擎自行管理事务）。
        try:
            if action in SEGMENT_ELIMINATE_ACTIONS:
                result = engine.eliminate_segment(entry_id, values)
            elif action in SEGMENT_PROGRESS_ACTIONS:
                result = engine.progress_segment(entry_id, values)
            elif action in SEGMENT_ADD_ACTIONS:
                result = engine.add_segment(entry_id, values)
            elif action in RECONCILE_ACTIONS:
                result = engine.reconcile_junction(entry_id, values)
            elif action in NEW_JUNCTION_ACTIONS:
                result = engine.open_junction_investigation(entry_id, values)
            elif action == "结案归档" and self._has_workflow(entry_id):
                # 带分段工作流的事件：整案结案必须通过分段闸门（西段未消除则拒绝）。
                return engine.close_case(entry_id, values)
            else:
                # 动作名的近义/脚本变体：按业务关键词仍分派到分段工作流，
                # 保证不同入口（工作台按钮 / 场景脚本）都能走到同一套规则。
                routed = self._keyword_route(entry_id, action, values)
                if routed is not None:
                    result = routed
                else:
                    # 普通事件与既有状态机动作保持原骨架行为。
                    return super().run_action(entry_id, action, values=values, remark=remark)
        except WorkflowError as exc:
            return None, str(exc)

        event = engine.find_event(entry_id)
        return event, str(result.get("message") or f"事件已执行动作「{action}」")

    @staticmethod
    def _has_workflow(entry_id: int) -> bool:
        event = engine.find_event(entry_id)
        return bool(event and isinstance(event.get("workflow"), dict)
                    and event["workflow"].get("segments"))

    def _keyword_route(
        self, entry_id: int, action: str, values: dict[str, Any]
    ) -> dict[str, Any] | None:
        if not self._has_workflow(entry_id):
            return None
        if ("核对" in action or "核销" in action or "比对" in action) and (
            "交界" in action or "跟进" in action or "结果" in action or "待办" in action):
            return engine.reconcile_junction(entry_id, values)
        if ("解除" in action or "消除" in action or "分段结案" in action) and "登记" not in action:
            return engine.eliminate_segment(entry_id, values)
        if "推进" in action or "继续处置" in action:
            return engine.progress_segment(entry_id, values)
        if ("开办" in action or "新开" in action or "发起" in action or "办理" in action) and (
            "调查" in action or "跟进" in action):
            return engine.open_junction_investigation(entry_id, values)
        if "新增分段" in action or "登记分段" in action:
            return engine.add_segment(entry_id, values)
        return None
