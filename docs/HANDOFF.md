# 交接说明（Agent Handoff）

> 面向接手本项目的 agent / 开发者。仓库公开，本文不含凭证、个人账号或本机路径。
> 有冲突时以仓库里的实际代码为准。

**接手先看**：[`docs/signin-protocol.md`](signin-protocol.md) —— 签到接口、凭证、错误码、变更时间线与差距表
（2026-11-27 核对；旧路径实测可用，签到当前按产品决策未启用）。

## TL;DR

- 只做米游社的 Python 工具：福利监测 + 兑换码提醒（只读），可选自动签到（需 Cookie）。
- 零第三方依赖，运行在 GitHub Actions；**183 个离线测试全绿**（`PYTHONPATH=src python -m unittest discover -s tests`）。
- 已验证：真实抓取、pushplus 送达、真实签到、Actions 定时运行。
- 当前设计（2026-11-27 起「密打 + 分槽」）：单条 `7,37 * * * *`（48 点/天，实际兑现 4~5 次），
  脚本按北京时间早/午/晚报分槽去重。详见 [`slots-dispatch.md`](slots-dispatch.md)。
- 签到默认关闭，需仓库 Variables `CHECKIN_ENABLED=true` 才执行。
- 已补 `LICENSE`（MIT）；推送去重由状态里的 `slots` 承担（见第 5 节）。

## 1. 项目边界

| 做 | 不做 |
|---|---|
| 抓米游社公开公告/活动/资讯 | 不抓微博、TapTap |
| 用搜索接口识别兑换码 | 不代替用户兑换 |
| 可选：用用户自己的 Cookie 签到 | 不识别验证码、不伪造指纹、不用代理池 |
| 单账号 | 不做多账号、Web UI、数据库 |

## 2. 仓库结构

```
docs/HANDOFF.md        本文
docs/signin-protocol.md 签到协议事实清单（接口 / 错误码 / 变更时间线）
docs/slots-dispatch.md  调度方案：密打 + 分槽（现行）
docs/schedule-drift.md  历史偏移实测
docs/digest-timing.md   已作废的反推方案（存档）
src/
  watch_mihoyo.py    入口：资讯 + 兑换码日报；--dry-run/--seed/--codes-only/--test-push
  mihoyo_codes.py    搜索采集 + 兑换码识别（字母数字评分、中文短语、书名号/顿号列举/隐藏码）
  mihoyo_comments.py 评论区取码（默认关闭，MIHOYO_COMMENTS=1 才启用；接口路径待实测）
  mihoyo_http.py     gzip/deflate、10s 超时、1 次重试
  checkin.py         签到：DS2、info 先行、失败分类、1/3/7 告警
tests/               101 个离线用例 + fixtures；tests/__init__.py 负责把 src/ 加入 sys.path
state/
  seen_news.json     posts + codes + slots（早/午/晚报最后推送日期）
                     + runs（每轮到达记录）+ coverage（发布→推送时延）
  checkin_state.json last_run/last_ok/alerts
.github/workflows/
  watch.yml           主流程：密打 cron，每轮跑完整流程
LICENSE               MIT
```

## 3. 协议事实（2026-11 实测）

### 3.1 资讯（免登录）

```
GET https://bbs-api-static.miyoushe.com/painter/wapi/getNewsList
    ?client_type=4&gids=<2|6|8>&page_size=10&type=<1公告|2活动|3资讯>
```

字段：`data.list[].post.{post_id, subject, content, created_at}`、`text_summary`。

### 3.2 搜索（免登录）

```
GET https://bbs-api.miyoushe.com/post/wapi/searchPosts?keyword=…&page_size=10
```

默认关键词（11 个）：兑换码、前瞻直播兑换码、礼包码、兑换中心、版本福利、
前瞻直播内容总结、前瞻总结、省流、直播总结、隐藏兑换码、兑换码汇总。

### 3.3 兑换码识别

- 字母数字：评分制（形态 +1、语境 +2、前缀 +2、混合 +1、长度 +1，阈值 4）
- 纯字母且无已知前缀直接丢弃（修复 `ENHANCEMENT` 误报）
- 中文/英文短语：取「国服/国际服：」标注之后的片段；中文 4–12 字、英文 3–32 位
- 另支持：书名号（`兑换码①：【码】`）、顿号/无冒号列举、隐藏汇总帖纯字母码（靠强语境闸门）
- 注意：无标注的纯文本中文码（如裸列在正文里、无任何引导词）仍抓不到；评论区码因接口未通也抓不到

### 3.4 签到

> ⚠ 2026-11-20 米游社灰度调整了凭证与签到路径；**2026-11-27 外网实机验证本账号 old 路径仍可用**
> （roles/info/sign 全通，sign 返回 `-5003`）。下面的路径 / Cookie 说明仍反映**当前代码行为**，
> 最新协议事实与错误码见 [`signin-protocol.md`](signin-protocol.md)。

```
GET  https://api-takumi.mihoyo.com/binding/api/getUserGameRolesByCookie
GET  {host}{path}/info?act_id=&region=&uid=&lang=zh-cn   → data.is_sign
POST {host}{path}/sign  {"act_id","region","uid","lang":"zh-cn"}
```

| game_biz | 游戏 | act_id | signgame | host + path |
|---|---|---|---|---|
| hk4e_cn | 原神 | e202311201442471 | hk4e | api-takumi + /event/luna |
| hkrpg_cn | 星铁 | e202304121516551 | hkrpg | 同上 |
| nap_cn | 绝区零 | e202406242138391 | zzz | act-nap-api + /event/luna/zzz |

```
APP_VERSION = "2.117.0"
SALT        = "t0qEgfub6cvueAPgR5m9aQWWVciEer7v"
DS2 = f"{t},{r},{md5(f'salt={SALT}&t={t}&r={r}&b={body}&q={query}')}"
```

错误码：`0` 成功、`-5003` 已签（算成功）、`-100` 登录失效、`1034` 人机验证、`-1` 签名/参数错误。
Cookie：网页只下发 `_v2` 名，luna 只认 V1；`norm_cookie()` 负责补齐。

风控：必须带 `Accept-Encoding: gzip, deflate` 并解压；请求间隔 0.3s；签到前先 `--probe`。

## 4. 运行流程

### 4.1 watch

```
collect_news: 3 游戏 × 3 类型 = 9 请求
collect_codes: 5 个关键词 = 5 请求
  → 过滤（活动全收；公告/资讯按关键词）
  → 去重（posts 按 post_id；codes 按 code）
  → 生成日报 / 新码消息
  → pushplus
  → 推送成功后才写状态
```

- 首次运行只登记，不推送
- 无新内容不推送
- 推送失败不写状态，退出码 1
- 无 token 时只打印，状态照常记录
- `--codes-only`：跳过资讯，只搜码
- `--test-push`：只发测试消息，不抓取、不写状态

### 4.2 checkin

```
roles → 每个角色 info → 已签跳过 → sign → 复核 info 只取天数（不翻案）
```

失败分类：网络重试 2 次；`-100`/`1034`/`-1` 零重试并停止后续游戏；部分失败记 partial。
签到默认关闭：`CHECKIN_ENABLED=true` 才运行；无 Cookie 时 exit 0 跳过。

### 4.3 日志

- `[码] + CODE | 游戏 | 区域 | score=…`，并汇总新码/候选数
- `[码] 本轮未发现新兑换码（候选 N 个）`
- `[推送] 成功/未配置/失败`
- `[覆盖] 原神 活动 发布 11-27 12:03 → 推送 14:25（+2h22m）`
- `[ERROR] PUSHPLUS_TOKEN 无效或已过期（code=903）`
- `[ERROR] 资讯抓取全部失败 / 兑换码搜索全部失败`
- 签到：`[告警] 推送成功`、`[ERROR] 告警未送达，本次不推进告警阶梯`

日志只进 Actions 日志和 Job Summary，不进 pushplus；pushplus 只收日报/告警正文。

## 5. 定时

