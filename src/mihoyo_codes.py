"""米游社搜索 + 兑换码识别（P2）。

搜索接口（旧哨兵已验证）：
    GET https://bbs-api.miyoushe.com/post/wapi/searchPosts?keyword=…&page_size=10
按相关度排序、单页最多 10 条，拿不到严格时间序；用 fresh_hours 做新鲜度闸门。
"""

import json
import re
import time
import urllib.parse
from dataclasses import dataclass
from typing import Optional, Tuple

from mihoyo_http import http_json, search_posts

SEARCH_API = "https://bbs-api.miyoushe.com/post/wapi/searchPosts"
# 搜索接口把正文截断到 100 字符；码常在末尾（国际服段），必须补全文才抓得到。
CONTENT_TRUNCATED_LEN = 100
POST_FULL_API = "https://bbs-api.miyoushe.com/post/wapi/getPostFull"
DEFAULT_KEYWORDS = (
    "兑换码", "前瞻直播兑换码", "礼包码", "兑换中心", "版本福利",
    # 前瞻码常被整理进「总结/省流版」帖，正文里码最全，单独搜这一类
    "前瞻直播内容总结", "前瞻总结", "省流", "直播总结",
    # 「隐藏兑换码汇总」这类老版本码合集，码多为纯字母英文短语
    "隐藏兑换码", "兑换码汇总",
)
DEFAULT_EXCLUDE = ("崩坏3", "未定事件簿", "崩坏学园2")
# 搜索结果按相关度排序、单页只取 10 条：窗口太长会让老帖占满结果、挤掉新帖；
# 太短又会漏掉沉下去的前瞻码。30 天(720h)实测偏长，2026-11-29 收紧到 14 天(336h)。
# 重复由 code 去重兜底，首轮 seed 也不会推送。
FRESH_HOURS = 336
PAGE_SIZE = 10
PAUSE_SECONDS = 0.3

GAME_ID_MAP = {
    1: "崩坏3", 2: "原神", 3: "崩坏学园2", 4: "未定事件簿",
    6: "崩坏：星穹铁道", 8: "绝区零", 10: "星布谷地",
}
# gid 10（星布谷地）的社区路径是 "planet"，"xbgd" 是 404（2026-12-14 实测）：
#   /planet/article/80179616 → 200    /xbgd/article/80179616 → 404
# 注意 /ys/ 打开也返回 200，但那是同一份 SPA 外壳（md5 与 /planet/ 相同），
# 仅凭 200 判断不了路径对错；能判断的是 /xbgd/ 404，说明路径段确实有校验。
# 此前缺这一项时回退成 "ys"，导致已推送的 7 个星布谷地码来源链接全是错的。
GAME_PATH = {1: "bh3", 2: "ys", 3: "bh2", 4: "wd", 6: "sr", 8: "zzz", 10: "planet"}
# 注：4（未定事件簿）的路径是 "wd"，曾误写为 "bh3"。两者都在服务器白名单里
# （都返回 200），所以 HTTP 状态码区分不出来，只能按官方社区地址判定：
# miyoushe.com/wd = 未定事件簿社区，miyoushe.com/bh3 = 崩坏3 社区。
# 此前因 DEFAULT_EXCLUDE 默认排除未定事件簿、它的码不产出，所以一直没暴露。

# 区域关键词（2026-12-13 修正）：
# 1) 去掉了 "usa"/"asia"/"euro" 这类裸英文词——它们是英文单词的子串，
#    "usage:"/"使用方法" 里的 usa 会把码误判成国际服，"Asian server" 之外的
#    普通英文也会误命中。改为带边界的形式（见 REGION_ASCII_RE）。
# 2) 中文词逐字子串匹配仍然足够：这些词不会出现在码的上下文常句里。
REGION_RULES = [
    ("国服", ("国服", "官服", "陆服", "米游社服", "cn_gf", "cn_qd")),
    ("国际服", ("国际服", "海外服", "亚服", "美服", "欧服", "台港澳", "港澳台",
                "global", "international")),
]
# 英文区域标识用词边界匹配（不分大小写），避免 usage→usa 这类子串误判。
REGION_ASCII_RE = re.compile(
    r"(?<![A-Za-z])(?:asia|usa|euro|eu|na|cht|os_)(?![A-Za-z])", re.I)

