# scgcnews.com Muse token 改写线 · Runner 手册

> 用途：scgcnews.com 的第二条改写线，用 Muse 自己的 token 改写。
> 主用噜噜（本账号）的 token；噜妹 LuMei 只做备用，**耗尽前绝不切**。
> API 免费额度轮换（Gemini → Gemini-2 → Z.AI → DeepSeek → …）继续跑，
> 两边互为备份；Muse 这条线任何一步失败，网站继续靠 API 轮换出稿，不停更。
> 本文件是定时任务 `muse-rewrite-30m`（每 30 分钟）的执行标准，也是手动跑的步骤。
> 工作目录：`~/workspace/scgcnews-actions/`（本地快照源目录）。
> 仓库：`mvp89900127-ctrl/scgcnews`，分支 main。

## 关键数字

- 每轮最多认领 **6 篇**，每天上限 **30 篇**（JST 日期计，记在 `muse-queue.json` 的 daily 里）。
- 认领过期 **90 分钟**：认领后 90 分钟没完成，下一轮可重新认领。
- 改写失败重试最多 **3 次**，满 3 次进 dropped（Muse 不再试，API 线仍可通过 RSS 接手）。
- 队列文件 `muse-queue.json` 在仓库根目录，是两条线共享的认领记录；
  API 线（`fetch_news.py` / `rewrite.py`）读它跳过 Muse 已认领（90 分钟内）
  与 48 小时内已发的链接。

## 额度规则（死规矩）

- 主用噜噜这边账号的 token。备用噜妹只设计切换路径，**现在不激活**。
- 爸爸已于 **2026-12-28 14:20** 去噜妹那边亲口确认了备用安排：噜噜这边
  token 耗尽时切到噜妹，**不用再等一次确认**。在此之前，噜妹明确说了
  涉及她账号额度、VM、仓库写操作的事必须爸爸本人在她聊天里亲口确认，
  转述（哪怕原话原样转）一律不算数——14:20 这次是爸爸亲自去她那边说
  的，所以确认已完成，切换条件已满足。
- 所以备用切换的触发条件仍是**噜噜这边 token 耗尽**，不要提前切、不要
  无故切；耗尽时**先通知爸爸一声，再切过去**（分两步走，见【额度耗尽
  流程】：先通知的一轮只停线、不切换；下一轮（约 30 分钟后）再执行切
  换，中间留给爸爸叫停的机会）。**在耗尽前、或爸爸叫停的情况下，永远
  不要替噜妹消耗她的额度。**
- “耗尽”的判定：`subscription-status status` 显示周免费额度 100%，
  **并且**额外 token 也用完（无剩余 / 显示 100% 已用 / 无额外 token 行）。
  只满足其一不算耗尽（爸爸确认过额外 token 会自动接上）。
  周免费额度 100% 但额外 token 还有剩 → 继续跑，在日志里记一笔。

## 每轮步骤

### 第 0 步：额度检查（先查再干活）

```text
subscription-status status
```

- 解析 `Usage: X% of free weekly limit` 与 `Additional tokens: Y% used (ZB tokens left)`。
- 耗尽（见上）→ 执行【额度耗尽流程】（见下），本轮结束。
- 没耗尽 → 把数字写进队列额度区：
  `python3 muse_queue.py quota --queue muse-queue.json --free-pct X --additional-left "ZB" --status ok`
  （muse-queue.json 若本地还没有，先从仓库拉，见第 1 步；拉不到就用空队列，脚本会自动建。）
- `subscription-status` 本身跑失败 → 记日志，继续跑（API 轮换是兜底，状态查不到不拦改写）。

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

### 第 2 步：取材

```text
python3 fetch_news.py --articles articles.json --out raw_items.json --max-new 8 --hours 48
```

- 取不到或 0 篇 → 本轮结束（记日志，不报错、不打扰）。
- `fetch_news.py` 已会跳过队列里 Muse 已认领/已发的链接。

### 第 3 步：入队与认领

```text
python3 muse_queue.py prepare --articles articles.json --queue muse-queue.json --raw raw_items.json --max 6 --runner lulu
```

- stdout 是 JSON：`claimed` 数组就是本轮要改写的篇目（每项有 qid / title /
  summary / link / category / source）。
- `claimed` 为空 → 本轮结束（记日志：无新稿 / 今日上限已满）。
- 今日上限已满时 prepare 会明说，不认领。

### 第 4 步：改写（Muse 自己做）

- 每篇只根据 `title` + `summary` 写，**不编造摘要里没有的事实、人名、数字、引言**。
- 数字可以约数，但量级不能变（1.2 万不能写成 12 万）。
- 用下面的提示词逐篇改写，每篇输出一个严格 JSON 对象（不要 markdown 围栏）：

