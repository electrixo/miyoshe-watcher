"""星铁官方活动提醒（呜呜是个呜呜伯 uid=288909601）。

该博主是星穹铁道官方账号（认证：官方认证：星穹铁道小呜呜），发的活动帖标题
有规律：活动期「【有奖活动】XXX」/「XXX活动开启！」，结束后改成「【已开奖】XXX」。
本模块搜其活动帖，按 uid 过滤、去掉已开奖，返回与资讯 item 同构的字典，
由 watch_mihoyo 并入日报「官方活动」小类（不单独即时推）。
"""

import time
import urllib.parse

import mihoyo_codes as codes
from mihoyo_http import http_json

OFFICIAL_UID = "288909601"
# 搜索词：这两个实测能稳定命中该博主的活动帖（uid 在搜索结果里可直接拿到）
KEYWORDS = ("【有奖活动】", "呜呜 有奖活动")
# 标题含这些词表示活动已结束，不再提醒
ENDED_MARKERS = ("已开奖", "已发放", "已结束", "活动已过期")
TYPE_NAME = "官方活动"


def collect_events(now=None, keywords=KEYWORDS, page_size=codes.PAGE_SIZE,
                   fresh_hours=codes.FRESH_HOURS, risk=None):
    """返回 (items, 失败请求数, 总请求数)。

    items 每项与 watch_mihoyo.normalize 的输出同构：
    {post_id, title, summary, game, type, type_id, url, created_at}
    """
    now = time.time() if now is None else now
    cutoff = now - fresh_hours * 3600
    items, seen_pid = [], set()
    failures = total = 0

    for keyword in keywords:
        total += 1
        query = urllib.parse.urlencode({"keyword": keyword, "page_size": page_size})
        try:
            data = http_json(codes.SEARCH_API + "?" + query)
        except Exception as e:
            failures += 1
            if risk is not None:
                risk.append({"source": f"活动搜索({keyword})", "retcode": None,
                             "msg": str(e)[:160]})
            print(time.strftime("%H:%M:%S"), f"[WARN] 活动搜索 {keyword!r} 失败：{e}", flush=True)
            time.sleep(codes.PAUSE_SECONDS)
            continue
        if data.get("retcode") != 0:
            failures += 1
            if risk is not None:
                risk.append({"source": f"活动搜索({keyword})",
                             "retcode": data.get("retcode"),
                             "msg": str(data.get("message"))[:160]})
            print(time.strftime("%H:%M:%S"),
                  f"[WARN] 活动搜索 {keyword!r} retcode={data.get('retcode')} {data.get('message')}",
                  flush=True)
            time.sleep(codes.PAUSE_SECONDS)
            continue

        for wrapper in (data.get("data") or {}).get("posts") or []:
            post = wrapper.get("post") or {}
            pid = str(post.get("post_id") or "")
            if not pid or pid in seen_pid:
                continue
            # 只认该博主
            if str(post.get("uid") or "") != OFFICIAL_UID:
                continue
            created = int(post.get("created_at") or 0)
            if created and created < cutoff:
                continue
            title = str(post.get("subject") or "").strip()
            if any(m in title for m in ENDED_MARKERS):
                continue
            seen_pid.add(pid)
            # 该博主发星铁活动，固定归到星铁
            items.append({
                "post_id": pid,
                "title": title,
                "summary": "",            # 搜索结果无摘要，日报该小类不展示摘要
                "game": "崩坏：星穹铁道",
                "type": TYPE_NAME,
                "type_id": 4,             # 新类型，与 TYPES 的 1/2/3 区分
                "url": f"https://www.miyoushe.com/sr/article/{pid}",
                "created_at": created,
            })
        time.sleep(codes.PAUSE_SECONDS)

    items.sort(key=lambda i: -i["created_at"])
    return items, failures, total