| 项 | 值 |
|---|---|
| cron | `7,37 * * * *`（每 30 分钟一个点，一天 48 点） |
| 实际兑现 | 约 4~5 次/天（GitHub 只派发少数触发点，约 2%） |
| 每轮内容 | 抓资讯 + 抓码 + 签到（签到幂等；未启用则跳过） |
| 推送去重 | 早报 09–12 / 午报 12–18 / 晚报 18–24，每槽每天最多一条日报 |
| 夜间静默 | 00–09 不推、不登记，内容攒到早报第一轮 |
| 新码 | 不受槽限制，随时推（夜间静默除外） |

- 实测派发延迟 4h07–11h46，且**派发本身随机**：24 小时内 19 个触发只兑现 1 次
- 所以不再反推触发时刻（前提不成立），改用密度换覆盖；被丢弃的触发点不产生请求
- 某槽当天无兑现时，资讯并入下一槽的日报，不丢数据
- 真要准点只能换外部触发（国内云主机 + `workflow_dispatch`）

## 6. 当前状态

| 项 | 状态 |
|---|---|
| 代码 | 完成 |
| 离线测试 | 101 个通过 |
| 真实抓取 | 通过 |
| pushplus 送达 | 通过 |
| 签到 | 11-20 真实运行通过（1m31s）；**当前未启用是产品决策**；11-27 外网实测 roles/info/sign 全通 |
| Actions 定时 | 密打 + 分槽去重（2026-11-27 起，观察中） |
| 推送去重 | 已实现（`slots` 早/午/晚三槽）|
| 覆盖度量 | 已实现：`runs` 到达记录 + `coverage` 发布→推送时延，`--report` 输出近 14 天统计 |
| HTTP 调优 | 已做（TIMEOUT 10 / MAX_RETRY 1）|
| README | 已更新 |
| LICENSE | 已补（MIT）|

## 7. 待办

1. [x] 补 `LICENSE`（MIT）——已完成。
2. [x] 推送去重——已完成：密打下按早/午/晚三槽去重，同槽同日只推一条日报（替代原 `last_digest_date` 补抓门）。
3. [x] HTTP 调优——已完成：`mihoyo_http.py` 的 `TIMEOUT` 20→10、`MAX_RETRY` 2→1。
4. [x] 评论区取码——实测结论：加 DS2 签名后候选路径仍全部 404，接口路径/salt 未经真机验证，
   **保持默认关闭**（`MIHOYO_COMMENTS=1` 才启用）。模块代码完整、有降级，待接口确认后可启用。
5. [ ] 签到兼容性增强（**可选，非启用前提**）：11-27 实测旧路径可用，故暂不改；
   等出现 `-500001`/`-100` 时再按 [`signin-protocol.md`](signin-protocol.md) 1.2 迁移分段路径、
   V2 优先、补 `-464`/`1002`/`-500001` 分类。启用前的自检见该文档第 8 节。
6. [x] 覆盖 18:00 发布的资讯（约 24%）：密打后由晚报槽（18–24）覆盖，但依赖当天该时段有兑现。
7. [x] 覆盖度量：每轮记 `runs`、每推一条记 `coverage`，`--report` 输出近 14 天
   运行次数/槽覆盖天数/12 点批与 18 点批的延迟中位数与 P90，已接进 Job Summary。

## 8. 注意事项

1. cron 是 UTC；延迟 4~12 小时、派发率约 2% 是常态。按「能收到」设计，不按准点设计。
2. 整点最拥堵，用 `:07`、`:10`、`:30`、`:37`。
3. 资讯/搜索必须带 gzip 头，否则 1034。
4. 中文码主要靠「国服/国际服：」标注，也支持书名号/顿号/无冒号列举与强语境隐藏码；
   完全无标注的裸中文列举仍抓不到。
5. 搜索按相关度排序、单页 10 条，召回有限。
6. `APP_VERSION`/盐值/`act_id` 会轮换；`-1` 时先核对。
7. Cookie 静态、不自动续期。
8. 两个 job 都会 commit/push，必须保持 `needs: watch` 串行。
9. 公开仓库日志公开；不要打印凭证。
10. 不要使用 `pull_request_target` / `workflow_run` 注入 secrets。
11. 参考实现均无 LICENSE，只参考协议与设计，不复制代码。

## 9. 常用命令

```bash
python -m unittest discover -s tests -t .

python src/watch_mihoyo.py
python src/watch_mihoyo.py --dry-run
python src/watch_mihoyo.py --seed
python src/watch_mihoyo.py --codes-only
python src/watch_mihoyo.py --test-push
python src/watch_mihoyo.py --report

python src/checkin.py --probe
python src/checkin.py --dry-run
python src/checkin.py
```

## 10. 验收

- [x] 183 个离线测试通过
- [x] `--dry-run` 能预览且不写状态
- [x] 配置 token 后能收到 pushplus
- [x] `src/checkin.py --probe` 无 1034
- [x] Actions 手动/定时运行绿色，Job Summary 有内容
- [x] 仓库无凭证/个人/公司信息
- [x] README 与 LICENSE 完整

## 11. 参考实现

- `chichengzibu/game-checkin`：失败分类、幂等、stoken 续期、Cookie V2→V1 坑
- `qwe123456hh/mihoyo-checkin`：Actions 部署、当前可用常量、多账号 Secrets 命名
- `Marchen-orz/MiyoQian`：11-21 的 V1→V2 凭证切换、按游戏分段的签到路径、错误码（MIT）

前两者无 LICENSE，MiyoQian 为 MIT；本项目一律只参考协议事实与设计，不复制代码。

---

## 12. 近期改动与踩坑（2026-11-27 ~ 11-29）

> 这一节是给接手 agent 的「为什么这么改」记录。改动都已落地，下面只讲背景和坑，避免重复踩。

### 12.1 调度：从「反推触发」改为「密打 + 分槽」（11-27）

**推翻旧方案的证据链**（详见 `docs/slots-dispatch.md`、`docs/schedule-drift.md`）：

- 28 个样本偏移 4h07–11h46，**且派发本身大量丢失**；
- 探针实验（单 cron / 单 job / 无状态提交）证明：**19 个定时触发只兑现 1 个（派发率约 2%）**，
  hourly 探针 13 个触发只兑现 1 个——瓶颈是**派发几乎不发生**，不是延迟，也不是 workflow 结构；
- 派发发生时是准的（探针 +28m），所以不赌时刻，改用密度换覆盖。

**当前设计**：单条 cron `7,37 * * * *`（每 30 分钟，全天 48 点），每次兑现跑完整流程；
脚本按北京时间分三槽（早 00-12 / 午 12-18 / 晚 18-24），每槽每天最多推一条日报；
新码不受槽限制随时推；签到幂等每轮照跑。

**踩坑**：原先以为"延迟大 = 触发时刻没提前够"，花了很多轮调 cron 偏移，方向错了。
判断派发是否丢失，要看 `Actions runs` 数量 vs cron 触发点数，而不是看单次偏移。

### 12.2 「抓到但没推」：放宽 `wanted()` 关键词（11-29）

**现象**：用户反馈"没抓到资讯"，但日志显示资讯接口每次都成功抓到 90 条（失败 0/9）。
真正原因：`wanted()` 只用 9 个窄关键词过滤标题/摘要，把 43/90 条滤掉，其中
「限定5星角色登录即领」「礼盒代币」「商城上新」「限时频段」这类真福利被**静默登记、永不推送**。

**修复**：`KEYWORDS` 补 12 个明确福利信号（即领/礼盒/代币/上新/限时/免费/赠送/补偿/开服/公测/预约/返利）。
**刻意不加入**版本更新说明 / 祈愿概率UP / 账号封禁公示——用户明确不要这类，实测噪音大。
命中从 47→51 条，新增 2 个测试锁住放行与排除规则。

**踩坑**：参考 `electrixo/mihoyo-code-watch`（同账号另一仓库）能抓到，是因为它**不做标题窄关键词二次过滤**
（搜索命中福利词就整条推），且有专门的 TapTap 游戏活动页数据源。本项目是米游社单源 + 分游戏日报，
**不照搬它的多源架构**，只迁移"别用窄关键词砍掉有效内容"这一条经验。

### 12.3 兑换码识别的历史修复（11-21 ~ 11-23）

按用户提供的大量真实米游社帖子逐步补齐，全部有离线测试锁定：

