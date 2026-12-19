#!/usr/bin/env python3
"""速報特集ニュース 公開站：CC 免费授权真实照片配图（2026-12-13 改版）。

用 Openverse API（匿名）按文章主题搜图，只用 cc0/pdm/by/by-sa
（排除 nc/nd，可商用可裁剪），结果存 photos.json：
  {article_id(str): {url, credit, license, foreign_landing_url,
                    query, photo_title, width, height}}
封面与正文图一律用真实照片：

- 尺寸统一 3:2、超清：只收 w>=1600 且 h>=1000 的横图原图（Openverse
  url 字段即源站原图直链；foreign_landing_url 是来源网页、不是图片，
  不当 img src），宽高比硬门槛 1.3–1.7（竖图、方形图、超宽全景图直接
  不要），同主题候选中按 width 取最大原图；入选前再实测文件真实宽高
  （只信 Openverse 元数据不够——个别源站实际下发尺寸与元数据不符），
  实测宽度 <1600 也不要。显示层 build.py 里图片走 images.weserv.nl
  统一转码裁成 1600x1067、q=90、webp 输出；.photo-box 容器
  aspect-ratio:3/2 + overflow:hidden 裁切，img 用 height:100% +
  object-fit:cover 填满画框，两层保障，任何原图方向都只能显示为 3:2
  横图，不拉伸不变形。
- 原图优先：文章带 sourceImage（原新闻配图）时先核验真实尺寸，
  >=1600x1000 且比例 1.3-1.7 才采用，署名写“原新闻配图”、不链来源站；
  不合格/不可达时走 CC 搜图。取图失败不阻断发布。
- 原图不够 1600 时本地放大到 1600x1067 再用（不放宽标准、不原样拉伸）：
  宽度 >=1000 的用 Pillow lanczos 放大 + 锐化；400-999px 的优先 FSRCNN x3
  超分（OpenCV DNN，CPU 跑，模型 10KB），超分不可用时退 Pillow；宽度 <400
  或比例超出 1.2-2.0 的不放大、走 CC 搜图。放大文件写进工作目录 upscaled/，
  由 build.py 拷进站内 images/upscaled/（本站直出，不提交进仓库、不走 weserv）；
  每轮重建（工作目录每轮全新 checkout），失败回落 weserv/CC、绝不阻断。
  Pillow/OpenCV 缺失时运行时 pip 安装（仅在需要放大时装），装不上就回落。
- CC 图站内托管（2026-12-16）：CC 图也下载后缩放到 1600x1067，存进
  仓库 images/cc/<id>.jpg（本站直出），photos.json 记 local 字段；
  build.py 有 local 时 og:image 与页面 <img> 都用站内地址，不再依赖
  X 爬虫去第三方抓图，也不再走不稳定的 weserv 代理；失败回落 weserv、
  绝不阻断。已不在 articles.json（60 篇窗口）里的图片定期清理，
  防止仓库无限变大。图片提交：publish2.yml 的 Commit 步只 git add
  三个 json 文件，这里顺手 git add -A images/cc/ 暂存，交给 workflow
  的 commit 一并提交（不改 workflow 文件）。
- 相关性把关：标题核心词命中才配主题图；标题用 title+tags+
  description 三处核对（只看标题太严，tags 常含准确主题词）。
- 覆盖率：主题配不上时按分类兜底（同分类通用高质量实景图），
  再配不上用日本风景/东京街景通用图顶上，不留白、不用 SVG。
  每篇保留摄影师署名（CC 要求）。

用法:
  python3 fetch_photos.py                 # 增量：只给无图的新文章配图
  FETCH_PHOTOS_ALL=1 python3 fetch_photos.py   # 全量：当前 60 篇全部重配
失败不阻断发布，退出码恒为 0 除非数据损坏。
"""
import json
import os
import subprocess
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

# 统一尺寸门槛（2026-12-13 超清改版）：只取 width>=1600 的最大原图。
# Openverse 的 url 字段就是源站原图直链（foreign_landing_url 只是来源
# 网页、不是图片，不能当 img src）；我们在同主题候选中按 width 取最大。
# 宽高比硬门槛 1.3–1.7 不变；显示层再走 weserv 统一裁成 1600x1067。
# 兜底档：严格档找不到时（多为小众题材），放宽到 width>=1000 接受、
# weserv 放大到 1600x1067 显示——有真实照片总比灰色占位好；
# 核心词相关性不放宽（宁缺毋滥：无相关照片的摘要/盘点类文章仍留空）。
MIN_W, MIN_H = 1600, 1000
FALLBACK_MIN_W, FALLBACK_MIN_H = 1000, 625
PREF_W = 1600
TARGET_RATIO = 1.5  # 3:2

