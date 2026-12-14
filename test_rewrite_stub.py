#!/usr/bin/env python3
"""rewrite.py 桩测试（stub test）：不联网、不调真 Key。

验证 SambaNova 后端接入正确：
1. 常量：端点与默认模型名；
2. call_sambanova_rest：用桩 urlopen 返回 canned OpenAI 格式响应，校验
   请求 URL / 模型 / Authorization 头 / response_format；
3. 备用链回退：Z.AI 429 后切到 SambaNova；
4. main() 端到端：桩掉 urlopen（Gemini/Z.AI 返回 429，SambaNova 成功），
   用假 Key 跑 --dry-run，校验打印的链顺序为
   Gemini → Gemini-2 → Z.AI → SambaNova → GLM，且 Groq 不在链里；
5. 未设 SAMBANOVA_API_KEY 时链里跳过 SambaNova。

运行：python3 test_rewrite_stub.py（全程离线，Key 只用 dummy 占位值）
"""
import contextlib
import io
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rewrite  # noqa: E402

PASS = 0


def check(name, cond, detail=""):
    global PASS
    assert cond, f"FAIL: {name} {detail}"
    PASS += 1
    print(f"  ok: {name}")


def canned_body():
    para = "東京で新しい技術の発表会が開かれ、多くの人が集まった。"
    body_ja = "\n\n".join([para * 4] * 3)
    body_zh = "东京举办了一场新技术发布会，吸引了许多人前来参加。" * 6
    return {
        "titleJa": "東京で新技術の発表会が開かれる",
        "titleZh": "东京举办新技术发布会",
        "summaryJa": "東京で新しい技術の発表会が開かれた。",
        "summaryZh": "东京举办了一场新技术发布会。",
        "bodyJa": body_ja,
        "bodyZh": body_zh,
    }


class FakeResp:
    def __init__(self, payload):
        self._data = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def stub_openai_success(req, **kw):
    payload = {"choices": [{"message": {"content": json.dumps(canned_body(), ensure_ascii=False)}}]}
    return FakeResp(payload)


def stub_429_then_sambanova(req, **kw):
    url = req.full_url
    if "api.sambanova.ai" in url:
        return stub_openai_success(req, **kw)
    raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, io.BytesIO(b'{"error":"quota"}'))


def test_constants():
    print("1) 常量")
    check("SAMBANOVA_API_URL", rewrite.SAMBANOVA_API_URL == "https://api.sambanova.ai/v1/chat/completions",
          rewrite.SAMBANOVA_API_URL)
    check("SAMBANOVA_MODEL", rewrite.SAMBANOVA_MODEL == "Meta-Llama-3.3-70B-Instruct",
          rewrite.SAMBANOVA_MODEL)
    check("无 Groq 常量", not hasattr(rewrite, "GROQ_API_URL") and not hasattr(rewrite, "GROQ_MODEL"))


def test_call_sambanova_rest():
    print("2) call_sambanova_rest（桩 urlopen）")
    seen = {}
    orig = urllib.request.urlopen

    def spy(req, **kw):
        seen["url"] = req.full_url
        seen["headers"] = dict(req.header_items())
        seen["body"] = json.loads(req.data.decode("utf-8"))
        return stub_openai_success(req, **kw)

    urllib.request.urlopen = spy
    try:
        out = rewrite.call_sambanova_rest("test prompt", "dummy-key")
    finally:
        urllib.request.urlopen = orig
    check("返回 canned 内容", json.loads(out)["titleJa"] == "東京で新技術の発表会が開かれる")
    check("请求 URL", seen["url"] == "https://api.sambanova.ai/v1/chat/completions", seen["url"])
    check("模型名", seen["body"]["model"] == "Meta-Llama-3.3-70B-Instruct")
    check("Bearer 头", seen["headers"].get("Authorization") == "Bearer dummy-key")
    check("强制 JSON", seen["body"]["response_format"] == {"type": "json_object"})
    check("无 Groq 调用函数", not hasattr(rewrite, "call_groq_rest"))


