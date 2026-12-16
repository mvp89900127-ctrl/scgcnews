#!/usr/bin/env python3
"""速報特集ニュース 公開版 静的サイト生成スクリプト。

入力: 同ディレクトリの articles.json（listarticles の articles 配列、または {"articles": [...]}）
出力: site/ 以下に index.html / article-<id>.html / category-<key>.html / 404.html /
      sitemap.xml / robots.txt / CNAME / icon.svg
再実行可能: articles.json を差し替えて再実行すれば全ページ再生成される。
"""
import base64
import html
import json
import math
import random
import re
import shutil
from xml.sax.saxutils import escape as xml_escape
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import quote, urlparse, urlencode

BASE = Path(__file__).resolve().parent
SITE = BASE / "site"

def _load_config(name):
    p = BASE / name
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}
    return {}

# 评论区/访问统计预留：配置文件含有效值时才注入，空占位 {} 则不输出
COMMENTS_CONFIG = _load_config("comments-config.json")
ANALYTICS_CONFIG = _load_config("analytics-config.json")
# CC 免费授权真实照片（fetch_photos.py 生成）：{article_id(str): {url, credit, ...}}
# 有照片的文章用真实照片作封面/正文图并显示署名；无照片用中性灰色占位块，不用代码 SVG 配图。
PHOTOS = _load_config("photos.json")
DOMAIN = "https://scgcnews.com"
JST = timezone(timedelta(hours=9))

CATEGORIES = {
    "domestic":      {"ja": "国内",     "zh": "国内", "glyph": "国", "color": "#111111"},
    "world":         {"ja": "海外",     "zh": "海外", "glyph": "海", "color": "#111111"},
    "economy":       {"ja": "IT・経済", "zh": "IT・经济", "glyph": "経", "color": "#111111"},
    "sports":        {"ja": "スポーツ", "zh": "体育", "glyph": "体", "color": "#111111"},
    "entertainment": {"ja": "芸能",     "zh": "娱乐", "glyph": "芸", "color": "#111111"},
    "trend":         {"ja": "トレンド", "zh": "热门", "glyph": "話", "color": "#111111"},
    # 新增必备板块（2026-12-13）：政治/社会/科技/天气/股市财经。
    # 取材上是独立分类（fetch_news.py 的 SOURCES）；60 篇窗口里的旧稿
    # 仍在国内/IT・経済等旧分类里，展示层用 DERIVED_SECTIONS 关键词映射
    # 兜底，上线第一天就有内容；新稿进来后原生分类优先、映射只补空缺。
    "politics":      {"ja": "政治",       "zh": "政治",     "glyph": "政", "color": "#111111"},
    "society":       {"ja": "社会",       "zh": "社会",     "glyph": "社", "color": "#111111"},
    "tech":          {"ja": "テクノロジー", "zh": "科技",   "glyph": "技", "color": "#111111"},
    "weather":       {"ja": "天気",       "zh": "天气",     "glyph": "天", "color": "#111111"},
    "finance":       {"ja": "株価・金融", "zh": "股市财经", "glyph": "財", "color": "#111111"},
}

# 新板块的关键词映射（标题+摘要命中即算该板块内容）：
# 原生分类的稿优先，映射只补空缺；一篇稿可同时出现在多个映射板块
# （如政治新闻同时属于国内），与 ProPublica 主题区互相重叠的做法一致。
DERIVED_SECTIONS = {
    "politics": ["国会", "首相", "内閣", "自民党", "選挙", "法案", "衆院", "参院",
                 "政党", "政治", "防衛", "外交", "首脳", "知事", "議員", "与党", "野党"],
    "society": ["警察", "逮捕", "裁判", "事件", "事故", "火災", "地震", "災害",
                "教育", "学校", "医療", "病院", "福祉", "雇用", "賃金", "生活",
                "子育て", "高齢", "年金"],
    "tech": ["AI", "半導体", "スマホ", "テクノロジー", "ロボット", "宇宙", "衛星",
             "サイバー", "データセンター", "人工知能", "通信", "アプリ"],
    "weather": ["天気", "台風", "豪雨", "大雨", "大雪", "寒波", "猛暑", "高温",
                "気温", "梅雨", "雪", "雷雨", "気象", "暖かさ", "大気"],
    "finance": ["株価", "日経平均", "円安", "円高", "利上げ", "金利", "決算",
                "増益", "減益", "為替", "投資", "市場", "銀行", "金融", "株安", "株高"],
}


def section_articles(key, articles):
    """某板块的文章：原生分类的稿在前，关键词映射的稿按 id 倒序补在后面。"""
    native = [a for a in articles if a.get("category") == key]
    if key not in DERIVED_SECTIONS:
        return native
    keys = DERIVED_SECTIONS[key]
    seen = {a.get("id") for a in native}
    mapped = [a for a in articles
              if a.get("id") not in seen
              and any(k in ((a.get("titleJa") or "") + (a.get("summaryJa") or ""))
                      for k in keys)]
    merged = native + mapped
    merged.sort(key=lambda a: a.get("id") or 0, reverse=True)
    return merged
CAT_ORDER = list(CATEGORIES.keys())

# ---------- 同主题去重（展示层） ----------
# 取材侧去重只管新稿，库里已有的同主题旧稿仍会挤满首页各栏。
# 展示时按日文标题二元组 Jaccard 相似度跳过近重复，往后取不同主题补满。
# 阈值 0.13 经 2026-12-12 全库标题对校准：同主题稿多在 0.17–0.40，
# 不同主题同实体多在 0.12 以下。
def _title_grams(title):
    t = re.sub(r"[\s　、。・「」『』【】()（）:：/／\-ー…,.!?！？0-9０-９%]", "", title or "")
    return {t[i:i + 2] for i in range(len(t) - 1)}

def _same_story(a, b):
    ga, gb = _title_grams(a.get("titleJa")), _title_grams(b.get("titleJa"))
    if not ga or not gb:
        return False
    return len(ga & gb) / len(ga | gb) >= 0.13

def distinct(articles, n, seed=()):
    """按原顺序取 n 篇互不同主题的文章；seed 为已展示、需避开同主题的文章。"""
    chosen = list(seed)
    out = []
    for a in articles:
        if len(out) >= n:
            break
        if any(a["id"] == c["id"] or _same_story(a, c) for c in chosen):
            continue
        out.append(a)
        chosen.append(a)
    return out

# ---------- 内容母题（标题+导语关键词匹配） ----------
MOTIF_RULES = [
    ("chart-down", ["株価", "日経平均", "急落", "下落", "反落", "株安", "円安", "利上げ"]),
    ("chart-up",   ["上昇", "最高値", "好調", "増益", "急騰"]),
    ("music",      ["音楽", "歌", "紅白", "歌手", "ライブ", "アルバム"]),
    ("baseball",   ["野球", "本塁打", "投手", "打率", "巨人", "オリックス", "西武", "阪神"]),
    ("soccer",     ["サッカー", "リーグアン", "J2", "ゴール"]),
    ("film",       ["映画", "ドラマ", "俳優", "女優", "監督"]),
    ("parliament", ["選挙", "国会", "参院", "衆院", "首相", "法案", "内閣", "自民党", "定数削減"]),
    ("cloud-rain", ["台風", "大雨", "天気", "豪雨"]),
    ("crack",      ["地震", "震度", "津波"]),
    ("chip",       ["AI", "半導体", "人工知能", "データセンター", "スマホ", "通信", "漏えい"]),
    ("mountain",   ["登山", "山", "北海道", "ミサイル", "防衛", "自衛隊"]),
    ("sakura",     ["桜", "花見"]),
    ("snow",       ["雪", "寒波"]),
    ("fire",       ["火事", "火災", "炎上"]),
    ("police",     ["警察", "逮捕", "事件", "拘束", "スパイ"]),
    ("medical",    ["病院", "医療", "がん", "治療", "休養", "体調"]),
    ("globe",      ["海外", "米国", "中国", "ロシア", "イラン", "北朝鮮", "タイ"]),
    ("flame",      ["トレンド", "話題", "SNS", "TikTok", "バズ"]),
]

def detect_motif(article):
    text = (article.get("titleJa") or "") + (article.get("summaryJa") or "")
    for motif, keywords in MOTIF_RULES:
        if any(k in text for k in keywords):
            return motif
    return "category"

def motif_svg(motif, glyph, color):
    """母题徽章内部图形（中心 0,0、半径约 46 的坐标系内绘制）。"""
    ink = "#111111"
    if motif == "chart-down":
        return (f'<polyline points="-34,-22 -12,-6 4,-14 30,22" fill="none" stroke="{color}" stroke-width="7" stroke-linecap="round"/>'
                f'<path d="M30,22 L14,20 L24,6 Z" fill="{color}"/>'
                f'<line x1="-36" y1="34" x2="36" y2="34" stroke="{ink}" stroke-width="4"/>')
    if motif == "chart-up":
        return (f'<polyline points="-34,24 -12,6 4,14 30,-24" fill="none" stroke="{color}" stroke-width="7" stroke-linecap="round"/>'
                f'<path d="M30,-24 L14,-22 L24,-8 Z" fill="{color}"/>'
                f'<line x1="-36" y1="34" x2="36" y2="34" stroke="{ink}" stroke-width="4"/>')
    if motif == "music":
        return (f'<path d="M6,-30 L6,18 M6,-30 L30,-24 L30,12" fill="none" stroke="{ink}" stroke-width="6"/>'
                f'<ellipse cx="-4" cy="20" rx="11" ry="8" fill="{color}" transform="rotate(-15 -4 20)"/>'
                f'<ellipse cx="20" cy="14" rx="11" ry="8" fill="{color}" transform="rotate(-15 20 14)"/>')
    if motif == "baseball":
        return (f'<circle r="34" fill="#FFFFFF" stroke="{ink}" stroke-width="4"/>'
                f'<path d="M-22,-26 Q-6,0 -22,26 M22,-26 Q6,0 22,26" fill="none" stroke="{color}" stroke-width="4" stroke-dasharray="5 5"/>')
    if motif == "soccer":
        return (f'<circle r="34" fill="#FFFFFF" stroke="{ink}" stroke-width="4"/>'
                f'<polygon points="0,-14 13,-4 8,11 -8,11 -13,-4" fill="{ink}"/>'
                f'<path d="M0,-14 L0,-33 M13,-4 L31,-12 M8,11 L20,27 M-8,11 L-20,27 M-13,-4 L-31,-12" stroke="{ink}" stroke-width="3"/>')
    if motif == "film":
        holes = "".join(f'<rect x="{x}" y="{y}" width="8" height="8" fill="#FFFFFF"/>'
                        for x in (-32, 24) for y in (-26, -9, 8, 25))
        return (f'<rect x="-38" y="-34" width="76" height="68" rx="6" fill="{ink}"/>{holes}'
                f'<polygon points="-8,-14 16,0 -8,14" fill="{color}"/>')
    if motif == "parliament":
        return (f'<polygon points="0,-34 38,-14 -38,-14" fill="{color}"/>'
                + "".join(f'<rect x="{x}" y="-8" width="8" height="34" fill="{ink}"/>' for x in (-30, -14, 2, 18))
                + f'<rect x="-38" y="28" width="76" height="7" fill="{ink}"/>')
    if motif == "cloud-rain":
        return (f'<ellipse cx="-8" cy="-12" rx="26" ry="17" fill="#FFFFFF" stroke="{ink}" stroke-width="4"/>'
                f'<ellipse cx="14" cy="-6" rx="20" ry="14" fill="#FFFFFF" stroke="{ink}" stroke-width="4"/>'
                + "".join(f'<line x1="{x}" y1="10" x2="{x-6}" y2="30" stroke="{color}" stroke-width="5" stroke-linecap="round"/>' for x in (-22, 0, 22)))
    if motif == "crack":
        return (f'<polyline points="-6,-36 8,-14 -8,2 10,18 -2,36" fill="none" stroke="{color}" stroke-width="7" stroke-linejoin="round"/>'
                f'<path d="M8,-14 L30,-22 M-8,2 L-32,-4 M10,18 L32,24" stroke="{ink}" stroke-width="4"/>')
    if motif == "chip":
        pins = "".join(f'<line x1="{x}" y1="-38" x2="{x}" y2="-26"/><line x1="{x}" y1="26" x2="{x}" y2="38"/>'
                       for x in (-18, 0, 18))
        pins += "".join(f'<line x1="-38" y1="{y}" x2="-26" y2="{y}"/><line x1="26" y1="{y}" x2="38" y2="{y}"/>'
                        for y in (-18, 0, 18))
        return (f'<g stroke="{ink}" stroke-width="5">{pins}</g>'
                f'<rect x="-26" y="-26" width="52" height="52" rx="6" fill="{color}"/>'
                f'<rect x="-11" y="-11" width="22" height="22" fill="#FFFFFF"/>')
    if motif == "mountain":
        return (f'<polygon points="-38,30 -6,-30 14,4 24,-12 40,30" fill="{color}"/>'
                f'<polygon points="-6,-30 2,-14 -4,-10 -10,-16 -14,-12" fill="#FFFFFF"/>')
    if motif == "sakura":
        petals = "".join(
            f'<ellipse cx="0" cy="-20" rx="11" ry="17" fill="#F2A7C3" transform="rotate({a})"/>'
            for a in (0, 72, 144, 216, 288))
        return petals + f'<circle r="7" fill="{color}"/>'
    if motif == "snow":
        arms = "".join(
            f'<g transform="rotate({a})"><line x1="0" y1="0" x2="0" y2="-34" stroke="{color}" stroke-width="5" stroke-linecap="round"/>'
            f'<path d="M0,-22 L-9,-30 M0,-22 L9,-30" stroke="{color}" stroke-width="4" fill="none"/></g>'
            for a in (0, 60, 120, 180, 240, 300))
        return arms
    if motif == "fire":
        return (f'<path d="M0,-38 C14,-16 30,-6 30,14 A30,26 0 1 1 -30,14 C-30,-4 -16,-12 -10,-26 C-4,-16 2,-14 4,-22 C4,-30 0,-34 0,-38 Z" fill="{color}"/>'
                f'<path d="M0,-8 C8,2 14,8 14,18 A14,12 0 1 1 -14,18 C-14,8 -6,2 0,-8 Z" fill="#D4D4D4"/>')
    if motif == "police":
        return (f'<path d="M-30,26 L-30,4 A30,30 0 0 1 30,4 L30,26 Z" fill="{color}"/>'
                f'<rect x="-38" y="26" width="76" height="9" rx="3" fill="{ink}"/>'
                f'<path d="M-14,-2 A16,16 0 0 1 8,-16" fill="none" stroke="#FFFFFF" stroke-width="6" stroke-linecap="round"/>')
    if motif == "medical":
        return f'<path d="M-10,-34 L10,-34 L10,-10 L34,-10 L34,10 L10,10 L10,34 L-10,34 L-10,10 L-34,10 L-34,-10 L-10,-10 Z" fill="{color}"/>'
    if motif == "globe":
        return (f'<circle r="34" fill="#E5E5E5" stroke="{ink}" stroke-width="4"/>'
                f'<ellipse rx="15" ry="34" fill="none" stroke="{color}" stroke-width="3"/>'
                f'<line x1="-34" y1="0" x2="34" y2="0" stroke="{color}" stroke-width="3"/>'
                f'<path d="M-29,-17 Q0,-8 29,-17 M-29,17 Q0,8 29,17" fill="none" stroke="{color}" stroke-width="3"/>')
    if motif == "flame":
        return (f'<path d="M0,-38 C14,-16 30,-6 30,14 A30,26 0 1 1 -30,14 C-30,-4 -16,-12 -10,-26 C-4,-16 2,-14 4,-22 C4,-30 0,-34 0,-38 Z" fill="{color}"/>'
                f'<text y="24" text-anchor="middle" font-size="30" font-weight="900" fill="#FFFFFF">!</text>')
    return f'<text y="22" text-anchor="middle" font-size="58" font-weight="900" fill="{color}">{glyph}</text>'

# ---------- X アバター風コード生成アート（封面＝正文同图） ----------
HAIR_COLORS = ["#111111", "#3B3B3B", "#6B6B6B", "#9A9A9A", "#D9D9D9", "#000000"]
SUIT_COLORS = ["#111111", "#262626", "#404040", "#595959", "#737373", "#1A1A1A"]
BANNER_COLORS = ["#FFFFFF", "#111111", "#262626", "#E5E5E5", "#000000"]

def wrap_title(title, width=16, lines=2):
    """按词元换行：拉丁字母/数字单词（如 YAIBA）整体不拆散，只在词元边界断行。
    日文假名/汉字按单字计宽；单个超长词元才硬切。"""
    import re as _re
    title = (title or "").strip()
    if not title:
        return []
    # 词元：拉丁单词（含内部 . ' -）/ 空白 / 其余单字
    tokens = _re.findall(r"[A-Za-z0-9]+(?:[.'\-][A-Za-z0-9]+)*|\s+|.", title)
    out, cur, cur_w = [], "", 0
    for tok in tokens:
        w = len(tok)
        if tok.isspace():
            if cur and cur_w + 1 <= width:
                cur += " "
                cur_w += 1
            continue
        if cur_w + w <= width:
            cur += tok
            cur_w += w
            continue
        if cur:
            out.append(cur.rstrip())
            if len(out) >= lines:
                return out
            cur, cur_w = "", 0
        # 单个词元超宽才硬切
        while len(tok) > width:
            out.append(tok[:width])
            if len(out) >= lines:
                return out
            tok = tok[width:]
        cur, cur_w = tok, len(tok)
    if cur:
        out.append(cur.rstrip())
    # 超出行数：末行截断加 …
    if len(out) > lines:
        out = out[:lines]
    # 判断是否还有未排入的内容（词元耗尽则无）
    if out and len(out) == lines:
        # 粗略判定：原标题去掉已排入部分的空白后仍有剩余
        joined = "".join(out).replace(" ", "")
        rest = _re.sub(r"\s+", "", title)
        if rest.startswith(joined) and len(rest) > len(joined):
            out[-1] = out[-1][:-1] + "…" if len(out[-1]) > 1 else out[-1] + "…"
    return out or [title[:width]]

