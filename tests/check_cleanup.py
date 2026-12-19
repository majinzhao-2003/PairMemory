"""Root clean-up: delete Q&A and memories of any account. Fictitious data, local only."""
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


def client():
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(jar))

    def go(path, body=None, raw_name=None, header=True, extra=None):
        headers = {"X-PM": "1"} if header else {}
        headers.update(extra or {})
        data = None
        if raw_name:
            headers["X-Name"] = raw_name
            data = body
        elif body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        req = urllib.request.Request(URL + urllib.parse.quote(path, safe="/?=&"), data=data, headers=headers, method="POST" if data is not None else "GET")
        try:
            with contextlib.redirect_stdout(log), opener.open(req) as r:
                return r.status, json.loads(r.read()) if "json" in r.headers["Content-Type"] else (r.read(), dict(r.headers))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
    return go


a, bb, rt = client(), client(), client()
people = [{"name": "小满", "password": "demo-pass-1"}, {"name": "阿禾", "password": "demo-pass-2"}]
ROOT = {"name": "root", "password": "root-pass-123"}
a("/api/setup", {"code": code, "people": people, "root_password": ROOT["password"]})
a("/api/login", people[0]); bb("/api/login", people[1]); rt("/api/login", ROOT)
a("/api/import", (APP / "demo.json").read_bytes(), raw_name="demo.json")
server.b.switch(server.DB, "B", "openai", B.url + "/v1", "m", "PM_TEST_KEY_B", "root")
PNG = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + bytes(64)).decode()
a("/api/ask", {"q": "阿禾喝什么？", "images": [PNG]})
a("/api/ask", {"q": "周日去哪里？"})
bb("/api/ask", {"q": "周日几点见？"})
for who, body, shared in [(a, "【甲私密】一", False), (a, "【甲私密】二", False), (bb, "【乙私密】一", False),
                          (a, "【共同手写】", True)]:
    who("/api/note", {"body": body, "shared": shared})
with server.s.connect(server.DB) as c:
    server.s.note(c, "both", "AI", "【共同AI】一", [1])
    server.s.note(c, "both", "AI", "【共同AI】二", [2])
pics = list(server.s.image_dir(server.DB).glob("*.png"))

check("普通账号不能用清除功能", a("/api/admin/clear/qa-all", {"scope": "b"})[0] == 400
      and bb("/api/admin/clear/note", {"id": 1})[0] == 400)
A = rt("/api/admin")[1]
check("管理页给出每个人的问答数和记忆数", A["clear"]["posts"] == {"a": 2, "b": 1}
      and A["clear"]["notes"]["a"] == {"ai": 0, "manual": 2} and A["clear"]["notes"]["both"] == {"ai": 2, "manual": 1})

notes = {n["body"]: n for n in rt("/api/notes?scope=all")[1]["notes"]}
ai = notes["【共同AI】一"]
shared_by_a = notes["【共同手写】"]
check("普通账号不能改、不能删 AI 记忆", a("/api/note", {"body": "改掉", "replaces": ai["id"]})[0] == 400
      and bb("/api/note", {"body": "", "replaces": ai["id"]})[0] == 400)
check("对方不能改、不能删我手写的共同记忆", bb("/api/note", {"body": "改掉", "replaces": shared_by_a["id"]})[0] == 400
      and bb("/api/note", {"body": "", "replaces": shared_by_a["id"]})[0] == 400)
check("root 也不能改别人手写的记忆", rt("/api/note", {"body": "改掉", "replaces": shared_by_a["id"]})[0] == 400)
st, _ = a("/api/note", {"body": "【共同手写】改过", "replaces": shared_by_a["id"]})
check("写的人自己可以改自己的记忆", st == 200 and "【共同手写】改过" in {n["body"] for n in bb("/api/notes")[1]["notes"]})
st, _ = rt("/api/note", {"body": "【共同AI】二（root 改过）", "replaces": notes["【共同AI】二"]["id"]})
check("root 可以改 AI 记忆", st == 200 and "【共同AI】二（root 改过）" in {n["body"] for n in a("/api/notes")[1]["notes"]})
with server.s.connect(server.DB) as c:
    server.s.note(c, "both", "AI", "【共同AI】二", [2])   # keep the later counts as before

posts = rt("/api/posts?scope=a")[1]["posts"]
first_q = next(p for p in posts if p["role"] == "user")
st, r = rt("/api/admin/clear/qa", {"scope": "a", "id": first_q["id"]})
left = rt("/api/posts?scope=a")[1]["posts"]
check("root 删除一条问答：提问和它的回答一起删", st == 200 and r["count"] == 2 and len(left) == len(posts) - 2
      and first_q["id"] not in [p["id"] for p in left])
check("删问答时连同提问附的图片一起删", pics and not any(p.exists() for p in pics))
check("删除别人账号下不存在的编号会报错", rt("/api/admin/clear/qa", {"scope": "b", "id": left[0]["id"]})[0] == 400)

st, r = rt("/api/admin/clear/qa-all", {"scope": "b"})
check("root 清空某人的全部问答，不影响另一个人", st == 200 and rt("/api/posts?scope=b")[1]["posts"] == []
      and len(rt("/api/posts?scope=a")[1]["posts"]) == 2)

priv = next(n for n in a("/api/notes")[1]["notes"] if n["body"] == "【甲私密】一")
a("/api/note", {"body": "【甲私密】一（改过）", "scope": "a", "replaces": priv["id"]})
cur = next(n for n in a("/api/notes")[1]["notes"] if n["body"] == "【甲私密】一（改过）")
st, r = rt("/api/admin/clear/note", {"id": cur["id"]})
with server.s.connect(server.DB) as c:
    gone = not c.execute("SELECT 1 FROM notes WHERE body LIKE '【甲私密】一%'").fetchone()
check("root 删除别人的私人记忆：连旧版本一起彻底删掉", st == 200 and r["count"] == 2 and gone)

st, r = rt("/api/admin/clear/notes-all", {"scope": "both", "who": "ai"})
bodies = {n["body"] for n in a("/api/notes")[1]["notes"]}
check("只清空共同记忆里 AI 记的，手写的保留", r["count"] == 3 and "【共同手写】改过" in bodies and "【共同AI】一" not in bodies)
st, r = rt("/api/admin/clear/notes-all", {"scope": "b"})
check("清空某人的私人记忆，不动另一个人的", r["count"] == 1 and not any(n["body"].startswith("【乙私密】") for n in bb("/api/notes")[1]["notes"])
      and "【甲私密】二" in {n["body"] for n in a("/api/notes")[1]["notes"]})
check("不能清空 root 或不存在的空间", rt("/api/admin/clear/notes-all", {"scope": "root"})[0] == 400
      and rt("/api/admin/clear/qa-all", {"scope": "both"})[0] == 400)
with server.s.connect(server.DB) as c:
    check("聊天原文不受影响", c.execute("SELECT count(*) FROM records").fetchone()[0] == 6)
httpd.shutdown()
B.server.shutdown()
print("TOTAL", len(passed))
