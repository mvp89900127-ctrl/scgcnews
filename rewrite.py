#!/usr/bin/env python3
"""scgcnews.com GitHub Actions 流水线：改写（rewrite）。

输入：fetch_news.py 产出的 raw_items.json（标题+摘要+链接，只做改写输入）
输出：合并进 articles.json（沿用 build.py 认的字段结构）
      id / titleJa / titleZh / summaryJa / summaryZh / bodyJa / bodyZh /
      category / publishedAt / isTop / viewCount / youtubeVideoId
      新 id = 既有最大 id + 1；全部保留，不再截断（2026-12-17 改：保链接不死）。

改写走 Gemini API（免费档模型 gemini-4-hydrogen）：
- Actions 里：Key 来自仓库 Secret GEMINI_API_KEY（环境变量），经
  https://generativelanguage.googleapis.com/v1beta 调用 generateContent。
- 本地实测：可用 --backend connector 走已注册的 custom.gemini 连接
  （调 ~/workspace/custom-connectors/custom.gemini/bin/generate.py），
  全程不接触 Key 明文；不要把 Key 写进任何文件、日志或汇报。

轮换链（2026-12-28 改：免费额度轮换使用，不再按顺序锁死）：
每篇从轮换起点开始按环形顺序试各后端；本场内某后端报错（429 限额、
402 额度耗尽、401/403/5xx）就标记死亡、本场不再试它；未配 Key 的后端跳过。
起点按 (下一篇 id + 篇序号) % 环数轮换，每场起点不同，各家免费额度均匀消耗。
顺序：Gemini → Gemini-2 → Z.AI → DeepSeek → MiniMax → Fireworks →
Novita → SambaNova → Arli → GLM。
1. 第二个 Gemini 号（mvp89900127@gmail.com）：Key 来自仓库 Secret
   GEMINI_API_KEY_2（新项目=全新每日额度）。
2. Z.AI 国际站（智谱 GLM 国际版，永久免费无上限，OpenAI 兼容接口）：
   模型默认 glm-4.7-flash（可用环境变量 ZAI_MODEL 覆盖），端点
   https://api.z.ai/api/paas/v4/chat/completions。Key 来自仓库 Secret
   ZAI_API_KEY（环境变量）；workflow 的 env 里需加
   ZAI_API_KEY: ${{ secrets.ZAI_API_KEY }}（workflow 文件只能走网页改）。
   注册只要邮箱（mvp89900127@gmail.com），不要实名、不要卡。
3. DeepSeek（日文极强，OpenAI 兼容接口）：模型默认 deepseek-chat（可用
   环境变量 DEEPSEEK_MODEL 覆盖），端点 https://api.deepseek.com/v1/
   chat/completions。Key 来自仓库 Secret DEEPSEEK_API_KEY。
   注册只要邮箱（mvp89900127@gmail.com），不要实名、不要卡；
   注意：大陆 IP 打开注册页只给手机号注册，需换非大陆网络才有邮箱入口。
4. MiniMax 国际站（OpenAI 兼容接口）：模型默认 MiniMax-M3.1-Flash（可用
   环境变量 MINIMAX_MODEL 覆盖），端点 https://api.minimax.io/v1/
   chat/completions。Key 来自仓库 Secret MINIMAX_API_KEY。
5. Fireworks AI（OpenAI 兼容接口）：模型默认 gpt-oss-120b（可用环境变量
   FIREWORKS_MODEL 覆盖），端点 https://api.fireworks.ai/inference/v1/
   chat/completions。Key 来自仓库 Secret FIREWORKS_API_KEY。
6. Novita AI（OpenAI 兼容接口）：模型默认 meta-llama/llama-3.3-70b-instruct，
   注册后以控制台 $0 模型列表为准（可用环境变量 NOVITA_MODEL 覆盖），端点
   https://api.novita.ai/openai/v1/chat/completions。Key 来自仓库 Secret
   NOVITA_API_KEY。
7. SambaNova Cloud（免费档，OpenAI 兼容接口）：模型默认 Meta-Llama-3.3-70B-
   Instruct（免费 Preview 模型，可用环境变量 SAMBANOVA_MODEL 覆盖，如
   Qwen2.5-72B-Instruct），端点 https://api.sambanova.ai/v1/chat/completions。
   Key 来自仓库 Secret SAMBANOVA_API_KEY（环境变量）；workflow 的 env 里需加
   SAMBANOVA_API_KEY: ${{ secrets.SAMBANOVA_API_KEY }}（workflow 文件只能走网页改）。
   注册只要邮箱（mvp89900127@gmail.com），不要实名、不要卡；免费 Preview
   模型每模型 20 请求/天、200,000 token/天。注意：不绑卡时调 API 报 402，
   本场跳过，不可当主力。
   Groq 已移除：2026-12-14 官方拒注册（signup_blocked），无 Key，2026-12-14
   晚由 SambaNova 接替第 3 环。
8. Arli AI（滴水级备用，OpenAI 兼容接口）：模型默认 Qwen3.5-27B（可用环境
   变量 ARLI_MODEL 覆盖），端点 https://api.arliai.com/v1/chat/completions。
   Key 来自仓库 Secret ARLI_API_KEY；每模型每 2 天 5 次请求。
9. 智谱 GLM 国内（永久免费不限量，OpenAI 兼容接口）：模型默认 glm-4-flash，
   端点 https://open.bigmodel.cn/api/paas/v4/chat/completions；Key 来自
   GLM_API_KEY。2026-12-14 用户确认：GLM 要身份证实名做不了，此路已作废，
   代码保留作末级备用。

改写规则（写进提示词并在落盘前校验）：
- 保持原意；数字可约数但量级不变；不编造没有的事实、人名、引言。
- 正文 bodyJa 约 300–600 日文字符（分 3 段）；bodyZh 为对应中文版。
- 标题日文为主并附中文翻译；摘要日文+中文各 1–2 句。
- 不标注出处、不留来源链接、不出现来源媒体名。
- 校验失败（JSON 解析失败 / 字数越界 / 含链接或出典字样）重试 1 次，
  仍失败则丢弃该篇（记日志，不阻断其他篇，不编造替补）。

用法:
  GEMINI_API_KEY=... python3 rewrite.py [--raw raw_items.json]
                                        [--articles articles.json]
  python3 rewrite.py --backend connector --raw raw_items.json --limit 3  # 本地实测
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
MODEL = "gemini-4-hydrogen"
# GEMINI_API_URL 可覆盖（仅本地桩测试用；Actions 里不设，走默认官方端点）
API_URL = os.environ.get(
    "GEMINI_API_URL",
    f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent")
# GLM 备用：智谱 BigModel，OpenAI 兼容接口；模型默认 glm-4-flash（永久免费），
# 可用环境变量 GLM_MODEL 覆盖（如 glm-4.7-flash）
GLM_API_URL = os.environ.get(
    "GLM_API_URL", "https://open.bigmodel.cn/api/paas/v4/chat/completions")
GLM_MODEL = os.environ.get("GLM_MODEL", "glm-4-flash")
# SambaNova 备用：OpenAI 兼容接口；模型默认 Meta-Llama-3.3-70B-Instruct（免费 Preview），
# 可用环境变量 SAMBANOVA_MODEL 覆盖（如 Qwen2.5-72B-Instruct）
SAMBANOVA_API_URL = os.environ.get(
    "SAMBANOVA_API_URL", "https://api.sambanova.ai/v1/chat/completions")
SAMBANOVA_MODEL = os.environ.get("SAMBANOVA_MODEL", "Meta-Llama-3.3-70B-Instruct")
# Z.AI 备用：智谱 GLM 国际站，OpenAI 兼容接口；模型默认 glm-4.7-flash（永久免费无上限），
# 可用环境变量 ZAI_MODEL 覆盖
ZAI_API_URL = os.environ.get(
    "ZAI_API_URL", "https://api.z.ai/api/paas/v4/chat/completions")
ZAI_MODEL = os.environ.get("ZAI_MODEL", "glm-4.7-flash")
# DeepSeek 备用：OpenAI 兼容接口；模型默认 deepseek-chat（日文极强），
# 可用环境变量 DEEPSEEK_MODEL 覆盖
DEEPSEEK_API_URL = os.environ.get(
    "DEEPSEEK_API_URL", "https://api.deepseek.com/v1/chat/completions")
DEEPSEEK_MODEL = os.environ.get("DEEPSEEK_MODEL", "deepseek-chat")
# MiniMax 国际站备用：OpenAI 兼容接口；模型默认 MiniMax-M3.1-Flash，
# 可用环境变量 MINIMAX_MODEL 覆盖
MINIMAX_API_URL = os.environ.get(
    "MINIMAX_API_URL", "https://api.minimax.io/v1/chat/completions")
MINIMAX_MODEL = os.environ.get("MINIMAX_MODEL", "MiniMax-M3.1-Flash")
# Fireworks AI 备用：OpenAI 兼容接口；模型默认 gpt-oss-120b，
# 可用环境变量 FIREWORKS_MODEL 覆盖
FIREWORKS_API_URL = os.environ.get(
    "FIREWORKS_API_URL", "https://api.fireworks.ai/inference/v1/chat/completions")
FIREWORKS_MODEL = os.environ.get(
    "FIREWORKS_MODEL", "accounts/fireworks/models/gpt-oss-120b")
# Novita AI 备用：OpenAI 兼容接口；模型默认 meta-llama/llama-3.3-70b-instruct，
# 注册后以控制台 $0 模型列表为准，可用环境变量 NOVITA_MODEL 覆盖
NOVITA_API_URL = os.environ.get(
    "NOVITA_API_URL", "https://api.novita.ai/openai/v1/chat/completions")
NOVITA_MODEL = os.environ.get("NOVITA_MODEL", "meta-llama/llama-3.3-70b-instruct")
# Arli AI 备用：OpenAI 兼容接口；模型默认 Qwen3.5-27B，
# 可用环境变量 ARLI_MODEL 覆盖
ARLI_API_URL = os.environ.get(
    "ARLI_API_URL", "https://api.arliai.com/v1/chat/completions")
ARLI_MODEL = os.environ.get("ARLI_MODEL", "Qwen3.5-27B")
BODY_MIN, BODY_MAX = 250, 700   # 目标 300–600，校验放宽到 250–700
FORBIDDEN = ("http://", "https://", "出典", "引用元", "ソース：", "情報源",
             "によると", "によります", "発表しました", "発表した")

PROMPT_TEMPLATE = """你是一名日文新闻编辑。把下面这条日本新闻改写成速報特集ニュース的原创短稿，
只根据给定的标题和摘要写，不要编造摘要里没有的事实、人名、数字、引言。
数字可以约数，但量级不能变（例如 1.2 万不能写成 12 万）。

