"""奖项设置领域服务：奖项确认需核对关联赛项当前是否仍有有效榜。

撤榜回执由系统在空榜收尾时写入「空榜撤榜回执」字段；颁奖入口
（award_issuance 颁奖办理）与本模块的确认动作都凭该回执判断对应名次
是否已停止使用。撤榜不会改写已经核发的旧颁奖回执。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.board_withdrawal import (
    active_withdrawal,
    event_of_award,
)
from app.store import store


class AwardService(BaseModuleService):
    MODULE = "award"
    ENTITY = "奖项"
    OPERATION_TERM = "确认奖项"
    ACTION_HOLD = None
    LIST_FIELDS = ["奖项名称", "奖励类别", "颁发对象", "颁奖顺序",
                   "空榜撤榜回执", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["奖项名称", "奖励类别", "颁发对象"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认奖项": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _cross_action_validate(self, entry_id: int, action: str, entry: dict[str, Any]) -> str | None:
        if action != "确认奖项":
            return None

        award_name = str(entry.get("奖项名称", ""))
        event_name = event_of_award(award_name)
        if not event_name:
            # 非名次类奖项（如道德风尚奖）不依赖排名榜
            return None

        # 已核发过的奖项设置不受撤榜影响，保留可核对状态
        issued = [
            row for row in store.rows("award_issuance")
            if (row.get("奖项名称") or "").strip() == award_name.strip()
            and row.get("status") == "已核发"
        ]
        if issued:
            return None

        receipt = active_withdrawal(event_name)
        if receipt is not None:
            return (
                f"赛项「{event_name}」暂无有效成绩，关联撤榜回执 {receipt['撤榜编号']}"
                f"（{receipt.get('撤榜原因', '')}）已停止使用对应名次，"
                "无法确认本奖项；补录产生有效榜后可接续办理"
            )
        return None
