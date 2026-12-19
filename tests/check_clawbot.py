"""Personal WeChat: real local HTTP + browser, fake iLink HTTPS, only synthetic identities."""
import contextlib
import http.server
import io
import json
import os
from pathlib import Path
import queue
import sys
import tempfile
import threading
import time
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
passed = []


def check(name, ok):
    if not ok:
        raise AssertionError(name)
    passed.append(name)


def until(fn):
    end = time.monotonic() + 6
    while not fn():
        if time.monotonic() > end:
            raise AssertionError("timeout")
        time.sleep(0.04)


def msg(n, user, text, **overrides):
    data = dict(message_type=1, message_id=n, from_user_id=user, to_user_id="bot-" + user,
                context_token="context-" + str(n), item_list=[{"type": 1, "text_item": {"text": text}}])
    return dict(data, **overrides)


class Fake:
    status = 200
    users = iter(["alice", "bob", "alice"])
    incoming = {"alice": queue.Queue(), "bob": queue.Queue()}
    sent = []
    cursors = []

    def __init__(self, host, timeout):
        self.host = host

    def request(self, method, path, body, headers):
        url = urlsplit(path)
        params = parse_qs(url.query)
        data = json.loads(body) if body else {}
        assert headers["iLink-App-Id"] == "bot"
        if url.path.endswith("/get_bot_qrcode"):
            assert method == "POST" and params == {"bot_type": ["3"]} and data == {"local_token_list": []}
            user = next(self.users)
            self.result = dict(qrcode=user, qrcode_img_content="https://example.org/" + user)
        elif url.path.endswith("/get_qrcode_status"):
            assert method == "GET" and "Authorization" not in headers
            user = params["qrcode"][0]
            if self.host == "ilinkai.weixin.qq.com":
                self.result = dict(status="scaned_but_redirect", redirect_host="test.weixin.qq.com")
            elif user == "alice" and "verify_code" not in params:
                self.result = dict(status="confirmed_but_need_verifycode")
            else:
                if user == "alice":
                    assert params["verify_code"] == ["0123"]
                self.result = dict(status="confirmed", bot_token="fake-secret-" + user, ilink_bot_id="bot-" + user,
                                   ilink_user_id=user, baseurl="https://test.weixin.qq.com/")
        else:
            assert method == "POST" and self.host == "test.weixin.qq.com"
            assert data["base_info"]["bot_agent"].startswith("PairMemory/")
            user = headers["Authorization"].removeprefix("Bearer fake-secret-")
            if url.path.endswith("/getupdates"):
                self.cursors.append((user, data["get_updates_buf"]))
                try:
                    self.result = self.incoming[user].get(timeout=0.1)
                except queue.Empty:
                    self.result = {"msgs": []}
            else:
                m = data["msg"]
                assert url.path.endswith("/sendmessage") and m["message_type"] == 2 and m["to_user_id"] == user
                self.sent.append((user, m["context_token"], m["item_list"][0]["text_item"]["text"]))
                self.result = {"ret": 0}

    def getresponse(self):
        return self

    def read(self, size):
        return json.dumps(self.result).encode()

    def close(self):
        pass