# 原图放大到超清（2026-12-16）：不够 1600 的原新闻图本地放大后交付 1600x1067。
UP_OUT_W, UP_OUT_H = 1600, 1067
UP_DIR = BASE / "upscaled"          # 放大文件的暂存目录（每轮重建，不提交进仓库）
UP_MIN_W = 400                      # 原图宽度 <400 不放大（信息太少），走 CC 兜底
UP_RATIO_MIN, UP_RATIO_MAX = 1.2, 2.0  # 原图宽高比接受范围（16:9 的 og 图也可用）
FSRCNN_MODEL_URLS = [
    "https://github.com/Saafke/FSRCNN_Tensorflow/raw/master/models/FSRCNN-small_x3.pb",
    "https://raw.githubusercontent.com/opencv/opencv_contrib/master/modules/dnn_superres/testdata/FSRCNN-small_x3.pb",
]
FSRCNN_MODEL = BASE / "fsrcnn_x3.pb"   # 10KB，运行时按需下载，不提交

# CC 图站内托管（2026-12-16）：CC 图下载后缩放到 1600x1067，存进仓库
# images/cc/<id>.jpg（本站直出，提交进仓库）；与 upscaled/ 不同（原图
# 放大文件每轮重建、不提交）。photos.json 记 local="images/cc/<id>.jpg"。
CC_DIR = BASE / "images" / "cc"

