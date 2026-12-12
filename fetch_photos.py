#!/usr/bin/env python3
"""速報特集ニュース 公開站：CC 免费授权真实照片配图。

用 Openverse API（匿名）按文章主题搜图，只用 cc0/pdm/by/by-sa
（排除 nc/nd，可商用可裁剪），结果存 photos.json：
  {article_id(str): {url, credit, license, foreign_landing_url}}
已有记录不重复抓；同一图片 url 不重复用于多篇；抓不到留空，
build.py 对无照片文章继续用代码 SVG 配图。

用法: python3 fetch_photos.py   （失败不阻断发布，退出码恒为 0 除非数据损坏）
"""
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
ARTICLES = BASE / "articles.json"
PHOTOS = BASE / "photos.json"
API = "https://api.openverse.org/v1/images/"
ALLOWED_LICENSES = {"cc0", "pdm", "by", "by-sa"}
UA = {"User-Agent": "scgcnews/1.0 (https://scgcnews.com)"}
LICENSE_LABEL = {"cc0": "CC0", "pdm": "Public Domain", "by": "CC BY", "by-sa": "CC BY-SA"}

# 相关性门槛（2026-12-12 修复错配）：
# - 只看标题（titleJa）命中强主题词才配真实照片；导语命中不算，避免 digest 稿乱配。
# - 国家名/泛话题/分类兜底的城市泛图一律不配（如中俄稿配北京大学照片），退回代码 SVG。
# - 分类兜底仅当标题确属城市/街景类时才用城市图。
# 每条规则: (标题关键词, 英文搜索词, 照片标题/tags 须命中的核心词任一)
TOPIC_RULES = [
    (["株価", "日経平均", "株安", "米株", "ダウ", "円安", "利上げ", "東京市場", "アジア株"],
     "stock market chart", ["stock market", "stock exchange", "nikkei", "wall street", "stock chart", "market chart"]),
    (["野球", "本塁打", "投手", "巨人", "阪神", "西武", "オリックス", "ヤクルト"],
     "baseball stadium japan", ["baseball", "ballpark", "tokyo dome", "dodger stadium"]),
    (["サッカー", "Jリーグ"], "soccer stadium", ["soccer", "football", "stadium"]),
    (["音楽", "紅白", "歌手", "アルバム", "コンサート", "音楽特番", "音楽界"],
     "concert stage lights", ["concert", "stage lights", "music", "microphone"]),
    (["映画", "ドラマ", "俳優", "女優"], "cinema movie theater", ["cinema", "movie", "film", "theater", "theatre"]),
    (["選挙", "国会", "参院", "衆院", "法案", "内閣", "自民党", "首相", "政局", "防衛費", "防衛増税", "増税"],
     "japan parliament tokyo", ["parliament", "diet building", "national diet"]),
    (["台風", "豪雨"], "typhoon storm clouds", ["typhoon", "storm", "cloud", "hurricane"]),
    (["地震", "津波"], "earthquake damage", ["earthquake", "damage", "rubble"]),
    (["半導体", "データセンター"], "semiconductor chip technology", ["semiconductor", "chip", "circuit", "technology"]),
    (["登山", "雪山"], "snow mountain japan", ["mountain", "snow", "alps", "fuji"]),
    (["桜", "花見"], "cherry blossom japan", ["cherry", "blossom", "sakura"]),
    (["寒波"], "snow winter japan", ["snow", "winter"]),
    (["火災"], "fire flames", ["fire", "flame", "burning"]),
    (["ミサイル", "自衛隊"], "military defense japan", ["military", "missile", "defense", "navy", "aircraft", "ship"]),
    (["巡礼", "ベツレヘム"], "bethlehem church", ["nativity", "bethlehem, palestine", "bethlehem palestine", "west bank"]),
    (["湖", "五輪"], "great salt lake utah", ["lake", "salt", "utah"]),
]
# 标题确属城市/街景才允许的分类兜底
CITY_KEYWORDS = ["街", "都市", "東京", "大阪", "京都", "渋谷", "新宿", "駅前", "繁華街", "スカイライン", "街並み"]
CITY_QUERY = ("tokyo city street", ["tokyo", "city", "street", "skyline", "shibuya", "shinjuku"])
EXCLUDE_TITLE_TERMS = ["gold", "kernel", "premiere", "maritime", "piccadilly",
                       "business card", "virginia", "soccer", "football"]
# 混合 digest 稿不配真实照片（主题不单一，硬配必错）
DIGEST_MARKERS = ["コメント欄", "コメント集まる", "関心", "話題相次ぐ", "話題を振り返る",
                  "速報相次ぐ", "動き相次ぐ", "主な動き", "注目話題", "一覧", "並ぶ"]


def query_for(article):
    """返回 (搜索词, 核心词列表) 或 None（不配真实照片，退回代码 SVG）。只看标题。"""
    title = article.get("titleJa") or ""
    for keywords, query, core in TOPIC_RULES:
        if any(k in title for k in keywords):
            # digest 稿即使命中强主题也只在主题词出现在标题前半（主主题）时才配
            if any(m in title for m in DIGEST_MARKERS):
                head = title.split("、")[0].split("，")[0]
                if not any(k in head for k in keywords):
                    continue
            return query, core
    if any(k in title for k in CITY_KEYWORDS):
        return CITY_QUERY
    return None


def http_json(url, timeout=30):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def search(query, page=1):
    """Openverse 搜索，失败重试 ≤2 次。返回 results 列表。"""
    params = urllib.parse.urlencode({
        "q": query,
        "license": "cc0,pdm,by,by-sa",
        "license_type": "all",
        "filter_dead": "false",
        "page_size": 20,
        "page": page,
    })
    last_err = None
    for attempt in range(3):
        try:
            data = http_json(f"{API}?{params}")
            return data.get("results") or []
        except Exception as e:  # noqa: BLE001
            last_err = e
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
    print(f"  ! search failed q={query!r}: {last_err}", file=sys.stderr)
    return []


