"""米游社福利监测 + 兑换码提醒（P2）。

只读、免登录。一轮做三件事：
    1. 拉公告 / 活动 / 资讯（官方接口）
    2. 拉搜索结果并识别兑换码
    3. 合并成一条日报：有 PUSHPLUS_TOKEN 就推送，否则只打印

接口实测（2026-11-17）：
    GET /painter/wapi/getNewsList?client_type=4&gids=<2|6|8>&page_size=N&type=<1公告|2活动|3资讯>
    GET https://bbs-api.miyoushe.com/post/wapi/searchPosts?keyword=…&page_size=10

推送节奏（2026-11-27 起）：
    GitHub 定时派发一天只兑现少数几次且时刻随机，所以 cron 改成密打（每 30 分钟），
    由本脚本按「北京时间分槽」去重：早报 09-12 / 午报 12-18 / 晚报 18-24，
    每槽每天最多推一条日报；新兑换码不受槽限制，随时推。
    09:00 前为夜间静默：不推送、不登记，内容攒到早报第一轮一起发。
    静默期若有内容且距 09:00 ≤ MAX_QUIET_SLEEP，本轮原地等到 09:00 再推（最多 5.5h）。

风控要点：
    * 必须带 Accept-Encoding: gzip, deflate 并手动解压，否则会被判 1034
    * 请求之间留间隔；单源失败只降级

用法：
    python watch_mihoyo.py                 # 拉一轮，有新内容就打印/推送
    python watch_mihoyo.py --dry-run       # 只打印，不推送、不写状态
    python watch_mihoyo.py --seed          # 只登记历史，不推送
    python watch_mihoyo.py --codes-only    # 只搜兑换码（仅手动；定时已改密打，不再调度）
    python watch_mihoyo.py --test-push     # 只发一条测试推送，不抓取、不写状态
    python watch_mihoyo.py --report        # 打印近 14 天到达/覆盖统计，不抓取
    python watch_mihoyo.py --page-size 20
"""

import html as htmllib
import json
import os
import re
import sys
import time
import urllib.request

import mihoyo_avatars
import mihoyo_codes
import mihoyo_events
from mihoyo_http import TIMEOUT, UA, decode_body, http_json

API_BASE = "https://bbs-api-static.miyoushe.com"
NEWS_URL = API_BASE + "/painter/wapi/getNewsList"

# gid -> (游戏名, 文章路径)。2/6/8 已实测；崩坏3 的 gid 待验证，先不纳入。
GAMES = {
    "2": ("原神", "ys"),
    "6": ("崩坏：星穹铁道", "sr"),
    "8": ("绝区零", "zzz"),
}
TYPES = {1: "公告", 2: "活动", 3: "资讯"}
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_PATH = os.path.join(ROOT, "state", "seen_news.json")
PAGE_SIZE = 10
KEEP_DAYS = 90
REPORT_DAYS = 14
PAUSE_SECONDS = 0.3

TAG_RE = re.compile(r"<[^>]+>")


class ApiError(RuntimeError):
    """接口返回非零 retcode。带结构化 retcode 属性，供风控统计直接读取。

    2026-12-08：此前把 retcode 拼进异常字符串、再由 collect 用正则抠回，
    属于「编码→字符串→解码」的往返；改为异常自带属性，调用方只读属性。
    """
    def __init__(self, msg, retcode=None):
        super().__init__(msg)
        self.retcode = retcode


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def strip_html(raw):
    text = TAG_RE.sub(" ", raw or "")
    text = htmllib.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def normalize(item, gid, typ):
    """把列表项压成扁平结构；缺 post_id 的直接丢弃。"""
    post = item.get("post") or {}
    post_id = str(post.get("post_id") or "")
    if not post_id:
        return None
    name, path = GAMES[gid]
    summary = strip_html(item.get("text_summary") or "") or strip_html(post.get("content") or "")
    return {
        "post_id": post_id,
        "title": str(post.get("subject") or "").strip(),
        "summary": summary[:300],
        "game": name,
        "type": TYPES[typ],
        "type_id": typ,
        "url": f"https://www.miyoushe.com/{path}/article/{post_id}",
        "created_at": int(post.get("created_at") or 0),
    }


def wanted(item):
    """三类资讯全部推送。保留此函数作为过滤策略的单一入口，便于日后恢复筛选。"""
    return True


def fetch_list(gid, typ, page_size=PAGE_SIZE):
    query = "client_type=4&gids={}&page_size={}&type={}".format(gid, page_size, typ)
    data = http_json(NEWS_URL + "?" + query)
    if data.get("retcode") != 0:
        raise ApiError(
            f"getNewsList gid={gid} type={typ} retcode={data.get('retcode')} "
            f"{data.get('message')}",
            retcode=data.get("retcode"),
        )
    items = []
    for raw in (data.get("data") or {}).get("list") or []:
        item = normalize(raw, gid, typ)
        if item:
            items.append(item)
    return items


def collect(page_size=PAGE_SIZE, risk=None, timings=None, games=None):
    """拉关注游戏的公告/活动/资讯；单体失败只降级，不影响其它。

    games 可选：关注游戏名元组（parse_games 的结果）。None = 全部三款。
    risk 可选：传入 list 则记录每个失败源的 retcode（风控/异常统计用）。
    timings 可选：传入 list 则记录每个源的耗时（含冷启动，用于定位慢源）。
    """
    items, failures, total = {}, 0, 0
    wanted = None if games is None else set(games)
    for gid in GAMES:
        if wanted is not None and GAMES[gid][0] not in wanted:
            continue          # 未关注的游戏连请求都不发
        for typ in TYPES:
            total += 1
            src = f"{GAMES[gid][0]}/{TYPES[typ]}"
            t_src = time.time()
            try:
                batch = fetch_list(gid, typ, page_size)
                if len(batch) >= page_size:
                    log(f"[WARN] {src} 返回 {len(batch)} 条 = page_size({page_size})，可能漏掉更早内容")
                for item in batch:
                    items.setdefault(item["post_id"], item)
            except Exception as e:
                failures += 1
                # 结构化读取：ApiError 自带 retcode；HTTP 层异常无 retcode → None
                if risk is not None:
                    risk.append({"source": src,
                                 "retcode": getattr(e, "retcode", None),
                                 "msg": str(e)[:160]})
                log(f"[WARN] {src} 拉取失败：{e}")
            finally:
                if timings is not None:
                    timings.append({"source": src,
                                    "secs": round(time.time() - t_src, 1)})
            time.sleep(PAUSE_SECONDS)
    return list(items.values()), failures, total


def empty_seen():
    return {"posts": {}, "codes": {}}


# ---- 派发健康度告警（2026-12-13，用户选的方案 C）--------------------
# GitHub 的 schedule 是概率派发：cron 每 30 分钟一个点（一天 48 点），实测只兑现
# 1~5 次/天。12-13 全天只兑现 1 次，三个槽位一个都没占上——内容本身没有新帖，
# 但「那天到底有没有派发」用户无从知道。这里在下一轮成功运行时补一条告警。
#
# 开关：环境变量 WATCH_GAP_ALERT=0 关闭；不设或其它值则开启（默认开）。
# 之所以默认开：告警只在「真的超时」时发，正常日不会打扰；显式设 0 才静默。
GAP_ALERT_ENV = "WATCH_GAP_ALERT"
# 阈值取 24h，不是 20h。实测跨夜空窗本来就长：cron 整夜不派发，历史最大 17.4h
# （12-10 17:31 → 12-11 10:55）。阈值定 20h 只剩 2.6h 余量，派发稍微漂一点就日日误报，
# 正好毁掉这个方案「零噪音」的唯一理由。24h 才有意义：一天里至少该有一次派发。
GAP_ALERT_HOURS = 24.0     # 距上一轮超过该小时数视为派发中断（一天至少应有一次）
GAP_ALERT_COOLDOWN_H = 6.0 # 同一中断最多每 6h 提醒一次，避免连轮刷屏


