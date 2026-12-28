#!/usr/bin/env python3
"""scgcnews.com Muse token 改写线：队列助手（muse_queue.py）。

用途：供 Muse 定时任务（每 30 分钟一轮）调用的机械部分——取材结果入队、
认领、防重复、改写校验、合并落盘。改写本身由 Muse 自己做（不在脚本里），
脚本只做校验、合并与状态管理。

队列文件 muse-queue.json（仓库根目录，与 API 轮换共享）：
  version / updatedAt / runner / daily{date(JST), done, cap} /
  quota{status, checkedAt, freeWeeklyUsedPct, additionalLeft, note} /
  items[] 每项：qid / link / title / summary / category / source /
  enqueuedAt / status(pending|claimed|done|dropped) / claimedBy /
  claimedAt / attempts / articleId / finishedAt / lastError

规则（2026-12-28 爸爸定）：
- 每轮最多认领 6 篇，每天上限 30 篇（JST 日期计）。
- 认领 90 分钟未完成视为过期，下一轮可重新认领；失败重试最多 3 次，
  满 3 次进 dropped（Muse 不再试，API 线仍可通过 RSS 接手）。
- API 线（fetch_news.py / rewrite.py）读同一队列文件，跳过 Muse 已认领
  （90 分钟内）与 48 小时内已发的链接，两边不重复改同一篇。
- 额度耗尽时 runner 停下来、记日志、通知爸爸与噜妹，等爸爸去噜妹那边
  直接确认了再切换备用——绝不自动消耗噜妹的额度。

用法（本地跑，BASE 为本文件所在目录）：
  python3 muse_queue.py prepare --articles live-articles.json \
      --queue muse-queue.json --raw raw_items.json --max 6
      # 入队 + 认领，stdout 打印 claimed 的 JSON（供 Muse 改写）
  python3 muse_queue.py finish --articles live-articles.json \
      --queue muse-queue.json --rewrites rewrites.json
      # 校验改写稿、合并进 articles.json、更新队列，stdout 打印汇总
  python3 muse_queue.py quota --queue muse-queue.json \
      --free-pct 61 --additional-left "30B" --status ok
      # 更新队列里的额度区（额度由 Muse 的 subscription-status 查）
  python3 muse_queue.py status --queue muse-queue.json
      # 打印队列摘要
"""
import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

JST = timezone(timedelta(hours=9))
CLAIM_TTL_MIN = 90      # 认领过期：90 分钟未完成可重新认领
DONE_WINDOW_H = 48      # 已发链接的防重复窗口（与 fetch 去重窗口一致）
MAX_ATTEMPTS = 3        # 改写失败重试上限
DAILY_CAP = 30          # 每天上限（JST 日期计）
PRUNE_DONE_DAYS = 7     # 已发记录保留 7 天后清理
PRUNE_PENDING_H = 48    # 待办超过 48 小时清理（RSS 窗口已过）


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def today_jst():
    return datetime.now(JST).strftime("%Y-%m-%d")