# 主题规则：(标题关键词, 英文搜索词[同义词多查询], 照片须命中的核心词)
# 核心词在照片 title/tags/description 任一处命中即算相关。
TOPIC_RULES = [
    (["株価", "日経平均", "株安", "米株", "ダウ", "円安", "利上げ", "東京市場", "アジア株", "ナスダック"],
     ["stock market chart", "stock exchange trading floor", "financial market screen"],
     ["stock market", "stock exchange", "nikkei", "wall street", "stock chart", "market chart", "nasdaq", "trading"]),
    (["野球", "本塁打", "投手", "巨人", "阪神", "西武", "オリックス", "ヤクルト", "大谷"],
     ["baseball stadium japan", "baseball game stadium", "baseball player batting"],
     ["baseball", "ballpark", "tokyo dome", "dodger stadium", "baseball stadium"]),
    (["サッカー", "Jリーグ"],
     ["soccer stadium", "football stadium crowd", "soccer match"],
     ["soccer", "football", "stadium"]),
    (["バスケ", "バスケット"],
     ["basketball game arena", "basketball court"],
     ["basketball", "basketball court", "arena"]),
    (["ゴルフ"],
     ["golf course", "golf player", "golf green"],
     ["golf", "golf course"]),
    (["相撲", "大の里", "横綱"],
     ["sumo wrestling japan", "sumo wrestler"],
     ["sumo", "sumo wrestling", "wrestler"]),
    (["音楽", "紅白", "歌手", "アルバム", "コンサート", "音楽特番", "音楽界", "リサイタル", "ライブ映像", "ライブ"],
     ["concert stage lights", "live music concert crowd", "singer microphone stage"],
     ["concert", "stage lights", "music", "microphone", "live music", "singer", "stage"]),
    (["映画", "ドラマ", "俳優", "女優", "主演作", "上映会", "映画館"],
     ["cinema movie theater", "movie theater screen", "film premiere red carpet"],
     ["cinema", "movie", "film", "theater", "theatre", "movie theater"]),
    (["選挙", "国会", "参院", "衆院", "法案", "内閣", "自民党", "首相", "政局", "防衛費", "防衛増税", "増税", "政界"],
     ["japan parliament tokyo", "japanese government building", "tokyo diet building"],
     ["parliament", "diet building", "national diet", "government building"]),
    (["トランプ", "米大統領", "大統領"],
     ["white house washington", "us capitol washington", "american flag washington"],
     ["white house", "capitol", "washington", "america", "american flag"]),
    (["G20", "首脳会談", "会談"],
     ["summit conference meeting", "conference hall flags", "diplomacy meeting"],
     ["summit", "conference", "meeting", "flags", "diplomacy"]),
    (["台風", "豪雨"],
     ["typhoon storm clouds", "heavy rain storm", "stormy sea waves"],
     ["typhoon", "storm", "cloud", "hurricane", "rain"]),
    (["地震", "津波"],
     ["earthquake damage", "earthquake rubble street"],
     ["earthquake", "damage", "rubble"]),
    (["半導体", "データセンター", "AIインフラ"],
     ["semiconductor chip technology", "data center servers", "computer circuit board"],
     ["semiconductor", "chip", "circuit", "technology", "data center", "server"]),
    (["登山", "雪山", "滑落", "妙義山"],
     ["snow mountain japan", "mountain hiking trail", "mount fuji japan"],
     ["mountain", "snow", "alps", "fuji", "hiking"]),
    (["桜", "花見"],
     ["cherry blossom japan", "sakura tree park"],
     ["cherry", "blossom", "sakura"]),
    (["寒波", "しもやけ", "冬"],
     ["snow winter japan", "winter snow landscape"],
     ["snow", "winter"]),
    (["火災"],
     ["fire flames", "firefighter"],
     ["fire", "flame", "burning"]),
    (["ミサイル", "自衛隊"],
     ["military defense japan", "navy ship sea"],
     ["military", "missile", "defense", "navy", "aircraft", "ship"]),
    (["巡礼", "ベツレヘム"],
     ["bethlehem church", "church interior"],
     ["nativity", "bethlehem", "west bank", "church"]),
    (["湖", "五輪"],
     ["lake landscape", "great salt lake utah"],
     ["lake", "salt", "utah"]),
    (["全日空", "航空", "空港", "飛行機"],
     ["airplane airport", "aircraft wing sky", "airport terminal"],
     ["airplane", "airport", "aircraft", "airline", "plane"]),
    (["酒造", "新酒", "日本酒", "酒"],
     ["sake brewery japan", "japanese sake bottles", "brewery barrels"],
     ["sake", "brewery", "barrel", "japanese sake"]),
    (["忍者"],
     ["ninja japan", "japanese castle", "samurai japan"],
     ["ninja", "castle", "samurai", "japan"]),
    (["モノレール", "新幹線", "電車", "鉄道", "駅"],
     ["japan train station", "shinkansen bullet train", "tokyo train station"],
     ["train", "station", "shinkansen", "railway", "monorail"]),
    (["海", "川", "水難"],
     ["ocean sea waves", "japan river landscape", "sea coast japan"],
     ["ocean", "sea", "river", "coast", "waves"]),
    (["EV", "電気自動車"],
     ["electric car charging", "electric vehicle"],
     ["electric car", "electric vehicle", "charging", "ev"]),
    (["旅行業", "旅行", "観光", "倒産"],
     ["travel tourism japan", "tourist japan temple", "japan travel"],
     ["travel", "tourism", "tourist", "japan", "temple"]),
    (["スーパー", "減益", "小売"],
     ["supermarket grocery store", "supermarket shelves"],
     ["supermarket", "grocery", "store", "shopping"]),
    (["賃上げ", "生活苦", "給料", "物価"],
     ["supermarket shopping", "japanese yen money", "shopping market"],
     ["supermarket", "shopping", "money", "yen", "market"]),
    (["大仏", "企画展", "美術", "博物館"],
     ["buddha statue japan", "japanese temple", "museum exhibition"],
     ["buddha", "temple", "museum", "exhibition", "statue"]),
    (["劇団", "舞台", "演劇"],
     ["theater stage performance", "stage play theater"],
     ["theater", "stage", "performance", "play"]),
    (["ジャガイモ", "病害", "農業", "農家"],
     ["potato farm field", "agriculture farm japan", "rice field japan"],
     ["potato", "farm", "agriculture", "field", "rice"]),
    (["天気", "大気", "高温", "暖かさ"],
     ["blue sky clouds", "weather sky japan", "sunny sky"],
     ["sky", "clouds", "weather", "sunny"]),
    (["ご飯", "料理", "食", "グルメ", "ソテー", "魚"],
     ["japanese food", "japanese cuisine dish", "sushi japanese food"],
     ["japanese food", "cuisine", "sushi", "food", "cooking", "dish"]),
    (["美容", "クリーム", "乳液", "毛穴", "ケア"],
     ["cosmetics beauty products", "skincare cream", "beauty salon"],
     ["cosmetics", "beauty", "skincare", "cream"]),
    (["睡眠"],
     ["bedroom sleep", "person sleeping bed"],
     ["sleep", "bed", "bedroom"]),
    (["裁判", "逮捕", "事件", "警察", "ひき逃げ"],
     ["court building", "police japan", "courthouse"],
     ["court", "police", "courthouse", "law"]),
    (["宇宙", "望遠鏡", "流星", "NASA"],
     ["space telescope", "stars night sky", "planet earth space"],
     ["space", "telescope", "stars", "planet", "nasa"]),
    (["石斧", "弥生", "遺跡", "考古"],
     ["archaeology museum", "ancient japan", "stone tools museum"],
     ["archaeology", "museum", "ancient", "stone"]),
    (["選挙", "統一教会", "資金"],
     ["japan parliament tokyo", "tokyo government building"],
     ["parliament", "diet building", "government"]),
    (["雇用", "保険料率"],
     ["business office workers", "office meeting"],
     ["office", "business", "meeting", "workers"]),
    (["企業", "経常利益", "製造業"],
     ["factory manufacturing", "business skyscraper", "tokyo office building"],
     ["factory", "manufacturing", "business", "office", "skyscraper"]),
    (["退職", "給付金", "ビジネス"],
     ["business office meeting", "office desk laptop"],
     ["business", "office", "meeting", "desk"]),
    (["音楽ニュース", "ランキング"],
     ["concert stage lights", "music festival crowd"],
     ["concert", "music", "festival", "stage"]),
    (["デート", "写真", "SNS"],
     ["tokyo street night", "couple restaurant dinner"],
     ["tokyo", "street", "restaurant", "night"]),
    (["ドーナツ", "秘話"],
     ["donuts cafe", "coffee cafe japan"],
     ["donut", "cafe", "coffee"]),
    (["駅伝", "箱根"],
     ["running marathon japan", "track running stadium"],
     ["running", "marathon", "track", "stadium"]),
    (["探偵", "津田"],
     ["tokyo street night", "detective magnifying glass"],
     ["tokyo", "street", "detective"]),
]
# 标题确属城市/街景才允许的分类兜底
CITY_KEYWORDS = ["街", "都市", "東京", "大阪", "京都", "渋谷", "新宿", "駅前", "繁華街", "スカイライン", "街並み"]
CITY_QUERY = ("tokyo city street", None)
EXCLUDE_TITLE_TERMS = ["gold", "kernel", "premiere", "maritime", "piccadilly",
                       "business card", "virginia"]