# ---- 功能开关（2026-12-13）--------------------------------------------
# 开源项目：有人只要兑换码，有人不需要动态头像。每个可选功能一个独立开关。
# 统一语义（与 GAP_ALERT 一致）：0/false/off/no 关闭，未设或其它值开启。
# 默认开是为了升级无感知——老用户不设任何变量，行为与现在完全一样。
AVATARS_ENV = "WATCH_AVATARS"


def feature_enabled(name, env=None):
    """功能开关：<name>=0/false/off/no 关闭，未设或其它值开启（默认开）。"""
    raw = env if env is not None else os.environ.get(name, "")
    return str(raw).strip().lower() not in ("0", "false", "off", "no")


def gap_alert_enabled(env=None):
    """派发告警开关：WATCH_GAP_ALERT=0/false/off/no 关闭，其余（含未设）开启。"""
    return feature_enabled(GAP_ALERT_ENV, env)


# ---- 游戏开关（2026-12-14）--------------------------------------------
# 有人只玩原神，有人只玩绝区零。WATCH_GAMES 竖向贯穿四路采集：
#   资讯（哪些 gid 要拉）、兑换码（按 gids 分游戏搜）、动态头像（过滤）、活动（星铁才跑）。
# 签到不联动（CHECKIN_ENABLED 独立）：签到按账号已绑角色走，与「关注什么」是两件事。
GAMES_ENV = "WATCH_GAMES"
# 星铁是「官方活动」和「动态头像」两路的门槛（2026-12-14 用户确认）：
# 那个博主只发星铁帖；头像也按「只关注哪款就只收哪款」处理。
# 写死成常量，避免字符串在各处抄错（中文全角冒号很容易敲成半角）。
STARRAL = "崩坏：星穹铁道"
# 配置写中文名，也接受常见别名/英文缩写，省得用户去查游戏全名怎么写。
GAME_ALIASES = {
    "原神": "原神", "ys": "原神", "genshin": "原神",
    "崩坏：星穹铁道": "崩坏：星穹铁道", "崩坏:星穹铁道": "崩坏：星穹铁道",
    "星穹铁道": "崩坏：星穹铁道", "星铁": "崩坏：星穹铁道", "崩铁": "崩坏：星穹铁道",
    "sr": "崩坏：星穹铁道", "hsr": "崩坏：星穹铁道", "starrail": "崩坏：星穹铁道",
    "绝区零": "绝区零", "zzz": "绝区零",
}
# 只覆盖主抓的三款（资讯接口实测可用 + 头像/活动有对应逻辑）；
# 星布谷地只在兑换码搜索里出现，不能作为独立关注目标。
WATCHABLE_GAMES = tuple(name for name, _ in GAMES.values())


def parse_games(raw=None):
    """解析 WATCH_GAMES → 关注游戏名元组（保持 GAMES 里的顺序，去重）。

    未设或空白 → 全部三款（默认行为不变）。
    认不出的条目忽略并告警；全部认不出 → 回退全部，避免一个笔误让监控彻底静默。
    """
    raw = os.environ.get(GAMES_ENV, "") if raw is None else raw
    text = str(raw or "").strip()
    if not text:
        return WATCHABLE_GAMES
    wanted, unknown = set(), []
    for part in re.split(r"[,，、;；\s]+", text):
        part = part.strip()
        if not part:
            continue
        name = GAME_ALIASES.get(part.lower() if part.isascii() else part)
        if name is None:
            # 别名键里中文区分大小写无意义，英文键用小写；这里两种都试
            name = GAME_ALIASES.get(part)
        if name is None:
            unknown.append(part)
        else:
            wanted.add(name)
    if unknown:
        log(f"[WARN] {GAMES_ENV} 里这些游戏认不出，已忽略：{'、'.join(unknown)}"
            f"（可用：{'、'.join(WATCHABLE_GAMES)}）")
    if not wanted:
        log(f"[WARN] {GAMES_ENV}={text!r} 没解析出任何可用游戏，回退为全部三款")
        return WATCHABLE_GAMES
    return tuple(g for g in WATCHABLE_GAMES if g in wanted)


def game_ids(games):
    """关注游戏 → gid 列表（资讯采集 / 兑换码按 gids 搜都要用）。"""
    keep = set(games)
    return [gid for gid, (name, _) in GAMES.items() if name in keep]


def check_dispatch_gap(seen, gap_min, today, now=None):
    """判断本轮是否该发派发中断告警；返回告警行列表（空 = 不告警）。

    pending 兜底：夜间静默时判定出中断只会记 pending（半夜不打扰），
    由下一次非静默的运行真正发出——否则那轮 gap 已经变小，告警就永久丢了。
    不写状态——由调用方在推送成功后调 mark_gap_alert 登记，避免推送失败也压掉告警。
    """
    pending = bool(seen.get("gap_pending"))
    if gap_min is None and not pending:
        return []
    now = time.time() if now is None else now
    gap_min = float(gap_min or 0)
    gap_h = gap_min / 60.0
    if gap_h < GAP_ALERT_HOURS and not pending:
        return []
    last = seen.get("gap_alert")
    if isinstance(last, dict):
        try:
            last_t = time.mktime(time.strptime(str(last.get("at") or ""), "%Y-%m-%d %H:%M"))
            if (now - last_t) / 3600 < GAP_ALERT_COOLDOWN_H:
                return []
        except (ValueError, TypeError):
            pass
    prev_at = str((seen.get("runs") or [{}])[-1].get("at") or "未知")
    span = (f"**{gap_h:.0f}h{int(gap_min % 60):02d}m**" if gap_h >= 1
            else "**未知**（可能跨天未成功运行）")
    return [
        f"## 监控派发中断提醒 {today}",
        "",
        f"上一轮运行是 **{prev_at}**，距本轮已 {span}"
        f"（阈值 {GAP_ALERT_HOURS:.0f}h）。",
        "",
        "GitHub Actions 的定时派发是概率性的，这段空窗内的新内容可能没被及时推送。",
        "本轮已恢复正常，缺失内容会随本轮结果补发。",
        "",
        "---",
        "如需关闭此提醒：仓库 Variables 里设 `WATCH_GAP_ALERT=0`。",    ]


def maybe_alert_gap(seen, gap_min, today, dry=False, now=None):
    """派发中断告警：独立于日报/即时两个通道，不占槽、不影响去重。

    返回 (是否已处理, 是否推送失败)。夜间静默只记 pending，不推送。
    """
    if not gap_alert_enabled():
        return False, False
    lines = check_dispatch_gap(seen, gap_min, today, now=now)
    if not lines:
        return False, False
    body = "\n".join(lines)
    slot, _ = current_slot()
    if slot is None:
        # 夜间静默：记 pending，等下一次白天运行再发（半夜不打扰）
        seen["gap_pending"] = True
        log("[告警] 检测到派发中断，但当前夜间静默，留到下一次白天运行再提醒")
        return True, False
    if dry:
        print(body)
        log("[告警] dry-run：仅打印派发中断提醒，不推送")
        return True, False
    title = f"米游社监控派发中断 {today}"
    r = push(title, body)
    if r is False:
        log("[ERROR] 派发中断提醒推送失败，下轮重试")
        return True, True
    if r is None:
        log("[告警] 未配置 PUSHPLUS_TOKEN，仅记录")
        return True, False
    log(f"[推送] 成功：{title}")
    mark_gap_alert(seen, gap_min, now=now)
    seen.pop("gap_pending", None)
    return True, False


def mark_gap_alert(seen, gap_min, now=None):
    """登记已发过派发告警（用于冷却窗口）。"""
    now = time.time() if now is None else now
    seen["gap_alert"] = {
        "at": time.strftime("%Y-%m-%d %H:%M", time.localtime(now)),
        "gap_min": round(float(gap_min or 0), 1),
    }