GAME_RULES = [
    ("原神", ("原神", "提瓦特", "旅行者", "原石", "空月之歌", "至冬", "祈愿")),
    ("崩坏：星穹铁道", ("星穹铁道", "星铁", "崩铁", "开拓者", "星琼", "星轨")),
    ("绝区零", ("绝区零", "绳匠", "菲林", "zzz", "零号空洞")),
    ("崩坏3", ("崩坏3", "崩坏三", "舰长", "水晶", "女武神")),
    ("未定事件簿", ("未定事件簿", "律师", "泪之约定")),
    # 2026-12-07：新游戏，码前缀 XBGD/MWDX 本身也是强识别词（帖 79976315，gid=10）
    ("星布谷地", ("星布谷地", "星谷米游姬", "xbgd", "mwdx")),
]

CONTEXT_KEYWORDS = (
    "兑换码", "兑换", "礼包码", "礼包", "礼品码", "cdkey", "cdk",
    "前瞻", "直播", "福利", "白嫖", "领取", "限时",
)

PREFIX_HINTS = (
    "GENSHIN", "STARRAIL", "ZZZ", "NAP", "HONKAI", "TOTHEMOON",
    "HSR", "GS", "SR", "MYS",
)

STOPWORDS = frozenset({
    "UID", "HTTP", "HTTPS", "WWW", "HTML", "GITHUB", "ANDROID", "IOS",
    "APK", "CPU", "GPU", "RAM", "USB", "PDF", "EXCEL", "WORD", "PPT",
    "VIP", "NPC", "DPS", "APP", "BUG", "PVP", "RPG", "FAQ", "API",
    "URL", "IDEA", "PNG", "JPEG", "MP4", "QPS", "SSD", "HDD", "JSON",
    "CDKEY", "CDKEYS", "LOGIN", "QQGROUP", "WECHAT", "TAPTAP", "BILIBILI",
    "MYSQL", "LINUX", "WINDOWS", "CHROME", "GMAIL", "GOOGLE", "APPLE",
    "STEAM", "EPIC", "PSN", "XBOX", "SONY", "MIHOYO", "HOYOVERSE",
    # 全文接口偶带回的 HTML 属性名/占位符（非兑换码）
    "CLASS", "DIVIDER", "CONTENTEDITABLE", "IMAGE", "UPLOAD", "UPLOADED",
    "FALSE", "TRUE", "NULL", "MIYOUSHE", "BAEDDC", "SPAN", "STYLE",
    "BUTTON", "SRC", "ALT", "TITLE", "WIDTH", "HEIGHT", "PLACEHOLDER",
})


def _looks_like_hash(token):
    """32 位十六进制串是资源 hash，不是兑换码。"""
    return len(token) == 32 and bool(re.fullmatch(r"[0-9A-F]{32}", token))

CANDIDATE_RE = re.compile(r"(?<![0-9A-Za-z])[0-9A-Z]{8,32}(?![0-9A-Za-z])")

# 国服前瞻码是中文短句（实测：坏灭肇始之时 / 星神阿哈祝福你），
# 只出现在「国服兑换码：」「国服：」「国际服：」这类标注之后。
# 2026-12-05：标注后的码常是逐行裸列（国服：\n码A\n码B），旧的 \n 截断导致全漏，
# 改为允许跨行，靠"下一标注/章节标题/书名号"收尾；CN_BLOCK/STOPWORDS 逐 token 挡噪音。
MARKER_RE = re.compile(
    r"(国服兑换码(?:（中文）|\(中文\))?|国际服兑换码|国服|国际服)\s*[:：]\s*"
    r"(.*?)(?=(?:国服兑换码|国际服兑换码|国服|国际服)\s*[:：]|【|=|"
    r"使用方法|UP池|卡池|新角色|新怪物|兑换渠道|有效期|$)",
    re.S,   # 允许段内跨行：码常逐行裸列
)
CN_TOKEN_RE = re.compile(r"^[\u4e00-\u9fff]{4,12}$")
ASCII_TOKEN_RE = re.compile(r"^[A-Za-z0-9]{3,32}$")
# 「国服：第一组：她所眷爱的世界」这类序号前缀：MARKER_RE 按空白切片后，
# 前缀会和真码粘成一个 token，两种形态规则都不匹配 → 整帖 6 个码全漏（79998279）。
# 只在有冒号时才剥，避免把正文里「第一组」这种普通词误剥成空串。
SEQ_PREFIX_RE = re.compile(r"^第[一二三四五六七八九十百\d]+[组个张条位部分]?\s*[:：]\s*")

