"""成绩录入领域服务：录入成绩后自动触发排名重算。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.board_withdrawal import finalize_empty_board, restore_board
from app.store import store


class ScoreEntryService(BaseModuleService):
    MODULE = "score_entry"
    ENTITY = "成绩记录"
    OPERATION_TERM = "录入成绩"
    ACTION_HOLD = None
    LIST_FIELDS = ["对应场次", "参赛方", "得分", "排名", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["对应场次", "参赛方", "得分"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"录入成绩": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _cross_create_validate(self, values: dict[str, Any]) -> str | None:
        match_name = (values.get("对应场次") or "").strip()
        if match_name:
            match_slots = store.rows("match_slot")
            match = next((m for m in match_slots if str(m.get("id", "")) == match_name
                         or m.get("所属赛项") == match_name), None)
            if match is None:
                return f"对应场次「{match_name}」不存在"

        # 校验参赛方是否有合法运动员
        participant = (values.get("参赛方") or "").strip()
        if participant:
            athletes = store.rows("athlete")
            athlete_match = next(
                (a for a in athletes
                 if (a.get("姓名") or "").strip() == participant
                 and a.get("status") == "已确认"),
                None
            )
            if athlete_match is None:
                return f"参赛方「{participant}」不存在或尚未确认"

        # 校验得分是否为有效数字
        score = (values.get("得分") or "").strip()
        if score:
            try:
                float(score)
            except ValueError:
                return f"得分「{score}」不是有效数字"

        return None

    def _cross_action_validate(self, entry_id: int, action: str, entry: dict[str, Any]) -> str | None:
        if action == "录入成绩":
            # Check if entry has been frozen by protest action
            if entry.get("frozen_by_protest"):
                return f"成绩记录已被申诉「{entry.get('frozen_by_protest')}」冻结，无法修改"

            match_name = (entry.get("对应场次") or "").strip()
            if match_name:
                match_slots = store.rows("match_slot")
                confirmed_matches = [m for m in match_slots
                                    if m.get("status") == "已确认"
                                    and (m.get("所属赛项") == match_name
                                         or str(m.get("id")) == match_name
                                         or m.get("对阵双方") == match_name)]
                if not confirmed_matches:
                    any_matches = [m for m in match_slots
                                  if m.get("所属赛项") == match_name]
                    if not any_matches:
                        return f"对应场次「{match_name}」不存在"
                    else:
                        return f"对应场次「{match_name}」尚未发布赛程"

            # 校验选手是否属于该赛项
            if match_name:
                participant = (entry.get("参赛方") or "").strip()
                if participant:
                    athletes = store.rows("athlete")
                    athlete = next(
                        (a for a in athletes
                         if (a.get("姓名") or "").strip() == participant),
                        None
                    )
                    if athlete:
                        athlete_event = (athlete.get("报名项目") or "").strip()
                        if athlete_event and athlete_event != match_name:
                            return f"运动员「{participant}」报名项目为「{athlete_event}」，与场次「{match_name}」不匹配"

        return None

    def _cross_action_post(self, entry_id: int, action: str, entry: dict[str, Any],
                           old_status: str) -> None:
        """成绩确认后自动触发排名重算；撤回后做空榜收尾。

        本钩子在主事务提交后执行，跨模块写入均为独立事务。
        """
        match_name = (entry.get("对应场次") or "").strip()
        if not match_name:
            return
        if action == "录入成绩":
            self._trigger_ranking_recalc(match_name)
        elif action == "撤回记录":
            self._on_score_withdrawn(match_name, entry_id)

    def _on_score_withdrawn(self, event_name: str, score_id: int) -> None:
        """撤回一条成绩后：清掉该条残留名次，并在失去全部有效成绩时撤榜。"""
        event_name = event_name.strip()
        with store.edit("score_entry"):
            for row in store.rows("score_entry"):
                if row.get("id") == score_id:
                    row["排名"] = ""

        # 仍有有效成绩：按剩余成绩重算，让排名详情立即更新
        remaining = [
            s for s in store.rows("score_entry")
            if s.get("status") == "已确认"
            and (s.get("对应场次") or "").strip() == event_name
        ]
        if remaining:
            self._trigger_ranking_recalc(event_name)
            return

        # 最后一条有效成绩被撤回：空榜收尾，出具撤榜回执
        finalize_empty_board(
            event_name,
            reason=f"成绩记录 {score_id} 撤回后该赛项已无有效成绩",
            source_ref=f"SCOR-{score_id:04d}",
        )

    def _trigger_ranking_recalc(self, event_name: str) -> None:
        """根据当前确认成绩重新计算并更新排名记录。"""
        event_name = event_name.strip()
        score_entries = [
            s for s in store.rows("score_entry")
            if s.get("status") == "已确认"
            and (s.get("对应场次") or "").strip() == event_name
        ]
        if not score_entries:
            # 无有效成绩时不得保留旧的「已确认」排名，交空榜收尾处理
            finalize_empty_board(
                event_name,
                reason="排名重算时该赛项已无有效成绩",
                source_ref="ranking-recalc",
            )
            return

        # 径赛按时间升序、田赛按成绩降序
        reverse = not any(kw in event_name for kw in ["跑", "接力", "游泳", "跳水"])

        ranked = sorted(
            score_entries,
            key=lambda x: float(str(x.get("得分", "0")).strip() or "0"),
            reverse=reverse,
        )

        # Persist ranking changes in a separate transaction
        new_codes: list[str] = []
        with store.edit("ranking"):
            rankings = store.rows("ranking")
            active_participants = {(se.get("参赛方") or "").strip() for se in ranked}

            # 仍有效的旧排名中，参赛方已不在有效成绩内的，标记撤回留档而非删除
            for row in rankings:
                if (row.get("计算依据") or "").strip() != event_name:
                    continue
                if row.get("status") == "已撤回":
                    continue
                if (row.get("排名规则") or "").strip() not in active_participants:
                    row["status"] = "已撤回"
                    row["pending"] = False
                    row["abnormal"] = True
                    row["备注说明"] = (
                        f"{row.get('备注说明', '')}；成绩撤回后名次失效，留档备查"
                    )

            # Upsert new rankings
            for idx, se in enumerate(ranked):
                participant = (se.get("参赛方") or "").strip()
                score = (se.get("得分") or "").strip()
                # 只复用仍有效的行；已撤回落档的历史行保持原状，另建新行
                existing = next(
                    (r for r in rankings
                     if (r.get("计算依据") or "").strip() == event_name
                     and (r.get("排名规则") or "").strip() == participant
                     and r.get("status") != "已撤回"),
                    None
                )
                if existing:
                    existing["当前排名"] = str(idx + 1)
                    existing["status"] = "已确认"
                    existing["pending"] = False
                    existing["abnormal"] = False
                    code = str(existing.get("登记编号", ""))
                else:
                    new_id = max((int(r.get("id", 0)) for r in rankings), default=0) + 1
                    code = f"RANK-{new_id:04d}"
                    rankings.append({
                        "id": new_id,
                        "status": "已确认",
                        "pending": False,
                        "abnormal": False,
                        "计算依据": event_name,
                        "排名规则": participant,
                        "当前排名": str(idx + 1),
                        "计算时间": "自动触发",
                        "登记编号": code,
                        "负责人": "系统自动",
                        "生效版本": "v1.0",
                        "备注说明": f"成绩录入后自动计算，得分={score}",
                    })
                if code:
                    new_codes.append(code)

        # 补录接续：新榜落库后解除此前撤榜回执的挂起状态（独立事务，避免嵌套覆盖）
        if new_codes:
            restore_board(event_name, new_ranking_codes=new_codes)

        # 同步有效成绩上的名次
        with store.edit("score_entry"):
            fresh_ranked = [
                s for s in store.rows("score_entry")
                if s.get("status") == "已确认"
                and (s.get("对应场次") or "").strip() == event_name
            ]
            fresh_ranked = sorted(
                fresh_ranked,
                key=lambda x: float(str(x.get("得分", "0")).strip() or "0"),
                reverse=reverse,
            )
            for idx, se in enumerate(fresh_ranked):
                se["排名"] = str(idx + 1)