- 省流/总结帖关键词：`前瞻直播内容总结`/`省流`/`直播总结` 等；
- `兑换码①：【中文码】` 书名号格式（`extract_bracketed`）；
- 无标注顿号/无冒号列举中文码（`extract_cn_list`）；
- 隐藏兑换码汇总帖的纯字母码（`extract_hidden_ascii`，靠强语境闸门 + 英文词黑名单）；
- 国际服纯小写字母码（靠 `国服/国际服：` 标注识别）。

**踩坑**：中文码没有形态规律，不能靠"前缀白名单"识别（那是英文码的思路），只能靠
「标注结构 + 强语境」。误报比漏报更糟，所以每加一类规则都配了误报样本测试。

### 12.4 评论区取码：已写但未接通（11-23）

`src/mihoyo_comments.py` 是**完整、可运行、有测试、有降级**的模块（DS2 签名 + 多候选路径 + 失败退化），
但实测加 DS2 签名后候选接口仍全部 404——接口路径/salt 未经真机验证，**保持默认关闭**
（`MIHOYO_COMMENTS=1` 才启用）。不要删它，它是"接口确认后即可启用"的预留实现。

### 12.5 工程坑（重复出现，务必注意）

1. **`git push` 走代理 502**：本环境 `github.com:443` 的 CONNECT 经常 502，直连又连不上。
   解法：用 GitHub REST API（Git Data API 建 blob → tree → commit → 更新 ref）做原子提交，
   作者仍是 electrixo。本会话后期所有推送都走这条路。
2. **本地 git 身份是 Gitee 的 `r3doc`**：与 GitHub 的 `electrixo` 不一致。
   用 API 提交时在 commit 的 author/committer 显式写 electrixo；本地仓库级 config 也可设。
3. **仓库被重命名**：`electrixo/mihoyo-watcher` 会 301 到 `electrixo/miyoshe-watcher`，
   API 用 repo id `1461004624` 可绕过重定向。
4. **token 绝不入库/入文档**：本会话曾明文交换过 GitHub token 与 pushplus token，均已用完作废。
   仓库 `.gitignore` 已排除 `config.json`/`cookie.json`。新增代码不要打印凭证。
5. **演示推送用独立脚本**：`test_push_codes.py` 曾用于验证"中文码识别 + 推送链路"，
   它绕过 seen 去重、不写状态，是一次性工具，**用完即删、不入库**。
6. **token 只在 GitHub Secrets**：本地跑 `push()` 会因无 `PUSHPLUS_TOKEN` 返回 None（只打印不推送）。
   要在本地真发演示推送，需临时提供 token；不要为了演示改正式 workflow。

### 12.6 清理由来

`docs/experiments/`（拆分 vs 合并 cron 的旧对照备份）已删除——架构已改密打，旧实验备份无参考价值。
`docs/digest-timing.md` / `docs/schedule-drift.md` 保留：含 28 样本实测数据，是"为什么改密打"的证据链。

2026-11-30 代码清理（都是 0 引用，原位置已留注释说明来历）：
- `mihoyo_codes.SEQ_MARK_RE`：早期「按序号切段取码」方案残留，已被 `CN_LIST_RE` 取代；
- `checkin.MAX_ACCOUNTS`：多账号方案的预留常量，最终按单账号实现；
- `--codes-only` 保留为手动工具（前瞻夜补抓），已在 docstring 标注不在调度里；
- `GAME_PATH` / `GAME_ID_MAP` / `GAME_RULES` 里的崩坏3、崩坏学园2、未定**不删**：
  排除只是本项目当前的取舍，映射表是给 fork 使用者的公共能力。

### 12.7 资讯三类全推 + 每类展示 3 条（12-02）

**改动**：`wanted()` 不再按关键词过滤——公告/活动/官方资讯三类**全部推送**；
`render()` 改为按**类型**分组（不再按游戏），每类最多展示 3 条（`pick_display()`，按发布时间倒序）。

**为什么推翻之前的关键词过滤**：用户核对了大量帖子后确认"抓到了只是被过滤"，
明确要求三类资讯都推。之前 `wanted()` 的 9+12 个福利关键词会把版本说明/角色展示/生日快乐
等挡掉——现在这些也推。注意这与 12.2 的"福利信号关键词"是**相反方向**的决策，以本节为准。
（12-02 后续清理：死的 `KEYWORDS` 常量已删除，`wanted()` 仅保留为过滤策略单一入口、恒返回 True。）

**未展示的帖不丢**：每类超过 3 条的部分通过 `keep_posts` 不登记进 seen，留给下一槽排队；
`--report` 的时延统计也只算实际展示的帖。代价是 GitHub 派发少时，积压资讯要几轮才推完。

**测试**：`test_all_three_types_are_wanted` / `test_pick_display_per_type_limit` /
`test_render_groups_by_type` 锁定新行为；100 个测试全过。

### 12.8 死代码清理（12-02）

审查脚本时发现并修复两处维护隐患（行为不变）：

1. **死的 `KEYWORDS` 常量**：12.7 改全推后没人再用 `wanted()` 里的关键词，22 个词的常量成死代码。
   已删除；同时删掉永不可达的"未命中关键词→静默登记"分支，更新 `select_new` 过时文档串。
   `wanted()` 保留为过滤策略单一入口（恒 True），日后要恢复筛选只改这一处。
2. **`render()` 重复截取**：原先 main 用 `pick_display` 截取后传给 render，render 内部又调一次
   `pick_display`——结果虽相同，但两处耦合（`per_type` 不一致就会出 bug）。
   现改为职责分离：`pick_display` 负责截取、`render` 只排版；新增 `test_render_does_not_truncate`
   锁定"render 不截取"。注意：调用 render 前必须先 pick_display（first_run 预览也已同步）。

### 12.9 夜间静默期原地等到 09:00（12-02，提交 0f844cc）

夜间 09:00 前静默不推、内容攒到早报，但"攒着"等于把送达委托给下一次运行——
派发稀疏时下一次可能整天不来（11-26 晚就出现过）。所以加了：静默期若有可推内容且
距 09:00 ≤ `MAX_QUIET_SLEEP`（5.5h），本轮原地 `sleep` 到 09:00 再推；超过上限才留到下一槽。
`watch.yml` 的 job 超时相应从 10 分钟改到 360 分钟（GitHub 单 job 硬上限 6h）。

> 注：这段等待逻辑起初把码也一起等（等不到就 hold），是 12-05 的 bug，已在 12.11 修正——
> 现在**只等资讯，码抓到就推**。代码注释里的「见 HANDOFF §12.9」指的就是本段。

### 12.10 原神 7.3 直播码漏抓：两个真 bug（12-05）

用户反馈 12-04 晚直播的 6 个码（她所眷爱的世界/冰之女皇安娜丝塔夏/冬宫侍影达妮卡 +
theworldsheloves/cryoarchonafs/theheadmaid）没收到。**不是没抓到帖子，是识别链路两处 bug**：

1. **标注段被换行截断**：帖子正文是「国服：(中文也是兑换码)\n码A\n码B\n国际服：\n码…」这种
   逐行裸列，`MARKER_RE` 用 `\n` 当段结束符，导致「国服：」段匹配为空、6 个码只认出 1 个。
   修复：`MARKER_RE` 加 `re.S` 允许跨行，收尾改用"下一标注/章节标题/书名号"；`extract_marked`
   的 token 清洗加 `.strip("()（）")` 去掉括号说明。**锁住回归**：
   `test_marked_multiline_bare_list`（用真实帖子 80001567 的格式）。
2. **搜索接口正文截断到 100 字符**：码在末尾国际服段被截掉（`thehead`、`THEWORLDSH`）。
   修复：`collect_codes` 对 `len(body) >= 100` 的帖调 `getPostFull` 补全文
   （`data.post.post.content`，多套一层 post），失败回退截断正文只记 WARN。
   补全文后偶带回 HTML 属性名（CLASS/DIVIDER/…）和 32 位资源 hash——加入 `ENGLISH_NOISE` /
   `STOPWORDS`，并加 `_looks_like_hash` 过滤（两条提取路径都过滤）。

**验证**：真实帖子 80001567 的 6 个码全识别、0 误报；线上 `collect_codes` 新码正好是这 6 个。
**遗留**：米游社全文接口短时间高频调用会返回空（风控），本例靠少量截断帖补取、影响有限。

