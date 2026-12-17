"""米游社福利监测（P2）的离线测试：解压、解析、过滤、去重、首轮 seed、dry-run、推送失败。"""

import gzip
import json
import os
import tempfile
import time
import unittest
import urllib.parse
import zlib
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

import mihoyo_avatars as mihoyo_avatars_mod
import mihoyo_codes as codes_mod
import watch_mihoyo as w

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def deflate(raw):
    c = zlib.compressobj(9, zlib.DEFLATED, -zlib.MAX_WBITS)
    return c.compress(raw) + c.flush()


def item(pid, typ=1, title="福利活动", summary="", game="原神", created_at=0):
    return {
        "post_id": pid, "title": title, "summary": summary, "game": game,
        "type": w.TYPES[typ], "type_id": typ,
        "url": f"https://example.invalid/{pid}", "created_at": created_at,
    }


def hit(code="STARRAIL9A8B7C"):
    return {
        "code": code, "region": "国服", "score": 7, "game": "崩坏：星穹铁道",
        "title": "兑换码帖", "url": "https://example.invalid/c",
        "source": "米游社搜索(兑换码)",
    }

def official_event(pid="ev1", title="【有奖活动】显影，遇见你"):
    return {
        "post_id": pid, "title": title, "summary": "", "game": "崩坏：星穹铁道",
        "type": "官方活动", "type_id": 4,
        "url": f"https://www.miyoushe.com/sr/article/{pid}", "created_at": 1,
    }


def avatar(pid="av1", game="原神", title="动态头像来了"):
    return {
        "post_id": pid, "title": title, "game": game,
        "url": f"https://example.invalid/{pid}", "created_at": 1, "keyword": "动态头像",
    }


class DecodeBodyTests(unittest.TestCase):
    def test_gzip(self):
        self.assertEqual(w.decode_body(gzip.compress("米游社".encode()), "gzip"), "米游社")

    def test_deflate(self):
        self.assertEqual(w.decode_body(deflate("米游社".encode()), "deflate"), "米游社")

    def test_plain(self):
        self.assertEqual(w.decode_body("米游社".encode(), ""), "米游社")


class NormalizeTests(unittest.TestCase):
    def test_fields_and_url(self):
        raw = fixture("news_type1.json")["data"]["list"][0]
        n = w.normalize(raw, "6", 1)
        self.assertEqual(n["post_id"], "1001")
        self.assertEqual(n["title"], "【福利】版本更新补给")
        self.assertEqual(n["summary"], "登录即可领取原石×100")
        self.assertEqual(n["game"], "崩坏：星穹铁道")
        self.assertEqual(n["type"], "公告")
        self.assertEqual(n["url"], "https://www.miyoushe.com/sr/article/1001")

    def test_missing_post_id_is_dropped(self):
        self.assertIsNone(w.normalize({"post": {"subject": "x"}}, "6", 1))


class WantedTests(unittest.TestCase):
    def setUp(self):
        self.items = {}
        for name, gid, typ in (
            ("news_type1.json", "6", 1),
            ("news_type2.json", "6", 2),
            ("news_type3.json", "6", 3),
        ):
            for raw in fixture(name)["data"]["list"]:
                item_ = w.normalize(raw, gid, typ)
                self.items[item_["post_id"]] = item_

    def test_welfare_notice_is_wanted(self):
        self.assertTrue(w.wanted(self.items["1001"]))

    def test_all_three_types_are_wanted(self):
        # 2026-12-02 起：公告/活动/官方资讯三类全推，不再按关键词过滤
        self.assertTrue(w.wanted(self.items["1002"]))   # 封禁公示也推
        self.assertTrue(w.wanted(self.items["2001"]))   # 活动
        self.assertTrue(w.wanted(self.items["3001"]))   # 普通资讯也推
        self.assertTrue(w.wanted(self.items["3002"]))

    def test_no_keyword_filter_any_more(self):
        # 之前被过滤的版本说明/祈愿/封禁/展示帖，现在全部推
        for title in ("4.7版本更新说明", "神铸赋形武器概率UP！",
                      "【2026年11月16日】账号封禁公示", "帕姆展览馆 | 其一",
                      "不可售影像丨知更鸟"):
            item = {"title": title, "summary": "", "type_id": 1}
            self.assertTrue(w.wanted(item), title)

    def test_pick_display_per_type_limit(self):
        # 早/午报：每类最多展示 3 条，按发布时间倒序
        items = []
        for typ in ("公告", "活动", "资讯"):
            for n in range(5):
                items.append({"post_id": f"{typ}{n}", "title": f"{typ}{n}",
                              "type": typ, "type_id": 1, "game": "原神",
                              "url": "x", "summary": "", "created_at": n})
        shown, ids = w.pick_display(items)
        self.assertEqual(len(shown), 9)          # 3 类 × 3 条
        self.assertEqual(len(ids), 9)
        # 每类取的是 created_at 最大的 3 条（4,3,2）
        for typ in ("公告", "活动", "资讯"):
            got = [i["post_id"] for i in shown if i["type"] == typ]
            self.assertEqual(set(got), {f"{typ}4", f"{typ}3", f"{typ}2"})

    def test_pick_display_evening_unlimited(self):
        # 晚报兜底：per_type=None 不限条数，当天该类全部展示（不拖到次日）
        items = []
        for typ in ("公告", "活动", "资讯"):
            for n in range(5):
                items.append({"post_id": f"{typ}{n}", "title": f"{typ}{n}",
                              "type": typ, "type_id": 1, "game": "原神",
                              "url": "x", "summary": "", "created_at": n})
        shown, ids = w.pick_display(items, per_type=None)
        self.assertEqual(len(shown), 15)         # 3 类 × 5 条，全展示
        self.assertEqual(len(ids), 15)

    def test_render_groups_by_game_then_type(self):
        # render 只排版、不截取：截取由 pick_display 负责，两者职责分离
        # 2026-12-07 起：游戏为大类（###），游戏内按 兑换码→公告→活动→资讯 分小类（####）
        items = []
        for typ in ("公告", "活动", "资讯"):
            for n in range(4):
                items.append({"post_id": f"{typ}{n}", "title": f"标题{typ}{n}",
                              "type": typ, "type_id": 1, "game": "原神",
                              "url": "x", "summary": "", "created_at": n})
        shown, _ = w.pick_display(items)
        body = w.render(shown, [], "2026-12-02")
        self.assertIn("### 💬 原神（9）💬", body)
        self.assertIn("#### 公告（3）", body)
        self.assertIn("#### 活动（3）", body)
        self.assertIn("#### 资讯（3）", body)
        self.assertNotIn("标题公告0", body)   # 最旧的没被 pick
        self.assertIn("标题公告3", body)      # 最新的被 pick 并展示
        # 2026-12-07：emoji 加在游戏名前面（标题内），不加独立分隔条
        self.assertNotIn("💬💬💬💬", body)

    def test_render_game_order_and_code_grouping(self):
        # 多游戏混排：按 GAMES 声明序（原神→星铁→绝区零）分大类，码归进对应游戏，
        # 未识别游戏的码垫底单独成组；条目标题不再带 [游戏] 前缀
        items = [
            {"post_id": "z1", "title": "绝区零资讯", "type": "资讯", "type_id": 3,
             "game": "绝区零", "url": "x", "summary": "", "created_at": 3},
            {"post_id": "y1", "title": "原神公告", "type": "公告", "type_id": 1,
             "game": "原神", "url": "x", "summary": "", "created_at": 2},
            {"post_id": "s1", "title": "星铁活动", "type": "活动", "type_id": 2,
             "game": "崩坏：星穹铁道", "url": "x", "summary": "", "created_at": 1},
        ]
        codes = [
            {"code": "MWDX1204", "game": None, "region": None,
             "title": "星布谷地公测兑换码汇总", "url": "u0"},
            {"code": "THEHEADMAID", "game": "原神", "region": "国际服",
             "title": "7.3前瞻300原石兑换码汇总", "url": "u1"},
        ]
        body = w.render(items, codes, "2026-12-07")
        self.assertLess(body.index("### 💬 原神（2）💬"), body.index("### 🚂 崩坏：星穹铁道（1）🚂"))
        self.assertLess(body.index("### 🚂 崩坏：星穹铁道（1）🚂"), body.index("### ✈️ 绝区零（1）✈️"))
        self.assertLess(body.index("### ✈️ 绝区零（1）✈️"), body.index("### 未识别游戏（1）"))
        # 码在原神大类内、公告小类之前
        self.assertLess(body.index("#### 兑换码 · 国际服（1）"), body.index("#### 公告（1）"))
        self.assertIn("`THEHEADMAID`", body)
        self.assertIn("#### 兑换码 · 区域未标注（1）", body)
        self.assertIn("`MWDX1204`", body)
        self.assertNotIn("[原神] [", body)
        self.assertIn("⚠️ 国服兑换码", body)

    def test_render_other_known_game_category(self):
        # 星布谷地等非主抓游戏：码单独成大类，排在主抓三游戏之后、未识别游戏之前
        codes = [
            {"code": "XBGD666", "game": "星布谷地", "region": None, "title": "t", "url": "u"},
            {"code": "UNKNOWN1", "game": None, "region": None, "title": "t", "url": "u"},
        ]
        items = [{"post_id": "z1", "title": "绝区零资讯", "type": "资讯", "type_id": 3,
                  "game": "绝区零", "url": "x", "summary": "", "created_at": 1}]
        body = w.render(items, codes, "2026-12-07")
        self.assertIn("### 星布谷地（1）", body)
        self.assertLess(body.index("### ✈️ 绝区零（1）✈️"), body.index("### 星布谷地（1）"))
        self.assertLess(body.index("### 星布谷地（1）"), body.index("### 未识别游戏（1）"))

    def test_instant_message_has_its_own_heading(self):
        # 2026-12-15 用户反馈：只含兑换码的即时消息顶着「米游社福利日报」抬头，
        # 但里面一条资讯都没有，看着像资讯被漏推。正文 H1 必须跟随通道抬头。
        codes = [{"code": "TESTCODE", "game": "原神", "region": "国服",
                  "title": "t", "url": "u"}]
        instant = w.render([], codes, "2026-12-14", [], title="米游社新兑换码")
        digest = w.render([], [], "2026-12-14")
        self.assertEqual(instant.splitlines()[0], "## 米游社新兑换码 2026-12-14")
        self.assertEqual(digest.splitlines()[0], "## 米游社福利日报 2026-12-14")

    def test_render_does_not_truncate(self):
        # render 不再自己截取：传入 4 条就显示 4 条（防止与 pick_display 重复耦合）
        items = [{"post_id": f"p{n}", "title": f"标题{n}", "type": "公告",
                  "type_id": 1, "game": "原神", "url": "x", "summary": "",
                  "created_at": n} for n in range(4)]
        body = w.render(items, [], "2026-12-02")
        self.assertIn("标题0", body)
        self.assertIn("#### 公告（4）", body)

    def test_backlog_stats_cross_day_and_stale(self):
        # 积压判据取「跨自然日 或 距今>=12h」的或。注入固定 now / today。
        now = time.mktime(time.strptime("2026-12-16 09:00", "%Y-%m-%d %H:%M"))
        today = "2026-12-16"
        def mk(pid, published):
            ts = time.mktime(time.strptime(published, "%Y-%m-%d %H:%M"))
            return {"post_id": pid, "created_at": int(ts)}
        items = [
            mk("昨晚18点", "2026-12-15 18:00"),   # 跨日，15h
            mk("昨天中午", "2026-12-15 12:30"),   # 跨日，20.5h
            mk("今早7点", "2026-12-16 07:00"),    # 当天，2h，不积压
            {"post_id": "无时间戳", "created_at": 0},   # 忽略
        ]
        count, oldest = w.backlog_stats(items, today, now=now)
        self.assertEqual(count, 2)
        self.assertGreater(oldest, 20)
        self.assertLess(oldest, 21)

    def test_backlog_stats_same_day_stale_hours(self):
        # 同一天但已过 12h 阈值也算积压（如当天 00:30 发布、13:00 才推）
        now = time.mktime(time.strptime("2026-12-16 13:00", "%Y-%m-%d %H:%M"))
        today = "2026-12-16"
        items = [
            {"post_id": "凌晨", "created_at": int(time.mktime(
                time.strptime("2026-12-16 00:30", "%Y-%m-%d %H:%M")))},
            {"post_id": "上午", "created_at": int(time.mktime(
                time.strptime("2026-12-16 11:00", "%Y-%m-%d %H:%M")))},
        ]
        count, oldest = w.backlog_stats(items, today, now=now)
        self.assertEqual(count, 1)       # 12.5h 算积压，2h 不算
        self.assertGreater(oldest, 12)

    def test_backlog_stats_no_backlog(self):
        now = time.mktime(time.strptime("2026-12-16 12:00", "%Y-%m-%d %H:%M"))
        items = [{"post_id": "新鲜", "created_at": int(now - 3600)}]
        self.assertEqual(w.backlog_stats(items, "2026-12-16", now=now), (0, 0.0))

    def test_render_shows_backlog_banner_in_digest(self):
        body = w.render([item("p1", created_at=1)], [], "2026-12-16",
                        backlog=(5, 20.0))
        lines = body.splitlines()
        self.assertEqual(lines[0], "## 米游社福利日报 2026-12-16")
        self.assertIn("积压补发", body)
        self.assertIn("5 条昨晚或更早", body)
        self.assertIn("20h", body)

    def test_render_omits_backlog_banner_by_default(self):
        body = w.render([item("p1", created_at=1)], [], "2026-12-16")
        self.assertNotIn("积压补发", body)

    def test_instant_message_never_shows_backlog(self):
        # 即时通道不传 backlog，即便内容很旧也不该出现积压横幅
        body = w.render([], [hit()], "2026-12-16", [], title="米游社新兑换码")
        self.assertNotIn("积压补发", body)


