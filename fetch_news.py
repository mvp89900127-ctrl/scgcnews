#!/usr/bin/env python3
"""scgcnews.com GitHub Actions 流水线：取材（fetch）。

从日本新闻站的 RSS 取标题+摘要+链接，只做改写输入：
- 不搬运原文、不下载正文、不留出处链接（改写后的文章不标注来源）。
- 每类每轮查 3 家（按小时轮换，避免总盯同一家）。
- 去重：与现有 articles.json 比对，日文标题二元组 Jaccard >= 0.13 判同主题；
  48 小时内同主题拦截；本轮内也去重。
- 每轮新增 <= 8 篇，每类保底 1 篇（该类有新稿时），保留最近 60 篇由 rewrite.py 落盘。

只用标准库（urllib + xml.etree），Actions 里无需 pip 安装。
失败的源只记日志、不阻断整轮；某类 3 家全挂时用 Google News 搜索 RSS 兜底。

用法:
  python3 fetch_news.py [--articles articles.json] [--out raw_items.json]
                        [--max-new 8] [--hours 48]
退出码恒为 0（无新稿也是正常情况）；真正的错误打到 stderr。
"""
import argparse
import html as html_mod
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"}

# ---------------------------------------------------------------- 取材池
# 每类一个源列表；每轮按“小时数 % len(池)”滑动取连续 3 家轮换。
# RSS 地址是各站公开的 feed；个别站在某些出口会 403/404/429，
# fetch 时逐个容错，3 家全挂则走同类的 Google News 搜索 RSS 兜底。
# 分类键与 build.py 的 CATEGORIES 一致。
SOURCES = {
    "domestic": [
        ("NHK社会", "https://www3.nhk.or.jp/rss/news/cat1.xml"),
        ("Yahoo!ニュース国内", "https://news.yahoo.co.jp/rss/topics/domestic.xml"),
        ("朝日新聞", "https://www.asahi.com/rss/asahi/newsheadlines.rdf"),
        ("毎日新聞", "https://mainichi.jp/rss/etc/mainichi-flash.rss"),
        ("共同通信", "https://www.kyodo.co.jp/rss/"),
        ("時事通信", "https://www.jiji.com/rss/ranking.rdf"),
        ("読売新聞", "https://www.yomiuri.co.jp/rss/all.xml"),
        ("産経新聞", "https://www.sankei.com/rss/news/flash.xml"),
        ("livedoorニュース国内", "https://news.livedoor.com/rss/summary/52.xml"),
        ("TBS NEWS DIG", "https://newsdig.tbs.co.jp/rss/index.xml"),
        ("日テレNEWS", "https://news.ntv.co.jp/rss/index.xml"),
        ("テレ朝news", "https://news.tv-asahi.co.jp/rss/index.rdf"),
        ("FNNプライムオンライン", "https://www.fnn.jp/rss/news"),
    ],
    "world": [
        ("NHK国際", "https://www3.nhk.or.jp/rss/news/cat6.xml"),
        ("Yahoo!ニュース国際", "https://news.yahoo.co.jp/rss/topics/world.xml"),
        ("朝日新聞", "https://www.asahi.com/rss/asahi/newsheadlines.rdf"),
        ("毎日新聞", "https://mainichi.jp/rss/etc/mainichi-flash.rss"),
        ("共同通信", "https://www.kyodo.co.jp/rss/"),
        ("Newsweek日本版", "https://www.newsweekjapan.jp/rss"),
        ("文春オンライン", "https://bunshun.jp/rss/news"),
        ("MSNニュース", "https://www.msn.com/ja-jp/news/rss"),
    ],
    "economy": [
        ("NHK経済", "https://www3.nhk.or.jp/rss/news/cat5.xml"),
        ("Yahoo!ニュース経済", "https://news.yahoo.co.jp/rss/topics/business.xml"),
        ("Yahoo!ファイナンス", "https://news.yahoo.co.jp/rss/topics/business.xml"),
        ("ITmedia", "https://rss.itmedia.co.jp/rss/2.0/news_bursts.xml"),
        ("東洋経済", "https://toyokeizai.net/list/feed/rss"),
        ("ダイヤモンド", "https://diamond.jp/rss/diamond.xml"),
        ("日経新聞", "https://www.nikkei.com/rss/news.rdf"),
        ("NewsPicks", "https://newspicks.com/feed"),
        ("CNET Japan", "https://japan.cnet.com/rss/index.rdf"),
        ("Impress Watch", "https://www.watch.impress.co.jp/rss.xml"),
    ],
    "sports": [
        ("NHKスポーツ", "https://www3.nhk.or.jp/rss/news/cat2.xml"),
        ("Yahoo!ニューススポーツ", "https://news.yahoo.co.jp/rss/topics/sports.xml"),
        ("日刊スポーツ", "https://www.nikkansports.com/rss/index.rdf"),
        ("スポーツ報知", "https://hochi.news/rss/index.rdf"),
        ("livedoorニューススポーツ", "https://news.livedoor.com/rss/summary/54.xml"),
        ("DAZN", "https://www.dazn.com/ja-JP/news/rss"),
    ],
    "entertainment": [
        ("NHKエンタメ", "https://www3.nhk.or.jp/rss/news/cat3.xml"),
        ("Yahoo!ニュースエンタメ", "https://news.yahoo.co.jp/rss/topics/entertainment.xml"),
        ("livedoorニュース芸能", "https://news.livedoor.com/rss/summary/56.xml"),
        ("ORICON NEWS", "https://www.oricon.co.jp/rss/news/"),
        ("モデルプレス", "https://mdpr.jp/rss/"),
        ("映画.com", "https://eiga.com/rss/"),
        ("音楽ナタリー", "https://natalie.mu/music/news/rss"),
    ],
    "trend": [
        ("Yahoo!ニュース トピックス", "https://news.yahoo.co.jp/rss/topics/top-picks.xml"),
        ("Yahoo!ニュース IT", "https://news.yahoo.co.jp/rss/topics/it.xml"),
        ("livedoorニュース IT", "https://news.livedoor.com/rss/summary/60.xml"),
        ("livedoorニュース トピックス", "https://news.livedoor.com/topics/rss/top.xml"),
        ("ITmedia", "https://rss.itmedia.co.jp/rss/2.0/news_bursts.xml"),
        ("TBS NEWS DIG", "https://newsdig.tbs.co.jp/rss/index.xml"),
    ],
}
CAT_ORDER = ["domestic", "world", "economy", "sports", "entertainment", "trend"]