**补充（用户又给了第二篇 79986028）**：这类是**富文本 HTML**，码在 `<h1>` 里、由
`<h2>「XX」前瞻兑换码</h2>` 标题引导，**没有「国服：」标注**。三处追加修复：
- `fetch_full_body` 清洗 HTML：块级标签（h1-h6/p/div/br/li/tr）转 `\n`、内联标签去文本，
  保留逐行结构（不清洗会把 `<span>` 里的中文码漏掉、把 class/divider 属性当码）；
- 新增 `extract_heading_codes`：标题含"兑换码"且 ≤25 字，取其后连续纯中文 4–12 字短行；
  `CN_BLOCK` 补「信息/旅行者/提前/各位」等，避免正文长句"…兑换码和活动信息"被误切；
- 两篇真实帖（79986028 / 80001567）均全识别、0 误报；再加 2 个回归测试（共 108）。

### 12.11 夜间静默把码也拦住了（12-05，重要）

用户质疑"不是抓到码就直接推吗"——**查 12-05 03:02 运行日志证实**：那轮抓到 7 个码
（含原神 7.3 全部直播码），但日志显示"夜间静默，距 09:00 5h 超过等待上限，留到下一槽"，
**一个码都没推**。根因：`push_codes = bool(new_hits) and not quiet`——码被夜间静默挡住，
且等待逻辑把码和资讯一起等，等不到就全 hold。直播码 12-07 过期，等到 09:00 都可能来不及。

**修复**：码不受槽位/静默限制，抓到立即推（符合最初设计原则）。
- `push_codes = bool(new_hits)`（去掉 `not quiet`）；
- 等待逻辑 `if quiet and push_items and not dry`——**只等资讯，不等码**；
- 夜间有码无资讯 → 直接推纯码消息；有码有资讯 → 码先推、资讯等 09:00。
- 更新 `test_quiet_hours_push_codes_immediately_hold_news`：夜间推码+hold 资讯、早报补推资讯不重推码。
- 模拟验证：夜间 6 个直播码 → 立刻推 1 条"新兑换码（6）"，6 码齐全。

**教训**：`quiet` 的语义是"别半夜推日报打扰用户"，不该套到有时效性的码上。
这类"通用开关误伤特例"的 bug 靠日志才能发现——用户反馈"抓到了没推"时优先查运行日志的
`[槽]` 行，而不是猜测识别逻辑。

### 12.12 晚报兜底清空积压（12-05）

用户明确设计原则：**晚报是当天最后兜底，触发了就把当天资讯全发过来，不能落到第二天**；
码仍是抓到就推（标题不带"晚报"字样，不改）。

**问题**：`pick_display` 对所有槽都用每类 3 条上限，晚报超出的部分"留给下一槽"——
但晚报已是最后一槽，留着就是次日早报，违背兜底语义。

**修复**：`pick_display(per_type=None)` 表示不限；main 里 `slot == "evening"` 时传 None，
早/午报仍每类 3 条。晚报一次推完当天该类全部积压并登记，无 kept、不拖次日。
新增 `test_pick_display_evening_unlimited` / `test_evening_digest_clears_all_backlog`（共 110 测试全过）。

### 12.13 星布谷地 11 码汇总帖漏抓 + 三种误报（12-07）

用户发现帖子 79976315（"共11个"兑换码汇总）只推了 4 个码，且含 GLOBAL/SERVER/"也会同步整理发布"误报。
**两个真 bug**：

1. **`content` 是 JSON 串**：`{"describe":"正文...","imgs":[...]}`。不解析的话，码前的字面 `\n`
   被 `extract` 的 `upper()` 变成 `N` 粘到码上（`\nXBGD1204` → `NXBGD1204`），评分制又因
   XBGD 非常见前缀、大小写混合而挡掉——11 个码只认出 3 个错误前缀的。
   修复：`fetch_full_body` 检测 content 以 `{` 开头 → `json.loads` 取 `describe`、字面 `\n` 转真换行。
2. **逐行裸列 + 7 位短码**：这些码最短 7 位（XBGD666），低于 `extract` 的 8 位门槛；
   中文码在前瞻汇总帖里是"标题→隔一行说明→逐行码"，`extract_heading_codes` 遇说明行即停。
   修复：新增 `extract_listing_codes`——"兑换码"引导行后，逐行裸取 6–32 位字母数字 /
   4–12 字纯中文码，夹奖励说明行跳过（最多 2 行说明），话题标签结束。

**误报清理**：`extract_cn_list` 把"…也会同步整理发布"切成码 → CN_BLOCK 补"也会/同步/整理/发布"等；
`extract_hidden_ascii` 把"（Global Server）"当码 → ENGLISH_NOISE 补 global/server/亚服/欧服等。

**验证**：真实帖 79976315 全 11 码、80031893 中英 6 码、80001567、79986028 均正确识别 0 误报；
线上 `collect_codes` 命中 11/11、0 误报。新增 2 个回归测试（共 112 全过）。
**注意**：XBGD666 / MWDX1204 此前不在 seen，修复后下次运行会作为新码补推给用户。

### 12.14 日报改按游戏分大类（12-07）

用户反馈 12-05 日报"看的太乱"：先按类型分组、每条再带 [游戏] 前缀，同一游戏的内容散在
三个段落里。明确要求**严格按游戏作为大类**（如【原神】-【公告】）。

**改动**：只动 `render()`（排版层），抓取/去重/分槽/`pick_display` 截取逻辑全部不变：
- 大类 `### 游戏名（总条数）`，顺序按 `GAMES` 声明序（原神→崩坏：星穹铁道→绝区零），
  其余已知游戏按名称排序，`未识别游戏`（只可能出现码）垫底；
- 游戏内小类 `#### 兑换码 → 公告 → 活动 → 资讯`（沿用 `TYPE_ORDER`），空小类不显示；
- 兑换码归进对应游戏大类，码行不再重复游戏名，只留 `· 区域`；资讯条目去掉 [游戏] 前缀；
- 国服兑换提示保留一条，放在所有大类之后（有码才显示）。

**测试**：`test_render_groups_by_type` 改名为 `test_render_groups_by_game_then_type`，
新增 `test_render_game_order_and_code_grouping`（多游戏排序、码归组、未识别垫底、
去前缀），`test_render_does_not_truncate` 断言改为 `#### 公告（4）`。113 个测试全过。
用 12-05 真实日报数据回放渲染验证：原神 14 / 星铁 4 / 绝区零 10 / 未识别 1，结构清晰。

**注意**：`pick_display` 的每类 3 条上限仍是**跨游戏按类型**计数（早/午报），本次不改；
若日后想按"每游戏每类"限量，改 `pick_display` 即可，render 无需再动。

### 12.15 逐行裸列英文码继承标题区域（12-07）

用户拿 12-05 旧推送截图再次反馈"也会同步整理发布"误报（原帖 80031893）。核实：该误报已由
§12.13 修复，拉原帖全文实测当前代码 6 码全中、0 误报；GLOBAL/SERVER/也会同步整理发布
均已登记进 seen（12-05），不会再推。截图是修复前的旧消息，无需再改识别逻辑。

**顺手修的小瑕疵**：`extract_listing_codes` 给英文码固定 `region=None`，导致原帖明确写了
「国际服前瞻兑换码（Global Server）」的 3 个英文码仍显示"区域未标注"。现改为**区域继承
引导标题**：标题含 国际服/海外/global/international → 国际服；含 国服/官服 → 国服；
无标注保持 None。中文码仍固定国服。新增 `test_listing_codes_region_from_heading`，
`test_listing_codes_cn_and_intl_with_skip` 补区域断言（共 114 测试全过）。
原帖实测：3 中文码=国服、3 英文码=国际服。

### 12.16 星布谷地进游戏映射（12-07）

用户确认把新游戏「星布谷地」加入映射，让 XBGD/MWDX 码在日报里单独成大类。
实测帖 79976315 的 `game_id=10`；`/xbgd/article/` 路径 404，文章 ID 全局唯一，
URL 沿用 `GAME_PATH` 的 "ys" 回退（/ys/article/79976315 实测可访问）。