def article_art(article, lang_title=None):
    """記事 id シードで決定論的に生成する SVG（800x500）。"""
    aid = int(article.get("id") or 0)
    rng = random.Random(aid * 7919 + 13)
    cat = CATEGORIES.get(article.get("category"), CATEGORIES["trend"])
    color = cat["color"]
    motif = detect_motif(article)
    title = lang_title or article.get("titleJa") or ""

    # 放射光芒
    cx, cy = rng.choice([(400, 210), (330, 200), (470, 220), (400, 160)])
    rays = rng.choice([18, 22, 26, 30])
    offset = rng.uniform(0, math.pi)
    reds = ["#111111", "#000000", "#262626"]
    yellows = ["#E5E5E5", "#D4D4D4", "#F4F4F5"]
    ray_svg = []
    for i in range(rays):
        a1 = offset + 2 * math.pi * i / rays
        a2 = offset + 2 * math.pi * (i + 1) / rays
        r = 720
        fill = reds[aid % 3] if i % 2 == 0 else yellows[aid % 3]
        ray_svg.append(
            f'<polygon points="{cx},{cy} {cx + r * math.cos(a1):.0f},{cy + r * math.sin(a1):.0f} '
            f'{cx + r * math.cos(a2):.0f},{cy + r * math.sin(a2):.0f}" fill="{fill}"/>')

    # カートゥーン人物
    mx = rng.choice([180, 240, 560, 620])
    hair = rng.choice(HAIR_COLORS)
    suit = rng.choice(SUIT_COLORS)
    flip = -1 if mx > 400 else 1
    arm_y = rng.choice([-46, -20, 6])
    mouth = rng.choice(['<path d="M-16,26 Q0,40 16,26" fill="none" stroke="#111" stroke-width="5" stroke-linecap="round"/>',
                        '<ellipse cx="0" cy="30" rx="11" ry="8" fill="#111111"/>'])
    mascot = f'''<g transform="translate({mx},238) scale({flip},1)">
      <path d="M-52,150 L-40,44 Q0,26 40,44 L52,150 Z" fill="{suit}"/>
      <polygon points="-16,38 16,38 0,96" fill="#FFFFFF"/>
      <polygon points="-7,44 7,44 3,104 -3,104" fill="#111111"/>
      <path d="M40,58 Q96,{arm_y + 40} 104,{arm_y}" fill="none" stroke="{suit}" stroke-width="24" stroke-linecap="round"/>
      <circle cx="106" cy="{arm_y - 4}" r="14" fill="#F6C79B"/>
      <circle cx="0" cy="-8" r="56" fill="#F6C79B"/>
      <path d="M-56,-14 A56,56 0 0 1 56,-14 L56,-30 Q28,-58 0,-50 Q-34,-60 -56,-34 Z" fill="{hair}"/>
      <circle cx="-20" cy="2" r="6" fill="#111"/><circle cx="20" cy="2" r="6" fill="#111"/>
      <path d="M-30,-16 Q-20,-22 -10,-16 M10,-16 Q20,-22 30,-16" stroke="#111" stroke-width="4" fill="none" stroke-linecap="round"/>
      {mouth}
      <circle cx="-38" cy="20" r="9" fill="#D4D4D4" opacity=".7"/><circle cx="38" cy="20" r="9" fill="#D4D4D4" opacity=".7"/>
    </g>'''

    # 分類大字 + 母题徽章
    glyph_x = 640 if mx < 400 else 150
    badge_x = 150 if mx < 400 else 650
    badge_y = rng.choice([118, 150, 330])
    badge_rot = rng.choice([-8, -4, 0, 4, 8])
    deco = ""
    for _ in range(14):
        dx, dy = rng.randint(24, 776), rng.randint(20, 360)
        deco += f'<circle cx="{dx}" cy="{dy}" r="{rng.randint(3, 7)}" fill="#FFFFFF" opacity=".55"/>'

    banner = rng.choice(BANNER_COLORS)
    banner_text = "#111111" if banner in ("#FFFFFF", "#E5E5E5") else "#FFFFFF"
    lines = wrap_title(title, 17, 2)
    tspans = "".join(
        f'<tspan x="400" dy="{0 if i == 0 else 40}">{html.escape(line)}</tspan>'
        for i, line in enumerate(lines))
    banner_y = 392 if len(lines) > 1 else 412
    text_y = banner_y + (44 if len(lines) > 1 else 52)

    return f'''<svg viewBox="0 0 800 500" role="img" aria-label="{html.escape(title)}" xmlns="http://www.w3.org/2000/svg">
  <rect width="800" height="500" fill="#FAFAFA"/>
  {''.join(ray_svg)}
  {deco}
  <text x="{glyph_x}" y="196" text-anchor="middle" font-size="150" font-weight="900" fill="#FFFFFF" opacity=".30" font-family="'Noto Serif JP',serif">{cat['glyph']}</text>
  {mascot}
  <g transform="translate({badge_x},{badge_y}) rotate({badge_rot})">
    <circle r="58" fill="#FFFFFF" stroke="{color}" stroke-width="7"/>
    {motif_svg(motif, cat['glyph'], color)}
  </g>
  <g transform="translate({24 if aid % 2 else 776},34)">
    <text text-anchor="{'start' if aid % 2 else 'end'}" font-size="24" font-weight="900" fill="#FFFFFF" stroke="#111" stroke-width=".6">速報特集</text>
  </g>
  <rect x="0" y="{banner_y}" width="800" height="{500 - banner_y}" fill="{banner}"/>
  <rect x="0" y="{banner_y}" width="800" height="6" fill="{color}"/>
  <text x="400" y="{text_y}" text-anchor="middle" font-size="33" font-weight="900" fill="{banner_text}" font-family="'Noto Serif JP','Noto Serif SC',serif">{tspans}</text>
</svg>'''

def photo_of(article):
    p = PHOTOS.get(str(article.get("id")))
    return p if isinstance(p, dict) and p.get("url") else None


def photo_abs_url(photo):
    """文章配图的绝对 URL：有本站放大文件时用它（同源、1600x1067），否则用原图 URL。"""
    if not photo:
        return None
    local = (photo.get("local") or "").strip()
    if local:
        return DOMAIN + "/" + local.lstrip("/")
    return photo.get("url") or None


def hd_url(url):
    """超清图：原图走 images.weserv.nl 在线转码，统一裁成 1600x1067 的
    3:2、质量 q=90、webp 输出。weserv 只做实时转码、不存图；原图 URL
    仍保留在 photos.json 里，加载失败时 img 的 onerror 会先换备用域名
    wsrv.nl 再试、再回退到原图、再不行才显示灰色占位块。"""
    q = urlencode({"url": url, "w": 1600, "h": 1067, "fit": "cover",
                   "q": 90, "output": "webp"})
    return "https://images.weserv.nl/?" + q


def hd_url2(url):
    """备用转码：wsrv.nl，与 images.weserv.nl 同源服务、不同域名；
    主域名在个别网络下打不开时，换这个域名再试一次。"""
    q = urlencode({"url": url, "w": 1600, "h": 1067, "fit": "cover",
                   "q": 90, "output": "webp"})
    return "https://wsrv.nl/?" + q


def cover_html(article, lang_title=None, with_credit=False, eager=False, no_credit=False, credit_link=True):
    """封面图：CC 真实照片（统一 3:2、1600x1067 超清、object-fit:cover 裁切）。
    无照片时用中性灰色占位块（.photo-fallback），不再用代码 SVG 插画作封面；
    图片加载失败时先回退原图、再不行换成同一占位块。with_credit 时图下显示 CC 署名小字。
    关键：图片装在 .photo-box 容器里——容器本身 aspect-ratio:3/2 +
    overflow:hidden，img 用 height:100% + object-fit:cover 填满容器裁切。
    只靠 img 自身的 aspect-ratio 不够：实测竖版来源图在部分浏览器里仍按
    原比例撑高（width/height 属性与 height:auto 规则会干扰），容器裁切
    让任何方向的原图都只能显示为 3:2 横图。
    嵌套 <a> 禁忌：署名带链接时绝不能把 cover_html 包在 <a> 里——HTML 解析器
    遇到嵌套 <a> 会自动提前闭合外层锚点，署名 div 和 photo-box 会变成父容器
    的游离子项（实测：排行 li 被拆成 5 个 flex 子项，标题挤成 50-60px 竖条、
    署名挤在约 100px 窄列、缩略图缩得很小；卡片/列表的图片链接也被拆断）。
    因此：包在 <a> 里的调用点一律传 credit_link=False（署名只留纯文字，无链接，
    解析不再拆散）；排行 64-72px 缩略图根本放不下署名行，传 no_credit=True
    （署名保留在文章页大图，with_credit=True 处）。"""
    photo = photo_of(article)
    title = lang_title or article.get("titleJa") or ""
    fallback = ('<span class="photo-fallback" aria-hidden="true">'
                '<span>速報特集</span></span>')
    if not photo:
        return f'<span class="photo-box">{fallback}</span>'
    load = 'loading="eager" fetchpriority="high"' if eager else 'loading="lazy"'
    src_line = ""
    if photo.get("source") == "original" and not no_credit:
        # 原新闻配图：通用文案，不写来源站名、不加外链（网站不标出处规矩）
        src_line = '<div class="photo-src">原新闻配图</div>'
    elif photo.get("credit") and not no_credit:
        landing = photo.get("foreign_landing_url") or ""
        credit_txt = html.escape(photo.get("credit") or "")
        if landing and credit_link:
            credit_txt = (f'<a href="{html.escape(landing, quote=True)}" target="_blank" '
                          f'rel="noopener nofollow">{credit_txt}</a>')
        src_line = f'<div class="photo-src">{credit_txt}</div>'
    local = (photo.get("local") or "").strip()
    if local:
        # 本站放大文件直出；加载失败时按原链路回退（wsrv 转码 -> 原图 -> 占位块）
        img_src, img_alt = "/" + local.lstrip("/"), hd_url2(photo["url"])
    else:
        img_src, img_alt = hd_url(photo["url"]), hd_url2(photo["url"])
    img = (f'<img class="photo" src="{html.escape(img_src, quote=True)}" '
           f'data-alt="{html.escape(img_alt, quote=True)}" '
           f'data-orig="{html.escape(photo["url"], quote=True)}" '
           f'alt="{html.escape(title, quote=True)}" width="1600" height="1067" decoding="async" {load} '
           f'referrerpolicy="no-referrer" '
           f'onerror="if(!this.dataset.fb){{this.dataset.fb=1;this.src=this.dataset.alt;}}'
           f'else if(this.dataset.fb==1){{this.dataset.fb=2;this.src=this.dataset.orig;}}'
           f'else{{this.style.display=\'none\';this.nextElementSibling.style.display=\'flex\'}}">')
    box = ('<span class="photo-box">' + img + fallback.replace('class="photo-fallback"',
                                    'class="photo-fallback" style="display:none"') + '</span>')
    inner = src_line + box
    if not with_credit:
        return inner
    return inner

