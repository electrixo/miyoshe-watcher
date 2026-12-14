"""兑换码识别与搜索源的离线测试。"""

import unittest
from unittest import mock

import mihoyo_codes as c

NOW = 1700000000 + 3600


def payload(posts, retcode=0):
    return {"retcode": retcode, "message": "OK",
            "data": {"posts": [{"post": p} for p in posts]}}


def post(pid="p1", subject="星穹铁道兑换码", content="国服兑换码：STARRAIL9A8B7C",
         created=1700000000, game_id=6):
    return {"post_id": pid, "subject": subject, "content": content,
            "created_at": created, "game_id": game_id}


def codes(text, **kwargs):
    return [h.code for h in c.extract(text, **kwargs)]


class ExtractTests(unittest.TestCase):
    def test_high_confidence_code(self):
        hits = c.extract("国服兑换码：GENSHIN9AB8CD7E")
        self.assertEqual([h.code for h in hits], ["GENSHIN9AB8CD7E"])
        self.assertEqual(hits[0].region, "国服")
        self.assertGreaterEqual(hits[0].score, 6)

    def test_stopword_rejected(self):
        self.assertEqual(codes("兑换码 BILIBILI"), [])

    def test_enhancement_false_positive_is_fixed(self):
        # 纯字母且无已知前缀 → 丢弃（旧哨兵的已知误报）
        self.assertEqual(codes("礼包内含 Mystic Enhancement Ore"), [])

    def test_pure_letters_rejected(self):
        self.assertEqual(codes("兑换码 ABCDEFGH"), [])

    def test_prefix_without_context(self):
        self.assertIn("STARRAIL2026X", codes("STARRAIL2026X"))

    def test_region_attribution(self):
        text = "国服兑换码：ABC1234567\n国际服兑换码：XYZ7654321"
        hits = {h.code: h.region for h in c.extract(text)}
        self.assertEqual(hits, {"ABC1234567": "国服", "XYZ7654321": "国际服"})

    def test_english_region_word_needs_boundary(self):
        # "usage" 里含 "usa"：裸子串匹配会把码误判成国际服（2026-12-13 复现）
        self.assertIsNone(c.extract("usage: GENSHIN9AB8CD7E")[0].region)
        self.assertIsNone(c.extract("使用方法 usage 兑换码 GENSHIN9AB8CD7E")[0].region)
        # 真区域标识仍要认出（大小写不敏感、需词边界）
        self.assertEqual(c.extract("Asia server 兑换码 GENSHIN9AB8CD7E")[0].region, "国际服")
        self.assertEqual(c.extract("NA server GENSHIN9AB8CD7E")[0].region, "国际服")

    def test_detect_game(self):
        self.assertEqual(c.detect_game("星穹铁道 兑换码"), "崩坏：星穹铁道")
        self.assertEqual(c.detect_game("绝区零签到"), "绝区零")
        self.assertIsNone(c.detect_game("王者荣耀"))

    def test_detect_game_xbgd(self):
        # 2026-12-07：星布谷地（gid=10）进映射；游戏名或码前缀都能识别
        self.assertEqual(c.detect_game("【公测征集】星布谷地公测最全兑换码汇总！共11个！"), "星布谷地")
        self.assertEqual(c.detect_game("", "XBGD666\nMWDX1204"), "星布谷地")
        self.assertEqual(c.GAME_ID_MAP[10], "星布谷地")

    def test_marked_chinese_codes(self):
        text = ("国服兑换码（中文）： 坏灭肇始之时 天才少年米提亚登场 千星奇域一起拍拍拍"
                "   = UP角色&武器")
        hits = {h.code: h.region for h in c.extract_marked(text)}
        self.assertEqual(hits, {
            "坏灭肇始之时": "国服",
            "天才少年米提亚登场": "国服",
            "千星奇域一起拍拍拍": "国服",
        })

    def test_marked_international_codes(self):
        text = ("国服： 永远不会抛弃你 永远不会欺骗你 星神阿哈祝福你"
                "  国际服： nevergonnagive nevergonnamake aha")
        hits = {h.code: h.region for h in c.extract_marked(text)}
        self.assertEqual(hits.get("永远不会抛弃你"), "国服")
        self.assertEqual(hits.get("NEVERGONNAGIVE"), "国际服")
        self.assertEqual(hits.get("AHA"), "国际服")

    def test_marked_multiline_bare_list(self):
        # 2026-12-05 真实帖子格式（原神7.3前瞻兑换码，米游社80001567）：
        # 「国服：(说明)」后逐行裸列中文码，国际服后逐行小写英文码。
        # 旧正则遇 \n 截断 → 6个码只认出1个；此例锁住跨行解析。
        text = ("APP复制最后一位有个看不见的空格\n"
                "国服：(中文也是兑换码)\n"
                "她所眷爱的世界\n冰之女皇安娜丝塔夏\n冬宫侍影达妮卡\n"
                "国际服：\n"
                "theworldsheloves\ncryoarchonafs\ntheheadmaid\n"
                "使用方法：派蒙-设置-账户-兑换码\nUP池子：\n")
        got = {h.code: h.region for h in c.find_codes(text)}
        self.assertEqual(got, {
            "她所眷爱的世界": "国服",
            "冰之女皇安娜丝塔夏": "国服",
            "冬宫侍影达妮卡": "国服",
            "THEWORLDSHELOVES": "国际服",
            "CRYOARCHONAFS": "国际服",
            "THEHEADMAID": "国际服",
        })

    def test_heading_guided_codes_from_html(self):
        # 2026-12-05 真实帖子（米游社79986028）清洗 HTML 后的形态：
        # 标题「7.3版本「她所眷爱的世界」前瞻兑换码」+ 紧邻的 3 个 h1 中文码。
        # 没有「国服：」标注，需靠标题引导；且正文长句含"兑换码"不能误切。
        text = ("各位旅行者不管您身在何处，首先祝您早上中午晚上好～\n"
                "我们会在12月4日晚上实时更新7.3版本前瞻的兑换码和活动信息，"
                "各位旅行者提前点个关注，不要错过啦！\n"
                "7.3版本「她所眷爱的世界」前瞻兑换码\n"
                "冰之女皇安娜丝塔夏\n她所眷爱的世界\n冬宫侍影达妮卡\n"
                "直播兑换码有效期至：2026.12.7 日  中午12:00\n")
        got = {h.code for h in c.find_codes(text)}
        self.assertEqual(got, {"冰之女皇安娜丝塔夏", "她所眷爱的世界", "冬宫侍影达妮卡"})

    def test_hidden_substrings_of_full_codes_dropped(self):
        # 2026-12-12 真实帖（80203144）：隐藏码规则从完整码切子串当新码
        # （BBHXT ⊂ 4A5DU8BBHXT3）。只抑制隐藏码路径，不误杀其它路径真码。
        text = ("国服前瞻兑换码：\n6WTK4PNELT4C\n7EBJM6NXLB28\n"
                "国际服前瞻兑换码（Global Server）：\n4A5DU8BBHXT3\nHT4DV8SBYFTB\n")
        got = {h.code for h in c.find_codes(text)}
        for junk in ("PNELT", "BBHXT", "SBYFTB"):
            self.assertNotIn(junk, got)
        self.assertIn("4A5DU8BBHXT3", got)
        self.assertIn("6WTK4PNELT4C", got)
        # 星布谷地"短码是长码前缀"的真码不能误杀
        got2 = {h.code for h in c.find_codes("具体兑换码：\nXBGD1204\nXBGD1204CC\n")}
        self.assertIn("XBGD1204", got2)
        self.assertIn("XBGD1204CC", got2)

    def test_listing_codes_from_json_body(self):
        # 2026-12-07 真实帖子（米游社79976315）：content 是 JSON 串，
        # 11 个兑换码逐行裸列、夹「奖励说明」行，大小写混合、7-12 位。
        # 旧逻辑把字面 \n 的 n upper 成 N 粘到码上、评分制又挡住非常见前缀，只认出误报。
        text = ("UID：100162012\n"
                "具体兑换码（可直接复制）：\n"
                "XBGD1204\n「奇物海哨×10」\n"
                "XBGD1204CC\n「碎钱×100」\n"
                "XBGD666\n「碎钱×50 碎木×3」\n"
                "XBGDYYDS\n「头像」\n"
                "XBGDmysGZ\n「头像」\n"
                "XBGDbzYY\n「头像」\n"
                "XBGDtapHP\n「头像」\n"
                "XBGDhykbFX\n「头像」\n"
                "XBGDwbTT\n「头像」\n"
                "XBGD4399ICON\n「头像」\n"
                "MWDX1204\n「小海哨×1」\n"
                "#星布谷地 #星布谷地攻略\n")
        got = [h.code for h in c.find_codes(text)]
        expect = {"XBGD1204", "XBGD1204CC", "XBGD666", "XBGDYYDS", "XBGDMYSGZ",
                  "XBGDBZYY", "XBGDTAPHP", "XBGDHYKBFX", "XBGDWBTT",
                  "XBGD4399ICON", "MWDX1204"}
        self.assertEqual(set(got) & expect, expect)   # 11 个全中
        self.assertEqual(len(got), 11)                # 且无误报

    def test_listing_codes_cn_and_intl_with_skip(self):
        # 2026-12-07 真实帖子（米游社80031893）：标题引导后隔一行说明再列码，
        # 中文码 + 英文码两段；GLOBAL/SERVER 与"...也会同步整理发布"不得误报。
        text = ("国服前瞻兑换码（合计300原石）\n"
                "本期前瞻共放出三组兑换码，合计可获得 300原石。三组口令如下：\n"
                "她所眷爱的世界\n冰之女皇安娜丝塔夏\n冬宫侍影达妮卡\n"
                "兑换码有效期截至 2026年12月7日 12:00（北京时间）。\n"
                "国际服前瞻兑换码（Global Server）\n"
                "在亚服、美服、欧服游玩的旅行者，可以使用下方三组英文口令：\n"
                "THEWORLDSHELOVES\nCRYOARCHONAFS\nTHEHEADMAID\n"
                "本次汇总就到这里~也会同步整理发布，大家下次再见噢~\n")
        hits = {h.code: h.region for h in c.find_codes(text)}
        self.assertEqual(set(hits), {
            "她所眷爱的世界", "冰之女皇安娜丝塔夏", "冬宫侍影达妮卡",
            "THEWORLDSHELOVES", "CRYOARCHONAFS", "THEHEADMAID",
        })
        # 2026-12-07：英文码的区域继承引导标题（国际服前瞻兑换码（Global Server））
        for code in ("THEWORLDSHELOVES", "CRYOARCHONAFS", "THEHEADMAID"):
            self.assertEqual(hits[code], "国际服", code)
        for code in ("她所眷爱的世界", "冰之女皇安娜丝塔夏", "冬宫侍影达妮卡"):
            self.assertEqual(hits[code], "国服", code)

    def test_listing_codes_region_from_heading(self):
        # 引导标题决定英文码区域：国际服/国服/无标注三种情况
        intl = c.extract_listing_codes("国际服兑换码：\nABCDEFGH\n")
        self.assertEqual([(h.code, h.region) for h in intl], [("ABCDEFGH", "国际服")])
        cn = c.extract_listing_codes("国服兑换码：\nABCDEFGH\n")
        self.assertEqual([(h.code, h.region) for h in cn], [("ABCDEFGH", "国服")])
        none = c.extract_listing_codes("具体兑换码（可直接复制）：\nABCDEFGH\n")
        self.assertEqual([(h.code, h.region) for h in none], [("ABCDEFGH", None)])

    def test_intro_codes_title_guided_bare_code_is_cn(self):
        # 2026-12-13 用户给的官方前瞻帖：标题即引导，次行一个裸码，全文无区域字样。
        # 79682381 / 78821372 / 79681345 三篇都是这形态，旧逻辑 region=None →
        # 日报「区域未标注」。同码在 79684200 明确写「国服：」，故按国服处理。
        self.assertEqual(
            [(h.code, h.region) for h in c.find_codes(
                "绝区零3.4前瞻兑换码_(米游姬-撒花)\nWANZHOU1202\n「独家频段」…")],
            [("WANZHOU1202", "国服")])
        self.assertEqual(
            [(h.code, h.region) for h in c.find_codes(
                "绝区零3.3前瞻兑换码_(米游姬-撒花)\nPHOENIX1021\n「独家频段」…")],
            [("PHOENIX1021", "国服")])
        self.assertEqual(
            [(h.code, h.region) for h in c.find_codes("兑换码\nWANZHOU1202\n有效期至…")],
            [("WANZHOU1202", "国服")])

    def test_intro_codes_not_applied_to_listing_heading(self):
        # 反例：星布谷地 79976315「具体兑换码（可直接复制）：」后逐行裸列，
        # 该帖没有任何区域信息，不能因为引导行含「兑换码」就硬判国服。
        hits = c.find_codes("具体兑换码（可直接复制）：\nXBGD1204\n「奇物海哨×10」\nXBGD666\n")
        self.assertEqual([(h.code, h.region) for h in hits],
                         [("XBGD1204", None), ("XBGD666", None)])

    def test_intro_codes_skip_digit_only_and_hash(self):
        # 次行是日期/版本号或 32 位 hash 时不认
        self.assertEqual(c.extract_intro_codes("兑换码\n20261213\n"), [])
        self.assertEqual(
            c.extract_intro_codes("兑换码\n" + "A" * 32 + "\n"), [])

    def test_listing_codes_stop_at_section_heading(self):
        # 2026-12-07 真实帖（米游社79998415）：兑换码列表后紧跟「卡池：」章节，
        # 其下的「上半女皇达妮卡」「下半法尔伽尼可」是卡池描述，不能当码。
        text = ("7.3版本前瞻总结：\n"
                "兑换码:\n她所眷爱的世界\n冰之女皇安娜丝塔夏\n冬宫侍影达妮卡\n"
                "卡池：\n上半女皇达妮卡\n下半法尔伽尼可\n"
                "新角色：\n安娜丝塔夏，冰系五星\n")
        got = [h.code for h in c.extract_listing_codes(text)]
        self.assertEqual(got, ["她所眷爱的世界", "冰之女皇安娜丝塔夏", "冬宫侍影达妮卡"])

    def test_heading_codes_reject_long_sentence(self):
        # 含"兑换码"的长正文句子不能当标题引导（否则误把后续普通短句当码）
        text = "我们会在12月4日晚上实时更新7.3版本前瞻的兑换码和活动信息，各位旅行者提前点个关注不要错过\n旅行者们要及时兑换哦\n"
        self.assertEqual(c.extract_heading_codes(text), [])

    def test_heading_codes_reject_banner_names(self):
        # 2026-12-14 真实帖（米游社79994389）：标题「原神7.3前瞻兑换码」后紧跟的
        # 卡池名「千星祈愿/祈愿上半/祈愿下半」被标题引导规则误当中文码写入 state
        # 并推送。CN_BLOCK 补「祈愿」「卡池」后必须在标题引导路径就拦住。
        text = ("原神7.3前瞻兑换码\n"
                "千星祈愿\n祈愿上半\n祈愿下半\n")
        got = {h.code for h in c.extract_heading_codes(text)}
        self.assertNotIn("千星祈愿", got)
        self.assertNotIn("祈愿上半", got)
        self.assertNotIn("祈愿下半", got)
        # 真码不能被误伤：卡池词只挡含这些词的 token，正常中文码照收
        real = "原神7.3前瞻兑换码\n冰之女皇安娜丝塔夏\n她所眷爱的世界\n"
        got2 = {h.code for h in c.extract_heading_codes(real)}
        self.assertIn("冰之女皇安娜丝塔夏", got2)
        self.assertIn("她所眷爱的世界", got2)

    def test_marked_header_words_are_ignored(self):
        self.assertEqual(c.extract_marked("国服兑换码： 前瞻兑换码 有效期"), [])

    def test_marked_with_sequence_prefix(self):
        # 2026-12-15 真实帖 79998279：「国服：第一组：她所眷爱的世界」写法。
        # 修复前 MARKER_RE 切出的 token 带「第一组：」前缀，中文/英文形态规则
        # 都不匹配，整帖 6 个码全漏。SEQ_PREFIX_RE 剥前缀后应 6 个全中，
        # 且区域标注（国服/国际服）要跟着各段走。
        text = ("【原神 7.3前瞻兑换码✨】\n"
                "国服：\n"
                "第一组：她所眷爱的世界\n"
                "第二组：冰之女皇安娜丝塔夏\n"
                "第三组：冬宫侍影达妮卡\n"
                "国际服：\n"
                "第一组：theworldsheloves\n"
                "第二组：cryoarchonafs\n"
                "第三组：theheadmaid\n")
        got = {h.code: h.region for h in c.find_codes(text)}
        for code in ("她所眷爱的世界", "冰之女皇安娜丝塔夏", "冬宫侍影达妮卡"):
            self.assertEqual(got.get(code), "国服", f"{code} 漏抓或区域错")
        for code in ("THEWORLDSHELOVES", "CRYOARCHONAFS", "THEHEADMAID"):
            self.assertEqual(got.get(code), "国际服", f"{code} 漏抓或区域错")

    def test_invite_code_is_not_a_redeem_code(self):
        # 2026-12-14 误报：绝区零 80067109 是回归邀请互助帖，正文
        # 「邀请码：CA8F6YS8BP」。标题含「福利」命中语境词，评分制把它当兑换码
        # 推给用户并写进 state。邀请码不是兑换码，必须在 extract 阶段就拦住。
        text = ("3.4版本回归邀请互助｜详细福利】\n"
                "本人回归绳匠，诚心互助！\n"
                "邀请码：CA8F6YS8BP\n"
                "🎁免费必得奖励\n")
        self.assertEqual(c.find_codes(text), [])

    def test_real_codes_not_broken_by_invite_filter(self):
        # 邀请码过滤只认「邀请码：」紧跟码，不能误伤真正的兑换码帖
        text = ("国服兑换码：\n她所眷爱的世界\n冰之女皇安娜丝塔夏\n"
                "国际服兑换码：\ntheworldsheloves\ncryoarchonafs\n")
        got = {h.code for h in c.find_codes(text)}
        self.assertEqual(got, {"她所眷爱的世界", "冰之女皇安娜丝塔夏",
                               "THEWORLDSHELOVES", "CRYOARCHONAFS"})

    def test_bracketed_chinese_codes_with_sequence(self):
        # 「兑换码①：【...】」是省流/总结帖的常见写法，中文码形态无规律
        text = ("兑换码①：【永远不会抛弃你】 兑换码②：【永远不会欺骗你】 "
                "兑换码③：【星神阿哈祝福你】\n兑换码有效期至11月22日")
        hits = {h.code: h.region for h in c.extract_bracketed(text)}
        self.assertEqual(set(hits), {"永远不会抛弃你", "永远不会欺骗你", "星神阿哈祝福你"})
        self.assertTrue(all(r == "国服" for r in hits.values()))

    def test_bracketed_ascii_code(self):
        hits = {h.code for h in c.extract_bracketed("兑换码①：【SUNCHASER】")}
        self.assertEqual(hits, {"SUNCHASER"})

    def test_bracketed_ignores_noise_words(self):
        # 书名号内是说明性文字而非码时应跳过
        self.assertEqual(c.extract_bracketed("兑换码①：【有效期至11月22日】"), [])

    def test_find_codes_merges_bracketed(self):
        text = "省流版总结：兑换码①：【永远不会抛弃你】 ZXH68F7WYTN4"
        got = {h.code for h in c.find_codes(text)}
        self.assertIn("永远不会抛弃你", got)
        self.assertIn("ZXH68F7WYTN4", got)

    def test_summary_keywords_present(self):
        for kw in ("前瞻直播内容总结", "前瞻总结", "省流", "直播总结"):
            self.assertIn(kw, c.DEFAULT_KEYWORDS)
        # 单独的“总结”太宽泛，不应作为搜索词
        self.assertNotIn("总结", c.DEFAULT_KEYWORDS)

    def test_cn_list_comma_separated(self):
        # 「兑换码：」引导、顿号分隔、无任何括号标注的中文码（4.7 三种写法之一）
        text = "前瞻直播兑换码：永远不会抛弃你、永远不会欺骗你、星神阿哈祝福你"
        got = {h.code for h in c.extract_cn_list(text)}
        self.assertEqual(got, {"永远不会抛弃你", "永远不会欺骗你", "星神阿哈祝福你"})

    def test_cn_list_space_separated(self):
        text = "兑换码：坏灭肇始之时 天才少年米提亚登场 千星奇域一起拍拍拍"
        got = {h.code for h in c.extract_cn_list(text)}
        self.assertEqual(got, {"坏灭肇始之时", "天才少年米提亚登场", "千星奇域一起拍拍拍"})

    def test_cn_list_without_colon(self):
        # 「兑换码」后无冒号、后接中文码再接说明文字（4.7 总结帖真实写法）
        text = ("兑换码 永远不会抛弃你 永远不会欺骗你 星神阿哈祝福你 "
                "不方便直接复制的可以去评论区")
        got = {h.code for h in c.extract_cn_list(text)}
        self.assertEqual(got, {"永远不会抛弃你", "永远不会欺骗你", "星神阿哈祝福你"})

    def test_cn_list_ignores_descriptive_compound(self):
        # 2026-12-13：原神 80031893 正文「国服中文兑换码与国际服英文兑换码都已经
        # 整理在下方，单行直接复…」曾被切成「单行直接复」当码（补取全文失败、
        # 只有截断正文时才出现）。描述性组合 + 后接连词都要跳过。
        for text in (
            "国服中文兑换码与国际服英文兑换码都已经整理在下方，单行直接复",
            "兑换码与国际服兑换码都不在下方了",
            "以下兑换码仅供参考",
        ):
            self.assertEqual(c.extract_cn_list(text), [], text)

    def test_cn_list_ignores_instructional_text(self):
        # 引导词后是说明文字而非码时必须跳过，避免误报
        for text in ("兑换码：请在游戏内设置中兑换，注意有效期",
                     "兑换码：关注官方账号获取奖励",
                     "本活动兑换码有效期至11月22日"):
            self.assertEqual(c.extract_cn_list(text), [], text)

    def test_all_three_cn_formats_and_ascii(self):
        # 中英文都能抓：三种中文写法 + 英文码，统一从 find_codes 出口验证
        cn_cases = [
            "兑换码①：【永远不会抛弃你】 兑换码②：【永远不会欺骗你】",
            "国服兑换码（中文）： 永远不会抛弃你 星神阿哈祝福你",
            "前瞻直播兑换码：永远不会抛弃你、永远不会欺骗你、星神阿哈祝福你",
        ]
        for text in cn_cases:
            got = {h.code for h in c.find_codes(text)}
            self.assertIn("永远不会抛弃你", got, text)
        ascii_text = "省流总结：兑换码 ZXH68F7WYTN4 WANZHOU1202"
        ascii_got = {h.code for h in c.find_codes(ascii_text)}
        self.assertIn("ZXH68F7WYTN4", ascii_got)
        self.assertIn("WANZHOU1202", ascii_got)

    def test_ascii_code_without_context_not_false_positive(self):
        # 无兑换码语境的裸大写串不抓（评分制防误报，避免误判随机串）
        self.assertNotIn("ZXH68F7WYTN4",
                         {h.code for h in c.find_codes("省流总结：ZXH68F7WYTN4")})

    def test_hidden_ascii_codes_in_summary(self):
        # 「隐藏兑换码汇总」帖里的纯字母英文码，无形态规律，靠强语境闸门
        text = ("翁法罗斯版本隐藏兑换码汇总 ifyouarereadingthis farewell "
                "creationnymph omega 制作攻略不易")
        got = {h.code for h in c.find_codes(text)}
        self.assertTrue({"IFYOUAREREADINGTHIS", "FAREWELL", "CREATIONNYMPH", "OMEGA"} <= got)
        # 说明性中文不应再被误抓成码
        self.assertNotIn("制作攻略不易", got)

    def test_hidden_ascii_no_strong_context_no_false_positive(self):
        # 标题/正文无「隐藏/汇总/兑换码」语境时，不把普通英文句子当码
        for text in ("游戏攻略 欢迎来到提瓦特探索新世界",
                     "这是一段关于游戏活动的普通介绍 nohidden codes here"):
            self.assertEqual(c.extract_hidden_ascii(text), [], text)

    def test_hidden_ascii_common_english_excluded(self):
        text = "隐藏兑换码汇总 this is a normal sentence about the game farewell"
        got = {h.code for h in c.extract_hidden_ascii(text)}
        self.assertIn("FAREWELL", got)
        self.assertNotIn("THIS", got)
        self.assertNotIn("NORMAL", got)

    def test_hidden_ascii_short_token_and_bare_summary_excluded(self):
        # 仅「汇总/省流」无「兑换码」字样时不触发隐藏码闸门；4位短词也挡掉
        for text in ("星布谷地开服前瞻福利资讯省流版汇总 XBGD",
                     "省流版汇总 omega farewell"):
            self.assertEqual(c.extract_hidden_ascii(text), [], text)

    def test_summary_keywords_include_hidden(self):
        for kw in ("隐藏兑换码", "兑换码汇总"):
            self.assertIn(kw, c.DEFAULT_KEYWORDS)


