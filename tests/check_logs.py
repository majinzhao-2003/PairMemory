"""Root logs (sign-ins, actions, questions, system) and memory page jumps. Fictitious data, local only."""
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

    def go(path, body=None, raw_name=None):
        headers = {"X-PM": "1", "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0) Safari/604.1"}
        headers.update(extra_headers or {})
        data = None
        if raw_name:
            headers["X-Name"] = raw_name
            data = body
        elif body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        req = urllib.request.Request(URL + urllib.parse.quote(path, safe="/?=&"), data=data, headers=headers,
                                     method="POST" if data is not None else "GET")
        try:
            with contextlib.redirect_stdout(log), opener.open(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
    return go


people = [{"name": "小满", "password": "demo-pass-1"}, {"name": "阿禾", "password": "demo-pass-2"}]
ROOT = {"name": "root", "password": "root-pass-123"}
a, rt = client(), client()
outside = client({"CF-Connecting-IP": "203.0.113.9"})
a("/api/setup", {"code": code, "people": people, "root_password": ROOT["password"]})
outside("/api/login", {"name": "小满", "password": "wrong-pass"})
outside("/api/login", {"name": "没这人", "password": "wrong-pass"})
server.failures.clear()
check("登录成功", a("/api/login", people[0])[0] == 200 and rt("/api/login", ROOT)[0] == 200)
check("普通账户看不到日志", a("/api/admin/logs")[0] == 400)
L = lambda **q: rt("/api/admin/logs?" + urllib.parse.urlencode(q))[1]
ev = L(kind="login")["events"]
check("登录失败记下原因、外网和真实 IP",
      any(e["ok"] == 0 and e["who"] == "小满" and "密码不对" in e["detail"] and e["via"] == "外网" and e["ip"] == "203.0.113.9"
          for e in ev) and any(e["ok"] == 0 and "没有这个名字" in e["detail"] for e in ev))
check("登录成功记下内网和设备", any(e["ok"] == 1 and e["who"] == "root" and e["via"] == "内网" and "iPhone" in e["detail"] for e in ev))
check("不记录密码", not any("wrong-pass" in json.dumps(e, ensure_ascii=False) for e in ev))

a("/api/import", (APP / "demo.json").read_bytes(), raw_name="demo.json")
a("/api/note", {"body": "阿禾不吃香菜，点菜时说一声", "shared": True})
nid = rt("/api/notes?scope=all")[1]["notes"][0]["id"]
a("/api/note", {"body": "", "replaces": nid})
a("/api/password", {"old": "demo-pass-1", "new": "demo-pass-9"})
a("/api/ask", {"q": "阿禾喜欢喝什么？"})
rt("/api/admin/clear/qa-all", {"scope": "a"})
ops = L(kind="op")["events"]
acts = [e["action"] for e in ops]
check("导入、新增/删除记忆、改密码、清空问答都有记录",
      {"导入聊天记录", "新增记忆", "删除记忆", "修改自己的密码", "清空问答"} <= set(acts))
check("导入记下文件名和数量", any(e["action"] == "导入聊天记录" and "demo.json" in e["detail"] and "新增 6" in e["detail"] for e in ops))
check("清空问答记下对象", any(e["action"] == "清空问答" and e["who"] == "root" and "小满" in e["detail"] for e in ops))
asks = L(kind="ask")["events"]
check("网页提问记下人和字数", any(e["who"] == "小满" and e["detail"].startswith("网页 · 8 字") for e in asks))
everything = json.dumps(L(size=200), ensure_ascii=False)
check("日志里没有聊天、记忆或问题原文", not any(t in everything for t in ("桂花", "植物园", "香菜", "喜欢喝")))
check("只看失败", all(e["ok"] == 0 for e in L(failed=1)["events"]) and L(failed=1)["events"])
check("按人搜索", L(q="root")["events"] and all("root" in json.dumps(e, ensure_ascii=False) for e in L(q="root")["events"]))

for _ in range(3):
    server.s.log(server.DB, "system", "企业微信出错", detail="连接企业微信失败：TimeoutError", ok=False)
sysev = [e for e in L(kind="system")["events"] if e["action"] == "企业微信出错"]
check("重复的系统错误合并计数", len(sysev) == 1 and sysev[0]["times"] == 3)
for i in range(60):
    server.s.log(server.DB, "op", f"测试 {i}", "root")
p1 = L(kind="op")
p2 = L(kind="op", before=p1["events"][-1]["id"])
check("日志分页", p1["more"] and len(p1["events"]) == 50 and p2["events"] and p2["events"][0]["id"] < p1["events"][-1]["id"])

check("未看过的登录失败有红色计数", L()["unread"].get("login") == 2)
check("普通账户不能标记已看", a("/api/admin/logs/seen", {"kind": "login"})[0] == 400)
rt("/api/admin/logs/seen", {"kind": "login"})
check("看过登录日志后计数清零，其他类不受影响", "login" not in L()["unread"] and L()["unread"].get("system"))
outside("/api/login", {"name": "阿禾", "password": "wrong-again"})
server.failures.clear()
check("之后的新失败重新计数", L()["unread"].get("login") == 1)
rt("/api/admin/logs/seen", {})
check("全部标为已看", L()["unread"] == {})

# memory page numbers and date jump
with server.s.connect(server.DB) as db:
    base = 1735660800   # 2025-01-01 00:00 +08:00
    for i in range(70):
        db.execute("INSERT INTO notes(scope,body,created,who,refs,first,last) VALUES('both',?,?,?,?,?,?)",
                   (f"测试记忆 {i}", base + i * 86400, "AI", "[]", base + i * 86400, base + i * 86400))
d = a("/api/notes?page=3")[1]
check("记忆第 3 页", d["page"] == 3 and len(d["notes"]) == 10 and d["total"] == 70)
d = a("/api/notes?date=2025-01-10")[1]   # newest first: day 9 has 60 newer notes before it -> page 3
check("按日期跳到正确的页（新→旧）", d["page"] == 3 and any(n["body"] == "测试记忆 9" for n in d["notes"]))
d = a("/api/notes?date=2025-01-10&order=event_asc")[1]
check("按日期跳到正确的页（旧→新）", d["page"] == 1 and any(n["body"] == "测试记忆 9" for n in d["notes"]))
d = a("/api/notes?date=2030-01-01&order=event_asc")[1]
check("日期超出范围落到最后一页", d["page"] == 3)
check("日期格式不对", a("/api/notes?date=abc")[0] == 400)
print("TOTAL", len(passed))