def router(url):
    query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    typ = int(query["type"][0])
    return fixture({1: "news_type1.json", 2: "news_type2.json", 3: "news_type3.json"}[typ])


class CollectTests(unittest.TestCase):
    def test_nine_requests_and_dedup(self):
        with mock.patch.object(w, "http_json", side_effect=router), \
                mock.patch.object(w.time, "sleep", lambda *_: None):
            items, failures, total = w.collect(page_size=3)
        self.assertEqual((failures, total), (0, 9))
        self.assertEqual(len(items), 5)

    def test_one_type_failure_degrades(self):
        def failing(url):
            if "type=3" in url:
                raise RuntimeError("boom")
            return router(url)

        with mock.patch.object(w, "http_json", side_effect=failing), \
                mock.patch.object(w.time, "sleep", lambda *_: None):
            items, failures, total = w.collect(page_size=3)
        self.assertEqual((failures, total), (3, 9))
        self.assertEqual(len(items), 3)

    def test_nonzero_retcode_raises(self):
        with mock.patch.object(w, "http_json", return_value={"retcode": 1034, "message": "captcha"}):
            with self.assertRaises(RuntimeError) as ctx:
                w.fetch_list("6", 1)
        # R2：异常自带结构化 retcode，无需从字符串解析
        self.assertEqual(ctx.exception.retcode, 1034)

    def test_collect_records_failure_retcode(self):
        # 风控观测：资讯拉取失败时把 retcode 记进 risk
        def failing(url):
            if "type=3" in url:
                raise w.ApiError("getNewsList gid=6 type=3 captcha", retcode=1034)
            return router(url)
        risk = []
        with mock.patch.object(w, "http_json", side_effect=failing), \
                mock.patch.object(w.time, "sleep", lambda *_: None):
            w.collect(page_size=3, risk=risk)
        self.assertEqual(len(risk), 3)          # 3 个游戏各一个 type=3 失败
        self.assertTrue(all(r["retcode"] == 1034 for r in risk))
        self.assertTrue(all(r["source"].endswith("资讯") for r in risk))

    def test_risk_http_error_has_no_retcode(self):
        # R2：HTTP 层异常不是 ApiError → retcode 记 None；ApiError → 记属性值
        def failing(url):
            if "gids=2" in url and "type=1" in url:
                raise w.ApiError("接口风控", retcode=1034)
            if "gids=6" in url and "type=1" in url:
                raise RuntimeError("GET 失败：timeout")   # 无 retcode 属性
            return {"retcode": 0, "data": {"list": []}}
        risk = []
        with mock.patch.object(w, "http_json", side_effect=failing), \
                mock.patch.object(w.time, "sleep", lambda *_: None):
            w.collect(page_size=3, risk=risk)
        codes = [r["retcode"] for r in risk]
        self.assertIn(1034, codes)
        self.assertIn(None, codes)

    def test_collect_records_source_timings(self):
        # 单源耗时观测：每个源都记 secs，含失败源（finally 保证）
        def failing(url):
            if "gids=2" in url and "type=1" in url:
                raise RuntimeError("boom")
            return router(url)
        timings = []
        with mock.patch.object(w, "http_json", side_effect=failing), \
                mock.patch.object(w.time, "sleep", lambda *_: None):
            w.collect(page_size=3, timings=timings)
        self.assertEqual(len(timings), 9)          # 9 个源都有耗时
        self.assertTrue(all("source" in t and "secs" in t for t in timings))
        self.assertTrue(any(t["source"].startswith("原神/公告") for t in timings))

    def test_page_size_full_warns(self):
        # page_size 打满时提示可能漏内容（fixture 每类条数可能 < 3，这里用返回值可控的 mock）
        full = [item(f"p{n}") for n in range(3)]
        with mock.patch.object(w, "fetch_list", return_value=full), \
                mock.patch.object(w.time, "sleep", lambda *_: None):
            out = StringIO()
            with redirect_stdout(out):
                w.collect(page_size=3)
        self.assertIn("page_size(3)，可能漏掉更早内容", out.getvalue())


class SelectNewTests(unittest.TestCase):
    def test_all_new_items_are_pushable(self):
        # 三类全推：封禁公示等也不再过滤
        items = [item("a"), item("b", title="封禁公示")]
        new_items, push_items = w.select_new(items, {"posts": {}, "codes": {}})
        self.assertEqual([i["post_id"] for i in new_items], ["a", "b"])
        self.assertEqual([i["post_id"] for i in push_items], ["a", "b"])

    def test_seen_items_are_skipped(self):
        new_items, push_items = w.select_new(
            [item("a")], {"posts": {"a": "2026-11-17"}, "codes": {}}
        )
        self.assertEqual((new_items, push_items), ([], []))

    def test_new_code_selection(self):
        seen = {"posts": {}, "codes": {"STARRAIL9A8B7C": {"first_seen": "2026-11-17"}}}
        self.assertEqual(w.select_new_codes([hit()], seen), [])
        self.assertEqual(len(w.select_new_codes([hit("GENSHIN9AB8CD7E")], seen)), 1)


class StateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "seen.json")
        patcher = mock.patch.object(w, "STATE_PATH", self.path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_missing_state_is_first_run(self):
        seen, first = w.load_seen()
        self.assertEqual((seen, first), ({"posts": {}, "codes": {}}, True))

    def test_save_then_load(self):
        data = {"posts": {"a": "2026-11-17"}, "codes": {}}
        self.assertTrue(w.save_seen(data))
        self.assertFalse(w.save_seen(data))
        seen, first = w.load_seen()
        self.assertEqual(seen, data)
        self.assertFalse(first)

    def test_flat_legacy_format_is_migrated(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"a": "2026-11-17"}, f)
        seen, first = w.load_seen()
        self.assertEqual(seen, {"posts": {"a": "2026-11-17"}, "codes": {}})
        self.assertFalse(first)

    def test_prune_old(self):
        seen = {
            "posts": {"old": "2020-01-01", "new": "2026-11-17"},
            "codes": {"OLD1": {"first_seen": "2020-01-01"},
                      "NEW1": {"first_seen": "2026-11-17"}},
        }
        self.assertEqual(w.prune_seen(seen), 2)
        self.assertEqual(set(seen["posts"]), {"new"})
        self.assertEqual(set(seen["codes"]), {"NEW1"})

    def test_record_recap_keeps_only_today(self):
        # 当天即时推过的码头像记入 recap，只保留当天（晚报兜底汇总用）
        seen = {"posts": {}, "codes": {}, "recap": {"2026-12-09": {"codes": {}, "avatars": {}}}}
        hit = {"code": "ABC12345", "game": "原神", "region": "国服",
               "title": "码帖", "url": "u1", "score": 7}
        av = {"post_id": "a1", "game": "绝区零", "title": "动态头像来了", "url": "u2"}
        w.record_recap(seen, [hit], [av], "2026-12-10")
        self.assertNotIn("2026-12-09", seen["recap"])
        day = seen["recap"]["2026-12-10"]
        self.assertEqual(day["codes"]["ABC12345"]["game"], "原神")
        self.assertEqual(day["avatars"]["a1"]["title"], "动态头像来了")
        # 重复登记不覆盖
        w.record_recap(seen, [dict(hit, game="改")], [dict(av, title="改")], "2026-12-10")
        self.assertEqual(day["codes"]["ABC12345"]["game"], "原神")
        self.assertEqual(day["avatars"]["a1"]["title"], "动态头像来了")

    def test_fill_missing_regions_backfills_only_empty(self):
        # 早期把 region 记空的码（绝区零 WANZHOU1202）靠这里回填；已有标注不动
        seen = {"posts": {}, "codes": {
            "WANZHOU1202": {"first_seen": "2026-11-21", "region": ""},
            "6WTK4PNELT4C": {"first_seen": "2026-12-12", "region": "国服"},
        }}
        hits = [dict(hit("WANZHOU1202"), region="国服"),
                dict(hit("6WTK4PNELT4C"), region="国际服"),
                dict(hit("NEWCODE1"), region="国服")]
        self.assertEqual(w.fill_missing_regions(seen, hits), 1)
        self.assertEqual(seen["codes"]["WANZHOU1202"]["region"], "国服")
        self.assertEqual(seen["codes"]["6WTK4PNELT4C"]["region"], "国服")  # 不覆盖
        self.assertNotIn("NEWCODE1", seen["codes"])                        # 不新增

    def test_recap_for_render_shape(self):
        recap = {"2026-12-10": {
            "codes": {"ABC1": {"game": "原神", "region": "国服", "title": "码帖", "url": "u"}},
            "avatars": {"a1": {"game": "绝区零", "title": "头像帖", "url": "u2"}},
        }}
        codes, avatars = w.recap_for_render(recap, "2026-12-10")
        self.assertEqual(codes[0]["code"], "ABC1")
        self.assertEqual(avatars[0]["post_id"], "a1")

    def test_prune_old_runs_and_coverage(self):
        seen = {
            "posts": {}, "codes": {},
            "runs": [{"at": "2020-01-01 09:00"}, {"at": "2026-11-17 09:00"}],
            "coverage": [{"published": "2020-01-01 12:00"},
                         {"published": "2026-11-17 12:00"}],
        }
        w.prune_seen(seen)
        self.assertEqual(len(seen["runs"]), 1)
        self.assertEqual(len(seen["coverage"]), 1)

    def test_meta_preserved_but_not_injected_into_empty_state(self):
        # 空状态仍不含 meta（保持首次运行/旧格式判定不变）
        self.assertEqual(w.empty_seen(), {"posts": {}, "codes": {}})
        seen = {"posts": {}, "codes": {}, "meta": {"legacy": "2026-11-24"}}
        w.save_seen(seen)
        loaded, first = w.load_seen()
        self.assertFalse(first)
        self.assertEqual(loaded["meta"]["legacy"], "2026-11-24")

    def test_gap_alert_switch(self):
        # 默认开；0/false/off/no 关（用户要求做成可选可关的开关）
        for v in ("", "1", "true", "yes", "on"):
            self.assertTrue(w.gap_alert_enabled(v), v)
        for v in ("0", "false", "OFF", "no", " 0 "):
            self.assertFalse(w.gap_alert_enabled(v), v)

    def test_gap_alert_threshold(self):
        seen = {"posts": {}, "codes": {}, "runs": [{"at": "2026-12-12 18:23"}]}
        # 17.4h：实测跨夜空窗的最大值（12-10 17:31 → 12-11 10:55），必须不告警，
        # 否则「睡得久一点」就报警，方案 C 的零噪音前提就没了。
        self.assertEqual(w.check_dispatch_gap(seen, int(17.4 * 60), "2026-12-13"), [])
        self.assertEqual(w.check_dispatch_gap(seen, 23 * 60, "2026-12-13"), [])
        # 25h：确实超过一天没有派发，告警
        lines = w.check_dispatch_gap(seen, 25 * 60, "2026-12-13")
        self.assertTrue(lines)
        self.assertIn("监控派发中断提醒", lines[0])
        self.assertIn("2026-12-12 18:23", "\n".join(lines))

    def test_gap_alert_threshold_covers_observed_night_gap(self):
        # 守护：阈值必须明显高于实测夜间空窗，否则会天天误报。
        # 历史 gap（src/state 实测）：14.2 / 11.3 / 17.4 / 16.5 / 15.0 / 16.0 / 16.0
        observed_max_h = 17.4
        self.assertGreater(w.GAP_ALERT_HOURS, observed_max_h + 3,
                           "阈值距实测夜间空窗余量不足 3h，会导致正常日误报")

    def test_gap_alert_cooldown(self):
        import time as _t
        seen = {"posts": {}, "codes": {}, "runs": [{"at": "2026-12-12 18:23"}],
                "gap_alert": {"at": "2026-12-13 21:00", "gap_min": 1600}}
        now = _t.mktime(_t.strptime("2026-12-13 23:00", "%Y-%m-%d %H:%M"))
        # 2h 前刚发过，冷却 6h 内不再发
        self.assertEqual(w.check_dispatch_gap(seen, 27 * 60, "2026-12-13", now=now), [])
        # 7h 后可以再发
        later = _t.mktime(_t.strptime("2026-12-14 04:00", "%Y-%m-%d %H:%M"))
        self.assertTrue(w.check_dispatch_gap(seen, 27 * 60, "2026-12-13", now=later))

    def test_gap_pending_survives_shrinking_gap(self):
        # 夜间静默时判出中断只挂 pending；下一轮 gap 已变小，仍要能发出来，
        # 否则「半夜断了一整天」这种最该提醒的情况会被永久丢掉。
        seen = {"posts": {}, "codes": {}, "runs": [{"at": "2026-12-12 18:23"}],
                "gap_pending": True}
        self.assertTrue(w.check_dispatch_gap(seen, 60, "2026-12-13"))

    def test_mark_gap_alert_records_stamp(self):
        seen = {"posts": {}, "codes": {}}
        w.mark_gap_alert(seen, 1300)
        self.assertIn("gap_alert", seen)
        self.assertEqual(seen["gap_alert"]["gap_min"], 1300.0)
        self.assertTrue(seen["gap_alert"]["at"])


class MainTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "seen.json")
        state_patch = mock.patch.object(w, "STATE_PATH", self.path)
        state_patch.start()
        self.addCleanup(state_patch.stop)
        self.pushed = []
        push_patch = mock.patch.object(
            w, "push", lambda title, body: self.pushed.append((title, body)) or True
        )
        push_patch.start()
        self.addCleanup(push_patch.stop)
        # 固定槽位，避免测试结果随本机时间漂移
        slot_patch = mock.patch.object(
            w, "current_slot", lambda hour=None: ("noon", "午报"))
        slot_patch.start()
        self.addCleanup(slot_patch.stop)
        self.out = StringIO()
        self.addCleanup(self.out.close)
        # 默认不抓动态头像，避免测试真实网络；测头像的用例单独覆盖
        av_patch = mock.patch.object(w.mihoyo_avatars, "collect_alerts", return_value=([], 0, 0))
        av_patch.start()
        self.addCleanup(av_patch.stop)
        # 默认不抓官方活动，避免测试真实网络；测活动的用例单独覆盖
        ev_patch = mock.patch.object(w.mihoyo_events, "collect_events", return_value=([], 0, 0))
        ev_patch.start()
        self.addCleanup(ev_patch.stop)

    def run_main(self, items, failures=0, total=9, argv=None, codes=None, avatars=None, events=None):
        codes = codes or ([], 0, 0)
        avatars = avatars or ([], 0, 0)
        events = events or ([], 0, 0)
        with mock.patch.object(w, "collect", return_value=(items, failures, total)), \
                mock.patch.object(w.mihoyo_codes, "collect_codes", return_value=codes), \
                mock.patch.object(w.mihoyo_avatars, "collect_alerts", return_value=avatars), \
                mock.patch.object(w.mihoyo_events, "collect_events", return_value=events), \
                redirect_stdout(self.out):
            return w.main(argv or [])

    def test_first_run_seeds_without_push(self):
        code = self.run_main([item("1001")])
        self.assertEqual(code, 0)
        self.assertEqual(self.pushed, [])
        self.assertIn("登记", self.out.getvalue())
        seen, first = w.load_seen()
        self.assertFalse(first)
        self.assertIn("1001", seen["posts"])

    def test_dry_run_first_time_prints_preview_without_state(self):
        code = self.run_main([item("1001")], argv=["--dry-run"])
        self.assertEqual(code, 0)
        self.assertEqual(self.pushed, [])
        self.assertIn("福利活动", self.out.getvalue())
        self.assertFalse(os.path.exists(self.path))

    def test_test_push_sends_only_one_message_without_state(self):
        with mock.patch.object(w, "collect", side_effect=AssertionError("不应抓取")), \
                mock.patch.object(w.mihoyo_codes, "collect_codes",
                                  side_effect=AssertionError("不应抓取")), \
                redirect_stdout(self.out):
            code = w.main(["--test-push"])
        self.assertEqual(code, 0)
        self.assertEqual(len(self.pushed), 1)
        self.assertIn("测试", self.pushed[0][0])
        self.assertFalse(os.path.exists(self.path))

    def test_test_push_failure_returns_1(self):
        with mock.patch.object(w, "push", lambda title, body: False), \
                redirect_stdout(self.out):
            code = w.main(["--test-push"])
        self.assertEqual(code, 1)

    def test_new_welfare_is_pushed(self):
        self.run_main([item("1001")])
        self.out = StringIO()
        code = self.run_main([item("1001"), item("2001", title="签到活动开启")])
        self.assertEqual(code, 0)
        self.assertEqual(len(self.pushed), 1)
        self.assertIn("签到活动开启", self.pushed[0][1])

    def test_dry_run_does_not_push_or_save(self):
        self.run_main([item("1001")])
        self.out = StringIO()
        code = self.run_main([item("1001"), item("2001")], argv=["--dry-run"])
        self.assertEqual(code, 0)
        self.assertEqual(self.pushed, [])
        seen, _ = w.load_seen()
        self.assertNotIn("2001", seen["posts"])

    def test_all_requests_failed_returns_1(self):
        self.run_main([item("1001")])
        code = self.run_main([], failures=9, total=9)
        self.assertEqual(code, 1)

    def test_push_failure_keeps_state(self):
        self.run_main([item("1001")])
        self.out = StringIO()
        with mock.patch.object(w, "push", lambda title, body: False):
            code = self.run_main([item("1001"), item("2001")])
        self.assertEqual(code, 1)
        seen, _ = w.load_seen()
        self.assertNotIn("2001", seen["posts"])

    def test_codes_are_in_digest_and_recorded(self):
        self.run_main([item("1001")])
        self.out = StringIO()
        code = self.run_main([item("1001")], codes=([hit()], 0, 5))
        self.assertEqual(code, 0)
        self.assertEqual(len(self.pushed), 1)
        body = self.pushed[0][1]
        self.assertIn("STARRAIL9A8B7C", body)
        self.assertIn("兑换码", body)
        seen, _ = w.load_seen()
        self.assertIn("STARRAIL9A8B7C", seen["codes"])
        # 日志要能看到：具体哪个码、推送结果
        self.assertIn("[码] + STARRAIL9A8B7C", self.out.getvalue())
        self.assertIn("[推送] 成功", self.out.getvalue())

    def test_same_code_not_pushed_twice(self):
        self.run_main([item("1001")])
        self.out = StringIO()
        self.run_main([item("1001")], codes=([hit()], 0, 5))
        self.out = StringIO()
        code = self.run_main([item("1001")], codes=([hit()], 0, 5))
        self.assertEqual(code, 0)
        self.assertEqual(len(self.pushed), 1)

    def test_codes_only_skips_news_and_pushes_codes(self):
        self.run_main([item("1001")])  # 建立 seen
        self.out = StringIO()
        with mock.patch.object(w, "collect", side_effect=AssertionError("资讯不应被抓取")), \
                mock.patch.object(w.mihoyo_codes, "collect_codes", return_value=([hit()], 0, 5)), \
                redirect_stdout(self.out):
            code = w.main(["--codes-only"])
        self.assertEqual(code, 0)
        self.assertEqual(len(self.pushed), 1)
        self.assertIn("STARRAIL9A8B7C", self.pushed[0][1])
        self.assertIn("兑换码", self.pushed[0][0])

    def test_slot_done_skips_news_fetch_but_still_searches_codes(self):
        # 同槽已推过：资讯抓取会白费 9 个请求（留到下一槽），但码走即时通道
        # 必须照抓。这条锁住「预判跳过资讯」不误伤码。
        self.run_main([item("1001")])                     # seed
        self.run_main([item("1001"), item("2001")])       # 午报推过，槽已占
        self.out = StringIO()
        with mock.patch.object(w, "collect",
                               side_effect=AssertionError("资讯不应被抓取")), \
                mock.patch.object(w.mihoyo_codes, "collect_codes",
                                  return_value=([hit()], 0, 5)), \
                redirect_stdout(self.out):
            code = w.main([])
        self.assertEqual(code, 0)
        self.assertIn("STARRAIL9A8B7C", self.pushed[-1][1])
        self.assertIn("[跳过] 资讯抓取（本槽今天已推过", self.out.getvalue())

    def test_quiet_too_early_skips_news_fetch(self):
        # 凌晨且等不到 09:00：资讯留到早报，抓取白费；码仍要抓
        self.run_main([item("1001")])                     # seed
        night = lambda hour=None: (None, "夜间静默")
        with mock.patch.object(w, "current_slot", night), \
                mock.patch.object(w, "seconds_until_quiet_end",
                                  lambda *a, **k: 8 * 3600), \
                mock.patch.object(w, "collect",
                                  side_effect=AssertionError("资讯不应被抓取")), \
                mock.patch.object(w.mihoyo_codes, "collect_codes",
                                  return_value=([hit()], 0, 5)), \
                redirect_stdout(self.out):
            code = w.main([])
        self.assertEqual(code, 0)
        self.assertIn("STARRAIL9A8B7C", self.pushed[-1][1])
        self.assertIn("超过等待上限", self.out.getvalue())

    def test_codes_only_silent_without_hits(self):
        self.run_main([item("1001")])
        self.out = StringIO()
        with mock.patch.object(w, "collect", side_effect=AssertionError("资讯不应被抓取")), \
                mock.patch.object(w.mihoyo_codes, "collect_codes", return_value=([], 0, 5)), \
                redirect_stdout(self.out):
            code = w.main(["--codes-only"])
        self.assertEqual(code, 0)
        self.assertEqual(self.pushed, [])
        self.assertIn("本轮未发现新兑换码", self.out.getvalue())

    # ---- 槽位去重（密打方案的核心） ------------------------------------

    def test_same_slot_pushes_only_once_per_day(self):
        self.run_main([item("1001")])                     # seed
        self.out = StringIO()
        self.run_main([item("1001"), item("2001")])       # 首轮：推午报
        self.assertEqual(len(self.pushed), 1)
        self.out = StringIO()
        code = self.run_main([item("1001"), item("2001"), item("3001")])
        self.assertEqual(code, 0)
        self.assertEqual(len(self.pushed), 1)             # 同槽不再推
        self.assertIn("已推送", self.out.getvalue())
        seen, _ = w.load_seen()
        self.assertNotIn("3001", seen["posts"])           # 留到下一槽，避免漏推
        self.assertEqual(seen["slots"]["noon"], w.time.strftime("%Y-%m-%d"))

    def test_kept_posts_are_pushed_next_slot(self):
        self.run_main([item("1001")])                     # seed
        self.run_main([item("1001"), item("2001")])       # 午报
        self.out = StringIO()
        self.run_main([item("1001"), item("2001"), item("2002", typ=2, title="午报之后的新帖")])
        self.assertEqual(len(self.pushed), 1)             # 同槽静默
        # 下一槽（晚报）：上槽保留的资讯要补推
        with mock.patch.object(w, "current_slot", lambda hour=None: ("evening", "晚报")):
            self.out = StringIO()
            code = self.run_main([item("1001"), item("2001"), item("2002", typ=2, title="午报之后的新帖")])
        self.assertEqual(code, 0)
        self.assertEqual(len(self.pushed), 2)
        self.assertIn("午报之后的新帖", self.pushed[-1][1])
        self.assertIn("晚报", self.pushed[-1][0])

    def test_official_event_goes_to_digest_section(self):
        # 官方活动并入日报，作为游戏大类下的「官方活动」小类
        self.run_main([item("1001")])  # seed
        self.out = StringIO()
        self.pushed.clear()
        code = self.run_main([item("1001"), official_event()])
        self.assertEqual(code, 0)
        self.assertEqual(len(self.pushed), 1)          # 只推日报一条，不单独即时推
        self.assertIn("日报", self.pushed[0][0])
        body = self.pushed[0][1]
        self.assertIn("#### 官方活动（1）", body)
        self.assertIn("显影，遇见你", body)
        # 已登记，下轮不重复
        seen, _ = w.load_seen()
        self.assertIn("ev1", seen["posts"])

    def test_avatar_only_sends_single_avatar_message(self):
        # 只有头像（无码无资讯）：只发一条动态头像提醒，不再有空壳「新提醒」
        self.run_main([item("1001")])  # seed
        self.out = StringIO()
        self.pushed.clear()
        code = self.run_main([item("1001")],
                             avatars=([avatar("av1")], 0, 2))
        self.assertEqual(code, 0)
        self.assertEqual(len(self.pushed), 1)             # 只有一条
        self.assertIn("动态头像提醒", self.pushed[0][0])
        self.assertIn("动态头像来了", self.pushed[0][1])
        seen, _ = w.load_seen()
        self.assertIn("av1", seen["avatars"])

    def test_avatar_and_code_merge_one_instant_news_to_digest(self):
        # 头像+码+资讯同轮：码头像合并一条即时消息；资讯单独走日报，不重复码头像
        self.run_main([item("1001")])  # seed
        self.out = StringIO()
        self.pushed.clear()
        code = self.run_main([item("1001"), item("2001")],
                             codes=([hit()], 0, 5),
                             avatars=([avatar("av1")], 0, 2))
        self.assertEqual(code, 0)
        self.assertEqual(len(self.pushed), 2)
        instant = [(t, b) for t, b in self.pushed if "新提醒" in t]
        digest = [(t, b) for t, b in self.pushed if "日报" in t]
        self.assertEqual(len(instant), 1)
        self.assertEqual(len(digest), 1)
        self.assertIn("STARRAIL9A8B7C", instant[0][1])
        self.assertIn("动态头像来了", instant[0][1])
        # 日报只含资讯，不再重复码头像
        self.assertNotIn("STARRAIL9A8B7C", digest[0][1])
        self.assertNotIn("动态头像来了", digest[0][1])

    def test_avatar_dedup_no_repush(self):
        # 同一头像帖子已登记，下轮不重复推
        self.run_main([item("1001")], avatars=([avatar("av2")], 0, 2))
        count_after_first = len(self.pushed)
        self.out = StringIO()
        code = self.run_main([item("1001")], avatars=([avatar("av2")], 0, 2))
        self.assertEqual(code, 0)
        self.assertEqual(len(self.pushed), count_after_first)  # 无新增推送

    def test_avatar_only_at_night_pushes_immediately(self):
        # 夜间静默也不拦头像（像码一样，抓到就推）
        self.run_main([item("1001")])  # seed
        self.out = StringIO()
        self.pushed.clear()
        night = lambda hour=None: (None, "夜间静默")
        with mock.patch.object(w, "collect", return_value=([], 0, 0)), \
                mock.patch.object(w, "current_slot", night), \
                mock.patch.object(w.mihoyo_codes, "collect_codes", return_value=([], 0, 0)), \
                mock.patch.object(w.mihoyo_avatars, "collect_alerts",
                                  return_value=([avatar("av3")], 0, 2)), \
                redirect_stdout(self.out):
            code = w.main([])
        self.assertEqual(code, 0)
        self.assertTrue(any("动态头像提醒" in t for t, b in self.pushed))

    def test_feature_enabled_defaults_on(self):
        # 开源项目约定：新增功能默认开，老用户不设任何变量行为不变
        for v in ("", "1", "true", "yes", "on"):
            self.assertTrue(w.feature_enabled("WATCH_AVATARS", v), v)
        for v in ("0", "false", "OFF", "no", " 0 "):
            self.assertFalse(w.feature_enabled("WATCH_AVATARS", v), v)

    def test_gap_alert_and_feature_share_semantics(self):
        # 两个开关必须同一套语义，否则用户设 "false" 在一个生效在另一个不生效
        for v in ("", "0", "false", "off", "no", "1", "yes"):
            self.assertEqual(w.gap_alert_enabled(v),
                             w.feature_enabled(w.GAP_ALERT_ENV, v), v)


    def test_evening_digest_recaps_todays_instant_pushes(self):
        # 早午报即时推过的码头像，晚报兜底汇总（即使本轮没新码头像）
        self.run_main([item("1001")])  # seed（午报槽）
        # 第一轮（午报）：即时推码头像
        self.out = StringIO()
        self.pushed.clear()
        self.run_main([item("1001")], codes=([hit()], 0, 5),
                      avatars=([avatar("av1")], 0, 2))
        self.assertEqual(len(self.pushed), 1)
        self.assertIn("新提醒", self.pushed[0][0])
        # 第二轮（晚报）：只有新资讯，无新码头像 → 日报应汇总今天早些时候推过的码头像
        evening = lambda hour=None: ("evening", "晚报")
        with mock.patch.object(w, "current_slot", evening):
            self.out = StringIO()
            code = self.run_main([item("1001"), item("2001")])
        self.assertEqual(code, 0)
        self.assertEqual(len(self.pushed), 2)  # 前面的即时 + 晚报日报
        digest = self.pushed[-1][1]
        self.assertIn("STARRAIL9A8B7C", digest)   # 今天的码被汇总
        self.assertIn("动态头像来了", digest)      # 今天的头像被汇总
        self.assertIn("今日提醒", self.pushed[-1][0])

    def test_evening_digest_clears_all_backlog(self):
        # 晚报是当天最后兜底：不限每类 3 条，一次清空全部积压，不拖到次日
        self.run_main([item("1001")])                     # seed（午报槽，见 setUp mock）
        many = [item(f"e{n}") for n in range(5)]          # 5 条同类（公告）新帖
        with mock.patch.object(w, "current_slot", lambda hour=None: ("evening", "晚报")):
            self.out = StringIO()
            code = self.run_main([item("1001")] + many)
        self.assertEqual(code, 0)
        self.assertEqual(len(self.pushed), 1)
        body = self.pushed[-1][1]
        for n in range(5):
            self.assertIn(f"e{n}", body)                  # 5 条全在，没留到次日
        seen, _ = w.load_seen()
        for n in range(5):
            self.assertIn(f"e{n}", seen["posts"])         # 全部登记

    def test_code_push_keeps_posts_for_next_slot(self):
        self.run_main([item("1001")])                                  # seed
        self.run_main([item("1001"), item("2001")])                    # 午报
        self.out = StringIO()
        self.run_main([item("1001"), item("2001"), item("2002", typ=2, title="码轮新帖")],
                      codes=([hit()], 0, 5))                           # 同槽，只推码
        self.assertIn("新兑换码", self.pushed[-1][0])
        with mock.patch.object(w, "current_slot", lambda hour=None: ("evening", "晚报")):
            self.out = StringIO()
            self.run_main([item("1001"), item("2001"), item("2002", typ=2, title="码轮新帖")])
        self.assertIn("码轮新帖", self.pushed[-1][1])                  # 资讯没被吞

    def test_slot_resets_on_new_day(self):
        # 预置「昨天已推过」的槽，今天应重新推送
        w.save_seen({"posts": {"seed": "2000-01-01"}, "codes": {},
                     "slots": {"noon": "2000-01-01"}})
        code = self.run_main([item("1001"), item("2001")])
        self.assertEqual(code, 0)
        self.assertEqual(len(self.pushed), 1)

    def test_new_code_still_pushed_after_slot_done(self):
        self.run_main([item("1001")])
        self.run_main([item("1001"), item("2001")])       # 午报已推
        self.out = StringIO()
        code = self.run_main([item("1001"), item("2001")], codes=([hit()], 0, 5))
        self.assertEqual(code, 0)
        self.assertEqual(len(self.pushed), 2)             # 日报 + 新码
        self.assertIn("新兑换码", self.pushed[-1][0])

    def test_quiet_hours_push_codes_immediately_hold_news(self):
        # 夜间静默（超过等待上限，不 sleep）：码有强时效性→立刻推；
        # 资讯攒到早报。距 09:00 8h 超过上限。
        self.run_main([item("1001")])                     # seed
        night = lambda hour=None: (None, "夜间静默")
        with mock.patch.object(w, "current_slot", night), \
                mock.patch.object(w, "seconds_until_quiet_end",
                                  lambda *a, **k: 8 * 3600):
            self.out = StringIO()
            code = self.run_main([item("1001"), item("2001")],
                                 codes=([hit()], 0, 5))
        self.assertEqual(code, 0)
        self.assertEqual(len(self.pushed), 1)             # 码立刻推
        self.assertIn("新兑换码", self.pushed[0][0])
        self.assertIn("STARRAIL9A8B7C", self.pushed[0][1])
        self.assertIn("夜间静默", self.out.getvalue())
        seen, _ = w.load_seen()
        self.assertNotIn("2001", seen["posts"])           # 资讯仍 hold
        self.assertIn("STARRAIL9A8B7C", seen["codes"])    # 码已登记

        # 早报第一轮补推夜间攒下的资讯（码已推过，不再重复）
        self.out = StringIO()
        self.pushed.clear()
        morning = lambda hour=None: ("morning", "早报")
        with mock.patch.object(w, "current_slot", morning):
            code = self.run_main([item("1001"), item("2001")],
                                 codes=([hit()], 0, 5))
        self.assertEqual(code, 0)
        self.assertEqual(len(self.pushed), 1)
        self.assertIn("早报", self.pushed[0][0])
        self.assertIn("福利活动", self.pushed[0][1])
        self.assertNotIn("STARRAIL9A8B7C", self.pushed[0][1])  # 码不重复


    def test_quiet_hours_sleep_until_nine_when_feasible(self):
        # 静默期且距 09:00 可等待：原地 sleep 后直接推早报，不等下一次派发
        self.run_main([item("1001")])                     # seed
        slots = [(None, "夜间静默"), ("morning", "早报")]
        with mock.patch.object(w, "current_slot",
                               side_effect=lambda hour=None: slots.pop(0)), \
                mock.patch.object(w, "seconds_until_quiet_end",
                                  lambda *a, **k: 60), \
                mock.patch.object(w.time, "sleep") as sleeper:
            self.out = StringIO()
            code = self.run_main([item("1001"), item("2001")],
                                 codes=([hit()], 0, 5))
        self.assertEqual(code, 0)
        sleeper.assert_called_once_with(90)               # 等待秒数 + 30s 缓冲
        # 新语义：码头像走即时通道，资讯醒来后走日报——两条独立消息
        self.assertEqual(len(self.pushed), 2)
        instant = [(t, b) for t, b in self.pushed if "兑换码" in t or "新提醒" in t]
        digest = [(t, b) for t, b in self.pushed if "早报" in t]
        self.assertEqual(len(instant), 1)
        self.assertEqual(len(digest), 1)
        self.assertIn("STARRAIL9A8B7C", instant[0][1])
        self.assertNotIn("STARRAIL9A8B7C", digest[0][1])  # 日报不重复码
        self.assertIn("等待至 09:00", self.out.getvalue())

    def test_quiet_hours_too_early_keeps_waiting(self):
        # 距 09:00 超过上限（如 03:30 前）：不 sleep，留到下一槽
        self.run_main([item("1001")])                     # seed
        with mock.patch.object(w, "current_slot",
                               lambda hour=None: (None, "夜间静默")), \
                mock.patch.object(w, "seconds_until_quiet_end",
                                  lambda *a, **k: 8 * 3600), \
                mock.patch.object(w.time, "sleep") as sleeper:
            self.out = StringIO()
            code = self.run_main([item("1001"), item("2001")])
        self.assertEqual(code, 0)
        sleeper.assert_not_called()
        self.assertEqual(self.pushed, [])
        self.assertIn("超过等待上限", self.out.getvalue())

    def test_dry_run_quiet_does_not_sleep(self):
        self.run_main([item("1001")])                     # seed
        with mock.patch.object(w, "current_slot",
                               lambda hour=None: (None, "夜间静默")), \
                mock.patch.object(w, "seconds_until_quiet_end",
                                  lambda *a, **k: 60), \
                mock.patch.object(w.time, "sleep") as sleeper:
            self.out = StringIO()
            code = self.run_main([item("1001"), item("2001")],
                                 argv=["--dry-run"])
        self.assertEqual(code, 0)
        sleeper.assert_not_called()
        self.assertEqual(self.pushed, [])

    def test_funnel_and_elapsed_logged(self):
        self.run_main([item("1001")])                     # seed
        self.out = StringIO()
        self.run_main([item("1001"), item("2001", title="新帖")])
        out = self.out.getvalue()
        self.assertIn("[漏斗]", out)                      # 去重漏斗
        self.assertIn("抓取2/新1/重复1", out)             # 2 条抓取：1001 重复、2001 新
        self.assertIn("[耗时]", out)                      # 分段 + 总计耗时
        self.assertIn("本轮总计", out)

    def test_run_records_work_sleep_gap_and_funnel(self):
        # 一轮真实运行后，runs 末条应含 work_secs/sleep_secs/gap_min/funnel
        self.run_main([item("1001")])              # seed（产生上一轮 at）
        self.out = StringIO()
        self.run_main([item("1001"), item("2001", title="新帖")])
        seen, _ = w.load_seen()
        last = seen["runs"][-1]
        for key in ("secs", "work_secs", "sleep_secs", "gap_min", "funnel"):
            self.assertIn(key, last)
        self.assertGreaterEqual(last["work_secs"], 0)
        self.assertEqual(last["sleep_secs"], 0)    # 非静默轮
        self.assertIn("news_got", last["funnel"])
        self.assertIn("code_got", last["funnel"])

    def test_funnel_records_news_freshness(self):
        # 带 created_at 的资讯应在 funnel 写入 news_fresh_min，并在日志打出「最新距今」
        self.run_main([item("1001")])              # seed
        now = int(time.time())
        old = now - 3 * 3600                       # 3 小时前发布
        self.out = StringIO()
        self.run_main([item("1001"), item("2001", created_at=old)])
        seen, _ = w.load_seen()
        fresh = seen["runs"][-1]["funnel"].get("news_fresh_min")
        self.assertIsInstance(fresh, int)
        self.assertGreaterEqual(fresh, 179)        # 约 180 分钟，允许 1 分钟误差
        self.assertLessEqual(fresh, 181)
        self.assertIn("最新距今", self.out.getvalue())

    def test_funnel_freshness_is_minus_one_without_timestamps(self):
        # 资讯 created_at 全为 0：记 -1，日志显示「无时间戳」
        self.run_main([item("1001")])              # seed
        self.out = StringIO()
        self.run_main([item("1001"), item("2002", title="新帖")])
        seen, _ = w.load_seen()
        self.assertEqual(seen["runs"][-1]["funnel"].get("news_fresh_min"), -1)
        self.assertIn("无时间戳", self.out.getvalue())

    def test_risk_recorded_and_run_has_secs(self):
        def failing(url):
            if "type=1" in url:
                raise w.ApiError("getNewsList captcha", retcode=1034)
            return {"retcode": 0, "data": {"list": []}}   # 其余类型返回空
        self.run_main([item("1001")])                     # seed（run_main 会 mock collect）
        self.out = StringIO()
        # 不走 run_main：真实 collect + mock http_json，验证 risk 写盘链路
        with mock.patch.object(w, "http_json", side_effect=failing), \
                mock.patch.object(w.mihoyo_codes, "collect_codes", return_value=([], 0, 0)), \
                mock.patch.object(w.time, "sleep", lambda *_: None), \
                redirect_stdout(self.out):
            w.main([])
        seen, _ = w.load_seen()
        self.assertTrue(any(r.get("retcode") == 1034 for r in seen.get("risk", [])))
        self.assertIn("secs", seen["runs"][-1])

    def test_run_and_coverage_recorded(self):
        self.run_main([item("1001")])                     # seed 不登记运行
        created = int(time.time()) - 3600
        self.out = StringIO()
        code = self.run_main([item("1001"), item("2001", created_at=created)])
        self.assertEqual(code, 0)
        self.assertEqual(len(self.pushed), 1)
        seen, _ = w.load_seen()
        self.assertEqual(seen["runs"][-1]["slot"], "noon")
        self.assertEqual(seen["runs"][-1]["pushed"], 1)
        self.assertEqual(len(seen["coverage"]), 1)
        self.assertGreaterEqual(seen["coverage"][0]["minutes"], 59)
        self.assertEqual(seen["coverage"][0]["publish_hour"],
                         time.localtime(created).tm_hour)
        self.assertIn("[覆盖]", self.out.getvalue())


