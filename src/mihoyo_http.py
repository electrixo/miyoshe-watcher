"""米游社公共 HTTP 层：只读、gzip、有限重试。

风控要点（实测）：必须带 Accept-Encoding: gzip, deflate 并手动解压，
否则 urllib 默认 identity 会被返回 1034。
"""

import gzip
import json
import time
import zlib
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
HEADERS = {
    "User-Agent": UA,
    "Accept": "application/json, text/plain, */*",
    "Accept-Encoding": "gzip, deflate",
    "Referer": "https://www.miyoushe.com/",
}

TIMEOUT = 10
MAX_RETRY = 1


def decode_body(raw, encoding):
    """按 Content-Encoding 解压。抽成独立函数便于离线测试。"""
    encoding = (encoding or "").lower()
    if "gzip" in encoding:
        raw = gzip.decompress(raw)
    elif "deflate" in encoding:
        raw = zlib.decompress(raw, -zlib.MAX_WBITS)
    return raw.decode("utf-8", "replace")


def http_json(url, headers=None):
    last = None
    merged = dict(HEADERS)
    if headers:
        merged.update(headers)
    for i in range(MAX_RETRY + 1):
        try:
            req = urllib.request.Request(url, headers=merged)
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                text = decode_body(resp.read(), resp.headers.get("Content-Encoding"))
            return json.loads(text)
        except Exception as e:
            last = e
            if i < MAX_RETRY:
                time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"GET {url} 失败：{type(last).__name__}: {last}")


def search_posts(url, label, risk=None, pause=0.0, fetch=None,
                 log_prefix="[WARN]"):
    """搜索接口的统一调用与失败处理，返回 (data, 失败数)。

    抽出来的原因：兑换码 / 动态头像 / 官方活动三处各有一份几乎相同的
    「请求失败 → 记 risk → 打 WARN → sleep → 跳过」和「retcode != 0 → 同上」，
    复制了 3 份。以后调整失败策略只改这里一处。

    fetch 必须由调用方传入自己的 http_json（如 `fetch=http_json`）：
    这样测试 mock 模块内的 http_json 仍然生效，不用改测试。
    """
    fetch = fetch or http_json
    try:
        data = fetch(url)
    except Exception as e:
        if risk is not None:
            risk.append({"source": label, "retcode": None, "msg": str(e)[:160]})
        print(time.strftime("%H:%M:%S"), f"{log_prefix} {label} 失败：{e}", flush=True)
        time.sleep(pause)
        return None, 1
    if data.get("retcode") != 0:
        if risk is not None:
            risk.append({"source": label, "retcode": data.get("retcode"),
                         "msg": str(data.get("message"))[:160]})
        print(time.strftime("%H:%M:%S"),
              f"{log_prefix} {label} retcode={data.get('retcode')} {data.get('message')}",
              flush=True)
        time.sleep(pause)
        return None, 1
    return data, 0
