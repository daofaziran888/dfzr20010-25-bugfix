"""业务逻辑测试：赛项→场次→成绩→排名链、场地/裁判冲突检测、申诉→成绩变更、运动员校验。"""
from __future__ import annotations

import importlib
import os
import sys
from unittest.mock import patch

import pytest


@pytest.fixture
def fresh_store(tmp_path):
    """为每个测试创建独立的临时数据库。"""
    db_path = str(tmp_path / "test.sqlite3")

    for key in list(sys.modules):
        if key.startswith("app.") or key == "app":
            del sys.modules[key]

    with patch.dict(os.environ, {"WORKBENCH_DB": db_path}):
        import app.store as mod_store
        mod_store.store = mod_store.Store()

        import app.services.base
        import app.services

        names = [
            "athlete", "award", "award_issuance", "board_withdrawal", "certificate",
            "contingency", "equipment", "legacy", "match_slot", "media_broadcast",
            "protest", "ranking", "referee", "score_entry", "sport_event",
            "summary", "team_roster", "timeline", "venue_plan", "volunteer",
        ]
        for n in names:
            importlib.reload(importlib.import_module(f"app.services.{n}"))
        importlib.reload(importlib.import_module("app.services"))

        yield mod_store.store


class TestSportEventChain:

    def test_01_create_event_with_venue_check(self, fresh_store):
        from app.services.sport_event import SportEventService
        svc = SportEventService()

        entry, missing = svc.create_entry({
            "项目名称": "女子100米",
            "组别分类": "成年组",
            "场地需求": "不存在的场地",
        })
        assert entry is None
        assert "不存在的场地" in missing[0]

        entry, missing = svc.create_entry({
            "项目名称": "女子100米",
            "组别分类": "成年组",
            "场地需求": "主体育场",
        })
        assert entry is not None
        assert missing == []
        assert entry["项目名称"] == "女子100米"

    def test_02_register_event_invalid_referee_count(self, fresh_store):
        """测试 2：登记赛项时裁判人数格式无效。"""
        from app.services.sport_event import SportEventService
        svc = SportEventService()

        entry, missing = svc.create_entry({
            "项目名称": "男子200米",
            "组别分类": "成年组",
            "场地需求": "主体育场",
            "裁判人数": "零",
        })
        assert entry is None
        assert "不是有效数字" in missing[0]

        entry2, missing2 = svc.create_entry({
            "项目名称": "男子200米",
            "组别分类": "成年组",
            "场地需求": "主体育场",
            "裁判人数": "3",
        })
        assert entry2 is not None
        assert missing2 == []

    def test_03_match_slot_venue_conflict(self, fresh_store):
        """测试 3：场次编排 - 同场地同时段冲突检测。"""
        from app.services.match_slot import MatchSlotService
        from app.store import store

        # 先确认裁判：创建新裁判确保可执裁时段匹配
        with store.edit("referee"):
            referees = store.rows("referee")
            new_id = max((int(r.get("id", 0)) for r in referees), default=0) + 1
            referees.append({
                "id": new_id, "status": "已确认", "pending": False, "abnormal": False,
                "裁判姓名": "何裁判", "执裁项目": "男子100米",
                "资格等级": "国家级", "可执裁时段": "2026-09-05",
                "登记编号": f"REFE-{new_id:04d}", "负责人": "测试",
                "生效版本": "v1.0", "备注说明": "测试裁判",
            })

        svc = MatchSlotService()
        entry, _ = svc.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-05",
            "对阵双方": "E组 vs F组",
            "场地名称": "主体育场",
            "裁判安排": "何裁判",
        })
        assert entry is not None
        result, msg = svc.run_action(entry["id"], "发布赛程")
        assert result is not None, msg
        assert result["status"] == "已确认"

        # 同一时段同一场地重复编排 - 应失败
        entry2, missing = svc.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-05",
            "对阵双方": "G组 vs H组",
            "场地名称": "主体育场",
        })
        assert entry2 is None
        assert "已被场次" in missing[0]

    def test_04_match_slot_referee_conflict(self, fresh_store):
        """测试 4：场次编排 - 裁判同时段冲突检测。"""
        from app.services.match_slot import MatchSlotService
        svc = MatchSlotService()

        # 孙裁判可执裁时段 2026-09-02
        entry, _ = svc.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-02",
            "对阵双方": "A组 vs B组",
            "场地名称": "主体育场",
            "裁判安排": "孙裁判",
        })
        assert entry is not None
        result, msg = svc.run_action(entry["id"], "发布赛程")
        assert result is not None, msg
        assert result["status"] == "已确认"

        entry2, _ = svc.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-02",
            "对阵双方": "C组 vs D组",
            "场地名称": "田径场沙坑",
            "裁判安排": "孙裁判",
        })
        assert entry2 is not None
        result2, msg2 = svc.run_action(entry2["id"], "发布赛程")
        assert result2 is None
        assert "裁判冲突" in msg2

    def test_05_score_entry_triggers_ranking(self, fresh_store):
        """测试 5：成绩录入后自动触发排名重算。"""
        from app.services.match_slot import MatchSlotService
        from app.services.score_entry import ScoreEntryService
        from app.store import store

        match_svc = MatchSlotService()
        match, _ = match_svc.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-02",
            "对阵双方": "排名测试",
            "场地名称": "田径场沙坑",
            "裁判安排": "孙裁判",
        })
        assert match is not None
        mr, msg = match_svc.run_action(match["id"], "发布赛程")
        assert mr is not None, msg

        # 检查种子成绩
        rankings_before = store.cross_read("ranking")
        before_count = len([r for r in rankings_before
                            if (r.get("计算依据") or "").strip() == "男子100米"
                            and r.get("status") == "已确认"])

        score_svc = ScoreEntryService()
        s1, _ = score_svc.create_entry({
            "对应场次": "男子100米",
            "参赛方": "王飞人",
            "得分": "9.85",
        })
        assert s1 is not None
        r1, m1 = score_svc.run_action(s1["id"], "录入成绩")
        assert r1 is not None, m1

        s2, _ = score_svc.create_entry({
            "对应场次": "男子100米",
            "参赛方": "李快跑",
            "得分": "10.05",
        })
        assert s2 is not None
        r2, m2 = score_svc.run_action(s2["id"], "录入成绩")
        assert r2 is not None, m2

        # 验证排名已生成（新录入的两条有排名值）
        rankings = store.cross_read("ranking")
        rfe = [r for r in rankings
               if (r.get("计算依据") or "").strip() == "男子100米"
               and r.get("status") == "已确认"]
        assert len(rfe) >= 2, f"期望至少 2 条排名，实际 {len(rfe)} 条"
        # 验证每个排名记录有当前排名值
        for r in rfe:
            assert (r.get("当前排名") or "").strip() != ""
        # 验证 seed 排名和 new 排名存在
        assert any((rr.get("排名规则") or "").strip() == "王飞人" for rr in rfe)
        assert any((rr.get("排名规则") or "").strip() == "李快跑" for rr in rfe)
        # 新录入的两条应该有连续排名

    def test_06_athlete_team_roster_check(self, fresh_store):
        from app.services.athlete import AthleteService
        svc = AthleteService()

        entry, missing = svc.create_entry({
            "姓名": "张三",
            "所属队伍": "广州队",
            "参赛号码": "ATH-301",
            "报名项目": "男子100米",
        })
        assert entry is None
        assert "名册尚未审核" in missing[0]

        entry, missing = svc.create_entry({
            "姓名": "张三",
            "所属队伍": "北京队",
            "参赛号码": "ATH-301",
            "报名项目": "男子100米",
        })
        assert entry is not None
        assert missing == []

    def test_07_athlete_duplicate_bib(self, fresh_store):
        from app.services.athlete import AthleteService
        svc = AthleteService()

        entry, missing = svc.create_entry({
            "姓名": "李四",
            "所属队伍": "北京队",
            "参赛号码": "ATH-101",
            "报名项目": "男子100米",
        })
        assert entry is None
        assert "已被运动员" in missing[0]

    def test_08_athlete_event_not_confirmed(self, fresh_store):
        from app.services.athlete import AthleteService
        svc = AthleteService()

        entry, missing = svc.create_entry({
            "姓名": "王五",
            "所属队伍": "北京队",
            "参赛号码": "ATH-500",
            "报名项目": "男子铅球",
        })
        assert entry is None
        assert "尚未确认" in missing[0]

    def test_09_protest_freeze_scores(self, fresh_store):
        """测试 9：申诉成立后冻结成绩。创建时传入仲裁结果。"""
        from app.services.match_slot import MatchSlotService
        from app.services.protest import ProtestService
        from app.store import store

        ms = MatchSlotService()
        m, _ = ms.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-01",
            "对阵双方": "申诉测试组",
            "场地名称": "主体育场",
            "裁判安排": "周裁判",
        })
        assert m is not None
        mr, _ = ms.run_action(m["id"], "发布赛程")
        assert mr is not None

        svc = ProtestService()
        # 创建时直接传入仲裁结果，因为 LIST_FIELDS 包含"仲裁结果"
        entry, _ = svc.create_entry({
            "申诉方": "北京队",
            "争议场次": "男子100米",
            "申诉理由": "对手违例",
            "仲裁结果": "申诉成立，成绩无效",
        })
        assert entry is not None
        result, msg = svc.run_action(entry["id"], "仲裁申诉")
        assert result is not None, msg

        scores = store.cross_read("score_entry")
        frozen = [s for s in scores if s.get("frozen_by_protest") == str(entry["id"])]
        assert len(frozen) > 0
        for s in frozen:
            assert s["status"] == "已撤回"
            assert s["abnormal"] is True

    def test_10_protest_dismiss_unfreeze(self, fresh_store):
        """测试 10：申诉驳回后解冻成绩。创建时设置仲裁结果。"""
        from app.services.match_slot import MatchSlotService
        from app.services.protest import ProtestService
        from app.store import store

        ms = MatchSlotService()
        m, _ = ms.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-01",
            "对阵双方": "解冻测试组",
            "场地名称": "主体育场",
            "裁判安排": "周裁判",
        })
        assert m is not None
        mr, _ = ms.run_action(m["id"], "发布赛程")
        assert mr is not None

        svc = ProtestService()

        e1, _ = svc.create_entry({
            "申诉方": "上海队",
            "争议场次": "男子100米",
            "申诉理由": "计时器误差",
            "仲裁结果": "申诉成立，成绩无效",
        })
        assert e1 is not None
        svc.run_action(e1["id"], "仲裁申诉")

        e2, _ = svc.create_entry({
            "申诉方": "北京队",
            "争议场次": "男子100米",
            "申诉理由": "申诉复核",
            "仲裁结果": "申诉驳回，维持原判",
        })
        assert e2 is not None
        result, msg = svc.run_action(e2["id"], "仲裁申诉")
        assert result is not None, msg

        scores = store.cross_read("score_entry")
        frozen_by_2 = [s for s in scores if s.get("frozen_by_protest") == str(e2["id"])]
        assert len(frozen_by_2) == 0

    def test_11_referee_event_qualification_check(self, fresh_store):
        from app.services.referee import RefereeService
        svc = RefereeService()

        entry, missing = svc.create_entry({
            "裁判姓名": "刘裁判",
            "执裁项目": "男子100米",
            "资格等级": "国家级",
            "可执裁时段": "2026-09-01",
        })
        assert entry is not None
        assert missing == []

        entry2, missing2 = svc.create_entry({
            "裁判姓名": "马裁判",
            "执裁项目": "不存在的赛项",
            "资格等级": "一级",
        })
        assert entry2 is None
        assert "不存在" in missing2[0]

    def test_12_ranking_calculation_integration(self, fresh_store):
        from app.store import store
        result = store.recalculate_ranking(1)
        assert result["ok"] is True
        stats = result["data"]
        assert stats["event_name"] == "男子100米"
        rankings = stats["rankings"]
        if len(rankings) >= 2:
            assert rankings[0]["rank"] == 1
            assert rankings[1]["rank"] == 2

    def test_13_store_count_athletes_by_team(self, fresh_store):
        from app.store import store
        assert store.count_athletes_by_team(1) >= 2
        assert store.count_athletes_by_team(999) == 0

    def test_14_store_find_slots_by_time(self, fresh_store):
        from app.store import store
        assert len(store.find_slots_by_time(None, "2026-09-01")) >= 1
        assert store.find_slots_by_time(None, "") == []

    def test_15_store_get_scores_for_match(self, fresh_store):
        from app.store import store
        scores = store.get_scores_for_match(1)
        assert len(scores) >= 2
        for s in scores:
            assert s["status"] == "已确认"
            assert (s.get("对应场次") or "").strip() == "男子100米"

    def test_16_protest_affects_match_slot_status(self, fresh_store):
        """测试 16：申诉成立后对应场次状态废档。"""
        from app.services.match_slot import MatchSlotService
        from app.services.protest import ProtestService
        from app.store import store

        ms = MatchSlotService()
        match, _ = ms.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-01",
            "对阵双方": "决赛组",
            "场地名称": "主体育场",
            "裁判安排": "周裁判",
        })
        assert match is not None
        mr, msg = ms.run_action(match["id"], "发布赛程")
        assert mr is not None, msg
        assert mr["status"] == "已确认"

        ps = ProtestService()
        protest, _ = ps.create_entry({
            "申诉方": "北京队",
            "争议场次": "男子100米",
            "申诉理由": "裁判判罚争议",
            "仲裁结果": "申诉成立，改判重赛",
        })
        assert protest is not None
        ps.run_action(protest["id"], "仲裁申诉")

        # 从数据库重新读取场次状态
        slot = store.find("match_slot", match["id"])
        assert slot is not None
        assert slot.get("status") == "已撤回"
        assert slot.get("abnormal") is True


