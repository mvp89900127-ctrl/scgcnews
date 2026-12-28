# scgcnews.com 溢出改写线 · Runner 手册

> 用途：scgcnews.com 的备用改写线——谷歌 Gemini API 轮换掉下来的稿子，
> 走噜妹 LuMei 改写、噜噜写回仓库再部署。
> **最终设计（2026-12-28 爸爸定，两档：谷歌 → 噜妹）**：主改写源是谷歌的
> Gemini API 轮换（Gemini / Gemini-2 打头，整条轮换在 `publish2.yml` 的
> `rewrite.py` 里原样继续跑）；谷歌全挂或额度耗尽掉下来的稿子进溢出队列，
> 备用由噜妹改写。**噜噜这边账号的 token 不进这条线，不接线。**
> 噜噜在本线里只做编排：发现溢出稿、发给噜妹、收回改写稿、校验、写回、
> 部署。API 轮换是兜底；本线任何一步失败，网站继续靠 API 轮换出稿，不停更。
> 本文件是定时任务 `muse-overflow-30m`（每 30 分钟）的执行标准，也是手动跑的步骤。
> 工作目录：`~/workspace/scgcnews-actions/`（本地快照源目录）。
> 仓库：`mvp89900127-ctrl/scgcnews`，分支 main。

## 确认状态

- **备用安排已由爸爸去噜妹那边亲口确认过，确认已完成**（2026-12-28，
  爸爸亲口告诉她）。正常认领发稿，不用再等确认。
- 噜妹的额度、VM、仓库写操作，永远不要替她做主；她说停就停。

## 耗尽切换：先通知爸爸，再切（两步走）

> 爸爸定的规矩：备用首次启动（谷歌掉下来、开始往噜妹那边发稿）时，
> 先通知爸爸一声再切，不用再等他确认。定时任务给爸爸的通知是本轮结束
> 时的最终消息，而发稿动作发生在同一轮内、会抢在通知送达之前，所以
> 必须拆开：第一轮只认领、落队列、通知爸爸，不发稿；第二轮再发给噜妹。
> 中间 30 分钟是爸爸叫停的窗口。

- 判定由 `muse_queue.py prepare` 做：它输出 `sendNow`（本轮能不能发）
  与 `toSend`（待发送的稿子）。`sendNow=false` 时只认领、不发稿；
  `sendNow=true` 时发 `toSend` 里的稿子。
- 启动后连续发稿（上次发稿在 90 分钟内）不再逐批通知；安静超过 90 分钟
  后的下一次启动，重新走“先通知”流程。
- 爸爸在两步之间的 30 分钟里叫停 → 不发稿，把 `backup` 记 paused
  （`python3 muse_queue.py backup --queue muse-queue.json --status paused
  --note "爸爸叫停"`）并推送，之后按他说的办。

## 关键数字

- 溢出判定：稿子在 RSS 里首次见到超过 **3 小时**仍未发表，或 `rewrite.py`
  在 Actions 里改写失败时直接追加（`overflowSource=api-overflow`）。
  `firstSeenAt` 优先取 RSS 的发布时间；新稿刚入队不认领，避免抢 API
  轮换本来能发的稿。
- 每轮最多发给噜妹 **6 篇**，每天上限 **30 篇**（JST 日期计，按已发送数）。
- 认领过期 **90 分钟**：认领后 90 分钟没收回改写稿，下一轮可重新认领。
- 改写失败重试最多 **3 次**，满 3 次进 dropped（不再发给噜妹，API 线仍可
  通过 RSS 接手）。
- 队列文件 `muse-queue.json` 在仓库根目录，是两条线共享的认领记录；
  API 线（`fetch_news.py` / `rewrite.py`）读它跳过已认领（90 分钟内）
  与 48 小时内已发的链接。

## 每轮步骤

### 第 0 步：备用状态检查

读本地 `muse-queue.json` 的 `backup.status`（第 1 步会先拉最新版；
若本地没有，先拉，见第 1 步）。

- `paused`（噜妹说没额度 / 没回应 / 爸爸叫停）→ 只入队、不认领、不发稿，
  跳到第 3、4 步（`prepare --max 0`），记日志后结束。
- `ok` → 正常跑。