# 混合 digest 稿：主题不单一，主题规则只在主题词在标题前半时才用，否则走分类兜底
DIGEST_MARKERS = ["コメント欄", "コメント集まる", "関心", "話題相次ぐ", "話題を振り返る",
                  "速報相次ぐ", "動き相次ぐ", "主な動き", "注目話題", "一覧", "並ぶ",
                  "振り返る", "今週の", "デイリー"]

# 分类兜底：同分类通用高质量实景图（无核心词门槛，只要求横图大图）
CATEGORY_FALLBACK = {
    "domestic": [("japan city street", None), ("japan landscape", None),
                 ("tokyo japan street", None)],
    "world": [("world city skyline", None), ("international city street", None),
              ("europe city street", None)],
    "economy": [("business office meeting", None), ("stock market chart", None),
                ("tokyo business district", None)],
    "sports": [("sports stadium crowd", None), ("baseball stadium", None),
               ("soccer stadium", None)],
    "entertainment": [("cinema movie theater", None), ("concert stage lights", None),
                      ("japan festival", None)],
    "trend": [("japanese food", None), ("japan street fashion", None),
              ("japan lifestyle", None)],
}
GENERIC_FALLBACK = [("japan landscape", None), ("tokyo city street", None)]


def attempts_for(article):
    """返回按优先级排列的 (搜索词, 核心词或 None) 尝试列表。"""
    title = article.get("titleJa") or ""
    summary = article.get("summaryJa") or ""
    text = title + " " + summary
    attempts = []
    for keywords, queries, core in TOPIC_RULES:
        if any(k in title for k in keywords):
            if any(m in title for m in DIGEST_MARKERS):
                head = title.split("、")[0].split("，")[0]
                if not any(k in head for k in keywords):
                    continue
            for q in queries:
                attempts.append((q, core))
            break  # 只用第一条命中的主题规则，避免多主题混配
    if any(k in title for k in CITY_KEYWORDS) and not attempts:
        attempts.append(CITY_QUERY)
    for q, core in CATEGORY_FALLBACK.get(article.get("category"), []):
        attempts.append((q, core))
    for q, core in GENERIC_FALLBACK:
        attempts.append((q, core))
    # 去重保序
    seen, out = set(), []
    for a in attempts:
        key = (a[0], tuple(a[1]) if a[1] else None)
        if key not in seen:
            seen.add(key)
            out.append(a)
    return out


def http_json(url, timeout=30):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def search(query, page=1, page_size=20):
    """Openverse 搜索，失败重试 ≤2 次；429 立即放弃本查询（下轮再试），不退避重试。
    注意：匿名请求 page_size 上限 20，超了会返回 401。
    2026-12-20 #604/#605 教训：429 时 30 秒退避重试 3 次，每查询烧约 90 秒，
    多查询累积把配图步拖到 10 分钟以上、拖垮整轮；限流时直接放弃，
    没配上图的文章下轮继续重试，本轮先保发布流程走完。"""
    params = urllib.parse.urlencode({
        "q": query,
        "license": "cc0,pdm,by,by-sa",
        "license_type": "all",
        "filter_dead": "false",
        "page_size": page_size,
        "page": page,
    })
    last_err = None
    for attempt in range(3):
        try:
            data = http_json(f"{API}?{params}")
            return data.get("results") or []
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code == 429:
                # 限流立即放弃：30 秒退避重试会把单查询拖到约 90 秒，
                # 多查询累积拖垮整轮（2026-12-20 #604/#605 实测）。
                return []
            elif attempt < 2:
                time.sleep(2 * (attempt + 1))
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


def _haystack(r):
    parts = [r.get("title") or "", r.get("description") or ""]
    for t in r.get("tags") or []:
        if isinstance(t, dict):
            parts.append(t.get("name") or "")
        elif isinstance(t, str):
            parts.append(t)
    return " ".join(parts).lower()


def _score(r):
    """尺寸分：横图、短边达标、越接近 3:2、原图越大越优先。
    宽高比硬门槛 1.3–1.7：竖图、方形图、超宽全景图直接不要（返回 None）。
    超清改版：尺寸权重高于比例权重，同比例下取最大原图。"""
    w, h = r.get("width") or 0, r.get("height") or 0
    if not w or not h or w < h:
        return None
    ratio = w / h
    if not (1.3 <= ratio <= 1.7):
        return None
    ratio_score = 1.0 - min(abs(ratio - TARGET_RATIO) / TARGET_RATIO, 1.0)
    size_score = min(w / 2400.0, 1.0)
    return ratio_score * 0.4 + size_score * 0.6