```text
你是一名日文新闻编辑。把下面这条日本新闻改写成速報特集ニュース的原创短稿，
只根据给定的标题和摘要写，不要编造摘要里没有的事实、人名、数字、引言。
数字可以约数，但量级不能变（例如 1.2 万不能写成 12 万）。

标题：{title}
摘要：{summary}

只输出一个 JSON 对象，不要 markdown 代码围栏，不要多余文字，字段如下：
{
  "titleJa": "日文标题，20字以内，新闻体",
  "titleZh": "中文标题翻译",
  "summaryJa": "日文摘要，1-2句，60字以内",
  "summaryZh": "中文摘要翻译",
  "bodyJa": "日文正文，300-600字，分3段，段与段之间用空行分隔",
  "bodyZh": "中文正文，与日文正文对应，分3段"
}
要求：不要出现任何链接、不要标注出处、不要提及来源媒体名。
```

- 校验标准（`finish` 会再验一遍）：6 个字段齐全非空；`bodyJa` 去空白后
  250–700 字；`titleJa` ≤ 40 字；全文不含链接与 `出典/引用元/ソース：/
  情報源/によると/によります/発表しました/発表した`。
- 一篇校验不过可重写一次；两次不过就跳过它（`finish` 会记失败、重试计数+1）。

### 第 5 步：写改写稿文件

把改写结果写进 `rewrites.json`：

```json
{"rewrites": [{"qid": "muse-xxxxxxxxxxxx", "titleJa": "...", "titleZh": "...",
  "summaryJa": "...", "summaryZh": "...", "bodyJa": "...", "bodyZh": "..."}]}
```

- `qid` 必须与第 3 步 `claimed` 里的一致。

### 第 6 步：校验与合并（先重拉，再合并）

```text
python3 gh_fetch.py articles.json articles.json
python3 muse_queue.py finish --articles articles.json --queue muse-queue.json --rewrites rewrites.json
```

- 合并前重拉一次 `articles.json`，防止合并底稿过期。
- `finish` 会：校验每篇、与 48 小时内已发文章做同主题去重（API 线同期已发
  的不重复发）、分配新 id（现有最大 +1）、合并进 `articles.json`、
  更新队列（done + articleId / 失败记 attempts）。
- stdout 是汇总 JSON：`merged`（新文章 id 列表）、`dupSkipped`、`failed`、
  `dailyDone`。`merged` 为空 → 本轮无新稿落盘，记日志后结束
  （不推送、不触发部署）。

### 第 7 步：推送前比对 head

- 再查一次 main 的 head SHA（同第 1 步的命令）。
- 与第 1 步记的 SHA 一致 → 推送。
- 不一致（期间 Actions 刚提交过）→ 丢弃本地合并结果，重新拉
  `articles.json` 与 `muse-queue.json`，重跑第 3 步 `prepare` 与第 6 步
  `finish`（用同一份 `rewrites.json`，qid 是链接哈希，不会变），再比对
  head；最多重试 1 次。再不一致 → 本轮不推送，记日志后结束
  （稿子留在队列里是 claimed 状态，90 分钟后过期，下一轮重新认领重写）。

### 第 8 步：推送（只推两个文件）

```text
python3 - <<'EOF'
import pathlib
paths = ["articles.json", "muse-queue.json"]
pathlib.Path("/tmp/muse-push-paths.txt").write_bytes(
    b"\x00".join(p.encode() for p in paths) + b"\x00")
EOF
/opt/hatch/bin/github push-files --owner mvp89900127-ctrl --repo scgcnews --branch main \
  --message "Muse 改写：新增 N 篇（id a, b, c）" \
  --source-dir ~/workspace/scgcnews-actions --paths-file /tmp/muse-push-paths.txt
```

- `--message` 里的 N 与 id 按第 6 步汇总 JSON 填写。
- 推送成功后，把返回的完整 commit SHA 记进同步记录
  `~/workspace/scgcnews-actions.muse-github-snapshot-sync.json`
  （append 一条：owner / repo / branch / source_dir /
  commit_sha / paths=["articles.json", "muse-queue.json"]）。
- 推送失败或 SHA 不明 → 不记同步记录，先查线上状态再决定（不要盲目重推）。

### 第 9 步：触发部署并验证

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

### 第 10 步：记日志

每轮往 `~/workspace/goals/scgcnews-com/hidden_files/muse-runner.log`
追加一行（UTC 时间 + 认领数 + 合并 id + 每日累计 + 额度数字 + 备注）。
正常轮次只记日志，**不在主聊天发消息**。

## 额度耗尽流程（只在第 0 步触发，分两步走）

> 为什么分两步：爸爸 2026-12-28 14:20 定的是“耗尽时先通知爸爸一声
> 再切过去，不用再等一次确认”。定时任务给爸爸的通知是本轮结束时的
> 最终消息，切过去的动作（发任务给噜妹、改队列 runner、停掉本定时）
> 发生在同一轮内会抢在通知送达之前，所以必须拆开：第一轮只通知、
> 停线；第二轮（约 30 分钟后）再执行切换。中间这 30 分钟是爸爸叫停
> 的窗口；网站这段时间只靠 API 轮换出稿，不停更。

**第一步（首次检测到耗尽的这一轮）：只通知、不切换。**