# ---------- 共通 CSS / JS ----------
CSS = """
:root{--ink:#111111;--paper:#FFFFFF;--surface:#FFFFFF;--muted:#5C5C5C;--faint:#8A8A8A;--line:#DCDCDC;--hair:#F4F4F5;--summary:#5C5C5C;--lead:#27272A;--band:#FFFFFF;--tile:#FFFFFF;--sky:#DCEAF3;--red:#F04B36;--blue:#0B6FA4;color-scheme:light}
*{box-sizing:border-box;margin:0;padding:0}
body{background:var(--paper);color:var(--ink);font-family:'Noto Sans JP','Noto Sans SC',sans-serif;line-height:1.75;font-size:16px;-webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility}
a{color:inherit;text-decoration:none}
a:hover{color:var(--ink)}
.serif{font-family:'Noto Serif JP','Noto Serif SC',serif}
.wrap{max-width:1300px;margin:0 auto;padding:0 28px}
body[data-lang="ja"] .zh{display:none!important}
body[data-lang="zh"] .ja{display:none!important}
/* 刊头 */
.masthead{text-align:center;padding:40px 0 20px;border-bottom:1px solid var(--ink)}
.masthead .logo{width:72px;height:72px;border-radius:50%;object-fit:cover;border:1px solid var(--line)}
.masthead h1{font-family:'Noto Serif JP',serif;font-size:clamp(32px,5.4vw,52px);letter-spacing:.12em;font-weight:900;text-wrap:balance;line-height:1.2}
.masthead .sub{letter-spacing:.6em;font-size:11px;color:var(--muted);margin-top:8px}
.masthead .date{font-size:12px;color:var(--faint);margin-top:10px;letter-spacing:.08em}
.lang-toggle{position:absolute;top:18px;right:20px;display:flex;border:1px solid var(--line);border-radius:999px;overflow:hidden;background:var(--surface);flex:none;white-space:nowrap}
.lang-toggle button{border:0;background:transparent;padding:6px 14px;min-height:44px;font-size:13px;cursor:pointer;font-family:inherit;white-space:nowrap;flex:none}
body[data-lang="ja"] .lang-toggle .btn-ja,body[data-lang="zh"] .lang-toggle .btn-zh{background:var(--ink);color:#fff}
header.site{position:relative}
/* 速報滚动条 */
.ticker{display:flex;align-items:stretch;background:#111;color:#fff;overflow:hidden;margin:16px 0 0;border-radius:8px}
.ticker-top{margin:0;border-radius:0;position:sticky;top:0;z-index:50}
.rel-time{color:var(--ink);font-weight:700}
.auto-note{font-size:12px;color:var(--muted);font-weight:400;white-space:nowrap}
.ticker .tag{background:#111;color:#fff;font-weight:900;letter-spacing:.2em;padding:7px 14px;white-space:nowrap;display:flex;align-items:center;gap:8px;border-right:1px solid #333}
.ticker .tag i{width:8px;height:8px;border-radius:50%;background:#fff;animation:pulse 1.2s infinite}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.25}}
.ticker .track{overflow:hidden;flex:1;display:flex;align-items:center}
.ticker .inner{display:inline-flex;gap:56px;white-space:nowrap;padding-left:24px;animation:scroll 90s linear infinite}
.ticker:hover .inner,.ticker:focus-within .inner{animation-play-state:paused}
@keyframes scroll{from{transform:translateX(0)}to{transform:translateX(-50%)}}
.ticker a{color:#fff;font-size:14px;padding:10px 0}
.ticker a:hover{opacity:.75}
.ticker time{color:#A1A1AA;font-size:12px;margin-right:8px}
/* 分类导航 */
/* 首页布局 */
.layout{display:grid;grid-template-columns:minmax(0,1fr) 320px;gap:48px;padding:12px 0}
@media(max-width:900px){.layout{grid-template-columns:1fr;gap:32px}}
.lead{border-bottom:1px solid var(--line);padding-bottom:32px;margin-bottom:32px}
.lead .art,.card .art,.hero-art,.body-art{overflow:hidden;border-radius:10px}
.lead .art svg,.card .art svg,.hero-art svg,.body-art svg{width:100%;height:auto;display:block;border-radius:10px}
.lead .art img,.lead .art svg,.card .art img,.card .art svg{transition:transform .4s ease}
.card:hover .art img,.card:hover .art svg,.lead:hover .art img,.lead:hover .art svg{transform:scale(1.02)}
img.photo{width:100%;aspect-ratio:3/2;object-fit:cover;display:block;border-radius:10px;background:var(--hair)}
/* 无图/加载失败占位：中性灰块，统一 3:2，与真实照片同尺寸，不用 SVG 插画作封面 */
.photo-fallback{width:100%;aspect-ratio:3/2;display:flex;align-items:center;justify-content:center;background:linear-gradient(135deg,#E4E4E7,#F4F4F5);color:var(--faint);border-radius:10px;font-family:'Noto Serif JP',serif;font-size:15px;letter-spacing:.35em}
.photo-fallback span{opacity:.8}
/* 图片容器裁切（3:2 统一尺寸的核心保障）：容器本身定 3:2 画框并裁掉溢出，
   img 用 height:100% + object-fit:cover 填满画框。只靠 img 自身 aspect-ratio
   在部分浏览器里会被 width/height 属性或 height:auto 规则顶掉，导致竖图
   按原比例撑高；容器画框不依赖图片自身，任何原图都只能显示为 3:2。 */
.photo-box{display:block;position:relative;width:100%;aspect-ratio:3/2;overflow:hidden;border-radius:2px;background:var(--hair)}
.photo-box img.photo{width:100%;height:100%;object-fit:cover;display:block;border-radius:0}
.photo-box .photo-fallback{position:absolute;inset:0;width:100%;height:100%;border-radius:0}
a.art{display:block}
.rank .photo-box .photo-fallback{font-size:8px;letter-spacing:.05em}
/* 图片来源小字（灰色，图片上方） */
.photo-src{font-size:10.5px;letter-spacing:.08em;color:var(--faint);text-transform:uppercase;margin-bottom:6px}
/* 卡片间细灰线分隔；系列/数据区标题衬线 */
.card{border-bottom:1px solid var(--hair);padding-bottom:18px}
.series3 h3,.data-main h3,.data-grid h3{font-family:'Noto Serif JP','Noto Serif SC',serif}
/* 正文内链接深蓝 */
.body a{color:var(--blue);text-decoration:underline;text-underline-offset:3px}
/* 顶部浅蓝横幅（标语+订阅 CTA） */
.top-banner{background:var(--sky);border-bottom:1px solid var(--line)}
.top-banner .wrap{display:flex;align-items:center;gap:16px;min-height:48px;padding-top:6px;padding-bottom:6px}
.top-banner p{font-size:14px;color:var(--ink)}
.top-banner .cta-red{margin-left:auto}
/* 页脚手风琴（默认收起，右侧 ⊕） */
.foot-acc{border-top:1px solid #333}
.foot-acc details{border-bottom:1px solid #333}
.foot-acc summary{list-style:none;cursor:pointer;display:flex;align-items:center;min-height:52px;font-size:15px;font-weight:700;letter-spacing:.1em;color:#fff}
.foot-acc summary::-webkit-details-marker{display:none}
.foot-acc summary::after{content:"⊕";margin-left:auto;font-size:20px;color:#A1A1AA}
.foot-acc details[open] summary::after{content:"⊖"}
.foot-acc details a{display:block;padding:10px 0;color:#D4D4D8;font-size:14px}
.foot-acc details a:hover{color:#fff;text-decoration:underline;text-underline-offset:3px}
.foot-big{padding:36px 0 8px;color:#71717A}
.foot-big .name{font-family:'Shippori Mincho B1','Noto Serif JP',serif;font-size:clamp(34px,7vw,64px);font-weight:900;line-height:1.1;letter-spacing:.04em}
.foot-big .tag{font-size:15px;margin-top:10px;font-style:italic}
.foot-policies{padding:20px 0 8px;border-top:1px solid #333}
.foot-policies a{color:#A1A1AA;font-size:13px;margin-right:22px}
.foot-policies a:hover{color:#fff;text-decoration:underline;text-underline-offset:3px}
.photo-fig{margin:0}
.photo-credit{font-size:11px;color:var(--faint);margin-top:6px;text-align:right}
.photo-credit a{color:var(--faint);text-decoration:underline}
.kicker{color:var(--ink);font-weight:900;letter-spacing:.2em;font-size:11px}
.kicker::before{content:"";display:inline-block;width:24px;height:2px;background:var(--ink);vertical-align:middle;margin-right:8px}
.lead h2{font-family:'Noto Serif JP','Noto Serif SC',serif;font-size:clamp(26px,3.8vw,38px);line-height:1.4;margin:10px 0;text-wrap:balance;letter-spacing:.01em}
.lead .zh-title,.card .zh-title{color:var(--muted)}
.summary{color:var(--summary);line-height:1.8}
.meta{font-size:12px;color:var(--faint);margin-top:10px;letter-spacing:.04em}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:28px}
.card{border-top:1px solid var(--ink);padding-top:14px;transition:transform .18s ease}
.card:hover{transform:translateY(-2px)}
.card h3{font-family:'Noto Serif JP','Noto Serif SC',serif;font-size:18px;line-height:1.55;margin:10px 0 4px;text-wrap:balance}
.card h3 a:hover,.card a:hover h3{text-decoration:underline;text-underline-offset:4px}
section.cat{margin:0 0 48px}
section.cat>h2{font-family:'Noto Serif JP',serif;font-size:20px;letter-spacing:.08em;border-bottom:1px solid var(--ink);padding-bottom:10px;margin-bottom:20px}
.list-item{display:block;padding:20px 0;border-bottom:1px solid var(--line)}
.list-item .thumb{width:100%;margin-bottom:12px;display:block}
.list-item .thumb svg{width:100%;height:auto;display:block;border-radius:8px}
.list-item .thumb img.photo{border-radius:8px}
.rank .rthumb{width:72px;flex:none;display:block}
.rank .rthumb svg{width:100%;height:auto;display:block;border-radius:8px}
.list-item h3{font-family:'Noto Serif JP',serif;font-size:17px;line-height:1.5;text-wrap:balance}
.list-item h3 a:hover{text-decoration:underline;text-underline-offset:4px}
/* 右栏排行：三列定死（序号 28px / 缩略图 72px / 标题自适应），不用 flex——
   万一某天又有游离元素混进来，grid 列宽也不会被挤，标题列 minmax(0,1fr)
   保证横排换行、宽度够用。缩略图里绝不放署名行（见 cover_html no_credit），
   万一漏网也有下面这条兜底直接隐藏。 */
aside .box{border-top:2px solid var(--ink);padding-top:14px;margin-bottom:36px}
aside .box h2{font-family:'Noto Serif JP',serif;font-size:18px;letter-spacing:.06em;margin-bottom:12px}
.rank li{list-style:none;display:grid;grid-template-columns:28px 72px minmax(0,1fr);gap:12px;padding:10px 0;border-bottom:1px solid var(--line);align-items:center}
.rank li>*{min-width:0}
.rank .rthumb .photo-src{display:none}
.rank .no{font-family:'Noto Serif JP',serif;font-size:20px;font-weight:900;color:var(--ink);line-height:1.2;min-width:26px;text-align:center}
.rank .no.top3{background:var(--ink);color:#fff;border-radius:50%;width:28px;height:28px;min-width:28px;display:inline-flex;align-items:center;justify-content:center;font-size:14px}
.rank a{font-size:14px;line-height:1.55;overflow-wrap:anywhere}
.rank a:hover{text-decoration:underline;text-underline-offset:3px}
/* 文章页 */
article.page{max-width:760px;margin:0 auto;padding:32px 20px 10px}
article.page h1{font-family:'Noto Serif JP','Noto Serif SC',serif;font-size:clamp(26px,4.4vw,38px);line-height:1.45;margin:12px 0 6px;text-wrap:balance;letter-spacing:.01em}
article.page .zh-title{font-family:'Noto Serif SC',serif;font-size:19px;color:var(--muted)}
article.page .lead-summary{border-left:2px solid var(--ink);padding:4px 0 4px 16px;margin:20px 0;font-size:16.5px;line-height:1.9;color:var(--lead)}
article.page .body p{margin:0 0 20px;font-size:17px;line-height:2}
.body-art,.hero-art{margin:24px 0}
.video{position:relative;aspect-ratio:16/9;margin:24px 0;background:#000;border-radius:10px;overflow:hidden}
.video iframe{position:absolute;inset:0;width:100%;height:100%;border:0}
/* 分享行 */
.share{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:16px 0}
/* 首页 X 时间线：嵌套在 .wrap 里，限制宽度，手机端占满 */
.x-timeline{max-width:560px;margin:8px 0}
.share a,.share button{border:0;cursor:pointer;color:#fff;font-size:13px;font-weight:700;padding:0;width:44px;height:44px;min-height:44px;display:inline-flex;align-items:center;justify-content:center;border-radius:50%;font-family:inherit;background:#111;transition:opacity .18s ease}
.share .copy{background:var(--surface);color:var(--ink);border:1px solid var(--ink)}
.share a:hover,.share button:hover{opacity:.82;color:#fff}
.share .copy:hover{color:var(--ink)}
/* 分享图标: 内联 SVG, currentColor 跟随按钮文字颜色, 深色模式/手机端同样生效 */
.share a,.share button{gap:6px}
.share a svg,.share button svg{width:20px;height:20px;flex:none;display:block}
.share svg text{font-family:Arial,'Helvetica Neue',sans-serif}
/* 各设备图标尺寸: 16px 通用, 小屏按钮收窄内边距但触摸目标仍不小于 44px */
@media(max-width:640px){.share a,.share button{padding:0;width:44px;height:44px;min-height:44px}.share a svg,.share button svg{width:20px;height:20px}}
.related{max-width:760px;margin:10px auto;padding:0 20px 20px}
.related h2{font-family:'Noto Serif JP',serif;font-size:20px;letter-spacing:.06em;border-bottom:1px solid var(--ink);padding-bottom:10px;margin-bottom:16px}
/* 页脚 */
footer{border-top:1px solid var(--ink);margin-top:48px;padding:32px 0 48px;text-align:center}
footer .logo{width:46px;height:46px;border-radius:50%;object-fit:cover;border:1px solid var(--line)}
footer p{font-size:13px;color:var(--muted);margin-top:8px}
/* 页眉工具（搜索/刷新） */
.header-tools{position:absolute;top:18px;left:20px;display:flex;gap:8px}
.header-tools a,.header-tools button{border:1px solid var(--line);background:var(--surface);border-radius:999px;padding:6px 14px;min-height:44px;display:inline-flex;align-items:center;font-size:13px;font-weight:700;cursor:pointer;font-family:inherit;color:var(--ink);transition:background .18s ease,color .18s ease}
.header-tools a:hover,.header-tools button:hover{background:var(--ink);color:#fff}
@media(max-width:640px){.header-tools{left:12px}.lang-toggle{right:12px}.header-tools a,.header-tools button,.lang-toggle button{padding:5px 10px;font-size:12px}}
/* 下拉刷新指示 */
#ptr{position:fixed;top:0;left:0;right:0;height:0;overflow:hidden;background:#111;color:#fff;text-align:center;font-size:13px;font-weight:700;letter-spacing:.15em;z-index:99;display:flex;align-items:center;justify-content:center;transition:height .15s}
/* 搜索页 */
.search-box{display:flex;gap:10px;margin:26px 0 8px}
.search-box input{flex:1;border:1px solid var(--line);border-radius:999px;padding:12px 20px;font-size:16px;font-family:inherit;background:var(--surface);color:var(--ink)}
.search-box input:focus{outline:2px solid var(--ink);border-color:var(--ink)}
.search-count{font-size:13px;color:var(--muted);margin-bottom:10px}
.search-empty{padding:40px 0;text-align:center;color:var(--muted)}
/* 排行 */
.rank-note{font-size:11px;color:var(--faint);margin-top:8px}
.rank .cat-tag{font-size:11px;color:var(--ink);font-weight:700;letter-spacing:.1em}
/* 相关文章卡片 */
.related{max-width:1180px}
.related .grid{grid-template-columns:repeat(auto-fill,minmax(220px,1fr))}
/* 评论区（宽度贴合正文栏：article.page max-width 760px + 左右 20px） */
.comments{width:100%;max-width:760px;margin:26px auto 10px;padding:0 20px;box-sizing:border-box}
.comments h2{font-family:'Noto Serif JP',serif;font-size:20px;letter-spacing:.06em;border-bottom:1px solid var(--ink);padding-bottom:10px;margin-bottom:16px}
#disqus_thread{width:100%;max-width:100%;box-sizing:border-box}
#disqus_thread iframe{width:100%!important;max-width:100%!important;box-sizing:border-box}
@media(max-width:640px){.comments{padding:0 20px}}
/* 返回键（文章/分类/搜索页顶部） */
.back-row{margin:18px 0 0}
article.page .back-row{margin:0 0 16px}
.back-btn{display:inline-flex;align-items:center;gap:8px;min-height:44px;padding:10px 18px;border:1px solid var(--ink);border-radius:999px;background:var(--surface);color:var(--ink);font-size:14px;font-weight:700;line-height:1;cursor:pointer;transition:background .18s ease,color .18s ease}
.back-btn .arrow{color:var(--ink);font-size:17px;font-weight:900;line-height:1}
.back-btn:hover{background:var(--ink);color:#fff}
.back-btn:hover .arrow{color:#fff}
.back-btn:active{transform:translateY(1px)}
/* PWA 安装按钮（页脚） */
.install-row{margin:18px 0 4px}
.install-btn{display:inline-flex;align-items:center;gap:8px;min-height:44px;padding:11px 22px;border:0;border-radius:999px;background:#111;color:#fff;font-size:15px;font-weight:900;letter-spacing:.06em;cursor:pointer;font-family:inherit;box-shadow:0 4px 16px rgba(0,0,0,.18);transition:background .18s ease}
.install-btn:hover{background:#000}
.install-btn .ico{font-size:17px;line-height:1}
.install-hint{font-size:12px;color:var(--muted);margin-top:8px}
.install-guide{display:none;position:fixed;inset:0;background:rgba(0,0,0,.55);z-index:100;align-items:center;justify-content:center;padding:20px}
.install-guide.open{display:flex}
.install-guide .box{background:var(--surface);border-radius:14px;max-width:380px;width:100%;padding:26px 24px;text-align:left;box-shadow:0 12px 40px rgba(0,0,0,.3)}
.install-guide h3{font-family:'Noto Serif JP','Noto Serif SC',serif;font-size:19px;margin-bottom:12px}
.install-guide ol{margin:0 0 16px 20px;font-size:15px;line-height:1.9}
.install-guide .close-btn{display:block;width:100%;min-height:44px;border:0;border-radius:999px;background:var(--ink);color:var(--paper);font-size:15px;font-weight:700;cursor:pointer;font-family:inherit}

/* 完善: 进度条/回顶/上下篇/信息页/页脚导航/404 */
#progress{position:fixed;top:0;left:0;height:2px;width:0;background:#111;z-index:120}
#to-top{display:none;position:fixed;right:max(18px,calc(50vw - 660px));bottom:18px;width:48px;height:48px;border-radius:50%;border:1px solid var(--ink);background:var(--surface);color:var(--ink);font-size:20px;cursor:pointer;opacity:0;pointer-events:none;transition:opacity .2s;z-index:110;box-shadow:0 2px 10px rgba(0,0,0,.18)}
#to-top.show{opacity:.92;pointer-events:auto}
@media(min-width:1400px){#to-top{display:block}}
#to-top:hover{background:var(--ink);color:var(--paper)}
/* 页脚里的回到顶部（文档流按钮，任何宽度都不压正文） */
.to-top-inline{display:inline-flex;align-items:center;gap:6px;min-height:44px;padding:10px 22px;border:1px solid #52525B;border-radius:999px;background:transparent;color:#fff;font-size:14px;font-weight:700;cursor:pointer;font-family:inherit;margin:0 0 18px}
.to-top-inline:hover{background:#fff;color:#000}
.prev-next{display:grid;grid-template-columns:1fr 1fr;gap:16px;max-width:760px;margin:26px auto 6px;padding:0 20px}
.prev-next a{border:1px solid var(--line);border-radius:12px;padding:14px 16px;min-height:64px;background:var(--surface);transition:border-color .18s ease,box-shadow .18s ease}
.prev-next a:hover{border-color:var(--ink);box-shadow:0 4px 16px rgba(0,0,0,.08)}
.prev-next .dir{font-size:11px;letter-spacing:.18em;color:var(--ink);font-weight:900}
.prev-next .t{font-family:'Noto Serif JP','Noto Serif SC',serif;font-size:15px;line-height:1.5;margin-top:4px}
.prev-next .next{text-align:right}
@media(max-width:640px){.prev-next{grid-template-columns:1fr}.prev-next .next{text-align:left}}
.read-meta{font-size:12px;color:var(--muted);margin-top:4px}
.info-page{max-width:760px;margin:0 auto;padding:30px 20px 10px}
.info-page h1{font-family:'Noto Serif JP','Noto Serif SC',serif;font-size:clamp(26px,4vw,36px);margin:10px 0 18px;text-wrap:balance}
.info-page h2{font-family:'Noto Serif JP','Noto Serif SC',serif;font-size:20px;margin:26px 0 8px;border-bottom:1px solid var(--ink);padding-bottom:8px}
.info-page p,.info-page li{font-size:15.5px;line-height:1.9;color:var(--summary)}
.info-page ul{margin:0 0 12px 22px}
.copyrow{display:flex;gap:8px;align-items:center;margin:12px 0 24px;flex-wrap:wrap}
.copyrow code{background:var(--surface);border:1px solid var(--line);padding:6px 10px;border-radius:8px;word-break:break-all;font-size:13px}
.copyrow button{background:#111;color:#fff;border:0;border-radius:999px;padding:8px 16px;min-height:44px;font-size:14px;cursor:pointer}
.copyrow button:active{background:#000}
footer nav.foot{display:flex;gap:6px;flex-wrap:wrap;justify-content:center;margin:16px 0 4px}
footer nav.foot a{padding:8px 12px;min-height:44px;display:inline-flex;align-items:center;font-weight:700;font-size:14px;border-radius:999px}
footer nav.foot a:hover{background:var(--ink);color:var(--paper)}
.notfound{max-width:760px;margin:0 auto;padding:50px 20px 10px;text-align:center}
.notfound h1{font-family:'Noto Serif JP',serif;font-size:56px;color:var(--ink)}
.notfound .latest{text-align:left;margin-top:34px}
.notfound .latest h2{font-family:'Noto Serif JP',serif;font-size:20px;border-bottom:1px solid var(--ink);padding-bottom:8px}
:focus-visible{outline:2px solid var(--ink);outline-offset:2px}
@media(max-width:640px){body{overflow-x:clip}.wrap{padding:0 18px}.masthead h1{letter-spacing:.08em}section.cat{margin:0 0 36px}.grid{gap:24px}}
/* 深色模式: 跟随系统，黑白 */
@media(prefers-color-scheme:dark){
:root{--ink:#FAFAFA;--paper:#0A0A0A;--surface:#171717;--muted:#A1A1AA;--faint:#71717A;--line:#27272A;--hair:#1F1F1F;--summary:#D4D4D8;--lead:#E4E4E7;color-scheme:dark}
.masthead .logo,footer .logo{border-color:var(--line)}
body[data-lang="ja"] .lang-toggle .btn-ja,body[data-lang="zh"] .lang-toggle .btn-zh{background:var(--ink);color:#0A0A0A}
.card,section.cat>h2,.related h2,.comments h2{border-color:var(--line)}
.rank .no.top3{background:var(--ink);color:#0A0A0A}
img.photo{filter:brightness(.94)}
.install-guide .box{background:var(--surface);color:var(--ink)}
#disqus_thread{color-scheme:dark}
.ticker{background:#000}
.share a,.share button{background:#FAFAFA;color:#111}
.share .copy{background:transparent;color:#FAFAFA;border-color:#FAFAFA}
.install-btn,.copyrow button{background:#FAFAFA;color:#111}
#progress{background:#FAFAFA}
}
@media(prefers-reduced-motion:reduce){.ticker .inner{animation:none}.card,.lead .art img,.card .art img{transition:none}}
/* ProPublica 風 redesign: 吸顶栏/头条/横向滚动/主题/系列/页尾三层 —— 黑白不变 */
.spacer{flex:1;min-width:0}
.iconbtn{border:1px solid var(--line);background:var(--surface);border-radius:2px;min-width:44px;min-height:44px;display:inline-flex;align-items:center;justify-content:center;font-size:18px;cursor:pointer;color:var(--ink);flex:none}
.pp-mast-right .lang-toggle{position:static;border-radius:2px}
.masthead{padding:28px 0 16px}
.lead .art,.card .art,.hero-art,.body-art{border-radius:2px}
.lead .art svg,.card .art svg,.hero-art svg,.body-art svg{border-radius:2px}
.lead .art img,.card .art img{border-radius:2px}
img.photo{aspect-ratio:3/2;border-radius:2px}
.list-item .thumb svg,.list-item .thumb img.photo,.rank .rthumb svg,.rank .rthumb img.photo{border-radius:2px}
/* 头条区: 1 大 + 4-5 小, 细黑线分隔 */
.sub-list .sub-item{padding:18px 0;border-bottom:1px solid var(--line)}
.sub-list .sub-item:first-child{padding-top:4px}
.sub-list .sub-item:last-child{border-bottom:0}
.sub-item h3{font-family:'Noto Serif JP','Noto Serif SC',serif;font-size:19px;line-height:1.5;text-wrap:balance;margin:6px 0}
.sub-item h3 a:hover{text-decoration:underline;text-underline-offset:4px}
.sub-item .rel{font-size:13px;margin-top:8px;color:var(--muted)}
/* 相关链接: 每条独占一行 + 细线分隔, 不再两条连在一起、换行粘连 */
.sub-item .rel a{display:block;font-weight:700;text-decoration:underline;text-underline-offset:3px;color:var(--ink);padding:7px 0;border-top:1px solid var(--hair);line-height:1.6}
.sub-item .rel a:first-child{border-top:0}
/* 区块标题: 大号衬线左对齐, 上下留白大 */
.sec{margin:72px 0 0}
.sec-head{display:flex;align-items:baseline;gap:16px;border-bottom:2px solid var(--ink);padding-bottom:12px;margin-bottom:24px;flex-wrap:wrap}
.sec-head h2{font-family:'Noto Serif JP','Noto Serif SC',serif;font-size:clamp(24px,3vw,32px);font-weight:900;letter-spacing:.04em;line-height:1.3}
.sec-head .more{margin-left:auto;font-size:13px;font-weight:700;letter-spacing:.1em;white-space:nowrap}
.sec-head .more:hover{text-decoration:underline;text-underline-offset:3px}
/* 横向滚动卡片区 */
.hscroll{display:flex;gap:24px;overflow-x:auto;scroll-snap-type:x mandatory;padding-bottom:12px;-webkit-overflow-scrolling:touch}
.hscroll>*{scroll-snap-align:start;flex:0 0 min(300px,78vw)}
/* 横滚卡片之间加竖线分隔：窄屏滚动时相邻卡片标题不再视觉粘连 */
.hscroll .card{border-left:1px solid var(--line);padding-left:20px}
.hscroll .card:first-child{border-left:0;padding-left:0}
.scroll-btns{display:flex;gap:8px;margin-left:auto}
.scroll-btns button{width:44px;height:44px;border:1px solid var(--ink);background:var(--surface);color:var(--ink);font-size:18px;cursor:pointer;border-radius:2px;font-family:inherit}
.scroll-btns button:hover{background:var(--ink);color:var(--paper)}
/* 主题词: 纯文字链接平铺 + 搜索框 */
.topics{display:flex;flex-wrap:wrap;gap:4px 28px;align-items:center}
.topics a{font-size:16px;font-weight:700;padding:10px 0;min-height:44px;display:inline-flex;align-items:center}
.topics a:hover{text-decoration:underline;text-underline-offset:4px}
.topics .search-inline{margin-left:auto;display:flex;gap:8px}
.topics .search-inline input{border:1px solid var(--ink);border-radius:2px;padding:10px 14px;min-height:44px;font-size:15px;font-family:inherit;background:var(--surface);color:var(--ink);width:min(260px,52vw)}
.topics .search-inline button{background:var(--ink);color:var(--paper);border:0;border-radius:2px;padding:10px 18px;min-height:44px;font-size:14px;font-weight:700;cursor:pointer;font-family:inherit}
/* 系列聚合: 1 主视觉 + 4-5 条子文 */
/* 数据/工具与影响: 两栏 */
/* 页尾三层: 浅色支持区 + 深色订阅卡 + 黑色页脚 */
.foot-support{background:var(--sky);border-top:1px solid var(--ink);padding:32px 0;text-align:center}
.foot-support h2 em{color:var(--blue);font-family:'Shippori Mincho B1','Noto Serif JP',serif;font-style:italic}
.foot-support h2{font-family:'Noto Serif JP','Noto Serif SC',serif;font-size:26px;margin-bottom:10px}
.foot-support p{color:var(--summary);line-height:1.9}
.foot-support .more{font-weight:700;text-decoration:underline;text-underline-offset:3px}
.foot-subscribe{background:#2B2B2B;color:#fff;padding:44px 0;text-align:center}
.foot-subscribe h2{font-family:'Noto Serif JP','Noto Serif SC',serif;font-size:26px;margin-bottom:10px}
.foot-subscribe p{color:#D4D4D8;line-height:1.9}
.foot-subscribe .install-btn{background:#fff;color:#111}
.foot-subscribe .install-btn:hover{background:#E4E4E7}
.foot-subscribe .install-hint{color:#A1A1AA}
.foot-subscribe a.rsslink{color:#fff;text-decoration:underline;text-underline-offset:3px}
footer.dark{background:#000;color:#fff;border-top:0;margin-top:0;padding:28px 0 40px;text-align:left}
footer.dark p{color:#A1A1AA}
footer.dark details{border-bottom:1px solid #27272A;padding:6px 0}
footer.dark summary{cursor:pointer;font-weight:700;min-height:44px;display:flex;align-items:center;list-style:none;font-size:15px}
footer.dark summary::-webkit-details-marker{display:none}
footer.dark details a{display:block;padding:8px 0;min-height:44px;color:#fff}
footer.dark .copy{text-align:center;margin-top:24px}
/* 英文专有名词不拆散：日文标题可在字间断行（word-break:normal），
   拉丁单词（YAIBA 等）只在字间断点处断行，单个超长词才用 anywhere 兜底；
   之前 keep-all + break-word 会让无空格长标题整段不可断，撑出横向滚动 */
h1,h2,h3,.photo-credit,.ticker a,.kicker,.meta,.sub-item .rel{word-break:normal;overflow-wrap:anywhere}
.photo-credit{word-break:normal;overflow-wrap:anywhere}
/* flex/grid 子项允许收缩到 0，防止长标题把列表顶出视宽 */
.list-item>div,.rank li>a,.layout>*,.card,.sub-item{min-width:0}
/* 全局横向溢出兜底（clip 不破坏 sticky 吸顶） */
html,body{overflow-x:clip}
@media(prefers-color-scheme:dark){
.scroll-btns button:hover{background:var(--ink);color:#0A0A0A}
.topics .search-inline button{background:var(--ink);color:#0A0A0A}
.foot-subscribe{background:#2B2B2B;border-top:1px solid var(--line)}
}
"""