def _parse_image_size(data):
    """只用标准库解析图片文件头真实宽高（JPEG/PNG/GIF/WebP），失败返回 None。
    元数据可能撒谎（个别源站实际下发尺寸与 Openverse 记录不符），以文件为准。"""
    if not data or len(data) < 12:
        return None
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        import struct
        w, h = struct.unpack(">II", data[16:24])
        return (w, h) if w and h else None
    if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
        import struct
        w, h = struct.unpack("<HH", data[6:10])
        return (w, h) if w and h else None
    if data[:2] == b"\xff\xd8":  # JPEG：扫段找 SOF0/1/2
        import struct
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            seg_len = struct.unpack(">H", data[i + 2:i + 4])[0]
            if marker in (0xC0, 0xC1, 0xC2) and i + 9 < len(data):
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                return (w, h) if w and h else None
            i += 2 + seg_len
        return None
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP" and len(data) >= 30:
        if data[12:16] == b"VP8X":
            w = 1 + int.from_bytes(data[24:27], "little")
            h = 1 + int.from_bytes(data[27:30], "little")
            return (w, h) if w and h else None
        if data[12:16] == b"VP8L" and len(data) >= 25:
            v = int.from_bytes(data[21:25], "little")
            return (1 + (v & 0x3FFF), 1 + ((v >> 14) & 0x3FFF))
        if data[12:16] == b"VP8 " and len(data) >= 30:
            v = int.from_bytes(data[26:30], "little")
            w, h = v & 0x3FFF, (v >> 14) & 0x3FFF
            return (w, h) if w and h else None
    return None


def _actual_dims(url):
    """实测图片文件真实宽高：Range 只取前 64KB 解析文件头。
    下载失败/格式未知返回 None（不断言，由元数据门槛 + 显示层容器裁切兜底）。"""
    try:
        req = urllib.request.Request(url, headers={**UA, "Range": "bytes=0-65535"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = resp.read(65536)
        return _parse_image_size(data)
    except Exception:  # noqa: BLE001
        return None


def _ratio_ok(w, h):
    return bool(w and h and w > h and 1.3 <= w / h <= 1.7)


def pick(results, used_urls, core_terms=(), min_w=None, min_h=None, strict_real=True):
    """按尺寸分排序，取首张相关性合规、未用过、直链可达的真实照片。
    兜底档（min_w=1000）：元数据门槛放宽，实测宽高只校验宽高比、不再
    要求 >=1600——weserv 会把原图放大裁成 1600x1067 显示。"""
    min_w = MIN_W if min_w is None else min_w
    min_h = MIN_H if min_h is None else min_h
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
        w, h = r.get("width") or 0, r.get("height") or 0
        if w < min_w or h < min_h:  # 短边不够：小图/低分辨率不要
            continue
        s = _score(r)
        if s is None:
            continue
        if core_terms:
            hay = _haystack(r)
            if not any(term in hay for term in core_terms):
                continue
            if any(x in hay and x not in core_terms for x in EXCLUDE_TITLE_TERMS):
                continue
        candidates.append((s, w, r))
    candidates.sort(key=lambda t: (t[0], t[1]), reverse=True)
    for _, _, r in candidates[:12]:
        if not url_ok(r["url"]):
            time.sleep(0.3)
            continue
        # 实测文件真实宽高：元数据与实际下发不符时以文件为准；
        # 严格档：宽高比不符、或实测宽度 <1600（非超清原图）直接淘汰；
        # 兜底档：只淘汰宽高比不符的，宽度以元数据为准（weserv 再放大）。
        dims = _actual_dims(r["url"])
        if dims is not None and (not _ratio_ok(*dims)
                                 or (strict_real and (dims[0] < MIN_W or dims[1] < MIN_H))):
            print(f"  ! reject actual size {dims} url={r['url'][:80]}", file=sys.stderr)
            continue
        return r
    return None


_PIL_MODS = None  # None=未试过，False=不可用，否则为 (Image, ImageFilter, ImageOps)
_FSRCNN = None    # None=未试过，False=不可用，否则为 dnn_superres 对象


def _ensure_pillow():
    """Pillow（lanczos 放大 + 锐化）按需引入；装不上返回 None（调用方回落）。"""
    global _PIL_MODS
    if _PIL_MODS is not None:
        return _PIL_MODS or None
    try:
        import PIL.Image as Image
        import PIL.ImageFilter as ImageFilter
        import PIL.ImageOps as ImageOps
        _PIL_MODS = (Image, ImageFilter, ImageOps)
    except Exception:
        _PIL_MODS = False
        try:
            r = subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "Pillow"],
                               capture_output=True, timeout=180)
            if r.returncode == 0:
                import PIL.Image as Image
                import PIL.ImageFilter as ImageFilter
                import PIL.ImageOps as ImageOps
                _PIL_MODS = (Image, ImageFilter, ImageOps)
        except Exception:
            pass
    return _PIL_MODS or None


