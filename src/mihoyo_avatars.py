"""米游社「动态头像」提醒（P3）。

复用 mihoyo_codes 的搜索接口与游戏映射：搜「动态头像」「兑换动态头像」，
只保留原神 / 崩坏：星穹铁道 / 绝区零三款游戏的帖子，返回帖子列表供主脚本
去重、单独推送（与兑换码一样抓到即推，不进日报、不受槽位限制）。

结果按相关度排序、单页 10 条，用 fresh_hours 做新鲜度闸门（与兑换码一致）。
"""

import time
import urllib.parse

import mihoyo_codes as codes
from mihoyo_http import http_json

# 关键词就用这两个：实测搜索是标题+正文全文匹配，能覆盖各类标题写法。
# 特征案例（用户 2026-12-10 提供，均含「动态头像」连续词）：
#   "动态头像，记得换"（原神用户帖）/ "赢得动态头像！"（星铁官方活动）/
#   "动态头像等你拿~"（星铁官方）/ "动态头像别忘了拿！！"（星铁用户帖）/
#   标题无「动态头像」但正文有「挽昼主题动态头像」（绝区零官方有奖活动）——全文搜索可覆盖。
KEYWORDS = ("动态头像", "兑换动态头像")
# 只提醒这三款游戏（用户 2026-12-10 确认）；其余游戏（未定/崩3/星布谷地等）忽略。
ALLOWED_GAMES = frozenset(("原神", "崩坏：星穹铁道", "绝区零"))
# 不做广告过滤：用户本意是「只要社区/官方发帖含『动态头像』就提醒」，
# 标题带「礼包/上新」的官方活动帖也是有效提醒，过滤会漏掉。


def collect_alerts(now=None, keywords=KEYWORDS, page_size=codes.PAGE_SIZE,
                   fresh_hours=codes.FRESH_HOURS, risk=None, games=None):
    """返回 (alerts, 失败请求数, 总请求数)。

    alerts 每项：{post_id, title, game, url, created_at, keyword}
    games 可选：关注游戏名集合（WATCH_GAMES 的结果）。与 ALLOWED_GAMES 取交集，
      未关注的游戏直接不产出——但搜索接口无法按游戏过滤，请求数不变。
    risk 可选：传入 list 则记录每个失败关键词的 retcode（与 mihoyo_codes 一致）。
    """
    now = time.time() if now is None else now
    cutoff = now - fresh_hours * 3600
    alerts, seen_pid = [], set()
    failures = total = 0
    allow = ALLOWED_GAMES if games is None else (ALLOWED_GAMES & frozenset(games))

    for keyword in keywords:
        total += 1
        query = urllib.parse.urlencode({"keyword": keyword, "page_size": page_size})
        try:
            data = http_json(codes.SEARCH_API + "?" + query)
        except Exception as e:
            failures += 1
            if risk is not None:
                risk.append({"source": f"头像搜索({keyword})", "retcode": None,
                             "msg": str(e)[:160]})
            print(time.strftime("%H:%M:%S"), f"[WARN] 头像搜索 {keyword!r} 失败：{e}", flush=True)
            time.sleep(codes.PAUSE_SECONDS)
            continue
        if data.get("retcode") != 0:
            failures += 1
            if risk is not None:
                risk.append({"source": f"头像搜索({keyword})",
                             "retcode": data.get("retcode"),
                             "msg": str(data.get("message"))[:160]})
            print(time.strftime("%H:%M:%S"),
                  f"[WARN] 头像搜索 {keyword!r} retcode={data.get('retcode')} {data.get('message')}",
                  flush=True)
            time.sleep(codes.PAUSE_SECONDS)
            continue

        for wrapper in (data.get("data") or {}).get("posts") or []:
            post = wrapper.get("post") or {}
            post_id = str(post.get("post_id") or "")
            if not post_id or post_id in seen_pid:
                continue
            created = int(post.get("created_at") or 0)
            if created and created < cutoff:
                continue
            title = str(post.get("subject") or "")
            body = str(post.get("content") or "")
            # 不做广告过滤：含「动态头像」的官方活动帖（哪怕标题带礼包/上新）也是有效提醒。
            # 只认三款游戏：先看搜索给的 game_id，再用标题/正文兜底识别
            game = codes.GAME_ID_MAP.get(post.get("game_id")) or codes.detect_game(title, body)
            if game not in allow:
                continue
            seen_pid.add(post_id)
            path = codes.GAME_PATH.get(post.get("game_id"), "ys")
            alerts.append({
                "post_id": post_id,
                "title": title,
                "game": game,
                "url": f"https://www.miyoushe.com/{path}/article/{post_id}",
                "created_at": created,
                "keyword": keyword,
            })
        time.sleep(codes.PAUSE_SECONDS)

    alerts.sort(key=lambda a: -a["created_at"])
    return alerts, failures, total