# 「兑换码①：【永远不会抛弃你】」这类图文汇总帖的写法：序号 + 书名号包裹码。
# 码本身可以是中文短句或英文串，统一按国服/未标注处理（这类帖几乎都是国服码）。
BRACKET_CODE_RE = re.compile(
    r"兑换码\s*[$①-⑳⒊-⒛\d]?\s*[:：]?\s*【\s*([^】]{2,32}?)\s*】"
)
# 「兑换码：中文码A、中文码B、中文码C」这种顿号/空格列举，无任何括号标注。
# 用「兑换码：」引导 + 句内切片来定位，避免整段正文的普通中文被误判。
# 冒号可省略（帖子里常写「兑换码 永远不会抛弃你 …」）。用「。、，,」及
# 说明性连接词作为边界，避免把「兑换码有效期至…过期不候」整行吞进来。
CN_LIST_RE = re.compile(
    r"(?:兑换码|礼包码)\s*[:：]?\s*"
    r"([^\n。；;]{2,60}?)(?=不方便|请在|关注|更多|有效期|过期|使用|获取|领取|$)"
)
# 这里曾有一个 SEQ_MARK_RE = re.compile("[①②③④⑤⑥⑦⑧⑨⑩]")，用于早期「按序号
# ①②③ 切段再取码」的方案；该方案已由上面的 CN_LIST_RE 句内切片取代，常量于
# 2026-11-30 删除（0 引用）。若将来要按序号切段，可从 git 历史恢复该正则。
CN_BLOCK = ("兑换码", "兑换", "礼包", "前瞻", "有效期", "截止", "领取", "奖励",
            "角色", "武器", "版本", "直播", "获取", "官方", "设置", "关注",
            "点击", "游戏", "请", "账号", "入口", "方法", "步骤", "详情",
            "制作", "攻略", "支持", "三连", "一键", "如果", "帮助", "有所",
            # 富文本帖里"…兑换码和活动信息/各位旅行者提前点个关注…"被误切
            "信息", "旅行者", "提前", "活动信息", "各位",
            # "兑换码有效期…也会同步整理发布"被误切成码
            "也会", "同步", "整理", "发布", "再见", "下次",
            # 2026-12-14：汇总帖末尾的社区互动语。星布谷地 79894126 结尾是
            # 「欢迎补充」，被逐行裸列规则当成 4 字中文码（真实正文见 §12.27）。
            "欢迎", "补充", "留言", "评论", "下面", "底下",
            # 2026-12-14：原神 7.3 前瞻帖（79994389）标题含「兑换码」，其后紧跟的
            # 卡池名「千星祈愿/祈愿上半/祈愿下半」被标题引导规则当成中文码写入 state
            # 并推送。用卡池专属词拦这一类；三个误报都含「祈愿」，加它就够。
            # 「上半/下半」虽也出现在误报里，但是通用词，收进来会误伤正常码，故不收。
            "祈愿", "卡池")

# 纯字母隐藏码（如 ifyouarereadingthis / creationnymph）：无任何形态规律，
# 只能靠「隐藏/汇总/兑换码」强语境作闸门，再排除常见英文单词。
HIDDEN_STRONG_CTX = ("隐藏兑换码", "兑换码汇总", "隐藏兑换")
HIDDEN_TOKEN_RE = re.compile(r"(?<![A-Za-z])[A-Za-z]{5,24}(?![A-Za-z])")
ENGLISH_NOISE = frozenset("""
if you are reading this the a an and or of to in for is are be that welcome game games
player players guide guides new version versions event events reward rewards free get getall
all more about how what when where support like share please follow thanks thank very good
great best top up thisthat has have will can just now out here there them they their our
we you your my with from at by on as it its one two three first last next click copy use
using used make makes made open took take add addcode redeem code codes gift gifts bonus
normal sentence real very really also still only even much many some any such into over
after before because while which who whom whose what why how where when daily weekly event
class divider contenteditable image upload uploaded false true null miyoushe span style
button src alt title width height placeholder https http baeddc
global server asia europe america cn hk tw kr jp 亚服 美服 欧服 港澳台
""".upper().split())


@dataclass(frozen=True)
class CodeHit:
    code: str
    region: Optional[str]
    score: int
    reasons: Tuple[str, ...]