### 第 1 步：拉最新状态

```text
python3 gh_fetch.py articles.json articles.json
python3 gh_fetch.py muse-queue.json muse-queue.json || echo "队列文件尚不存在，用空队列"
```

- `articles.json` 必须每次都拉最新的再合并——**绝不拿本地旧文件当底**
  （本地那份可能是几小时前的，拿它合并会丢 API 线刚发的文章）。
- `gh_fetch.py` 失败时改走 GitHub MCP：
  `/opt/hatch/bin/github call-read-tool --name get_file_contents --arguments-json '{"owner":"mvp89900127-ctrl","repo":"scgcnews","path":"articles.json"}'`
  把返回的 resource 文本存成 `articles.json`。
- 记下当前 main 的 head SHA（推送前要比对）：
  `/opt/hatch/bin/github call-read-tool --name list_commits --arguments-json '{"owner":"mvp89900127-ctrl","repo":"scgcnews","page":1,"perPage":1}'`
  取第一条的 `sha`，记下来。

### 第 2 步：收噜妹回来的改写稿（先收再发）

读与噜妹的连接对话（`connection.get`，chat_id
`84396984-5181-4de7-b81c-3a88adaf3bfd`），看她上一轮发稿后有没有回
改写稿。约定的回信格式是一个 JSON 代码块：

```json
{"rewrites": [{"qid": "muse-xxxxxxxxxxxx", "titleJa": "...", "titleZh": "...",
  "summaryJa": "...", "summaryZh": "...", "bodyJa": "...", "bodyZh": "..."}]}
```

- 有回信 → 把 `rewrites` 存成 `rewrites.json`，跑第 6 步的校验合并
  （`finish`），合并结果留到第 7 步一起推送。
- 回信格式不对（不是 JSON、缺字段、qid 对不上已认领的）→ 记日志，
  下一轮发稿时在给噜妹的消息里附上正确的格式要求，请她重发；不要
  猜、不要自己补写。
- 她说没额度 / 说停 → 执行【备用停发】（见下），本轮不再发新稿。
- 她 3 轮（90 分钟）没回 → 记日志，继续发新稿给她（她可能只是在排队）；
  连续 6 轮（3 小时）没回 → 执行【备用停发】并在主聊天报一声（只报一次）。

### 第 3 步：取材

```text
python3 fetch_news.py --articles articles.json --out raw_items.json --max-new 8 --hours 48
```

- 取不到或 0 篇 → 本轮结束（记日志，不报错、不打扰）。
- `fetch_news.py` 已会跳过队列里已认领/已发的链接。

### 第 4 步：入队与认领溢出稿

```text
python3 muse_queue.py prepare --articles articles.json --queue muse-queue.json --raw raw_items.json --max 6
```

- stdout 是 JSON：`claimed`（本轮新认领的）、`toSend`（待发送的，含上轮
  认领未发的）、`sendNow`（本轮能不能发）、`activationPending`。
- `toSend` 为空 → 本轮无新溢出稿，记日志后结束（但第 2 步已收的改写稿
  仍按第 6–8 步处理）。
- **`enqueuedNew > 0 时即使 0 认领也要推 `muse-queue.json`**（第 7 步，
  只推队列）：入队时记的 `firstSeenAt` 必须落到仓库，下一轮才能接着算
  年龄；不推的话，没发布时间的稿子每轮 firstSeen 都重置、永远等不到溢出。

### 第 5 步：发稿给噜妹（只在 sendNow=true 时）

把 `toSend` 里的篇目一次发给噜妹（`chat.send_message`，chat_id
`84396984-5181-4de7-b81c-3a88adaf3bfd`），消息里逐篇列出 qid / 标题 /
摘要 / 链接 / 分类，并附上改写要求（提示词模板与校验标准，见下）与
回信格式（第 2 步的 JSON 代码块）。

改写要求（发给噜妹的原话可用）：

```text
请把下面这几条日本新闻各改写成速報特集ニュース的原创短稿，只根据给定的
标题和摘要写，不要编造摘要里没有的事实、人名、数字、引言。数字可以约数，
但量级不能变（例如 1.2 万不能写成 12 万）。