- `GAME_ID_MAP` 补 `10: "星布谷地"`；`GAME_RULES` 追加（"星布谷地"/"星谷米游姬"/"xbgd"/"mwdx"），
  码前缀本身即强识别词；放表尾，不影响既有游戏的判定顺序。
- `watch_mihoyo.render` 无需改动：非主抓游戏自动按名称排序成大类（主抓三游戏之后、未识别之前）。
- 新增 `test_detect_game_xbgd` / `test_render_other_known_game_category`（共 116 全过）。
  原帖实测：识别为星布谷地、11 码全中，渲染为 `### 星布谷地（11）`。

### 12.17 卡池描述被逐行规则误当码（12-07）

`extract_listing_codes`（12.13 加的逐行裸列规则）在"兑换码"列表后遇到**章节标题**
（如「卡池：」「新角色：」「活动：」）时没有结束列表，把其后的中文短行
「上半女皇达妮卡」「下半法尔伽尼可」（前瞻总结帖 79998415 的卡池描述）当成码推给用户。

**修复**：遍历时遇到"以冒号结尾的短行（≤12 字）"即结束当前列表。
「兑换码：」这类引导行在前面已单独处理，不会误伤。
新增 `test_listing_codes_stop_at_section_heading`；5 篇真实帖（79998415/79976315/
80031893/80001567/79986028）全部按预期识别、0 误报；117 测试全过。

**演示推送**：用临时 workflow（demo-push.yml + demo_payload.json）推了一条"改动后格式"
日报到微信确认渲染效果（pushplus code=200），随后 force 回退 main 删除了临时文件，
业务代码未受影响。教训：演示用的临时 workflow/文件用完必须回退，避免污染 main 历史。

### 12.18 新功能：动态头像提醒（12-10）

用户要求：搜到「动态头像」「兑换动态头像」就提醒，像兑换码一样抓到单独推。
**最终确认的方案**：两词都搜（"动态头像"/"兑换动态头像"），**不做广告过滤**——用户本意是
"社区/官方发帖只要含『动态头像』就提醒"，标题带礼包/上新的官方活动帖也算有效提醒；
推送方式 C（单独即时推一条 + 同时并入日报汇总，接受重复）；
只限原神/星铁/绝区零三款游戏（未定/崩3/星布谷地忽略）；按 post_id 去重。

**实现**：
- 新模块 `src/mihoyo_avatars.py`：复用 mihoyo_codes 的搜索接口/游戏映射，
  `collect_alerts` 搜两词、14 天新鲜度闸门、三游戏过滤、跨词去重（无广告过滤）。
  特征案例（用户给的 5 篇帖）："动态头像，记得换"/"赢得动态头像！"/"动态头像等你拿~"/
  "动态头像别忘了拿！！"/标题无词但正文有"挽昼主题动态头像"（全文搜索可覆盖）。
  实测加变体词（头像挂件/头像奖励/头像兑换）会引噪声，故只用两个原词。
- `watch_mihoyo.py`：`render(..., avatar_alerts=)` 在游戏大类里加「动态头像」小类；
  seen 加 `avatars`（post_id→日期），load/prune/mark 全兼容；main 抓取→去重→
  主体消息（日报/新提醒）并入头像 + 额外单独推一条「米游社动态头像提醒」；
  头像不受槽位/静默限制（像码），夜间抓到也立即推。
- 测试：`test_mihoyo_avatars.py`（4 个：三游戏/广告过滤/新鲜度/跨词去重）+
  MainTests 3 个（单独推+并入日报/去重/夜间即推）。共 124 全过。
- 端到端 dry-run 实测：抓到 2 条绝区零挽昼动态头像帖，日报含「动态头像（2）」
  分组，单独提醒也会推送。

**注意**：`--codes-only` 模式当前仍会抓头像（头像抓取在 codes_only 分支之后）；
若日后要严格"只搜码"，需在此分支跳过头像抓取。

### 12.19 推送重构：两个独立通道（12-10）

用户澄清本意：**码和头像合并一条即时发（Actions 派发稀疏，不能分两次）；资讯走槽位
落槽；只有头像时也只发一条动态头像提醒（不要空壳「新提醒」+ 头像两条重复）**。
12.18 的"方式 C（头像单独推+并入日报）"和"资讯码头像揉进一条"都不对，重构：

- **即时通道** `push_instant = bool(new_hits) or bool(new_avatars)`：码头像合并一条，
  不受槽位/静默。标题三种：都有→「新提醒(N码/M头像)」、只有码→「新兑换码(N)」、
  只有头像→「动态头像提醒(M)」。
- **日报通道** `push_digest`：资讯独立走早/午/晚报（夜间静默、每槽每天一次、晚报兜底），
  `render(shown, [], today)` 不再重复码头像。
- 两条各自推送、各自登记状态（即时成功登记 codes+avatars，日报成功登记 posts+占槽），
  任一推送失败返回 1 且该通道不登记（下轮重试）。
- 同步修正 `test_push_failure_keeps_state`（推送失败要返回 1）。
- 测试改为：`test_avatar_only_sends_single_avatar_message`（只有头像一条）、
  `test_avatar_and_code_merge_one_instant_news_to_digest`（合并即时+资讯日报不重复）、
  夜间等待醒来后推两条。共 133 全过。

### 12.20 晚报兜底汇总当天码头像（12-10）

用户澄清：要的是原「方式 C」的兜底语义——当天即时推过的码头像，晚报再汇总一次，
避免即时消息没留意看。但**只在晚报带**（早/午报不重复）。

**实现**（不做三态，二态+当天清单即可）：
- seen 加 `recap`：`{日期: {codes: {code: {game,region,title,url}}, avatars: {pid: {...}}}}`，
  只保留当天。即时推送成功后 `record_recap` 记入（本轮推送的码头像详情）。
- `recap_for_render(recap, today)` 转成 render 可直接用的 (code_hits, avatar_alerts)。
- 晚报构造日报时：取当天 recap **+ 本轮即将推的 new_hits/new_avatars**（时序上本轮
  登记在推送之后，故需预判补上），通过 `render(shown, extra_codes, today, extra_avatars)`
  并进日报的游戏大类小类；标题加「N 条今日提醒」。早/午报 extra 为空，行为不变。
- 三态没必要：推送失败已有「不登记、下轮重推」；「推送成功但没看到」三态也解决不了，
  晚报汇总才是兜底。

测试：`StateTests` 2 个（record_recap 只留当天/不覆盖，recap_for_render 形状）+
MainTests 1 个（午报即时推→晚报无新码头像仍汇总出当天码头像，标题带「今日提醒」）。
共 136 全过。

### 12.21 隐藏码子串误报 + 兑换码按区域分组（12-13）

用户收到 12-12 日报：4.8 前瞻帖（80203144）只推了 4 个码且全「区域未标注」
（PNELT/SBYFTB/SLDDQTSZESF/BBHXT），全是假码。

**根因**：`extract_hidden_ascii`（老版本纯字母隐藏码规则）从完整码里切子串——
`BBHXT` ⊂ `4A5DU8BBHXT3`。这 4 个子串被当成新码推给用户；6 个真码因更早登记过
没再推。**修复**（`find_codes`）：只对隐藏码路径做子串抑制——若候选是已识别码的子串
则丢弃。不能全局抑制，否则误杀真码（XBGD1204 ⊂ XBGD1204CC 都是星布谷地真码）。

**区域分组**：`render` 里兑换码从「兑换码（N）」改为按区域分小类：
「兑换码 · 国服（N）」/「兑换码 · 国际服（N）」/「兑换码 · 区域未标注（N）」，
不同区域不混在一起；码行不再重复 `· 区域` 后缀。

测试：`test_hidden_substrings_of_full_codes_dropped`（4 垃圾码消失+真码保留+
星布谷地短码不误杀）、渲染断言改按区域标题。共 137 全过。
实测 80203144：4 垃圾码清零、6 真码带正确区域（国服3/国际服3）。

### 12.22 官方活动提醒（呜呜伯 uid=288909601）（12-13）

用户要求：单独盯星铁官方账号「呜呜是个呜呜伯」（uid=288909601，
认证「官方认证：星穹铁道小呜呜」）的活动帖，作为日报「官方活动」资讯提醒。
该博主标题规律：活动期「【有奖活动】XXX」/「XXX活动开启！」，
结束后改成「【已开奖】XXX」（同一帖 post_id 不变，故按 ID 去重即可）。