def test_chain_fallback():
    print("3) 备用链回退（Z.AI 429 → SambaNova）")
    orig = urllib.request.urlopen

    def zai_429(req, **kw):
        raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {},
                                     io.BytesIO(b'{"error":"quota"}'))

    def sambanova_ok(req, **kw):
        return stub_openai_success(req, **kw)

    call = rewrite.make_chain_call([
        ("Z.AI", lambda p: rewrite.call_openai_chat(p, "https://api.z.ai/api/paas/v4/chat/completions",
                                                     "glm-4.7-flash", "dummy", "Z.AI")),
        ("SambaNova", lambda p: rewrite.call_sambanova_rest(p, "dummy")),
    ])
    # 先让 Z.AI 走 429 路径，再整体验证回退逻辑（直接用 make_chain_call 内部行为）
    urllib.request.urlopen = zai_429
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        try:
            call("x")
            raise AssertionError("应先在 Z.AI 429 时切到 SambaNova")
        except RuntimeError as e:
            # Z.AI 429 后切 SambaNova；SambaNova 的桩此时仍是 zai_429 也会 429，
            # 但它是链尾，无下一环则直接抛出——用这点确认切环确实发生
            assert "429" in str(e), str(e)
    urllib.request.urlopen = sambanova_ok
    # Z.AI 429 → SambaNova 成功：把 Z.AI 换成一个固定 429 的函数
    def always_429(prompt):
        raise RuntimeError("Z.AI HTTP 429: quota")

    call2 = rewrite.make_chain_call([
        ("Z.AI", always_429),
        ("SambaNova", lambda p: rewrite.call_sambanova_rest(p, "dummy")),
    ])
    err2 = io.StringIO()
    with contextlib.redirect_stderr(err2):
        out = call2("x")
    check("回退后 SambaNova 返回内容", json.loads(out)["titleJa"] == "東京で新技術の発表会が開かれる")
    check("回退日志提到 SambaNova", "SambaNova" in err2.getvalue(), err2.getvalue())
    urllib.request.urlopen = orig


def run_main_with_env(env_extra, raw_items, expect_chain, expect_no_groq=True):
    orig_env = dict(os.environ)
    orig_argv = sys.argv[:]
    orig_urlopen = urllib.request.urlopen
    for k in ("GEMINI_API_KEY", "GEMINI_API_KEY_2", "ZAI_API_KEY",
              "SAMBANOVA_API_KEY", "GLM_API_KEY", "GROQ_API_KEY"):
        os.environ.pop(k, None)
    os.environ.update(env_extra)
    tmp = Path("/tmp/sambanova-stub")
    tmp.mkdir(exist_ok=True)
    raw_path = tmp / "raw_items.json"
    art_path = tmp / "articles.json"
    raw_path.write_text(json.dumps({"items": raw_items}, ensure_ascii=False), encoding="utf-8")
    sys.argv = ["rewrite.py", "--raw", str(raw_path), "--articles", str(art_path), "--dry-run"]
    urllib.request.urlopen = stub_429_then_sambanova
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = rewrite.main()
    finally:
        os.environ.clear()
        os.environ.update(orig_env)
        sys.argv = orig_argv
        urllib.request.urlopen = orig_urlopen
    return rc, out.getvalue(), err.getvalue()


def test_main_chain():
    print("4) main() 端到端链顺序（桩：Gemini/Z.AI 429 → SambaNova 成功）")
    item = {"title": "テスト記事のタイトル", "summary": "これはテスト用の要約です。",
            "category": "テスト", "link": "https://example.com/x"}
    env = {"GEMINI_API_KEY": "dummy", "GEMINI_API_KEY_2": "dummy2",
           "ZAI_API_KEY": "dummy-z", "SAMBANOVA_API_KEY": "dummy-s",
           "GLM_API_KEY": "dummy-g", "GROQ_API_KEY": "dummy-groq-should-be-ignored"}
    rc, out, err = run_main_with_env(env, [item], None)
    check("main 返回 0", rc == 0, f"rc={rc} err={err}")
    check("链顺序", "备用链：Gemini → Gemini-2 → Z.AI → SambaNova → GLM" in out, out.splitlines()[:3])
    check("链注明 SambaNova 模型", "SambaNova 模型 Meta-Llama-3.3-70B-Instruct" in out)
    check("链里无 Groq", "Groq" not in out, out)
    check("改写成功 1 篇", "rewrite done: ok=1 failed=0" in out, out)
    check("回退日志出现两次", out.count("429，本场切") + err.count("429，本场切") >= 2, err)

    print("5) 未设 SAMBANOVA_API_KEY 时跳过该环")
    env2 = {"GEMINI_API_KEY": "dummy", "ZAI_API_KEY": "dummy-z", "GLM_API_KEY": "dummy-g"}
    rc2, out2, err2 = run_main_with_env(env2, [item], None)
    check("main 返回 0", rc2 == 0, f"rc={rc2} err={err2}")
    check("链跳过 SambaNova", "备用链：Gemini → Z.AI → GLM" in out2, out2.splitlines()[:3])
    check("无 SambaNova 字样", "SambaNova" not in out2, out2)


if __name__ == "__main__":
    test_constants()
    test_call_sambanova_rest()
    test_chain_fallback()
    test_main_chain()
    print(f"\n全部通过：{PASS} 项（离线桩测试，未发真实请求，未用真 Key）")