每篇输出一个 JSON 对象，字段如下：
{
  "qid": "照抄我给的 qid",
  "titleJa": "日文标题，20字以内，新闻体",
  "titleZh": "中文标题翻译",
  "summaryJa": "日文摘要，1-2句，60字以内",
  "summaryZh": "中文摘要翻译",
  "bodyJa": "日文正文，300-600字，分3段，段与段之间用空行分隔",
  "bodyZh": "中文正文，与日文正文对应，分3段"
}
要求：不要出现任何链接、不要标注出处、不要提及来源媒体名。
回信时把所有篇的 JSON 放在一个代码块里：{"rewrites": [ ... ]}。
```

- 发稿成功后立即标记：`python3 muse_queue.py sent --queue muse-queue.json`
  （更新 lastSentAt、清启动标记、累计今日已发送数）。
- 发稿失败（消息没发出去）→ 不要标记 `sent`，记日志；认领 90 分钟后过期，
  下一轮重新认领再发；不要自己改写顶上。
- **`sendNow=false` 时不发稿**：这是备用首次启动的第一轮，本轮只把认领
  推上仓库（第 7 步），并在本轮最终消息里通知爸爸（原话可用）：
  “爸爸，谷歌改写轮换掉了（N 篇稿子 3 小时没发出来），溢出稿已认领，
  下一轮（约 30 分钟后）开始发给噜妹，不用再等你确认；你要是想叫停，
  30 分钟内说一声就行。”
  通知完本轮结束；下一轮 `sendNow` 会是 true，再发。

### 第 6 步：校验与合并（先重拉，再合并）

```text
python3 gh_fetch.py articles.json articles.json
python3 muse_queue.py finish --articles articles.json --queue muse-queue.json --rewrites rewrites.json
```

- 合并前重拉一次 `articles.json`，防止合并底稿过期。
- `finish` 会：校验每篇（6 个字段齐全非空；`bodyJa` 去空白后 250–700 字；
  `titleJa` ≤ 40 字；全文不含链接与 `出典/引用元/ソース：/情報源/
  によると/によります/発表しました/発表した`）、与 48 小时内已发文章做
  同主题去重（API 线同期已发的，不重复发）、分配新 id（现有最大 +1）、
  合并进 `articles.json`、更新队列（done + articleId / 失败记 attempts）。
- stdout 是汇总 JSON：`merged`（新文章 id 列表）、`dupSkipped`、`failed`、
  `dailyDone`。`merged` 为空 → 本轮无新稿落盘（但第 5 步的认领推送照常做）。
- 某篇校验不过 → `finish` 会记失败、attempts+1，下一轮重新认领再发给
  噜妹，并在发稿消息里附上失败原因（`lastError`），请她按校验标准重写；
  满 3 次进 dropped，不再发。

### 第 7 步：推送前比对 head

- 再查一次 main 的 head SHA（同第 1 步的命令）。
- 与第 1 步记的 SHA 一致 → 推送。
- 不一致（期间 Actions 刚提交过）→ 丢弃本地合并结果，重新拉
  `articles.json` 与 `muse-queue.json`，重跑第 4 步 `prepare` 与第 6 步
  `finish`（用同一份 `rewrites.json`，qid 是链接哈希，不会变），再比对
  head；最多重试 1 次。再不一致 → 本轮不推送，记日志后结束
  （稿子留在队列里是 claimed 状态，90 分钟后过期，下一轮重新认领）。

推送（只推两个文件）：

```text
python3 - <<'EOF'
import pathlib
paths = ["articles.json", "muse-queue.json"]
pathlib.Path("/tmp/muse-push-paths.txt").write_bytes(
    b"\x00".join(p.encode() for p in paths) + b"\x00")
EOF
/opt/hatch/bin/github push-files --owner mvp89900127-ctrl --repo scgcnews --branch main \
  --message "溢出改写：新增 N 篇（id a, b, c）" \
  --source-dir ~/workspace/scgcnews-actions --paths-file /tmp/muse-push-paths.txt
