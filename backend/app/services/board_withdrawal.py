"""撤榜回执领域服务。

当一场比赛失去全部有效（已确认）成绩时，由成绩撤回/申诉冻结流程调用
``finalize_empty_board`` 收尾：

1. 该赛项的排名记录统一置为「已撤回」，不再以有效榜身份对外提供名次；
2. 落库一条撤榜回执，保存撤榜前的名次快照，供已发生的颁奖事后核对；
3. 在关联奖项设置上登记撤榜回执编号，颁奖入口凭此停止使用对应名次。

补录产生有效榜后，回执会被标记恢复时间，但回执本身保留不删改，
确保「此前使用的榜和奖项回执要能核对当时的结果」。
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app import store as store_module


def _store():
    # 通过模块属性访问，兼容测试夹具对 app.store.store 的重建
    return store_module.store

RANK_TITLE = {"冠军": "1", "亚军": "2", "季军": "3"}


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def event_of_award(award_name: str) -> str:
    """根据奖项名称推断关联赛项（奖项名以赛项名开头，如「男子100米冠军」）。"""
    name = (award_name or "").strip()
    events = _store().rows("sport_event")
    for event in sorted(events, key=lambda e: len(e.get("项目名称") or ""), reverse=True):
        event_name = (event.get("项目名称") or "").strip()
        if event_name and event_name in name:
            return event_name
    return ""


def rank_of_award(award_name: str) -> str:
    """冠军/亚军/季军对应名次 1/2/3，无法识别时返回空串。"""
    name = award_name or ""
    for title, rank in RANK_TITLE.items():
        if title in name:
            return rank
    return ""


def active_withdrawal(event_name: str) -> dict[str, Any] | None:
    """返回赛项目前仍生效（补录尚未恢复）的撤榜回执。"""
    event_name = (event_name or "").strip()
    if not event_name:
        return None
    for receipt in _store().rows("board_withdrawal"):
        if (receipt.get("关联赛项") or "").strip() == event_name \
                and not (receipt.get("恢复时间") or "").strip():
            return receipt
    return None


def valid_rankings(event_name: str) -> list[dict[str, Any]]:
    """返回赛项当前可用于颁奖的有效排名（已确认状态）。"""
    event_name = (event_name or "").strip()
    return [
        r for r in _store().rows("ranking")
        if (r.get("计算依据") or "").strip() == event_name
        and r.get("status") == "已确认"
    ]


def has_valid_scores(event_name: str) -> bool:
    """赛项是否仍存在已确认成绩。"""
    event_name = (event_name or "").strip()
    return any(
        s.get("status") == "已确认"
        and (s.get("对应场次") or "").strip() == event_name
        for s in _store().rows("score_entry")
    )


def finalize_empty_board(event_name: str, *, reason: str, source_ref: str) -> dict[str, Any] | None:
    """空榜收尾：无有效成绩时撤回残留排名并出具撤榜回执。

    仍有有效成绩时不做处理；同一赛项已存在生效回执时幂等返回原回执，
    避免重复撤榜。
    """
    event_name = (event_name or "").strip()
    if not event_name or has_valid_scores(event_name):
        return None

    existing = active_withdrawal(event_name)
    if existing is not None:
        return existing

    # 1. 排名收尾：旧排名置为已撤回，保留记录用于事后核对
    with _store().edit("ranking"):
        rankings = _store().rows("ranking")
        snapshot: list[dict[str, str]] = []
        affected_ids: list[int] = []
        for row in rankings:
            if (row.get("计算依据") or "").strip() != event_name:
                continue
            # 已撤回的历史名次也一并收入快照，完整还原撤榜当时的榜面
            snapshot.append({
                "排名登记编号": str(row.get("登记编号", "")),
                "名次": str(row.get("当前排名", "")),
                "颁发对象": str(row.get("排名规则", "")),
                "计算时间": str(row.get("计算时间", "")),
                "状态": str(row.get("status", "")),
            })
            if row.get("status") != "已撤回":
                affected_ids.append(int(row.get("id", 0)))
                row["status"] = "已撤回"
                row["pending"] = False
                row["abnormal"] = True

    # 2. 落库撤榜回执（含撤榜前名次快照）
    with _store().edit("board_withdrawal"):
        receipts = _store().rows("board_withdrawal")
        new_id = max((int(r.get("id", 0)) for r in receipts), default=0) + 1
        receipt = {
            "id": new_id,
            "status": "已确认",
            "pending": False,
            "abnormal": False,
            "撤榜编号": f"WBWD-{new_id:04d}",
            "关联赛项": event_name,
            "撤榜原因": reason,
            "来源回执": source_ref,
            "撤榜时间": now_text(),
            "恢复时间": "",
            "关联排名": json.dumps(affected_ids, ensure_ascii=False),
            "名次快照": json.dumps(snapshot, ensure_ascii=False),
            "登记编号": f"WBWD-{new_id:04d}",
            "负责人": "系统自动",
            "生效版本": "v1.0",
            "备注说明": f"{event_name}已无有效成绩，对应名次停止使用",
        }
        receipts.append(receipt)

    # 3. 奖项设置登记撤榜回执，颁奖入口凭回执拦截对应名次
    with _store().edit("award"):
        for award in _store().rows("award"):
            if event_of_award(str(award.get("奖项名称", ""))) == event_name:
                award["空榜撤榜回执"] = receipt["撤榜编号"]

    return receipt


def restore_board(event_name: str, new_ranking_codes: list[str]) -> dict[str, Any] | None:
    """补录产生有效榜后接续撤榜回执：标记恢复时间并解除奖项拦截标记。"""
    event_name = (event_name or "").strip()
    if active_withdrawal(event_name) is None:
        return None

    with _store().edit("board_withdrawal"):
        receipts = _store().rows("board_withdrawal")
        target = next(
            (r for r in receipts
             if (r.get("关联赛项") or "").strip() == event_name
             and not (r.get("恢复时间") or "").strip()),
            None,
        )
        if target is None:
            return None
        target["恢复时间"] = now_text()
        target["备注说明"] = (
            f"补录后已生成有效榜（{ '、'.join(new_ranking_codes) }），回执保留备查"
        )
        receipt_code = target["撤榜编号"]

    with _store().edit("award"):
        for award in _store().rows("award"):
            if event_of_award(str(award.get("奖项名称", ""))) == event_name \
                    and award.get("空榜撤榜回执") == receipt_code:
                award["空榜撤榜回执"] = ""

    return next(
        (r for r in _store().rows("board_withdrawal")
         if r.get("撤榜编号") == receipt_code),
        None,
    )


class BoardWithdrawalService(BaseModuleService):
    """撤榜回执只读核查服务（回执由系统在空榜收尾时自动出具）。"""

    MODULE = "board_withdrawal"
    ENTITY = "撤榜回执"
    OPERATION_TERM = "登记回执"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "撤榜编号", "关联赛项", "撤榜原因", "来源回执", "撤榜时间",
        "恢复时间", "名次快照", "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS: list[str] = []
    STATUS_ORDER = ["草稿", "已确认", "已撤回"]
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS: list[str] = []