CSS2 = """
.minibar{position:fixed;top:0;left:0;right:0;z-index:120;background:var(--paper);border-bottom:2px solid var(--ink);transform:translateY(-102%);transition:transform .25s ease}
.minibar.show{transform:translateY(0)}
.minibar .wrap{display:flex;align-items:center;gap:10px;min-height:56px}
.mini-brand{display:flex;align-items:center;gap:10px;min-height:44px}
.mini-brand img{width:28px;height:28px;border-radius:50%;object-fit:cover}
.mini-brand b{font-family:'Shippori Mincho B1','Noto Serif JP',serif;font-size:18px;white-space:nowrap}
.cta-red{background:#F04B36;color:#fff;font-weight:900;font-size:14px;letter-spacing:.06em;padding:10px 22px;min-height:44px;display:inline-flex;align-items:center;border-radius:999px;white-space:nowrap;border:0;cursor:pointer;font-family:inherit}
.cta-red:hover{opacity:.88;color:#fff}
.pill-btn{border:1px solid var(--line);background:var(--surface);border-radius:999px;padding:10px 20px;min-height:44px;font-size:14px;font-weight:700;cursor:pointer;font-family:inherit;color:var(--ink)}
.pill-btn:hover{background:var(--ink);color:var(--paper)}
.iconbtn.round{border-radius:50%}
.pp-masthead{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:24px;align-items:start;padding:20px 0 12px}
.pp-kicker{font-family:'Oswald','Noto Sans JP',sans-serif;font-size:13px;letter-spacing:.42em;color:var(--faint);font-weight:600;text-transform:uppercase}
.pp-logo{font-size:clamp(58px,11vw,138px);font-weight:800;line-height:1.05;letter-spacing:.02em;margin:6px 0 10px;font-family:'Shippori Mincho B1','Noto Serif JP','Noto Serif SC',serif}
.pp-tagline{font-size:19px;color:var(--muted);font-family:'Shippori Mincho B1','Noto Serif JP',serif}
.pp-mast-right{display:flex;gap:10px;align-items:center;padding-bottom:0;padding-top:6px;flex-wrap:nowrap;justify-content:flex-end}
.ppnav{border-top:1px solid var(--line);border-bottom:1px solid var(--line)}
.ppnav-in{display:flex;align-items:center;gap:22px;min-height:52px;flex-wrap:wrap}
.ppnav-label{font-size:12px;letter-spacing:.14em;color:var(--faint);font-weight:700;text-transform:uppercase}
.ppnav a.feat{font-weight:900;font-size:16px;padding:12px 0;min-height:44px;display:inline-flex;align-items:center}
.ppnav a.feat:hover{text-decoration:underline;text-underline-offset:4px}
.ppnav a.ppnav-r{font-size:14px;color:var(--muted)}
.ppnav a.ppnav-r:hover{color:var(--ink);text-decoration:underline;text-underline-offset:3px}
.lead2{display:block;padding:36px 0 44px;border-bottom:1px solid var(--line)}
.lead2 h1{font-family:'Shippori Mincho B1','Noto Serif JP','Noto Serif SC',serif;font-weight:900;font-size:clamp(30px,4vw,44px);line-height:1.55;margin:16px 0;text-wrap:balance}
.lead2 h1 a{text-decoration:underline;text-underline-offset:6px;text-decoration-thickness:2px}
.lead2 .summary{font-size:16px;line-height:1.9}
.byline{font-size:12px;letter-spacing:.12em;color:var(--faint);text-transform:uppercase;margin-top:14px}
.rel-links{margin-top:14px}
.rel-links a{display:block;font-size:14px;font-weight:700;padding:8px 0;border-top:1px solid var(--hair);line-height:1.6}
.rel-links a:hover{text-decoration:underline;text-underline-offset:3px}
.lead-cap{font-size:10.5px;letter-spacing:.08em;color:var(--faint);text-transform:uppercase;margin-top:8px}
.story-row{display:grid;grid-template-columns:5fr 3.4fr 3.1fr;gap:32px;padding:28px 0;border-bottom:1px solid var(--line);align-items:start}
.story-row h2{font-size:clamp(25px,3vw,36px);line-height:1.4;margin:8px 0;text-wrap:balance}
.story-row h2 a:hover{text-decoration:underline;text-underline-offset:4px}
.story-row .summary{font-size:15px}
.side-links{border-left:1px solid var(--line);padding-left:20px;min-width:0}
.side-links a{display:block;font-size:14.5px;font-weight:700;line-height:1.6;padding:12px 0;border-bottom:1px solid var(--hair)}
.side-links a:hover{text-decoration:underline;text-underline-offset:3px}
.side-links .lbl{font-size:11px;letter-spacing:.18em;color:var(--faint);font-weight:900;text-transform:uppercase}
.pod-tag{display:inline-flex;align-items:center;gap:6px;font-size:12px;font-weight:900;letter-spacing:.1em;border:1px solid var(--ink);border-radius:999px;padding:5px 12px}
.mission{background:var(--band);border-top:1px solid var(--line);border-bottom:1px solid var(--line);padding:64px 0;margin:72px 0 8px}
.mission-in{max-width:1020px;margin:0 auto;padding:0 28px}
.mission p{font-size:clamp(23px,3vw,36px);font-weight:700;line-height:1.5;font-family:'Shippori Mincho B1','Noto Serif JP',serif}
.mission a{color:var(--blue);text-decoration:underline;text-underline-offset:3px}
.mission .pill-btn{margin-top:24px}
.card.sq img.photo{aspect-ratio:3/2}
.scroll-btns button{border-radius:50%}
.topics-band{background:var(--band);border-top:1px solid var(--line);border-bottom:1px solid var(--line);padding:56px 0;margin:72px 0 8px}
.topics-search{max-width:760px;margin:0 auto 28px}
.topics-search form{display:flex;gap:8px}
.topics-search input{flex:1;border:1px solid var(--ink);border-radius:999px;padding:0 20px;min-height:48px;font-size:16px;font-family:inherit;background:var(--surface);color:var(--ink)}
.topics-search button{background:var(--ink);color:var(--paper);border:0;border-radius:999px;padding:0 22px;min-height:48px;font-size:15px;font-weight:700;cursor:pointer;font-family:inherit}
.tiles{display:block}
.tile{display:block;background:transparent;color:var(--ink);border:0;border-bottom:1px solid var(--hair);border-radius:0;min-height:44px;text-align:left;padding:16px 0;font-family:'Noto Sans JP',sans-serif;font-size:18px;font-weight:400;line-height:1.7}
.tile:hover{background:transparent;color:var(--blue);text-decoration:underline;text-underline-offset:4px}
.tile small{display:none}
.tiles-empty{display:none;text-align:center;color:var(--muted);padding:20px 0}
.series3{display:grid;grid-template-columns:5.4fr 3.4fr 3.1fr;gap:32px}
.series3 h3{font-size:21px;line-height:1.5;margin:10px 0}
.series3 h3 a:hover{text-decoration:underline;text-underline-offset:4px}
.data-zone{display:grid;grid-template-columns:7fr 5fr;gap:32px}
.data-main img.photo{aspect-ratio:3/2}
.data-main h3{font-size:clamp(24px,3vw,34px);line-height:1.4;margin:12px 0}
.data-main h3 a:hover{text-decoration:underline;text-underline-offset:4px}
.data-grid{display:grid;grid-template-columns:1fr 1fr;gap:20px}
.data-grid h3{font-size:19px;line-height:1.5;margin:8px 0}
.data-grid h3 a:hover{text-decoration:underline;text-underline-offset:4px}
.catlist{display:grid;grid-template-columns:1fr 1fr;gap:32px}
.catlist .cell{border-top:2px solid var(--ink);padding-top:14px}
/* ProPublica 顺序: 次头条列表 / 播客条 / 线索条 / 影响区 */
.sub-item{display:block;padding:28px 0;border-bottom:1px solid var(--line)}
.sub-item .sub-thumb{width:100%;margin-bottom:14px}
.sub-item .sub-thumb img.photo{border-radius:2px}
.sub-item>div{min-width:0}
@media(max-width:640px){.sub-item .sub-thumb{width:100%}}
.pod-strip{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:24px}
.tip-strip{background:#fff;border-top:1px solid var(--line);padding:28px 0;text-align:center}
.tip-strip p{color:var(--summary);line-height:1.9}
.tip-strip a{font-weight:700;text-decoration:underline;text-underline-offset:3px}
.series-lead{color:var(--summary);line-height:1.9;margin:0 0 20px}
.foot-grid{display:grid;grid-template-columns:2fr 1fr 1fr 1fr;gap:32px;padding:8px 0 24px}
.foot-grid h4{font-size:15px;letter-spacing:.1em;margin-bottom:12px;color:#fff}
.foot-grid a{display:block;padding:7px 0;color:#fff;font-size:14px}
.foot-grid a:hover{text-decoration:underline;text-underline-offset:3px}
.foot-brand .pp-logo-sm{font-size:44px;font-weight:800;line-height:1.1;font-family:'Shippori Mincho B1','Noto Serif JP',serif}
.foot-brand p{color:#A1A1AA;font-size:14px;line-height:1.8;margin-top:10px}
.bottom-bar{position:fixed;left:0;right:0;bottom:0;z-index:100;background:var(--band);border-top:1px solid var(--ink);padding:14px 0;transition:transform .3s ease}
/* 滚动到底部（页脚进入视口）或分享行滑到固定条高度内时自动收起，让出页脚版权行和分享行；滑回去再出现 */
.bottom-bar.bar-hidden{transform:translateY(110%)}
.bottom-bar .wrap{display:flex;align-items:center;gap:20px}
.bottom-bar h3{font-size:20px}
.bottom-bar p{font-size:14px;color:var(--muted)}
.bottom-bar .bar-btn{margin-left:auto;background:var(--ink);color:var(--paper);border-radius:999px;padding:12px 24px;min-height:44px;display:inline-flex;align-items:center;font-weight:900;white-space:nowrap}
.bar-close{border:0;background:transparent;font-size:18px;cursor:pointer;color:var(--ink);min-width:44px;min-height:44px}
body.has-bar{padding-bottom:118px}
.drawer{position:fixed;top:0;left:0;bottom:0;width:min(320px,85vw);background:var(--surface);z-index:210;transform:translateX(-102%);transition:transform .25s ease;padding:20px;overflow-y:auto}
.drawer.open{transform:translateX(0)}
.drawer-scrim{position:fixed;inset:0;background:rgba(0,0,0,.5);z-index:205;display:none}
.drawer-scrim.open{display:block}
.drawer .cap{font-size:11px;letter-spacing:.2em;color:var(--faint);font-weight:900;padding:16px 0 6px}
.drawer a{display:block;padding:12px 0;min-height:44px;font-weight:700;border-bottom:1px solid var(--hair)}
.drawer-close{border:1px solid var(--line);background:var(--surface);border-radius:50%;width:44px;height:44px;font-size:18px;cursor:pointer;color:var(--ink)}
.search-overlay{position:fixed;inset:0;background:var(--paper);z-index:220;display:none;flex-direction:column;align-items:center;justify-content:center;padding:20px}
.search-overlay.open{display:flex}
.search-overlay form{width:min(760px,100%);display:flex;gap:8px}
.search-overlay input{flex:1;border:0;border-bottom:2px solid var(--ink);background:transparent;font-size:clamp(22px,4vw,34px);font-family:'Shippori Mincho B1',serif;padding:12px 4px;color:var(--ink)}
.search-overlay input:focus{outline:none}
.search-close{position:absolute;top:20px;right:20px;border:1px solid var(--line);background:var(--surface);border-radius:50%;width:48px;height:48px;font-size:20px;cursor:pointer;color:var(--ink)}
@media(max-width:900px){.lead2,.story-row,.series3,.data-zone{grid-template-columns:1fr}.pp-masthead{grid-template-columns:minmax(0,1fr) auto;gap:12px}.pp-mast-right{justify-content:flex-end}.ppnav a.ppnav-r{display:none}.tiles{grid-template-columns:1fr 1fr}.foot-grid{grid-template-columns:1fr 1fr}.catlist{grid-template-columns:1fr}body.has-bar{padding-bottom:196px}.bottom-bar .wrap{flex-wrap:wrap}.mission{margin:40px 0 8px}}
@media(max-width:640px){.wrap{padding:0 18px}.pp-logo{font-size:clamp(44px,13vw,58px)}}
@media(prefers-color-scheme:dark){:root{--band:#171717;--tile:#171717;--sky:#1E2A33;--blue:#5DB3E0}body{background:#101010}.tile{color:#E4E4E7}.tile:hover{background:transparent;color:#5DB3E0}.bottom-bar{background:#171717}}
/* ============ 响应式全覆盖：320/360/375/414 手机、768/834 平板、1024/1280 笔记本、1440/1920 桌面、2560 超宽 ============
   目标：每档无横向溢出、无文字被裁、无按钮换行掉下去、无图片撑出屏幕；触摸目标 ≥44px；
   手机字不偏小、桌面字不偏大。只加断点规则，不动 3:2 图片容器、双语切换、速報置顶与最新列表顺序。 */
/* 全档通用：媒体与输入框不撑出视宽；搜索输入框允许收缩 */
img,svg,video,iframe{max-width:100%}
.search-overlay input,.topics-search input,.search-box input,.topics .search-inline input{min-width:0}
/* ---- 平板 768/834：单列正文 + 两列卡片，页脚两列 ---- */
@media(min-width:641px) and (max-width:1024px){
.layout{gap:36px}
.grid{grid-template-columns:repeat(auto-fill,minmax(260px,1fr))}
.foot-grid{grid-template-columns:1fr 1fr}
.mission,.topics-band{padding:48px 0}
}
/* ---- 笔记本 1024/1280：双栏布局收紧间距 ---- */
@media(min-width:901px) and (max-width:1280px){
.wrap{padding:0 24px}
.layout{gap:36px}
}
/* ---- 桌面 1440 / 1920：容器适度放宽，字号不变 ---- */
@media(min-width:1440px){.wrap{max-width:1360px}}
@media(min-width:1920px){.wrap{max-width:1440px}.grid{grid-template-columns:repeat(auto-fill,minmax(280px,1fr))}}
@media(min-width:2560px){.wrap{max-width:1560px}}
/* ---- 手机 ≤640：报头收紧、区块间距收小、数据区单列 ---- */
@media(max-width:640px){
.pp-masthead{gap:12px;padding:16px 0 10px}
.pp-logo{font-size:clamp(40px,12vw,58px)}
.pp-tagline{font-size:16px}
.pp-kicker{letter-spacing:.3em}
.top-banner p{font-size:13px;line-height:1.6}
.sec{margin:48px 0 0}
.mission,.topics-band{padding:44px 0;margin:48px 0 8px}
.lead2{padding:28px 0 32px}
.story-row,.series3,.data-zone{gap:24px}
.data-grid{grid-template-columns:1fr}
.foot-grid{grid-template-columns:1fr 1fr;gap:24px}
.hscroll>*{flex-basis:min(280px,82vw)}
.bottom-bar h3{font-size:18px}
article.page .body p{font-size:16px;line-height:1.9}
.masthead{padding:24px 0 14px}
}
/* ---- 小屏手机 ≤480（360/375/414）：报头同一行不换行、卡片单列、页脚单列 ---- */
@media(max-width:480px){
.wrap{padding:0 16px}
.pp-masthead{grid-template-columns:minmax(0,1fr) auto;gap:8px}
.pp-logo{font-size:clamp(32px,9.5vw,44px);letter-spacing:.02em}
.pp-tagline{font-size:14px;line-height:1.6}
.pp-kicker{font-size:11px;letter-spacing:.28em}
.pp-mast-right{gap:6px}
.cta-red{padding:10px 16px;font-size:13px}
.minibar .wrap{gap:8px}
.minibar .mini-brand b{font-size:16px;letter-spacing:0}
.top-banner .wrap{gap:10px;flex-wrap:wrap}
.sec-head{gap:10px}
.sec-head h2{font-size:24px}
.grid,.related .grid{grid-template-columns:1fr}
.foot-grid{grid-template-columns:1fr;gap:20px}
.hscroll>*{flex-basis:min(260px,84vw)}
.hscroll{gap:16px}
.hscroll .card{padding-left:14px}
.topics .search-inline{width:100%;margin-left:0}
.topics .search-inline input{flex:1;width:auto}
.search-box{flex-wrap:wrap}
.bottom-bar p{display:none}
.bottom-bar .wrap{gap:10px}
.foot-support h2,.foot-subscribe h2{font-size:22px}
.mission p{font-size:22px}
.lead2 h1{font-size:28px;line-height:1.5}
.story-row h2{font-size:24px}
.share{gap:6px}
.foot-grid a,.foot-acc details a,.rel-links a{min-height:44px;display:flex;align-items:center}
.side-links a{min-height:44px}
}
/* ---- 超小屏 ≤360（320/360）：再收内边距与速報条 ---- */
@media(max-width:360px){
.wrap{padding:0 14px}
.pp-logo{font-size:31px}
.ticker .tag{padding:7px 10px;letter-spacing:.1em}
.ticker a{font-size:13px}
.sec-head .more{font-size:12px}
}
"""

