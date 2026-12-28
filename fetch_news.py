#!/usr/bin/env python3
"""scgcnews.com GitHub Actions 流水线：取材（fetch）。

从日本新闻站的 RSS 取标题+摘要+链接，只做改写输入：
- 不搬运原文、不下载正文、不留出处链接（改写后的文章不标注来源）。
- 配图：优先取原新闻自带图（RSS 的 media:thumbnail/content/enclosure，
  没有的对入选文章抓原页 og:image），只把图片 URL 存进 raw_items.json，
  由 rewrite.py 转存 articles.json 的 sourceImage 字段；尺寸核验在
  fetch_photos.py 做（真实尺寸 >=1600 才采用），取不到图绝不阻断。
- 每类每轮查 3 家（按小时轮换，避免总盯同一家）。
- 去重：与现有 articles.json 比对，日文标题二元组 Jaccard >= 0.13 判同主题；
  48 小时内同主题拦截；本轮内也去重。
- 每轮新增 <= 8 篇，保底名额按小时在 11 个分类间轮换（固定顺序会让
  排在后面的分类总吃不到保底），保留最近 60 篇由 rewrite.py 落盘。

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
    # 新增必备板块（2026-12-13）：政治/社会/科技/天气/股市财经。
    # 分类键与 build.py 的 CATEGORIES 一致；旧稿在展示层用关键词映射兜底。
    "politics": [
        ("NHK政治", "https://www3.nhk.or.jp/rss/news/cat4.xml"),
        ("共同通信", "https://www.kyodo.co.jp/rss/"),
        ("時事通信", "https://www.jiji.com/rss/ranking.rdf"),
        ("TBS NEWS DIG", "https://newsdig.tbs.co.jp/rss/index.xml"),
        ("日テレNEWS", "https://news.ntv.co.jp/rss/index.xml"),
    ],
    "society": [
        ("NHK社会", "https://www3.nhk.or.jp/rss/news/cat1.xml"),
        ("Yahoo!ニュース国内", "https://news.yahoo.co.jp/rss/topics/domestic.xml"),
        ("livedoorニュース国内", "https://news.livedoor.com/rss/summary/52.xml"),
        ("TBS NEWS DIG", "https://newsdig.tbs.co.jp/rss/index.xml"),
        ("FNNプライムオンライン", "https://www.fnn.jp/rss/news"),
    ],
    "tech": [
        ("ITmedia", "https://rss.itmedia.co.jp/rss/2.0/news_bursts.xml"),
        ("CNET Japan", "https://japan.cnet.com/rss/index.rdf"),
        ("Impress Watch", "https://www.watch.impress.co.jp/rss.xml"),
        ("Yahoo!ニュース IT", "https://news.yahoo.co.jp/rss/topics/it.xml"),
        ("livedoorニュース IT", "https://news.livedoor.com/rss/summary/60.xml"),
    ],
    "weather": [
        ("NHK科学・医療", "https://www3.nhk.or.jp/rss/news/cat7.xml"),
        ("Yahoo!ニュース科学", "https://news.yahoo.co.jp/rss/topics/science.xml"),
        ("NHK社会", "https://www3.nhk.or.jp/rss/news/cat1.xml"),
        ("Yahoo!ニュース トピックス", "https://news.yahoo.co.jp/rss/topics/top-picks.xml"),
        ("livedoorニュース国内", "https://news.livedoor.com/rss/summary/52.xml"),
    ],
    "finance": [
        ("日経新聞", "https://www.nikkei.com/rss/news.rdf"),
        ("Yahoo!ファイナンス", "https://news.yahoo.co.jp/rss/topics/business.xml"),
        ("NHK経済", "https://www3.nhk.or.jp/rss/news/cat5.xml"),
        ("東洋経済", "https://toyokeizai.net/list/feed/rss"),
        ("ダイヤモンド", "https://diamond.jp/rss/diamond.xml"),
    ],
}
CAT_ORDER = ["domestic", "world", "economy", "sports", "entertainment", "trend",
             "politics", "society", "tech", "weather", "finance"]

# ---------------------------------------------------------------- 分类纠错
# 综合 feed（如朝日/毎日/共同的综合头条、MSN、Newsweek）会把国内新闻
# 混进 world 类。world 类稿件若命中强国内信号、且无涉外主体信号，
# 纠正为 domestic。只做 world -> domestic 单向纠正，不动其他类。
DOMESTIC_SIGNALS = (
    # 都道府县 / 主要城市 / 国内地名
    "北海道", "青森", "岩手", "宮城", "秋田", "山形", "福島", "茨城", "栃木",
    "群馬", "埼玉", "千葉", "東京", "神奈川", "新潟", "富山", "石川", "福井",
    "山梨", "長野", "岐阜", "静岡", "愛知", "三重", "滋賀", "京都", "大阪",
    "兵庫", "奈良", "和歌山", "鳥取", "島根", "岡山", "広島", "山口", "徳島",
    "香川", "愛媛", "高知", "福岡", "佐賀", "長崎", "熊本", "大分", "宮崎",
    "鹿児島", "沖縄", "那覇", "横浜", "名古屋", "神戸", "仙台", "札幌",
    "新宿", "渋谷", "多摩", "妙義山", "富士山",
    # 国内机构 / 国内事件
    "国内", "首相", "国会", "衆院", "参院", "自民党", "立憲民主党", "警察",
    "逮捕", "裁判", "検察", "都知事", "市役所", "県警", "警視庁",
    "新幹線", "モノレール", "JR", "国内線", "日本国内", "文部科学省",
    "厚生労働省", "防衛省", "総務省", "経済産業省", "国土交通省",
)
FOREIGN_VETO = (
    # 涉外主体出现时不纠正：双边/国际议题仍属 world
    "日韓", "日中", "日米", "日欧", "日EU", "国際", "海外", "世界",
    "米国", "アメリカ", "中国", "韓国", "北朝鮮", "ロシア", "ウクライナ",
    "欧州", "EU", "トランプ", "バイデン", "NATO", "イスラエル",
    "パレスチナ", "イラン", "台湾", "香港", "北京", "上海", "福州",
    "ソウル", "ニューヨーク", "ロンドン", "パリ", "外交", "関税",
    "首脳会談", "外相",
    "米映画", "米政権", "米政府", "米軍", "米大統領", "米議会",
    "米経済", "米大リーグ", "米中", "米韓", "米欧",
    "フランス", "ドイツ", "イギリス", "英国", "イタリア", "スペイン",
    "カナダ", "オーストラリア", "インド", "ブラジル", "メキシコ",
    "トルコ", "エジプト", "オランダ", "スイス", "スウェーデン",
    "ノルウェー", "フィンランド", "デンマーク", "ポーランド",
    "ギリシャ", "オーストリア", "ベルギー", "ハリウッド",
    "アカデミー賞", "カンヌ", "ベネチア", "ベルリン映画祭",
)
# 日本国内文化/演艺/体育专属题材：无涉外信号时，world 类稿件纠回 domestic
JAPAN_CULTURE = (
    "主演", "映画", "ドラマ", "舞台", "コンサート", "ライブ", "歌手",
    "俳優", "女優", "アイドル", "漫画", "アニメ", "芸能", "歌舞伎",
    "落語", "相撲", "大相撲", "将棋", "囲碁", "高校野球", "甲子園",
    "Jリーグ", "プロ野球", "宝塚", "劇団",
)


def reclassify_category(title, summary, category):
    """world 类稿件的国内信号纠错；其他类原样返回。"""
    if category != "world":
        return category
    text = f"{title or ''} {summary or ''}"
    if any(v in text for v in FOREIGN_VETO):
        return category
    if any(s in text for s in DOMESTIC_SIGNALS):
        return "domestic"
    if any(s in text for s in JAPAN_CULTURE):
        return "domestic"
    return category


# Google News 搜索 RSS 兜底（某类 3 家全挂时用；聚合多家标题摘要）
GN_FALLBACK = {
    "domestic": "日本 国内 ニュース",
    "world": "国際 ニュース",
    "economy": "経済 日経平均 株価",
    "sports": "スポーツ 野球 サッカー",
    "entertainment": "芸能 映画 音楽",
    "trend": "トレンド 話題 SNS",
    "politics": "国会 首相 内閣 選挙",
    "society": "社会 事件 事故 教育 医療",
    "tech": "テクノロジー AI 半導体",
    "weather": "天気予報 台風 豪雨 気温",
    "finance": "株価 日経平均 円相場",
}


# ---------------------------------------------------------------- 工具
def clean(text):
    if not text:
        return ""
    text = html_mod.unescape(text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _item_image(el):
    """RSS 自带图：media:thumbnail / media:content / enclosure（image/*）。
    只要 URL；尺寸核验在 fetch_photos.py 做（不信元数据尺寸）。"""
    for ch in el.iter():
        if ch is el:
            continue
        name = ch.tag.rsplit("}", 1)[-1] if "}" in ch.tag else ch.tag
        if name == "thumbnail":
            u = (ch.get("url") or "").strip()
            if u:
                return u
        elif name == "content":
            u = (ch.get("url") or "").strip()
            medium = (ch.get("medium") or "").lower()
            ctype = (ch.get("type") or "").lower()
            if u and (medium == "image" or ctype.startswith("image/")
                     or (not medium and not ctype)):
                return u
        elif name == "enclosure":
            u = (ch.get("url") or "").strip()
            if u and (ch.get("type") or "").lower().startswith("image/"):
                return u
    return ""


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
        image = _item_image(el)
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
        item = {"title": title, "summary": desc, "link": link,
                "published": pub.isoformat() if pub else None}
        if image:
            item["image"] = image
        items.append(item)
    return items


def fetch_og_image(url, timeout=8):
    """抓原文章页读 og:image（twitter:image 备选）。失败返回 ""。
    只取 URL，不下载图片本身；尺寸核验在 fetch_photos.py 做。
    Yahoo 画像 CDN 的 ?exp= 是限时参数，去掉后仍可访问，去掉避免图片几小时后失效。"""
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "html" not in ctype:
                return ""
            raw = resp.read(300_000)
    except Exception:  # noqa: BLE001 - 取不到图就当没有，绝不阻断
        return ""
    try:
        text = raw.decode("utf-8", errors="ignore")
    except Exception:  # noqa: BLE001
        return ""
    m = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
                  text, re.I)
    if not m:
        m = re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
                      text, re.I)
    if not m:
        m = re.search(r'<meta[^>]+name=["\']twitter:image["\'][^>]+content=["\']([^"\']+)["\']',
                      text, re.I)
    if not m:
        m = re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']twitter:image["\']',
                      text, re.I)
    if not m:
        return ""
    img = html_mod.unescape(m.group(1)).strip()
    if not img.lower().startswith("https://"):
        img = urllib.parse.urljoin(url, img)
        if not img.lower().startswith("https://"):
            return ""
    try:
        parts = urllib.parse.urlparse(img)
        if "yimg.jp" in (parts.netloc or ""):
            qs = [(k, v) for k, v in
                  urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
                  if k != "exp"]
            img = urllib.parse.urlunparse(parts._replace(
                query=urllib.parse.urlencode(qs)))
    except Exception:  # noqa: BLE001 - 参数处理失败就用原 URL
        pass
    return img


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


def load_muse_blocked_links(path, now):
    """Muse 改写线认领去重：读仓库里的 muse-queue.json，返回本轮应跳过的链接集合。
    只拦两类：claimed 且认领未满 90 分钟（Muse 正在改，别抢）；done 且
    48 小时内完成（已发，别重复）。dropped 的 Muse 不再重试，但 API 线
    可以接手，所以不拦。文件不存在/读坏时返回空集，绝不阻断取材。
    （2026-12-28 Muse token 改写线新增；队列文件由 Muse 定时任务维护。）"""
    blocked = set()
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return blocked
    for it in data.get("items", []) or []:
        link = (it.get("link") or "").strip()
        if not link:
            continue
        status = it.get("status") or ""
        ts = it.get("claimedAt") if status == "claimed" else it.get("finishedAt")
        try:
            dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00")) if ts else None
        except Exception:  # noqa: BLE001
            dt = None
        if status == "claimed" and dt and (now - dt) < timedelta(minutes=90):
            blocked.add(link)
        elif status == "done" and dt and (now - dt) < timedelta(hours=48):
            blocked.add(link)
    return blocked


# ---------------------------------------------------------------- 主流程
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--articles", default=str(BASE / "articles.json"))
    ap.add_argument("--out", default=str(BASE / "raw_items.json"))
    ap.add_argument("--max-new", type=int, default=8)
    ap.add_argument("--hours", type=int, default=48, help="同主题拦截窗口（小时）")
    ap.add_argument("--per-source", type=int, default=6, help="每家源最多取几条")
    ap.add_argument("--queue", default=str(BASE / "muse-queue.json"),
                    help="Muse 改写线队列文件（存在时跳过已认领/已发链接；不存在则忽略）")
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
    # Muse 改写线认领去重：跳过 Muse 正在改 / 刚改完的链接，避免两边重复改同一篇。
    blocked_links = load_muse_blocked_links(Path(args.queue), now)
    if blocked_links:
        print(f"  muse-queue: 跳过 {len(blocked_links)} 条已认领/已发链接", file=sys.stderr)

    hour = now.astimezone(timezone(timedelta(hours=9))).hour
    per_cat = {}   # category -> [候选]
    reclassified = []  # world -> domestic 纠正后暂存的稿件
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
                    if it["link"] in blocked_links:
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
                    if it["link"] in blocked_links:
                        continue
                    seen_links[cat].add(it["link"])
                    cands.append({**it, "category": cat, "source": "Google News"})
        # 分类纠错：综合 feed 混进 world 类的国内新闻纠回 domestic；
        # domestic 类已先处理，纠正的稿件暂存、循环结束后再并入 domestic 池
        moved = []
        for it in cands:
            fixed = reclassify_category(it["title"], it.get("summary") or "", cat)
            if fixed != cat:
                print(f"  ~ reclassify [{cat} -> {fixed}] {it['title'][:36]}",
                      file=sys.stderr)
                it["category"] = fixed
                moved.append(it)
        for it in moved:
            cands.remove(it)
            reclassified.append(it)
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

    # 纠正的稿件并入 domestic 池（与 domestic 已有候选 + 48h 标题去重）
    for it in reclassified:
        if any(same_story(it["title"], t) for t in recent_titles):
            continue
        if any(same_story(it["title"], k["title"]) for k in per_cat.get("domestic", [])):
            continue
        per_cat.setdefault("domestic", []).append(it)
        report["domestic"]["candidates"] += 1

    # 配额：保底名额按小时在 11 类间轮换（每轮最多 8 篇，固定顺序会让
    # 排在后面的分类总吃不到保底）。选入时即做跨类同主题拦截：某类的首选
    # 若与已选同主题，顺延取该类下一候选，保证保底不被“先选的同主题稿”吃掉。
    def _pick(pool):
        for it in list(pool):
            if any(same_story(it["title"], f["title"]) for f in selected):
                continue
            pool.remove(it)
            selected.append(it)
            return True
        return False

    rot = hour % len(CAT_ORDER)
    order = CAT_ORDER[rot:] + CAT_ORDER[:rot]
    selected = []
    for cat in order:
        if len(selected) < args.max_new:
            _pick(per_cat[cat])
    rest = [it for cat in order for it in per_cat[cat]]
    rest.sort(key=lambda it: it.get("published") or "", reverse=True)
    for it in rest:
        if len(selected) >= args.max_new:
            break
        if any(same_story(it["title"], f["title"]) for f in selected):
            continue
        selected.append(it)
    final = selected

    # 原图兜底：RSS 没给图的入选文章，逐个抓原页面读 og:image（twitter:image 备选）。
    # 只对本轮最终入选的 <=8 篇做，不逐条抓全部 RSS；失败就当没有图，绝不阻断。
    for it in final:
        if it.get("image"):
            continue
        img = fetch_og_image(it["link"])
        if img:
            it["image"] = img
        time.sleep(0.3)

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