def detect_game(*texts):
    blob = " ".join(t for t in texts if t).lower()
    for game, words in GAME_RULES:
        if any(w.lower() in blob for w in words):
            return game
    return None


def _nearest_region(text, pos, window=200):
    best, best_dist = None, window + 1
    start = max(0, pos - window)
    for region, words in REGION_RULES:
        for word in words:
            idx = text.rfind(word, start, pos)
            if idx >= 0 and pos - idx < best_dist:
                best_dist = pos - idx
                best = region
    # 英文区域标识（asia/usa/euro/...）用词边界匹配，避免 usage→usa 之类子串误判
    for m in REGION_ASCII_RE.finditer(text, start, pos):
        dist = pos - m.start()
        if dist < best_dist:
            best_dist = dist
            best = "国际服"
    return best


def _has_context(text, pos, radius=90):
    start = max(0, pos - radius)
    end = min(len(text), pos + radius)
    window = text[start:end].lower()
    return any(k in window for k in CONTEXT_KEYWORDS)


# 「邀请码：CA8F6YS8BP」不是兑换码（回归邀请互助帖，2026-12-14 误报）。
# 这类帖标题常带「福利」，命中 _has_context 而被评分制收进来。
# 只拦「邀请码 + 冒号」紧跟码的强特征，不动语境词表，避免误伤正文里
# 同时写了兑换码和邀请码的汇总帖。
INVITE_LABEL_RE = re.compile(r"(?:邀请码|邀請碼|互助码|推薦碼|推荐码)\s*[:：]\s*$")


def _is_invite_code(text, pos, radius=12):
    return bool(INVITE_LABEL_RE.search(text[max(0, pos - radius):pos]))


def _looks_like_code(token):
    if token in STOPWORDS:
        return False
    if token.isdigit():
        return False
    if _looks_like_hash(token):
        return False
    letters = sum(c.isalpha() for c in token)
    if letters < 3:
        return False
    if len(set(token)) <= 2:
        return False
    return True


def extract(text, min_length=8, max_length=32, min_score=4):
    """评分制识别。宁可漏报也不误报。

    比旧哨兵多一条：纯字母且不以已知前缀开头的候选直接丢弃。
    原因：`礼包内含 Mystic Enhancement Ore` 会因「礼包」+长度加分，
    让 ENHANCEMENT 刚好达到阈值（旧哨兵已知误报）。
    """
    if not text:
        return []

    upper = text.upper()
    hits, seen = [], set()

    for match in CANDIDATE_RE.finditer(upper):
        token = match.group(0)
        if not (min_length <= len(token) <= max_length):
            continue
        if token in seen or not _looks_like_code(token):
            continue
        if token.isalpha() and not token.startswith(PREFIX_HINTS):
            continue

        pos = match.start()
        if _is_invite_code(text, pos):
            continue
        score, reasons = 1, ["形态符合"]
        if _has_context(text, pos):
            score += 2
            reasons.append("附近有兑换码语境")
        if token.startswith(PREFIX_HINTS):
            score += 2
            reasons.append("命中已知前缀")
        if any(c.isdigit() for c in token) and any(c.isalpha() for c in token):
            score += 1
            reasons.append("字母数字混合")
        if 10 <= len(token) <= 16:
            score += 1
            reasons.append("长度典型")

        if score >= min_score:
            seen.add(token)
            hits.append(CodeHit(token, _nearest_region(text, pos), score, reasons))

    hits.sort(key=lambda h: (-h.score, h.code))
    return hits


def extract_marked(text):
    """抽取「国服/国际服：」标注后的中文短语或英文短语兑换码。

    只认标注之后的空白分隔片段，避免整段正文里的普通中文被误判。
    国际服码不要求已知前缀（如 nevergonnagive / aha）。
    """
    hits, seen = [], set()
    for match in MARKER_RE.finditer(text or ""):
        marker, segment = match.group(1), match.group(2)
        region = "国际服" if "国际" in marker else "国服"
        for token in re.split(r"[\s,，、;；/|]+", segment):
            token = token.strip().strip("()（）")   # 去掉「(中文也是兑换码)」这类括号说明
            token = SEQ_PREFIX_RE.sub("", token)    # 剥「第一组：」序号前缀
            if not token:
                continue
            if CN_TOKEN_RE.match(token):
                if any(block in token for block in CN_BLOCK):
                    continue
                code = token
            elif ASCII_TOKEN_RE.match(token):
                code = token.upper()
                if code in STOPWORDS or code.isdigit():
                    continue
            else:
                continue
            if code in seen:
                continue
            seen.add(code)
            hits.append(CodeHit(code, region, 6, ("标注区域兑换码",)))
    return hits