JS = """
(function(){
  var saved=null; try{saved=localStorage.getItem('scgc-lang')}catch(e){}
  if(saved==='zh'||saved==='ja'){document.body.dataset.lang=saved;}
  document.querySelectorAll('.lang-toggle button').forEach(function(b){
    b.addEventListener('click',function(){
      document.body.dataset.lang=b.dataset.set;
      document.documentElement.lang=b.dataset.set==='zh'?'zh-CN':'ja';
      try{localStorage.setItem('scgc-lang',b.dataset.set)}catch(e){}
    });
  });
  document.querySelectorAll('.share .copy').forEach(function(b){
    b.addEventListener('click',function(){
      var url=b.dataset.url;
      function done(){var orig=b.innerHTML;b.innerHTML='✓';setTimeout(function(){b.innerHTML=orig},1600);}
      if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(url).then(done,done);}
      else{var t=document.createElement('textarea');t.value=url;document.body.appendChild(t);t.select();try{document.execCommand('copy')}catch(e){}t.remove();done();}
    });
  });
  document.querySelectorAll('.refresh-btn').forEach(function(b){
    b.addEventListener('click',function(){location.reload();});
  });
  // 返回键：优先回上一页，无历史（如直接打开文章链接）则回首页
  document.querySelectorAll('.back-btn').forEach(function(b){
    b.addEventListener('click',function(e){
      e.preventDefault();
      if(window.history.length>1){window.history.back();}
      else{window.location.href='index.html';}
    });
  });
  // 移动端下拉刷新：仅触摸、页面在顶部时触发，桌面端无影响
  if('ontouchstart' in window){
    var ptr=document.createElement('div');ptr.id='ptr';document.body.appendChild(ptr);
    var startY=null,pulling=false,TH=80;
    function ptrText(){return document.body.dataset.lang==='zh'?'松开刷新':'離して更新';}
    function ptrHint(){return document.body.dataset.lang==='zh'?'下拉刷新':'引いて更新';}
    document.addEventListener('touchstart',function(e){
      if(window.scrollY<=0){startY=e.touches[0].clientY;pulling=false;}
    },{passive:true});
    document.addEventListener('touchmove',function(e){
      if(startY===null||window.scrollY>0)return;
      var dy=e.touches[0].clientY-startY;
      if(dy>10){
        pulling=true;
        ptr.style.height=Math.min(dy*0.55,64)+'px';
        ptr.textContent=dy>TH?ptrText():ptrHint();
        if(e.cancelable)e.preventDefault();
      }
    },{passive:false});
    document.addEventListener('touchend',function(e){
      if(pulling&&startY!==null){
        var dy=e.changedTouches[0].clientY-startY;
        if(dy>TH){ptr.textContent=document.body.dataset.lang==='zh'?'更新中…':'更新中…';location.reload();return;}
      }
      ptr.style.height='0';startY=null;pulling=false;
    },{passive:true});
  }
  // 相对时间实时重算: .rel-time[data-ts] 按读者打开页面的此刻重算
  // (静态构建值到读者打开时常已超 60 分钟, 否则“X 分前”永远看不到)。
  // JST 换算: 取 UTC 时间 +9h 后用 UTC 取值; 每 60 秒更新一次。
  function updateRelTimes(){
    var now=new Date();
    document.querySelectorAll('.rel-time[data-ts]').forEach(function(el){
      var dt=new Date(el.getAttribute('data-ts'));
      if(isNaN(dt.getTime()))return;
      var mins=Math.floor((now-dt)/60000);
      var jst=new Date(dt.getTime()+9*3600*1000);
      var jnow=new Date(now.getTime()+9*3600*1000);
      function hm(d){return ('0'+d.getUTCHours()).slice(-2)+':'+('0'+d.getUTCMinutes()).slice(-2);}
      function sameDay(a,b){return a.getUTCFullYear()===b.getUTCFullYear()&&a.getUTCMonth()===b.getUTCMonth()&&a.getUTCDate()===b.getUTCDate();}
      var yest=new Date(jnow.getTime()-24*3600*1000);
      var ja,zh;
      if(mins<1){ja='たった今';zh='刚刚';}
      else if(mins<60){ja=mins+'分前';zh=mins+'分钟前';}
      else if(sameDay(jst,jnow)){ja='今日 '+hm(jst);zh='今天 '+hm(jst);}
      else if(sameDay(jst,yest)){ja='昨日 '+hm(jst);zh='昨天 '+hm(jst);}
      else{var d=jst.getUTCFullYear()+'年'+(jst.getUTCMonth()+1)+'月'+jst.getUTCDate()+'日 '+hm(jst);ja=d;zh=d;}
      var sJa=el.querySelector('.ja'),sZh=el.querySelector('.zh');
      if(sJa)sJa.textContent=ja;
      if(sZh)sZh.textContent=zh;
    });
  }
  updateRelTimes();
  setInterval(updateRelTimes,60000);
  // 首页 15 分钟自动刷新：Actions 每 15 分钟出一轮新稿，页面到点自动重载
  // （仅首页有 .latest-list；不碰 service worker / PWA 注册逻辑）
  if(document.querySelector('.latest-list')){
    setTimeout(function(){ location.reload(); }, 15*60*1000);
  }
  // PWA service worker（网络优先，见 sw.js）
  if('serviceWorker' in navigator){
    window.addEventListener('load',function(){navigator.serviceWorker.register('sw.js').catch(function(){});});
  }
  // PWA 安装按钮：捕获 beforeinstallprompt 后点击直接弹安装框；
  // iOS Safari 无此事件，点击显示手动指引；已安装（standalone）则隐藏按钮
  var installBtn=document.querySelector('.install-btn');
  var installRow=document.querySelector('.install-row');
  var guide=document.querySelector('.install-guide');
  var deferredPrompt=null;
  var isStandalone=(window.matchMedia&&window.matchMedia('(display-mode: standalone)').matches)||window.navigator.standalone===true;
  if(isStandalone&&installRow){installRow.style.display='none';}
  window.addEventListener('beforeinstallprompt',function(e){
    e.preventDefault();
    deferredPrompt=e;
    if(installRow&&!isStandalone){installRow.style.display='';}
  });
  window.addEventListener('appinstalled',function(){
    deferredPrompt=null;
    if(installRow){installRow.style.display='none';}
  });
  function showGuide(){
    if(!guide)return;
    var ua=navigator.userAgent||'';
    var isIOS=/iPhone|iPad|iPod/.test(ua)||(navigator.platform==='MacIntel'&&navigator.maxTouchPoints>1);
    guide.querySelectorAll('.guide-ios').forEach(function(el){el.style.display=isIOS?'':'none';});
    guide.querySelectorAll('.guide-other').forEach(function(el){el.style.display=isIOS?'none':'';});
    guide.classList.add('open');
  }
  if(installBtn){
    installBtn.addEventListener('click',function(){
      if(deferredPrompt){
        deferredPrompt.prompt();
        deferredPrompt.userChoice.then(function(){deferredPrompt=null;});
      }else{
        showGuide();
      }
    });
  }
  if(guide){
    guide.addEventListener('click',function(e){
      if(e.target===guide||e.target.closest('.close-btn')){guide.classList.remove('open');}
    });
  }

  // 阅读进度条 + 回到顶部
  var prog=document.getElementById('progress'),toTop=document.getElementById('to-top');
  function onScroll(){
    var h=document.documentElement,max=h.scrollHeight-h.clientHeight;
    if(prog)prog.style.width=(max>0?(h.scrollTop/max*100):0)+'%';
    if(toTop)toTop.classList.toggle('show',h.scrollTop>600);
  }
  document.addEventListener('scroll',onScroll,{passive:true});onScroll();
  if(toTop)toTop.addEventListener('click',function(){window.scrollTo({top:0,behavior:'smooth'});});
  // 页脚文档流回到顶部按钮（窄屏唯一回顶入口，悬浮按钮窄屏不显示）
  document.querySelectorAll('.to-top-inline').forEach(function(b){
    b.addEventListener('click',function(){window.scrollTo({top:0,behavior:'smooth'});});
  });
})();
"""

JS2 = """
(function(){
  var mini=document.getElementById('minibar');
  function onScroll2(){ if(mini){ mini.classList.toggle('show', window.scrollY>340); } }
  document.addEventListener('scroll', onScroll2, {passive:true}); onScroll2();
  var drawer=document.getElementById('drawer'), scrim=document.querySelector('.drawer-scrim');
  function openDrawer(){ if(drawer){drawer.classList.add('open');drawer.setAttribute('aria-hidden','false');} if(scrim){scrim.classList.add('open');} }
  function closeDrawer(){ if(drawer){drawer.classList.remove('open');drawer.setAttribute('aria-hidden','true');} if(scrim){scrim.classList.remove('open');} }
  document.querySelectorAll('[data-open-drawer]').forEach(function(b){ b.addEventListener('click', openDrawer); });
  document.querySelectorAll('[data-close-drawer]').forEach(function(b){ b.addEventListener('click', closeDrawer); });
  var ov=document.getElementById('searchOverlay');
  document.querySelectorAll('[data-open-search]').forEach(function(b){ b.addEventListener('click', function(e){ e.preventDefault(); if(ov){ov.classList.add('open');ov.setAttribute('aria-hidden','false');var i=ov.querySelector('input'); if(i){i.focus();}} }); });
  document.querySelectorAll('[data-close-search]').forEach(function(b){ b.addEventListener('click', function(){ if(ov){ov.classList.remove('open');ov.setAttribute('aria-hidden','true');} }); });
  document.addEventListener('keydown', function(e){ if(e.key==='Escape'){ closeDrawer(); if(ov){ov.classList.remove('open');ov.setAttribute('aria-hidden','true');} } });
  var tf=document.getElementById('topicFilter'), empty=document.getElementById('tilesEmpty');
  if(tf){ tf.addEventListener('input', function(){ var q=tf.value.trim().toLowerCase(); var n=0; document.querySelectorAll('.tile').forEach(function(t){ var hit=!q || (t.dataset.name||'').toLowerCase().indexOf(q)!==-1; t.style.display=hit?'':'none'; if(hit){n++;} }); if(empty){empty.style.display=n?'none':'block';} }); }
  var bar=document.getElementById('bottomBar');
  if(bar){ document.body.classList.add('has-bar'); }
  document.querySelectorAll('[data-close-bar]').forEach(function(b){ b.addEventListener('click', function(){ if(bar){bar.dataset.closed='1';bar.style.display='none';} document.body.classList.remove('has-bar'); }); });
  function barVis(){
    if(!bar || bar.dataset.closed){ return; }
    var bh=bar.offsetHeight, hide=false, foot=document.querySelector('footer'), r, i, rows;
    if(foot){ r=foot.getBoundingClientRect(); if(r.top < window.innerHeight){ hide=true; } }
    if(!hide){
      rows=document.querySelectorAll('.share');
      for(i=0;i<rows.length;i++){ r=rows[i].getBoundingClientRect(); if(r.bottom > window.innerHeight - bh - 8 && r.top < window.innerHeight){ hide=true; break; } }
    }
    bar.classList.toggle('bar-hidden', hide);
  }
  document.addEventListener('scroll', barVis, {passive:true});
  window.addEventListener('resize', barVis);
  barVis();
})();
"""

def esc(s):
    return html.escape(str(s or ""), quote=True)

def fmt_time(iso, with_date=True):
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00")).astimezone(JST)
    except Exception:
        return ""
    return dt.strftime("%Y年%m月%d日 %H:%M") if with_date else dt.strftime("%H:%M")

def rel_time(iso):
    """相对时间：<60 分钟 -> X 分前 / X 分钟前；当天 -> 今日/今天 HH:MM；
    昨天 -> 昨日/昨天 HH:MM；更早 -> 绝对日期。返回 (ja, zh)。"""
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00")).astimezone(JST)
    except Exception:
        return ("", "")
    now = datetime.now(JST)
    mins = (now - dt).total_seconds() / 60.0
    if 0 <= mins < 1:
        return ("たった今", "刚刚")
    if mins < 60:
        m = int(mins)
        return (f"{m}分前", f"{m}分钟前")
    if dt.date() == now.date():
        return (f"今日 {dt.strftime('%H:%M')}", f"今天 {dt.strftime('%H:%M')}")
    if dt.date() == (now.date() - timedelta(days=1)):
        return (f"昨日 {dt.strftime('%H:%M')}", f"昨天 {dt.strftime('%H:%M')}")
    return (dt.strftime("%Y年%m月%d日 %H:%M"), dt.strftime("%Y年%m月%d日 %H:%M"))

def rel_time_html(iso):
    """每条新闻旁边的相对时间 + 绝对时间，双语 span（跟随全站语言切换）。
    data-ts 供前端 JS 按读者打开页面的实时时间重算（静态构建时算出的
    “X 分前”到读者打开时往往已超 60 分钟，永远看不到；JS 每分钟更新一次）。"""
    ja, zh = rel_time(iso)
    if not ja:
        return ""
    abs_t = fmt_time(iso)
    return (f'<span class="rel-time" data-ts="{esc(str(iso))}"><span class="ja">{esc(ja)}</span>'
            f'<span class="zh">{esc(zh)}</span></span> · {esc(abs_t)}')

def today_jst():
    return datetime.now(JST).strftime("%Y年%m月%d日")

def analytics_script():
    """访问统计预留：analytics-config.json 含 goatcounter_code 时注入 GoatCounter，否则不输出。"""
    code = str(ANALYTICS_CONFIG.get("goatcounter_code") or "").strip()
    if not code:
        return ""
    return (f'\n<script data-goatcounter="https://{esc(code)}.goatcounter.com/count" '
            f'async src="//gc.zgo.at/count.js"></script>')

def comments_block(article):
    """评论区：comments-config.json 含 disqus_shortname 时嵌 Disqus，否则不输出。
    （原 Cusdis 已停运，分支已移除。）
    直显：文章页加载时直接注入 embed.js，评论框打开页面即显示（用户要求不用点）。"""
    shortname = str(COMMENTS_CONFIG.get("disqus_shortname") or "").strip()
    if not shortname:
        return ""
    page_url = f"{DOMAIN}/article-{article['id']}.html"
    identifier = f"article-{article['id']}"
    title = str(article.get("titleJa") or "")
    return f"""<section class="comments">
<h2><span class="ja">コメント</span><span class="zh">评论</span></h2>
<div id="disqus_thread"></div>
<script>
var disqus_config = function () {{
  this.page.url = {json.dumps(page_url, ensure_ascii=False)};
  this.page.identifier = {json.dumps(identifier, ensure_ascii=False)};
  this.page.title = {json.dumps(title, ensure_ascii=False)};
}};
(function() {{
  var d = document, s = d.createElement('script');
  s.src = 'https://{esc(shortname)}.disqus.com/embed.js';
  s.setAttribute('data-timestamp', +new Date());
  (d.head || d.body).appendChild(s);
}})();
</script>
<noscript>Please enable JavaScript to view the <a href="https://disqus.com/?ref_noscript">comments powered by Disqus.</a></noscript>
</section>"""

def _minify_css(css):
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    css = re.sub(r"\s+", " ", css)
    css = re.sub(r"\s*([{}:;,>])\s*", r"\1", css)
    return css.strip()

def _minify_js(js):
    lines = [ln.strip() for ln in js.splitlines() if ln.strip() and not ln.strip().startswith("//")]
    return "\n".join(lines)

def _preconnects():
    origins = ["https://fonts.googleapis.com", "https://fonts.gstatic.com",
               "https://gc.zgo.at"]
    shortname = str(COMMENTS_CONFIG.get("disqus_shortname") or "").strip()
    if shortname:
        origins.append(f"https://{shortname}.disqus.com")
    seen = {}
    for ph in PHOTOS.values():
        if isinstance(ph, dict) and ph.get("url"):
            u = urlparse(ph["url"])
            if u.scheme == "https" and u.netloc:
                seen[u.netloc] = seen.get(u.netloc, 0) + 1
    for host, _ in sorted(seen.items(), key=lambda kv: -kv[1])[:3]:
        origins.append(f"https://{host}")
    return "".join(f'<link rel="preconnect" href="{esc(o)}" crossorigin>\n' for o in origins)

def head(title, description, url, og_type="website", og_image=None, json_ld=None):
    return f"""<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<meta name="description" content="{esc(description)}">
<link rel="canonical" href="{esc(url)}">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(description)}">
<meta property="og:type" content="{og_type}">
<meta property="og:url" content="{esc(url)}">
<meta property="og:image" content="{esc(og_image or (DOMAIN + '/icon.svg'))}">
<meta property="og:site_name" content="速報特集ニュース">
<meta property="og:locale" content="ja_JP">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{esc(title)}">
<meta name="twitter:description" content="{esc(description)}">
<meta name="twitter:image" content="{esc(og_image or (DOMAIN + '/icon.svg'))}">
<link rel="alternate" type="application/rss+xml" title="速報特集ニュース RSS" href="{DOMAIN}/feed.xml">
{('<script type="application/ld+json">' + json_ld + '</script>') if json_ld else ''}
<link rel="icon" href="icon.svg" type="image/svg+xml">
<link rel="apple-touch-icon" href="icon.svg">
<link rel="manifest" href="manifest.webmanifest">
<meta name="theme-color" content="#111111">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="速報特集">{analytics_script()}
{_preconnects()}<link href="https://fonts.googleapis.com/css2?family=Shippori+Mincho+B1:wght@600;700;800&family=Oswald:wght@500;600&family=Noto+Sans+JP:wght@400;700;900&family=Noto+Sans+SC:wght@400;700&family=Noto+Serif+JP:wght@700;900&family=Noto+Serif+SC:wght@700;900&display=swap" rel="stylesheet">
<style>{_minify_css(CSS + CSS2)}</style>
</head>
<body data-lang="ja">
<div id="progress" aria-hidden="true"></div>
"""

def ticker_html(articles, top=False):
    """速報条。top=True 时为首页最顶置版（全宽、无圆角、sticky 置顶）。"""
    ticker_items = []
    for a in articles[:12]:
        ticker_items.append(
            f'<a href="article-{a["id"]}.html"><time>{fmt_time(a.get("publishedAt"), False)}</time>'
            f'<span class="ja">{esc(a.get("titleJa"))}</span><span class="zh">{esc(a.get("titleZh"))}</span></a>')
    ticker_inner = "".join(ticker_items)
    cls = "ticker ticker-top" if top else "ticker"
    return f"""<div class="{cls}"><span class="tag"><i></i><span class="ja">速報</span><span class="zh">速报</span></span>
<div class="track"><div class="inner">{ticker_inner}{ticker_inner}</div></div></div>"""

def masthead(articles, show_ticker=False):
    cats = "".join(
        f'<a href="category-{k}.html"><span class="ja">{v["ja"]}</span><span class="zh">{v["zh"]}</span></a>'
        for k, v in CATEGORIES.items())
    return f"""<div class="top-banner"><div class="wrap">
<p><span class="ja">独立した報道を、あなたの手に。</span><span class="zh">把独立报道，送到你手里。</span></p>
<a class="cta-red" href="rss.html" target="_blank" rel="noopener"><span class="ja">購読する</span><span class="zh">订阅</span></a>
</div></div>
<div class="minibar" id="minibar"><div class="wrap">
<a class="mini-brand" href="index.html"><b>速報特集ニュース</b></a>
<span class="spacer"></span>
<a class="cta-red" href="rss.html" target="_blank" rel="noopener"><span class="ja">購読する</span><span class="zh">订阅</span></a>
</div></div>
<header class="site"><div class="wrap">
<div class="pp-masthead">
<div class="pp-mast-left">
<div class="pp-kicker">SCGC NEWS</div>
<h1 class="pp-logo"><a href="index.html">速報特集</a></h1>
<div class="pp-tagline"><span class="ja">公共のための調査報道</span><span class="zh">为公共利益的调查报道</span></div>
</div>
<div class="pp-mast-right">
<button class="iconbtn round" type="button" data-open-drawer aria-label="メニュー / 菜单">☰</button>
<button class="iconbtn round" type="button" data-open-search aria-label="検索 / 搜索">⌕</button>
</div>
</div>
</div></header>
<aside class="drawer" id="drawer" aria-hidden="true"><div class="drawer-box">
<button class="drawer-close" type="button" data-close-drawer aria-label="閉じる / 关闭">✕</button>
<div class="cap"><span class="ja">言語</span><span class="zh">语言</span></div>
<div class="lang-toggle"><button class="btn-ja" data-set="ja" aria-label="日本語">日本語</button><button class="btn-zh" data-set="zh" aria-label="中文">中文</button></div>
<div class="cap"><span class="ja">カテゴリー</span><span class="zh">分类</span></div>{cats}
<div class="cap"><span class="ja">サイト</span><span class="zh">本站</span></div>
<a href="about.html"><span class="ja">サイトについて</span><span class="zh">关于本站</span></a>
<a href="privacy.html"><span class="ja">プライバシーポリシー</span><span class="zh">隐私政策</span></a>
<a href="search.html"><span class="ja">検索</span><span class="zh">搜索</span></a>
<a href="rss.html" target="_blank" rel="noopener">RSS</a>
</div></aside><div class="drawer-scrim" data-close-drawer></div>
<div class="search-overlay" id="searchOverlay" aria-hidden="true">
<button class="search-close" type="button" data-close-search aria-label="閉じる / 关闭">✕</button>
<form action="search.html" method="get" role="search"><input type="search" name="q" placeholder="キーワード / 关键词" aria-label="検索 / 搜索"></form>
<p class="ja" style="margin-top:18px;color:var(--muted)">記事タイトル・概要から検索します</p>
<p class="zh" style="margin-top:18px;color:var(--muted)">按标题与摘要搜索文章</p>
</div>
"""
def back_button():
    return ('<div class="back-row"><a class="back-btn" href="index.html">'
            '<span class="arrow" aria-hidden="true">←</span>'
            '<span class="ja">戻る</span><span class="zh">返回</span></a></div>')

