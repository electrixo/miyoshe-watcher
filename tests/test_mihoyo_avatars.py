"""动态头像提醒模块的单测（关键词 B + 三游戏过滤 + 广告过滤 + 去重数据形态）。"""

import unittest
from unittest import mock

import mihoyo_codes as codes
import mihoyo_avatars as av


def post(pid, subject, gid, days_ago=1):
    return {"post": {"post_id": pid, "subject": subject, "game_id": gid,
                     "created_at": __import__("time").time() - days_ago * 86400}}


class AvatarTests(unittest.TestCase):
    def test_allowed_games_only(self):
        # 只保留原神(2)/星铁(6)/绝区零(8)；未定(4)/星布谷地(10)过滤
        posts = [post("1", "原神动态头像", 2), post("2", "星铁动态头像", 6),
                 post("3", "绝区零动态头像", 8), post("4", "未定动态头像", 4),
                 post("5", "星布谷地动态头像", 10)]
        data = {"retcode": 0, "data": {"posts": posts}}
        with mock.patch.object(av, "http_json", return_value=data), \
                mock.patch.object(av.time, "sleep"):
            alerts, fail, total = av.collect_alerts(keywords=("动态头像",))
        self.assertEqual(fail, 0)
        self.assertEqual({a["game"] for a in alerts},
                         {"原神", "崩坏：星穹铁道", "绝区零"})

    def test_no_ad_filter_keeps_official_activity(self):
        # 用户本意：含「动态头像」就提醒，标题带礼包/上新的官方活动帖也要保留
        posts = [post("1", "商城上新丨动态头像礼包活动", 8),
                 post("2", "以防你错过了动态头像", 8)]
        data = {"retcode": 0, "data": {"posts": posts}}
        with mock.patch.object(av, "http_json", return_value=data), \
                mock.patch.object(av.time, "sleep"):
            alerts, _, _ = av.collect_alerts(keywords=("动态头像",))
        self.assertEqual([a["post_id"] for a in alerts], ["1", "2"])

    def test_fresh_hours_gate(self):
        # 超过 14 天的老帖被过滤
        posts = [post("old", "老动态头像", 8, days_ago=20),
                 post("new", "新动态头像", 8, days_ago=2)]
        data = {"retcode": 0, "data": {"posts": posts}}
        with mock.patch.object(av, "http_json", return_value=data), \
                mock.patch.object(av.time, "sleep"):
            alerts, _, _ = av.collect_alerts(keywords=("动态头像",))
        self.assertEqual([a["post_id"] for a in alerts], ["new"])

    def test_dedup_across_keywords(self):
        # 同一个 post_id 在两个关键词都出现，只收一次
        p = post("same", "动态头像", 8)
        with mock.patch.object(av, "http_json", return_value={"retcode": 0, "data": {"posts": [p]}}), \
                mock.patch.object(av.time, "sleep"):
            alerts, _, _ = av.collect_alerts(keywords=("动态头像", "兑换动态头像"))
        self.assertEqual(len(alerts), 1)
        self.assertIn("url", alerts[0])
        self.assertIn("game", alerts[0])

    def test_failure_records_risk(self):
        # 头像搜索失败要写入 risk（与兑换码一致），便于风控统计
        risk = []
        with mock.patch.object(av, "http_json",
                               side_effect=RuntimeError("boom")), \
                mock.patch.object(av.time, "sleep"):
            alerts, fail, total = av.collect_alerts(keywords=("动态头像",), risk=risk)
        self.assertEqual((len(alerts), fail, total), (0, 1, 1))
        self.assertEqual(len(risk), 1)
        self.assertIn("头像搜索", risk[0]["source"])
        self.assertIsNone(risk[0]["retcode"])

    def test_nonzero_retcode_records_risk(self):
        risk = []
        with mock.patch.object(av, "http_json",
                               return_value={"retcode": 1034, "message": "captcha"}), \
                mock.patch.object(av.time, "sleep"):
            av.collect_alerts(keywords=("动态头像",), risk=risk)
        self.assertEqual(len(risk), 1)
        self.assertEqual(risk[0]["retcode"], 1034)


if __name__ == "__main__":
    unittest.main()