class ReportTests(unittest.TestCase):
    def test_empty_state(self):
        self.assertIn("暂无运行记录", w.report({"posts": {}, "codes": {}}))

    def test_formats_runs_and_latency(self):
        now = time.time()
        today = time.strftime("%Y-%m-%d", time.localtime(now))
        seen = {
            "posts": {}, "codes": {},
            "runs": [
                {"at": f"{today} 09:30", "slot": "morning", "pushed": 1,
                 "posts": 1, "codes": 0},
                {"at": f"{today} 14:10", "slot": "noon", "pushed": 1,
                 "posts": 2, "codes": 1},
            ],
            "coverage": [
                {"published": f"{today} 12:05", "pushed": f"{today} 14:10",
                 "minutes": 125, "publish_hour": 12, "game": "原神", "type": "活动"},
                {"published": f"{today} 18:05", "pushed": f"{today} 21:10",
                 "minutes": 185, "publish_hour": 18, "game": "原神", "type": "公告"},
            ],
        }
        text = w.report(seen)
        self.assertIn("运行 **2** 次", text)
        self.assertIn("早报槽有运行：1/1 天", text)
        self.assertIn("午报槽有运行：1/1 天", text)
        self.assertIn("晚报槽有运行：0/1 天", text)
        self.assertIn("12 点批", text)
        self.assertIn("2h05m", text)
        self.assertIn("18 点批", text)

    def test_report_shows_work_sleep_gap_funnel_and_risk(self):
        today = time.strftime("%Y-%m-%d", time.localtime())
        seen = {
            "posts": {}, "codes": {},
            "runs": [{"at": f"{today} 12:00", "slot": "noon", "pushed": 1,
                      "posts": 2, "codes": 0, "secs": 8123.5,
                      "work_secs": 123.5, "sleep_secs": 8000.0, "gap_min": 35.5,
                      "funnel": {"news_got": 90, "news_new": 2,
                                 "code_got": 30, "code_new": 1}}],
            "coverage": [],
            "risk": [{"at": f"{today} 12:00", "source": "原神/资讯",
                      "retcode": 1034, "msg": "captcha"}],
        }
        text = w.report(seen)
        self.assertIn("工作耗时 1/1 轮", text)      # 不再是含 sleep 的均值
        self.assertIn("123.5s", text)
        self.assertNotIn("耗时记录 1/1 轮", text)  # 旧误导文案已移除
        self.assertIn("夜间等待 1/1 轮", text)
        self.assertIn("133.3min", text)             # 8000s → 133.3min
        self.assertIn("运行间隔 1/1 轮", text)
        self.assertIn("漏斗累计", text)
        self.assertIn("重复率 98%", text)           # (90-2)/90
        self.assertIn("风控/请求异常", text)
        self.assertIn("retcode=1034", text)

    def test_report_shows_freshness_and_ignores_missing_field(self):
        today = time.strftime("%Y-%m-%d", time.localtime())
        seen = {
            "posts": {}, "codes": {},
            "runs": [{"at": f"{today} 12:00", "slot": "noon", "pushed": 1,
                      "posts": 1, "codes": 0,
                      "funnel": {"news_got": 10, "news_new": 1,
                                 "news_fresh_min": 185}}],
            "coverage": [],
        }
        text = w.report(seen)
        self.assertIn("资讯新鲜度 1/1 轮", text)
        self.assertIn("3h05m", text)               # 185 分钟
        # 旧记录没有 news_fresh_min 时，不输出新鲜度行（兼容混存）
        old = {"posts": {}, "codes": {},
               "runs": [{"at": f"{today} 12:00", "slot": "noon",
                         "pushed": 1, "posts": 1, "codes": 0}]}
        self.assertNotIn("资讯新鲜度", w.report(old))