def _ensure_fsrcnn():
    """FSRCNN x3 超分（OpenCV DNN，CPU 跑）按需引入；不可用返回 None。
    OpenCV 5.x 已移除 TF 导入器，须用 4.10 的 contrib 版（带 dnn_superres）。"""
    global _FSRCNN
    if _FSRCNN is not None:
        return _FSRCNN or None
    _FSRCNN = False
    try:
        import cv2
        if not hasattr(cv2, "dnn_superres"):
            raise ImportError("no dnn_superres")
    except Exception:
        try:
            r = subprocess.run([sys.executable, "-m", "pip", "install", "--quiet",
                                "opencv-contrib-python-headless==4.10.0.84"],
                               capture_output=True, timeout=600)
            if r.returncode != 0:
                return None
            import cv2
            if not hasattr(cv2, "dnn_superres"):
                return None
        except Exception:
            return None
    try:
        if not FSRCNN_MODEL.exists() or FSRCNN_MODEL.stat().st_size < 1000:
            ok = False
            for u in FSRCNN_MODEL_URLS:
                try:
                    req = urllib.request.Request(u, headers=UA)
                    with urllib.request.urlopen(req, timeout=30) as resp:
                        data = resp.read()
                    if len(data) > 1000:
                        FSRCNN_MODEL.write_bytes(data)
                        ok = True
                        break
                except Exception:
                    continue
            if not ok:
                return None
        sr = cv2.dnn_superres.DnnSuperResImpl_create()
        sr.readModel(str(FSRCNN_MODEL))
        sr.setModel("fsrcnn", 3)
        _FSRCNN = sr
    except Exception:
        return None
    return _FSRCNN


def _download_image(url, max_bytes=15 * 1024 * 1024, timeout=30):
    """下载图片原字节；失败/超大/非图片返回 None。"""
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if resp.status != 200 or not ctype.startswith("image"):
                return None
            data = resp.read(max_bytes + 1)
        return data if data and len(data) <= max_bytes else None
    except Exception:
        return None


def _upscale_to_1600(src_url, out_path):
    """原图放大到 1600x1067 JPEG：>=1000px 用 Pillow lanczos+锐化；
    400-999px 优先 FSRCNN x3 超分（不可用时退 Pillow）。成功返回 True，
    失败返回 False（调用方回落 CC 图）。输出校验通过才算成功。"""
    data = _download_image(src_url)
    if not data:
        return False
    dims = _parse_image_size(data)
    if not dims:
        return False
    w, h = dims
    if w < UP_MIN_W or not (UP_RATIO_MIN <= w / h <= UP_RATIO_MAX):
        return False
    mods = _ensure_pillow()
    if not mods:
        return False
    Image, ImageFilter, ImageOps = mods
    try:
        import io
        im = Image.open(io.BytesIO(data)).convert("RGB")
    except Exception:
        return False
    used_sr = False
    if w < 1000:
        sr = _ensure_fsrcnn()
        if sr:
            try:
                import cv2
                import numpy as np
                bgr = cv2.cvtColor(np.array(im), cv2.COLOR_RGB2BGR)
                up = sr.upsample(bgr)
                im = Image.fromarray(cv2.cvtColor(up, cv2.COLOR_BGR2RGB))
                used_sr = True
            except Exception:
                pass  # 超分失败，继续用 Pillow 放大
    try:
        out = ImageOps.fit(im, (UP_OUT_W, UP_OUT_H), method=Image.LANCZOS)
        out = out.filter(ImageFilter.UnsharpMask(
            radius=2, percent=60 if used_sr else 80, threshold=2))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out.save(out_path, "JPEG", quality=88)
        with Image.open(out_path) as chk:
            return chk.size == (UP_OUT_W, UP_OUT_H)
    except Exception:
        try:
            out_path.unlink(missing_ok=True)
        except Exception:
            pass
        return False


def _cc_local_file_ok(path):
    """已有的 CC 站内图是否合格（1600x1067）：只读文件头校验尺寸，
    不合格返回 False（调用方重新下载）。"""
    try:
        data = path.read_bytes()[:65536]
    except Exception:
        return False
    return _parse_image_size(data) == (UP_OUT_W, UP_OUT_H)


