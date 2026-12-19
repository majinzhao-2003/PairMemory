"""Optional browser test. Run with Playwright + Chromium, using only a temporary local fixture."""
import contextlib
import http.server
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
passed = []


def check(label, ok):
    if not ok:
        raise AssertionError(label)
    passed.append(label)


def check_history(page, local):
    page.goto(local + "/#chat")
    pane = page.locator(".chat-scroll")
    rows = pane.locator(".msg")

    def ids():
        return rows.evaluate_all("rows => rows.map(r => Number(r.dataset.id))")

    pane.locator('[data-id="120"]').wait_for()
    check("第一屏由旧到新，停在最新消息", ids() == list(range(81, 121))
          and pane.evaluate("p => p.scrollTop > 0 && p.scrollHeight - p.clientHeight - p.scrollTop < 2"))
    check("消息和筛选栏均在屏幕内", rows.last.bounding_box()["y"] < 820
          and page.locator(".toolbar").bounding_box()["y"] >= 0
          and page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
    for first in (81, 41):
        anchor = pane.locator(f'[data-id="{first}"]')
        y = anchor.evaluate("e => { e.closest('.chat-scroll').scrollTop = 0; return e.getBoundingClientRect().top; }")
        pane.locator(f'[data-id="{first - 40}"]').wait_for()
        check("上翻后原消息仍在原处", abs(anchor.bounding_box()["y"] - y) < 2)
        check("旧消息接在上方，同秒不乱序、不重不漏", ids() == list(range(first - 40, 121)))
    check("跨页日期不重复，到最早消息后不再加载", pane.locator(".day-sep").count() == 2
          and not pane.locator(".load-more").count())
    page.get_by_text("从最早看", exact=True).click()
    pane.get_by_text("加载更多", exact=True).click()
    pane.locator('[data-id="80"]').wait_for()
    check("从最早看时向下追加", ids() == list(range(1, 81)))
    page.get_by_text("从最新看", exact=True).click()
    pane.locator('[data-id="120"]').wait_for()
    search = page.locator(".toolbar input")
    search.fill("示例关键词")
    search.press("Enter")
    pane.locator("mark").first.wait_for()
    check("搜索结果同样从上到下顺读", ids() == list(range(10, 121, 10)))
    search.fill("")
    search.press("Enter")
    pane.locator('[data-id="120"]').wait_for()
    page.get_by_text("日期", exact=True).click()
    pane.locator(".cal-day.has").last.click()
    pane.locator('[data-id="56"]').wait_for()
    check("按日期仍从当天第一条开始", ids() == list(range(56, 96)))
    pane.get_by_text("返回日历").click()
    pane.locator(".cal").wait_for()


def run(tmp, browser):
    os.environ["PM_DB"] = str(Path(tmp) / "links.sqlite")
    os.environ["PM_MEDIA"] = str(Path(tmp) / "media")
    os.environ["PM_PUBLIC_URL"] = "https://memory.example.org"
    import server
    import store
    import wechat

    server.init()
    server.SETUP["code"] = ""
    with store.connect(server.DB) as db:
        db.execute("INSERT INTO accounts VALUES ('a','甲',?,0)", (server.hash_pw("test-only-pass"),))
    doc = json.loads((APP / "demo.json").read_bytes())
    doc["messages"] = [dict(doc["messages"][i % 2], timestamp=1750000000 + i // 2 + (86400 if i >= 55 else 0),
                            content=f"虚构记录{i + 1}" + (" 示例关键词" if i % 10 == 9 else "")) for i in range(120)]
    store.ingest(server.DB, store.packed(doc), "json")
    link = wechat.link_references(server.DB, "#61")
    check("消息链接只携带编号", link == "[#61](https://memory.example.org/?ref=61)")
    target = urlsplit(link.split("](", 1)[1][:-1])
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    local = f"http://127.0.0.1:{httpd.server_port}"
    try:
        for width in (390, 1280):
            page = browser.new_page(viewport={"width": width, "height": 820}, is_mobile=width < 600)
            page.set_default_timeout(4500)
            errors, requests = [], []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("request", lambda req: requests.append(req.url))
            page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(local + "/") else r.abort())
            page.goto(local + target.path + "?" + target.query)
            page.locator("#login-form").wait_for()
            check("登录页不显示找回密码（只有 root 能用 reset-password 重设），也没有管理员登录提示",
                  page.locator("#forgot-open").count() == 0 and page.locator("#reset-form").is_hidden()
                  and "root" not in page.inner_text("#login-form"))
            check("未登录不载入原话", not any("/api/context" in url for url in requests)
                  and page.locator("#drawer").is_hidden()
                  and page.request.get(local + "/api/context?id=61").status == 401)
            page.fill("#ln", "甲")
            page.fill("#lp", "test-only-pass")
            page.click("#login-form button[type=submit]")
            focus = page.locator('#drawer .msg.focus[data-id="61"]')
            focus.wait_for()
            check("登录后保留编号并显示前后各 25 条", page.locator("#drawer .msg").count() == 51
                  and "虚构记录61" in focus.inner_text() and "#61" in page.inner_text("#drawer-title"))
            check("目标原话位于可视范围", 0 < focus.bounding_box()["y"] < 820)
            page.reload()
            focus.wait_for()
            check("刷新保留编号", page.locator("#drawer .focus").count() == 1)
            page.click("#drawer-close")
            check("关闭后留在聊天记录页", "?ref=" not in page.url and page.url.endswith("#chat")
                  and page.locator("#drawer").is_hidden())
            page.goto(local + "/?ref=1")
            page.locator('#drawer .msg.focus[data-id="1"]').wait_for()
            check("已有会话直接打开首条记录", page.locator("#drawer .msg").count() == 26)
            page.get_by_text("加载更晚的消息", exact=True).click()
            page.locator('#drawer .msg[data-id="66"]').wait_for()
            check("支持继续展开上下文", page.locator("#drawer .msg").count() == 66)
            page.goto(local + "/?ref=999999")
            page.locator("#drawer .err").wait_for()
            check("不存在的编号显示明确提示", "没有这条记录" in page.inner_text("#drawer"))
            page.goto(local + "/?ref=1&ref=2")
            page.locator("#shell").wait_for()
            check("拒绝不明确的编号", page.locator("#drawer").is_hidden() and "ref=" not in page.url)
            check_history(page, local)
            page.goto(local + "/#settings")
            page.locator("#view .card").first.wait_for()
            check("我的页面保留微信入口，没有说明卡片或空白占位", page.locator("#view .card").count() == 5
                  and page.locator("#view .card h3").all_inner_texts() ==
                  ["账号", "普通微信 · PairMemory", "我在聊天记录里是", "修改密码", "资料概况"])
            check("页面无脚本错误和外部请求", not errors and all(url.startswith(local + "/") for url in requests))
            page.close()
    finally:
        httpd.shutdown()
        httpd.server_close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                run(tmp, browser)
        finally:
            browser.close()
    print("TOTAL", len(passed))