**实现**：
- 新模块 `src/mihoyo_events.py`：搜「【有奖活动】」「呜呜 有奖活动」两词，
  搜索结果自带 uid 字段 → 按 uid 过滤、标题含「已开奖/已发放/已结束/活动已过期」
  过滤、14 天新鲜度、跨词去重。返回与资讯 item 同构（type=官方活动, type_id=4），
  失败带 risk 风控观测（与 avatars 一致）。
- `watch_mihoyo.py`：import + `TYPE_ORDER` 加「官方活动」；main 抓取段并入 items
  （codes_only 模式跳过），失败计入 failures/total；耗时日志加「活动搜索」。
  天然复用资讯通道：seen.posts 去重、槽位、pick_display、晚报兜底。
- **并入日报、不单独即时推**（用户确认判断）；已开奖过滤（活动结束不提醒）。
- 测试：test_mihoyo_events.py 4 个（uid/已开奖/新鲜度/跨词去重）+ MainTests 1 个
  （官方活动进日报「官方活动」小类、已登记不重复）。workflow 测试列表加 events。
  共 147 全过。
- 端到端 dry-run：活动搜索 1.1s；实测抓到 80202223（12-12 显影遇见你活动），
  因已在 seen 登记过未重复推；渲染样式「#### 官方活动（1）」正确。

**说明**：用户最初想给动态头像提醒加「参与方式」摘要，但实测 8 篇特征帖
（63683360/70386634/79767277/77319673/75046501/77174135/74931293/80202223）
参与方式写法不统一，且 75046501/77174135 正文是纯图片（content 仅 JSON imgs），
无法可靠提取；用户最终放弃摘要，改为盯官方活动账号。

### 12.23 兑换码区域两处修正：usage→usa 误判 + 首次出现定死（12-13）

用户看模拟日报时发现「✈️ 绝区零（4）」里唯一一枚码落在「兑换码 · 区域未标注」，
追问是不是没抓到区域。查真实帖子后确认是**逻辑缺口**，不是绝区零特例。

**根因一（真 bug）：`usa` 是英文单词子串。**
`REGION_RULES` 的国际服词表里有裸写 `usa` / `asia` / `euro`，
`_nearest_region` 用 `text.rfind(word, start, pos)` 裸子串匹配，
于是「使用方法 usage …」里的 `usa` 命中，把附近的码判成国际服。已复现：

```
'usage: GENSHIN9AB8CD7E'  ->  region=国际服    ← 错
```

修法：中文词继续子串匹配（不会误命中），英文区域标识抽成
`REGION_ASCII_RE = (?<![A-Za-z])(?:asia|usa|euro|eu|na|cht|os_)(?![A-Za-z])`，
带词边界 + `re.I`，在 `_nearest_region` 里与中文词一起比「距码最近」。
顺带把 `global` / `international` / `港澳台` 补进中文词表（原来只有 `global server` 这种
引导行能识别，正文里写 Global 反而漏）。

**根因二：同一条码在多篇帖子出现，按「首次出现」定死区域。**
实例 `WANZHOU1202`：米游姬官方前瞻帖 79682381 正文只有标题 + 码本身，
一个「国服」字都没有 → region=None 登记进 seen；后到的汇总帖 79684200 写
「国服：WANZHOU1202」，但码已在 seen，直接 `continue` 跳过，空区域永远补不上。

修法两层：
1. `collect_codes` 内把 `seen_code` 换成 `by_code` 字典，同码再遇时
   **有标注覆盖无标注**（同标注不覆盖，保留先到的标题/URL）。单轮内即可补全。
2. 新增 `watch_mihoyo.fill_missing_regions(seen, code_hits)`：跑在
   `select_new_codes` 之后，把**历史状态**里 region 为空的码就地补全，
   只补空值、不覆盖已有标注、不新增码。实测 dry-run 一轮补了 7 条
   （EB6BZW2FK4YV/HANVT5WDAL86/PTPL1204COZY/PTPL1204MUFFIN/XBGD1204/XBGD1204CC/XBGD4399ICON）。

**验证**：
- 真实网络 `collect_codes(keywords=["绝区零 前瞻兑换码"], fresh_hours=60天)`
  → `WANZHOU1202 region=国服`（URL 仍保留先到的 79682381）。
- `usage` 不再误判；`Asia server` / `EU server` / `NA server` 仍判国际服。
- 新增 4 个测试（test_mihoyo_codes 2 个：词边界、后到帖补区域；
  test_watch_mihoyo 1 个：fill_missing_regions 只补空不覆盖；另 1 个词边界回归）。共 151 全过。

**遗留（本次未动）**：
- 全文接口 `getPostFull` 对部分帖子返回 `retcode=-1 请升级版本查看`（如 80182135），
  只能回退到截断正文；密集请求会触发 `retcode=1034` 限流，需间隔几秒。
- 星布谷地仍有 12 枚码「区域未标注」，来自汇总帖 79976315 的
  「具体兑换码（可直接复制）：」逐行裸列段——该帖没有分区域引导行，
  码本身也无国服/国际服差异，属**真实未标注**，不是 bug。

### 12.24 官方前瞻帖「标题+次行裸码」判国服（12-13，用户提供特征帖）

12.23 修完后绝区零仍会显示「区域未标注」。用户直接给了四篇帖子让看特征：

| post | 标题 | 次行 | 全文区域字样 |
|---|---|---|---|
| 79682381 | 绝区零3.4前瞻兑换码_(米游姬-撒花) | WANZHOU1202 | 无 |
| 79681345 | 兑换码 | WANZHOU1202 | 无 |
| 78821372 | 绝区零3.3前锋兑换码_(米游姬-撒花) | PHOENIX1021 | 无 |
| 79684200 | 为你送上【绝区零3.4】前瞻兑换码~ | 国服：WANZHOU1202 | 国服 |

**特征**：官方/米游姬前瞻帖的形态是「标题即引导 + 次行一个裸码」，
正文只讲卡池/皮肤/活动，**从不写区域**。而同一枚码在汇总帖里明确写作
「国服：」（WANZHOU1202←79684200、PHOENIX1021←78805262「国服兑换码：」）。
即：**官方前瞻帖的裸码就是国服码**，国际服码必然带标注或走 PTPL/JRNY2SKY 这类前缀。

**实现**：新增 `extract_intro_codes(text)`，进 `find_codes` 合并链
（位置在 `extract_heading_codes` 之后、`extract_listing_codes` 之前）：
- 引导行含「兑换码」、长度 ≤25、**不以冒号结尾**（标题常带 `_(米游姬-撒花)` 后缀，
  故用包含判断而非结尾判断）
- 紧邻**次行**必须是 6–32 位 `[A-Za-z0-9]`、含字母、非 STOPWORDS、非 32 位 hash
- 判 `国服`（score=5，与 listing 同档，低于「标注区域」的 6）；
  引导行自带「国际服/Global」时判国际服
- 只看紧邻第一行，更远的行（卡池/版本号）不猜

**关键的一处收紧（踩过）**：第一版用「行含兑换码」作引导条件，结果
星布谷地 79976315 的「具体兑换码（可直接复制）：」也命中，把
XBGD1204/XBGD666 硬判成国服——那帖实际无区域信息。加「不以冒号结尾」后解决：
列表引导行交给 `extract_listing_codes`（它保持 None），标题行才走新规则。

**同帖内 region 补全**：`extract()` 会先按位置给出 region=None，后到的结构化规则
更可信。`find_codes` 合并时若同码已在列表中且 region 为 None、新规则给了区域，
则**就地替换**（`CodeHit(h.code, hit.region, h.score, h.reasons)`），只补空不推翻。

**验证**：
- 真实网络四篇：79682381/79681345/79684200 → WANZHOU1202=国服；
  78821372 → PHOENIX1021=国服（此前均为 None）。
- 回归：星布谷地汇总帖仍 None；原神 80031893 标题引导仍正确区分国服/国际服；
  「国服兑换码：/国际服兑换码：」标注帖不受影响；`usage` 仍不误判。
- 测试 151→**154 全过**（新增 3 个：标题引导判国服、列表引导行不硬套、纯数字/hash 拒绝）。

