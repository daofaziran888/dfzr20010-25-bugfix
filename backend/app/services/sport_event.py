"""比赛项目领域服务：跨模块校验场地可用性后登记赛项。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class SportEventService(BaseModuleService):
    MODULE = "sport_event"
    ENTITY = "赛项"
    OPERATION_TERM = "登记赛项"
    ACTION_HOLD = None
    LIST_FIELDS = ["项目名称", "组别分类", "场地需求", "裁判人数", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["项目名称", "组别分类", "场地需求"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"登记赛项": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _cross_create_validate(self, values: dict[str, Any]) -> str | None:
        venue_name = (values.get("场地需求") or "").strip()
        if venue_name:
            venues = store.cross_read("venue_plan")
            venue = next((v for v in venues if v.get("场地名称") == venue_name), None)
            if venue is None:
                return f"场地需求「{venue_name}」在场地规划中不存在，请先登记场地"
            if venue.get("status") != "已确认":
                return f"场地「{venue_name}」尚未确认，无法创建关联赛项"
        # 校验裁判人数
        referee_count_str = (values.get("裁判人数") or "").strip()
        if referee_count_str:
            try:
                count = int(referee_count_str)
                if count <= 0:
                    return "裁判人数必须大于 0"
            except ValueError:
                return f"裁判人数「{referee_count_str}」不是有效数字"
        return None

    def _cross_action_validate(self, entry_id: int, action: str, entry: dict[str, Any]) -> str | None:
        if action == "登记赛项":
            venue_name = (entry.get("场地需求") or "").strip()
            if venue_name:
                venues = store.cross_read("venue_plan")
                venue = next((v for v in venues if v.get("场地名称") == venue_name), None)
                if venue is None:
                    return f"场地需求「{venue_name}」在场地规划中不存在"
                if venue.get("status") != "已确认":
                    return f"场地「{venue_name}」尚未确认，无法登记赛项"

            # 校验裁判数量是否足够
            referee_count_str = (entry.get("裁判人数") or "").strip()
            event_name = (entry.get("项目名称") or "").strip()
            if referee_count_str and event_name:
                referees = store.cross_read("referee")
                qualified = [
                    r for r in referees
                    if r.get("status") == "已确认"
                    and (r.get("执裁项目") or "").strip() == event_name
                ]
                try:
                    required = int(referee_count_str)
                    if len(qualified) < required:
                        return f"赛项「{event_name}」需要 {required} 名裁判，当前已确认裁判仅 {len(qualified)} 名"
                except ValueError:
                    pass

            # 校验相关器材准备状态
            if venue_name:
                equipments = store.cross_read("equipment")
                related = [
                    e for e in equipments
                    if (venue_name in str(e.get("负责人员", ""))
                        or event_name in str(e.get("器材名称", "")))
                ]
                for eq in related:
                    if eq.get("准备状态") != "已就绪":
                        return f"关联器材「{eq.get('器材名称')}」尚未就绪（当前状态：{eq.get('准备状态')}）"

        return None

    def _cross_action_post(self, entry_id: int, action: str, entry: dict[str, Any],
                           old_status: str) -> None:
        """赛项确认后通知关联的时间线节点。"""
        if action == "登记赛项":
            event_name = (entry.get("项目名称") or "").strip()
            if event_name:
                with store.edit("timeline"):
                    timeline_nodes = store.rows("timeline")
                    for node in timeline_nodes:
                        if (node.get("关联场次") or "").strip() == event_name:
                            if node.get("status") == "草稿":
                                node["status"] = "待确认"
                                node["pending"] = True