def footer():
    cat_links = "".join(
        f'<a href="category-{k}.html"><span class="ja">{v["ja"]}</span><span class="zh">{v["zh"]}</span></a>'
        for k, v in CATEGORIES.items())
    return f"""<div class="foot-support"><div class="wrap">
<h2><span class="ja"><em>独立</em>した報道を支える</span><span class="zh">支持<em>独立</em>报道</span></h2>
<p class="ja">速報特集ニュースは、編集部の独自原稿で日本の今を伝えます。RSS で購読するか、気になる記事をシェアして広めてください。</p>
<p class="zh">速报特集新闻以编辑部原创稿件传递日本当下。用 RSS 订阅，或分享你喜欢的文章。</p>
<p><a class="more" href="rss.html" target="_blank" rel="noopener"><span class="ja">RSS で購読する →</span><span class="zh">用 RSS 订阅 →</span></a></p>
</div></div>
<div class="foot-subscribe"><div class="wrap">
<h2><span class="ja">新着記事を逃さない</span><span class="zh">不错过最新文章</span></h2>
<p><span class="ja">RSS で購読するか、アプリとしてホーム画面に追加できます。</span><span class="zh">用 RSS 订阅，或添加到主屏幕像 App 一样打开。</span></p>
<div class="install-row">
<button class="install-btn" type="button" aria-label="アプリをインストール / 安装到桌面"><span class="ico" aria-hidden="true">⬇</span><span class="ja">アプリをインストール</span><span class="zh">安装到桌面</span></button>
<p class="install-hint"><span class="ja">ホーム画面に追加して、アプリのように読めます</span><span class="zh">添加到主屏幕，像 App 一样打开</span></p>
</div>
<p><a class="rsslink" href="rss.html" target="_blank" rel="noopener">RSS: https://scgcnews.com/feed.xml</a></p>
<p><a class="more" href="https://x.com/scgcnews_" target="_blank" rel="noopener"><span class="ja">X @scgcnews_ をフォロー →</span><span class="zh">关注 X @scgcnews_ →</span></a></p>
</div></div>
<footer class="dark"><div class="wrap">
<div class="foot-acc">
<details><summary><span class="ja">カテゴリー</span><span class="zh">栏目</span></summary>{cat_links}</details>
<details><summary><span class="ja">サイトについて</span><span class="zh">关于本站</span></summary>
<a href="about.html"><span class="ja">サイトについて</span><span class="zh">关于本站</span></a>
<a href="privacy.html"><span class="ja">プライバシーポリシー</span><span class="zh">隐私政策</span></a>
<a href="search.html"><span class="ja">検索</span><span class="zh">搜索</span></a></details>
<details><summary><span class="ja">購読</span><span class="zh">订阅</span></summary>
<a href="rss.html" target="_blank" rel="noopener">RSS</a>
<a href="https://x.com/scgcnews_" target="_blank" rel="noopener">X @scgcnews_</a></details>
<details><summary><span class="ja">お問い合わせ</span><span class="zh">联系我们</span></summary>
<a href="https://x.com/scgcnews_" target="_blank" rel="noopener">X @scgcnews_</a>
<a href="https://x.com/scgcnews_" target="_blank" rel="noopener"><span class="ja">情報提供（X の DM へ）</span><span class="zh">提供线索（X 私信）</span></a></details>
<details><summary><span class="ja">サポート</span><span class="zh">支持我们</span></summary>
<a href="rss.html" target="_blank" rel="noopener"><span class="ja">RSS で購読する</span><span class="zh">用 RSS 订阅</span></a>
<a href="about.html"><span class="ja">サイトについて</span><span class="zh">关于本站</span></a></details>
</div>
<div class="foot-big">
<div class="name">速報特集ニュース</div>
<div class="tag"><span class="ja">公共のための調査報道</span><span class="zh">为公共利益的调查报道</span></div>
</div>
<div class="foot-policies">
<a href="privacy.html"><span class="ja">プライバシーポリシー</span><span class="zh">隐私政策</span></a>
<a href="about.html"><span class="ja">サイトについて</span><span class="zh">关于本站</span></a>
<a href="rss.html" target="_blank" rel="noopener">RSS</a>
<span style="color:#71717A;font-size:13px">© 2026 SCGC NEWS. All rights reserved.</span>
</div>
</div></footer>
<div class="bottom-bar" id="bottomBar"><div class="wrap">
<div><h3><span class="ja">新着を逃さない</span><span class="zh">不错过最新文章</span></h3>
<p><span class="ja">RSS で最新記事を受け取る</span><span class="zh">用 RSS 接收最新文章</span></p></div>
<a class="bar-btn" href="rss.html" target="_blank" rel="noopener"><span class="ja">RSSで購読</span><span class="zh">RSS 订阅</span></a>
<button class="bar-close" type="button" data-close-bar aria-label="閉じる / 关闭">✕</button>
</div></div>
<div class="install-guide" role="dialog" aria-modal="true">
<div class="box">
<h3><span class="ja">ホーム画面に追加</span><span class="zh">添加到主屏幕</span></h3>
<ol class="guide-ios">
<li><span class="ja">画面下の共有ボタン（□に↑）をタップ</span><span class="zh">点屏幕下方的分享按钮（方框加箭头）</span></li>
<li><span class="ja">「ホーム画面に追加」を選ぶ</span><span class="zh">选择「添加到主屏幕」</span></li>
<li><span class="ja">右上の「追加」をタップ</span><span class="zh">点右上角「添加」</span></li>
</ol>
<ol class="guide-other">
<li><span class="ja">ブラウザのメニュー（⋮）を開く</span><span class="zh">打开浏览器菜单（⋮）</span></li>
<li><span class="ja">「アプリをインストール」または「ホーム画面に追加」を選ぶ</span><span class="zh">选择「安装应用」或「添加到主屏幕」</span></li>
</ol>
<button class="close-btn" type="button"><span class="ja">閉じる</span><span class="zh">关闭</span></button>
</div>
</div>
<button id="to-top" type="button" aria-label="トップへ戻る / 回到顶部">↑</button>
<script>{_minify_js(JS + JS2)}</script>
</body>
</html>
"""
def share_row(article):
    url = f"{DOMAIN}/article-{article['id']}.html"
    title_ja = article.get("titleJa") or ""
    title_zh = article.get("titleZh") or title_ja
    text = quote(f"{title_ja} | 速報特集ニュース")
    u = quote(url, safe="")
    return f"""<div class="share">
<a class="x" target="_blank" rel="noopener" aria-label="Xでシェア" title="X" href="https://twitter.com/intent/tweet?text={text}&amp;url={u}"><svg viewBox="0 0 24 24" width="20" height="20" fill="currentColor" aria-hidden="true" focusable="false"><path d="M18.244 2.25h3.308l-7.227 8.26 8.502 11.24H16.17l-5.214-6.817L4.99 21.75H1.68l7.73-8.835L1.254 2.25H8.08l4.713 6.231 5.451-6.231zm-1.161 17.52h1.833L7.084 4.126H5.117l11.966 15.644z"/></svg></a>
<a class="line" target="_blank" rel="noopener" aria-label="LINEでシェア" title="LINE" href="https://social-plugins.line.me/lineit/share?url={u}"><svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true" focusable="false"><path d="M12 3c-4.97 0-9 3.13-9 7 0 2.4 1.5 4.5 3.8 5.8-.3 1-1 2.4-1.7 3.2 1.3-.3 2.9-1.1 3.9-1.9.9.2 1.9.3 3 .3 4.97 0 9-3.13 9-7s-4.03-7-9-7z"/><text x="12" y="15.2" text-anchor="middle" font-size="7" font-weight="800" fill="currentColor" stroke="none" textLength="13" lengthAdjust="spacingAndGlyphs">LINE</text></svg></a>
<a class="fb" target="_blank" rel="noopener" aria-label="Facebookでシェア" title="Facebook" href="https://www.facebook.com/sharer/sharer.php?u={u}"><svg viewBox="0 0 24 24" width="20" height="20" fill="currentColor" aria-hidden="true" focusable="false"><path d="M24 12.073c0-6.627-5.373-12-12-12s-12 5.373-12 12c0 5.99 4.388 10.954 10.125 11.854v-8.385H7.078v-3.47h3.047V9.43c0-3.007 1.792-4.669 4.533-4.669 1.312 0 2.686.235 2.686.235v2.953H15.83c-1.491 0-1.956.925-1.956 1.874v2.25h3.328l-.532 3.47h-2.796v8.385C19.612 23.027 24 18.062 24 12.073z"/></svg></a>
<a class="hatena" target="_blank" rel="noopener" aria-label="はてなブックマーク" title="はてなブックマーク" href="https://b.hatena.ne.jp/entry/{url}"><svg viewBox="0 0 24 24" width="20" height="20" fill="currentColor" aria-hidden="true" focusable="false"><text x="12" y="17.5" text-anchor="middle" font-size="14" font-weight="900">B!</text></svg></a>
<button class="copy" data-url="{esc(url)}" data-label="URL" aria-label="リンクをコピー" title="リンクをコピー"><svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg></button>
</div>"""

def card(article):
    cat = CATEGORIES.get(article.get("category"), CATEGORIES["trend"])
    return f"""<div class="card">
<a class="art" href="article-{article['id']}.html">{cover_html(article, credit_link=False)}</a>
<div class="kicker" style="color:{cat['color']}"><span class="ja">{cat['ja']}</span><span class="zh">{cat['zh']}</span></div>
<h3><a href="article-{article['id']}.html">{esc(article.get('titleJa'))}</a></h3>
<div class="zh zh-title">{esc(article.get('titleZh'))}</div>
<p class="summary ja">{esc(article.get('summaryJa'))}</p>
<p class="summary zh">{esc(article.get('summaryZh'))}</p>
<div class="meta">{rel_time_html(article.get('publishedAt'))}</div>
</div>"""

def list_item(article):
    cat = CATEGORIES.get(article.get("category"), CATEGORIES["trend"])
    return f"""<div class="list-item">
<a class="thumb" href="article-{article['id']}.html">{cover_html(article, credit_link=False)}</a>
<div>
<div class="kicker" style="color:{cat['color']}"><span class="ja">{cat['ja']}</span><span class="zh">{cat['zh']}</span></div>
<h3><a href="article-{article['id']}.html">{esc(article.get('titleJa'))}</a></h3>
<div class="zh zh-title">{esc(article.get('titleZh'))}</div>
<div class="meta">{rel_time_html(article.get('publishedAt'))}</div>
</div></div>"""

def _ranked_articles(articles, n=10):
    # 人气排行（代理指标）：静态站无真实浏览量，不伪造数字。
    # 分数 = 新近度（发布时间距今小时数衰减，24h 内权重最高）
    #      + 有视频加权 + 分类热度（该分类文章数占比）+ 头条标记加权。
    # 接入真实统计（analytics-config.json）后可改为按实际访问量排序。
    now = datetime.now(timezone.utc)
    cat_counts = {}
    for a in articles:
        cat_counts[a.get("category")] = cat_counts.get(a.get("category"), 0) + 1
    max_cat = max(cat_counts.values()) if cat_counts else 1

    def score(a):
        try:
            dt = datetime.fromisoformat(str(a.get("publishedAt")).replace("Z", "+00:00"))
            hours = max((now - dt).total_seconds() / 3600.0, 0.0)
        except Exception:
            hours = 72.0
        recency = 100.0 * math.exp(-hours / 18.0)
        video = 18.0 if (a.get("youtubeVideoId") or a.get("youtube_video_id")) else 0.0
        heat = 15.0 * cat_counts.get(a.get("category"), 0) / max_cat
        top = 12.0 if a.get("isTop") else 0.0
        return recency + video + heat + top

    return distinct(sorted(articles, key=lambda a: (-score(a), -(a.get("id") or 0))), n)


def ranking(articles):
    ranked = _ranked_articles(articles, 10)
    items = ""
    for i, a in enumerate(ranked):
        cat = CATEGORIES.get(a.get("category"), CATEGORIES["trend"])
        items += (
            f'<li><span class="no{" top3" if i < 3 else ""}">{i + 1}</span>'
            f'<a class="rthumb" href="article-{a["id"]}.html">{cover_html(a, no_credit=True)}</a>'
            f'<a href="article-{a["id"]}.html">'
            f'<span class="cat-tag"><span class="ja">{cat["ja"]}</span><span class="zh">{cat["zh"]}</span></span><br>'
            f'<span class="ja">{esc(a.get("titleJa"))}</span><span class="zh">{esc(a.get("titleZh"))}</span></a></li>')
    return f"""<aside><div class="box">
<h2><span class="ja">アクセスランキング</span><span class="zh">访问排行</span></h2>
<ol class="rank">{items}</ol>
<p class="rank-note"><span class="ja">編集部注目の順に表示しています。</span><span class="zh">按编辑部关注度排序。</span></p>
</div></aside>"""

def _rail_card(article, square=False):
    cat = CATEGORIES.get(article.get("category"), CATEGORIES["trend"])
    cls = "card sq" if square else "card"
    return f"""<div class="{cls}">
<a class="art" href="article-{article['id']}.html">{cover_html(article, credit_link=False)}</a>
<div class="kicker"><span class="ja">{cat['ja']}</span><span class="zh">{cat['zh']}</span></div>
<h3><a href="article-{article['id']}.html">{esc(article.get('titleJa'))}</a></h3>
<div class="zh zh-title">{esc(article.get('titleZh'))}</div>
<div class="meta">{rel_time_html(article.get('publishedAt'))}</div>
</div>"""

TOPIC_KEYWORDS = [
    ("選挙", "选举"), ("AI", "AI"), ("映画", "电影"), ("地震", "地震"),
    ("株価", "股价"), ("サッカー", "足球"), ("音楽", "音乐"), ("医療", "医疗"),
    ("気候", "气候"), ("移民", "移民"), ("税金", "税金"), ("桜", "樱花"),
]

def build_index(articles):
    lead = articles[0] if articles else None
    rest = [a for a in articles if lead is None or a["id"] != lead["id"]]
    subs = distinct(rest, 5, seed=[lead] if lead else ())
    used_ids = {lead["id"]} if lead else set()
    used_ids |= {a["id"] for a in subs}

    def _related(a, n=2):
        out = []
        for x in articles:
            if len(out) >= n:
                break
            if x["id"] != a["id"] and x.get("category") == a.get("category") and x["id"] not in used_ids and x not in out:
                out.append(x)
        return out

    # 头条: 左文右图 (5fr / 7.4fr), 大标题 + 摘要 + 全大写灰色 byline + 2 条相关链接
    lead_html = ""
    if lead:
        cat = CATEGORIES.get(lead.get("category"), CATEGORIES["trend"])
        rels = _related(lead)
        rel_html = ""
        if rels:
            rel_html = '<div class="rel-links">' + "".join(
                f'<a href="article-{r["id"]}.html">◷ {esc(r.get("titleJa"))}</a>' for r in rels) + "</div>"
        lead_html = f"""<div class="lead2"><div>
<a class="art" href="article-{lead['id']}.html">{cover_html(lead, eager=True, credit_link=False)}</a>
</div><div>
<div class="kicker"><span class="ja">{cat['ja']}</span><span class="zh">{cat['zh']}</span></div>
<h1><a href="article-{lead['id']}.html">{esc(lead.get('titleJa'))}</a></h1>
<div class="zh zh-title serif">{esc(lead.get('titleZh'))}</div>
<p class="summary ja">{esc(lead.get('summaryJa'))}</p>
<p class="summary zh">{esc(lead.get('summaryZh'))}</p>
<div class="byline">{cat['ja'].upper()} · {rel_time_html(lead.get('publishedAt'))}</div>
{rel_html}
</div></div>"""

    # 次头条: 4-5 篇, 细黑线分隔, 每篇 图+标题+摘要+相关链接, 带视频的打 ▶ 動画
    sub_html = ""
    for a in subs:
        cat = CATEGORIES.get(a.get("category"), CATEGORIES["trend"])
        rels = _related(a)
        rel_html = ""
        if rels:
            rel_html = '<div class="rel">' + "".join(
                f'<a href="article-{r["id"]}.html">{esc(r.get("titleJa"))}</a>' for r in rels) + "</div>"
        if a.get("youtubeVideoId") or a.get("youtube_video_id"):
            tag = '<span class="pod-tag">▶ <span class="ja">動画</span><span class="zh">视频</span></span>'
        else:
            tag = (f'<span class="pod-tag"><span class="ja">{cat["ja"]}</span>'
                   f'<span class="zh">{cat["zh"]}</span></span>')
        sub_html += f"""<div class="sub-item"><div class="sub-thumb"><a class="art" href="article-{a['id']}.html">{cover_html(a, credit_link=False)}</a></div><div>
{tag}
<h3><a href="article-{a['id']}.html">{esc(a.get('titleJa'))}</a></h3>
<div class="zh zh-title">{esc(a.get('titleZh'))}</div>
<p class="summary ja">{esc(a.get('summaryJa'))}</p>
<p class="summary zh">{esc(a.get('summaryZh'))}</p>
<div class="meta">{rel_time_html(a.get('publishedAt'))}</div>
{rel_html}
</div></div>"""
    if sub_html:
        sub_html = f'<div class="sub-list">{sub_html}</div>'

    # 最新ニュース: 时序列表 —— 头条 6 篇之外、不同主题的最新 10 篇
    # （标题+分类+时间），首屏往下第一眼就是新闻列表，不被非新闻板块打断。
    # 头条区正文里的相关链接文章也算已用过，一并排除，避免最新列表重复出现。
    for _a in ([lead] if lead else []) + subs:
        used_ids |= {r["id"] for r in _related(_a)}
    latest_items = distinct([a for a in articles if a.get("id") not in used_ids], 10)
    latest_html = ""
    if latest_items:
        latest_html = f"""<section class="sec"><div class="sec-head"><h2><span class="ja">最新ニュース</span><span class="zh">最新新闻</span></h2><span class="auto-note"><span class="ja">15分ごとに自動更新</span><span class="zh">每 15 分钟自动更新</span></span></div>
<div class="latest-list">{''.join(list_item(a) for a in latest_items)}</div></section>"""

    # 播客/特集过渡条: 带视频的文章优先, 不足时用最新特集文章顶上 + View More
    video_articles = [a for a in articles if a.get("youtubeVideoId") or a.get("youtube_video_id")]
    pod_items = distinct(video_articles, 3)
    if len(pod_items) < 3:
        pod_items = distinct(video_articles + [a for a in articles if a not in pod_items], 3)
    pod_html = ""
    if pod_items:
        pod_html = f"""<section class="sec"><div class="sec-head"><h2><span class="ja">動画・特集</span><span class="zh">视频与特集</span></h2>
<a class="more" href="search.html"><span class="ja">もっと見る →</span><span class="zh">查看更多 →</span></a></div>
<div class="pod-strip">{''.join(card(a) for a in pod_items)}</div></section>"""

    # 线索条: 浅色提示条 (提供线索) + 机构介绍在 mission_html(下一段)
    tip_html = """<div class="tip-strip"><div class="wrap">
<p><span class="ja">情報提供：ニュースのタネがありましたら、<a href="https://x.com/scgcnews_" target="_blank" rel="noopener">X の DM でお寄せください</a>。編集部が確認のうえ取材します。</span><span class="zh">提供线索：如有新闻线索，<a href="https://x.com/scgcnews_" target="_blank" rel="noopener">请通过 X 私信告诉编辑部</a>，编辑部核实后会跟进报道。</span></p>
</div></div>"""

    # 使命带: 浅灰绿底、衬线大段、蓝内链、pill 按钮
    mission_html = """<div class="mission"><div class="mission-in">
<p><span class="ja">速報特集ニュースは、編集部の独自原稿で日本の今を伝えます。速報も、深掘りも、<a href="about.html">事実の要点を自分の言葉で</a>。日本語と中文の両方で読めます。</span><span class="zh">速报特集新闻以编辑部原创稿件传递日本当下——无论速报还是深挖，都<a href="about.html">用自己的话讲清事实要点</a>，提供日文与中文双语阅读。</span></p>
<p><a class="pill-btn" href="about.html"><span class="ja">続きを読む</span><span class="zh">了解更多</span></a></p>
</div></div>"""

    # 代表作横向滚动: 排行前 8, 方形图, 圆形箭头
    big = _ranked_articles(articles, 8)
    big_html = ""
    if big:
        big_html = f"""<section class="sec"><div class="sec-head"><h2><span class="ja">注目のストーリー</span><span class="zh">编辑精选</span></h2>
<div class="scroll-btns"><button type="button" onclick="document.getElementById('row-big').scrollBy({{left:-320,behavior:'smooth'}})" aria-label="前へ / 上一批">‹</button><button type="button" onclick="document.getElementById('row-big').scrollBy({{left:320,behavior:'smooth'}})" aria-label="次へ / 下一批">›</button></div></div>
<div class="hscroll" id="row-big">{''.join(_rail_card(a, square=True) for a in big)}</div></section>"""

    # 主题标签墙: 6 分类 + 12 关键词 tile, 居中搜索框实时过滤
    tiles = ""
    for k, v in CATEGORIES.items():
        tiles += (f'<a class="tile" data-name="{v["ja"]} {v["zh"]}" href="category-{k}.html">'
                  f'<span class="ja">{v["ja"]}</span><span class="zh">{v["zh"]}</span>'
                  f'<small><span class="ja">カテゴリー</span><span class="zh">分类</span></small></a>')
    for ja, zh in TOPIC_KEYWORDS:
        tiles += (f'<a class="tile" data-name="{ja} {zh}" href="search.html?q={ja}">'
                  f'<span class="ja">{ja}</span><span class="zh">{zh}</span>'
                  f'<small><span class="ja">キーワード</span><span class="zh">关键词</span></small></a>')
    topics_html = f"""<div class="topics-band"><div class="wrap">
<section class="sec" style="margin-top:0"><div class="sec-head"><h2><span class="ja">トピックを探す</span><span class="zh">浏览主题</span></h2></div>
<div class="topics-search"><form action="search.html" method="get"><input id="topicFilter" type="search" name="q" placeholder="キーワードで探す / 输入关键词搜索" aria-label="検索 / 搜索"><button type="submit"><span class="ja">検索</span><span class="zh">搜索</span></button></form></div>
<div class="tiles">{tiles}</div>
<div class="tiles-empty" id="tilesEmpty"><span class="ja">該当するトピックがありません。</span><span class="zh">没有匹配的主题。</span></div>
</section></div></div>"""

    # 主题栏目横向滚动: 11 分类各独立区块, 标题+左右箭头, 图上文下卡
    # （新闻优先：全部排在最新新闻/视频特集/编辑精选之后，系列聚合之前）
    def _cat_scroll(keys):
        out = ""
        for key in keys:
            v = CATEGORIES[key]
            cat_items = distinct(section_articles(key, articles), 5)
            if not cat_items:
                continue
            row_id = f"row-cat-{key}"
            out += f"""<section class="sec"><div class="sec-head"><h2><a href="category-{key}.html"><span class="ja">{v['ja']}</span><span class="zh">{v['zh']}</span></a></h2>
<div class="scroll-btns"><button type="button" onclick="document.getElementById('{row_id}').scrollBy({{left:-320,behavior:'smooth'}})" aria-label="前へ / 上一批">‹</button><button type="button" onclick="document.getElementById('{row_id}').scrollBy({{left:320,behavior:'smooth'}})" aria-label="次へ / 下一批">›</button></div>
<a class="more" href="category-{key}.html"><span class="ja">すべて見る →</span><span class="zh">查看全部 →</span></a></div>
<div class="hscroll" id="{row_id}">{''.join(_rail_card(a) for a in cat_items)}</div></section>"""
        return out

    cat_first_html = _cat_scroll(["domestic"])
    cat_rest_html = _cat_scroll([k for k in CAT_ORDER if k != "domestic"])

    # 系列聚合: 近 30 篇出现最多的两个分类, 各三栏 (主文 / 次文 / 侧链 3 条)
    counts = {}
    for a in articles[:30]:
        counts[a.get("category")] = counts.get(a.get("category"), 0) + 1
    ranked_cats = sorted(counts, key=lambda k: -counts[k]) or ["domestic"]

    def _series_block(series_key):
        series_items = distinct([a for a in articles if a.get("category") == series_key], 5)
        if len(series_items) < 2:
            return ""
        sv = CATEGORIES[series_key]
        sm, sm2 = series_items[0], series_items[1]
        ssubs = "".join(
            f'<a href="article-{a["id"]}.html">{esc(a.get("titleJa"))}</a>' for a in series_items[2:])
        return f"""<section class="sec"><div class="sec-head"><h2><span class="ja">追跡報道: {sv['ja']}</span><span class="zh">追踪报道：{sv['zh']}</span></h2>
<a class="more" href="category-{series_key}.html"><span class="ja">すべて見る →</span><span class="zh">查看全部 →</span></a></div>
<p class="series-lead"><span class="ja">このテーマを、編集部が追い続けています。関連する続報をまとめました。</span><span class="zh">编辑部正在持续追踪这一主题，以下是相关后续报道。</span></p>
<div class="series3"><div>
<div class="kicker"><span class="ja">{sv['ja']}</span><span class="zh">{sv['zh']}</span></div>
<a class="art" href="article-{sm['id']}.html">{cover_html(sm, credit_link=False)}</a>
<h3><a href="article-{sm['id']}.html">{esc(sm.get('titleJa'))}</a></h3>
<div class="zh zh-title">{esc(sm.get('titleZh'))}</div>
<p class="summary ja">{esc(sm.get('summaryJa'))}</p>
<p class="summary zh">{esc(sm.get('summaryZh'))}</p>
<div class="meta">{rel_time_html(sm.get('publishedAt'))}</div>
</div><div>
<a class="art" href="article-{sm2['id']}.html">{cover_html(sm2, credit_link=False)}</a>
<h3><a href="article-{sm2['id']}.html">{esc(sm2.get('titleJa'))}</a></h3>
<div class="zh zh-title">{esc(sm2.get('titleZh'))}</div>
<p class="summary ja">{esc(sm2.get('summaryJa'))}</p>
<p class="summary zh">{esc(sm2.get('summaryZh'))}</p>
<div class="meta">{rel_time_html(sm2.get('publishedAt'))}</div>
</div><div class="side-links"><div class="lbl"><span class="ja">このシリーズをもっと読む</span><span class="zh">更多系列文章</span></div>{ssubs}</div></div></section>"""

    series_html = _series_block(ranked_cats[0])
    series2_html = _series_block(ranked_cats[1]) if len(ranked_cats) > 1 else ""

    # 数据区: 主卡 16:9 + 右侧 2x2 小卡
    data_main = next((a for a in articles if a.get("youtubeVideoId") or a.get("youtube_video_id")), articles[0] if articles else None)
    data_html = ""
    if data_main:
        data_rest = distinct([a for a in articles if a["id"] != data_main["id"]], 4)
        small = "".join(
            f"""<div><a class="art" href="article-{a['id']}.html">{cover_html(a, credit_link=False)}</a>
<h3><a href="article-{a['id']}.html">{esc(a.get('titleJa'))}</a></h3>
<div class="meta">{rel_time_html(a.get('publishedAt'))}</div></div>""" for a in data_rest)
        data_html = f"""<section class="sec"><div class="sec-head"><h2><span class="ja">データで読む</span><span class="zh">用数据读新闻</span></h2>
<a class="more" href="search.html"><span class="ja">記事検索 →</span><span class="zh">站内搜索 →</span></a></div>
<div class="data-zone"><div class="data-main">
<a class="art" href="article-{data_main['id']}.html">{cover_html(data_main, credit_link=False)}</a>
<h3><a href="article-{data_main['id']}.html">{esc(data_main.get('titleJa'))}</a></h3>
<div class="zh zh-title">{esc(data_main.get('titleZh'))}</div>
<p class="summary ja">{esc(data_main.get('summaryJa'))}</p>
<p class="summary zh">{esc(data_main.get('summaryZh'))}</p>
</div><div class="data-grid">{small}</div></div></section>"""

    # Real World Impact(影响区): 不编造案例, 用编辑部持续追踪的主题卡片横向滚动
    impact_items = _ranked_articles(articles, 5)
    impact_html = ""
    if impact_items:
        impact_html = f"""<section class="sec"><div class="sec-head"><h2><span class="ja">編集部が追い続けるテーマ</span><span class="zh">编辑部持续追踪</span></h2>
<a class="more" href="about.html"><span class="ja">編集部のこだわり →</span><span class="zh">编辑部的坚持 →</span></a></div>
<p class="series-lead"><span class="ja">一度報じて終わりではなく、続報で追い続けるテーマです。</span><span class="zh">不是报道一次就结束，而是持续跟进的主题。</span></p>
<div class="hscroll" id="row-impact">{''.join(_rail_card(a) for a in impact_items)}</div></section>"""

    # X 时间线（2026-12-15 网站 <-> X 免费联动）：官方嵌入，展示 @scgcnews_
    # 最新帖子。widgets.js 由 X 官方提供，访客浏览器直接加载，不经过本站
    # 服务器；X 挂了只影响这个区块，不影响新闻内容。
    x_html = """<section class="sec"><div class="sec-head"><h2><span class="ja">X（旧Twitter）</span><span class="zh">X（原推特）</span></h2>
<a class="more" href="https://x.com/scgcnews_" target="_blank" rel="noopener"><span class="ja">フォローする →</span><span class="zh">关注我们 →</span></a></div>
<div class="x-timeline"><a class="twitter-timeline" data-height="600" data-chrome="noheader nofooter" href="https://twitter.com/scgcnews_?ref_src=twsrc%5Etfw">Tweets by scgcnews_</a>
<script async src="https://platform.twitter.com/widgets.js" charset="utf-8"></script></div></section>"""

    # 首页顺序（2026-12-13 速报+最新在最前）：速報条置顶 → 头条（1 大 + 5 小）
    # → 最新新闻列表（10 篇）→ 视频特集 → 编辑精选 → 11 个分类最新 → 系列聚合；
    # 线索条/使命带/主题墙/数据区/影响区这些非新闻板块全部移到新闻之后，
    # 首页打开第一眼就是新闻。
    return (head("速報特集ニュース | SCGC NEWS",
                 "日本の最新ニュースを速報するニュースサイト。国内・海外・政治・社会・経済・科技・天気・株価・スポーツ・芸能・トレンド。日本語・中文対応。",
                 DOMAIN + "/")
            + ticker_html(articles, top=True)
            + masthead(articles)
            + f"""<main class="wrap">
{lead_html}
{sub_html}
{latest_html}
{pod_html}
{big_html}
{cat_first_html}
{cat_rest_html}
{series_html}
{series2_html}
{x_html}
</main>
{tip_html}
{mission_html}
{topics_html}
<main class="wrap">
{data_html}
{impact_html}
</main>"""
            + footer())