**附带修复（同一轮排查发现，非本次改动引入）**：
真实抓取渲染时看到一条假码 `单行直接复`（原神 80031893）。用 3f78d3a 的旧代码
复现确认**改动前就存在**，只在「搜索正文截断 + 补取全文失败」时出现：
正文「国服中文兑换码与国际服英文兑换码都已经整理在下方，单行直接复…」里的第二个
「兑换码」被 `CN_LIST_RE` 当成引导词，切出「单行直接复」（7 字，过 CN_TOKEN_RE）。
修法：`extract_cn_list` 加两条句中断言——
1. 引导词前两字含「中文/英文/以下/下方/上述」→ 描述性组合，跳过；
2. 引导词后紧跟「与/和/及/跟/或」→ 是连词不是引导，跳过（真引导词后面直接是码）。
回归确认「前瞻直播兑换码：…」「兑换码 永远不会抛弃你 …」「国服兑换码（中文）：…」
全部仍能抓到，说明文字类（「请在游戏内」「有效期至」）仍被挡。测试 154→155。

### 12.25 派发中断告警（方案 C，可开关）（12-13）

**背景**：用户问「今天一天都没资讯」。排查结论是**程序没错**——真实抓取 9 个源，
最新一条停在 12-12 15:00，12-13 全天 `posts` 登记 0 条，10:21 那轮 `news_got=91 /
news_new=0`，确实没有新帖。但同时暴露另一个问题：**12-13 全天只被 GitHub 派发 1 次**
（`12-13T02:17Z` = 北京 10:17），三个槽位一个都没占上。内容真空叠上派发稀疏，
用户完全无从判断「是没内容，还是监控挂了」。

**方案取舍**（当时给了 A/B/C 三选项）：
- A 加频：`*/15` 或双 job，治派发稀疏但不治「用户不知道挂没挂」，且 Actions 额度翻倍。
- B 心跳：每天固定一条「我还在跑」，天天打扰。
- **C 派发中断告警**（用户选）：只在真超时的时候说话。选它是因它**零噪音**——
  正常日一条都不发。

**用户追加要求**：「但这个功能作为可选可关闭的开关可以不？」→ **默认开 + 可关**。

**实现**（`src/watch_mihoyo.py`）：

```python
GAP_ALERT_ENV = "WATCH_GAP_ALERT"
GAP_ALERT_HOURS = 20.0      # 距上一轮超过该小时数视为派发中断
GAP_ALERT_COOLDOWN_H = 6.0  # 同一中断最多每 6h 提醒一次

def gap_alert_enabled(env=None):
    """WATCH_GAP_ALERT=0/false/off/no 关闭，其余（含未设）开启。"""
    raw = (env if env is not None else os.environ.get(GAP_ALERT_ENV, ""))
    return str(raw).strip().lower() not in ("0", "false", "off", "no")
```

- `check_dispatch_gap(seen, gap_min, today)`：纯判定，返回告警行（空 = 不发）。
  **不写状态**，由 `mark_gap_alert` 在推送成功后才登记——否则推送失败也会压掉冷却窗口。
- `maybe_alert_gap(...)`：独立通道，**不占槽、不参与去重、不走日报渲染**。
  夜间静默时只记 `seen["gap_pending"]=True`（半夜不打扰），由下一次白天运行补发。
- `mark_gap_alert(seen, gap_min)`：登记 `seen["gap_alert"] = {"at", "gap_min"}`。

**接在 `_run()` 的哪个位置（关键）**：`gap_min` 算完之后、`first_run/force_seed` 判定里，
且**必须在「无新增内容」提前返回之前**。今天 `news_new=0` 的场景恰恰是最需要告警的时候，
如果放在提前返回之后，内容真空的日子永远等不到告警——功能等于白做。

**阈值为什么是 24h 而不是 20h（改过一次，踩过）**：第一版定 20h，理由是
「24h 内至少应有一次派发，留 4h 余量」。**这个理由是错的**——它默认了派发是连续的，
而实际 cron **整夜不派发**。从 `state/seen_news.json` 实测历史 gap：

| 跨夜空窗 | 时长 |
|---|---|
| 12-10 16:02 → 12-10 17:31 之后 | 11.3h |
| 12-10 17:31 → 12-11 10:55 | **17.4h**（最大） |
| 12-11 → 12-12 03:25 | 16.5h |
| 12-12 03:25 → 12-12 18:23 | 15.0h |
| 12-12 18:23 → 12-13 10:21 | 16.0h |

即**正常夜间空窗本来就有 11–17.4h**。20h 阈值只剩 2.6h 余量，派发稍漂就日日误报，
正好毁掉选 C 的唯一理由（零噪音）。实测验证：若保持 20h，12-14 就算完全正常、
早上 07:00 跑也已 20.6h → 必然报警。

改 24h 后余量 6.6h，**8 条历史 gap 逐条回归零误报**。冷却 6h 是因为 cron 一天 48 点，
积压后可能连跑几轮，不冷却会连环刷屏。附了守护测试
`test_gap_alert_threshold_covers_observed_night_gap`：断言
`GAP_ALERT_HOURS > 实测最大空窗(17.4h) + 3`，防止日后被改回危险值。

**为什么默认开而不是默认关**：告警只在真超时时触发，正常日零打扰；
默认关等于「装了不用」，用户还得记得去开。显式设 0 才静默，符合「可选可关」。

**关闭方式**：仓库 Settings → Variables 加 `WATCH_GAP_ALERT=0`。

> ⚠️ 原文此处写「yml 不读也该生效」是**错的**，已在 §12.26 修正：
> 仓库 Variables **不会**自动变成环境变量，必须在 workflow 的 `env`
> 里显式写 `WATCH_GAP_ALERT: ${{ vars.WATCH_GAP_ALERT }}`。现在已补上，
> 并加了契约测试 `test_feature_switches_are_wired_to_vars` 锁住这条链路。

**验证**（本地构造 seen + 时间戳）：
- `gap=2h` → `[]`；`gap=17.4h`（实测最大夜间空窗）→ `[]`；`gap=23h` → `[]`
- `gap=25h` → 完整正文：「上一轮运行是 **2026-12-12 18:23**，距本轮已 **25h00m**（阈值 24h）」
- 冷却：2h 内再判 → `[]`；7h 后 → 告警
- `gap_pending=True` + `gap=60` → 9 行（夜间挂起后白天正确补发）
- 开关：`""`/`"1"`/`"true"`/`"yes"`/`"on"` → True；`"0"`/`"false"`/`"OFF"`/`"no"`/`" 0 "` → False
- 历史 8 条 gap 逐条回放 → **0 误报**

**退出码**：`gap_failed`（推送失败）计入退出码（三处出口），让 Actions 变红可见，
但**不阻断**本轮日报——告警失败不该影响主流程。

**测试** 155→**161 全过**（新增 6 个：开关五值、阈值边界、实测夜间空窗守护、
冷却窗口、pending 兜底、mark 记录）。

**关于 12-13 当天**：远端 `gap_min=958.7`（≈16h），24h 阈值下不触发——正确，
16h 就是普通的一夜。但如果 12-14 拖到 **10:30 之后**才跑（gap 24.1h），会告警：
从 12-13 10:21 起确实超过一天没人跑过，那是真中断，该报。

### 12.26 动态头像做成可开关 + 修掉开关链路断裂（12-13）

**起因**：用户提出「动态头像能作为独立功能吗？可以独立启用的，因为我这个是开源项目，
我之前一直构思的功能想到有人并不需要」。先做审查再动手。

**审查结论：解耦底子比预期好**，`mihoyo_avatars.py` 反向依赖主脚本 0 处
（只借用 `mihoyo_codes` 的接口常量），`render(avatar_alerts=None)` 有默认值。
实测强制 `collect_alerts` 返回 `([],0,0)`，主流程退出码 0、日报正常、码正常推
→ **「关闭」这条路天然是通的**，不需要动渲染主逻辑。

**按用户决策落地**：只做动态头像（不铺开到四个功能）、默认开（升级无感知）、
顺便修 P0-1 链路。

**改动**：

1. 新增统一开关函数，与告警共用同一套语义（`0/false/off/no` 关闭）：