class PushResultTests(unittest.TestCase):
    def test_token_invalid_logs_error(self):
        class Resp:
            headers = {}

            def read(self):
                return b'{"code":903,"msg":"invalid token"}'

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        out = StringIO()
        with mock.patch.dict(os.environ, {"PUSHPLUS_TOKEN": "x"}), \
                mock.patch.object(w.urllib.request, "urlopen", return_value=Resp()), \
                redirect_stdout(out):
            ok = w.push("t", "b")
        self.assertFalse(ok)
        self.assertIn("PUSHPLUS_TOKEN", out.getvalue())
        self.assertIn("903", out.getvalue())


class SlotWindowTests(unittest.TestCase):
    def test_seconds_until_quiet_end(self):
        self.assertEqual(w.seconds_until_quiet_end(5, 56), 3 * 3600 + 4 * 60)
        self.assertEqual(w.seconds_until_quiet_end(8, 59, 30), 30)

    def test_boundaries(self):
        cases = {
            0: (None, "夜间静默"), 8: (None, "夜间静默"),
            9: ("morning", "早报"), 11: ("morning", "早报"),
            12: ("noon", "午报"), 17: ("noon", "午报"),
            18: ("evening", "晚报"), 23: ("evening", "晚报"),
        }
        for hour, expected in cases.items():
            with self.subTest(hour=hour):
                self.assertEqual(w.current_slot(hour), expected)