# Google News 搜索 RSS 兜底（某类 3 家全挂时用；聚合多家标题摘要）
GN_FALLBACK = {
    "domestic": "日本 国内 ニュース",
    "world": "国際 ニュース",
    "economy": "経済 日経平均 株価",
    "sports": "スポーツ 野球 サッカー",
    "entertainment": "芸能 映画 音楽",
    "trend": "トレンド 話題 SNS",
}


# ---------------------------------------------------------------- 工具
def clean(text):
    if not text:
        return ""
    text = html_mod.unescape(text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def fetch_rss(url, timeout=20):
    """取一个 RSS，返回 [(title, summary, link, published_dt|None)]。失败返回 []。"""
    req = urllib.request.Request(url, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except Exception as e:  # noqa: BLE001 - 单源失败只记日志
        print(f"  ! fetch failed: {url} ({type(e).__name__}: {e})", file=sys.stderr)
        return []
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as e:
        print(f"  ! parse failed: {url} ({e})", file=sys.stderr)
        return []
    def _local(tag):
        return tag.rsplit("}", 1)[-1] if "}" in tag else tag

    def _child_text(el, names):
        for ch in el:
            if _local(ch.tag) in names:
                return ch.text or ""
        return ""

    items = []
    for el in root.iter():
        if _local(el.tag) != "item":
            continue
        title = clean(_child_text(el, ("title",)))
        desc = clean(_child_text(el, ("description", "encoded")))
        link = _child_text(el, ("link",)).strip()
        if not title or not link:
            continue
        # 摘要截到 300 字，只作改写输入，不搬运
        if len(desc) > 300:
            desc = desc[:300] + "…"
        pub = None
        for tag in ("pubDate", "date"):
            raw_dt = _child_text(el, (tag,))
            if raw_dt:
                try:
                    pub = datetime.strptime(raw_dt.strip(), "%a, %d %b %Y %H:%M:%S %z")
                    break
                except ValueError:
                    try:
                        pub = datetime.fromisoformat(raw_dt.strip().replace("Z", "+00:00"))
                        break
                    except ValueError:
                        pass
        items.append({"title": title, "summary": desc, "link": link,
                      "published": pub.isoformat() if pub else None})
    return items


def title_grams(title):
    t = re.sub(r"[\s　、。・「」『』【】()（）:：/／\-ー…,.!?！？0-9０-９%]", "", title or "")
    return {t[i:i + 2] for i in range(len(t) - 1)}


def same_story(title_a, title_b, threshold=0.13):
    """与 build.py 的展示层去重同一阈值：日文标题二元组 Jaccard >= 0.13 判同主题。"""
    ga, gb = title_grams(title_a), title_grams(title_b)
    if not ga or not gb:
        return False
    return len(ga & gb) / len(ga | gb) >= threshold


def load_existing(path):
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data["articles"] if isinstance(data, dict) else data
    except Exception as e:  # noqa: BLE001
        print(f"! existing articles unreadable: {e}", file=sys.stderr)
        return []


# ---------------------------------------------------------------- 主流程
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--articles", default=str(BASE / "articles.json"))
    ap.add_argument("--out", default=str(BASE / "raw_items.json"))
    ap.add_argument("--max-new", type=int, default=8)
    ap.add_argument("--hours", type=int, default=48, help="同主题拦截窗口（小时）")
    ap.add_argument("--per-source", type=int, default=6, help="每家源最多取几条")
    args = ap.parse_args()

    existing = load_existing(Path(args.articles))
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=args.hours)
    # 48h 内已有文章的标题（只拦近 48h 的同主题；更早的同主题可再发新角度）
    recent_titles = []
    for a in existing:
        try:
            dt = datetime.fromisoformat(str(a.get("publishedAt")).replace("Z", "+00:00"))
        except Exception:  # noqa: BLE001
            continue
        if dt >= cutoff:
            recent_titles.append(a.get("titleJa") or "")
    seen_links = {}  # category -> set(link)：综合 feed 进多个类时不互相抢链接

    hour = now.astimezone(timezone(timedelta(hours=9))).hour
    per_cat = {}   # category -> [候选]
    report = {}
    for cat in CAT_ORDER:
        pool = SOURCES[cat]
        start = hour % len(pool)
        chosen_sources = [pool[(start + i) % len(pool)] for i in range(3)]
        cands, ok_sources = [], []
        for name, url in chosen_sources:
            items = fetch_rss(url)
            time.sleep(0.5)
            if items:
                ok_sources.append(name)
                for it in items[: args.per_source]:
                    if it["link"] in seen_links.setdefault(cat, set()):
                        continue
                    seen_links[cat].add(it["link"])
                    cands.append({**it, "category": cat, "source": name})
            else:
                print(f"  - {cat}: {name} 无可用条目", file=sys.stderr)
        if not ok_sources:
            # 兜底：Google News 搜索 RSS
            q = urllib.parse.quote(GN_FALLBACK[cat])
            gn = f"https://news.google.com/rss/search?q={q}&hl=ja&gl=JP&ceid=JP:ja"
            items = fetch_rss(gn)
            time.sleep(0.5)
            if items:
                ok_sources.append("Google News(兜底)")
                for it in items[: args.per_source]:
                    if it["link"] in seen_links.setdefault(cat, set()):
                        continue
                    seen_links[cat].add(it["link"])
                    cands.append({**it, "category": cat, "source": "Google News"})
        # 类内去重：与 48h 内已有标题同主题的拦掉；本轮内同主题只留第一条
        kept = []
        for it in cands:
            if any(same_story(it["title"], t) for t in recent_titles):
                continue
            if any(same_story(it["title"], k["title"]) for k in kept):
                continue
            kept.append(it)
        per_cat[cat] = kept
        report[cat] = {"sources_ok": ok_sources, "candidates": len(kept)}

    # 配额：每类保底 1 篇（有候选时），其余名额按发布时间新→旧补满，总数 <= max-new。
    # 选入时即做跨类同主题拦截：某类的首选若与已选同主题，顺延取该类下一候选，
    # 保证保底不被“先选的同主题稿”吃掉。
    def _pick(pool):
        for it in list(pool):
            if any(same_story(it["title"], f["title"]) for f in selected):
                continue
            pool.remove(it)
            selected.append(it)
            return True
        return False

    selected = []
    for cat in CAT_ORDER:
        if len(selected) < args.max_new:
            _pick(per_cat[cat])
    rest = [it for cat in CAT_ORDER for it in per_cat[cat]]
    rest.sort(key=lambda it: it.get("published") or "", reverse=True)
    for it in rest:
        if len(selected) >= args.max_new:
            break
        if any(same_story(it["title"], f["title"]) for f in selected):
            continue
        selected.append(it)
    final = selected

    Path(args.out).write_text(
        json.dumps({"fetchedAt": now.isoformat(), "items": final},
                   ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"fetch done: {len(final)} new items -> {args.out}")
    for cat in CAT_ORDER:
        r = report[cat]
        print(f"  {cat}: sources={r['sources_ok']} candidates={r['candidates']}")
    for it in final:
        print(f"  + [{it['category']}] {it['title'][:40]} ({it['source']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