def paragraphs(body):
    return [p.strip() for p in str(body or "").split("\n\n") if p.strip()]

def build_article(article, articles):
    cat = CATEGORIES.get(article.get("category"), CATEGORIES["trend"])
    url = f"{DOMAIN}/article-{article['id']}.html"
    ja_paras = paragraphs(article.get("bodyJa"))
    zh_paras = paragraphs(article.get("bodyZh"))
    art = f'<div class="body-art">{cover_html(article, with_credit=True)}</div>'

    def body_html(paras, lang):
        if not paras:
            return ""
        first = f"<p>{esc(paras[0])}</p>"
        rest = "".join(f"<p>{esc(p)}</p>" for p in paras[1:])
        return f'<div class="body {lang}">{first}{art if lang == "ja" else ""}{rest}</div>'

    # 正文图只出现一次：日文正文第一段后；中文模式下图随正文容器切换会消失，
    # 因此中文模式单独在导语后显示同一张图。
    zh_art = f'<div class="body-art zh">{cover_html(article, article.get("titleZh"), with_credit=True)}</div>'

    video_id = article.get("youtubeVideoId") or article.get("youtube_video_id")
    video_html = ""
    if video_id:
        video_html = f"""<div class="video"><iframe src="https://www.youtube-nocookie.com/embed/{esc(video_id)}"
title="YouTube video" loading="lazy" allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture"
allowfullscreen referrerpolicy="strict-origin-when-cross-origin"></iframe></div>"""

    # 関連記事：同分类最新 4 篇，不足用其他分类最新补齐
    related = distinct([a for a in articles
                        if a.get("category") == article.get("category") and a["id"] != article["id"]],
                       4, seed=[article])
    if len(related) < 4:
        related += distinct([a for a in articles if a["id"] != article["id"]],
                            4 - len(related), seed=[article] + related)
    related_html = ""
    if related:
        related_html = f"""<div class="related">
<h2><span class="ja">関連記事</span><span class="zh">相关文章</span></h2>
<div class="grid">{''.join(card(a) for a in related)}</div></div>"""

    photo = photo_of(article)
    body_chars = len(re.sub(r"\s", "", str(article.get("bodyJa") or "")))
    read_min = max(1, round(body_chars / 500))
    ids = [a["id"] for a in articles]
    pos = ids.index(article["id"]) if article["id"] in ids else -1
    newer = articles[pos - 1] if pos > 0 else None
    older = articles[pos + 1] if 0 <= pos < len(articles) - 1 else None
    def pn(a, cls, ja, zh):
        if not a:
            return "<span></span>"
        return (f'<a class="{cls}" href="article-{a["id"]}.html">'
                f'<div class="dir"><span class="ja">{ja}</span><span class="zh">{zh}</span></div>'
                f'<div class="t"><span class="ja">{esc(a.get("titleJa"))}</span>'
                f'<span class="zh">{esc(a.get("titleZh"))}</span></div></a>')
    prev_next = (f'<nav class="prev-next" aria-label="前後の記事 / 上下篇">'
                 f'{pn(older, "prev", "← 前の記事", "← 上一篇")}'
                 f'{pn(newer, "next", "次の記事 →", "下一篇 →")}</nav>')
    _img = photo_abs_url(photo)
    json_ld = json.dumps({
        "@context": "https://schema.org", "@type": "NewsArticle",
        "headline": article.get("titleJa") or "",
        "alternativeHeadline": article.get("titleZh") or "",
        "description": article.get("summaryJa") or "",
        "image": [_img] if _img else [DOMAIN + "/icon.svg"],
        "datePublished": article.get("publishedAt") or "",
        "dateModified": article.get("publishedAt") or "",
        "inLanguage": ["ja", "zh-CN"],
        "articleSection": cat["ja"],
        "mainEntityOfPage": {"@type": "WebPage", "@id": url},
        "author": {"@type": "Organization", "name": "速報特集ニュース編集部"},
        "publisher": {"@type": "Organization", "name": "速報特集ニュース",
                      "logo": {"@type": "ImageObject", "url": DOMAIN + "/icon.svg"}},
    }, ensure_ascii=False)
    return (head(f"{article.get('titleJa')} | 速報特集ニュース",
                 article.get("summaryJa") or "", url, "article",
                 og_image=_img, json_ld=json_ld)
            + ticker_html(articles, top=True)
            + masthead(articles)
            + f"""<main><article class="page">
{back_button()}
<div class="kicker" style="color:{cat['color']}"><a href="category-{article.get('category')}.html"><span class="ja">{cat['ja']}</span><span class="zh">{cat['zh']}</span></a></div>
<h1>{esc(article.get('titleJa'))}</h1>
<div class="zh zh-title">{esc(article.get('titleZh'))}</div>
<div class="meta">{fmt_time(article.get('publishedAt'))}</div>
<div class="read-meta"><span class="ja">約{body_chars:,}字・読了約{read_min}分</span><span class="zh">约{body_chars:,}字 · 阅读约{read_min}分钟</span></div>
{share_row(article)}
<p class="lead-summary ja">{esc(article.get('summaryJa'))}</p>
<p class="lead-summary zh">{esc(article.get('summaryZh'))}</p>
{zh_art}
{body_html(ja_paras, 'ja')}
{body_html(zh_paras, 'zh')}
{video_html}
{share_row(article)}
</article>{prev_next}{comments_block(article)}{related_html}</main>"""
            + footer())

def build_category(key, articles):
    v = CATEGORIES[key]
    # 分类页列表同主题只显示最新 1 篇（articles 已按 id 倒序，distinct 保留最先=最新）；
    # 被跳过的旧稿文章页仍生成、可直达，只是不在列表里连排。
    # 新板块（政治/社会/科技/天气/股市财经）用 section_articles 映射旧稿兜底。
    cat_all = section_articles(key, articles)
    cat_articles = distinct(cat_all, len(cat_all))
    body = "".join(list_item(a) for a in cat_articles) or \
        '<p class="ja">記事はまだありません。</p><p class="zh">暂无文章。</p>'
    return (head(f"{v['ja']} | 速報特集ニュース",
                 f"速報特集ニュースの{v['ja']}カテゴリ最新記事。",
                 f"{DOMAIN}/category-{key}.html")
            + ticker_html(articles, top=True)
            + masthead(articles)
            + f"""<main class="wrap">{back_button()}<div class="layout"><div>
<section class="cat"><h2><span class="ja">{v['ja']}</span><span class="zh">{v['zh']}</span></h2>
{body}</section></div>{ranking(articles)}</div></main>"""
            + footer())

def build_404(articles):
    latest = distinct(articles, 5)
    return (head("ページが見つかりません | 速報特集ニュース", "404 Not Found", DOMAIN + "/404.html")
            + ticker_html(articles, top=True)
            + masthead(articles)
            + f"""<main class="notfound">
<h1>404</h1>
<p class="ja">お探しのページは見つかりませんでした。移動または削除された可能性があります。</p>
<p class="zh">您访问的页面未找到，可能已移动或删除。</p>
<form class="search-box" action="search.html" method="get" role="search">
<input type="search" name="q" placeholder="キーワード / 关键词" aria-label="検索 / 搜索">
<button class="install-btn" type="submit"><span class="ja">検索</span><span class="zh">搜索</span></button>
</form>
<p style="margin-top:14px"><a href="index.html" style="color:var(--ink);font-weight:700">
<span class="ja">トップへ戻る</span><span class="zh">返回首页</span></a></p>
<div class="latest"><h2><span class="ja">最新の記事</span><span class="zh">最新文章</span></h2>
{''.join(list_item(a) for a in latest)}</div>
</main>"""
            + footer())

SEARCH_JS = """
(function(){
  var input=document.getElementById('q'),box=document.getElementById('results'),
      count=document.getElementById('count'),index=[];
  function esc(s){return String(s||'').replace(/[&<>"']/g,function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
  function zh(){return document.body.dataset.lang==='zh';}
  function render(list,q){
    count.innerHTML=q?('<span class="ja">'+list.length+' 件</span><span class="zh">'+list.length+' 条结果</span>'):'';
    if(q&&!list.length){
      box.innerHTML='<div class="search-empty"><span class="ja">該当する記事がありません。</span><span class="zh">没有找到相关文章。</span></div>';
      return;
    }
    box.innerHTML=list.map(function(a){
      return '<div class="list-item"><div>'
        +'<div class="kicker"><span class="ja">'+esc(a.categoryJa)+'</span><span class="zh">'+esc(a.categoryZh)+'</span></div>'
        +'<h3><a href="article-'+a.id+'.html">'+esc(a.titleJa)+'</a></h3>'
        +'<div class="zh zh-title">'+esc(a.titleZh)+'</div>'
        +'<p class="summary ja">'+esc(a.summaryJa)+'</p>'
        +'<p class="summary zh">'+esc(a.summaryZh)+'</p>'
        +'<div class="meta">'+esc(a.date)+'</div>'
        +'</div></div>';
    }).join('');
  }
  function search(){
    var q=input.value.trim().toLowerCase();
    if(!q){render(index.slice(0,20),'');return;}
    var terms=q.split(/\\s+/);
    render(index.filter(function(a){
      var hay=(a.titleJa+' '+a.titleZh+' '+a.summaryJa+' '+a.summaryZh+' '
              +a.categoryJa+' '+a.categoryZh).toLowerCase();
      return terms.every(function(t){return hay.indexOf(t)!==-1;});
    }),q);
  }
  fetch('search-index.json').then(function(r){return r.json();}).then(function(d){
    index=d;
    var q=new URLSearchParams(location.search).get('q');
    if(q)input.value=q;
    search();
  }).catch(function(){box.innerHTML='<div class="search-empty">—</div>';});
  input.addEventListener('input',search);
})();
"""

def build_search(articles):
    return (head("記事検索 | 速報特集ニュース", "速報特集ニュースの記事検索。日本語・中文対応。",
                 DOMAIN + "/search.html")
            + ticker_html(articles, top=True)
            + masthead(articles)
            + f"""<main class="wrap">{back_button()}<div class="layout"><div>
<section class="cat"><h2><span class="ja">記事検索</span><span class="zh">文章搜索</span></h2>
<div class="search-box"><input id="q" type="search" autocomplete="off"
  placeholder="キーワード / 关键词" aria-label="検索 / 搜索"></div>
<div class="search-count" id="count"></div>
<div id="results"></div>
</section></div>{ranking(articles)}</div></main>
<script>{SEARCH_JS}</script>"""
            + footer())

def build_search_index(articles):
    out = []
    for a in articles:
        cat = CATEGORIES.get(a.get("category"), CATEGORIES["trend"])
        out.append({
            "id": a.get("id"),
            "titleJa": a.get("titleJa") or "",
            "titleZh": a.get("titleZh") or "",
            "category": a.get("category") or "",
            "categoryJa": cat["ja"],
            "categoryZh": cat["zh"],
            "summaryJa": a.get("summaryJa") or "",
            "summaryZh": a.get("summaryZh") or "",
            "date": fmt_time(a.get("publishedAt")),
            "publishedAt": a.get("publishedAt") or "",
        })
    return json.dumps(out, ensure_ascii=False)

def build_manifest():
    return json.dumps({
        "name": "速報特集ニュース",
        "short_name": "速報特集",
        "description": "日本の最新ニュース速報。国内・海外・政治・社会・経済・科技・天気・株価・スポーツ・芸能・トレンド",
        "lang": "ja",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": "#FAFAFA",
        "theme_color": "#111111",
        "icons": [
            # icon.svg 是纯文字矢量图标（黑底白字「速」），sizes any 可缩放，满足 Chrome 图标要求；
            # 且是文本文件，可经 push-files 推送（PNG 二进制推不了）。
            {"src": "icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"},
        ],
    }, ensure_ascii=False, indent=1)

def build_icon_svg(logo_path):
    """PWA 图标：黑底白字「速」的纯文字矢量图标（512x512 画布）。
    SVG 是文本文件可经 push-files 推送；sizes any 满足 Chrome 安装图标要求。"""
    if logo_path is not None and Path(logo_path).exists():
        b64 = base64.b64encode(Path(logo_path).read_bytes()).decode()
        return (f'<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" '
                f'viewBox="0 0 512 512"><image width="512" height="512" '
                f'href="data:image/jpeg;base64,{b64}"/></svg>')
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="0 0 512 512">'
            '<rect width="512" height="512" fill="#111111"/>'
            '<text x="256" y="360" text-anchor="middle" font-size="320" font-weight="900" '
            'fill="#FFFFFF" font-family="serif">速</text></svg>')