def extract_bracketed(text):
    """抽取「兑换码①：【码】」书名号里的码（中文短句或英文串）。

    这类汇总帖很常见（尤其省流版），码形态完全无规律，靠标注结构识别最稳。
    """
    hits, seen = [], set()
    for match in BRACKET_CODE_RE.finditer(text or ""):
        token = match.group(1).strip()
        if CN_TOKEN_RE.match(token):
            if any(block in token for block in CN_BLOCK):
                continue
            code = token
        elif ASCII_TOKEN_RE.match(token):
            code = token.upper()
            if code in STOPWORDS or code.isdigit():
                continue
        else:
            continue
        if code in seen:
            continue
        seen.add(code)
        hits.append(CodeHit(code, "国服", 6, ("书名号标注兑换码",)))
    return hits


def extract_cn_list(text):
    """抽取「兑换码：中文码A、中文码B」顿号/空格列举的无标注中文码。

    只认「兑换码：」引导后的同一行片段，再按分隔符切片、逐片过中文形态与停用词，
    兼顾「前瞻直播兑换码：永远不会抛弃你、…」这类无括号写法。

    句中断言（2026-12-13）：排除「中文/英文/下方…兑换码」这类**描述性**组合，
    以及紧跟「与/和/及/跟」的引导词——真引导词后面直接就是码，不会接连词。
    真实误报：原神 80031893 正文「国服中文兑换码与国际服英文兑换码都已经整理
    在下方，单行直接复…」被切成「单行直接复」当码（补取全文失败时才出现）。
    """
    hits, seen = [], set()
    for match in CN_LIST_RE.finditer(text or ""):
        before = (text or "")[max(0, match.start() - 2):match.start()]
        seg = match.group(1)
        if any(w in before for w in ("中文", "英文", "以下", "下方", "上述")):
            continue
        if seg[:1] in ("与", "和", "及", "跟", "或"):
            continue
        for token in re.split(r"[\s、，,;；/|]+", seg):
            token = token.strip()
            if not CN_TOKEN_RE.match(token):
                continue
            if any(block in token for block in CN_BLOCK):
                continue
            if token in seen:
                continue
            seen.add(token)
            hits.append(CodeHit(token, "国服", 5, ("兑换码引导中文列举",)))
    return hits


def extract_heading_codes(text):
    """抽取「XX前瞻兑换码」标题行之后、紧邻的连续中文短行（富文本帖常见写法）。

    这类帖把码放在 <h1> 里、以标题「7.3版本「XX」前瞻兑换码」引导，没有「国服：」标注。
    规则要严：标题必须含"兑换码"且不太长（排除正文长句），其后只取连续的、纯中文
    4–12 字短行，遇到非中文码形态（有效期/日期/卡池等）即停。
    """
    hits, seen = [], set()
    lines = [ln.strip() for ln in (text or "").split("\n") if ln.strip()]
    for i, line in enumerate(lines):
        if "兑换码" not in line or len(line) > 25:
            continue
        for nxt in lines[i + 1:]:
            if not CN_TOKEN_RE.match(nxt) or any(b in nxt for b in CN_BLOCK):
                break
            if nxt in seen:
                continue
            seen.add(nxt)
            hits.append(CodeHit(nxt, "国服", 5, ("标题引导中文码",)))
    return hits


