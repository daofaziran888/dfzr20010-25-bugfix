"""颁奖办理领域服务：把一笔颁奖拆成「受理发奖 → 核发颁奖」两段凭据。

关键规则（对应撤榜场景）：

* 受理发奖时核对关联赛项当前是否有有效榜；暂无有效成绩（存在生效撤榜回执）
  时不得受理，并在返回信息中说明所关联的撤榜回执编号与原因；
* 撤榜前已经受理的核发请求不受后续撤榜影响，核发时继续履行原受理凭据，
  但会在「名次来源」中注明该名次来自受理时快照及对应撤榜回执；
* 撤榜之后的新发奖在受理环节即失败，不会产生可履行的凭据；
* 补录产生有效榜后，因空榜挂起的发奖申请可以接续受理、继续走完流程。
"""
from __future__ import annotations

import json
from typing import Any

from app.services.base import BaseModuleService
from app.services.board_withdrawal import (
    active_withdrawal,
    now_text,
    rank_of_award,
    valid_rankings,
)
from app import store as store_module


def _store():
    # 通过模块属性访问，兼容测试夹具对 app.store.store 的重建
    return store_module.store


class AwardIssuanceService(BaseModuleService):
    MODULE = "award_issuance"
    ENTITY = "发奖申请"
    OPERATION_TERM = "受理发奖"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "关联赛项", "奖项名称", "颁发对象", "名次", "受理时间",
        "核发时间", "名次来源", "撤榜回执", "颁奖回执",
        "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["关联赛项", "奖项名称"]
    STATUS_ORDER = ["草稿", "待确认", "已受理", "已核发", "已撤回"]
    ACTION_RULES = {
        "受理发奖": "已受理",
        "提交确认": "待确认",
        "核发颁奖": "已核发",
        "撤回记录": "已撤回",
    }
    NEGATIVE_ACTIONS = ["撤回记录"]

    # ---------- 创建（新发奖申请）----------
    def _cross_create_validate(self, values: dict[str, Any]) -> str | None:
        event_name = (values.get("关联赛项") or "").strip()
        if event_name:
            event = next(
                (e for e in _store().rows("sport_event")
                 if (e.get("项目名称") or "").strip() == event_name),
                None,
            )
            if event is None:
                return f"关联赛项「{event_name}」不存在"

        award_name = (values.get("奖项名称") or "").strip()
        if award_name:
            award = next(
                (a for a in _store().rows("award")
                 if (a.get("奖项名称") or "").strip() == award_name),
                None,
            )
            if award is None:
                return f"奖项「{award_name}」未在奖项设置中登记"
        return None

    def _cross_create_post(self, entry: dict[str, Any], values: dict[str, Any]) -> None:
        entry["名次"] = rank_of_award(entry.get("奖项名称", ""))
        entry["受理时间"] = ""
        entry["核发时间"] = ""
        entry["名次来源"] = ""
        entry["撤榜回执"] = ""
        entry["颁奖回执"] = ""
        # 若创建时榜单已空，直接登记挂起原因，便于补录后续接续
        receipt = active_withdrawal(entry.get("关联赛项", ""))
        if receipt is not None:
            entry["撤榜回执"] = receipt["撤榜编号"]
            entry["备注说明"] = (
                f"空榜挂起：撤榜回执 {receipt['撤榜编号']}（{receipt.get('撤榜原因', '')}），"
                "待补录产生有效榜后接续受理"
            )

    # ---------- 动作校验 ----------
    def _cross_action_validate(self, entry_id: int, action: str, entry: dict[str, Any]) -> str | None:
        if action == "受理发奖":
            if entry.get("status") in ("已受理", "已核发"):
                return f"发奖申请 {entry_id} 已受理，请勿重复受理"
            return self._validate_accept(entry)
        if action == "核发颁奖":
            if entry.get("status") != "已受理":
                return f"发奖申请 {entry_id} 尚未受理，无法核发"
        return None

    def _validate_accept(self, entry: dict[str, Any]) -> str | None:
        event_name = (entry.get("关联赛项") or "").strip()
        award_name = (entry.get("奖项名称") or "").strip()

        # 空榜拦截优先：撤榜后任何新发奖都必须先失败并说明撤榜回执原因
        receipt = active_withdrawal(event_name)
        if receipt is not None:
            return (
                f"赛项「{event_name}」暂无有效成绩，撤榜回执 {receipt['撤榜编号']}"
                f"（{receipt.get('撤榜原因', '')}）已停止使用对应名次，"
                "无法受理新发奖；补录产生有效榜后可接续本申请"
            )

        # 同一奖项已存在在途/已核发的办理，防止同一场重复发奖
        for other in _store().rows(self.MODULE):
            if other["id"] == entry["id"]:
                continue
            if (other.get("奖项名称") or "").strip() != award_name:
                continue
            if other.get("status") in ("已受理", "已核发"):
                return (
                    f"奖项「{award_name}」已有{other.get('status')}的发奖办理"
                    f"（申请 {other['id']}），不得重复发奖"
                )

        rankings = valid_rankings(event_name)
        if not rankings:
            return f"赛项「{event_name}」暂无可用排名，无法受理发奖"

        rank = rank_of_award(award_name)
        target = next((r for r in rankings if (r.get("当前排名") or "").strip() == rank), None)
        if target is None:
            return f"赛项「{event_name}」当前有效榜缺少第 {rank} 名，无法受理「{award_name}」"
        return None

    # ---------- 动作后联动 ----------
    def _cross_action_post(self, entry_id: int, action: str, entry: dict[str, Any],
                           old_status: str) -> None:
        # 主事务已提交，联动内容在独立事务中写回本模块
        with _store().edit(self.MODULE):
            target = _store().find(self.MODULE, entry_id)
            if target is None:
                return
            if action == "受理发奖":
                self._accept(target)
            elif action == "核发颁奖":
                self._issue(target)

    def _accept(self, entry: dict[str, Any]) -> None:
        event_name = (entry.get("关联赛项") or "").strip()
        award_name = (entry.get("奖项名称") or "").strip()
        rank = rank_of_award(award_name)
        target = next(
            (r for r in valid_rankings(event_name)
             if (r.get("当前排名") or "").strip() == rank),
            None,
        )
        snapshot: dict[str, str] = {}
        if target is not None:
            entry["颁发对象"] = (target.get("排名规则") or "").strip()
            snapshot = {
                "排名登记编号": str(target.get("登记编号", "")),
                "名次": str(target.get("当前排名", "")),
                "颁发对象": str(target.get("排名规则", "")),
                "计算依据": str(target.get("计算依据", "")),
            }
        entry["受理时间"] = now_text()
        entry["名次"] = rank
        entry["撤榜回执"] = ""
        entry["名次来源"] = json.dumps(
            {"阶段": "受理时有效榜", "快照": snapshot}, ensure_ascii=False
        )
        entry["备注说明"] = f"依据受理时有效榜受理，名次={rank}"

    def _issue(self, entry: dict[str, Any]) -> None:
        event_name = (entry.get("关联赛项") or "").strip()
        rank = (entry.get("名次") or "").strip()
        receipt = active_withdrawal(event_name)

        source = {"阶段": "核发", "受理凭据": entry.get("名次来源", "")}
        if receipt is not None:
            # 撤榜前已受理：继续履行原受理凭据，名次以受理快照为准
            entry["撤榜回执"] = receipt["撤榜编号"]
            source["采用依据"] = "撤榜前已受理凭据（原受理快照），撤榜不改写已受理颁奖"
            source["撤榜编号"] = receipt["撤榜编号"]
        else:
            target = next(
                (r for r in valid_rankings(event_name)
                 if (r.get("当前排名") or "").strip() == rank),
                None,
            )
            source["采用依据"] = "当前有效榜"
            if target is not None:
                source["排名登记编号"] = str(target.get("登记编号", ""))

        entry["核发时间"] = now_text()
        entry["名次来源"] = json.dumps(source, ensure_ascii=False)
        new_id = int(entry.get("id", 0))
        entry["颁奖回执"] = f"AWRC-{new_id:04d}"
        entry["备注说明"] = (
            f"已核发，实际名次来源：{source['采用依据']}"
            + (f"；撤榜回执 {receipt['撤榜编号']}" if receipt is not None else "")
        )