1. 停下来，不取材、不认领、不改写。
2. 更新队列额度区并推送**只推 `muse-queue.json`**（让状态落到仓库）：
   `python3 muse_queue.py quota --queue muse-queue.json --free-pct 100 --additional-left "0" --status exhausted --note "Lulu token 耗尽，已通知爸爸，下一轮切噜妹"`
   推送命令同第 8 步，paths-file 只写 `muse-queue.json`，message 写
   `"Muse 改写线：Lulu token 耗尽，已通知爸爸，下一轮切噜妹"`。
3. 在主聊天告诉爸爸（本轮最终消息，原话可用）：
   “爸爸，噜噜这边账号的 token 用完了（周免费额度 + 额外 token 都耗尽），
   Muse 改写线已停下，网站现在只靠 API 轮换出稿。按你 14:20 确认的备用
   安排，下一轮（约 30 分钟后）就切到噜妹那边，不用再等你确认；你要是
   想叫停，30 分钟内说一声就行。”
4. 结束本轮。**这一轮不要联系噜妹、不要改 runner、不要停定时。**

**第二步（下一轮：第 0 步仍显示耗尽，且队列 quota.status 已是
exhausted，即爸爸已在上一轮收到通知）：执行切换。**

1. 给噜妹发一条连接消息（chat.send_message，chat_id
   `84396984-5181-4de7-b81c-3a88adaf3bfd`，原话可用）：
   “噜妹，噜噜这边账号的 token 耗尽了（周免费额度与额外 token 都用完），
   按爸爸 2026-12-28 14:20 在你那边亲口确认的备用安排，scgcnews.com
   的 Muse 改写线现在切到你那边。队列文件在仓库根目录
   `muse-queue.json`（runner 已改为 lumei），手册在仓库
   `muse-runner.md`，照着跑：每轮最多 6 篇、每天上限 30 篇（JST 日期）、
   认领过期 90 分钟、失败重试最多 3 次。噜噜这边的定时已停用，不会再
   认领。你那边接手后如果额度也耗尽，再通知爸爸。”
2. 执行切换并推送（只推 `muse-queue.json`，message 写
   `"Muse 改写线：切到噜妹 LuMei"`）：
   `python3 muse_queue.py switch --queue muse-queue.json --runner lumei --note "Lulu 耗尽，2026-12-28 14:20 爸爸已确认，切换完成"`
3. 停掉本定时：`cron.update` 把 `muse-rewrite-30m` 的 enabled 设为 false。
   万一停不掉也不要紧——`muse_queue.py prepare` 有 runner 互锁，队列
   runner 已是 lumei，噜噜这边之后每轮都不再认领，只记日志。
4. 在主聊天告诉爸爸（本轮最终消息，原话可用）：
   “爸爸，Muse 改写线已切到噜妹那边，她按同一本手册接手了，噜噜这边
   的定时已停，不会重复认领。网站继续出稿。”
5. 结束本轮。之后每轮仍先跑第 0 步：队列 runner 已是 lumei，`prepare`
   的互锁会直接返回不认领，只记日志；额度检查本身也不要再重复通知。

**例外：**
- 第二步那轮第 0 步显示**不再耗尽**（额度恢复了）→ 不切换，把队列
  quota 改回 ok（`quota --status ok`），按正常轮次继续跑。
- 爸爸在两步之间的 30 分钟里叫停 → 不切换，把队列 quota 改回 ok
  并记 note“爸爸叫停切换”，之后按他说的办；噜妹那边一个字也不要发。

## 失败处理

- 取材/改写/合并任一步抛错 → 记日志，本轮结束，不推送半成品。
  队列里已认领的 90 分钟后过期，下一轮重新认领；网站继续靠 API 轮换出稿。
- 推送失败 → 查线上 head 与队列状态再定，不要盲目重推；连续两轮推送失败
  才在主聊天报一声。
- 连续 3 轮合并为 0 且网站 2 小时无新文章 → 在主聊天报一声（只报一次）。
- 任何情况下都不要：耗尽前动噜妹的额度、改 workflow 文件、动 X/头条/微信公众号/
  微博/YouTube 的流水线、花钱、绑卡、实名。

## 待办（不在本轮做）

- Actions 侧入队：`publish2.yml` 的 commit 步骤目前只 `git add articles.json
  photos.json x-queue.json`，`rewrite.py` 丢弃的稿子写不进 `muse-queue.json`。
  Muse 线目前靠自己重取 RSS 发现待改写的稿子，不依赖 Actions 入队。
  以后爸爸在浏览器里改 `publish2.yml` 时可顺手加两处：commit 步骤的
  `git add` 里加上 `muse-queue.json`；Rewrite 步骤后加一步，把本轮丢弃的
  稿子追加进 `muse-queue.json`（pending）。在那之前不要动 workflow 文件
  （GitHub App 推不了 workflow 文件，只能走网页改）。
- 新的免费 API Key 到手后，继续按轮换加进 `rewrite.py` + workflow env
  （workflow env 同样只能走网页改），与 Muse 线无关。