def extract_intro_codes(text):
    """抽取「标题即引导 + 次行一个裸英数码」的官方前瞻帖写法。

    真实案例（绝区零官方/米游姬，2026-12-13 用户提供的四篇）：
    - 79682381 标题「绝区零3.4前瞻兑换码」→ 次行 `WANZHOU1202`
    - 78821372 标题「绝区零3.3前瞻兑换码」→ 次行 `PHOENIX1021`
    - 79681345 标题「兑换码」         → 次行 `WANZHOU1202`
    这三篇全篇不写「国服/国际服」，`_nearest_region` 只能给 None，日报里就落到
    「区域未标注」。但同一枚码在 79684200 明确写作「国服：WANZHOU1202」，
    78805262 写作「国服兑换码：phoenix1021」——**官方前瞻帖的裸码就是国服码**，
    国际服码必然带标注或走 PTPL/JRNY2SKY 这类前缀。

    因此这类「标题即引导 + 紧邻次行裸英数码」按国服处理（score=5，与
    extract_listing_codes 同档，低于「标注区域」的 6）。
    只认紧邻的**第一行**：更远的行可能是正文里的卡池/版本号，不猜。

    引导行必须像**标题**：含「兑换码」、不太长、且**不以冒号结尾**。
    这样能排除「具体兑换码（可直接复制）：」这类列表引导行——那是
    extract_listing_codes 的地盘，那种帖的码没有区域标注，不该硬套国服。
    标题常带后缀表情（「绝区零3.4前瞻兑换码_(米游姬-撒花)」），故用包含而非结尾判断。
    引导行自带「国际服/Global」时改判国际服。
    """
    hits, seen = [], set()
    lines = [ln.strip() for ln in (text or "").split("\n") if ln.strip()]
    for i, line in enumerate(lines):
        if "兑换码" not in line or len(line) > 25:
            continue
        if line.endswith(("：", ":")):
            continue          # 列表引导行交给 extract_listing_codes
        if i + 1 >= len(lines):
            continue
        nxt = lines[i + 1]
        if not re.fullmatch(r"[A-Za-z0-9]{6,32}", nxt):
            continue
        code = nxt.upper()
        if code in seen or code in STOPWORDS or _looks_like_hash(code):
            continue
        if code.isdigit() or not any(c.isalpha() for c in code):
            continue          # 纯数字（日期/版本号）不是码
        low = line.lower()
        region = "国际服" if ("国际服" in line or "global" in low
                             or "international" in low) else "国服"
        seen.add(code)
        hits.append(CodeHit(code, region, 5, ("标题引导次行裸码",)))
    return hits


def extract_listing_codes(text):
    """抽取「兑换码汇总」帖中，引导行后逐行裸列的兑换码。

    真实案例：
    - 星布谷地汇总帖 79976315：「具体兑换码（可直接复制）：」后 11 个码独占一行、
      夹着「奖励说明」行；码以非常见前缀 XBGD 开头、大小写混合、最短 7 位。
    - 原神前瞻汇总帖 80031893：「国服前瞻兑换码（合计300原石）」标题后隔一行说明，
      再逐行 3 个中文码；「国际服前瞻兑换码（Global Server）」后 3 个英文码。

    在「兑换码引导 + 逐行裸列」的强语境下，6–32 位纯字母数字行或 4–12 字纯中文行
    就是码。允许标题后跳过最多 2 行说明（超过则结束，避免吞进无关内容）。
    """
    hits, seen = [], set()
    active, skipped, region = False, 0, None
    for line in (text or "").split("\n"):
        line = line.strip()
        if "兑换码" in line and len(line) < 40:
            active, skipped = True, 0
            # 英文码的区域继承引导标题：「国际服前瞻兑换码（Global Server）」→ 国际服。
            # 先判国际服再判国服；标题无区域标注时保持 None（区域未标注）。
            low = line.lower()
            if "国际服" in line or "海外" in line or "global" in low or "international" in low:
                region = "国际服"
            elif "国服" in line or "官服" in line:
                region = "国服"
            else:
                region = None
            continue
        if not active:
            continue
        if line.startswith("#"):           # 话题标签，列表结束
            active = False
            continue
        # 章节标题（以冒号结尾的短行，如「卡池：」「新角色：」「活动：」）表示码列表
        # 已结束；否则其后的中文短行（「上半女皇达妮卡」等卡池描述）会被误当码。
        # 「兑换码：」这类引导行已在上面处理，不会走到这里。
        if len(line) <= 12 and (line.endswith("：") or line.endswith(":")):
            active = False
            continue
        if re.fullmatch(r"[A-Za-z0-9]{6,32}", line):
            code = line.upper()
            if code not in seen and code not in STOPWORDS:
                seen.add(code)
                hits.append(CodeHit(code, region, 5, ("兑换码引导逐行裸列",)))
            skipped = 0
            continue
        if CN_TOKEN_RE.match(line) and not any(b in line for b in CN_BLOCK):
            if line not in seen:
                seen.add(line)
                hits.append(CodeHit(line, "国服", 5, ("兑换码引导逐行中文码",)))
            skipped = 0
            continue
        skipped += 1
        if skipped > 2:                    # 说明行最多跳 2 行
            active = False
    return hits