def _cc_localize(photos, articles):
    """CC 图站内托管：为所有 CC 记录生成 images/cc/<id>.jpg（1600x1067）。
    新文章按 id 倒序（最新的先做，X 队列只发当天新文章）；已有合格文件
    直接复用；失败去掉 local 字段、回落 weserv。绝不抛错、绝不阻断。
    复用 _upscale_to_1600：大图缩小、小图 lanczos 放大，统一输出 1600x1067。"""
    try:
        CC_DIR.mkdir(parents=True, exist_ok=True)
    except Exception:
        return
    live = {str(a.get("id")) for a in articles}
    order = sorted(photos.keys(),
                   key=lambda k: int(k) if str(k).isdigit() else 0, reverse=True)
    for k in order:
        if k not in live:
            continue
        v = photos.get(k)
        if not isinstance(v, dict) or v.get("source") == "original":
            continue
        url = (v.get("url") or "").strip()
        if not url:
            continue
        out_path = CC_DIR / f"{k}.jpg"
        local = f"images/cc/{k}.jpg"
        if v.get("local") == local and out_path.exists() and _cc_local_file_ok(out_path):
            continue
        if _upscale_to_1600(url, out_path):
            v["local"] = local
        else:
            v.pop("local", None)
            print(f"  ! cc localize failed id={k}, fallback to weserv", file=sys.stderr)


def _cc_cleanup(articles):
    """删掉已不在 articles.json（60 篇窗口）里的 CC 站内图，防止仓库无限变大。
    对应 photos.json 记录已在 main() 开头 prune 掉；这里只清图片文件。"""
    live = {str(a.get("id")) for a in articles}
    if not CC_DIR.exists():
        return
    for f in CC_DIR.glob("*.jpg"):
        if f.stem not in live:
            try:
                f.unlink()
            except Exception:
                pass


def _cc_git_stage():
    """把 images/cc/ 的新增/修改/删除暂存（git add -A），交给 workflow 的
    Commit 步一并提交。publish2.yml 只 git add 三个 json 文件，不改它。
    失败（非 git 仓库等）静默忽略，不阻断。"""
    try:
        subprocess.run(["git", "add", "-A", "images/cc"], cwd=BASE,
                       capture_output=True, timeout=60)
    except Exception:
        pass


