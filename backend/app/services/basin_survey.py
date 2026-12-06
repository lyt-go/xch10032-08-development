"""流域调查领域服务：基础字段/状态配置来自业务配置；与污染事件分段流程
联动的报告提交、复核回写委托给分段处置工作流引擎。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.pollution_workflow import WorkflowError, engine


class BasinSurveyService(BaseModuleService):
    MODULE = "basin_survey"
    ENTITY = "调查报告"
    OPERATION_TERM = "开始调查"
    ACTION_HOLD = None
    LIST_FIELDS = ["调查流域", "调查内容", "地貌特征", "植被覆盖", "水土流失", "调查人", "调查日期", "备注说明"]
    REQUIRED_FIELDS = ["调查流域", "调查内容", "地貌特征"]
    STATUS_ORDER = ["待调查", "调查中", "已报告", "需补充", "已复核"]
    # 通用状态机（保留演示模块原有流转）；分段联动调查单的提交/复核由引擎给出
    # 符合业务语义的流转：提交报告→已报告，复核通过→已复核并回写覆盖，退回补充→需补充。
    ACTION_RULES = {"开始调查": "调查中", "提交报告": "已报告", "复核通过": "需补充", "退回补充": "待调查"}
    NEGATIVE_ACTIONS = []

    WORKFLOW_SUBMIT_ACTIONS = {"提交报告", "提交交界补报", "交界补报", "补充提交报告"}
    WORKFLOW_REVIEW_PASS_ACTIONS = {"复核通过", "复核确认", "审核通过"}
    WORKFLOW_REVIEW_REJECT_ACTIONS = {"退回补充", "复核退回"}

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

        survey = self.get_entry(entry_id)
        linked = bool(isinstance(survey, dict) and isinstance(survey.get("workflow"), dict)
                      and survey["workflow"].get("event_id"))

        if linked and action in self.WORKFLOW_SUBMIT_ACTIONS:
            try:
                result = engine.submit_survey_report(entry_id, values)
            except WorkflowError as exc:
                return None, str(exc)
            return self.get_entry(entry_id), str(result.get("message") or "调查报告已提交")

        if linked and action in self.WORKFLOW_REVIEW_PASS_ACTIONS:
            values.setdefault("passed", True)
            try:
                result = engine.review_survey(entry_id, values)
            except WorkflowError as exc:
                return None, str(exc)
            return self.get_entry(entry_id), str(result.get("message") or "复核完成")

        if linked and action in self.WORKFLOW_REVIEW_REJECT_ACTIONS:
            values["passed"] = False
            try:
                result = engine.review_survey(entry_id, values)
            except WorkflowError as exc:
                return None, str(exc)
            return self.get_entry(entry_id), str(result.get("message") or "已退回补充")

        # 近义动作名的关键词兜底（仅对分段流程关联调查单生效）。
        if linked:
            submit_like = ("提交" in action or "上交" in action or "上报" in action or "补报" in action)
            report_like = ("报告" in action or "补报" in action or "结果" in action)
            if submit_like and report_like:
                try:
                    result = engine.submit_survey_report(entry_id, values)
                except WorkflowError as exc:
                    return None, str(exc)
                return self.get_entry(entry_id), str(result.get("message") or "调查报告已提交")
            if "复核" in action and ("退回" in action or "补充" in action):
                values["passed"] = False
                try:
                    result = engine.review_survey(entry_id, values)
                except WorkflowError as exc:
                    return None, str(exc)
                return self.get_entry(entry_id), str(result.get("message") or "已退回补充")
            if "复核" in action or "审核通过" in action or "审查通过" in action:
                values.setdefault("passed", True)
                try:
                    result = engine.review_survey(entry_id, values)
                except WorkflowError as exc:
                    return None, str(exc)
                return self.get_entry(entry_id), str(result.get("message") or "复核完成")

        return super().run_action(entry_id, action, values=values, remark=remark)