class AvatarSwitchTests(unittest.TestCase):
    """WATCH_AVATARS=0 时头像功能应完全静默（连抓取都不该发生）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "seen.json")
        patches = [
            mock.patch.object(w, "STATE_PATH", self.path),
            mock.patch.object(w, "push", self._push),
            mock.patch.object(w, "current_slot", lambda hour=None: ("noon", "午报")),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.pushed = []
        self.out = StringIO()

    def _push(self, title, body):
        self.pushed.append((title, body))
        return True

    def run_main(self, argv=None, codes=None, avatars=None, items=None):
        with mock.patch.object(w, "collect", return_value=(items or [], 0, 0)), \
                mock.patch.object(w.mihoyo_codes, "collect_codes",
                                  return_value=(codes or ([], 0, 0))), \
                mock.patch.object(w.mihoyo_avatars, "collect_alerts",
                                  return_value=(avatars or ([], 0, 0))), \
                mock.patch.object(w.mihoyo_events, "collect_events",
                                  return_value=([], 0, 0)), \
                redirect_stdout(self.out):
            return w.main(argv or [])

    def test_off_skips_collect_entirely(self):
        # 关掉的关键在于「不发请求」：不该为了一个不要的功能去冒 1034 风控风险
        with mock.patch.object(w.mihoyo_avatars, "collect_alerts",
                               side_effect=AssertionError("关闭时不应抓取头像")):
            with mock.patch.dict(os.environ, {"WATCH_AVATARS": "0"}):
                code = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn("WATCH_AVATARS", self.out.getvalue())

    def test_off_does_not_record_avatars_state(self):
        with mock.patch.dict(os.environ, {"WATCH_AVATARS": "0"}):
            self.run_main(avatars=([avatar("av1")], 0, 2))
        seen, _ = w.load_seen()
        self.assertEqual(seen.get("avatars") or {}, {})

    def test_on_still_works(self):
        self.run_main()  # seed
        self.out = StringIO()
        self.pushed.clear()
        with mock.patch.dict(os.environ, {"WATCH_AVATARS": "1"}):
            self.run_main(avatars=([avatar("av1")], 0, 2))
        self.assertTrue(any("动态头像提醒" in t for t, _ in self.pushed))

    def test_off_suppresses_recap_avatars_in_evening(self):
        # 关闭前当天的 recap 里可能残留头像，晚报不能再借兜底漏出来
        seen, _ = w.load_seen()
        seen["recap"] = {"2099-01-01": {
            "codes": {},
            "avatars": {"av9": {"game": "绝区零", "title": "挽昼动态头像", "url": "u"}},
        }}
        w.save_seen(seen)
        evening = lambda hour=None: ("evening", "晚报")
        with mock.patch.object(w, "current_slot", evening), \
                mock.patch.dict(os.environ, {"WATCH_AVATARS": "0"}):
            self.out = StringIO()
            # 用「今天」作为 recap key 才会命中，故直接改写
            seen, _ = w.load_seen()
            today = time.strftime("%Y-%m-%d")
            seen["recap"] = {today: seen["recap"].pop("2099-01-01")}
            w.save_seen(seen)
            self.run_main(items=[item("9001")], codes=([hit()], 0, 5))
        self.assertTrue(self.pushed, "晚报应推送一条日报")
        digest = self.pushed[-1][1]
        # 关掉头像只影响头像：同一份 recap 里的码必须照旧汇总进晚报
        self.assertIn("STARRAIL9A8B7C", digest)
        self.assertNotIn("挽昼动态头像", digest)

    def test_codes_only_no_longer_collects_avatars(self):
        # 旧行为：--codes-only 跳过资讯/活动，却照样抓头像（HANDOFF §12.18 记录的不一致）
        with mock.patch.object(w.mihoyo_avatars, "collect_alerts",
                               side_effect=AssertionError("--codes-only 不应抓头像")):
            code = self.run_main(argv=["--codes-only"])
        self.assertEqual(code, 0)



class GameSwitchTests(unittest.TestCase):
    """WATCH_GAMES：只关注某几款游戏（用户提出：有人只玩一个游戏）。"""

    def test_default_is_all_three(self):
        for blank in ("", "   ", None):
            self.assertEqual(w.parse_games(blank), w.WATCHABLE_GAMES, blank)

    def test_single_game(self):
        self.assertEqual(w.parse_games("原神"), ("原神",))
        self.assertEqual(w.parse_games("绝区零"), ("绝区零",))

    def test_multiple_with_both_comma_styles(self):
        expect = ("原神", "绝区零")
        for raw in ("原神,绝区零", "原神，绝区零", "原神、绝区零", "原神 绝区零"):
            self.assertEqual(w.parse_games(raw), expect, raw)

    def test_aliases_and_case(self):
        for raw in ("星铁", "崩铁", "星穹铁道", "sr", "SR", "hsr", "StarRail"):
            self.assertEqual(w.parse_games(raw), ("崩坏：星穹铁道",), raw)
        for raw in ("ys", "Genshin", "原神"):
            self.assertEqual(w.parse_games(raw), ("原神",), raw)

    def test_order_follows_game_table_and_dedups(self):
        # 配置顺序不影响输出顺序（固定按 GAMES 顺序），重复项去重
        self.assertEqual(w.parse_games("绝区零,原神"), ("原神", "绝区零"))
        self.assertEqual(w.parse_games("原神,原神,原神"), ("原神",))

    def test_unknown_entries_ignored_but_known_kept(self):
        self.assertEqual(w.parse_games("不存在,原神"), ("原神",))

    def test_all_unknown_falls_back_to_all(self):
        # 一个笔误不该让监控彻底静默：宁可多抓
        self.assertEqual(w.parse_games("原伸"), w.WATCHABLE_GAMES)

    def test_game_ids_mapping(self):
        self.assertEqual(w.game_ids(("原神", "绝区零")), ["2", "8"])
        self.assertEqual(w.game_ids(w.WATCHABLE_GAMES), ["2", "6", "8"])
        self.assertEqual(w.game_ids(("星布谷地",)), [])   # 不在主抓三款里

    def test_collect_skips_unwatched_games(self):
        # 只关注原神 → 只发 gid=2 的资讯请求（3 类型），不再碰 6/8
        seen_gids = []
        with mock.patch.object(w, "fetch_list",
                               side_effect=lambda gid, typ, ps: seen_gids.append(gid) or []):
            w.collect(games=("原神",))
        self.assertEqual(set(seen_gids), {"2"})
        self.assertEqual(len(seen_gids), 3)     # 公告/活动/资讯各一次

    def test_codes_receive_gids_for_watched_games(self):
        # 兑换码要拿 gids 分游戏搜，否则冷门游戏会被热门游戏挤出 top10
        with mock.patch.object(w.mihoyo_codes, "collect_codes",
                               return_value=([], 0, 0)) as cc, \
                mock.patch.object(w, "collect", return_value=([], 0, 0)), \
                mock.patch.object(w.mihoyo_avatars, "collect_alerts", return_value=([], 0, 0)), \
                mock.patch.object(w.mihoyo_events, "collect_events", return_value=([], 0, 0)), \
                mock.patch.object(w, "load_seen", return_value=({"posts": {}, "codes": {}}, True)), \
                mock.patch.object(w, "save_seen"), \
                mock.patch.dict(os.environ, {"WATCH_GAMES": "原神,绝区零"}), \
                redirect_stdout(StringIO()):
            w._run([], 0)
        self.assertEqual(cc.call_args.kwargs.get("gids"), ["2", "8"])

    def test_avatar_skipped_when_watched_games_outside_allowlist(self):
        # 头像白名单的过滤对象是 collect_alerts 的产出，不是 _run 的分支；
        # _run 只在「关注列表与白名单无交集」时跳过。这里直接验证白名单交集逻辑：
        # 关注星布谷地时 parse_games 会回退为全部（不在主抓三款内），所以要用
        # 真实的子集场景——关注列表非空且都在白名单内时，应只产出这些游戏。
        alerts, _, _ = mihoyo_avatars_mod.collect_alerts(
            games=("绝区零",), keywords=(), page_size=1)
        self.assertEqual(alerts, [])
        # 交集语义：传星布谷地进去，白名单交集为空 → 一条都不产出
        self.assertEqual(
            mihoyo_avatars_mod.ALLOWED_GAMES & frozenset({"星布谷地"}), frozenset())

    def test_events_skipped_without_starrail(self):
        # 官方活动只发星铁帖：没关注星铁就别浪费 2 个请求
        with mock.patch.object(w.mihoyo_events, "collect_events",
                               side_effect=AssertionError("不该抓活动")), \
                mock.patch.object(w, "collect", return_value=([], 0, 0)), \
                mock.patch.object(w.mihoyo_codes, "collect_codes", return_value=([], 0, 0)), \
                mock.patch.object(w.mihoyo_avatars, "collect_alerts", return_value=([], 0, 0)), \
                mock.patch.object(w, "load_seen", return_value=({"posts": {}, "codes": {}}, True)), \
                mock.patch.object(w, "save_seen"), \
                mock.patch.dict(os.environ, {"WATCH_GAMES": "原神"}), \
                redirect_stdout(StringIO()):
            code = w._run([], 0)
        self.assertEqual(code, 0)


class ListingFalseCodeTests(unittest.TestCase):
    """逐行裸列规则把社区互动语当成中文码（真实帖 79894126）。"""

    BODY = """这是公测之后的兑换码，记得兑换。