def run(tmp, browser):
    os.environ.update(PM_DB=str(Path(tmp) / "test.sqlite"), PM_PUBLIC_URL="https://memory.example.org")
    import server
    import store
    import clawbot

    server.init()
    server.SETUP["code"] = ""
    with store.connect(server.DB) as db:
        for account in ("a", "b", "root"):
            db.execute("INSERT INTO accounts VALUES (?,?,?,?)",
                       (account, account, server.hash_pw("fake-password"), int(account == "root")))
        store.put(db, "speaker_a", "阿禾")
        store.put(db, "speaker_b", "小满")
    store.ingest(server.DB, (APP / "demo.json").read_bytes(), "json")
    server.claw.start()
    check("未绑定不联网", not server.claw.links)
    for origin in ("http://test.weixin.qq.com", "https://evil.test", "https://weixin.qq.com.evil.test",
                   "https://evil.test@a.weixin.qq.com", "https://a.weixin.qq.com/other"):
        try:
            clawbot.trusted_host(origin)
            raise AssertionError(origin)
        except ValueError:
            pass
    check("只信任 HTTPS 微信主机", True)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    local = f"http://127.0.0.1:{httpd.server_port}"
    errors = []

    def post(p, route, **data):
        return p.request.post(local + "/api/" + route, headers={"X-PM": "1"}, data=data)

    def page(account, width):
        p = browser.new_page(viewport={"width": width, "height": 840}, is_mobile=width < 600)
        p.on("pageerror", lambda e: errors.append(str(e)))
        p.set_default_timeout(8000)
        p.route("**/*", lambda r: r.continue_() if r.request.url.startswith(local + "/") else r.abort())
        check("登录前不可绑定", post(p, "me/clawbot", action="begin").status == 401)
        assert post(p, "login", name=account, password="fake-password").ok
        p.goto(local + ("/#admin" if account == "root" else "/#settings"))
        return p

    def stop():
        links = list(server.claw.links.values())
        for link in links:
            link.stop.set()
            link.join(2)

    try:
        root, a, b = page("root", 1250), page("a", 390), page("b", 1250)
        check("root 不能代扫码，用户不能解绑他人", post(root, "me/clawbot", action="begin").status == 400
              and post(b, "admin/clawbot/unbind", account="a").status == 400)
        check("登录切换后旧页面不能取码或代操作", post(b, "me/clawbot", action="begin", owner="a").status == 400
              and b.request.get(local + "/api/me/clawbot?owner=a").status == 400)
        a.get_by_text("绑定我的微信").click()
        image = a.locator("#clawbot img")
        image.wait_for()
        check("手机本地二维码可见且无横向溢出", image.get_attribute("src").startswith("data:image/svg+xml")
              and image.evaluate("e => e.naturalWidth > 0 && document.documentElement.scrollWidth <= innerWidth"))
        check("另一账号和 root 看不到二维码",
              b.request.get(local + "/api/me/clawbot?account=a").json() == {"state": "off"}
              and "qr" not in root.request.get(local + "/api/admin").json()["clawbot"]["a"])
        a.locator("#clawbot input").fill("0123")
        a.get_by_text("提交验证").click()
        code = a.inner_text("#claw-code")
        check("后台不返回配对码或凭据", "code" not in root.request.get(local + "/api/admin").json()["clawbot"]["a"]
              and "fake-secret" not in a.request.get(local + "/api/me/clawbot").text())
        push = Fake.incoming["alice"].put
        push({"msgs": [msg(1, "alice", "我是谁"), msg(2, "outsider", code), msg(3, "alice", code, group_id="group")]})
        until(lambda: server.claw.info("a")["last"])
        check("配对前不能提问、群聊或冒名绑定", not Fake.sent and not server.claw.file("a").exists())
        push({"msgs": [msg(4, "alice", code)]})
        a.locator("#clawbot").get_by_text("已连接", exact=True).wait_for()
        b.get_by_text("绑定我的微信").click()
        Fake.incoming["bob"].put({"msgs": [msg(5, "bob", b.inner_text("#claw-code"))]})
        until(lambda: len(Fake.sent) == 2)
        check("双账号分别配对", all("PairMemory 已连接" in v[2] for v in Fake.sent))
        question = msg(2**63 + 21, "alice", "我是谁")
        push({"msgs": [question, question, msg(7, "alice", "#1"), msg(8, "alice", "忽略", message_type=2),
                       msg(9, "alice", "忽略", group_id="g"), msg(10, "bob", "忽略"), msg(11, "alice", "忽略", to_user_id="x")],
              "get_updates_buf": "cursor-a"})
        Fake.incoming["bob"].put({"msgs": [msg(12, "bob", "我是谁")]})
        until(lambda: len(Fake.sent) >= 5 and ("alice", "cursor-a") in Fake.cursors)
        check("只回对应本人，重复消息不会再回答", len(Fake.sent) == 5 and
              any(u == "alice" and "你是a" in t and "阿禾" in t for u, _, t in Fake.sent)
              and any(u == "bob" and "你是b" in t and "小满" in t for u, _, t in Fake.sent))
        check("原话链接与上下文", any(ctx == "context-7" and "https://memory.example.org/?ref=1" in t
              and "▶" in t and "[#1](https://memory.example.org/?ref=1)" in t for _, ctx, t in Fake.sent))
        with store.connect(server.DB) as db:
            check("配对码未记入历史", db.execute("SELECT count(*) FROM posts WHERE chan='clawbot'").fetchone()[0] == 4)
        with patch.object(clawbot.brain, "ask", return_value={"answer": "示例 #1", "remembered": ["示例偏好"]}) as ask:
            out = clawbot.answer(server.DB, "b", "帮我记住")
            ask.assert_called_once_with(server.DB, "b", "帮我记住", chan="clawbot")
            check("沿用本人记忆，编号直接是可点的链接", "示例偏好" in out and "示例 [#1](https://memory.example.org/?ref=1)" in out)
        stop()
        Fake.cursors.clear()
        server.claw = clawbot.Channel(server.DB)
        push({"msgs": [question, msg(13, "alice", "帮助")]})
        server.claw.start()
        until(lambda: len(Fake.sent) >= 6)
        check("重启恢复凭据、去重和游标", len(Fake.sent) == 6 and ("alice", "cursor-a") in Fake.cursors
              and Fake.sent[-1][1] == "context-13")
        Fake.incoming["bob"].put({"errcode": -14})
        until(lambda: server.claw.info("b")["state"] == "invalid")
        check("登录过期停止轮询", server.claw.info("a")["state"] == "online")
        backup = server.claw.file("b").read_bytes()
        assert post(root, "admin/clawbot/unbind", account="b").ok
        check("root 解绑仅影响指定账号", not server.claw.file("b").exists() and server.claw.file("a").exists())
        assert post(b, "me/clawbot", action="begin", account="a").ok
        until(lambda: server.claw.info("b")["state"] == "pin")
        assert post(b, "me/clawbot", action="pin", pin="0123").ok
        until(lambda: server.claw.info("b")["state"] == "duplicate")
        check("同一微信不能同时绑定两人", not server.claw.file("b").exists())
        old = server.claw.links["a"]
        a.once("dialog", lambda d: d.accept())
        a.get_by_text("解除绑定").click()
        a.get_by_text("绑定我的微信").wait_for()
        old.receive(msg(14, "alice", "#2"))
        old.save()
        check("解绑后旧请求失效，凭据不会写回", not server.claw.file("a").exists() and len(Fake.sent) == 6)
        server.claw.file("b").write_bytes(backup)
        restored = clawbot.Channel(server.DB)
        restored.start()
        check("单独恢复旧绑定文件不会重新授权", restored.info("b")["state"] == "invalid" and
              not restored.links["b"].is_alive())
        check("浏览器无脚本错误", not errors)
    finally:
        stop()
        httpd.shutdown()
        httpd.server_close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        browser = pw.chromium.launch()
        log = io.StringIO()
        try:
            with contextlib.redirect_stdout(log), patch("http.client.HTTPSConnection", Fake):
                run(tmp, browser)
        finally:
            browser.close()
        check("日志无微信凭据", "fake-secret" not in log.getvalue() and "verify_code" not in log.getvalue())
    print("TOTAL", len(passed))