def extract_hidden_ascii(text):
    """抽取「隐藏兑换码汇总」类帖里的纯字母英文码。

    这类码（ifyouarereadingthis / creationnymph 等）没有形态规律，也没有
    「兑换码：」引导，只能靠强语境词作闸门 + 常见英文单词黑名单来识别，
    避免把普通英文句子误当码。
    """
    if not text or not any(k in text for k in HIDDEN_STRONG_CTX):
        return []
    hits, seen = [], set()
    for match in HIDDEN_TOKEN_RE.finditer(text):
        token = match.group(0).upper()
        if token in ENGLISH_NOISE or token in seen or _looks_like_hash(token):
            continue
        seen.add(token)
        hits.append(CodeHit(token, None, 5, ("强语境隐藏码",)))
    return hits


def fetch_full_body(post_id):
    """补取帖子全文；失败返回空串（调用方回退到已截断的 body）。"""
    try:
        data = http_json(f"{POST_FULL_API}?post_id={post_id}&read=1")
        outer = (data.get("data") or {}).get("post") or {}
        post = outer.get("post") or outer   # 接口嵌套 data.post.post.content
        content = str(post.get("content") or "")
        # 部分帖子的 content 是 JSON 字符串：{"describe":"正文...","imgs":[...]}。
        # 不解析的话码前的字面 "\n" 会被 upper() 成 N 粘到码上（XBGD1204→NXBGD1204），
        # 且 JSON 噪音会误报；解析出 describe 并把字面 \n 转成真换行。
        if content.lstrip().startswith("{"):
            try:
                obj = json.loads(content)
                if isinstance(obj, dict) and isinstance(obj.get("describe"), str):
                    content = obj["describe"].replace("\\n", "\n")
            except (ValueError, TypeError):
                pass
        # 富文本 HTML：块级标签转换行（保留逐行结构），内联标签去掉、保留文本。
        # 不清洗会把 <span> 里的中文码漏掉、把 class/divider 等属性名当码。
        content = re.sub(r"</?(?:h[1-6]|p|div|br|li|tr)[^>]*>", "\n", content)
        content = re.sub(r"<[^>]+>", "", content)
        return re.sub(r"\n{2,}", "\n", content).strip()
    except Exception:
        return ""


def find_codes(text):
    """字母数字启发式 + 标注/书名号/中文列举/隐藏英文码，合并去重。

    隐藏码子串抑制（2026-12-12 帖 80203144）：`extract_hidden_ascii` 会从
    完整码 `4A5DU8BBHXT3` 里切出 `BBHXT` 当新码推给用户。只对隐藏码规则
    做子串抑制——其它路径的真码可能是子串（XBGD1204 ⊂ XBGD1204CC），不能误杀。
    """
    hits = list(extract(text))
    have = {h.code for h in hits}
    for hit in (extract_marked(text) + extract_bracketed(text)
                + extract_cn_list(text) + extract_heading_codes(text)
                + extract_intro_codes(text) + extract_listing_codes(text)):
        if hit.code not in have:
            have.add(hit.code)
            hits.append(hit)
            continue
        # 同帖内同码：extract() 先按位置给出 region（常为 None），后到的结构化规则
        # 更可信（如「标题引导次行裸码」判国服）。只补空，不推翻已有标注。
        for h in hits:
            if h.code == hit.code and h.region is None and hit.region:
                hits[hits.index(h)] = CodeHit(h.code, hit.region, h.score, h.reasons)
                break
    # 隐藏码：若是已识别码的子串则丢弃（have 随接受增长，也防隐藏码互相包含）
    for hit in extract_hidden_ascii(text):
        if hit.code in have:
            continue
        if any(hit.code != c and hit.code in c for c in have):
            continue
        have.add(hit.code)
        hits.append(hit)
    return hits


