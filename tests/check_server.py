"""End-to-end check of the web service: setup, login, isolation, import, ask. Fictitious data, local only."""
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


a, bb, stranger = client(), client(), client()
check("首页可打开，未设置时提示设置", a("/")[0] == 200 and a("/api/me")[1]["setup"])
people = [{"name": "小满", "password": "demo-pass-1"}, {"name": "阿禾", "password": "demo-pass-2"}]
ROOT = {"name": "root", "password": "root-pass-123"}
check("设置码错误被拒绝", a("/api/setup", {"code": "WRONG", "people": people, "root_password": ROOT["password"]})[0] == 403)
check("没有自定义头的跨站提交被拒绝",
      a("/api/setup", {"code": code, "people": people, "root_password": ROOT["password"]}, header=False)[0] == 403)
check("root 密码太短被拒绝", a("/api/setup", {"code": code, "people": people, "root_password": "short"})[0] == 400)
check("首次设置成功（两人 + root）", a("/api/setup", {"code": code, "people": people,
                                                   "root_password": ROOT["password"]})[1] == {"ok": True})
check("设置只能做一次", a("/api/setup", {"code": code, "people": people, "root_password": "x" * 12})[0] == 403)
check("未登录不能读取数据", stranger("/api/home")[0] == 401 and stranger("/api/find?q=x")[0] == 401)
check("错误密码被拒绝", stranger("/api/login", {"name": "小满", "password": "nope"})[0] == 403)
check("两人分别登录", a("/api/login", people[0])[0] == 200 and bb("/api/login", people[1])[0] == 200)
me_a, me_b = a("/api/home")[1]["me"], bb("/api/home")[1]["me"]
check("两个人都是普通账户", not me_a["root"] and not me_b["root"])
rt = client()
check("root 可以登录", rt("/api/login", ROOT)[0] == 200 and rt("/api/home")[1]["me"]["root"])

st, r = a("/api/import", (APP / "demo.json").read_bytes(), raw_name="demo.json")
check("网页导入 6 条", st == 200 and r["added"] == 6)
check("重复导入提示已导入", bb("/api/import", (APP / "demo.json").read_bytes(), raw_name="demo.json")[1]["repeated"])
check("查原话（不调用模型）", "植物园南门" in bb("/api/find?q=植物园南门&exact=1")[1]["hits"][0]["text"])

a("/api/note", {"body": "【甲私密】阿禾喝乌龙别加糖", "shared": False})
bb("/api/note", {"body": "【乙私密】阿禾喝东西挑剔", "shared": False})
a("/api/note", {"body": "【共同】阿禾喝热桂花乌龙", "shared": True})
na = {n["body"] for n in a("/api/notes")[1]["notes"]}
nb = {n["body"] for n in bb("/api/notes")[1]["notes"]}
check("个人记忆互相隔离，共享记忆双方可见", "【乙私密】阿禾喝东西挑剔" not in na and "【甲私密】阿禾喝乌龙别加糖" not in nb
      and "【共同】阿禾喝热桂花乌龙" in na & nb)
priv_b = next(n for n in bb("/api/notes")[1]["notes"] if n["body"].startswith("【乙私密】"))
check("不能修改对方的个人记忆",
      a("/api/note", {"body": "改掉", "scope": "b", "replaces": priv_b["id"]})[0] == 400
      and a("/api/note", {"body": "改掉", "scope": "a", "replaces": priv_b["id"]})[0] == 400)

check("未配置服务时提问只列原话", "还没有配置模型服务" in a("/api/ask", {"q": "阿禾喝什么？"})[1]["answer"])
check("普通账户不能切换服务", a("/api/admin/switch", {"name": "B", "protocol": "openai", "base": B.url + "/v1",
                                                    "model": "m", "key_ref": "PM_TEST_KEY_B"})[0] == 400)
