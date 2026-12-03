"""模型版本领域服务：登记时复用统一版本解析的共用身份核验，其余骨架沿用基类。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.resolution import RESOLUTION_BUCKET, registration_check
from app.store import store


class ModelService(BaseModuleService):
    MODULE = "model"
    ENTITY = "模型版本"
    OPERATION_TERM = "确认模型"
    ACTION_HOLD = None
    LIST_FIELDS = ["版本号", "训练日期", "训练样本数", "准确率", "登记编号", "负责人", "附注"]
    REQUIRED_FIELDS = ["版本号", "训练日期", "训练样本数"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认模型": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        # 登记与身份核验同事务：同名工件共存时回执如实归档，登记照常成功。
        with store.transact(self.MODULE, RESOLUTION_BUCKET):
            entry, missing = self._create_entry(values)
            if entry is not None:
                registration_check(entry)
            return entry, missing
