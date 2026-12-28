#!/usr/bin/env python3
"""scgcnews.com 溢出队列助手（muse_queue.py）。

设计（2026-12-28 爸爸最终定，两档：谷歌 → 噜妹）：
主改写源是谷歌的 Gemini API 轮换（Gemini / Gemini-2 打头，整条轮换
在 publish2.yml 的 rewrite.py 里原样继续跑）。只有谷歌轮换全挂或额度
耗尽、掉下来的稿子，才进这个溢出队列走备用；备用由噜妹 LuMei 改写——
噜噜把稿子发给她，她改完，噜噜写回仓库再部署。噜噜这边账号的 token
不进这条线，不接线。爸爸已去噜妹那边亲口确认过备用安排，确认已完成。
耗尽切换（备用首次启动）时先通知爸爸一声再切，不用再等确认：
首次启动分两轮——第一轮只认领、落队列、通知爸爸，不发稿；下一轮
再发给噜妹；中间 30 分钟是爸爸叫停的窗口。启动后连续发稿不再逐批通知。

本脚本是队列的机械部分：取材结果入队、溢出判定、认领防重、改写校验、
合并落盘。改写本身由噜妹做（不在脚本里），脚本只做校验、合并与状态管理。

队列文件 muse-queue.json（仓库根目录，与 API 轮换共享）：
  version / updatedAt / daily{date(JST), done, sent, cap} /
  backup{status(ok|paused), checkedAt, note, activationPending, lastSentAt} /
  items[] 每项：qid / link / title / summary / category / source /
  image / enqueuedAt / firstSeenAt / overflowSource(rss|api-overflow) /
  status(pending|claimed|done|dropped) / claimedBy /
  claimedAt / sentAt / attempts / articleId / finishedAt / lastError

规则（2026-12-28 爸爸定）：
- 溢出判定（认领条件）：pending 且满足其一——
  (a) overflowSource=api-overflow（rewrite.py 在 Actions 里改写失败时
      直接追加，需 workflow 的 git add 加上 muse-queue.json 才生效，
      见 muse-runner.md）；
  (b) RSS 首次见到超过 OVERFLOW_AGE_H 小时、至今未发表（谷歌轮换多轮
      没啃下来，视为掉队）。firstSeenAt 优先取 RSS 的发布时间（稿子在
      世上已存在的时间），取不到才用入队时间；新稿刚入队不认领，避免抢
      API 轮换本来能发的稿。
- 每轮最多发给噜妹 6 篇，每天上限 30 篇（JST 日期计，按已发送数）。
- 认领 90 分钟未完成视为过期，下一轮可重新认领；失败重试最多 3 次，
  满 3 次进 dropped（不再发给噜妹，API 线仍可通过 RSS 接手）。
- API 线（fetch_news.py / rewrite.py）读同一队列文件，跳过已认领
  （90 分钟内）与 48 小时内已发的链接，两边不重复改同一篇。
- 备用首次启动分两轮（见上）；启动后连续发稿不再逐批通知。噜妹说停 /
  没额度 / 爸爸叫停时，backup 记 paused，只入队、不认领、不发稿。

用法（本地跑，BASE 为本文件所在目录）：
  python3 muse_queue.py prepare --articles live-articles.json \
      --queue muse-queue.json --raw raw_items.json --max 6
      # 入队 + 认领溢出稿，stdout 打印 claimed / toSend / sendNow
      # （sendNow=false 时只认领不发稿，等下一轮；见上）
  python3 muse_queue.py sent --queue muse-queue.json [--qids q1,q2]
      # 发稿给噜妹后标记已发送（默认标记全部待发送的），更新 lastSentAt
  python3 muse_queue.py finish --articles live-articles.json \
      --queue muse-queue.json --rewrites rewrites.json
      # 校验噜妹的改写稿、合并进 articles.json、更新队列，stdout 打印汇总
  python3 muse_queue.py backup --queue muse-queue.json \
      --status paused --note "噜妹说没额度"
      # 更新队列里的备用状态（ok=可发稿，paused=停发，只记日志）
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
OVERFLOW_AGE_H = 3       # 溢出判定：RSS 首次见到超过 3 小时仍未发表
ACTIVATION_QUIET_MIN = 90  # 备用启动判定：上次发稿超过 90 分钟，视为新一轮启动
DAILY_CAP = 30          # 每天发给噜妹的上限（JST 日期计，按已发送数）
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
    return {"version": 1, "updatedAt": now_iso(),
            "daily": {"date": today_jst(), "done": 0, "sent": 0, "cap": DAILY_CAP},
            "backup": {"status": "ok", "checkedAt": None, "note": "",
                       "activationPending": False, "lastSentAt": None},
            "items": []}


def load_queue(path):
    p = Path(path)
    if not p.exists():
        return empty_queue()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or "items" not in data:
            raise ValueError("bad queue shape")
        data.setdefault("daily", {"date": today_jst(), "done": 0, "sent": 0,
                                  "cap": DAILY_CAP})
        data.setdefault("backup", {"status": "ok", "checkedAt": None, "note": "",
                                   "activationPending": False,
                                   "lastSentAt": None})
        data["daily"].setdefault("sent", 0)
        data["backup"].setdefault("activationPending", False)
        data["backup"].setdefault("lastSentAt", None)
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
        queue["daily"] = {"date": today_jst(), "done": 0, "sent": 0,
                          "cap": DAILY_CAP}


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
    # 备用暂停（噜妹说没额度 / 没回应 / 爸爸叫停）时只入队、不认领、不发稿。
    backup_paused = (queue.get("backup") or {}).get("status") == "paused"
    if backup_paused:
        print("prepare: 备用已暂停，只入队不认领", file=sys.stderr)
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
        # firstSeenAt 优先取 RSS 的发布时间（稿子在世上已存在的时间），
        # 取不到或在未来才用入队时间——老稿第一轮就能认出来，不用等观察 3 小时。
        fs = parse_iso(it.get("published"))
        if fs and fs <= now:
            first_seen = fs.astimezone(timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%S.000Z")
        else:
            first_seen = now_iso()
        queue["items"].append({
            "qid": qid(link), "link": link,
            "title": it.get("title") or "", "summary": it.get("summary") or "",
            "category": it.get("category") or "", "source": it.get("source") or "",
            "image": it.get("image") or "",
            "enqueuedAt": now_iso(), "firstSeenAt": first_seen,
            "overflowSource": "rss", "status": "pending",
            "claimedBy": None, "claimedAt": None, "sentAt": None, "attempts": 0,
            "articleId": None, "finishedAt": None, "lastError": ""})
        by_link[link] = queue["items"][-1]
        added += 1

    # 认领 = 溢出判定：只认领谷歌轮换掉下来的稿子。
    # (a) overflowSource=api-overflow：rewrite.py 在 Actions 里改写失败时直接追加的；
    # (b) RSS 首次见到超过 OVERFLOW_AGE_H 小时、至今未发表（多轮没啃下来）。
    # 新稿刚入队不认领，避免抢 API 轮换本来能发的稿。--max 0 = 只入队不认领。
    claimed = []
    cap_left = queue["daily"]["cap"] - queue["daily"].get("sent", 0)
    n = min(args.max, max(cap_left, 0))
    if backup_paused:
        n = 0
    if n <= 0:
        print("prepare: 今日上限已满或 --max 0，只入队不认领", file=sys.stderr)
    else:
        def is_overflow(it):
            if (it.get("overflowSource") or "") == "api-overflow":
                return True
            fs = parse_iso(it.get("firstSeenAt") or it.get("enqueuedAt"))
            return bool(fs and (now - fs) > timedelta(hours=args.overflow_age_h))
        pendings = sorted(
            (it for it in queue["items"] if it.get("status") == "pending"
             and is_overflow(it)),
            key=lambda x: x.get("firstSeenAt") or x.get("enqueuedAt") or "")
        for it in pendings[:n]:
            it["status"] = "claimed"
            it["claimedBy"] = "lumei"
            it["claimedAt"] = now_iso()
            claimed.append({"qid": it["qid"], "title": it["title"],
                            "summary": it["summary"], "link": it["link"],
                            "category": it["category"], "source": it["source"],
                            "image": it.get("image") or "",
                            "overflowSource": it.get("overflowSource") or "rss",
                            "lastError": it.get("lastError") or ""})
    # 待发送 = 已认领且还没发给噜妹的（含本轮新认领的）。
    to_send = [{"qid": it["qid"], "title": it["title"],
                "summary": it["summary"], "link": it["link"],
                "category": it["category"], "source": it["source"],
                "image": it.get("image") or "",
                "overflowSource": it.get("overflowSource") or "rss",
                "lastError": it.get("lastError") or ""}
               for it in queue["items"]
               if it.get("status") == "claimed" and not it.get("sentAt")]
    # 两步启动：备用首次启动（上次发稿超过 90 分钟，或上一轮留了待启动标记）
    # 时，本轮只认领不发稿（sendNow=false），由 runner 通知爸爸，下一轮再发。
    backup = queue.setdefault("backup", {})
    last_sent = parse_iso(backup.get("lastSentAt"))
    already_active = bool(last_sent
                          and (now - last_sent)
                          <= timedelta(minutes=ACTIVATION_QUIET_MIN))
    pending_activation = bool(backup.get("activationPending"))
    if not to_send:
        # 没有待发送的，启动标记作废（上一轮认领的可能已被 API 线发出），
        # 下一批溢出重新走“先通知”流程。
        backup["activationPending"] = False
        send_now = False
    elif not already_active and not pending_activation:
        backup["activationPending"] = True
        send_now = False
        print("prepare: 备用首次启动，本轮只认领不发稿（先通知爸爸）",
              file=sys.stderr)
    else:
        send_now = True
    save_queue(args.queue, queue)
    print(json.dumps({"claimed": claimed, "toSend": to_send,
                      "sendNow": send_now,
                      "activationPending": bool(backup.get("activationPending")),
                      "enqueuedNew": added,
                      "pendingTotal": sum(1 for it in queue["items"]
                                          if it.get("status") == "pending"),
                      "dailyDone": queue["daily"]["done"],
                      "dailySent": queue["daily"].get("sent", 0),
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
               "sourceImage": q.get("image") or None, "sourceUrl": q.get("link") or None}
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


def cmd_sent(args):
    """发稿给噜妹后调用：把待发送的稿子标记已发送，更新 lastSentAt、
    清掉启动标记、累计今日已发送数。默认标记全部已认领未发送的；
    --qids 可只标记其中几篇。"""
    queue = load_queue(args.queue)
    now = datetime.now(timezone.utc)
    want = None
    if args.qids:
        want = {q.strip() for q in args.qids.split(",") if q.strip()}
    marked = []
    for it in queue["items"]:
        if it.get("status") != "claimed" or it.get("sentAt"):
            continue
        if want is not None and it.get("qid") not in want:
            continue
        it["sentAt"] = now_iso()
        marked.append(it["qid"])
    backup = queue.setdefault("backup", {})
    backup["lastSentAt"] = now_iso()
    backup["activationPending"] = False
    queue["daily"]["sent"] = queue["daily"].get("sent", 0) + len(marked)
    save_queue(args.queue, queue)
    print(json.dumps({"sent": marked,
                      "dailySent": queue["daily"].get("sent", 0),
                      "dailyCap": queue["daily"]["cap"]},
                     ensure_ascii=False, indent=1))
    return 0


def cmd_backup(args):
    """更新队列里的备用（噜妹）状态：ok=可发稿，paused=停发（她说没额度 /
    没回应 / 爸爸叫停时）。runner 读到 paused 就只入队、不认领、不发稿。
    只改 status/checkedAt/note，保留 activationPending/lastSentAt。"""
    queue = load_queue(args.queue)
    backup = queue.setdefault("backup", {})
    backup.update({"status": args.status, "checkedAt": now_iso(),
                   "note": args.note or ""})
    save_queue(args.queue, queue)
    print(json.dumps({"backup": queue["backup"]}, ensure_ascii=False, indent=1))
    return 0


def cmd_status(args):
    queue = load_queue(args.queue)
    counts = {}
    for it in queue["items"]:
        counts[it.get("status") or ""] = counts.get(it.get("status") or "", 0) + 1
    print(json.dumps({"daily": queue["daily"], "backup": queue.get("backup"),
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
    p.add_argument("--overflow-age-h", type=float, default=OVERFLOW_AGE_H,
                   help="RSS 首次见到超过该小时仍未发表才认领（默认 3）")
    p.set_defaults(fn=cmd_prepare)
    f = sub.add_parser("finish")
    f.add_argument("--articles", default=str(BASE / "articles.json"))
    f.add_argument("--queue", default=str(BASE / "muse-queue.json"))
    f.add_argument("--rewrites", required=True)
    f.set_defaults(fn=cmd_finish)
    q = sub.add_parser("backup")
    q.add_argument("--queue", default=str(BASE / "muse-queue.json"))
    q.add_argument("--status", choices=["ok", "paused"], default="ok")
    q.add_argument("--note", default="")
    q.set_defaults(fn=cmd_backup)
    n = sub.add_parser("sent")
    n.add_argument("--queue", default=str(BASE / "muse-queue.json"))
    n.add_argument("--qids", default="")
    n.set_defaults(fn=cmd_sent)
    s = sub.add_parser("status")
    s.add_argument("--queue", default=str(BASE / "muse-queue.json"))
    s.set_defaults(fn=cmd_status)
    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