n0 = len(B.got)
check("root 切换服务", rt("/api/admin/switch", {"name": "B", "protocol": "openai", "base": B.url + "/v1",
                                            "model": "m", "key_ref": "PM_TEST_KEY_B"})[0] == 200)
st, ans = bb("/api/ask", {"q": "阿禾喝什么？"})
body = B.got[-1]["body"] if len(B.got) == n0 + 2 else ""   # search plan, then the answer
check("阿禾提问：带原话出处，请求里没有小满的私密记忆",
      st == 200 and ans["quotes"] and "乙私密" in body and "甲私密" not in body and "SECRET" not in body)
PNG = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + bytes(40)).decode()
n0 = len(B.got)
st, ans = bb("/api/ask", {"q": "", "images": [PNG]})
check("只发图片也能提问：检索规划和回答都带上图片", st == 200 and len(B.got) == n0 + 2 and B.images == [PNG]
      and "json" in B.got[-1]["body"])
check("不是图片的附件被拒绝", bb("/api/ask", {"q": "看看", "images": ["data:image/png;base64," + base64.b64encode(b"hello").decode()]})[0] == 400
      and bb("/api/ask", {"q": "看看", "images": [PNG] * 5})[0] == 400)
pic_name = next(p for p in bb("/api/home")[1]["posts"] if p.get("images"))["images"][0]
st, (data, hdr) = bb("/api/ask-image?n=" + pic_name)
check("提问的人能看到自己附的图，root 也能，对方和未登录不能",
      st == 200 and data[:4] == b"\x89PNG" and hdr["Content-Type"] == "image/png"
      and rt("/api/ask-image?n=" + pic_name)[0] == 200 and a("/api/ask-image?n=" + pic_name)[0] == 404
      and stranger("/api/ask-image?n=" + pic_name)[0] == 401 and bb("/api/ask-image?n=../x.png")[0] == 404)
rows = [{"_type": "header", "meta": {"name": "x", "platform": "wechat", "type": "private"}},
        {"_type": "member", "platformId": "demo-a", "accountName": "小满"},
        {"_type": "member", "platformId": "demo-b", "accountName": "阿禾"},
        {"_type": "message", "sender": "demo-b", "accountName": "阿禾", "timestamp": 1741439000, "type": 0,
         "content": "media/某人/p1.jpg", "platformMessageId": "pic1"}]
st, r = bb("/api/import", "\n".join(json.dumps(x, ensure_ascii=False) for x in rows).encode(), raw_name="x.jsonl")
hit = bb("/api/context?id=5")[1]["hits"]
pic = next(h for h in hit if h.get("media"))
check("带图片的消息在前后文里标为图片", st == 200 and pic["media"] == "image" and pic["text"] == "[图片]")
st, (data, hdr) = bb(f"/api/media?id={pic['id']}")
check("登录后能取到原图", st == 200 and data[:2] == b"\xff\xd8" and hdr["Content-Type"] == "image/jpeg")
st, (data, hdr) = bb(f"/api/media?id={pic['id']}", extra={"Range": "bytes=2-9"})
check("视频需要的分段读取可用", st == 206 and data == bytes(range(8)) and hdr["Content-Range"].startswith("bytes 2-9/"))
check("未登录取不到图片", stranger(f"/api/media?id={pic['id']}")[0] == 401)
with server.s.connect(server.DB) as c:
    c.execute("INSERT INTO media VALUES(999999, '../secret.txt')")
check("越出媒体目录的路径被拒绝", bb("/api/media?id=999999")[0] == 404)
check("改密码：原密码错误被拒绝", bb("/api/password", {"old": "wrong", "new": "new-pass-22"})[0] == 400)
check("改密码成功", bb("/api/password", {"old": people[1]["password"], "new": "new-pass-22"})[1] == {"ok": True})
other = client()
check("新密码可登录，旧密码不行", other("/api/login", {"name": "阿禾", "password": "new-pass-22"})[0] == 200
      and client()("/api/login", {"name": "阿禾", "password": people[1]["password"]})[0] == 403)
