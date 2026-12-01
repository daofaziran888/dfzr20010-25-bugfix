"""裁判调度领域服务：安排执裁时记录可执裁时段，供场次编排校验。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class RefereeService(BaseModuleService):
    MODULE = "referee"
    ENTITY = "裁判"
    OPERATION_TERM = "安排执裁"
    ACTION_HOLD = None
    LIST_FIELDS = ["裁判姓名", "执裁项目", "资格等级", "可执裁时段", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["裁判姓名", "执裁项目", "资格等级"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"安排执裁": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _cross_create_validate(self, values: dict[str, Any]) -> str | None:
        event_name = (values.get("执裁项目") or "").strip()
        if event_name:
            events = store.cross_read("sport_event")
            event = next((e for e in events if e.get("项目名称") == event_name), None)
            if event is None:
                return f"执裁项目「{event_name}」不存在于比赛项目列表中"

        # 校验资格等级
        level = (values.get("资格等级") or "").strip()
        valid_levels = ["国家级", "国际级", "一级", "二级", "三级"]
        if level and level not in valid_levels:
            return f"资格等级「{level}」不合法（可选：{'、'.join(valid_levels)}）"

        # 校验可执裁时段格式
        time_slots = (values.get("可执裁时段") or "").strip()
        if time_slots:
            parts = [p.strip() for p in time_slots.replace("、", ",").split(",") if p.strip()]
            for part in parts:
                if not self._validate_time_format(part):
                    return f"可执裁时段「{part}」格式不正确"

        return None

    def _cross_action_validate(self, entry_id: int, action: str, entry: dict[str, Any]) -> str | None:
        if action == "安排执裁":
            event_name = (entry.get("执裁项目") or "").strip()
            if event_name:
                events = store.cross_read("sport_event")
                event = next((e for e in events if e.get("项目名称") == event_name), None)
                if event is None:
                    return f"执裁项目「{event_name}」不存在于比赛项目列表中"
                if event.get("status") != "已确认":
                    return f"赛项「{event_name}」尚未确认，无法安排裁判执裁"

            # 检查判决是否有可执裁时段
            time_slots = (entry.get("可执裁时段") or "").strip()
            if not time_slots:
                return "裁判必须指定可执裁时段"

        return None

    def _cross_action_post(self, entry_id: int, action: str, entry: dict[str, Any],
                           old_status: str) -> None:
        """裁判确认后通知赛项，校验裁判数量是否满足需求。"""
        if action == "安排执裁":
            event_name = (entry.get("执裁项目") or "").strip()
            if event_name:
                with store.edit("sport_event"):
                    events = store.rows("sport_event")
                    event = next((e for e in events if e.get("项目名称") == event_name), None)
                    if not event:
                        return
                    referees = store.rows("referee")
                    qualified = [
                        r for r in referees
                        if r.get("status") == "已确认"
                        and (r.get("执裁项目") or "").strip() == event_name
                    ]
                    required_str = (event.get("裁判人数") or "").strip()
                    try:
                        required = int(required_str)
                        if len(qualified) < required:
                            event["备注说明"] = f"裁判不足：需要{required}名，当前{len(qualified)}名"
                            event["abnormal"] = True
                        else:
                            event["备注说明"] = f"裁判组已满足需求（{len(qualified)}/{required}）"
                            event["abnormal"] = False
                    except ValueError:
                        pass

    @staticmethod
    def _validate_time_format(time_str: str) -> bool:
        """简单校验时间段格式。"""
        import re
        patterns = [
            r'^\d{4}-\d{2}-\d{2}$',
            r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$',
            r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$',
        ]
        return any(re.match(p, time_str) for p in patterns)