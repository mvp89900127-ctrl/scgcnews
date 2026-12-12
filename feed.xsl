<?xml version="1.0" encoding="UTF-8"?>
<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">
<xsl:output method="html" encoding="UTF-8" indent="yes"/>
<xsl:template match="/">
<html lang="ja">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>速報特集ニュース — RSSフィード</title>
<style>
body{margin:0;background:#faf7f2;color:#1a1a1a;font-family:"Noto Sans JP","Noto Sans SC",sans-serif;line-height:1.7}
.wrap{max-width:760px;margin:0 auto;padding:24px 16px 48px}
.masthead{text-align:center;border-bottom:3px double #C8102E;padding-bottom:16px;margin-bottom:20px}
.masthead h1{font-family:"Noto Serif JP","Noto Serif SC",serif;font-size:30px;margin:0;color:#111}
.masthead .sub{color:#C8102E;letter-spacing:.35em;font-size:13px;font-weight:700}
.note{background:#fff;border:1px solid #e5ddd2;border-left:4px solid #C8102E;border-radius:6px;padding:16px 18px;margin:0 0 8px}
.note p{margin:6px 0}
.note .zh{color:#555}
.copyrow{display:flex;gap:8px;align-items:center;margin:12px 0 24px;flex-wrap:wrap}
.copyrow code{background:#fff;border:1px solid #ddd;padding:6px 10px;border-radius:4px;word-break:break-all;font-size:13px}
.copyrow button{background:#C8102E;color:#fff;border:0;border-radius:4px;padding:8px 16px;font-size:14px;cursor:pointer}
.copyrow button:active{background:#9c0c24}
h2{font-size:18px;border-bottom:2px solid #C8102E;padding-bottom:6px}
article{background:#fff;border:1px solid #e5ddd2;border-radius:6px;padding:16px 18px;margin:14px 0}
article h3{margin:0 0 6px;font-size:17px;line-height:1.5}
article h3 a{color:#111;text-decoration:none}
article h3 a:hover{color:#C8102E;text-decoration:underline}
.meta{font-size:12px;color:#888;margin:0 0 6px}
.meta .cat{color:#C8102E;font-weight:700}
article p{margin:0;color:#444;font-size:14px}
footer{margin-top:32px;text-align:center;color:#999;font-size:12px}
</style>
</head>
<body><div class="wrap">
<div class="masthead"><h1>速報特集ニュース</h1><div class="sub">SCGC NEWS</div></div>
<div class="note">
<p><strong>これは RSS フィードです。</strong>このページは購読用のデータです。お使いの RSS リーダー（Feedly など）に下の URL を登録すると、新着記事を自動で受け取れます。</p>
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
</div></body>
</html>
</xsl:template>
</xsl:stylesheet>
