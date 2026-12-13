"""米游社评论区取码：补「正文为空、码只在置顶评论」的帖子。

**当前状态：默认关闭，且不建议直接启用。** 2026-12-14 重新探测结论（见 HANDOFF §12.31）：

1. 搜索接口返回键是 ``posts``（不是 ``list``）——本文件 ``search_post_ids`` 确实写错，
   但**这不是主要障碍**，改对也不通。
2. 真正的障碍是评论接口路径全错：``COMMENT_PATHS`` 里三条（getCommentList 的
   wapi/api/apihub 变体）实测**全部 404**。可用的是 ``/post/wapi/getPostReplies``。
3. **不需要 DS2 签名**。``getPostReplies`` 只要 ``post_id & gids & is_hot & order_type``
   四个普通参数即可返回评论（实测 retcode=0、12 条）。本文件里 gen_ds2 / DS2_SALT /
   APP_VERSION / DS2_HEADERS 这段（约占全文四成）在当前接口下是多余的。
4. 即便打通，**评论取码误报严重**：评论区是口语化自由文本，没有正文那种
   「兑换码：XXX」结构，find_codes 的逐行裸列规则会把 4-12 字中文短句当码。
   实测 5 个码帖里 2 个产出垃圾码（如「每次都是晚了一两天才知道」
   「那条楼消息太乱了怕被淹」），且假码会写入去重表永久占位。
   评论里的码还多为用户互传的好友邀请码（CA0CZQOVGP 这类），非官方兑换码。

所以启用不是「改一行」的事，而是一个需要重新设计过滤规则的新功能。**暂时不启用。**

所有易变项集中在顶部常量，接口失效时优先改这里；任何失败只记 WARN，
不影响正文抓码主流程。

用法（启用前请先读上面的状态说明）：
    import mihoyo_comments
    hits = mihoyo_comments.collect_comment_codes()   # 返回与 collect_codes 同结构的 dict 列表
"""

import hashlib
import random
import time
from urllib.parse import urlencode

import mihoyo_codes
from mihoyo_http import http_json

# ── 易变常量（接口失效时优先改这里）────────────────────────────
API_HOST = "https://bbs-api.miyoushe.com"
# ！以下三条实测全部 404（2026-12-14），保留仅作历史记录，启用前必须替换。
# 可用接口（实测 retcode=0、返回 12~38 条评论，且**不需要 DS2 签名**）：
#   GET /post/wapi/getPostReplies?post_id=<id>&gids=<gid>&is_hot=false&order_type=1&size=20
# 注意参数名是 order_type（不是 order），且 gids 与 is_hot 为必填；缺了会返回
# retcode=-1 "不支持的排序类型"。
COMMENT_PATHS = (
    "/post/wapi/getCommentList",
    "/post/api/getCommentList",
    "/apihub/wapi/getCommentList",
)
APP_VERSION = "2.50.1"
# ！DS2 签名在当前可用接口（getPostReplies）下**不需要**，实测裸请求即返回评论。
# 保留这段是因为：若将来接口收紧要求签名，gen_ds2 可直接复用。
# salt 与 APP_VERSION 绑定、会轮换，失效时先核对这里。
DS2_SALT = "xV8v4Qu54lUKrEYFZkJhB8cuOh9Asafs"  # 4X K2 salt，版本绑定，失效需换
PAUSE_SECONDS = 0.3
SEARCH_SIZE = 10
MAX_POSTS = 30
MAX_CONSECUTIVE_FAIL = 2

DS2_HEADERS = {
    "x-rpc-app_version": APP_VERSION,
    "x-rpc-client_type": "2",  # 安卓端
    "X-Requested-With": "com.mihoyo.hyperion",
    "Referer": "https://app.mihoyo.com",
    "Origin": "https://app.mihoyo.com",
}