def collect_codes(now=None, keywords=None, page_size=PAGE_SIZE,
                  fresh_hours=FRESH_HOURS, exclude=None, risk=None, gids=None):
    """返回 (hits, 失败请求数, 总请求数)。单个关键词失败只降级。

    gids 可选：关注的游戏 gid 列表。None = 不分游戏（旧行为，全站混合搜索）。
      传了就按游戏逐个搜（gids 参数只接受单值，多值会被忽略——实测 gids=2,6
      只返回 gid=2 的结果）。分游戏搜是有必要的：混合搜索每词只取 top10，
      热门游戏会把冷门游戏整个挤掉——实测「兑换码」top10 里绝区零占 0 条，
      改成 gids=8 后 79682381/79681345/79684200 这些前瞻帖才出现。
    risk 可选：传入 list 则记录每个失败关键词的 retcode（风控/异常统计用）。
    """
    now = time.time() if now is None else now
    cutoff = now - fresh_hours * 3600
    excluded = {str(g).strip() for g in (exclude or DEFAULT_EXCLUDE)}

    hits, failures, total = [], 0, 0
    seen_pid, by_code = set(), {}

    # 搜索单元 = (gid, 关键词)。gids=None 时退化成「不分游戏」的单一维度。
    targets = [(None, kw) for kw in (keywords or DEFAULT_KEYWORDS)]
    if gids:
        targets = [(str(g), kw) for g in gids
                   for kw in (keywords or DEFAULT_KEYWORDS)]

    for gid, keyword in targets:
        total += 1
        params = {"keyword": keyword, "page_size": page_size}
        if gid:
            params["gids"] = gid
        query = urllib.parse.urlencode(params)
        src = f"搜索({keyword}@{GAME_ID_MAP.get(int(gid), gid)})" if gid else f"搜索({keyword})"
        # 失败处理收进 search_posts（与头像/活动共用一份），这里只管取数。
        # label 直接用 src：它已含关键词与 gid，重复拼关键词会出现「搜索(兑换码) '兑换码'」。
        data, failed = search_posts(
            SEARCH_API + "?" + query, src,
            risk=risk, pause=PAUSE_SECONDS, fetch=http_json)
        if failed:
            failures += 1
            continue

        # 按游戏搜时，接口偶尔会串味（返回非该 gid 的帖）：以 post.game_id 为准再挡一次。
        want_gid = int(gid) if gid else None
        for wrapper in (data.get("data") or {}).get("posts") or []:
            post = wrapper.get("post") or {}
            post_id = str(post.get("post_id") or "")
            if not post_id or post_id in seen_pid:
                continue
            post_gid = post.get("game_id")
            if want_gid is not None and post_gid is not None and post_gid != want_gid:
                continue
            created = int(post.get("created_at") or 0)
            if created and created < cutoff:
                continue
            seen_pid.add(post_id)

            title = str(post.get("subject") or "")
            body = str(post.get("content") or "")
            # 搜索接口把正文截到 100 字符，码常在末尾（国际服段）被截掉。
            # 对疑似截断的帖补取全文；失败则回退到已截断的 body，不影响主流程。
            if len(body) >= CONTENT_TRUNCATED_LEN:
                full = fetch_full_body(post_id)
                if full:
                    body = full
                else:
                    print(time.strftime("%H:%M:%S"),
                          f"[WARN] 补取全文失败 post={post_id}，用截断正文", flush=True)
            game = detect_game(title, body) or GAME_ID_MAP.get(post.get("game_id"))
            if game and game in excluded:
                continue

            path = GAME_PATH.get(post.get("game_id"), "ys")
            url = f"https://www.miyoushe.com/{path}/article/{post_id}"
            for hit in find_codes(f"{title}\n{body}"):
                # 同一条码可能出现在多篇帖子里：先撞到的那篇没写区域、后到的写了，
                # 旧逻辑按首次出现定死 region，于是永久「区域未标注」
                # （实例：绝区零 WANZHOU1202，帖 79682381 无标注 → 79684200 写「国服：」）。
                # 改为「有标注的覆盖无标注的」，同标注不覆盖（先到的标题/URL 保留）。
                old = by_code.get(hit.code)
                if old is not None:
                    if old["region"] is None and hit.region:
                        old["region"] = hit.region
                    continue
                row = {
                    "code": hit.code, "region": hit.region, "score": hit.score,
                    "game": game, "title": title, "url": url,
                    "source": (f"米游社搜索({keyword}@{GAME_ID_MAP.get(int(gid), gid)})"
                               if gid else f"米游社搜索({keyword})"),
                }
                by_code[hit.code] = row
                hits.append(row)
        time.sleep(PAUSE_SECONDS)

    hits.sort(key=lambda h: (h["game"] or "", h["code"]))
    return hits, failures, total