class CollectCodesTests(unittest.TestCase):
    def run_collect(self, response, keywords=("兑换码",), **kwargs):
        if callable(response):
            http_mock = mock.patch.object(c, "http_json", side_effect=response)
        else:
            http_mock = mock.patch.object(c, "http_json", return_value=response)
        with http_mock as http, \
                mock.patch.object(c.time, "sleep", lambda *_: None):
            hits, failures, total = c.collect_codes(
                now=NOW, keywords=keywords, **kwargs
            )
        return hits, failures, total, http

    def test_hit_and_freshness(self):
        fresh = post("p1", created=NOW - 3600)
        stale = post("p2", created=NOW - 31 * 86400)
        hits, failures, total, _ = self.run_collect(payload([fresh, stale]))
        self.assertEqual((failures, total), (0, 1))
        self.assertEqual([h["code"] for h in hits], ["STARRAIL9A8B7C"])
        self.assertEqual(hits[0]["game"], "崩坏：星穹铁道")

    def test_excluded_game_is_dropped(self):
        p = post("p1", subject="崩坏3 兑换码", content="兑换码 GENSHIN9AB8CD7E")
        hits, _, _, _ = self.run_collect(payload([p]))
        self.assertEqual(hits, [])

    def test_duplicate_code_reported_once(self):
        a = post("p1")
        b = post("p2", subject="另一个帖子")
        hits, _, _, _ = self.run_collect(payload([a, b]))
        self.assertEqual(len(hits), 1)

    def test_later_post_fills_missing_region(self):
        # 2026-12-13 真实案例：绝区零 WANZHOU1202 先在无标注的米游姬前瞻帖
        # (79682381) 出现，后到的汇总帖 (79684200) 写「国服：」，旧逻辑按首次
        # 出现定死 None → 日报永久「区域未标注」。
        bare = post("p1", subject="绝区零3.4前瞻兑换码", content="WANZHOU1202",
                    game_id=8)
        marked = post("p2", subject="【绝区零3.4】前瞻兑换码",
                      content="国服：WANZHOU1202", game_id=8)
        hits, _, _, _ = self.run_collect(payload([bare, marked]))
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["code"], "WANZHOU1202")
        self.assertEqual(hits[0]["region"], "国服")

    def test_region_not_overwritten_by_later_bare_post(self):
        marked = post("p1", subject="国服兑换码", content="国服兑换码：STARRAIL9A8B7C")
        bare = post("p2", subject="兑换码", content="STARRAIL9A8B7C")
        hits, _, _, _ = self.run_collect(payload([marked, bare]))
        self.assertEqual(hits[0]["region"], "国服")

    def test_nonzero_retcode_counts_as_failure(self):
        hits, failures, total, _ = self.run_collect({"retcode": 1034, "message": "captcha"})
        self.assertEqual((hits, failures, total), ([], 1, 1))

    def test_chinese_codes_in_search_result(self):
        p = post("p1", subject="【原神7.2】前瞻兑换码",
                 content="国服兑换码（中文）： 坏灭肇始之时 天才少年米提亚登场",
                 created=NOW - 3600, game_id=2)
        hits, _, _, _ = self.run_collect(payload([p]))
        self.assertEqual({h["code"] for h in hits},
                         {"坏灭肇始之时", "天才少年米提亚登场"})
        self.assertTrue(all(h["region"] == "国服" for h in hits))

    def test_keyword_failure_degrades(self):
        def router(url):
            if "bad" in url:
                raise RuntimeError("boom")
            return payload([post("p1")])

        hits, failures, total, _ = self.run_collect(router, keywords=("bad", "good"))
        self.assertEqual((failures, total), (1, 2))
        self.assertEqual(len(hits), 1)


