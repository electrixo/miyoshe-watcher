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

    def test_question_titles_are_dropped(self):
        # 帖 80014570「挽昼的动态头像要怎么拿呀」每轮都搜到、永不推送，纯噪声
        posts = [post("1", "挽昼的动态头像要怎么拿呀", 8),
                 post("2", "可以兑换动态头像了", 8)]
        data = {"retcode": 0, "data": {"posts": posts}}
        with mock.patch.object(av, "http_json", return_value=data), \
                mock.patch.object(av.time, "sleep"):
            alerts, _, _ = av.collect_alerts(keywords=("动态头像",))
        self.assertEqual([a["post_id"] for a in alerts], ["2"])

    def test_question_filter_keeps_normal_notices(self):
        # 收紧不能误伤：这些全是有效提醒（含用户 12-10 提供的 5 个特征案例）
        keep = [
            "以防你错过了三「挽昼」动态头像",
            "（二编：活动已过期）蕾米埃尔动态头像来了，走过路过不要错过！",
            "白厄厨来锐评一下这个动态头像",
            "真·绝版！1币领「白厄」限定动态头像",
            "初代虚狩动态头像",
            "快去兑换这个动态头像！！",
            "别忘了兑换动态头像哦～",
            "可以兑换动态头像框啦",
            "3周年的白厄动态头像可以兑换了",
            "丹恒动态头像可以兑换啦！方式和动态图附上！",
            "兑换中心，换动态头像",
            "赢得动态头像！",
            "动态头像等你拿~",
            "动态头像，记得换",
        ]
        for t in keep:
            self.assertFalse(av.is_question_title(t), f"不该被过滤：{t}")

    def test_question_title_rules(self):
        ask = [
            "挽昼的动态头像要怎么拿呀",     # 疑问词
            "动态头像怎么获得？",           # 疑问词 + 问号
            "有没有动态头像的兑换码",       # 疑问词
            "求助：动态头像在哪换",         # 疑问词
            "这个动态头像还能拿吗",         # 的/吗 结尾
            "动态头像什么时候发呢",         # 呢 结尾
            "动态头像咋拿",                 # 咋
            "活动还有吗?",                  # 半角问号
        ]
        for t in ask:
            self.assertTrue(av.is_question_title(t), f"应被过滤：{t}")
        # 空标题不算提问（不能因为没标题就丢帖）
        self.assertFalse(av.is_question_title(""))
        self.assertFalse(av.is_question_title(None))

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