n1 = len(B.got)
st, r = rt("/api/admin/test", {})
check("测试连接只发测试文字", st == 200 and r["ok"] and len(B.got) == n1 + 1 and "测试连接" in B.got[-1]["body"]
      and "桂花" not in B.got[-1]["body"])
flag = Path(os.environ["PM_DB"]).parent / "reset-password"
server.failures.clear()  # all test clients share 127.0.0.1
check("没有 reset-password 文件时不能重设", stranger("/api/reset", {"password": "reset-root-99"})[0] == 403
      and not client()("/api/me")[1]["root_reset"])
flag.write_text("")
os.utime(flag, (0, 0))
check("过期的 reset-password 文件无效", client()("/api/reset", {"password": "reset-root-99"})[0] == 403
      and not client()("/api/me")[1]["root_reset"])
flag.write_text("")
server.failures.clear()
check("有 reset-password 文件时登录页显示重设 root", client()("/api/me")[1]["root_reset"] is True
      and a("/api/me")[1]["root_reset"] is False)
check("root 新密码至少 10 位", client()("/api/reset", {"password": "short-9"})[0] == 400 and flag.exists())
check("只重设 root，文件随后删除",
      client()("/api/reset", {"name": "小满", "password": "reset-root-99"})[1] == {"ok": True} and not flag.exists())
check("重设后 root 旧会话失效、新密码可登录，小满不受影响",
      rt("/api/home")[0] == 401 and rt("/api/login", {"name": "root", "password": "reset-root-99"})[0] == 200
      and a("/api/home")[0] == 200)
ROOT["password"] = "reset-root-99"
with server.s.connect(server.DB) as c:
    c.execute("INSERT INTO jobs(epoch,provider,status,created) VALUES(1,1,'running',0)")
with contextlib.redirect_stdout(log):
    server.init()
with server.s.connect(server.DB) as c:
    check("重启后中断的整理任务会重试", c.execute("SELECT count(*) FROM jobs WHERE status='running'").fetchone()[0] == 0)
# Round two: chat search with categories and dates, dated memories, overlapping imports, root tools.
server.failures.clear()
hits = bb("/api/find?q=植物园")[1]["hits"]
check("查原话：多个结果按时间倒序，每条带分类", len(hits) == 3 and hits[0]["id"] > hits[-1]["id"]
      and all(h["cat"] == "text" for h in hits))
check("查原话：词必须出现在正文里，不按说话人名字匹配", bb("/api/find?q=阿禾")[1]["hits"] == [])
check("查原话：单个汉字也能查", len(bb("/api/find?q=糖")[1]["hits"]) == 1)
check("按日期查当天", [h["text"][:4] for h in bb("/api/find?from=2025-03-08&to=2025-03-08&order=earliest")[1]["hits"]]
      == ["明天海边", "好，植物", "我要热桂", "记下了，", "[图片]"])
check("按说话人和分类筛选", len(bb("/api/find?speaker=阿禾&cat=media")[1]["hits"]) == 1
      and bb("/api/find?cat=media")[1]["hits"][0]["media"] == "image")
check("日历显示有聊天的日子", bb("/api/calendar?month=2025-03")[1]["days"] == {"2025-03-07": 2, "2025-03-08": 5})
ctx = bb("/api/context?id=3&before=1&after=1")[1]
check("前后文按条数取，标出最早处", [h["id"] for h in ctx["hits"]] == [2, 3, 4] and not ctx["top"])
with server.s.connect(server.DB) as c:
    server.s.note(c, "both", "AI", "两人约在植物园南门", [3, 4])
n = next(x for x in a("/api/notes?q=南门")[1]["notes"] if x["by"] == "AI")
check("记忆显示事件日期，依据带日期", n["when"] == "2025-03-08" and n["refs"] == [{"id": 3, "date": "2025-03-08"},
                                                                         {"id": 4, "date": "2025-03-08"}])