def load_seen():
    """返回 (seen, 是否首次)。兼容旧格式（扁平 {post_id: 日期}）。

    未知字段（如历史遗留的 meta）按需保留：存在才带出，不主动注入空状态，
    以保持旧状态格式与首次运行判定的行为不变。
    """
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            if "posts" in data or "codes" in data:
                posts = dict(data.get("posts") or {})
                raw_codes = dict(data.get("codes") or {})
                codes = {
                    code: (meta if isinstance(meta, dict) else {"first_seen": str(meta or "")})
                    for code, meta in raw_codes.items()
                }
                seen = {"posts": posts, "codes": codes}
                if isinstance(data.get("meta"), dict):
                    seen["meta"] = dict(data["meta"])
                if isinstance(data.get("slots"), dict):
                    seen["slots"] = dict(data["slots"])
                for key in ("runs", "coverage", "risk"):
                    if isinstance(data.get(key), list):
                        seen[key] = list(data[key])
                if isinstance(data.get("avatars"), dict):
                    seen["avatars"] = dict(data["avatars"])
                if isinstance(data.get("recap"), dict):
                    seen["recap"] = dict(data["recap"])
                return seen, False
            return {"posts": dict(data), "codes": {}}, False
    except Exception as e:
        # 状态损坏时退回 empty_seen，去重记录会清零。这在功能上是安全的
        # （首次运行不推送），但必须留一条日志：否则「状态莫名重置」只能靠
        # 翻 Actions 历史猜，非常难定位。文件不存在不算异常，静默即可。
        if os.path.exists(STATE_PATH):
            log(f"[WARN] 状态文件读取失败，按首次运行处理（去重记录将重置）："
                f"{type(e).__name__}: {e}")
    return empty_seen(), True


# 每轮兑现只推一个槽：同槽同日推过就静默，避免 48 点密打下重复轰炸。
# 窗口按北京时间切，对应米游社的发布节奏（12:00 约 53%、18:00 约 24%）。
SLOT_WINDOWS = (
    ("morning", 9, 12, "早报"),
    ("noon", 12, 18, "午报"),
    ("evening", 18, 24, "晚报"),
)
# 沿用旧哨兵的「夜间静默」：09:00 前不推送、不登记，攒到早报第一轮一起发。
QUIET_END = 9
# 静默期把内容攒住，等于把"送达"委托给"下一次运行"；派发稀疏时它可能整天不出现。
# 所以能等到 09:00 的运行就原地等（GitHub 单 job 上限 6 小时，留 30 分钟余量）。
MAX_QUIET_SLEEP = int(5.5 * 3600)


def current_slot(hour=None):
    """返回 (slot, 中文标签)；夜间静默时段返回 (None, "夜间静默")。

    hour 便于单测注入，默认取本地（TZ=Asia/Shanghai）。
    """
    h = time.localtime().tm_hour if hour is None else hour
    if h < QUIET_END:
        return None, "夜间静默"
    for slot, start, end, label in SLOT_WINDOWS:
        if start <= h < end:
            return slot, label
    return "evening", "晚报"


def seconds_until_quiet_end(hour=None, minute=0, second=0):
    """距 QUIET_END 还有多少秒；h/m/s 便于单测注入，默认取本地时间。"""
    if hour is None:
        now = time.localtime()
        hour, minute, second = now.tm_hour, now.tm_min, now.tm_sec
    return QUIET_END * 3600 - (hour * 3600 + minute * 60 + second)


def news_will_be_pushed(slot, slot_done, wait_secs=None, dry=False,
                        first_run=False, force_seed=False):
    """本轮抓到的资讯，最终会不会被推送？用于抓取前决定是否跳过资讯源。

    资讯抓取是 9 个请求（3 游戏 × 3 类型），占每轮约 40%。有两种情况抓了也
    不会推：
      1. 本槽今天已推过（slot_done）——日报通道关闭，资讯留到下一槽；
      2. 夜间静默且等不到 09:00（wait > MAX_QUIET_SLEEP）——不 sleep 也不推，
         资讯留到早报。（能等到 09:00 的会原地等，醒来推，不能跳过。）

    首轮 / --seed 要登记内容、--dry-run 要预览，这三种即使不推也必须抓。
    码和头像不受此判断影响——它们走即时通道，抓到就推。
    """
    if dry or first_run or force_seed:
        return True
    if slot is None:
        wait = seconds_until_quiet_end() if wait_secs is None else wait_secs
        return 0 < wait <= MAX_QUIET_SLEEP   # 能等到 09:00 才值得抓
    return not slot_done


def save_seen(seen):
    text = json.dumps(seen, ensure_ascii=False, indent=1, sort_keys=True)
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            if f.read() == text:
                return False
    except OSError:
        pass
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, STATE_PATH)
    return True


def prune_seen(seen, keep_days=KEEP_DAYS):
    cutoff = time.strftime("%Y-%m-%d", time.gmtime(time.time() - keep_days * 86400))
    old_posts = [pid for pid, day in seen["posts"].items()
                 if isinstance(day, str) and day < cutoff]
    for pid in old_posts:
        del seen["posts"][pid]
    old_codes = []
    for code, meta in seen["codes"].items():
        day = meta.get("first_seen") if isinstance(meta, dict) else meta
        if isinstance(day, str) and day < cutoff:
            old_codes.append(code)
    for code in old_codes:
        del seen["codes"][code]
    removed = len(old_posts) + len(old_codes)
    old_avatars = [pid for pid, day in (seen.get("avatars") or {}).items()
                   if isinstance(day, str) and day < cutoff]
    for pid in old_avatars:
        del seen["avatars"][pid]
    removed += len(old_avatars)
    # 运行/覆盖记录按日期同样滚动清理，避免状态文件无限增长
    for key, field in (("runs", "at"), ("coverage", "published"), ("risk", "at")):
        rows = seen.get(key)
        if isinstance(rows, list):
            kept = [r for r in rows if isinstance(r, dict)
                    and str(r.get(field) or "")[:10] >= cutoff]
            removed += len(rows) - len(kept)
            seen[key] = kept
    return removed


def record_run(seen, slot, pushed, posts, codes, now=None, secs=0,
               work_secs=0, sleep_secs=0, gap_min=None, funnel=None):
    """登记本轮运行的到达信息，供 --report 统计派发与槽覆盖。

    secs 保留旧字段（总耗时，含静默 sleep）；work_secs=真实工作耗时、
    sleep_secs=夜间等待；gap_min=距上一轮运行的间隔（派发稀疏/积压判据）；
    funnel=抓取漏斗计数（资讯/码的抓取、新、重复）。
    """
    now = time.time() if now is None else now
    row = {
        "at": time.strftime("%Y-%m-%d %H:%M", time.localtime(now)),
        "slot": slot or "quiet",
        "pushed": 1 if pushed else 0,
        "posts": int(posts),
        "codes": int(codes),
        "secs": round(float(secs), 1),
        "work_secs": round(float(work_secs), 1),
        "sleep_secs": round(float(sleep_secs), 1),
        "gap_min": round(float(gap_min), 1) if gap_min is not None else None,
    }
    if isinstance(funnel, dict):
        row["funnel"] = dict(funnel)
    seen.setdefault("runs", []).append(row)


