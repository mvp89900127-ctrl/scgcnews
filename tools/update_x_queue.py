#!/usr/bin/env python3
"""网站 -> X 免费联动：把当天前 3 篇新文章追加进 x-queue.json。

跑在 GitHub Actions 里（publish2.yml 的 "Update X queue" 步骤），
位置在 rewrite + build 之后、commit 回 main 之前。只用标准库，不花钱、
不申请 token、不改取材逻辑（fetch_news.py / rewrite.py 一字不动）。

做法：
- 新文章 = 在当前 articles.json 里、但不在 git HEAD 版 articles.json 里的。
  （commit 步骤还没跑，HEAD 就是本轮开始前的版本，所以 diff 出来的
  正好是本轮新增的。）
- 只取 publishedAt 落在今天（JST 日期）的前 3 篇，按 articles.json 里的
  顺序（最新在前），多了跳过；已在队列里的跳过。
- 队列文件在仓库根目录 x-queue.json，格式：
    {"items": [{"id": 463, "title": "日文标题",
                "text": "【分类】日文标题\n日文摘要\nhttps://scgcnews.com/article-463.html",
                "link": "https://scgcnews.com/article-463.html",
                "publishedAt": "2026-12-15T00:53:00.000Z"}, ...]}
  text 是发到 X 的完整文案（三行：【分类】标题、摘要、完整文章链接）；
  摘要为空时只留标题+链接两行，不留空行。分类名取 CATEGORY_JA，
  未知分类不写【】。
- 条目不带 image：帖子不贴图，X 会按链接自动生成链接卡片（取文章页的
  og:title / og:description / og:image），卡片下方显示“来自 scgcnews.com”。
  贴了图时 X 不生成卡片，所以特意不带图。插件 v0.2.10 不用改：
  网站条目有 text 字段就直接用，没 image 字段就跳过传图。
- 队列只保留最近 30 天的条目，防止文件无限变大（每天最多 3 条，
  30 天最多 90 条）。

本地测试：XQ_REPO_ROOT 指向一个临时 git 仓库目录（里面放好新旧两版
articles.json，含 titleJa / summaryJa / category / publishedAt 当天），
跑 `python3 tools/update_x_queue.py`，看 x-queue.json 是否只进了当天前 3 篇
新文章，且条目 text 为三行格式、无 image 字段。
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(os.environ.get("XQ_REPO_ROOT") or Path(__file__).resolve().parent.parent)
DOMAIN = "https://scgcnews.com"
MAX_PER_DAY = 3
KEEP_DAYS = 30
JST = timezone(timedelta(hours=9))

# 分类的日文名（照抄 build.py 的 CATEGORIES 各分类 ja 值）；
# 未知分类不在文案里写【】。
CATEGORY_JA = {
    "domestic": "国内",
    "world": "海外",
    "economy": "IT・経済",
    "sports": "スポーツ",
    "entertainment": "芸能",
    "trend": "トレンド",
    "politics": "政治",
    "society": "社会",
    "tech": "テクノロジー",
    "weather": "天気",
    "finance": "株価・金融",
}


def _load(name, default):
    p = BASE / name
    if not p.exists():
        return default
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"warning: {name} 读失败 ({e})，按空处理", file=sys.stderr)
        return default
    return data


def _jst_date(iso):
    """ISO 时间（UTC，带 Z）转 JST 日期字符串 YYYY-MM-DD；解析失败返回 ''。"""
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except Exception:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(JST).date().isoformat()


def _head_ids():
    """git HEAD 版 articles.json 里的文章 id 集合；取不到时返回空集
    （空集意味着全部文章都算“新”，但后面的“当天”过滤仍会挡住旧文章）。"""
    try:
        r = subprocess.run(["git", "show", "HEAD:articles.json"],
                           cwd=BASE, capture_output=True, text=True, timeout=30)
    except Exception as e:
        print(f"warning: git show 失败 ({e})", file=sys.stderr)
        return set()
    if r.returncode != 0:
        return set()
    try:
        old = json.loads(r.stdout)
    except Exception:
        return set()
    items = old["articles"] if isinstance(old, dict) else old
    return {a.get("id") for a in items if isinstance(a, dict)}


def main():
    data = _load("articles.json", {})
    articles = data.get("articles", []) if isinstance(data, dict) else data
    queue = _load("x-queue.json", {"items": []})
    if not isinstance(queue, dict) or not isinstance(queue.get("items"), list):
        queue = {"items": []}

    today = datetime.now(JST).date().isoformat()
    old_ids = _head_ids()
    queued_ids = {it.get("id") for it in queue["items"] if isinstance(it, dict)}
    today_count = sum(
        1 for it in queue["items"]
        if isinstance(it, dict) and _jst_date(it.get("publishedAt")) == today
    )

    added = []
    for a in articles:
        if today_count + len(added) >= MAX_PER_DAY:
            break
        if not isinstance(a, dict):
            continue
        aid = a.get("id")
        if aid is None or aid in old_ids or aid in queued_ids:
            continue
        if _jst_date(a.get("publishedAt")) != today:
            continue
        title = (a.get("titleJa") or "").strip()
        if not title:
            continue
        link = f"{DOMAIN}/article-{aid}.html"
        cat_ja = CATEGORY_JA.get(a.get("category"), "")
        title_line = f"【{cat_ja}】{title}" if cat_ja else title
        lines = [title_line]
        summary = (a.get("summaryJa") or "").strip()
        if summary:
            lines.append(summary)
        lines.append(link)
        item = {
            "id": aid,
            "title": title,
            "text": "\n".join(lines),
            "link": link,
            "publishedAt": a.get("publishedAt"),
        }
        queue["items"].append(item)
        queued_ids.add(aid)
        added.append(item)

    # 只保留最近 30 天的条目
    cutoff = (datetime.now(JST).date() - timedelta(days=KEEP_DAYS)).isoformat()
    queue["items"] = [
        it for it in queue["items"]
        if isinstance(it, dict) and _jst_date(it.get("publishedAt")) >= cutoff
    ]
    queue["updatedAt"] = datetime.now(JST).isoformat(timespec="seconds")
    (BASE / "x-queue.json").write_text(
        json.dumps(queue, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"x-queue: today={today} already={today_count} "
          f"added={len(added)} total={len(queue['items'])}")
    for it in added:
        print(f"  + {it['id']} {it['title'][:40]}")


if __name__ == "__main__":
    main()
