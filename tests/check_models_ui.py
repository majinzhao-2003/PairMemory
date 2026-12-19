"""Local-only browser and request tests for the proxy model selectors (Playwright + Chromium)."""
import contextlib
import http.server
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time

from playwright.sync_api import sync_playwright
from mocks import Mock

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
passed = []


def check(name, ok):
    if not ok:
        raise AssertionError(name)
    passed.append(name)


def run(tmp, browser, proxy):
    os.environ.update(PM_DB=str(Path(tmp) / "pm.sqlite"), PM_MEDIA=str(Path(tmp) / "media"),
                      PM_CODEX_BASE=proxy.url + "/v1", PM_CODEX_KEY="fake-local-only")
    import server
    import store as s
    import brain as b

    proxy.catalog = [{"id": "gemini-4-neon", "supported_reasoning_efforts": [{"reasoning_effort": "high"}, "low"]},
                     {"id": "gemini-4-hydrogen"}, {"id": "gpt-demo"}, {"id": "bad model"},
                     {"id": "gpt-demo"}, {"name": "no id"}]
    db = server.DB
    server.init()
    server.SETUP["code"] = ""
    with s.connect(db) as c:
        for user in ("root", "a"):
            c.execute("INSERT INTO accounts VALUES(?,?,?,?)", (user, user, server.hash_pw("fixture-password"), int(user == "root")))
    b.use_preset(db, "codex", "gpt-demo", "gpt-demo", "root")
    old = b.status(db)["epoch"]
    doc = json.loads((APP / "demo.json").read_bytes())

    def ingest(text):
        doc["messages"] = [dict(m, timestamp=int(time.time()), content=text) for m in doc["messages"][:2]]
        s.ingest(db, s.packed(doc), "json")

    ingest("仅保留在本地的旧积压")
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    local = f"http://127.0.0.1:{httpd.server_port}"
    try:
        errors = []
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.set_default_timeout(5000)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(local + "/") else r.abort())

        def post(url, data):
            return page.request.post(local + "/api/" + url, headers={"X-PM": "1"}, data=data)

        def login(name):
            check("虚构用户登录", post("login", {"name": name, "password": "fixture-password"}).ok)

        login("a")
        check("普通用户不能查代理模型或测试代理", post("admin/proxy-models", {}).status == 400
              and post("admin/test", {"preset": "codex", "ask_model": "x"}).status == 400
              and not proxy.lookups and not proxy.got)
        login("root")
        page.goto(local + "/#admin")
        card = page.locator(".model-card")
        card.get_by_text("代理列出", exact=False).wait_for()
        check("按代理配置读取清单，过滤重复和无效项目", proxy.lookups == [("/v1/models", "Bearer fake-local-only")]
              and page.locator("#ask-model option").count() == 4 and "fake-local-only" not in page.content())
        check("已选模型不随刷新变化，默认跟随代理", page.input_value("#ask-model") == "gpt-demo"
              and not page.input_value("#ask-effort") and not page.input_value("#digest-effort"))
        page.select_option("#ask-model", "gemini-4-neon")
        check("有上报档位时按代理列表展示", page.locator("#ask-effort option").count() == 3)
        page.select_option("#ask-effort", "high")
        page.select_option("#digest-model", "gemini-4-hydrogen")
        page.select_option("#digest-effort", "low")
        card.get_by_text("测试连接", exact=True).click()
        card.get_by_text("连接正常", exact=False).wait_for()
        check("试连不保存、不上传原文", len(proxy.got) == 2 and "旧积压" not in proxy.text()
              and b.status(db)["epoch"] == old and all("测试连接" in r["body"] for r in proxy.got))
        check("试连分别使用两个选择", [(j["model"], j["reasoning_effort"]) for j in
              [json.loads(r["body"]) for r in proxy.got]] == [("gemini-4-neon", "high"), ("gemini-4-hydrogen", "low")])
        page.once("dialog", lambda d: d.accept())
        with page.expect_response("**/api/admin/models") as saved:
            card.get_by_text("保存", exact=True).click()
        check("更换代理整理模型建立新分界", saved.value.json()["switched"] and b.status(db)["epoch"] != old
              and b.work(db) is None and len(proxy.got) == 2)
        card.get_by_text("当前使用", exact=False).filter(has_text="gemini-4-neon").wait_for()
        card.get_by_text("代理列出", exact=False).wait_for()
        page.reload()
        card.get_by_text("代理列出", exact=False).wait_for()
        check("重载后两组模型和强度独立保留", [page.input_value("#" + k) for k in
              ("ask-model", "ask-effort", "digest-model", "digest-effort")] ==
              ["gemini-4-neon", "high", "gemini-4-hydrogen", "low"])
        page.set_viewport_size({"width": 390, "height": 850})
        check("手机管理页未超出屏幕", card.evaluate("e => e.scrollWidth <= e.clientWidth + 1 && document.documentElement.scrollWidth <= innerWidth"))
        proxy.mode = "fail"
        card.get_by_text("刷新模型列表").click()
        card.get_by_text("已保留原选项", exact=False).wait_for()
        check("清单失败仍保留选择", page.input_value("#ask-model") == "gemini-4-neon")
        proxy.mode = "ok"
        ingest("新入库的虚构记录")
        check("新记录由新整理模型处理，旧积压不重发", b.work(db)["status"] == "done" and "旧积压" not in proxy.text()
              and "新入库" in proxy.text(2) and json.loads(proxy.got[-1]["body"])["reasoning_effort"] == "low"
              and json.loads(proxy.got[-1]["body"])["model"] == "gemini-4-hydrogen")
        with s.connect(db) as c:
            for i in range(100):
                s.post(c, "a", "assistant" if i % 2 else "user", f"TURN-{i:03d} " + "a" * 660 + "TOO-LONG")
            s.post(c, "a", "user", "OTHER-GROUP", chan="group1")
            s.post(c, "b", "user", "OTHER-USER")
            s.post(c, "a", "user", "EXPIRED")
            c.execute("UPDATE posts SET created=created-1300 WHERE body='EXPIRED'")
        b.ask(db, "a", "最近说了什么？")
        asks = [json.loads(r["body"]) for r in proxy.since(3)]
        check("规划和回答使用问答模型强度", len(asks) == 2 and all(j["model"] == "gemini-4-neon"
              and j["reasoning_effort"] == "high" for j in asks))
        check("两次请求仅带四条近期记录，每条截断，无其他账号、群或过期记录",
              all(r["body"].count("TURN-") == 4 and "TURN-096" in r["body"] and "TURN-099" in r["body"]
                  and not any(w in r["body"] for w in ("EXPIRED", "OTHER-", "TOO-LONG")) for r in proxy.since(3)))
        check("代理模型不套用直连价格", all(not m["priced"] for m in b.usage(db)["models"]))
        card.locator("#ask-model").select_option("*")
        card.locator("#ask-custom").fill("vendor/model:demo")
        with page.expect_response("**/api/admin/models") as saved:
            card.get_by_text("保存", exact=True).click()
        check("手填 ID 只换问答不影响队列", not saved.value.json()["switched"])
        card.get_by_text("当前使用", exact=False).filter(has_text="vendor/model:demo").wait_for()
        card.get_by_text("代理列出", exact=False).wait_for()
        page.reload()
        card.get_by_text("代理列出", exact=False).wait_for()
        check("自定义模型重载不丢失", page.input_value("#ask-model") == "vendor/model:demo")
        n = len(proxy.got)
        b.ping(db)
        check("跟随代理时不发强度参数", "reasoning_effort" not in json.loads(proxy.got[n]["body"]))
        before = b.status(db)["epoch"]
        same_model = {"preset": "codex", "ask_model": "gemini-4-hydrogen", "digest_model": "gemini-4-hydrogen",
                      "ask_effort": "high", "digest_effort": "medium"}
        n = len(proxy.got)
        check("同一模型两种强度分别测试", post("admin/test", same_model).ok and
              [json.loads(r["body"])["reasoning_effort"] for r in proxy.since(n)] == ["high", "medium"])
        check("只调强度和问答模型不切换分界", not post("admin/models", same_model).json()["switched"]
              and b.status(db)["epoch"] == before)
        bad = {"preset": "codex", "ask_model": "x", "digest_model": "y", "digest_effort": "invalid"}
        check("非法档位不会改变服务或分界", post("admin/models", bad).status == 400 and b.status(db)["epoch"] == before)
        page.select_option("#model-service", "aistudio")
        check("直连配置与代理相互隔离", not page.locator("#ask-effort").is_visible() and not errors)
        page.close()
    finally:
        httpd.shutdown()
        httpd.server_close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        proxy = Mock("Proxy", "openai")
        browser = pw.chromium.launch()
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                run(tmp, browser, proxy)
        finally:
            browser.close()
            proxy.server.shutdown()
            proxy.server.server_close()
    print("TOTAL", len(passed))