SW_JS = """// 速報特集ニュース service worker：网络优先，离线时回退缓存
var CACHE = 'scgcnews-v3';
var CORE = ['./', 'index.html', 'search.html', 'about.html', 'privacy.html', 'icon.svg', 'manifest.webmanifest'];
self.addEventListener('install', function (e) {
  e.waitUntil(caches.open(CACHE).then(function (c) { return c.addAll(CORE); })
    .then(function () { return self.skipWaiting(); }));
});
self.addEventListener('activate', function (e) {
  e.waitUntil(caches.keys().then(function (keys) {
    return Promise.all(keys.filter(function (k) { return k !== CACHE; })
      .map(function (k) { return caches.delete(k); }));
  }).then(function () { return self.clients.claim(); }));
});
self.addEventListener('fetch', function (e) {
  if (e.request.method !== 'GET') return;
  var url = new URL(e.request.url);
  if (url.origin !== location.origin) return;
  e.respondWith(
    fetch(e.request).then(function (res) {
      var copy = res.clone();
      caches.open(CACHE).then(function (c) { c.put(e.request, copy); });
      return res;
    }).catch(function () {
      return caches.match(e.request).then(function (hit) {
        return hit || caches.match('index.html');
      });
    })
  );
});
"""

def build_about(articles):
    return (head("サイトについて | 速報特集ニュース", "速報特集ニュースについて。編集部によるオリジナル原稿、更新頻度、連絡先。",
                 DOMAIN + "/about.html")
            + ticker_html(articles, top=True)
            + masthead(articles)
            + """<main class="info-page">""" + back_button() + """
<h1><span class="ja">サイトについて</span><span class="zh">关于本站</span></h1>
<div class="ja">
<p>速報特集ニュース（scgcnews.com）は、日本の国内・海外・政治・社会・IT・経済・科技・天気・株価・スポーツ・芸能・トレンドを扱うニュースサイトです。日本語と中文の両方で読めます。</p>
<h2>原稿について</h2>
<p>当サイトの記事はすべて編集部によるオリジナル原稿です。公開情報や各分野の動向をもとに、編集部が取材・構成・執筆しています。写真は、ライセンス表記のある無料ライセンス写真（CC0 / CC BY / CC BY-SA 等、撮影者名を明記）または編集部制作のイラストを使用しています。</p>
<h2>更新頻度</h2>
<p>記事は24時間体制で随時更新しています（おおむね15分ごとに新しい記事を公開）。速報はトップページの速報バーとRSSでもご覧いただけます。</p>
<h2>お問い合わせ</h2>
<p>ご意見・ご連絡は <a href="https://x.com/scgcnews_" target="_blank" rel="noopener">X @scgcnews_</a> の DM までお願いいたします。</p>
</div>
<div class="zh">
<p>速报特集新闻（scgcnews.com）是报道日本国内、海外、政治、社会、IT・经济、科技、天气、股价、体育、娱乐与热门话题的新闻网站，提供日文与中文双语阅读。</p>
<h2>关于稿件</h2>
<p>本站文章均为编辑部原创稿件，由编辑部根据公开信息与各领域动态采编撰写。照片使用带授权标注的免费授权照片（CC0 / CC BY / CC BY-SA 等，图下注明摄影师），或编辑部自制配图。</p>
<h2>更新频率</h2>
<p>本站全天候滚动更新（约每15分钟发布新文章），速报可在首页速报条与 RSS 中查看。</p>
<h2>联系方式</h2>
<p>意见与联系请通过 <a href="https://x.com/scgcnews_" target="_blank" rel="noopener">X @scgcnews_</a> 私信编辑部。</p>
</div>
</main>"""
            + footer())

def build_privacy(articles):
    return (head("プライバシーポリシー | 速報特集ニュース", "速報特集ニュースのプライバシーポリシー。アクセス解析・コメント・Cookieについて。",
                 DOMAIN + "/privacy.html")
            + ticker_html(articles, top=True)
            + masthead(articles)
            + """<main class="info-page">""" + back_button() + """
<h1><span class="ja">プライバシーポリシー</span><span class="zh">隐私政策</span></h1>
<div class="ja">
<p>速報特集ニュース（以下「当サイト」）は、読者のプライバシーを尊重し、取得する情報を必要最小限にとどめます。</p>
<h2>アクセス解析</h2>
<p>当サイトはアクセス解析に GoatCounter を使用しています。Cookieを使わず、個人を特定しない集計データ（閲覧ページ、参照元、ブラウザ種別など）のみを記録します。</p>
<h2>コメント</h2>
<p>記事のコメント欄は Disqus のサービスを利用しています。コメント投稿時に入力された名前・メールアドレス等は Disqus のプライバシーポリシーに基づいて取り扱われます。ゲストコメントも可能です。</p>
<h2>Cookie</h2>
<p>当サイト自体は、言語設定（日本語/中文）の保存にブラウザのローカルストレージを使用します。広告目的のCookieは使用していません。Disqus 等の外部サービスが自らのCookieを設定する場合があります。</p>
<h2>お問い合わせ</h2>
<p>本ポリシーに関するお問い合わせは <a href="https://x.com/scgcnews_" target="_blank" rel="noopener">X @scgcnews_</a> の DM までお願いいたします。</p>
</div>
<div class="zh">
<p>速报特集新闻（以下简称「本站」）尊重读者隐私，仅收集必要最少的信息。</p>
<h2>访问统计</h2>
<p>本站使用 GoatCounter 进行访问统计，不使用 Cookie，仅记录无法识别个人的汇总数据（浏览页面、来源、浏览器类型等）。</p>
<h2>评论</h2>
<p>文章评论区使用 Disqus 服务。发表评论时填写的姓名、邮箱等信息按 Disqus 隐私政策处理，支持游客评论。</p>
<h2>Cookie</h2>
<p>本站仅用浏览器本地存储保存语言偏好（日文/中文），不使用广告 Cookie。Disqus 等第三方服务可能设置其自身的 Cookie。</p>
<h2>联系方式</h2>
<p>有关本政策的问题请通过 <a href="https://x.com/scgcnews_" target="_blank" rel="noopener">X @scgcnews_</a> 私信编辑部。</p>
</div>
</main>"""
            + footer())

def build_rss_page(articles):
    # RSS 订阅说明页（普通 HTML，不依赖 XSLT 渲染）：浏览器点 RSS 入口
    # 进来看到的是排版好的订阅页；feed.xml 本身仍是原始 RSS，供阅读器订阅。
    latest = distinct(articles, 30)
    items = "".join(list_item(a) for a in latest)
    return (head("RSS購読 | 速報特集ニュース", "速報特集ニュースの RSS フィード購読ページ。購読用 URL と最新記事一覧。",
                 DOMAIN + "/rss.html")
            + ticker_html(articles, top=True)
            + masthead(articles)
            + """<main class="info-page">""" + back_button() + """
<h1><span class="ja">RSSフィード</span><span class="zh">RSS 订阅</span></h1>
<div class="ja">
<p><strong>これは RSS フィードの購読ページです。</strong>下の URL をお使いの RSS リーダー（Feedly、Inoreader など）に登録すると、新着記事を自動で受け取れます。</p>
</div>
<div class="zh">
<p><strong>这是本站的 RSS 订阅页。</strong>把下面的链接复制到 RSS 阅读器（如 Feedly、Inoreader）里订阅，有新文章就会自动推送给你。</p>
</div>
<div class="copyrow"><code id="feed-url">https://scgcnews.com/feed.xml</code><button type="button" onclick="navigator.clipboard.writeText('https://scgcnews.com/feed.xml').then(function(){this.textContent='コピーしました ✓ / 已复制 ✓'}.bind(this))">URLをコピー / 复制链接</button></div>
<h2><span class="ja">おすすめのリーダー</span><span class="zh">推荐阅读器</span></h2>
<ul>
<li><a href="https://feedly.com/" target="_blank" rel="noopener">Feedly</a><span class="ja">（ブラウザ / アプリ）</span><span class="zh">（网页 / App）</span></li>
<li><a href="https://www.inoreader.com/" target="_blank" rel="noopener">Inoreader</a><span class="ja">（ブラウザ / アプリ）</span><span class="zh">（网页 / App）</span></li>
<li><a href="https://netnewswire.com/" target="_blank" rel="noopener">NetNewsWire</a><span class="ja">（iOS / macOS）</span><span class="zh">（iOS / macOS）</span></li>
<li><a href="https://feedbin.com/" target="_blank" rel="noopener">Feedbin</a><span class="ja">（ブラウザ）</span><span class="zh">（网页）</span></li>
</ul>
<p><span class="ja">購読用の生データはこちら：</span><span class="zh">订阅源原始数据：</span><a href="feed.xml" target="_blank" rel="noopener">feed.xml</a></p>
<h2><span class="ja">最新記事</span><span class="zh">最新文章</span></h2>
""" + items + """
</main>"""
            + footer())

def _rfc822(iso):
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except Exception:
        dt = datetime.now(timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")

# feed.xml の表示用 XSLT：ブラウザで直接開いても生 XML ではなく雑誌風の一覧を表示する
FEED_XSL = """<?xml version="1.0" encoding="UTF-8"?>
<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">
<xsl:output method="html" encoding="UTF-8" indent="yes"/>
<xsl:template match="/">
<html lang="ja">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>速報特集ニュース — RSSフィード</title>
<style>
body{margin:0;background:#FAFAFA;color:#111;font-family:"Noto Sans JP","Noto Sans SC",sans-serif;line-height:1.7}
.wrap{max-width:760px;margin:0 auto;padding:24px 16px 48px}
.masthead{text-align:center;border-bottom:1px solid #111;padding-bottom:16px;margin-bottom:20px}
.masthead h1{font-family:"Noto Serif JP","Noto Serif SC",serif;font-size:30px;margin:0;color:#111}
.masthead .sub{color:#52525B;letter-spacing:.35em;font-size:13px;font-weight:700}
.note{background:#fff;border:1px solid #E4E4E7;border-left:2px solid #111;border-radius:6px;padding:16px 18px;margin:0 0 8px}
.note p{margin:6px 0}
.note .zh{color:#555}
.note p.ja{display:block}.note p.zh{display:none}body[data-lang="zh"] .note p.ja{display:none}body[data-lang="zh"] .note p.zh{display:block}
.langrow{text-align:right;margin:0 0 8px}.langrow button{border:1px solid #111;background:#fff;border-radius:999px;padding:6px 14px;min-height:36px;cursor:pointer;font-size:13px}
.copyrow{display:flex;gap:8px;align-items:center;margin:12px 0 24px;flex-wrap:wrap}
.copyrow code{background:#fff;border:1px solid #ddd;padding:6px 10px;border-radius:4px;word-break:break-all;font-size:13px}
.copyrow button{background:#111;color:#fff;border:0;border-radius:4px;padding:8px 16px;font-size:14px;cursor:pointer}
.copyrow button:active{background:#000}
h2{font-size:18px;border-bottom:1px solid #111;padding-bottom:6px}
article{background:#fff;border:1px solid #E4E4E7;border-radius:6px;padding:16px 18px;margin:14px 0}
article h3{margin:0 0 6px;font-size:17px;line-height:1.5}
article h3 a{color:#111;text-decoration:none}
article h3 a:hover{color:#111;text-decoration:underline}
.meta{font-size:12px;color:#888;margin:0 0 6px}
.meta .cat{color:#111;font-weight:700}
article p{margin:0;color:#444;font-size:14px}
footer{margin-top:32px;text-align:center;color:#999;font-size:12px}
</style>
</head>
<body data-lang="ja"><div class="wrap">
<div class="masthead"><h1>速報特集ニュース</h1><div class="sub">SCGC NEWS</div></div>
<div class="langrow"><button type="button" onclick="document.body.dataset.lang='ja';try{localStorage.setItem('scgc-lang','ja')}catch(e){}">日本語</button> <button type="button" onclick="document.body.dataset.lang='zh';try{localStorage.setItem('scgc-lang','zh')}catch(e){}">中文</button></div>
<div class="note">
<p class="ja"><strong>これは RSS フィードです。</strong>このページは購読用のデータです。お使いの RSS リーダー（Feedly など）に下の URL を登録すると、新着記事を自動で受け取れます。</p>
<p class="zh">这是本站的 RSS 订阅源。把下面的链接复制到 RSS 阅读器（如 Feedly）里订阅，有新文章就会自动推送给你。</p>
</div>
<div class="copyrow"><code id="feed-url">https://scgcnews.com/feed.xml</code><button type="button" onclick="navigator.clipboard.writeText('https://scgcnews.com/feed.xml').then(function(){this.textContent='コピーしました ✓ / 已复制 ✓'}.bind(this))">URLをコピー / 复制链接</button></div>
<h2>最新記事 / 最新文章（<xsl:value-of select="count(rss/channel/item)"/>件）</h2>
<xsl:for-each select="rss/channel/item">
<article>
<h3><a href="{link}"><xsl:value-of select="title"/></a></h3>
<p class="meta"><span class="cat"><xsl:value-of select="category"/></span>　<xsl:value-of select="pubDate"/></p>
<p><xsl:value-of select="description"/></p>
</article>
</xsl:for-each>
<footer>© 2026 SCGC NEWS — <a href="https://scgcnews.com/">scgcnews.com</a></footer>
</div><script>try{var l=localStorage.getItem('scgc-lang');if(l==='zh'||l==='ja'){document.body.dataset.lang=l;}}catch(e){}</script></body>
</html>
</xsl:template>
</xsl:stylesheet>
"""

def build_feed(articles):
    items = ""
    # feed 同主题只留最新 1 篇，往后补满 30 篇不同主题（articles 已按 id 倒序）
    for a in distinct(articles, 30):
        url = f"{DOMAIN}/article-{a['id']}.html"
        cat = CATEGORIES.get(a.get("category"), CATEGORIES["trend"])
        items += f"""<item>
<title>{xml_escape(str(a.get('titleJa') or ''))}</title>
<link>{url}</link>
<guid isPermaLink="true">{url}</guid>
<description>{xml_escape(str(a.get('summaryJa') or ''))}</description>
<category>{xml_escape(cat['ja'])}</category>
<pubDate>{_rfc822(a.get('publishedAt'))}</pubDate>
</item>
"""
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<?xml-stylesheet type="text/xsl" href="/feed.xsl"?>
<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">
<channel>
<title>速報特集ニュース</title>
<link>{DOMAIN}/</link>
<description>日本の最新ニュース速報。国内・海外・政治・社会・経済・科技・天気・株価・スポーツ・芸能・トレンド</description>
<language>ja</language>
<atom:link href="{DOMAIN}/feed.xml" rel="self" type="application/rss+xml"/>
<lastBuildDate>{_rfc822(articles[0].get('publishedAt') if articles else None)}</lastBuildDate>
{items}</channel>
</rss>
"""

def build_news_sitemap(articles):
    cutoff = datetime.now(timezone.utc) - timedelta(days=2)
    rows = ""
    for a in articles:
        try:
            dt = datetime.fromisoformat(str(a.get("publishedAt")).replace("Z", "+00:00"))
        except Exception:
            continue
        if dt < cutoff:
            continue
        rows += f"""<url><loc>{DOMAIN}/article-{a['id']}.html</loc>
<news:news><news:publication><news:name>速報特集ニュース</news:name><news:language>ja</news:language></news:publication>
<news:publication_date>{dt.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}</news:publication_date>
<news:title>{xml_escape(str(a.get('titleJa') or ''))}</news:title></news:news></url>
"""
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
            'xmlns:news="http://www.google.com/schemas/sitemap-news/0.9">\n'
            + rows + "</urlset>\n")


def main():
    src = BASE / "articles.json"
    if not src.exists():
        print(f"articles.json が見つかりません: {src}", file=sys.stderr)
        return 1
    data = json.loads(src.read_text(encoding="utf-8"))
    articles = data["articles"] if isinstance(data, dict) else data
    articles = sorted(articles, key=lambda a: a.get("id") or 0, reverse=True)

    if SITE.exists():
        shutil.rmtree(SITE)
    SITE.mkdir(parents=True)

    # 站内图：把 local 字段指向的图片拷进 site/，页面与 og:image 直接用
    # 本站地址。原图放大文件暂存于 upscaled/<id>.jpg（每轮重建、不提交）；
    # CC 图已提交于 images/cc/<id>.jpg（仓库直出）。暂存/提交文件缺失的
    # 文章去掉 local 字段（本轮不再生成），回落 weserv 显示。
    up_src = BASE / "upscaled"
    for _id, _p in list(PHOTOS.items()):
        if not isinstance(_p, dict) or not _p.get("local"):
            continue
        _local = (_p.get("local") or "").strip()
        # 只认站内相对路径，防止 local 字段被写成异常值时拷出站外
        if not _local.startswith("images/") or ".." in _local:
            _p.pop("local", None)
            continue
        if _local.startswith("images/upscaled/"):
            _f = up_src / f"{_id}.jpg"
        else:
            _f = BASE / _local
        if _f.exists():
            _dst = SITE / _local
            _dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(_f, _dst)
        else:
            _p.pop("local", None)

    # 头像已去掉: 不再引用/展示 logo.jpg(文件保留在仓库根目录, 不删除)。
    # PWA 图标改用纯文字矢量 icon.svg(黑底白字「速」)。
    (SITE / "icon.svg").write_text(build_icon_svg(None), encoding="utf-8")

    (SITE / "index.html").write_text(build_index(articles), encoding="utf-8")
    for a in articles:
        (SITE / f"article-{a['id']}.html").write_text(build_article(a, articles), encoding="utf-8")
    for key in CAT_ORDER:
        (SITE / f"category-{key}.html").write_text(build_category(key, articles), encoding="utf-8")
    (SITE / "404.html").write_text(build_404(articles), encoding="utf-8")
    (SITE / "about.html").write_text(build_about(articles), encoding="utf-8")
    (SITE / "privacy.html").write_text(build_privacy(articles), encoding="utf-8")
    (SITE / "feed.xml").write_text(build_feed(articles), encoding="utf-8")
    (SITE / "feed.xsl").write_text(FEED_XSL, encoding="utf-8")
    (SITE / "rss.html").write_text(build_rss_page(articles), encoding="utf-8")
    (SITE / "news-sitemap.xml").write_text(build_news_sitemap(articles), encoding="utf-8")
    (SITE / "search.html").write_text(build_search(articles), encoding="utf-8")
    (SITE / "search-index.json").write_text(build_search_index(articles), encoding="utf-8")
    (SITE / "manifest.webmanifest").write_text(build_manifest(), encoding="utf-8")
    (SITE / "sw.js").write_text(SW_JS, encoding="utf-8")
    (SITE / "CNAME").write_text("scgcnews.com\n", encoding="utf-8")
    (SITE / "robots.txt").write_text(
        f"User-agent: *\nAllow: /\nSitemap: {DOMAIN}/sitemap.xml\nSitemap: {DOMAIN}/news-sitemap.xml\n", encoding="utf-8")

    def _lastmod(iso):
        try:
            return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).strftime("%Y-%m-%d")
        except Exception:
            return datetime.now(JST).strftime("%Y-%m-%d")
    latest_mod = _lastmod(articles[0].get("publishedAt")) if articles else _lastmod(None)
    entries = [(DOMAIN + "/", latest_mod), (DOMAIN + "/search.html", latest_mod),
               (DOMAIN + "/about.html", latest_mod), (DOMAIN + "/privacy.html", latest_mod),
               (DOMAIN + "/rss.html", latest_mod)]
    entries += [(f"{DOMAIN}/category-{k}.html", latest_mod) for k in CAT_ORDER]
    entries += [(f"{DOMAIN}/article-{a['id']}.html", _lastmod(a.get("publishedAt"))) for a in articles]
    sitemap = ('<?xml version="1.0" encoding="UTF-8"?>\n'
               '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
               + "".join(f"<url><loc>{u}</loc><lastmod>{m}</lastmod></url>\n" for u, m in entries)
               + "</urlset>\n")
    (SITE / "sitemap.xml").write_text(sitemap, encoding="utf-8")

    files = sorted(SITE.iterdir())
    total = sum(f.stat().st_size for f in files)
    print(f"生成完了: 記事 {len(articles)} 件 / ファイル {len(files)} 件 / 合計 {total:,} bytes")
    for f in files:
        print(f"  {f.name:28s} {f.stat().st_size:>9,} bytes")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