check("记忆可按 AI / 手动筛选并分页", a("/api/notes?who=manual")[1]["total"] == 2 and a("/api/notes?who=ai")[1]["total"] == 1)
check("root 可看所有人的记忆", rt("/api/notes?scope=all")[1]["total"] == 4 and a("/api/notes?scope=all")[1]["total"] == 3)
rows2 = rows[:3] + [{"_type": "message", "sender": "demo-a", "accountName": "小满", "timestamp": 1741439100 + i,
                     "type": t, "content": c, "platformMessageId": f"n{i}"}
                    for i, (t, c) in enumerate([(0, "新的一句"), (7, "[链接] 一篇文章 https://example.com/a"),
                                                (4, "media/某人/说明.pdf")])]
rows2.append(rows[3])
data2 = "\n".join(json.dumps(x, ensure_ascii=False) for x in rows2).encode()
st, r = bb("/api/import", data2, raw_name="again.jsonl")
check("再次导入：新的和重复的分开统计，并给出日期", st == 200 and r["added"] == 3 and r["duplicates"] == 1
      and r["new_first"] == "2025-03-08" and r["dup_first"] == "2025-03-08" and r["pending"] >= 3)
check("链接和文件进入对应分类", len(bb("/api/find?cat=link")[1]["hits"]) == 1
      and bb("/api/find?cat=file")[1]["hits"][0]["fname"] == "说明.pdf")
(Path(os.environ["PM_MEDIA"]) / "nas.jsonl").write_bytes(data2)
(Path(os.environ["PM_MEDIA"]) / "export-manifest.json").write_text("{}")
(Path(os.environ["PM_MEDIA"]) / "已导入").mkdir(exist_ok=True)
(Path(os.environ["PM_MEDIA"]) / "已导入" / "old.jsonl").write_bytes(data2)
(Path(os.environ["PM_MEDIA"]) / "fresh.jsonl").write_bytes(data2 + b"\n")
files = bb("/api/nas-files")[1]["files"]
check("列出 NAS 导出文件夹里的聊天文件：清单文件和子文件夹不列，导入过的标出来并排在后面",
      [(f["name"], bool(f["imported"])) for f in files] == [("fresh.jsonl", False), ("nas.jsonl", True)]
      and files[1]["imported"]["added"] == 3)
st, r = bb("/api/import-nas", {"name": "nas.jsonl"})
check("从 NAS 文件夹导入同一内容：0 新增", st == 200 and r["added"] == 0 and r["duplicates"] == 4)
check("不能从 NAS 文件夹读取列表外的文件", bb("/api/import-nas", {"name": "../secret.txt"})[0] == 400)
check("设置自己在聊天里是谁", bb("/api/me/speaker", {"speaker": "阿禾"})[1] == {"ok": True}
      and bb("/api/home")[1]["my_speaker"] == "阿禾" and bb("/api/me/speaker", {"speaker": "路人"})[0] == 400)
n0 = len(B.got)


def ask_identity(client):
    return client("/api/ask", {"q": "PairMemory，你知道我是谁吗？", "scope": "b", "speaker": "阿禾"})[1]["answer"]


check("聊天气泡的默认位置不能当成已绑定身份", "尚未绑定" in ask_identity(a))
rt("/api/me/speaker", {"account": "a", "speaker": "阿禾"})
check("两人选择同一个昵称时提示冲突", all("同一个微信昵称" in ask_identity(c) for c in (a, bb)))
rt("/api/me/speaker", {"account": "a", "speaker": "小满"})
check("按登录账号回答，忽略请求体中指定的身份", ask_identity(a).startswith("你是小满，微信昵称是「小满」")
      and ask_identity(bb).startswith("你是阿禾，微信昵称是「阿禾」"))
check("管理员不冒充任何一方，单独询问身份无需外发", "普通账号" in ask_identity(rt) and len(B.got) == n0)
check("root 能看每个人的问答", any(p["body"] == "阿禾喝什么？" for p in rt("/api/posts?scope=b")[1]["posts"])
      and a("/api/posts?scope=b")[0] == 400)
