"""官方活动提醒模块单测（uid 过滤 + 已开奖过滤 + 结构同构）。"""

import time
import unittest
from unittest import mock

import mihoyo_events as ev


def post(pid, subject, uid=ev.OFFICIAL_UID, days_ago=1):
    return {"post": {"post_id": pid, "subject": subject, "uid": uid,
                     "created_at": time.time() - days_ago * 86400}}


class EventTests(unittest.TestCase):
    def test_uid_filter(self):
        posts = [post("1", "【有奖活动】官方的"), post("2", "【有奖活动】别人的", uid="999")]
        data = {"retcode": 0, "data": {"posts": posts}}
        with mock.patch.object(ev, "http_json", return_value=data), \
                mock.patch.object(ev.time, "sleep"):
            items, _, _ = ev.collect_events(keywords=("【有奖活动】",))
        self.assertEqual([i["post_id"] for i in items], ["1"])
        self.assertEqual(items[0]["game"], "崩坏：星穹铁道")
        self.assertEqual(items[0]["type"], "官方活动")
        self.assertIn("sr/article/1", items[0]["url"])

    def test_ended_markers_filtered(self):
        posts = [post("1", "【有奖活动】进行中"), post("2", "【已开奖】结束了"),
                 post("3", "活动已过期"), post("4", "【已发放】完成了")]
        data = {"retcode": 0, "data": {"posts": posts}}
        with mock.patch.object(ev, "http_json", return_value=data), \
                mock.patch.object(ev.time, "sleep"):
            items, _, _ = ev.collect_events(keywords=("【有奖活动】",))
        self.assertEqual([i["post_id"] for i in items], ["1"])

    def test_fresh_hours_gate(self):
        posts = [post("old", "【有奖活动】老活动", days_ago=20),
                 post("new", "【有奖活动】新活动", days_ago=2)]
        data = {"retcode": 0, "data": {"posts": posts}}
        with mock.patch.object(ev, "http_json", return_value=data), \
                mock.patch.object(ev.time, "sleep"):
            items, _, _ = ev.collect_events(keywords=("【有奖活动】",))
        self.assertEqual([i["post_id"] for i in items], ["new"])

    def test_dedup_across_keywords(self):
        p = post("same", "【有奖活动】活动")
        with mock.patch.object(ev, "http_json",
                               return_value={"retcode": 0, "data": {"posts": [p]}}), \
                mock.patch.object(ev.time, "sleep"):
            items, _, _ = ev.collect_events(keywords=("【有奖活动】", "呜呜 有奖活动"))
        self.assertEqual(len(items), 1)


if __name__ == "__main__":
    unittest.main()