def coverage_entries(items, now=None):
    """算每条被推内容「发布 → 推送」的时延，供 --report 统计窗口覆盖。"""
    now = time.time() if now is None else now
    entries = []
    for item in items:
        created = int(item.get("created_at") or 0)
        if created <= 0:
            continue
        minutes = max(0, int((now - created) // 60))
        entries.append({
            "published": time.strftime("%Y-%m-%d %H:%M", time.localtime(created)),
            "pushed": time.strftime("%Y-%m-%d %H:%M", time.localtime(now)),
            "minutes": minutes,
            "publish_hour": time.localtime(created).tm_hour,
            "game": item.get("game") or "",
            "type": item.get("type") or "",
        })
    return entries


def report(seen, days=REPORT_DAYS, now=None):
    """近 N 天到达/覆盖统计，markdown 输出（同时用于 Job Summary）。"""
    now = time.time() if now is None else now
    cutoff = time.strftime("%Y-%m-%d", time.localtime(now - days * 86400))
    runs = [r for r in (seen.get("runs") or [])
            if isinstance(r, dict) and str(r.get("at") or "")[:10] >= cutoff]
    cov = [c for c in (seen.get("coverage") or [])
           if isinstance(c, dict) and str(c.get("published") or "")[:10] >= cutoff]

    lines = [f"## 覆盖统计（近 {days} 天）", ""]
    if not runs:
        lines.append("暂无运行记录（本版上线后开始累计）")
        return "\n".join(lines)

    per_day = {}
    for run in runs:
        per_day.setdefault(str(run["at"])[:10], set()).add(run.get("slot") or "quiet")
    lines.append(f"- 运行 **{len(runs)}** 次，覆盖 **{len(per_day)}** 天，"
                 f"日均 **{len(runs) / len(per_day):.1f}** 次")
    # 2026-12-09：secs 含静默 sleep，均值会被几小时长睡撑爆、失去意义。
    # 改为分别展示真实工作耗时与夜间等待，并加运行间隙（判断派发稀疏/积压）。
    work_vals = [float(r["work_secs"]) for r in runs if r.get("work_secs")]
    if work_vals:
        lines.append(f"- 工作耗时 {len(work_vals)}/{len(runs)} 轮：均值 "
                     f"**{sum(work_vals)/len(work_vals):.1f}s**，"
                     f"最大 **{max(work_vals):.1f}s**")
    sleep_vals = [float(r["sleep_secs"]) for r in runs if r.get("sleep_secs")]
    if sleep_vals:
        lines.append(f"- 夜间等待 {len(sleep_vals)}/{len(runs)} 轮：均值 "
                     f"**{sum(sleep_vals)/len(sleep_vals)/60:.1f}min**，"
                     f"最长 **{max(sleep_vals)/3600:.1f}h**")
    gaps = sorted(float(r["gap_min"]) for r in runs
                  if r.get("gap_min") is not None)
    if gaps:
        lines.append(f"- 运行间隔 {len(gaps)}/{len(runs)} 轮：中位 "
                     f"**{gaps[len(gaps)//2]:.0f}min**，最大 **{gaps[-1]:.0f}min**")
    funnels = [r["funnel"] for r in runs if isinstance(r.get("funnel"), dict)]
    if funnels:
        news_got = sum(int(f.get("news_got", 0)) for f in funnels)
        news_new = sum(int(f.get("news_new", 0)) for f in funnels)
        code_got = sum(int(f.get("code_got", 0)) for f in funnels)
        code_new = sum(int(f.get("code_new", 0)) for f in funnels)
        nr = f"（重复率 {100*(news_got-news_new)/news_got:.0f}%）" if news_got else ""
        cr = f"（重复率 {100*(code_got-code_new)/code_got:.0f}%）" if code_got else ""
        lines.append(f"- 漏斗累计：资讯 抓取{news_got}/新{news_new}{nr}；"
                     f"码 候选{code_got}/新{code_new}{cr}")
    # 资讯新鲜度：只看带该字段的新记录；-1 表示无时间戳，不计入均值。
    fresh = [int(f["news_fresh_min"]) for f in funnels
             if isinstance(f.get("news_fresh_min"), int) and f["news_fresh_min"] >= 0]
    if fresh:
        lines.append(f"- 资讯新鲜度 {len(fresh)}/{len(funnels)} 轮：最新一条距今中位 "
                     f"**{fresh[len(fresh)//2]//60}h{fresh[len(fresh)//2]%60:02d}m**，"
                     f"最大 **{max(fresh)//60}h{max(fresh)%60:02d}m**")
    for slot, label in (("morning", "早报"), ("noon", "午报"),
                        ("evening", "晚报"), ("quiet", "夜间静默")):
        hit = sum(1 for slots in per_day.values() if slot in slots)
        lines.append(f"- {label}槽有运行：{hit}/{len(per_day)} 天")

    risk = [r for r in (seen.get("risk") or [])
            if isinstance(r, dict) and str(r.get("at") or "")[:10] >= cutoff]
    if risk:
        cnt = {}
        for r in risk:
            k = str(r.get("retcode"))
            cnt[k] = cnt.get(k, 0) + 1
        parts = [f"retcode={k}×{v}" for k, v in sorted(cnt.items(), key=lambda x: -x[1])]
        lines.append(f"- 风控/请求异常（近 {days} 天）：" + "，".join(parts))

    if not cov:
        lines.append("")
        lines.append("暂无可统计的推送延迟（本版上线后开始累计）")
        return "\n".join(lines)

    def bucket(hour):
        if 11 <= hour <= 13:
            return "12 点批"
        if 17 <= hour <= 19:
            return "18 点批"
        return "其他"

    groups = {}
    for c in cov:
        groups.setdefault(bucket(int(c.get("publish_hour") or 0)), []).append(
            int(c.get("minutes") or 0))

    def hm(m):
        return f"{m // 60}h{m % 60:02d}m"

    lines.append("")
    lines.append("| 发布批次 | 条数 | 中位延迟 | P90 | 最大 |")
    lines.append("|---|---|---|---|---|")
    for name in ("12 点批", "18 点批", "其他"):
        vals = sorted(groups.get(name) or [])
        if not vals:
            continue
        mid = vals[len(vals) // 2]
        p90 = vals[min(len(vals) - 1, int(len(vals) * 0.9))]
        lines.append(f"| {name} | {len(vals)} | {hm(mid)} | {hm(p90)} | {hm(vals[-1])} |")
    return "\n".join(lines)


def select_new(items, seen):
    """(本轮新帖, 其中需要推送的)。三类资讯全推，故两者当前等价。"""
    new_items = [i for i in items if i["post_id"] not in seen["posts"]]
    push_items = [i for i in new_items if wanted(i)]
    return new_items, push_items


def select_new_codes(hits, seen):
    return [h for h in hits if h["code"] not in seen["codes"]]


def select_new_avatars(alerts, seen):
    """动态头像按帖子 ID 去重（与资讯一样）。"""
    seen_ids = seen.get("avatars") or {}
    return [a for a in alerts if a["post_id"] not in seen_ids]


def mark_avatars_seen(seen, alerts, today):
    """登记已提醒的动态头像帖子。"""
    bucket = seen.setdefault("avatars", {})
    for a in alerts:
        bucket[a["post_id"]] = today


def record_recap(seen, hits, avatars, today):
    """把当天即时推过的码头像记入 recap，供晚报兜底汇总。

    结构与 seen.codes/avatars 一致，但按日期分组、保留渲染所需的标题/URL/区域。
    """
    recap = seen.setdefault("recap", {})
    day = recap.setdefault(today, {"codes": {}, "avatars": {}})
    for h in hits or ():
        day["codes"].setdefault(h["code"], {
            "game": h.get("game") or "", "region": h.get("region") or "",
            "title": h.get("title") or "", "url": h.get("url") or "",
        })
    for a in avatars or ():
        day["avatars"].setdefault(a["post_id"], {
            "game": a.get("game") or "", "title": a.get("title") or "",
            "url": a.get("url") or "",
        })
    # 只保留当天（晚报汇总用），避免状态无限增长
    for old in [d for d in recap if d != today]:
        del recap[old]


def recap_for_render(recap, today):
    """把 recap[today] 转成 render 可直接用的 (code_hits, avatar_alerts)。"""
    day = (recap or {}).get(today) or {}
    codes = [dict(v, code=code) for code, v in (day.get("codes") or {}).items()]
    avatars = [dict(v, post_id=pid) for pid, v in (day.get("avatars") or {}).items()]
    return codes, avatars


def mark_seen(seen, new_items, new_hits, today, keep_posts=None):
    """登记本轮状态。keep_posts 里的帖子不登记，留给下一槽再推。"""
    keep = set(keep_posts or ())
    for item in new_items:
        if item["post_id"] in keep:
            continue
        seen["posts"][item["post_id"]] = today
    for hit in new_hits:
        seen["codes"][hit["code"]] = {
            "first_seen": today,
            "game": hit.get("game") or "",
            "region": hit.get("region") or "",
            "url": hit.get("url") or "",
            "score": hit.get("score") or 0,
        }


def fill_missing_regions(seen, code_hits):
    """回填历史状态里「区域未标注」的码。

    码一旦登记就不再进 new_hits，所以早期把 region 记空的码（绝区零 WANZHOU1202
    这类：先撞到无标注帖）永远补不上。这里用本轮抓到的区域信息就地补全，
    只补空值、不动已有标注。返回补上的条数。
    """
    filled = 0
    for hit in code_hits or ():
        row = (seen.get("codes") or {}).get(hit["code"])
        if row and not row.get("region") and hit.get("region"):
            row["region"] = hit["region"]
            filled += 1
            log(f"[码] 补全区域 {hit['code']} → {hit['region']}")
    return filled


# 早/午报每类最多展示条数；未展示的留给下一槽，不登记为已读。
# 晚报是当天最后一槽，不限条数（per_type=None），一次清空积压，避免拖到次日。
PER_TYPE_LIMIT = 3
TYPE_ORDER = ("公告", "活动", "资讯", "官方活动")

# 积压判据之一：发布时间距今超过该小时数（即便没跨日）也视为积压。
# 另一判据是「发布日期早于今天」（昨晚落到今早），两者取或。
BACKLOG_STALE_HOURS = 12.0


def backlog_stats(items, today, now=None, stale_hours=BACKLOG_STALE_HOURS):
    """统计展示项里「昨晚/更早积压」的条数与最旧距今小时。

    满足任一条件即算积压：
      1. 发布日期早于 today（跨自然日，典型是昨晚发布落到今早）；
      2. 发布时间距今 >= stale_hours（当天很早发布却拖到很晚才推）。
    返回 (积压条数, 最旧距今小时)；无 created_at 或无有效时间戳的条目不计入。
    """
    now = time.time() if now is None else now
    count, oldest = 0, 0.0
    for item in items or []:
        created = int(item.get("created_at") or 0)
        if created <= 0:
            continue
        age_h = (now - created) / 3600.0
        published_day = time.strftime("%Y-%m-%d", time.localtime(created))
        if published_day < today or age_h >= stale_hours:
            count += 1
            oldest = max(oldest, age_h)
    return count, oldest


def pick_display(push_items, per_type=PER_TYPE_LIMIT):
    """按类型各取最新 per_type 条，返回 (展示列表, 展示的 post_id 集合)。

    per_type=None 表示不限（晚报兜底用），当天该类全部展示。
    """
    groups = {}
    for item in push_items:
        groups.setdefault(item["type"], []).append(item)
    shown = []
    for typ in TYPE_ORDER:
        rows = sorted(groups.get(typ, []),
                      key=lambda x: x.get("created_at", 0), reverse=True)
        shown.extend(rows if per_type is None else rows[:per_type])
    return shown, {i["post_id"] for i in shown}


# 游戏大类的展示顺序：主抓的三个游戏按 GAMES 声明序，其余已知游戏按名称排序，
# 「未识别游戏」（只有码可能落到这里）永远垫底。
GAME_ORDER = tuple(name for name, _ in GAMES.values())
UNIDENTIFIED_GAME = "未识别游戏"

# 游戏大类的 emoji 标识：游戏名前后各加一个（如 💬 原神（2）💬），让各板块一眼可辨（2026-12-07）。
# 只覆盖主抓三游戏；其余游戏（星布谷地/未识别等）沿用纯标题，不加符号。
GAME_EMOJI = {
    "原神": "💬",
    "崩坏：星穹铁道": "🚂",
    "绝区零": "✈️",
}


def render(push_items, code_hits, today, avatar_alerts=None,
           title="米游社福利日报", backlog=None):
    """渲染日报：游戏为大类，游戏内按 兑换码 → 动态头像 → 公告 → 活动 → 资讯 分小类。

    push_items 应已由 pick_display 截取，此处只负责排版、不截取。
    avatar_alerts 为本轮新动态头像（可选），并入日报作汇总兜底（推送方式 C）。

    title（2026-12-15）：正文 H1。即时通道必须传「米游社新提醒」，否则只含
    兑换码的消息也顶着「米游社福利日报」抬头，用户误以为资讯漏推（实测用户反馈）。

    backlog（2026-12-16）：(积压条数, 最旧距今小时)，由 backlog_stats 算出。
    仅在日报通道传入，H1 下插一行提示；默认 None 不插，即时消息不受影响。
    """
    lines = [f"## {title} {today}", ""]
    if backlog and backlog[0]:
        count, oldest_h = backlog
        lines.append(
            f"> ⏳ **积压补发**：本批含 {count} 条昨晚或更早的内容"
            f"（最旧约 {oldest_h:.0f}h 前，GitHub 派发中断所致），已随本轮补发。")
        lines.append("")

    codes_by_game, items_by_game, avatars_by_game = {}, {}, {}
    for hit in code_hits:
        codes_by_game.setdefault(hit.get("game") or UNIDENTIFIED_GAME, []).append(hit)
    for item in push_items:
        items_by_game.setdefault(item["game"], {}).setdefault(item["type"], []).append(item)
    for alert in avatar_alerts or []:
        avatars_by_game.setdefault(alert["game"], []).append(alert)

    present = set(codes_by_game) | set(items_by_game) | set(avatars_by_game)
    games = [g for g in GAME_ORDER if g in present]
    games += sorted(present - set(GAME_ORDER) - {UNIDENTIFIED_GAME})
    if UNIDENTIFIED_GAME in present:
        games.append(UNIDENTIFIED_GAME)

    for game in games:
        codes = codes_by_game.get(game) or []
        avatars = avatars_by_game.get(game) or []
        by_type = items_by_game.get(game) or {}
        total = len(codes) + len(avatars) + sum(len(rows) for rows in by_type.values())
        icon = GAME_EMOJI.get(game)
        lines.append(f"### {icon + ' ' if icon else ''}{game}（{total}）{icon or ''}")
        if codes:
            # 按区域分组：国服 → 国际服 → 未标注，不同区域不混在一起
            by_region = {}
            for hit in codes:
                region = hit.get("region") or "区域未标注"
                by_region.setdefault(region, []).append(hit)
            for region in ("国服", "国际服", "区域未标注"):
                rows = by_region.get(region)
                if not rows:
                    continue
                lines.append(f"#### 兑换码 · {region}（{len(rows)}）")
                for hit in rows:
                    lines.append(f"- `{hit['code']}`")
                    if hit.get("title"):
                        lines.append(f"  来源：[{hit['title'][:40]}]({hit.get('url') or ''})")
                lines.append("")
        if avatars:
            lines.append(f"#### 动态头像（{len(avatars)}）")
            for a in avatars:
                lines.append(f"- [{a['title']}]({a['url']})")
            lines.append("")
        for typ in TYPE_ORDER:
            rows = by_type.get(typ) or []
            if not rows:
                continue
            lines.append(f"#### {typ}（{len(rows)}）")
            for item in rows:
                lines.append(f"- [{item['title']}]({item['url']})")
                if item["summary"]:
                    lines.append(f"  {item['summary'][:120]}")
            lines.append("")

    if code_hits:
        lines.append("⚠️ 国服兑换码请在游戏内「设置 → 账户 → 兑换码」兑换，注意有效期。")
        lines.append("")

    lines.append("---")
    lines.append("本消息由米游社福利监测自动生成。")
    return "\n".join(lines)


def push(title, body):
    """返回 True 成功 / False 失败 / None 未配置（只写日志）。"""
    token = os.environ.get("PUSHPLUS_TOKEN", "")
    if not token:
        log("[WARN] 未配置 PUSHPLUS_TOKEN，跳过推送")
        return None
    payload = json.dumps(
        {"token": token, "title": title, "content": body, "template": "markdown"},
        ensure_ascii=False,
    )
    try:
        req = urllib.request.Request(
            "https://www.pushplus.plus/send", data=payload.encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": UA},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            result = json.loads(decode_body(resp.read(), resp.headers.get("Content-Encoding")))
        code = result.get("code")
        if code != 200:
            if code == 903:
                log("[ERROR] PUSHPLUS_TOKEN 无效或已过期（code=903），请更新 Secret")
            else:
                log(f"[ERROR] 推送返回异常：code={code} "
                    f"msg={result.get('msg') or result.get('message') or ''}")
            return False
        return True
    except Exception as e:
        log(f"[ERROR] 推送失败：{type(e).__name__}: {e}")
        return False


def main(argv):
    """计时包装：统一输出每轮总耗时（--report/--test-push 是纯工具，不计）。"""
    t0 = time.time()
    try:
        return _run(argv, t0)
    finally:
        if "--report" not in argv and "--test-push" not in argv:
            log(f"[耗时] 本轮总计 {time.time() - t0:.1f}s")


def push_instant_channel(seen, today, new_items, new_hits, new_avatars,
                         push_items, instant_title, instant_body):
    """即时通道：推送「码+头像」合并消息，成功才登记。返回 (ok, failed)。

    只发头像时标题已是「动态头像提醒」，只发码时是「新兑换码」；两条都无则不推送。
    """
    if instant_body is None:
        return False, False
    r = push(instant_title, instant_body)
    if r is False:
        log("[ERROR] 即时消息推送失败，码头像下轮重试")
        return False, True
    if r is None:
        log("[推送] 未配置 PUSHPLUS_TOKEN，仅记录状态（不会送达）")
        return False, False
    log(f"[推送] 成功：{instant_title}")
    # 成功才登记；失败则都不登记，下轮重推
    mark_seen(seen, new_items, new_hits, today,
              keep_posts=[i["post_id"] for i in push_items])
    mark_avatars_seen(seen, new_avatars, today)
    record_recap(seen, new_hits, new_avatars, today)   # 供晚报兜底汇总
    return True, False


def push_digest_channel(seen, slots, slot, today, new_items, push_items,
                        shown_ids, kept_ids, digest_title, digest_body):
    """日报通道：推送资讯，成功才登记资讯并占槽。返回 (ok, failed, shown_items)。"""
    if digest_body is None:
        return False, False, []
    r = push(digest_title, digest_body)
    if r is False:
        log("[ERROR] 日报推送失败，本轮资讯不登记，下轮重试")
        ok, failed = False, True
    elif r is None:
        log("[推送] 未配置 PUSHPLUS_TOKEN，仅记录状态（不会送达）")
        ok, failed = False, False
    else:
        log(f"[推送] 成功：{digest_title}")
        ok, failed = True, False

    # 记录「发布 → 推送」时延：只统计日报里实际展示的资讯
    shown_items = [i for i in push_items if i["post_id"] in shown_ids]
    entries = coverage_entries(shown_items)
    for e in entries:
        log(f"[覆盖] {e['game']} {e['type']} 发布 {e['published'][5:]} → "
            f"推送 {e['pushed'][11:]}（+{e['minutes'] // 60}h{e['minutes'] % 60:02d}m）")

    if ok:
        mark_seen(seen, new_items, [], today, keep_posts=kept_ids)
        slots[slot] = today
        seen.setdefault("coverage", []).extend(entries)
    return ok, failed, shown_items


def finalize_run(seen, slot, t0, sleep_secs, gap_min, funnel,
                 instant_ok, digest_ok, shown_items, new_hits,
                 push_failed, failures, total):
    """收尾：记录本轮统计、清理、落盘，返回退出码。"""
    record_run(seen, slot, int(instant_ok or digest_ok),
               len(shown_items) if digest_ok else 0,
               len(new_hits) if instant_ok else 0,
               secs=time.time() - t0,
               work_secs=time.time() - t0 - sleep_secs,
               sleep_secs=sleep_secs, gap_min=gap_min, funnel=funnel)
    prune_seen(seen)
    save_seen(seen)
    return 1 if (push_failed or (total > 0 and failures >= total)) else 0


def _run(argv, t0):
    dry = "--dry-run" in argv
    force_seed = "--seed" in argv
    codes_only = "--codes-only" in argv
    # 仅手动工具（前瞻夜临时补抓）：定时调度已改为密打 + 分槽，
    # workflow 里不再出现这个分支，tests/test_workflow.py 有契约断言锁着。
    test_push = "--test-push" in argv
    page_size = PAGE_SIZE
    if "--page-size" in argv:
        try:
            page_size = int(argv[argv.index("--page-size") + 1])
        except (IndexError, ValueError):
            log("[WARN] --page-size 需要整数，使用默认值")
    if "--report" in argv:
        seen, _ = load_seen()
        print(report(seen))
        return 0
    today = time.strftime("%Y-%m-%d")

    if test_push:
        body = (
            f"这是一条测试推送。\n\n"
            f"时间：{time.strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"收到说明 PUSHPLUS_TOKEN 与网络都正常。"
        )
        log("发送测试推送……")
        result = push("米游社监控测试消息", body)
        if result is True:
            log("测试推送成功")
            return 0
        if result is None:
            log("未配置 PUSHPLUS_TOKEN，无法测试推送")
        return 1

    risk, timings = [], []
    avatars_on = feature_enabled(AVATARS_ENV)
    games = parse_games()
    gids = game_ids(games)
    if len(games) < len(WATCHABLE_GAMES):
        log(f"[开关] {GAMES_ENV} 只关注：{'、'.join(games)}"
            f"（gid {'/'.join(gids)}），其余游戏不抓取")

    # 资讯抓取预判（2026-12-18）：先读状态/槽位，若本轮资讯注定不推送就跳过
    # 9 个资讯请求，只抓码和头像。码/头像走即时通道，不受此判断影响。
    # 槽位判断原本在抓取之后，这里提前到抓取之前并复用（current_slot 只调一次，
    # 保持与既有测试的 mock 时序一致）；wait 也只在这里算一次，醒来后另算。
    seen, first_run = load_seen()
    slots = seen.setdefault("slots", {})
    slot, slot_label = current_slot()
    quiet = slot is None
    slot_done = (not quiet) and slots.get(slot) == today
    wait_secs = seconds_until_quiet_end() if quiet else None
    news_fetch = news_will_be_pushed(
        slot, slot_done, wait_secs=wait_secs, dry=dry,
        first_run=first_run, force_seed=force_seed)
    if not codes_only and not news_fetch:
        if slot is not None:
            why = "本槽今天已推过"
        else:
            why = (f"夜间静默，距 09:00 还有 {wait_secs // 3600}h，"
                   "超过等待上限")
        log(f"[跳过] 资讯抓取（{why}，抓了也不会推，省 9 个请求）")
    if codes_only or not news_fetch:
        items, news_failures, news_total = [], 0, 0
    else:
        items, news_failures, news_total = collect(page_size, risk, timings, games=games)
    t_after_news = time.time()
    # 兑换码：按关注游戏逐个搜（gids 只接受单值），顺带修好冷门游戏被挤掉的问题。
    # gids 为空说明关注列表异常，退回旧的全站混合搜索，宁可多抓也不静默漏抓。
    code_hits, code_failures, code_total = mihoyo_codes.collect_codes(
        risk=risk, gids=gids or None)
    t_after_codes = time.time()
    # 动态头像提醒：单独一轮搜索，失败只降级，不影响主流程。
    # 四个跳过条件：
    #   1) WATCH_AVATARS=0 —— 功能开关（开源项目：有人不需要动态头像）；
    #   2) --codes-only    —— 这个 flag 的字面意思是「只搜兑换码」，此前却照样抓头像
    #      （HANDOFF §12.18 记过这个不一致），一并修掉：严格只搜码；
    #   3) 未关注崩坏：星穹铁道 —— 用户 2026-12-14 确认的规则（HANDOFF §12.29）：
    #      头像只在关注星铁时才抓，与官方活动同一套门槛。用户只关心哪款游戏，
    #      就只收哪款的通知，其余连请求都不发；
    #   4) 关注游戏与头像白名单无交集 —— 搜了也全是噪声。
    avatar_games = tuple(g for g in games if g in mihoyo_avatars.ALLOWED_GAMES)
    if not avatars_on or codes_only or STARRAL not in games or not avatar_games:
        avatar_alerts, avatar_failures, avatar_total = [], 0, 0
        if not avatars_on:
            log("[开关] WATCH_AVATARS 已关闭，跳过动态头像抓取")
        elif codes_only:
            pass          # --codes-only 已在别处说明，不重复刷屏
        elif STARRAL not in games:
            log(f"[开关] 未关注{STARRAL}，跳过动态头像抓取")
        else:
            log(f"[开关] 关注游戏（{'、'.join(games)}）都不在头像提醒范围，跳过头像抓取")
    else:
        avatar_alerts, avatar_failures, avatar_total = mihoyo_avatars.collect_alerts(
            risk=risk, games=avatar_games)
    t_after_avatars = time.time()
    # 官方活动（星铁 呜呜伯 uid=288909601）：并入资讯列表，作为日报「官方活动」小类。
    # 该博主只发星铁活动，没关注星铁就没必要搜（省 2 个请求）。
    if codes_only or STARRAL not in games:
        event_items, event_failures, event_total = [], 0, 0
        if not codes_only:
            log(f"[开关] 未关注{STARRAL}，跳过官方活动抓取")
    else:
        event_items, event_failures, event_total = mihoyo_events.collect_events(risk=risk)
    items.extend(event_items)
    t_after_events = time.time()
    log(f"[耗时] 资讯抓取 {t_after_news - t0:.1f}s / "
        f"码搜索 {t_after_codes - t_after_news:.1f}s / "
        f"头像搜索 {t_after_avatars - t_after_codes:.1f}s / "
        f"活动搜索 {t_after_events - t_after_avatars:.1f}s")
    sleep_secs = 0.0  # 夜间静默等待时长，record_run 时用于分离 work/sleep
    if timings:
        slowest = max(timings, key=lambda x: x["secs"])
        log(f"[源耗时] 最慢：{slowest['source']} {slowest['secs']}s"
            f"（{len(timings)} 源，合计 {sum(t['secs'] for t in timings):.1f}s）")
    failures = news_failures + code_failures + avatar_failures + event_failures
    total = news_total + code_total + avatar_total + event_total
    if news_total and news_failures == news_total:
        log("[ERROR] 资讯抓取全部失败（可能网络或接口异常）")
    if code_total and code_failures == code_total:
        log("[ERROR] 兑换码搜索全部失败（可能触发 1034 或接口变更）")
    if failures:
        log(f"[WARN] 本轮有 {failures}/{total} 个请求失败")

    # 评论区取码：保持默认关闭，不要开启（2026-12-14 复核后仍维持）。
    # 之前记录的诊断是「把 list 改成 posts 就能用」——这是错的，改对也不通。
    # 实测： COMMENT_PATHS 里三条路径全 404；可用接口是 /post/wapi/getPostReplies
    #        （参数 post_id & gids & is_hot & order_type，**不需要 DS2 签名**）。
    # 但打通后评论取码误报严重：评论区是口语化自由文本，find_codes 的裸列规则
    # 会把 4-12 字中文短句当码（实测 5 个码帖里 2 个产出垃圾码），且假码会写入
    # 去重表永久占位。启用前必须先设计过滤规则，属新功能而非改 bug。
    # 详见 mihoyo_comments.py 文件头与 HANDOFF §12.31。失败只记 WARN，不影响正文抓码。
    if os.environ.get("MIHOYO_COMMENTS") == "1":
        try:
            import mihoyo_comments
            comment_hits = mihoyo_comments.collect_comment_codes()
            if comment_hits:
                log(f"评论区补抓 {len(comment_hits)} 个码")
                code_hits.extend(comment_hits)
        except Exception as e:
            log(f"[WARN] 评论区取码跳过：{type(e).__name__}: {e}")

    # seen/first_run、slot/slot_done/quiet 已在抓取前读入并复用，此处不再重复。
    # 上一轮运行时间 → 本轮 gap_min（判断 GitHub 派发稀疏/并发积压）
    prev_runs = seen.get("runs") or []
    gap_min = None
    if prev_runs and isinstance(prev_runs[-1], dict):
        try:
            prev_t = time.mktime(time.strptime(prev_runs[-1]["at"], "%Y-%m-%d %H:%M"))
            gap_min = max(0.0, (time.time() - prev_t) / 60)
        except (ValueError, KeyError, TypeError):
            pass
    # 派发中断告警：独立通道，不占槽、不参与去重；必须在「无新增内容」提前返回之前跑，
    # 否则内容真空的日子（news_new=0）永远等不到告警——那正是最需要它的时候。
    gap_alarmed, gap_failed = False, False
    if not first_run and not force_seed:
        gap_alarmed, gap_failed = maybe_alert_gap(
            seen, gap_min, today, dry=dry)
        if gap_alarmed:
            log(f"[告警] 本轮触发派发中断提醒（gap={gap_min/60:.1f}h）"
                if gap_min is not None else "[告警] 本轮触发派发中断提醒（跨天未成功运行）")
    if risk:
        stamp = time.strftime("%Y-%m-%d %H:%M")
        seen.setdefault("risk", []).extend(dict(r, at=stamp) for r in risk)
    if quiet:
        log("[槽] 夜间静默（09:00 前不推送），新内容留到早报")
    else:
        log(f"[槽] {slot_label}（{slot}）今天已推送={slot_done}")
    new_items, push_items = select_new(items, seen)
    new_hits = select_new_codes(code_hits, seen)
    new_avatars = select_new_avatars(avatar_alerts, seen)
    # 已登记但区域为空的码就地补全（新码走 mark_seen，老码只能靠这里回填）
    fill_missing_regions(seen, code_hits)
    # news_fresh_min：抓到的资讯里「最新一条」距今多少分钟。
    # 值越大说明快照越陈旧（抓取到的都是旧帖），用于识别「白天无新内容」的内容真空。
    # created_at 为秒级时间戳；全为 0/无资讯时记 -1（表示无法判断，区别于 0 分钟的「刚刚」）。
    created_vals = [int(i.get("created_at") or 0) for i in items]
    created_vals = [c for c in created_vals if c > 0]
    news_fresh_min = (max(0, int((time.time() - max(created_vals)) // 60))
                      if created_vals else -1)
    fresh_txt = (f"最新距今 {news_fresh_min//60}h{news_fresh_min%60:02d}m"
                 if news_fresh_min >= 0 else "无时间戳")
    log(f"[漏斗] 资讯 抓取{len(items)}/新{len(new_items)}/重复{len(items)-len(new_items)}（{fresh_txt}）；"
        f"码 候选{len(code_hits)}/新{len(new_hits)}/重复{len(code_hits)-len(new_hits)}；"
        f"头像 候选{len(avatar_alerts)}/新{len(new_avatars)}")
    funnel = {
        "news_got": len(items), "news_new": len(new_items),
        "code_got": len(code_hits), "code_new": len(new_hits),
        "avatar_got": len(avatar_alerts), "avatar_new": len(new_avatars),
        "news_fresh_min": news_fresh_min,
    }

    if first_run or force_seed:
        if dry:
            # 首次运行也要能看到“将要推送什么”，否则 dry-run 无从排查
            if push_items or new_hits or new_avatars:
                shown, _ = pick_display(push_items)
                print(render(shown, new_hits, today, new_avatars))
            log(f"dry-run 首次运行预览：{len(new_items)} 条内容 / {len(new_hits)} 个兑换码 / "
                f"{len(new_avatars)} 条动态头像，不推送、不写状态")
            return 0
        mark_seen(seen, new_items, new_hits, today)
        mark_avatars_seen(seen, new_avatars, today)
        prune_seen(seen)
        save_seen(seen)
        log(f"首次/强制登记：记录 {len(new_items)} 条内容 / {len(new_hits)} 个兑换码 / "
            f"{len(new_avatars)} 条动态头像，不推送")
        return 0

    if new_hits:
        for hit in new_hits:
            log(f"[码] + {hit['code']} | {hit.get('game') or '未识别'} | "
                f"{hit.get('region') or '未标注'} | score={hit.get('score', 0)}")
        log(f"[码] 本轮新码 {len(new_hits)} 个（候选 {len(code_hits)} 个）")
    else:
        log(f"[码] 本轮未发现新兑换码（候选 {len(code_hits)} 个）")

    if new_avatars:
        for a in new_avatars:
            log(f"[头像] + {a['game']} | {a['title'][:40]}")

    if not new_items and not new_hits and not new_avatars:
        record_run(seen, slot, 0, 0, 0, secs=time.time() - t0,
                   work_secs=time.time() - t0 - sleep_secs,
                   sleep_secs=sleep_secs, gap_min=gap_min, funnel=funnel)
        if not dry:
            prune_seen(seen)
            save_seen(seen)
        log("本轮无新增内容")
        return 1 if ((total > 0 and failures >= total) or gap_failed) else 0

    # 夜间静默且本轮有资讯要推：能等到 09:00 就原地等，别把送达委托给下一次运行
    # （派发稀疏时下一次可能整天不来，见 HANDOFF §12.9）。
    # 注意：只等资讯，不等码——码有强时效性（常 3 天内过期），夜间抓到必须立刻推。
    if quiet and push_items and not dry:
        wait = seconds_until_quiet_end()
        if 0 < wait <= MAX_QUIET_SLEEP:
            log(f"[槽] 夜间静默，等待至 09:00 再推送（约 {wait // 3600}h"
                f"{(wait % 3600) // 60:02d}m）")
            t_sleep_start = time.time()
            time.sleep(wait + 30)
            sleep_secs = time.time() - t_sleep_start
            slot, slot_label = current_slot()
            quiet = slot is None
            slot_done = (not quiet) and slots.get(slot) == today
            log(f"[槽] 醒来：{slot_label}（{slot}）今天已推送={slot_done}")
        else:
            log(f"[槽] 夜间静默，距 09:00 还有 {wait // 3600}h，超过等待上限，留到下一槽")

    # 两个独立通道：
    #   即时通道（码+头像合并一条，不受槽位/静默限制，抓到就推——都有时效性）；
    #   日报通道（资讯走早/午/晚报槽位，夜间静默、每槽每天一次）。
    push_digest = bool(push_items) and not quiet and not slot_done
    push_instant = bool(new_hits) or bool(new_avatars)
    if not push_digest and not push_instant:
        # 夜间静默或本槽已推：可推的资讯不登记（留给下一槽），避免永久漏推
        why = "夜间静默" if quiet else f"{slot_label}今天已推送"
        log(f"[槽] {why}，{len(push_items)} 条资讯留到下一槽")
        mark_seen(seen, new_items, [], today,
                  keep_posts=[i["post_id"] for i in push_items])
        record_run(seen, slot, 0, len(push_items), 0,
                   secs=time.time() - t0,
                   work_secs=time.time() - t0 - sleep_secs,
                   sleep_secs=sleep_secs, gap_min=gap_min, funnel=funnel)
        if not dry:
            prune_seen(seen)
            save_seen(seen)
        return 1 if ((total > 0 and failures >= total) or gap_failed) else 0

    # ---- 即时消息：码 + 头像合并成一条 ----
    instant_title = instant_body = None
    if push_instant:
        if new_hits and new_avatars:
            instant_heading = "米游社新提醒"
            instant_title = f"{instant_heading} {today}（{len(new_hits)} 码 / {len(new_avatars)} 头像）"
        elif new_avatars:
            # 只有头像：只发动态头像提醒一条，不再有「新提醒」的空壳消息
            instant_heading = "米游社动态头像提醒"
            instant_title = f"{instant_heading} {today}（{len(new_avatars)}）"
        else:
            instant_heading = "米游社新兑换码"
            instant_title = f"{instant_heading} {today}（{len(new_hits)}）"
        # 正文 H1 用短抬头，与推送标题同源，避免顶着「福利日报」却没有资讯
        instant_body = render([], new_hits, today, new_avatars,
                              title=instant_heading)

    # ---- 日报消息：资讯独立；晚报额外汇总当天已推的码头像（兜底）----
    digest_title = digest_body = None
    if push_digest:
        # 晚报是当天最后一槽：不限条数，清空积压（否则超出的会拖到次日）。
        # 早/午报仍每类 3 条，余量留后续槽。
        per_type = None if slot == "evening" else PER_TYPE_LIMIT
        shown, shown_ids = pick_display(push_items, per_type=per_type)
        # 晚报兜底：把当天 recap（含本轮即将推的）汇总进日报，让当天码头像有完整清单
        recap_codes, recap_avatars = recap_for_render(seen.get("recap"), today)
        if not avatars_on:
            # 功能已关：recap 里可能残留关闭前当天的头像，不能借晚报再漏出来
            recap_avatars = []
        if push_instant:
            for h in new_hits:
                if not any(c["code"] == h["code"] for c in recap_codes):
                    recap_codes.append(h)
            for a in new_avatars:
                if not any(v["post_id"] == a["post_id"] for v in recap_avatars):
                    recap_avatars.append(a)
        extra_codes, extra_avatars = (recap_codes, recap_avatars) if slot == "evening" else ([], [])
        # 积压检测：统计本轮展示的资讯里「昨晚/更早」的条数，在正文标注。
        # 只算展示的 shown（实际推出去的），不算留到下一槽的余量。
        backlog = backlog_stats(shown, today)
        if backlog[0]:
            log(f"[积压] 本轮含 {backlog[0]} 条昨晚或更早内容，最旧约 {backlog[1]:.0f}h 前")
        digest_body = render(shown, extra_codes, today, extra_avatars, backlog=backlog)
        digest_title = (f"米游社福利日报 {today}"
                        f"（{slot_label} · {len(shown)} 条资讯"
                        f"{f' / {len(extra_codes) + len(extra_avatars)} 条今日提醒' if extra_codes or extra_avatars else ''}）")
        kept_ids = [i["post_id"] for i in push_items if i["post_id"] not in shown_ids]
        if kept_ids:
            log(f"[槽] 另有 {len(kept_ids)} 条资讯超出每类上限，留到下一槽")
    else:
        shown_ids, kept_ids = set(), [i["post_id"] for i in push_items]

    if instant_body:
        print(instant_body)
    if digest_body:
        print(digest_body)

    if dry:
        log(f"dry-run 槽={slot}({slot_label})，不推送、不写状态")
        return 0

    # 推送两条独立消息：即时（码+头像）+ 日报（资讯）。各自成功才登记各自状态。
    # 两通道交织逻辑分别收进 push_instant_channel / push_digest_channel，
    # 这里只负责汇总结果与收尾（finalize_run）。
    instant_ok, instant_failed = push_instant_channel(
        seen, today, new_items, new_hits, new_avatars,
        push_items, instant_title, instant_body)
    digest_ok, digest_failed, shown_items = push_digest_channel(
        seen, slots, slot, today, new_items, push_items,
        shown_ids, kept_ids, digest_title, digest_body)
    return finalize_run(seen, slot, t0, sleep_secs, gap_min, funnel,
                        instant_ok, digest_ok, shown_items, new_hits,
                        instant_failed or digest_failed or gap_failed, failures, total)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