```python
AVATARS_ENV = "WATCH_AVATARS"

def feature_enabled(name, env=None):
    raw = env if env is not None else os.environ.get(name, "")
    return str(raw).strip().lower() not in ("0", "false", "off", "no")

def gap_alert_enabled(env=None):
    return feature_enabled(GAP_ALERT_ENV, env)   # 复用，避免两套语义漂移
```

2. 抓取入口跳过（关键：**不是藏起推送，而是根本不发请求**）：

```python
if not avatars_on or codes_only:
    avatar_alerts, avatar_failures, avatar_total = [], 0, 0
    if not avatars_on:
        log("[开关] WATCH_AVATARS 已关闭，跳过动态头像抓取")
else:
    avatar_alerts, ... = mihoyo_avatars.collect_alerts(risk=risk)
```

3. 晚报 recap 兜底也挡掉：关闭前当天的 `recap[today].avatars` 可能仍有残留，
   不能借晚报再漏出来 → `if not avatars_on: recap_avatars = []`。

**同时修掉两个既有问题**：

- **P0：`WATCH_GAP_ALERT` 开关根本关不掉**（12-25 引入的疏漏）。
  文档写「仓库 Variables 设 `WATCH_GAP_ALERT=0`」，但**仓库 Variables 不会自动
  变成环境变量**，必须在 workflow 里显式写 `${{ vars.X }}`。实际 yml 的 `env:`
  块只传了 `TZ` → 用户照文档设置也无效，且是**静默失效**（最难排查那类）。
  修法：watch step 的 `env` 补两行，未设置时表达式求值为空串，脚本按默认开处理。

```yaml
WATCH_AVATARS: ${{ vars.WATCH_AVATARS }}
WATCH_GAP_ALERT: ${{ vars.WATCH_GAP_ALERT }}
```

- **`--codes-only` 名不副实**（§12.18 就记过，一直没修）。实测确认它跳过资讯和活动、
  **却照样抓头像**。加 `or codes_only` 一并修掉，让 flag 符合字面意思。

**验证**（真实网络，同一环境下对比）：

| | 头像搜索耗时 | 头像候选 | 资讯/码 |
|---|---|---|---|
| `WATCH_AVATARS=1`（默认） | 1.1s | 1 | 91 / 36 |
| `WATCH_AVATARS=0` | **0.0s** | **0** | 91 / 36（不变） |

关闭时日志出现 `[开关] WATCH_AVATARS 已关闭，跳过动态头像抓取`，
且**省掉 2 个搜索请求**（单轮总请求 24 → 22），少一份 1034 风控暴露面。

**测试** 161→**170 全过**（新增 9 个）：
- `test_feature_enabled_defaults_on`（五值开 / 五值关）
- `test_gap_alert_and_feature_share_semantics`（两开关语义必须一致，防漂移）
- `AvatarSwitchTests` 5 个：关闭时 `collect_alerts` 抛异常即为失败（证明真没调用）、
  关闭不写 `seen.avatars`、开启仍正常、关闭屏蔽 recap 头像、`--codes-only` 不抓头像
- `test_feature_switches_are_wired_to_vars`（**锁住 P0-1**：yml 必须显式引用 vars）
- `test_secrets_and_vars_are_not_confused`（开关别放错到 secrets 页面）

**未做（用户明确只要头像）**：官方活动/资讯/兑换码暂未加开关。若日后要加，
照 `feature_enabled("WATCH_XXX")` 复制即可，机制已就位。

### 12.27 WATCH_GAMES 游戏开关 + 兑换码改为按游戏搜（12-14）

**起因**：用户说「有些人可能只关注一个游戏，那就按总功能开关来」。审查时先测了
一个前置问题——搜索接口能不能按游戏过滤，结果牵出一个**现存漏抓 bug**。

**关键实测（先验证再动手）**：

1. **`gids` 参数有效，但只接受单值**。`gids=2` 精确返回原神；`gids=2,6`、
   `gids=2&gids=6` 都只返回 gid=2 的结果。→ 必须**每个游戏分别搜**，无法合并。
2. **混合搜索会挤掉冷门游戏**。「兑换码」top10 的 gid 分布是
   `[2,6,2,2,2,10,2,10,10,2]` → **绝区零 0 条**。改成 `gids=8` 后
   `79682381 / 79681345 / 79684200` 才出现（正是用户 12-13 提供的那几篇前瞻帖）。
   即：之前那轮漏抓，一部分根因在这里，不只是 `getPostFull` 不稳。
3. **多打请求不触发 1034**。连发 33 个（3 游戏 × 11 词）零失败、19 秒；
   再发 44 个（4 游戏）同样零失败。
4. **`game_id` 可靠**：搜索结果里每篇帖都带准确 game_id，排除旁路噪声容易。
5. 历史 32 个「未识别」码是**旧逻辑落盘**的（URL 显示 `/ys/` 是因为 `GAME_PATH`
   对 gid=10 回退），当前一轮实测 0 个未识别。故按游戏过滤不会误伤。

**改动**：

- `watch_mihoyo.parse_games(raw)` → 关注游戏名元组。接受中文名/别名/英文缩写，
  中英文逗号、顿号、空格都能分隔；顺序固定按 `GAMES` 表；**未设 = 全部三款**；
  认不出的条目忽略并告警，**全部认不出则回退全部**（不让笔误导致静默）。
- `watch_mihoyo.game_ids(games)` → gid 列表，资讯采集和兑换码搜索共用。
- `collect(..., games=)`：未关注的 gid 连请求都不发。
- `mihoyo_codes.collect_codes(..., gids=)`：搜索单元从「关键词」变成「(gid, 关键词)」。
  `gids=None` 退化为旧行为（测试与手动调用兼容）。另加 `post.game_id != want_gid`
  二次挡板——接口偶尔串味。
- `mihoyo_avatars.collect_alerts(..., games=)`：与 `ALLOWED_GAMES` 取交集
  （接口无法按游戏过滤，只能结果过滤）。
- 官方活动：未关注星铁直接跳过（该博主只发星铁帖，省 2 个请求）。
- 签到**不联动**（用户明确要求）：签到按账号已绑角色走，与「关注什么」无关。

**实测对比**（真实网络）：

| 配置 | 资讯请求 | 码请求 | 码候选 | 头像 | 活动 | 总耗时 |
|---|---|---|---|---|---|---|
| 三款全看 | 9 | 44 | 31 | 1 | 1.3s | ~16s |
| 只原神 | 3 | 11 | 7 | 0 | 跳过 | ~10s |
| 只绝区零 | 3 | 11 | 1 | 1 | 跳过 | **9.1s** |

新旧搜索策略对比：按游戏 **31 码** vs 混合 26 码，**多抓 5 个、0 个丢失**。

**附带修掉一个旧假码**：按游戏搜后多出 `欢迎补充`（星布谷地 79894126）。
该帖正文结尾是「小红书专属头像公测后可兑换 / 欢迎补充」，`extract_listing_codes`
的逐行裸列规则把它当成 4 字中文码（`CN_TOKEN_RE` 正好 4–12 字）。
`CN_BLOCK` 补入 `欢迎/补充/留言/评论/下面/底下` 这组社区互动语后消失，
同帖 6 个真码（XBGD1204 等）全部保留。

**测试** 170→**183 全过**（新增 13 个）：
- `parse_games` 8 个：默认全三款、单款、四种分隔符、别名大小写、顺序去重、
  未知项忽略、全未知回退、`game_ids` 映射
- `collect` 只请求关注 gid（原神 → 只有 gid=2 的 3 次）
- `_run` 把 gids 传给 `collect_codes`（原神+绝区零 → `["2","8"]`）
- 未关注星铁时不调用 `collect_events`
- 头像白名单交集语义
- `ListingFalseCodeTests`：真实帖 79894126 正文，假码消失且真码不丢

**踩坑**：第一版 `test_avatar_skipped_when_no_watched_game_allowed` 用
`WATCH_GAMES=星布谷地` 想触发「跳过头像」，结果测试失败——因为星布谷地不在
`WATCHABLE_GAMES` 里，触发了「全部认不出回退全部」的保护，头像照抓。
这不是 bug 而是保护生效；改用白名单交集的直接断言。**测试失败先怀疑测试自己的前提**。