server.b.PRESETS["test"] = dict(name="测试服务", protocol="openai", base=B.url + "/v1", key_ref="PM_TEST_KEY_B")
st, r = rt("/api/admin/models", {"preset": "test", "ask_model": "gemini-4-neon", "digest_model": "gemini-4-hydrogen"})
info = rt("/api/admin")[1]
check("root 从预设里选两个模型（同一家服务，不算切换）", st == 200 and not r["switched"] and info["current"] == dict(
    preset="test", name="B", ask_model="gemini-4-neon", digest_model="gemini-4-hydrogen"))
check("普通账户不能改模型", a("/api/admin/models", {"preset": "test", "ask_model": "x"})[0] == 400)
check("root 页面有按模型的用量和型号列表", "models" in info["usage"] and len(info["catalog"]) >= 5
      and info["settings"]["digest_mode"] == "manual")
st, r = rt("/api/admin/release", {})
check("更新记忆按钮可用", st == 200 and "released" in r)
check("root 可重设别人的密码", rt("/api/admin/password", {"account": "a", "password": "root-set-77"})[1] == {"ok": True}
      and client()("/api/login", {"name": "小满", "password": "root-set-77"})[0] == 200)
a("/api/login", {"name": "小满", "password": "root-set-77"})
posts_a = [p["body"] for p in a("/api/home")[1]["posts"]]
check("问答记录各自可见", "阿禾喝什么？" in posts_a and len([p for p in posts_a if p == "阿禾喝什么？"]) == 1)
check("普通账户看不到外发明细和 root 页面", "sent" not in bb("/api/home")[1]["status"] and bb("/api/admin")[0] == 400
      and "sent" in rt("/api/admin")[1]["status"])
a("/api/logout", {})
check("退出后会话失效", a("/api/home")[0] == 401 and bb("/api/home")[0] == 200)
for _ in range(5):
    stranger("/api/login", {"name": "小满", "password": "wrong"})
check("多次错误后暂时锁定", stranger("/api/login", people[0])[0] == 429)
check("日志不含密码或问题", "demo-pass" not in log.getvalue() and "阿禾喝什么" not in log.getvalue())
# An existing installation from before root: a one-time root code appears in the log; the admin becomes normal.
server.failures.clear()
server.DB = Path(tmp.name) / "old.sqlite"
server.b.init(server.DB)
with server.s.connect(server.DB) as c:
    c.executescript(server.ACCOUNTS)
    c.execute("INSERT INTO accounts VALUES('a','甲',?,1)", (server.hash_pw("old-pass-1"),))
    c.execute("INSERT INTO accounts VALUES('b','乙',?,0)", (server.hash_pw("old-pass-2"),))
server.SETUP.update(code="", root="")
log2 = io.StringIO()
with contextlib.redirect_stdout(log2):
    server.init()
rc = server.SETUP["root"]
old = client()
check("旧安装启动时在日志里给出 root 设置码", rc and rc in log2.getvalue() and old("/api/me")[1]["root_setup"])
check("root 设置码错误被拒绝", old("/api/root-setup", {"code": "WRONG", "password": "root-pass-999"})[0] == 403)
check("创建 root", old("/api/root-setup", {"code": rc, "password": "root-pass-999"})[1] == {"ok": True}
      and old("/api/root-setup", {"code": rc, "password": "root-pass-999"})[0] == 403)
with server.s.connect(server.DB) as c:
    check("原管理员降为普通账户", c.execute("SELECT id FROM accounts WHERE admin=1").fetchall() == [("root",)]
          or [tuple(x) for x in c.execute("SELECT id FROM accounts WHERE admin=1")] == [("root",)])
check("root 用新密码登录", old("/api/login", {"name": "root", "password": "root-pass-999"})[0] == 200
      and old("/api/admin")[0] == 200)
httpd.shutdown()
print("TOTAL", len(passed))