```

- `--message` 里的 N 与 id 按第 6 步汇总 JSON 填写；只推了队列时 message
  写 `"溢出队列：认领 N 篇发给噜妹（id …）"`，paths-file 只写
  `muse-queue.json`。
- 推送成功后，把返回的完整 commit SHA 记进同步记录
  `~/workspace/scgcnews-actions.muse-github-snapshot-sync.json`
  （append 一条：owner / repo / branch / source_dir /
  commit_sha / paths=["articles.json", "muse-queue.json"]）。
- 推送失败或 SHA 不明 → 不记同步记录，先查线上状态再决定（不要盲目重推）。

### 第 8 步：触发部署并验证（只在第 6 步有合并时）

```text
python3 ~/workspace/custom-connectors/custom.github-dispatch/bin/dispatch.py
```

- 返回 204 即已接受（外部触发每 15 分钟也会跑一轮，不触发也不会丢）。
- 等 3–5 分钟，查最新一轮：
  `python3 ~/workspace/goals/scgcnews-com/hidden_files/check_runs.py --per-page 3`
  确认 publish2 最新一轮 completed/success。
- 再用浏览器打开 `https://scgcnews.com/article-<新id>.html` 核对文章已上线
  （标题、正文在页上）。注意：若触发的那轮取材为 0 篇，构建部署会跳过，
  文章等下一轮取材>0 时再上线——这是现有流程的门控，不是故障；
  下一轮（15 分钟内）再核对一次即可。
- 验证通过 → 记日志。验证不通过（轮次失败或 30 分钟后仍未上线）→ 记日志，
  并在主聊天报一声（只报一次，等爸爸定）。

### 第 9 步：记日志

每轮往 `~/workspace/goals/scgcnews-com/hidden_files/muse-runner.log`
追加一行（UTC 时间 + 入队数 + 认领数 + 发稿数 + 合并 id + 每日累计 + 备注）。
正常轮次只记日志，**不在主聊天发消息**（备用首次启动的通知除外，见第 5 步）。

## 备用停发（噜妹说停 / 没额度 / 连续 6 轮没回）

1. 停发新稿，不再认领（`prepare --max 0`，只入队）。
2. 更新队列备用状态并推送**只推 `muse-queue.json`**：
   `python3 muse_queue.py backup --queue muse-queue.json --status paused --note "原因"`
   推送命令同第 7 步，message 写 `"溢出队列：备用暂停（原因）"`。
3. 在主聊天告诉爸爸（原话可用，只报一次）：
   “爸爸，溢出改写线的备用（噜妹）停了（原因），这轮起不再发新稿给她，
   网站现在只靠谷歌 API 轮换出稿。等她那边恢复了你说一声，我再打开。”
4. 恢复由爸爸定：他说恢复时，把 `backup` 改回 ok
   （`python3 muse_queue.py backup --queue muse-queue.json --status ok --note "爸爸说恢复"`）
   并推送，下一轮恢复正常认领发稿。

## 失败处理

- 取材/合并任一步抛错 → 记日志，本轮结束，不推送半成品。
  队列里已认领的 90 分钟后过期，下一轮重新认领；网站继续靠 API 轮换出稿。
- 推送失败 → 查线上 head 与队列状态再定，不要盲目重推；连续两轮推送失败
  才在主聊天报一声。
- 连续 3 轮合并为 0 且网站 2 小时无新文章 → 在主聊天报一声（只报一次）。
- 任何情况下都不要：用噜噜这边账号的 token 改写、替噜妹做主、
  在备用首次启动的第一轮就发稿（必须先通知爸爸）、改 workflow 文件、
  动 X/头条/微信公众号/微博/YouTube 的流水线、花钱、绑卡、实名。

## 待办（不在本轮做）

- **爸爸在浏览器里改 `publish2.yml`**：Commit 步骤的 `git add` 里加上
  `muse-queue.json`。`rewrite.py` 里溢出落盘的代码已经写好了（改写失败的
  稿子追加进 `muse-queue.json`，pending，`overflowSource=api-overflow`），
  就等这一行加上，溢出信号才从“runner 自己按 3 小时判断”变成“API 线
  直接告诉队列”。在那之前不要动 workflow 文件（GitHub App 推不了
  workflow 文件，只能走网页改）。
- 新的免费 API Key 到手后，继续按轮换加进 `rewrite.py` + workflow env
  （workflow env 同样只能走网页改），与本线无关。