class GamePathTests(unittest.TestCase):
    """GAME_PATH 决定码来源链接的路径段，缺项会静默回退成 /ys/。"""

    def test_every_known_gid_has_a_path(self):
        # GAME_ID_MAP 能识别的游戏，GAME_PATH 都必须有对应路径段，
        # 否则链接回退成 /ys/（星布谷地就这样错了很久，状态里 7 条链接全指错）
        missing = set(c.GAME_ID_MAP) - set(c.GAME_PATH)
        self.assertEqual(missing, set(), f"这些 gid 缺路径段，链接会错: {missing}")

    def test_planet_is_the_path_for_xbgd(self):
        # 2026-12-14 实测：/planet/article/<id> → 200，/xbgd/article/<id> → 404
        self.assertEqual(c.GAME_PATH[10], "planet")

    def test_known_paths_unchanged(self):
        # 已有路径不能被误改：这些是长期验证过的。
        # 注意 4=未定事件簿 是 "wd" 不是 "bh3"（曾误写，靠官方社区地址判定：
        # miyoushe.com/wd = 未定事件簿，/bh3 = 崩坏3。两者都返回 200，状态码区分不了）。
        expect = {1: "bh3", 2: "ys", 3: "bh2", 4: "wd", 6: "sr", 8: "zzz", 10: "planet"}
        for gid, path in expect.items():
            self.assertEqual(c.GAME_PATH[gid], path, f"gid={gid} 路径被改了")

    def test_paths_are_unique_per_game(self):
        # 每个游戏应有独立路径段：两个 gid 共用同一路径说明映射写错了
        # （4:b h3 与 1:bh3 撞车正是这个错）
        paths = list(c.GAME_PATH.values())
        self.assertEqual(len(paths), len(set(paths)),
                         f"路径段重复，说明有 gid 映射错: {c.GAME_PATH}")


if __name__ == "__main__":
    unittest.main()