def parse_iso(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except Exception:
        return None


def qid(link):
    return "muse-" + hashlib.sha1(link.encode("utf-8")).hexdigest()[:12]


def empty_queue():
    return {"version": 1, "updatedAt": now_iso(), "runner": "lulu",
            "daily": {"date": today_jst(), "done": 0, "cap": DAILY_CAP},
            "quota": {"status": "ok", "checkedAt": None,
                      "freeWeeklyUsedPct": None, "additionalLeft": None,
                      "note": ""},
            "items": []}


def load_queue(path):
    p = Path(path)
    if not p.exists():
        return empty_queue()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or "items" not in data:
            raise ValueError("bad queue shape")
        data.setdefault("daily", {"date": today_jst(), "done": 0, "cap": DAILY_CAP})
        data.setdefault("quota", {"status": "ok", "checkedAt": None,
                                  "freeWeeklyUsedPct": None,
                                  "additionalLeft": None, "note": ""})
        return data
    except Exception as e:  # noqa: BLE001
        print(f"! queue 读坏，从空开始: {e}", file=sys.stderr)
        return empty_queue()


def save_queue(path, data):
    data["updatedAt"] = now_iso()
    p = Path(path)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def load_articles(path):
    p = Path(path)
    if not p.exists():
        return []
    data = json.loads(p.read_text(encoding="utf-8"))
    return data["articles"] if isinstance(data, dict) else data


def prune(queue, articles, now):
    """清理队列：API 线已发的改 done；过期的 pending/done 记录清掉；日期滚动时重置计数。"""
    by_link = {a.get("sourceUrl"): a for a in articles if a.get("sourceUrl")}
    kept = []
    for it in queue["items"]:
        link = it.get("link") or ""
        st = it.get("status") or ""
        if st in ("pending", "claimed") and link in by_link:
            it["status"] = "done"
            it["articleId"] = by_link[link].get("id")
            it["finishedAt"] = now_iso()
            it["claimedAt"] = None
            it["claimedBy"] = None
        enq = parse_iso(it.get("enqueuedAt"))
        fin = parse_iso(it.get("finishedAt"))
        if st == "pending" and enq and (now - enq) > timedelta(hours=PRUNE_PENDING_H):
            continue
        if st == "done" and fin and (now - fin) > timedelta(days=PRUNE_DONE_DAYS):
            continue
        if st == "dropped" and (fin or enq) and (now - (fin or enq)) > timedelta(days=PRUNE_DONE_DAYS):
            continue
        kept.append(it)
    queue["items"] = kept
    if queue["daily"].get("date") != today_jst():
        queue["daily"] = {"date": today_jst(), "done": 0, "cap": DAILY_CAP}


def release_stale(queue, now):
    """认领过期（90 分钟未完成）放回 pending，下一轮可重新认领。"""
    for it in queue["items"]:
        if it.get("status") != "claimed":
            continue
        cl = parse_iso(it.get("claimedAt"))
        if cl and (now - cl) > timedelta(minutes=CLAIM_TTL_MIN):
            it["status"] = "pending"
            it["claimedAt"] = None
            it["claimedBy"] = None


def cmd_prepare(args):
    now = datetime.now(timezone.utc)
    queue = load_queue(args.queue)
    # 切换互锁：队列的 runner 不是本 runner 时不认领（已切到噜妹后噜噜这边停手）。
    if (queue.get("runner") or "lulu") != args.runner:
        print(f"prepare: runner 已是 {queue.get('runner')}，本轮不认领",
              file=sys.stderr)
        print(json.dumps({"claimed": [], "enqueuedNew": 0,
                          "pendingTotal": sum(1 for it in queue["items"]
                                              if it.get("status") == "pending"),
                          "dailyDone": queue["daily"]["done"],
                          "dailyCap": queue["daily"]["cap"],
                          "runner": queue.get("runner")},
                         ensure_ascii=False, indent=1))
        return 0
    articles = load_articles(args.articles)
    prune(queue, articles, now)
    release_stale(queue, now)
    by_link = {it.get("link"): it for it in queue["items"]}
    published_links = {a.get("sourceUrl") for a in articles if a.get("sourceUrl")}

    raw = json.loads(Path(args.raw).read_text(encoding="utf-8"))
    fresh = raw.get("items", [])
    added = 0
    for it in fresh:
        link = (it.get("link") or "").strip()
        if not link or link in by_link or link in published_links:
            continue
        queue["items"].append({
            "qid": qid(link), "link": link,
            "title": it.get("title") or "", "summary": it.get("summary") or "",
            "category": it.get("category") or "", "source": it.get("source") or "",
            "enqueuedAt": now_iso(), "status": "pending",
            "claimedBy": None, "claimedAt": None, "attempts": 0,
            "articleId": None, "finishedAt": None, "lastError": ""})
        by_link[link] = queue["items"][-1]
        added += 1

    claimed = []
    cap_left = queue["daily"]["cap"] - queue["daily"]["done"]
    n = min(args.max, max(cap_left, 0))
    if n <= 0:
        print("prepare: 今日上限已满，不认领", file=sys.stderr)
    else:
        pendings = sorted(
            (it for it in queue["items"] if it.get("status") == "pending"),
            key=lambda x: x.get("enqueuedAt") or "")
        for it in pendings[:n]:
            it["status"] = "claimed"
            it["claimedBy"] = args.runner
            it["claimedAt"] = now_iso()
            claimed.append({"qid": it["qid"], "title": it["title"],
                            "summary": it["summary"], "link": it["link"],
                            "category": it["category"], "source": it["source"],
                            "image": ""})
    save_queue(args.queue, queue)
    print(json.dumps({"claimed": claimed,
                      "enqueuedNew": added,
                      "pendingTotal": sum(1 for it in queue["items"]
                                          if it.get("status") == "pending"),
                      "dailyDone": queue["daily"]["done"],
                      "dailyCap": queue["daily"]["cap"]},
                     ensure_ascii=False, indent=1))
    return 0


def cmd_finish(args):
    from rewrite import validate
    from fetch_news import same_story
    now = datetime.now(timezone.utc)
    queue = load_queue(args.queue)
    articles = load_articles(args.articles)
    by_qid = {it.get("qid"): it for it in queue["items"]}
    next_id = (max((a.get("id") or 0) for a in articles) + 1) if articles else 1
    cutoff = now - timedelta(hours=DONE_WINDOW_H)
    recent = []
    for a in articles:
        dt = parse_iso(a.get("publishedAt"))
        if dt and dt >= cutoff:
            recent.append(a)
    data = json.loads(Path(args.rewrites).read_text(encoding="utf-8"))
    rewrites = data.get("rewrites", [])
    merged_ids, failed, dup = [], [], []
    for rw in rewrites:
        q = by_qid.get(rw.get("qid"))
        if q is None:
            failed.append({"qid": rw.get("qid"), "error": "qid 不在队列里"})
            continue
        if (q.get("status") == "done" and q.get("articleId") is not None
                and any(a.get("id") == q["articleId"] for a in articles)):
            # 幂等：同一份 finish 重跑时，已合并过的跳过，不重复发
            dup.append({"qid": q["qid"], "articleId": q["articleId"],
                        "note": "already-merged"})
            continue
        obj = {k: (rw.get(k) or "") for k in
               ("titleJa", "titleZh", "summaryJa", "summaryZh", "bodyJa", "bodyZh")}
        ok, reason = validate(obj)
        if not ok:
            q["attempts"] = (q.get("attempts") or 0) + 1
            q["lastError"] = f"validate: {reason}"
            if q["attempts"] >= MAX_ATTEMPTS:
                q["status"] = "dropped"
            else:
                q["status"] = "pending"
                q["claimedAt"] = None
                q["claimedBy"] = None
            failed.append({"qid": q["qid"], "error": reason})
            continue
        hit = None
        for a in recent:
            if same_story(obj["titleJa"], a.get("titleJa") or ""):
                hit = a
                break
        if hit is not None:
            # API 线同期已发同主题：不重复发，记 done 归到已有文章
            q["status"] = "done"
            q["articleId"] = hit.get("id")
            q["finishedAt"] = now_iso()
            q["claimedAt"] = None
            q["claimedBy"] = None
            dup.append({"qid": q["qid"], "articleId": hit.get("id")})
            continue
        art = {"id": next_id, "titleJa": obj["titleJa"].strip(),
               "titleZh": obj["titleZh"].strip(),
               "summaryJa": obj["summaryJa"].strip(),
               "summaryZh": obj["summaryZh"].strip(),
               "bodyJa": obj["bodyJa"].strip(), "bodyZh": obj["bodyZh"].strip(),
               "category": q.get("category") or "",
               "publishedAt": now_iso(), "isTop": False, "viewCount": 0,
               "youtubeVideoId": None,
               "sourceImage": None, "sourceUrl": q.get("link") or None}
        articles.append(art)
        q["status"] = "done"
        q["articleId"] = next_id
        q["finishedAt"] = now_iso()
        q["claimedAt"] = None
        q["claimedBy"] = None
        merged_ids.append(next_id)
        queue["daily"]["done"] = queue["daily"].get("done", 0) + 1
        next_id += 1
    merged = sorted(articles, key=lambda a: a.get("id") or 0, reverse=True)
    Path(args.articles).write_text(
        json.dumps({"articles": merged}, ensure_ascii=False, indent=1), encoding="utf-8")
    save_queue(args.queue, queue)
    print(json.dumps({"merged": merged_ids, "dupSkipped": dup, "failed": failed,
                      "dailyDone": queue["daily"]["done"],
                      "dailyCap": queue["daily"]["cap"],
                      "articlesTotal": len(merged)},
                     ensure_ascii=False, indent=1))
    return 0


def cmd_switch(args):
    """切换改写线 runner（耗尽两步走的第二步：已通知爸爸后才执行）。

    用途：噜噜这边 token 耗尽、已通知爸爸一轮后，把队列 runner 改为
    lumei，之后 prepare() 的互锁会让噜噜这边不再认领。
    """
    queue = load_queue(args.queue)
    queue["runner"] = args.runner
    queue["quota"] = {"status": "switched", "checkedAt": now_iso(),
                      "freeWeeklyUsedPct": None, "additionalLeft": None,
                      "note": args.note or ""}
    save_queue(args.queue, queue)
    print(json.dumps({"runner": queue["runner"], "quota": queue["quota"]},
                     ensure_ascii=False, indent=1))
    return 0


def cmd_quota(args):
    queue = load_queue(args.queue)
    queue["quota"] = {"status": args.status, "checkedAt": now_iso(),
                      "freeWeeklyUsedPct": args.free_pct,
                      "additionalLeft": args.additional_left,
                      "note": args.note or ""}
    save_queue(args.queue, queue)
    print(json.dumps({"quota": queue["quota"]}, ensure_ascii=False, indent=1))
    return 0


def cmd_status(args):
    queue = load_queue(args.queue)
    counts = {}
    for it in queue["items"]:
        counts[it.get("status") or ""] = counts.get(it.get("status") or "", 0) + 1
    print(json.dumps({"daily": queue["daily"], "quota": queue["quota"],
                      "counts": counts, "updatedAt": queue.get("updatedAt")},
                     ensure_ascii=False, indent=1))
    return 0


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--articles", default=str(BASE / "articles.json"))
    p.add_argument("--queue", default=str(BASE / "muse-queue.json"))
    p.add_argument("--raw", default=str(BASE / "raw_items.json"))
    p.add_argument("--max", type=int, default=6)
    p.add_argument("--runner", default="lulu")
    p.set_defaults(fn=cmd_prepare)
    f = sub.add_parser("finish")
    f.add_argument("--articles", default=str(BASE / "articles.json"))
    f.add_argument("--queue", default=str(BASE / "muse-queue.json"))
    f.add_argument("--rewrites", required=True)
    f.set_defaults(fn=cmd_finish)
    q = sub.add_parser("quota")
    q.add_argument("--queue", default=str(BASE / "muse-queue.json"))
    q.add_argument("--free-pct", type=int, default=None)
    q.add_argument("--additional-left", default=None)
    q.add_argument("--status", choices=["ok", "exhausted"], default="ok")
    q.add_argument("--note", default="")
    q.set_defaults(fn=cmd_quota)
    w = sub.add_parser("switch")
    w.add_argument("--queue", default=str(BASE / "muse-queue.json"))
    w.add_argument("--runner", required=True)
    w.add_argument("--note", default="")
    w.set_defaults(fn=cmd_switch)
    s = sub.add_parser("status")
    s.add_argument("--queue", default=str(BASE / "muse-queue.json"))
    s.set_defaults(fn=cmd_status)
    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
