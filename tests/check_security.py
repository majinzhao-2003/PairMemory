"""Security checks: injection, other people's data, root-only actions, paths, CSRF, cookies, brute force. Fictitious data."""
import http.cookiejar
import io
import json
import os
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
sys.path.insert(0, str(Path(__file__).resolve().parent))
tmp = tempfile.TemporaryDirectory()
os.environ["PM_DB"] = str(Path(tmp.name) / "pm.sqlite")
os.environ["PM_MEDIA"] = str(Path(tmp.name) / "export")
(Path(tmp.name) / "export/media/某人").mkdir(parents=True)
(Path(tmp.name) / "export/media/某人/p1.jpg").write_bytes(b"\xff\xd8" + bytes(range(256)) * 4)
(Path(tmp.name) / "secret.txt").write_text("outside")
import base64
import contextlib  # noqa: E402
from mocks import Mock  # noqa: E402
import server  # noqa: E402

os.environ["PM_TEST_KEY_B"] = "TEST-SECRET-B"
B = Mock("B", "openai")

passed = []


def check(name, cond):
    if not cond:
        raise AssertionError(name)
    passed.append(name)
    print("PASS", name)



log = io.StringIO()
with contextlib.redirect_stdout(log):
    server.init()
code = server.SETUP["code"]
httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{httpd.server_port}"


def client(extra_headers=None):
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(jar))

    def go(path, body=None, raw_name=None, headers=None, method=None, raw=None):
        h = {"X-PM": "1"}
        h.update(extra_headers or {})
        h.update(headers or {})
        data = raw
        if raw_name:
            h["X-Name"] = raw_name
            data = body
        elif body is not None:
            h["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        req = urllib.request.Request(URL + path, data=data, headers=h,
                                     method=method or ("POST" if data is not None else "GET"))
        try:
            with contextlib.redirect_stdout(log), opener.open(req) as r:
                raw_body = r.read()
                return r.status, (json.loads(raw_body) if "json" in r.headers.get("Content-Type", "") else raw_body), r.headers
        except urllib.error.HTTPError as e:
            raw_body = e.read()
            try:
                return e.code, json.loads(raw_body), e.headers
            except ValueError:
                return e.code, raw_body, e.headers
    return go


Q = urllib.parse.quote
people = [{"name": "小满", "password": "demo-pass-1"}, {"name": "阿禾", "password": "demo-pass-2"}]
ROOT = {"name": "root", "password": "root-pass-123"}
a, bb, rt, anon = client(), client(), client(), client()
a("/api/setup", {"code": code, "people": people, "root_password": ROOT["password"]})
a("/api/login", people[0]); bb("/api/login", people[1]); rt("/api/login", ROOT)
a("/api/import", (APP / "demo.json").read_bytes(), raw_name="demo.json")
bb("/api/note", {"body": "阿禾的秘密：生日礼物是一条围巾", "shared": False})
a("/api/note", {"body": "小满自己的备忘：围巾颜色选灰色", "shared": False})
with server.s.connect(server.DB) as db:
    b_note = db.execute("SELECT id FROM notes WHERE scope='b'").fetchone()[0]
    db.execute("INSERT INTO notes(scope,body,created,who,refs) VALUES('both','AI 记的：周末去植物园',0,'AI','[]')")
    ai_note = db.execute("SELECT id FROM notes WHERE who='AI'").fetchone()[0]
    server.s.post(db, "b", "user", "阿禾私下问的问题", images=["0" * 32 + ".png"])
img_dir = server.s.image_dir(server.DB); img_dir.mkdir(exist_ok=True)
(img_dir / ("0" * 32 + ".png")).write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 10)

# ---- SQL injection: odd input is only ever data ----
for payload in ("' OR 1=1 --", '" OR "1"="1', "%' UNION SELECT body FROM notes --", "围巾'); DROP TABLE notes; --"):
    st, r, _ = a("/api/notes?q=" + Q(payload))
    assert st == 200 and all(n["scope"] in ("both", "a") for n in r["notes"]), payload
    st, r, _ = a("/api/find?q=" + Q(payload))
    assert st in (200, 400), payload
    st, r, _ = rt("/api/admin/logs?q=" + Q(payload))
    assert st == 200, payload
with server.s.connect(server.DB) as db:
    still = db.execute("SELECT count(*) FROM notes").fetchone()[0]
check("SQL 注入的输入只被当作文字，表还在、别人的私人记忆没出来", still >= 3)
check("搜索记忆找不到对方的私人记忆", not any("生日礼物" in n["body"] for n in a("/api/notes?q=" + Q("围巾"))[1]["notes"]))
check("普通账户加 scope=all 也看不到对方的私人记忆",
      not any(n["scope"] == "b" for n in a("/api/notes?scope=all")[1]["notes"]))

# ---- other people's data and root-only actions ----
check("不能修改对方的私人记忆", a("/api/note", {"body": "改掉", "replaces": b_note})[0] == 400)
check("不能删除对方的私人记忆", a("/api/note", {"body": "", "replaces": b_note})[0] == 400)
check("普通账户不能修改或删除 AI 记忆", a("/api/note", {"body": "", "replaces": ai_note})[0] == 400)
check("看不到对方的问答", a("/api/posts?scope=b")[0] == 400 and "阿禾私下问" not in json.dumps(a("/api/home")[1], ensure_ascii=False))
check("打不开对方提问时附的图片", a("/api/ask-image?n=" + "0" * 32 + ".png")[0] == 404
      and bb("/api/ask-image?n=" + "0" * 32 + ".png")[0] == 200)