def url_ok(url):
    """直链可达校验：HEAD 200 且 content-type 为 image；405 时用 Range GET 兜底。"""
    for method, extra in (("HEAD", {}), ("GET", {"Range": "bytes=0-0"})):
        try:
            req = urllib.request.Request(url, headers={**UA, **extra}, method=method)
            with urllib.request.urlopen(req, timeout=15) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if resp.status in (200, 206) and ctype.startswith("image"):
                    return True
                if method == "HEAD" and resp.status == 405:
                    continue
                return False
        except urllib.error.HTTPError as e:
            if method == "HEAD" and e.code in (403, 405, 501):
                continue
            return False
        except Exception:  # noqa: BLE001
            if method == "HEAD":
                continue
            return False
    return False


def pick(results, used_urls, core_terms=()):
    """优先宽图、license 合规、未用过、直链可达，且照片标题/tags 命中核心词。"""
    candidates = []
    for r in results:
        lic = (r.get("license") or "").lower()
        url = r.get("url") or ""
        if lic not in ALLOWED_LICENSES or not url or url in used_urls:
            continue
        if not url.lower().startswith("https://"):
            continue
        if ".svg" in url.lower():  # 只要真实照片，不要矢量图表
            continue
        if core_terms:
            # 只认照片标题命中核心词（tags 太宽，kernel/电影首映都曾靠 tags 混进来）
            hay = (r.get("title") or "").lower()
            if not any(term in hay for term in core_terms):
                continue
            if any(x in hay and x not in core_terms for x in EXCLUDE_TITLE_TERMS):
                continue
        w, h = r.get("width") or 0, r.get("height") or 0
        wide = 1 if w and h and w > h else 0
        big = 1 if w >= 800 else 0
        candidates.append((wide, big, w, r))
    candidates.sort(key=lambda t: (t[0], t[1], t[2]), reverse=True)
    for _, _, _, r in candidates[:20]:
        if url_ok(r["url"]):
            return r
        time.sleep(0.5)
    return None


def main():
    data = json.loads(ARTICLES.read_text(encoding="utf-8"))
    articles = data["articles"] if isinstance(data, dict) else data
    photos = {}
    if PHOTOS.exists():
        try:
            photos = json.loads(PHOTOS.read_text(encoding="utf-8"))
        except Exception:
            photos = {}
    # 复核现有记录：按新门槛不该配图、或搜索主题已变的，剔除（宁缺毋滥）
    pruned = 0
    for a in articles:
        rec = photos.get(str(a.get("id")))
        if not rec:
            continue
        q = query_for(a)
        title_ok = bool(q) and any(t in (rec.get("photo_title") or "").lower() for t in q[1]) \
            and not any(x in (rec.get("photo_title") or "").lower() and x not in q[1]
                        for x in EXCLUDE_TITLE_TERMS)
        if q is None or rec.get("query") != q[0] or not title_ok:
            # 无主题不配；旧记录无 query/photo_title 无法验证相关性（如支持率急落误配金价图、
            # 中俄稿配北京大学），一律剔除后按新门槛重配，配不到退回代码 SVG
            del photos[str(a["id"])]
            pruned += 1
    if pruned:
        print(f"pruned irrelevant photos: {pruned}")
    used_urls = {v.get("url") for v in photos.values() if isinstance(v, dict)}
    todo = [a for a in articles if str(a.get("id")) not in photos]
    print(f"articles={len(articles)} already={len(photos)} todo={len(todo)}")

    # 按搜索词分组，同词只查 API 一次（池子不够再翻页），间隔 ≥1s
    pools = {}   # query -> [results]
    pages = {}   # query -> next page to fetch
    added = 0
    for article in todo:
        q = query_for(article)
        if q is None:
            print(f"  - id={article['id']} title={article.get('titleJa','')[:30]!r}: no strong topic (fallback SVG)")
            continue
        query, core = q
        chosen = None
        for _ in range(3):  # 当前池 → 翻页最多 2 次
            if query not in pools:
                pools[query] = search(query, pages.get(query, 1))
                pages[query] = pages.get(query, 1) + 1
                time.sleep(1.1)
            chosen = pick(pools[query], used_urls, core)
            if chosen:
                break
            pools.pop(query, None)  # 池子用尽/全不可达，翻下一页
        if not chosen:
            print(f"  - id={article['id']} q={query!r}: no photo (fallback SVG)")
            continue
        lic = (chosen.get("license") or "").lower()
        version = chosen.get("license_version") or ""
        label = LICENSE_LABEL.get(lic, lic.upper())
        if version and lic in ("by", "by-sa"):
            label = f"{label} {version}"
        creator = chosen.get("creator") or "Unknown"
        photos[str(article["id"])] = {
            "url": chosen["url"],
            "credit": f"撮影: {creator} / {label} via Openverse",
            "license": lic,
            "foreign_landing_url": chosen.get("foreign_landing_url") or "",
            "query": query,
            "photo_title": chosen.get("title") or "",
        }
        used_urls.add(chosen["url"])
        added += 1
        print(f"  + id={article['id']} q={query!r} license={lic} {chosen['url'][:80]}")

    PHOTOS.write_text(json.dumps(photos, ensure_ascii=False, indent=1), encoding="utf-8")
    covered = sum(1 for a in articles if str(a.get("id")) in photos)
    print(f"done: added={added} coverage={covered}/{len(articles)} -> {PHOTOS}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001 - 配图失败不阻断发布
        print(f"fetch_photos failed (non-blocking): {e}", file=sys.stderr)
        sys.exit(0)
