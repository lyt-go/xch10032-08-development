"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class ActionPayload(BaseModel):
    # 分段处置等流程需要结构化参数（河段、结论、覆盖范围、操作人等）；
    # 同时允许把参数直接放在请求体顶层，统一并入 values 交给领域服务。
    model_config = ConfigDict(extra="allow")

    action: str
    remark: str | None = None
    values: dict[str, Any] = Field(default_factory=dict)

    def merged_values(self) -> dict[str, Any]:
        merged: dict[str, Any] = dict(self.values or {})
        reserved = {"action", "remark", "values"}
        for key, value in self.model_dump(exclude=reserved).items():
            if value is not None and key not in merged:
                merged[key] = value
        if self.remark and "remark" not in merged:
            merged["remark"] = self.remark
        return merged