admin_posts = ["/api/admin/clear/qa-all", "/api/admin/clear/notes-all", "/api/admin/password", "/api/admin/models",
               "/api/admin/switch", "/api/admin/settings", "/api/admin/wx/person", "/api/admin/release", "/api/admin/logs/seen"]
check("普通账户调用 root 接口全部被拒", all(a(p, {"scope": "b", "account": "b", "password": "x" * 12})[0] == 400 for p in admin_posts)
      and all(a(p)[0] == 400 for p in ("/api/admin", "/api/admin/logs", "/api/admin/import-check", "/api/posts?scope=a")))
check("普通账户不能把密码重设到对方账号上", a("/api/admin/password", {"account": "b", "password": "hijack-pass-1"})[0] == 400
      and bb("/api/home")[0] == 200)
check("微信绑定只能操作自己的", a("/api/me/clawbot", {"action": "unbind", "owner": "b"})[0] == 400)
check("未登录什么数据都拿不到", all(anon(p)[0] == 401 for p in ("/api/home", "/api/notes", "/api/find?q=a", "/api/records?ids=1",
                                                            "/api/context?id=1", "/api/media?id=1", "/api/ask-image?n=x")))
with server.s.connect(server.DB) as db:
    group = server.b.notes_for(db, "围巾 生日礼物", "both")
    own = server.b.notes_for(db, "围巾 生日礼物", "b")
check("群聊只用共同记忆，任何人的私人记忆都不会进模型", not any("围巾" in n["text"] for n in group)
      and any("生日礼物" in n["text"] for n in own) and not any("灰色" in n["text"] for n in own))

# ---- paths ----
(Path(tmp.name) / "export" / "inside.jpg").write_bytes(b"\xff\xd8\xff" + b"0" * 10)
with server.s.connect(server.DB) as db:
    db.execute("INSERT OR REPLACE INTO media VALUES(1, '../secret.txt')")
    db.execute("INSERT OR REPLACE INTO media VALUES(2, '/etc/passwd')")
    db.execute("INSERT OR REPLACE INTO media VALUES(3, 'inside.jpg')")
check("媒体路径不能跳出导出文件夹", a("/api/media?id=1")[0] == 404 and a("/api/media?id=2")[0] == 404
      and a("/api/media?id=3")[0] == 200)
check("提问图片名不能带路径", all(bb("/api/ask-image?n=" + Q(n))[0] == 404 for n in ("../pm.sqlite", "..%2Fpm.sqlite", "/etc/passwd")))
check("从 NAS 导入只能选列表里的文件", all(rt("/api/import-nas", {"name": n})[0] == 400
                                    for n in ("../secret.txt", "/etc/passwd", "../pm.sqlite")))
check("网页文件只有固定的三个，拿不到程序和数据文件", all(anon(p)[0] != 200 and a(p)[0] != 200 and rt(p)[0] == 404 for p in ("/server.py", "/../app/server.py", "/%2e%2e/secret.txt")))

# ---- CSRF, cookies, request size ----
check("没有自定义头的提交被拒（防跨站提交）", a("/api/note", {"body": "x", "shared": True}, headers={"X-PM": ""})[0] == 403)
st, _, h = client()("/api/login", people[1])
cookie = h.get("Set-Cookie", "")
check("内网登录 Cookie 是 HttpOnly + SameSite=Strict", "HttpOnly" in cookie and "SameSite=Strict" in cookie and "Secure" not in cookie)
st, _, h = client({"CF-Connecting-IP": "198.51.100.7", "X-Forwarded-Proto": "https"})("/api/login", people[1])
check("外网（HTTPS 隧道）登录 Cookie 另加 Secure", "Secure" in h.get("Set-Cookie", ""))
check("负数长度被拒", a("/api/note", raw=b"{}", headers={"Content-Length": "-1", "Content-Type": "application/json"})[0] == 400)
check("普通请求超过 1 MB 被拒", a("/api/note", {"body": "x" * (1 << 20)})[0] == 400)
check("网页带安全响应头", all(k in anon("/")[2] for k in ("Content-Security-Policy", "X-Frame-Options", "X-Content-Type-Options")))

# ---- brute force ----
server.failures.clear()
guess = client({"CF-Connecting-IP": "203.0.113.5"})
codes = [guess("/api/login", {"name": "阿禾", "password": f"guess-{i}"})[0] for i in range(6)]
check("同一个地址猜错 5 次后被拦 10 分钟", codes[:5] == [403] * 5 and codes[5] == 429)
check("外网访问者各算各的，不会连累别人", client({"CF-Connecting-IP": "203.0.113.6"})("/api/login", people[1])[0] == 200)
server.failures.clear()
codes = [client({"CF-Connecting-IP": f"203.0.113.{20 + i}"})("/api/login", {"name": "阿禾", "password": "nope-nope"})[0]
         for i in range(11)]
check("换很多地址猜同一个账号，10 次后这个账号暂时锁定", codes[:10] == [403] * 10 and codes[10] == 429)
server.failures.clear()
print("TOTAL", len(passed))