class TestBoardWithdrawalAndAward:
    """撤榜收尾与颁奖办理：空榜不得再签新奖，已受理凭据继续履行，补录可接续。"""

    EVENT = "男子100米"
    AWARD_NAME = "男子100米冠军"

    def _withdraw_all_scores(self, store):
        from app.services.score_entry import ScoreEntryService
        svc = ScoreEntryService()
        scores = [
            s for s in store.cross_read("score_entry")
            if s.get("status") == "已确认"
            and (s.get("对应场次") or "").strip() == self.EVENT
        ]
        assert scores, "种子数据中男子100米应有已确认成绩"
        for score in scores:
            result, msg = svc.run_action(score["id"], "撤回记录")
            assert result is not None, msg
        return scores

    def test_01_withdraw_all_scores_clears_rankings_and_issues_receipt(self, fresh_store):
        """撤回最后一条成绩后：旧排名全部撤回，出具带名次快照的撤榜回执。"""
        from app.store import store
        self._withdraw_all_scores(store)

        rankings = [
            r for r in store.cross_read("ranking")
            if (r.get("计算依据") or "").strip() == self.EVENT
        ]
        assert rankings, "撤榜后排名记录应保留备查而非删除"
        assert all(r.get("status") == "已撤回" for r in rankings), "不得残留已确认旧排名"
        assert all(r.get("abnormal") is True for r in rankings)

        receipts = store.cross_read("board_withdrawal")
        assert len(receipts) == 1
        receipt = receipts[0]
        assert receipt["关联赛项"] == self.EVENT
        assert receipt["恢复时间"] == ""
        snapshot = __import__("json").loads(receipt["名次快照"])
        assert snapshot, "撤榜回执须保存撤榜当时的名次快照"
        # 撤榜收尾当次处理的名次为已确认状态，此前已失效的名次以已撤回状态留档
        assert any(item["状态"] == "已确认" for item in snapshot)
        assert any(item["颁发对象"] == "王飞人" and item["名次"] == "1" for item in snapshot)

        # 奖项设置已登记关联撤榜回执
        award = next(a for a in store.cross_read("award")
                     if a.get("奖项名称") == self.AWARD_NAME)
        assert award["空榜撤榜回执"] == receipt["撤榜编号"]

        # 被撤回的成绩不再带残留名次
        for score in store.cross_read("score_entry"):
            if (score.get("对应场次") or "").strip() == self.EVENT:
                assert score.get("排名", "") == ""

    def test_02_new_award_issuance_fails_on_empty_board(self, fresh_store):
        """空榜后新发奖必须受理失败，并说明撤榜回执原因。"""
        from app.services.award_issuance import AwardIssuanceService
        from app.store import store
        self._withdraw_all_scores(store)

        svc = AwardIssuanceService()
        entry, missing = svc.create_entry({
            "关联赛项": self.EVENT,
            "奖项名称": self.AWARD_NAME,
            "颁发对象": "待定",
        })
        assert entry is not None
        assert missing == []
        # 创建即标记空榜挂起与撤榜回执
        assert entry["撤榜回执"] != ""
        assert "空榜挂起" in entry["备注说明"]

        result, msg = svc.run_action(entry["id"], "受理发奖")
        assert result is None
        assert "暂无有效成绩" in msg
        assert entry["撤榜回执"] in msg

    def test_03_accepted_before_withdrawal_still_fulfilled(self, fresh_store):
        """撤榜前已受理的冠军核发继续履行原凭据，并记录名次来源与撤榜回执。"""
        import json
        from app.services.award_issuance import AwardIssuanceService
        from app.store import store

        svc = AwardIssuanceService()
        entry, _ = svc.create_entry({
            "关联赛项": self.EVENT,
            "奖项名称": self.AWARD_NAME,
            "颁发对象": "待定",
        })
        accepted, msg = svc.run_action(entry["id"], "受理发奖")
        assert accepted is not None, msg
        assert accepted["status"] == "已受理"
        assert accepted["颁发对象"] == "王飞人"
        accept_source = json.loads(accepted["名次来源"])
        assert accept_source["阶段"] == "受理时有效榜"
        assert accept_source["快照"]["排名登记编号"] == "RANK-0001"

        # 受理之后、核发之前成绩被撤回，补录尚未生效
        self._withdraw_all_scores(store)

        # 另一名工作人员再尝试为本场新发奖：必须失败
        second, _ = svc.create_entry({
            "关联赛项": self.EVENT,
            "奖项名称": self.AWARD_NAME,
            "颁发对象": "待定",
        })
        again, again_msg = svc.run_action(second["id"], "受理发奖")
        assert again is None
        assert "暂无有效成绩" in again_msg

        # 已受理的那笔继续核发
        issued, issue_msg = svc.run_action(entry["id"], "核发颁奖")
        assert issued is not None, issue_msg
        assert issued["status"] == "已核发"
        assert issued["颁奖回执"] == f"AWRC-{entry['id']:04d}"
        assert issued["颁发对象"] == "王飞人"
        source = json.loads(issued["名次来源"])
        assert source["采用依据"] == "撤榜前已受理凭据（原受理快照），撤榜不改写已受理颁奖"
        assert issued["撤榜回执"] != ""
        # 旧榜与撤榜回执均可核对当时结果
        receipt = store.cross_read("board_withdrawal")[0]
        assert json.loads(receipt["名次快照"])[0]["颁发对象"] in {"王飞人", "李快跑"}

    def test_04_re_entry_restores_board_and_resumes_pending_issuance(self, fresh_store):
        """补录产生有效榜后接续空榜挂起的发奖申请，并解除奖项拦截。"""
        from app.services.award_issuance import AwardIssuanceService
        from app.services.match_slot import MatchSlotService
        from app.services.score_entry import ScoreEntryService
        from app.store import store

        self._withdraw_all_scores(store)
        receipt_before = store.cross_read("board_withdrawal")[0]

        issuance_svc = AwardIssuanceService()
        pending, _ = issuance_svc.create_entry({
            "关联赛项": self.EVENT,
            "奖项名称": self.AWARD_NAME,
            "颁发对象": "待定",
        })
        blocked, _ = issuance_svc.run_action(pending["id"], "受理发奖")
        assert blocked is None

        # 补录一条有效成绩（王飞人，男子100米为短跑，9.90 优于种子的 10.02 量级）
        # 撤榜不改赛程，补录前先确认存在已发布场次
        match_svc = MatchSlotService()
        slot, _ = match_svc.create_entry({
            "所属赛项": self.EVENT,
            "比赛时间": "2026-09-04",
            "对阵双方": "补录组",
            "场地名称": "主体育场",
        })
        published, pmsg = match_svc.run_action(slot["id"], "发布赛程")
        assert published is not None, pmsg

        score_svc = ScoreEntryService()
        new_score, _ = score_svc.create_entry({
            "对应场次": self.EVENT,
            "参赛方": "王飞人",
            "得分": "9.90",
        })
        confirmed, msg = score_svc.run_action(new_score["id"], "录入成绩")
        assert confirmed is not None, msg

        # 有效榜恢复：出现新的已确认排名
        rankings = [
            r for r in store.cross_read("ranking")
            if (r.get("计算依据") or "").strip() == self.EVENT
            and r.get("status") == "已确认"
        ]
        assert rankings and all(r["当前排名"] == "1" for r in rankings)

        # 撤榜前的历史排名行保持「已撤回」留档，补录另建新有效行，不复活旧行
        archived = [
            r for r in store.cross_read("ranking")
            if (r.get("计算依据") or "").strip() == self.EVENT
            and r.get("status") == "已撤回"
        ]
        assert archived, "撤榜历史排名应留档可核对"
        assert all(r["id"] != rankings[0]["id"] for r in archived)

        # 撤榜回执被标记恢复但保留可核对
        receipt = store.cross_read("board_withdrawal")[0]
        assert receipt["撤榜编号"] == receipt_before["撤榜编号"]
        assert receipt["恢复时间"] != ""

        # 奖项拦截标记解除
        award = next(a for a in store.cross_read("award")
                     if a.get("奖项名称") == self.AWARD_NAME)
        assert award["空榜撤榜回执"] == ""

        # 挂起申请可接续受理并核发
        accepted, accept_msg = issuance_svc.run_action(pending["id"], "受理发奖")
        assert accepted is not None, accept_msg
        issued, issue_msg = issuance_svc.run_action(pending["id"], "核发颁奖")
        assert issued is not None, issue_msg
        assert issued["颁奖回执"] != ""
        assert issued["颁发对象"] == "王飞人"

    def test_05_withdrawal_scoped_to_empty_event_only(self, fresh_store):
        """撤榜只影响失去全部有效成绩的赛项，其他赛项小组仍可确认奖项。"""
        from app.services.award import AwardService
        from app.services.match_slot import MatchSlotService
        from app.services.score_entry import ScoreEntryService
        from app.store import store

        self._withdraw_all_scores(store)

        # 男子100米已空榜，其奖项确认被拦截
        award_svc = AwardService()
        blocked_award = next(
            a for a in store.cross_read("award") if a.get("奖项名称") == self.AWARD_NAME
        )
        result, msg = award_svc.run_action(blocked_award["id"], "撤回记录")
        # 先把已确认奖项撤回再重新走确认，验证拦截
        assert result is not None
        recheck, block_msg = award_svc.run_action(blocked_award["id"], "确认奖项")
        assert recheck is None
        assert "撤榜回执" in block_msg

        # 另一条赛线：女子跳远补全赛程与成绩后奖项不受影响
        match_svc = MatchSlotService()
        slot, _ = match_svc.create_entry({
            "所属赛项": "女子跳远",
            "比赛时间": "2026-09-03",
            "对阵双方": "跳远决赛组",
            "场地名称": "田径场沙坑",
        })
        assert slot is not None
        published, pmsg = match_svc.run_action(slot["id"], "发布赛程")
        assert published is not None, pmsg

        score_svc = ScoreEntryService()
        sj, _ = score_svc.create_entry({
            "对应场次": "女子跳远",
            "参赛方": "赵跳跃",
            "得分": "6.80",
        })
        sj_done, sjmsg = score_svc.run_action(sj["id"], "录入成绩")
        assert sj_done is not None, sjmsg

        long_jump_award = next(
            a for a in store.cross_read("award") if a.get("奖项名称") == "女子跳远冠军"
        )
        ok, ok_msg = award_svc.run_action(long_jump_award["id"], "确认奖项")
        assert ok is not None, ok_msg
        assert ok["status"] == "已确认"

    def test_06_protest_freeze_also_finalizes_empty_board(self, fresh_store):
        """申诉成立冻结全部成绩时同样出具撤榜回执。"""
        from app.services.match_slot import MatchSlotService
        from app.services.protest import ProtestService
        from app.store import store

        match_svc = MatchSlotService()
        slot, _ = match_svc.create_entry({
            "所属赛项": self.EVENT,
            "比赛时间": "2026-09-01",
            "对阵双方": "申诉撤榜组",
            "场地名称": "主体育场",
            "裁判安排": "周裁判",
        })
        match_svc.run_action(slot["id"], "发布赛程")

        protest_svc = ProtestService()
        protest, _ = protest_svc.create_entry({
            "申诉方": "北京队",
            "争议场次": self.EVENT,
            "申诉理由": "成绩争议",
            "仲裁结果": "申诉成立，成绩无效",
        })
        protest_svc.run_action(protest["id"], "仲裁申诉")

        receipt = store.cross_read("board_withdrawal")
        assert len(receipt) == 1
        assert receipt[0]["关联赛项"] == self.EVENT
        assert f"申诉 {protest['id']} 成立" in receipt[0]["撤榜原因"]
        assert all(
            r.get("status") == "已撤回"
            for r in store.cross_read("ranking")
            if (r.get("计算依据") or "").strip() == self.EVENT
        )

    def test_07_duplicate_issuance_rejected_and_idempotent_withdrawal(self, fresh_store):
        """同一名次重复发奖被拦截；重复撤榜收尾幂等，只出一张回执。"""
        from app.services.award_issuance import AwardIssuanceService
        from app.services.score_entry import ScoreEntryService
        from app.store import store

        svc = AwardIssuanceService()
        first, _ = svc.create_entry({
            "关联赛项": self.EVENT, "奖项名称": self.AWARD_NAME, "颁发对象": "待定",
        })
        accepted, msg = svc.run_action(first["id"], "受理发奖")
        assert accepted is not None, msg

        second, _ = svc.create_entry({
            "关联赛项": self.EVENT, "奖项名称": self.AWARD_NAME, "颁发对象": "待定",
        })
        dup, dup_msg = svc.run_action(second["id"], "受理发奖")
        assert dup is None
        assert "不得重复发奖" in dup_msg

        # 幂等：分两条撤回成绩，最终只有一张撤榜回执
        score_svc = ScoreEntryService()
        scores = [
            s for s in store.cross_read("score_entry")
            if s.get("status") == "已确认"
            and (s.get("对应场次") or "").strip() == self.EVENT
        ]
        score_svc.run_action(scores[0]["id"], "撤回记录")
        score_svc.run_action(scores[1]["id"], "撤回记录")
        assert len(store.cross_read("board_withdrawal")) == 1

        # 已受理凭据在撤榜后仍可核发（与 test_03 一致的履行保证）
        issued, issue_msg = svc.run_action(first["id"], "核发颁奖")
        assert issued is not None, issue_msg
        assert issued["status"] == "已核发"

    def test_08_partial_withdrawal_recalculates_remaining_ranking(self, fresh_store):
        """只撤回部分成绩时排名详情立即按剩余有效成绩重算，不出撤榜回执。"""
        from app.services.score_entry import ScoreEntryService
        from app.store import store

        svc = ScoreEntryService()
        scores = [
            s for s in store.cross_read("score_entry")
            if s.get("status") == "已确认"
            and (s.get("对应场次") or "").strip() == self.EVENT
        ]
        result, msg = svc.run_action(scores[0]["id"], "撤回记录")
        assert result is not None, msg

        assert store.cross_read("board_withdrawal") == []
        active = [
            r for r in store.cross_read("ranking")
            if (r.get("计算依据") or "").strip() == self.EVENT
            and r.get("status") == "已确认"
        ]
        assert len(active) == 1
        assert active[0]["当前排名"] == "1"