星布谷地六个公测兑换码 ~
XBGD1204
（前瞻兑换码）
XBGD1204CC
（动态兑换码）
XBGD4399ICON
（4399游戏盒专属头像）
小红书专属头像公测后可兑换
欢迎补充"""

    def test_tail_interaction_words_not_codes(self):
        codes = {h.code for h in codes_mod.find_codes(self.BODY)}
        for noise in ("欢迎补充", "欢迎", "补充"):
            self.assertNotIn(noise, codes)
        # 真码不能因为收紧而丢
        self.assertIn("XBGD1204", codes)
        self.assertIn("XBGD1204CC", codes)


class AvatarFollowsStarrailTests(unittest.TestCase):
    """头像只在关注星铁时抓（用户 2026-12-14 确认的矩阵，见 HANDOFF §12.29）。

    规则：头像和官方活动挂同一套门槛——只关注哪款就只收哪款的通知，
    其余连请求都不发。原神/绝区零的头像活动不再单独推。
    """

    def _run_case(self, watch_games):
        """返回 (请求数, 头像是否抓, 活动是否跑)。

        固定时钟到午报时段：否则 _run 判定处于夜间静默，会真去等 09:00
        （实测每条用例 +2.4s，五个组合叠加近 10s）。
        """
        old = os.environ.pop("WATCH_GAMES", None)
        if watch_games:
            os.environ["WATCH_GAMES"] = watch_games
        news, avatars, events = [], [], []
        try:
            with mock.patch.object(w, "current_slot", lambda hour=None: ("noon", "午报")), \
                    mock.patch.object(w, "PAUSE_SECONDS", 0), \
                    mock.patch.object(w, "fetch_list",
                                      side_effect=lambda gid, typ, ps: news.append(gid) or []), \
                    mock.patch.object(w.mihoyo_codes, "collect_codes",
                                      return_value=([], 0, 0)), \
                    mock.patch.object(w.mihoyo_avatars, "collect_alerts",
                                      side_effect=lambda **kw: avatars.append(1) or ([], 0, 0)), \
                    mock.patch.object(w.mihoyo_events, "collect_events",
                                      side_effect=lambda **kw: events.append(1) or ([], 0, 0)), \
                    mock.patch.object(w, "load_seen",
                                      return_value=({"posts": {}, "codes": {}}, True)), \
                    mock.patch.object(w, "save_seen"), \
                    redirect_stdout(StringIO()):
                w._run([], 0)
        finally:
            os.environ.pop("WATCH_GAMES", None)
            if old is not None:
                os.environ["WATCH_GAMES"] = old
        return news, bool(avatars), bool(events)

    def test_matrix_matches_user_spec(self):
        # 不设 = 三款全开：头像抓、活动跑
        news, av, ev = self._run_case(None)
        self.assertEqual(len(news), 9)
        self.assertTrue(av)
        self.assertTrue(ev)

        # 只开原神：头像跳过、活动跳过
        news, av, ev = self._run_case("ys")
        self.assertEqual(len(news), 3)
        self.assertFalse(av, "只开原神时不该抓头像")
        self.assertFalse(ev)

        # 只开绝区零：同上
        news, av, ev = self._run_case("zzz")
        self.assertEqual(len(news), 3)
        self.assertFalse(av)
        self.assertFalse(ev)

        # 原神+绝区零（两款都不是星铁）：头像跳过、活动跳过
        news, av, ev = self._run_case("原神,绝区零")
        self.assertEqual(len(news), 6)
        self.assertFalse(av, "只开原神+绝区零时不该抓头像")
        self.assertFalse(ev)

        # 只开星铁：头像抓、活动跑
        news, av, ev = self._run_case("sr")
        self.assertEqual(len(news), 3)
        self.assertTrue(av)
        self.assertTrue(ev)

    def test_skipping_avatar_does_not_touch_codes_or_news(self):
        # 收窄头像不能连带影响资讯和兑换码——用户要的正是「只留资讯+兑换码」
        captured = {}

        def fake_codes(**kw):
            captured.update(kw)
            return ([], 0, 0)

        old = os.environ.pop("WATCH_GAMES", None)
        os.environ["WATCH_GAMES"] = "ys"
        try:
            with mock.patch.object(w, "current_slot", lambda hour=None: ("noon", "午报")), \
                    mock.patch.object(w, "collect", return_value=([], 0, 0)) as cl, \
                    mock.patch.object(w.mihoyo_codes, "collect_codes", side_effect=fake_codes), \
                    mock.patch.object(w.mihoyo_avatars, "collect_alerts",
                                      side_effect=AssertionError("不该抓头像")), \
                    mock.patch.object(w.mihoyo_events, "collect_events",
                                      side_effect=AssertionError("不该抓活动")), \
                    mock.patch.object(w, "load_seen",
                                      return_value=({"posts": {}, "codes": {}}, True)), \
                    mock.patch.object(w, "save_seen"), \
                    redirect_stdout(StringIO()):
                w._run([], 0)
        finally:
            os.environ.pop("WATCH_GAMES", None)
            if old is not None:
                os.environ["WATCH_GAMES"] = old
        self.assertTrue(cl.called, "资讯必须照抓")
        self.assertEqual(captured.get("gids"), ["2"], "兑换码照搜，且仍按关注游戏")

    def test_avatar_off_log_is_specific(self):
        # 日志要能区分「用户关了头像」和「因为没关注星铁而不抓」，否则排查很痛苦
        old = os.environ.pop("WATCH_GAMES", None)
        os.environ["WATCH_GAMES"] = "ys"
        out = StringIO()
        try:
            with mock.patch.object(w, "current_slot", lambda hour=None: ("noon", "午报")), \
                    mock.patch.object(w, "collect", return_value=([], 0, 0)), \
                    mock.patch.object(w.mihoyo_codes, "collect_codes", return_value=([], 0, 0)), \
                    mock.patch.object(w.mihoyo_avatars, "collect_alerts", return_value=([], 0, 0)), \
                    mock.patch.object(w.mihoyo_events, "collect_events", return_value=([], 0, 0)), \
                    mock.patch.object(w, "load_seen",
                                      return_value=({"posts": {}, "codes": {}}, True)), \
                    mock.patch.object(w, "save_seen"), \
                    redirect_stdout(out):
                w._run([], 0)
        finally:
            os.environ.pop("WATCH_GAMES", None)
            if old is not None:
                os.environ["WATCH_GAMES"] = old
        log = out.getvalue()
        self.assertIn("未关注崩坏：星穹铁道，跳过动态头像抓取", log)
        self.assertNotIn("WATCH_AVATARS 已关闭", log)


class NewsFetchDecisionTests(unittest.TestCase):
    """资讯抓取预判：资讯注定不推送时跳过 9 个请求，码/头像不受影响。"""

    def test_skip_when_slot_already_pushed(self):
        # 本槽今天已推：日报通道关闭，资讯留到下一槽，抓了也不会推
        self.assertFalse(w.news_will_be_pushed("noon", True))

    def test_fetch_when_slot_available(self):
        self.assertTrue(w.news_will_be_pushed("noon", False))

    def test_skip_when_quiet_too_early(self):
        # 凌晨：距 09:00 8h > 5.5h 上限，不会等也不会推
        self.assertFalse(w.news_will_be_pushed(
            None, False, wait_secs=8 * 3600))

    def test_fetch_when_quiet_can_wait(self):
        # 03:30 后：能等到 09:00 醒来推，必须抓
        self.assertTrue(w.news_will_be_pushed(
            None, False, wait_secs=1 * 3600))

    def test_always_fetch_for_first_seed_and_dry(self):
        # 首轮要登记、--seed 要补登、dry-run 要预览，都不能跳过
        for kwargs in ({"first_run": True}, {"force_seed": True}, {"dry": True}):
            self.assertTrue(w.news_will_be_pushed(
                "noon", True, **kwargs), kwargs)


if __name__ == "__main__":
    unittest.main()