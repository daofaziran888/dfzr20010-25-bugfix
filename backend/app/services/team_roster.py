"""代表队名册领域服务：审核名册后汇总运动员信息。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class TeamRosterService(BaseModuleService):
    MODULE = "team_roster"
    ENTITY = "代表队"
    OPERATION_TERM = "审核名册"
    ACTION_HOLD = None
    LIST_FIELDS = ["代表队名称", "领队姓名", "队员人数", "参赛项目", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["代表队名称", "领队姓名", "队员人数"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"审核名册": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _cross_action_validate(self, entry_id: int, action: str, entry: dict[str, Any]) -> str | None:
        if action == "审核名册":
            team_name = (entry.get("代表队名称") or "").strip()
            if team_name:
                # 检查队员人数字段是否与实际运动员数匹配
                claimed_count_str = (entry.get("队员人数") or "").strip()
                actual_count = store.count_athletes_by_team(entry_id)
                try:
                    claimed_count = int(claimed_count_str)
                    if actual_count < claimed_count:
                        return f"代表队「{team_name}」申报 {claimed_count} 名队员，当前仅登记 {actual_count} 人"
                except ValueError:
                    pass

                # 检查参赛项目是否在赛项列表中
                events_text = (entry.get("参赛项目") or "").strip()
                if events_text:
                    events = store.cross_read("sport_event")
                    event_names = [e.get("项目名称") for e in events]
                    for evt in events_text.split("、"):
                        evt = evt.strip()
                        if evt and evt not in event_names:
                            return f"参赛项目「{evt}」不在比赛项目列表中"
        return None

    def _cross_action_post(self, entry_id: int, action: str, entry: dict[str, Any],
                           old_status: str) -> None:
        """审核名册后同步更新运动员的总数统计。"""
        if action == "审核名册":
            actual_count = store.count_athletes_by_team(entry_id)
            with store.edit(self.MODULE):
                target = store.find(self.MODULE, entry_id)
                if target is not None:
                    target["队员人数"] = str(actual_count)

    def domain_snapshot(self) -> dict[str, Any]:
        """额外提供队员详细信息。"""
        base = super().domain_snapshot()
        rows = store.rows(self.MODULE)
        teams_detail = []
        for row in rows:
            team_id = int(row.get("id", 0))
            athlete_count = store.count_athletes_by_team(team_id)
            teams_detail.append({
                "id": team_id,
                "name": row.get("代表队名称"),
                "status": row.get("status"),
                "athlete_count": athlete_count,
            })
        base["teams"] = teams_detail
        return base