def _log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def gen_ds2(query=""):
    """DS2 动态签名（client_type=2 安卓）。返回 "t,r,md5" 三段串。"""
    t = int(time.time())
    r = random.randint(100001, 200000)
    q = "&".join(sorted(query.split("&"))) if query else ""
    main = f"salt={DS2_SALT}&t={t}&r={r}&b=&q={q}"
    return f"{t},{r},{hashlib.md5(main.encode('utf-8')).hexdigest()}"


def search_post_ids(keywords=None, size=SEARCH_SIZE):
    """搜索命中的帖子 id（与正文抓码复用同一批关键词）。"""
    ids, seen = [], set()
    for kw in keywords or mihoyo_codes.DEFAULT_KEYWORDS:
        query = urlencode({"keyword": kw, "size": size})
        try:
            data = http_json(mihoyo_codes.SEARCH_API + "?" + query)
        except Exception as e:
            _log(f"[WARN] 评论源搜索 {kw!r} 失败：{e}")
            continue
        # 已知错（2026-12-14 复核）：搜索接口返回键是 "posts"，这里写成 "list" → 恒空。
        # 但**改对这里也不通**——真正障碍是 COMMENT_PATHS 三条路径全 404，
        # 可用路径是 /post/wapi/getPostReplies 且无需签名。详见文件头说明与 HANDOFF §12.31。
        # 保留原样不修：修好路径后评论取码会产生大量中文误报，需先设计过滤规则。
        for w in (data.get("data") or {}).get("list") or []:
            pid = str((w.get("post") or {}).get("post_id") or "")
            if pid and pid not in seen:
                seen.add(pid)
                ids.append(pid)
        time.sleep(PAUSE_SECONDS)
    return ids[:MAX_POSTS]


def fetch_comment_list(post_id):
    """拉单个帖子的评论列表；所有候选路径都失败时返回 None。"""
    params = {"post_id": post_id, "size": 20, "mode": 3, "order": 2}
    query = urlencode(params)
    headers = dict(DS2_HEADERS)
    headers["DS"] = gen_ds2(query)
    for path in COMMENT_PATHS:
        try:
            data = http_json(f"{API_HOST}{path}?{query}", headers=headers)
        except Exception as e:
            _log(f"[WARN] 评论接口 {path} 失败：{type(e).__name__}: {e}")
            continue
        if data.get("retcode") == 0:
            return data.get("data") or {}
        _log(f"[WARN] 评论接口 {path} retcode={data.get('retcode')} {data.get('message')}")
    return None


def extract_comment_texts(data):
    """从评论接口 data 里递归抽出所有评论正文字段。"""
    texts = []
    keys = ("content", "content_raw", "text")

    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k in keys and isinstance(v, str):
                    texts.append(v)
                else:
                    walk(v)
        elif isinstance(node, list):
            for x in node:
                walk(x)

    walk(data)
    return texts


def collect_comment_codes(keywords=None, post_ids=None):
    """返回评论里识别到的码，结构与 mihoyo_codes.collect_codes 的 hit 一致。

    连续 MAX_CONSECUTIVE_FAIL 个帖子都拉不到评论时判定接口不可用，提前退出，
    避免协议失配时对每个帖子都发 N 个无效请求。
    """
    pids = post_ids if post_ids is not None else search_post_ids(keywords)
    hits, seen = [], set()
    consecutive_fail = 0
    for pid in pids:
        data = fetch_comment_list(pid)
        if not data:
            consecutive_fail += 1
            if consecutive_fail >= MAX_CONSECUTIVE_FAIL:
                _log(f"[WARN] 评论接口连续 {consecutive_fail} 次不可用，本轮跳过评论区取码")
                break
            continue
        consecutive_fail = 0
        for text in extract_comment_texts(data):
            for h in mihoyo_codes.find_codes(text):
                if h.code in seen:
                    continue
                seen.add(h.code)
                hits.append({
                    "code": h.code, "region": h.region, "score": h.score,
                    "game": None, "title": "评论区", "url": "",
                    "source": "米游社评论区",
                })
        time.sleep(PAUSE_SECONDS)
    return hits
