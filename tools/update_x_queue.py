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
                "link": "https://scgcnews.com/article-463.html",
                "publishedAt": "2026-12-15T00:53:00.000Z",
                "image": "https://...（有 CC 配图时才有）"}, ...]}
  image 取 photos.json 里同篇文章的配图原图 URL（没有就不写字段）。
- 队列只保留最近 30 天的条目，防止文件无限变大（每天最多 3 条，
  30 天最多 90 条）。

本地测试：XQ_REPO_ROOT 指向一个临时 git 仓库目录（里面放好新旧两版
articles.json / photos.json），跑 `python3 tools/update_x_queue.py`，
看 x-queue.json 是否只进了当天前 3 篇新文章。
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
    photos = _load("photos.json", {})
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
        item = {
            "id": aid,
            "title": title,
            "link": f"{DOMAIN}/article-{aid}.html",
            "publishedAt": a.get("publishedAt"),
        }
        ph = photos.get(str(aid)) if isinstance(photos, dict) else None
        if isinstance(ph, dict) and ph.get("url"):
            item["image"] = ph["url"]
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