def main():
    force = os.environ.get("FETCH_PHOTOS_ALL") == "1"
    data = json.loads(ARTICLES.read_text(encoding="utf-8"))
    articles = data["articles"] if isinstance(data, dict) else data
    photos = {}
    if PHOTOS.exists() and not force:
        try:
            photos = json.loads(PHOTOS.read_text(encoding="utf-8"))
        except Exception:
            photos = {}
    if force:
        old = PHOTOS.read_text(encoding="utf-8") if PHOTOS.exists() else ""
        if old:
            (BASE / "photos.json.bak").write_text(old, encoding="utf-8")
        photos = {}
    # 只保留当前文章的记录；同时清掉宽高比不合规、或宽度 <1000、
    # 或“非兜底且宽度 <1600”（旧档小图，值得再试一次超清）的记录，
    # 让它们在本轮重取。兜底档照片（hd=False）不再反复清掉重取，
    # 否则每轮换图、封面不稳定。
    photos = {k: v for k, v in photos.items()
              if any(str(a.get("id")) == k for a in articles)}
    pruned = [k for k, v in list(photos.items())
              if isinstance(v, dict) and v.get("source") != "original"
              and (not _ratio_ok(v.get("width"), v.get("height"))
                   or (v.get("width") or 0) < FALLBACK_MIN_W
                   or ((v.get("width") or 0) < MIN_W
                       and v.get("hd") is not False))]
    for k in pruned:
        del photos[k]
    if pruned:
        print(f"  pruned off-ratio records: {pruned}")
    used_urls = {v.get("url") for v in photos.values() if isinstance(v, dict)}
    todo = [a for a in articles if str(a.get("id")) not in photos]
    print(f"articles={len(articles)} already={len(photos)} todo={len(todo)} force={force}")

    # 按搜索词分组：同词只查 API 一次（page_size=50，池子不够再翻页）
    pools = {}   # query -> [results]
    pages = {}   # query -> next page to fetch
    added = 0
    for article in todo:
        chosen = None
        used_query = None
        is_fallback = False
        # 原图优先：文章自带原新闻配图时先核验真实尺寸（不信元数据）。
        # >=1600x1000 且比例 1.3-1.7：原生超清，直接采用（weserv 显示）。
        # 400-1599px 且比例 1.2-2.0：本地放大到 1600x1067 再用（本站直出）。
        # 不合格/不可达/放大失败时落到下面的 CC 搜图，绝不阻断。
        src = (article.get("sourceImage") or "").strip()
        if src and src.lower().startswith("https://") and src not in used_urls:
            dims = None
            if url_ok(src):
                dims = _actual_dims(src)
            if dims is not None:
                w0, h0 = dims
                if w0 >= MIN_W and h0 >= MIN_H and _ratio_ok(w0, h0):
                    photos[str(article["id"])] = {
                        "url": src,
                        "credit": "原新闻配图",
                        "license": "",
                        "foreign_landing_url": "",
                        "source": "original",
                        "sourcePage": (article.get("sourceUrl") or "").strip(),
                        "query": "",
                        "photo_title": "",
                        "width": w0,
                        "height": h0,
                        "hd": True,
                    }
                    used_urls.add(src)
                    added += 1
                    print(f"  + id={article['id']} original {w0}x{h0} {src[:80]}")
                    continue
                if w0 >= UP_MIN_W and UP_RATIO_MIN <= w0 / h0 <= UP_RATIO_MAX:
                    out_path = UP_DIR / f"{article['id']}.jpg"
                    if _upscale_to_1600(src, out_path):
                        photos[str(article["id"])] = {
                            "url": src,
                            "credit": "原新闻配图",
                            "license": "",
                            "foreign_landing_url": "",
                            "source": "original",
                            "sourcePage": (article.get("sourceUrl") or "").strip(),
                            "query": "",
                            "photo_title": "",
                            "width": UP_OUT_W,
                            "height": UP_OUT_H,
                            "hd": True,
                            "local": f"images/upscaled/{article['id']}.jpg",
                        }
                        used_urls.add(src)
                        added += 1
                        print(f"  + id={article['id']} original-upscaled {w0}x{h0} "
                              f"-> 1600x1067 {src[:80]}")
                        continue
            print(f"  ! original rejected id={article['id']} dims={dims} url={src[:80]}",
                  file=sys.stderr)
        for query, core in attempts_for(article):
            for _ in range(2):  # 当前池 → 翻页最多 1 次
                if query not in pools:
                    pools[query] = search(query, pages.get(query, 1))
                    pages[query] = pages.get(query, 1) + 1
                    time.sleep(1.1)
                chosen = pick(pools[query], used_urls, core or ())
                if chosen:
                    used_query = query
                    break
                pools.pop(query, None)  # 池子用尽/全不可达，翻下一页
            if chosen:
                break
        if not chosen:
            # 兜底档：严格档全军覆没时，用放宽的尺寸门槛（>=1000）再试一遍
            # 同一批搜索词（核心词相关性不放宽）；池子从第 1 页重取，
            # 避免严格档已翻页、pop 掉的池子影响兜底。
            fb_pools, fb_pages = {}, {}
            for query, core in attempts_for(article):
                for _ in range(2):  # 当前池 → 翻页最多 1 次
                    if query not in fb_pools:
                        fb_pools[query] = search(query, fb_pages.get(query, 1))
                        fb_pages[query] = fb_pages.get(query, 1) + 1
                        time.sleep(1.1)
                    chosen = pick(fb_pools[query], used_urls, core or (),
                                  min_w=FALLBACK_MIN_W, min_h=FALLBACK_MIN_H,
                                  strict_real=False)
                    if chosen:
                        used_query = query
                        is_fallback = True
                        break
                    fb_pools.pop(query, None)
                if chosen:
                    print(f"  ~ id={article['id']} fallback(<1600) q={used_query!r} "
                          f"{chosen.get('width')}x{chosen.get('height')}")
                    break
        if not chosen:
            print(f"  - id={article['id']} title={article.get('titleJa','')[:30]!r}: no photo")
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
            "query": used_query,
            "photo_title": chosen.get("title") or "",
            "width": chosen.get("width") or 0,
            "height": chosen.get("height") or 0,
            # hd=True: 超清原图(>=1600)；hd=False: 兜底档(1000-1599，weserv 放大显示)。
            # 下轮清旧记录时兜底档不再清掉重取，封面保持稳定。
            "hd": not is_fallback,
        }
        used_urls.add(chosen["url"])
        added += 1
        print(f"  + id={article['id']} q={used_query!r} {chosen.get('width')}x{chosen.get('height')} "
              f"license={lic} {chosen['url'][:80]}")

    # 每轮重建放大文件：工作目录每轮是全新 checkout，upscaled/ 不会留存；
    # 凡 photos.json 里 source=original 且有 local 的文章，本轮都要重新生成一遍
    #（只针对原图文章，通常只有几篇；失败则去掉 local 字段，回落 weserv 显示）。
    for k, v in list(photos.items()):
        if not isinstance(v, dict) or v.get("source") != "original" or not v.get("local"):
            continue
        out_path = UP_DIR / f"{k}.jpg"
        if out_path.exists():
            continue
        if not _upscale_to_1600(v.get("url") or "", out_path):
            v.pop("local", None)
            print(f"  ! upscaled regen failed id={k}, fallback to weserv", file=sys.stderr)

    # CC 图站内托管：生成/补齐 images/cc/<id>.jpg，记 local 字段。
    _cc_localize(photos, articles)
    # 清理已出 60 篇窗口的 CC 站内图，防止仓库无限变大。
    _cc_cleanup(articles)

    PHOTOS.write_text(json.dumps(photos, ensure_ascii=False, indent=1), encoding="utf-8")
    # 暂存 images/cc/ 的新增/删除，交给 workflow 的 Commit 步一并提交。
    _cc_git_stage()
    covered = sum(1 for a in articles if str(a.get("id")) in photos)
    print(f"done: added={added} coverage={covered}/{len(articles)} -> {PHOTOS}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001 - 配图失败不阻断发布
        print(f"fetch_photos failed (non-blocking): {e}", file=sys.stderr)
        sys.exit(0)
