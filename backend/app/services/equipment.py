"""器材准备领域服务：核验器材后通知关联赛项可用。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class EquipmentService(BaseModuleService):
    MODULE = "equipment"
    ENTITY = "器材"
    OPERATION_TERM = "核验器材"
    ACTION_HOLD = None
    LIST_FIELDS = ["器材名称", "所需数量", "准备状态", "负责人员", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["器材名称", "所需数量", "准备状态"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"核验器材": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _cross_action_post(self, entry_id: int, action: str, entry: dict[str, Any],
                           old_status: str) -> None:
        """核验器材后将准备状态更新为已就绪。"""
        if action == "核验器材":
            with store.edit(self.MODULE):
                target = store.find(self.MODULE, entry_id)
                if target is not None:
                    target["准备状态"] = "已就绪"