标题：{title}
摘要：{summary}

只输出一个 JSON 对象，不要 markdown 代码围栏，不要多余文字，字段如下：
{{
  "titleJa": "日文标题，20字以内，新闻体",
  "titleZh": "中文标题翻译",
  "summaryJa": "日文摘要，1-2句，60字以内",
  "summaryZh": "中文摘要翻译",
  "bodyJa": "日文正文，300-600字，分3段，段与段之间用空行分隔",
  "bodyZh": "中文正文，与日文正文对应，分3段"
}}
要求：不要出现任何链接、不要标注出处、不要提及来源媒体名。
"""

HELPER = Path.home() / "workspace/custom-connectors/custom.gemini/bin/generate.py"


def call_gemini_rest(prompt, api_key, timeout=60):
    body = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.7,
                             "responseMimeType": "application/json"},
    }).encode("utf-8")
    req = urllib.request.Request(
        API_URL, data=body,
        headers={"Content-Type": "application/json",
                 "x-goog-api-key": api_key},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data["candidates"][0]["content"]["parts"][0]["text"]
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "ignore")[:300]
        raise RuntimeError(f"Gemini HTTP {e.code}: {detail}") from e


def call_openai_chat(prompt, api_url, model, api_key, label, timeout=60):
    """OpenAI 兼容 chat completions（GLM / Z.AI / SambaNova 共用），强制 JSON 输出。"""
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.7,
        "response_format": {"type": "json_object"},
    }).encode("utf-8")
    req = urllib.request.Request(
        api_url, data=body,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {api_key}"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data["choices"][0]["message"]["content"]
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "ignore")[:300]
        raise RuntimeError(f"{label} HTTP {e.code}: {detail}") from e


def call_glm_rest(prompt, api_key, timeout=60):
    """智谱 GLM 备用：OpenAI 兼容 chat completions，强制 JSON 输出。"""
    return call_openai_chat(prompt, GLM_API_URL, GLM_MODEL, api_key, "GLM", timeout)


def call_sambanova_rest(prompt, api_key, timeout=60):
    """SambaNova 备用：OpenAI 兼容 chat completions，强制 JSON 输出。"""
    return call_openai_chat(prompt, SAMBANOVA_API_URL, SAMBANOVA_MODEL, api_key, "SambaNova", timeout)


def call_zai_rest(prompt, api_key, timeout=60):
    """Z.AI 备用：智谱 GLM 国际站，OpenAI 兼容 chat completions，强制 JSON 输出。"""
    return call_openai_chat(prompt, ZAI_API_URL, ZAI_MODEL, api_key, "Z.AI", timeout)


def call_deepseek_rest(prompt, api_key, timeout=60):
    """DeepSeek 备用：OpenAI 兼容 chat completions，强制 JSON 输出。"""
    return call_openai_chat(prompt, DEEPSEEK_API_URL, DEEPSEEK_MODEL, api_key, "DeepSeek", timeout)


def call_minimax_rest(prompt, api_key, timeout=60):
    """MiniMax 国际站备用：OpenAI 兼容 chat completions，强制 JSON 输出。"""
    return call_openai_chat(prompt, MINIMAX_API_URL, MINIMAX_MODEL, api_key, "MiniMax", timeout)


def call_fireworks_rest(prompt, api_key, timeout=60):
    """Fireworks AI 备用：OpenAI 兼容 chat completions，强制 JSON 输出。"""
    return call_openai_chat(prompt, FIREWORKS_API_URL, FIREWORKS_MODEL, api_key, "Fireworks", timeout)


def call_novita_rest(prompt, api_key, timeout=60):
    """Novita AI 备用：OpenAI 兼容 chat completions，强制 JSON 输出。"""
    return call_openai_chat(prompt, NOVITA_API_URL, NOVITA_MODEL, api_key, "Novita", timeout)


def call_arli_rest(prompt, api_key, timeout=60):
    """Arli AI 备用：OpenAI 兼容 chat completions，强制 JSON 输出。"""
    return call_openai_chat(prompt, ARLI_API_URL, ARLI_MODEL, api_key, "Arli", timeout)


def call_gemini_connector(prompt, timeout=90):
    """本地实测专用：走已注册的 custom.gemini 连接，不接触 Key 明文。"""
    if not HELPER.exists():
        raise RuntimeError(f"connector helper 不存在: {HELPER}")
    out = subprocess.run(
        [sys.executable, str(HELPER), prompt, "--model", MODEL],
        capture_output=True, text=True, timeout=timeout)
    if out.returncode != 0:
        raise RuntimeError(f"connector helper 失败: {out.stderr.strip()[:300]}")
    return out.stdout.strip()


def parse_json(text):
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in reply")
    return json.loads(text[start:end + 1])


def validate(obj):
    """返回 (ok, reason)。"""
    for k in ("titleJa", "titleZh", "summaryJa", "summaryZh", "bodyJa", "bodyZh"):
        if not isinstance(obj.get(k), str) or not obj[k].strip():
            return False, f"missing/empty {k}"
    n = len(re.sub(r"\s", "", obj["bodyJa"]))
    if not (BODY_MIN <= n <= BODY_MAX):
        return False, f"bodyJa {n} chars out of {BODY_MIN}-{BODY_MAX}"
    joined = json.dumps(obj, ensure_ascii=False)
    for bad in FORBIDDEN:
        if bad in joined:
            return False, f"forbidden token: {bad!r}"
    if len(obj["titleJa"]) > 40:
        return False, "titleJa too long"
    return True, ""


def rewrite_one(item, call, idx=0):
    prompt = PROMPT_TEMPLATE.format(title=item["title"], summary=item.get("summary") or "")
    last_err = ""
    for attempt in (1, 2):
        try:
            obj = parse_json(call(prompt, idx))
        except Exception as e:  # noqa: BLE001
            last_err = f"parse: {e}"
            time.sleep(2)
            continue
        ok, reason = validate(obj)
        if ok:
            return obj
        last_err = f"validate: {reason}"
        time.sleep(2)
    raise RuntimeError(last_err)


def make_chain_call(backends, start_idx=0):
    """轮换调用：每篇从轮换起点开始，按环形顺序尝试各后端。

    backends: [(名字, 调用函数)]，名字只用于日志。
    每篇的起点按 (start_idx + 篇序号) % 环数轮换；本场内某后端报错就
    标记死亡、本场不再试它；单篇最多试遍全环；全部耗尽时抛出 RuntimeError。
    429=限额、402=预付款/额度耗尽、401/403/5xx 也一样跳过（由下一免费后端接替）。
    """
    n = len(backends)
    dead = [False] * n

    def call(prompt, item_idx=0):
        start = (start_idx + item_idx) % n
        last_err = None
        for step in range(n):
            i = (start + step) % n
            if dead[i]:
                continue
            name, fn = backends[i]
            try:
                return fn(prompt)
            except Exception as e:  # noqa: BLE001
                dead[i] = True
                last_err = e
                print(f"  ! {name} 出错（{str(e)[:120]}），本场跳过", file=sys.stderr)
        raise RuntimeError(f"all backends exhausted: {last_err}")

    return call


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", default=str(BASE / "raw_items.json"))
    ap.add_argument("--articles", default=str(BASE / "articles.json"))
    ap.add_argument("--limit", type=int, default=0, help="只改写前 N 篇（本地实测用）")
    ap.add_argument("--backend", choices=["rest", "connector"], default="rest",
                    help="rest=环境变量 GEMINI_API_KEY（Actions 用）；"
                         "connector=本地 custom.gemini 连接（实测用）")
    ap.add_argument("--dry-run", action="store_true", help="只改写打印，不写 articles.json")
    ap.add_argument("--queue", default=str(BASE / "muse-queue.json"),
                    help="Muse 改写线队列文件（存在时跳过已认领链接；不存在则忽略）")
    args = ap.parse_args()

    raw_path = Path(args.raw)
    if not raw_path.exists():
        print(f"no raw items: {raw_path}", file=sys.stderr)
        return 0
    items = json.loads(raw_path.read_text(encoding="utf-8")).get("items", [])
    if args.limit:
        items = items[: args.limit]
    # Muse 改写线认领去重：取材后、改写前再读一次队列（认领可能在取材后才落下），
    # 跳过 Muse 正在改（claimed 未满 90 分钟）的链接。队列不存在/读坏时不过滤。
    try:
        sys.path.insert(0, str(BASE))
        from fetch_news import load_muse_blocked_links
        blocked = load_muse_blocked_links(
            Path(args.queue), datetime.now(timezone.utc))
    except Exception as e:  # noqa: BLE001
        print(f"! muse-queue 读取失败，跳过去重: {e}", file=sys.stderr)
        blocked = set()
    if blocked:
        before = len(items)
        items = [it for it in items if (it.get("link") or "") not in blocked]
        print(f"muse-queue: 跳过 {before - len(items)} 条 Muse 已认领链接")
    if not items:
        print("rewrite: no items to rewrite")
        return 0

    articles_path = Path(args.articles)
    existing = []
    if articles_path.exists():
        data = json.loads(articles_path.read_text(encoding="utf-8"))
        existing = data["articles"] if isinstance(data, dict) else data
    next_id = (max((a.get("id") or 0) for a in existing) + 1) if existing else 1

    if args.backend == "rest":
        api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not api_key:
            print("GEMINI_API_KEY 未设置（Actions 里由仓库 Secret 注入）", file=sys.stderr)
            return 2
        sambanova_key = os.environ.get("SAMBANOVA_API_KEY", "").strip()
        gemini_key2 = os.environ.get("GEMINI_API_KEY_2", "").strip()
        zai_key = os.environ.get("ZAI_API_KEY", "").strip()
        deepseek_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
        minimax_key = os.environ.get("MINIMAX_API_KEY", "").strip()
        fireworks_key = os.environ.get("FIREWORKS_API_KEY", "").strip()
        novita_key = os.environ.get("NOVITA_API_KEY", "").strip()
        arli_key = os.environ.get("ARLI_API_KEY", "").strip()
        glm_key = os.environ.get("GLM_API_KEY", "").strip()
        backends = [("Gemini", lambda p: call_gemini_rest(p, api_key))]
        if gemini_key2:
            backends.append(("Gemini-2", lambda p: call_gemini_rest(p, gemini_key2)))
        if zai_key:
            backends.append(("Z.AI", lambda p: call_zai_rest(p, zai_key)))
        if deepseek_key:
            backends.append(("DeepSeek", lambda p: call_deepseek_rest(p, deepseek_key)))
        if minimax_key:
            backends.append(("MiniMax", lambda p: call_minimax_rest(p, minimax_key)))
        if fireworks_key:
            backends.append(("Fireworks", lambda p: call_fireworks_rest(p, fireworks_key)))
        if novita_key:
            backends.append(("Novita", lambda p: call_novita_rest(p, novita_key)))
        if sambanova_key:
            backends.append(("SambaNova", lambda p: call_sambanova_rest(p, sambanova_key)))
        if arli_key:
            backends.append(("Arli", lambda p: call_arli_rest(p, arli_key)))
        if glm_key:
            backends.append(("GLM", lambda p: call_glm_rest(p, glm_key)))
        chain = " → ".join(n for n, _ in backends)
        print(f"轮换链：{chain}")
        call = make_chain_call(backends, start_idx=next_id % len(backends))
    else:
        call = lambda p, idx=0: call_gemini_connector(p)

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    done, failed = [], []
    t0 = time.time()
    for i, item in enumerate(items):
        print(f"[{i + 1}/{len(items)}] {item['category']} {item['title'][:36]}")
        try:
            obj = rewrite_one(item, call, i)
        except Exception as e:  # noqa: BLE001
            print(f"  ! dropped: {e}", file=sys.stderr)
            failed.append({"title": item["title"], "link": item.get("link") or "",
                           "summary": item.get("summary") or "",
                           "category": item["category"],
                           "source": item.get("source") or "",
                           "image": item.get("image") or "",
                           "error": str(e)[:200]})
            continue
        body_len = len(re.sub(r"\s", "", obj["bodyJa"]))
        done.append({
            "id": next_id, "titleJa": obj["titleJa"].strip(),
            "titleZh": obj["titleZh"].strip(),
            "summaryJa": obj["summaryJa"].strip(),
            "summaryZh": obj["summaryZh"].strip(),
            "bodyJa": obj["bodyJa"].strip(), "bodyZh": obj["bodyZh"].strip(),
            "category": item["category"], "publishedAt": now_iso,
            "isTop": False, "viewCount": 0, "youtubeVideoId": None,
            # 内部字段：原新闻配图 URL 与原文章页 URL（不渲染、不写来源站名，
            # 仅供 fetch_photos.py 取原图与备查）
            "sourceImage": item.get("image") or None,
            "sourceUrl": item.get("link") or None,
        })
        print(f"  + id={next_id} bodyJa={body_len}字 titleJa={done[-1]['titleJa'][:30]}")
        next_id += 1
        time.sleep(1.5)  # 免费档节流

    elapsed = time.time() - t0
    print(f"rewrite done: ok={len(done)} failed={len(failed)} "
          f"elapsed={elapsed:.1f}s avg={elapsed/max(len(items),1):.1f}s/item")
    for f in failed:
        print(f"  x dropped: {f['title'][:36]} ({f['error']})", file=sys.stderr)

    # 溢出落盘（2026-12-28 新设计）：谷歌轮换全挂掉下来的稿子，追加进
    # muse-queue.json（pending，overflowSource=api-overflow），供噜妹备用线认领。
    # 注意：publish2.yml 的 Commit 步骤目前只 git add articles.json photos.json
    # x-queue.json，这份写入在 Actions 里跑完就丢了、进不了仓库；要爸爸在浏览器
    # 里把 muse-queue.json 加进 git add 后才真正生效。在那之前 runner 靠
    # “RSS 首次见到 3 小时仍未发表”自己判断溢出。写队列失败绝不能影响主流程。
    if failed:
        try:
            import hashlib
            qpath = Path(args.queue)
            if qpath.exists():
                qdata = json.loads(qpath.read_text(encoding="utf-8"))
                if not isinstance(qdata, dict) or "items" not in qdata:
                    qdata = {"version": 1, "items": []}
            else:
                qdata = {"version": 1, "items": []}
            qdata.setdefault("daily", {"date": datetime.now(
                timezone(timedelta(hours=9))).strftime("%Y-%m-%d"),
                "done": 0, "cap": 30})
            qdata.setdefault("backup", {"status": "ok", "checkedAt": None,
                                        "note": ""})
            known = {(it.get("link") or "") for it in qdata["items"]}
            appended = 0
            for f in failed:
                link = (f.get("link") or "").strip()
                if not link or link in known:
                    continue
                qdata["items"].append({
                    "qid": "muse-" + hashlib.sha1(
                        link.encode("utf-8")).hexdigest()[:12],
                    "link": link, "title": f.get("title") or "",
                    "summary": f.get("summary") or "",
                    "category": f.get("category") or "",
                    "source": f.get("source") or "",
                    "image": f.get("image") or "",
                    "enqueuedAt": now_iso, "firstSeenAt": now_iso,
                    "overflowSource": "api-overflow", "status": "pending",
                    "claimedBy": None, "claimedAt": None, "attempts": 0,
                    "articleId": None, "finishedAt": None,
                    "lastError": f.get("error") or ""})
                known.add(link)
                appended += 1
            if appended:
                qdata["updatedAt"] = now_iso
                qpath.write_text(json.dumps(qdata, ensure_ascii=False, indent=1),
                                 encoding="utf-8")
            print(f"overflow: {appended} 篇掉队稿写进 muse-queue.json "
                  f"（需 workflow git add 生效）")
        except Exception as e:  # noqa: BLE001
            print(f"! overflow 写队列失败（不影响主流程）: {e}", file=sys.stderr)

    if args.dry_run:
        print(json.dumps(done, ensure_ascii=False, indent=1))
        return 0
    merged = sorted(existing + done, key=lambda a: a.get("id") or 0, reverse=True)
    articles_path.write_text(
        json.dumps({"articles": merged}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"articles.json: {len(existing)} -> {len(merged)} 篇（全部保留，不再截断）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
