"""WeCom (企业微信) smart bot through a fake long-connection server: subscribe, heartbeat, who may ask,
group vs 1:1 memory, #id, pictures (AES-encrypted like WeCom), welcome, kicked/reconnect.

Fictitious data only; everything runs on 127.0.0.1.
"""
import base64
import contextlib
import hashlib
import http.server
import io
import json
import os
import socket
import socketserver
import struct
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
sys.path.insert(0, str(Path(__file__).resolve().parent))
tmp = tempfile.TemporaryDirectory()
os.environ["PM_DB"] = str(Path(tmp.name) / "pm.sqlite")
os.environ["PM_MEDIA"] = str(Path(tmp.name) / "export")
os.environ["PM_PUBLIC_URL"] = "https://memory.example.org/"
from mocks import Mock  # noqa: E402

passed = []


def check(name, cond):
    if not cond:
        raise AssertionError(name)
    passed.append(name)
    print("PASS", name)


BOT_ID, SECRET = "aibk-test-1", "TEST-SECRET-WECOM"
PNG = b"\x89PNG\r\n\x1a\n" + bytes(300)


class WeCom:
    """Fake wss://openws.work.weixin.qq.com: one client at a time, records what PairMemory sends."""
    conn = None
    frames = []          # every frame PairMemory sent
    subs = []
    lock = threading.Lock()
    reject_ack = False

    @classmethod
    def send(cls, obj):
        data = json.dumps(obj, ensure_ascii=False).encode()
        n = len(data)
        head = bytes([0x81]) + (bytes([n]) if n < 126 else bytes([126]) + struct.pack(">H", n) if n < 65536
                                else bytes([127]) + struct.pack(">Q", n))
        with cls.lock:
            cls.conn.sendall(head + data)

    class H(socketserver.BaseRequestHandler):
        def handle(self):
            sock = self.request
            buf = b""
            while b"\r\n\r\n" not in buf:
                buf += sock.recv(4096)
            head, buf = buf.split(b"\r\n\r\n", 1)
            key = [ln.split(b":", 1)[1].strip() for ln in head.split(b"\r\n") if ln.lower().startswith(b"sec-websocket-key")][0]
            acc = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
            sock.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                         b"Sec-WebSocket-Accept: " + acc + b"\r\n\r\n")
            WeCom.conn = sock
            while True:
                while True:
                    if len(buf) >= 2:
                        n, i = buf[1] & 0x7F, 2
                        if n == 126 and len(buf) >= 4:
                            n, i = struct.unpack(">H", buf[2:4])[0], 4
                        elif n == 127 and len(buf) >= 10:
                            n, i = struct.unpack(">Q", buf[2:10])[0], 10
                        if n < 126 or i > 2:
                            if len(buf) >= i + 4 + n:
                                break
                    chunk = sock.recv(65536)
                    if not chunk:
                        return
                    buf += chunk
                op, mask = buf[0] & 0x0F, buf[i:i + 4]
                data = bytes(c ^ mask[j % 4] for j, c in enumerate(buf[i + 4:i + 4 + n]))
                buf = buf[i + 4 + n:]
                if op == 8:
                    return
                if op != 1:
                    continue
                f = json.loads(data)
                WeCom.frames.append(f)
                rid = f["headers"]["req_id"]
                if f["cmd"] == "aibot_subscribe":
                    WeCom.subs.append(f["body"])
                    good = f["body"] == {"bot_id": BOT_ID, "secret": SECRET}
                    WeCom.send({"headers": {"req_id": rid}, "errcode": 0 if good else 40058,
                                "errmsg": "ok" if good else "invalid secret"})
                elif f["cmd"] == "ping":
                    WeCom.send({"headers": {"req_id": rid}, "errcode": 0, "errmsg": "ok"})
                else:
                    WeCom.send({"headers": {"req_id": rid}, "errcode": 0, "errmsg": "ok"})


class Srv(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


ws_srv = Srv(("127.0.0.1", 0), WeCom.H)
threading.Thread(target=ws_srv.serve_forever, daemon=True).start()

AESKEY = base64.b64encode(bytes(range(7, 39))).decode()   # WeCom's aeskey is base64 of 32 bytes


class Media(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        import wechat
        key = base64.b64decode(AESKEY)
        pad = 32 - len(PNG) % 32
        blob = wechat.aes_cbc_encrypt(key, key[:16], PNG + bytes([pad]) * pad)
        self.send_response(200)
        self.send_header("Content-Length", str(len(blob)))
        self.end_headers()
        self.wfile.write(blob)


media = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Media)
threading.Thread(target=media.serve_forever, daemon=True).start()
IMG_URL = f"http://127.0.0.1:{media.server_port}/pic?x=1"

os.environ["PM_WECOM_URL"] = f"ws://127.0.0.1:{ws_srv.server_address[1]}"
os.environ["PM_WECOM_BOT_ID"] = BOT_ID
os.environ["PM_WECOM_SECRET"] = SECRET
os.environ["PM_TEST_KEY_B"] = "TEST-SECRET-B"

import brain as b  # noqa: E402
import server  # noqa: E402
import store as s  # noqa: E402
import wechat as wx  # noqa: E402

key = bytes(range(32))
check("纯 Python AES-256 和标准测试向量一致（加密、解密）",
      wx.aes_cbc_encrypt(key, bytes(16), bytes.fromhex("00112233445566778899aabbccddeeff")).hex()
      == "8ea2b7ca516745bfeafc49904b496089"
      and wx.aes_cbc_decrypt(key, bytes(16), bytes.fromhex("8ea2b7ca516745bfeafc49904b496089")).hex()
      == "00112233445566778899aabbccddeeff")

check("图片只从公网地址下载，不碰内网和本机",
      not wx.public_host("127.0.0.1") and not wx.public_host("192.0.2.10") and not wx.public_host("localhost"))
try:
    wx.download("http://127.0.0.1:1/x.jpg", "")
    check("下载内网图片被拒绝", False)
except wx.s.Problem as e:
    check("下载内网图片被拒绝", "地址不对" in str(e))
wx.public_host = lambda host: True   # the fake WeCom below runs on this machine
wx.HEARTBEAT = 1
B = Mock("B", "openai")
log = io.StringIO()
with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
    server.init()
DB = server.DB
with s.connect(DB) as db:
    for aid, name in [("a", "林一"), ("b", "夏二"), ("root", "root")]:
        db.execute("INSERT INTO accounts VALUES(?,?,?,?)", (aid, name, server.hash_pw("pass-word-1"), int(aid == "root")))
s.ingest(DB, (APP / "demo.json").read_bytes(), "json")
with s.connect(DB) as db:
    s.note(db, "both", "a", "【共同手动】阿禾喜欢热桂花乌龙")
    s.note(db, "a", "a", "【甲私密】阿禾喝乌龙别加糖")
b.switch(DB, "B", "openai", B.url + "/v1", "m", "PM_TEST_KEY_B", "root")
httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{httpd.server_port}"


def wait(cond, timeout=8):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


wx.start(DB)
check("配置了 Bot ID 和 Secret 后自动建立长连接并订阅", wait(lambda: wx.bot.state == "online")
      and WeCom.subs == [{"bot_id": BOT_ID, "secret": SECRET}])
check("每隔一段时间发心跳", wait(lambda: any(f["cmd"] == "ping" for f in WeCom.frames), 4))

ids = iter(range(1000, 9999))


def push(body, cmd="aibot_msg_callback"):
    rid = f"cb_{next(ids)}"
    body.setdefault("msgid", f"m{next(ids)}")
    WeCom.send({"cmd": cmd, "headers": {"req_id": rid}, "body": body})
    return rid


def replies(rid, n=1, timeout=8):
    """The frames PairMemory sent back for one callback, once the last stream frame is finished."""
    def got():
        fs = [f for f in WeCom.frames if f["headers"]["req_id"] == rid]
        return fs if len(fs) >= n and (fs[-1]["body"].get("stream") or {}).get("finish", True) else None
    wait(got, timeout)
    time.sleep(0.15)
    return [f for f in WeCom.frames if f["headers"]["req_id"] == rid]


def text_of(fs):
    return fs[-1]["body"]["stream"]["content"] if fs and fs[-1]["body"].get("stream") else ""


def group(text, sender="xiaoman", chat="wrkSFfCgAA1"):
    return {"aibotid": BOT_ID, "chatid": chat, "chattype": "group", "from": {"userid": sender},
            "msgtype": "text", "text": {"content": text}}


def single(sender="xiaoman", **kw):
    body = {"aibotid": BOT_ID, "chattype": "single", "from": {"userid": sender}}
    body.update(kw)
    return body


fs = replies(push(group("@PairMemory 阿禾喝什么？")))
info = wx.admin_info(DB)
check("没对应账号的人提问：提示去管理页开通，并出现在管理页待对应", "还没开通" in text_of(fs) and "xiaoman" in text_of(fs)
      and [(p["wxid"], p["account"]) for p in info["people"]] == [("xiaoman", None)]
      and [c["id"] for c in info["chats"]] == ["wrkSFfCgAA1"] and not info["chats"][0]["allowed"])

login = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor())
req = urllib.request.Request(URL + "/api/login", data=json.dumps({"name": "root", "password": "pass-word-1"}).encode(),
                             headers={"Content-Type": "application/json", "X-PM": "1"})
with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
    login.open(req).read()


def admin(path, body=None):
    r = urllib.request.Request(URL + path, data=None if body is None else json.dumps(body).encode(),
                               headers={"Content-Type": "application/json", "X-PM": "1"})
    try:
        with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log), login.open(r) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


st, A = admin("/api/admin")
check("管理页能看到连接状态，看不到 Secret", st == 200 and A["wx"]["state"] == "online" and A["wx"]["bot_id"] == BOT_ID
      and SECRET not in json.dumps(A, ensure_ascii=False))

admin("/api/admin/wx/person", {"wxid": "xiaoman", "account": "a"})
admin("/api/me/speaker", {"account": "a", "speaker": "小满"})
admin("/api/me/speaker", {"account": "b", "speaker": "阿禾"})
check("root 不能把人对应到 root 或不存在的账号", admin("/api/admin/wx/person", {"wxid": "xiaoman", "account": "root"})[0] == 400
      and admin("/api/admin/wx/person", {"wxid": "xiaoman", "account": "zz"})[0] == 400)
m0 = len(B.got)
fs = replies(push(group("@PairMemory 阿禾喝什么？")))
check("群还没被允许时不调用模型，只提示去开通", "这个群还没开通" in text_of(fs) and len(B.got) == m0)
admin("/api/admin/wx/chat", {"id": "wrkSFfCgAA1", "allowed": True, "name": "我们俩"})

m0 = len(B.got)
fs = replies(push(group("@PairMemory 阿禾喝什么？")), 2)
q = B.got[-1]["body"] if len(B.got) == m0 + 2 else ""
check("允许的群里 @机器人 提问：先回「正在翻」，再用同一条流式消息给出回答",
      len(fs) == 2 and fs[0]["cmd"] == "aibot_respond_msg" and fs[0]["body"]["stream"]["finish"] is False
      and "正在翻" in fs[0]["body"]["stream"]["content"] and fs[1]["body"]["stream"]["finish"] is True
      and fs[0]["body"]["stream"]["id"] == fs[1]["body"]["stream"]["id"] and "见引用" in text_of(fs))
check("群里只用共同记忆，不带提问人的私人记忆，问题里去掉了 @机器人",
      "【共同手动】" in q and "【甲私密】" not in q and "@PairMemory" not in q and "阿禾喝什么" in q)

body = group("@PairMemory 阿禾喝什么？")
body["msgid"] = "dup-1"
m0 = len(B.got)
r1 = push(dict(body))
r2 = push(dict(body))
# Workers race to claim the same msgid. Either callback can be the one to reply.
def duplicate_frames():
    return [f for f in WeCom.frames if f["headers"]["req_id"] in (r1, r2)]


wait(lambda: len(duplicate_frames()) >= 2)
time.sleep(0.5)
dups = duplicate_frames()
check("同一条消息推送两次只回答一次", len(B.got) == m0 + 2 and len(dups) == 2
      and len({f["headers"]["req_id"] for f in dups}) == 1
      and [f["body"]["stream"]["finish"] for f in dups] == [False, True] and "见引用" in text_of(dups))

m0 = len(B.got)
fs = replies(push(single(msgtype="text", text={"content": "阿禾喝什么？"})), 2)
q = B.got[-1]["body"] if len(B.got) == m0 + 2 else ""
check("单聊直接回答，会用提问人的私人记忆", "见引用" in text_of(fs) and "【甲私密】" in q)
check("单聊检索和回答都使用登录者的姓名及昵称", all(
    '"当前提问人":{"姓名":"林一","微信昵称":"小满"}' in json.loads(r["body"])["messages"][1]["content"]
    and "xiaoman" not in r["body"] for r in B.since(m0)))

m0 = len(B.got)
fs = replies(push(single(msgtype="text", text={"content": "#3"})))
check("#编号 直接回那条消息前后的聊天，不调用模型", text_of(fs).startswith("[#3](https://memory.example.org/?ref=3) 前后的聊天") and "▶" in text_of(fs)
      and len(B.got) == m0)

sample = "见（#3）、#1 和 #3，找不到 #900000。"
expected = "见（[#3](https://memory.example.org/?ref=3)）、[#1](https://memory.example.org/?ref=1) 和 [#3](https://memory.example.org/?ref=3)，找不到 #900000。"
with patch.object(b, "ask", return_value={"answer": sample}):
    for m in (single(msgtype="text", text={"content": "来源呢？"}), group("@PairMemory 来源呢？")):
        check("单聊和群聊的最终消息直接链接正文原编号", text_of(replies(push(m), 2)) == expected)
with patch.object(wx, "PUBLIC_URL", ""):
    check("未启用站点时保留原文和手动编号查询", wx.link_references(DB, sample) == sample
          and wx.context_text(DB, 3).startswith("#3 前后的聊天"))
check("原有网址和非消息标签不改动", wx.link_references(DB, "https://example.org/#3 #3abc #0 #1234567890") ==
      "https://example.org/#3 #3abc #0 #1234567890")
check("模型给编号附加的目的地址不能替换站点",
      wx.link_references(DB, "[#3](https://wrong.example/)") == "[#3](https://memory.example.org/?ref=3)")
for bad in ("http://example.org", "https://a@b.example", "https://a.example/?key=x", "https://a.example/path"):
    with patch.dict(os.environ, {"PM_PUBLIC_URL": bad}):
        check("无效站点地址不生成链接", wx.link_origin() == "")
long_reply = wx.fit(wx.link_references(DB, "#3 " * 1100))
check("超长消息不会截断编号链接", len(long_reply.encode()) <= wx.MAX_REPLY_BYTES
      and long_reply.count("[") == long_reply.count("[#3](https://memory.example.org/?ref=3)") > 0)

B.images = []
fs1 = replies(push(single(msgtype="image", image={"url": IMG_URL, "aeskey": AESKEY})))
fs2 = replies(push(single(msgtype="text", text={"content": "图里是什么？"})), 2)
check("先发图（企业微信加密的）再提问：解密后和问题一起交给模型", "收到图片" in text_of(fs1) and "见引用" in text_of(fs2)
      and B.images and B.images[0].startswith("data:image/png;base64,"))

B.images = []
fs = replies(push(single(msgtype="mixed", mixed={"msg_item": [
    {"msgtype": "text", "text": {"content": "这张图说明什么？"}},
    {"msgtype": "image", "image": {"url": IMG_URL, "aeskey": AESKEY}}]})), 2)
check("图文混排一次发来：直接结合图片回答", "见引用" in text_of(fs) and len(B.images) == 1)

m0 = len(B.got)
replies(push(single(msgtype="text", text={"content": "这是什么意思？"},
                    quote={"msgtype": "text", "text": {"content": "周六去看桂花"}})), 2)
q = B.got[-1]["body"] if len(B.got) == m0 + 2 else ""
check("引用了别的消息时，把引用内容带进问题", "周六去看桂花" in q)

m0 = len(B.got)
replies(push(single(msgtype="voice", voice={"content": "阿禾喝什么？"})), 2)
check("语音（企业微信已转成文字）当成文字问题", len(B.got) == m0 + 2)

fs = replies(push(single(msgtype="file", file={"url": IMG_URL, "aeskey": AESKEY})))
check("文件、视频暂不处理，回一句说明", "暂时只看得懂" in text_of(fs))

fs = replies(push(single(msgtype="text", text={"content": "帮助"})))
check("「帮助」回使用说明", "#编号" in text_of(fs))

rid = push({"aibotid": BOT_ID, "msgtype": "event", "from": {"userid": "ahe"}, "event": {"eventtype": "enter_chat"}},
           cmd="aibot_event_callback")
fs = replies(rid)
check("有人打开单聊时回欢迎语，并出现在管理页待对应", fs and fs[0]["cmd"] == "aibot_respond_welcome_msg"
      and "PairMemory" in fs[0]["body"]["text"]["content"] and any(p["wxid"] == "ahe" for p in wx.admin_info(DB)["people"]))
admin("/api/admin/wx/person", {"wxid": "ahe", "account": "b"})
m0 = len(B.got)
first = text_of(replies(push(single(msgtype="text", text={"content": "我是谁？"})), 2))
second = text_of(replies(push(group("@PairMemory 我是谁？", sender="ahe")), 2))
check("企业微信两人各自查身份无需调用模型", first.startswith("你是林一，微信昵称是「小满」")
      and second.startswith("你是夏二，微信昵称是「阿禾」") and len(B.got) == m0)
replies(push(group("@PairMemory 我是谁？我最早说了什么？", sender="ahe")), 2)
check("同一群切换提问者后检索和回答都反转身份，未混入个人记忆", len(B.got) == m0 + 2 and all(
    '"当前提问人":{"姓名":"夏二","微信昵称":"阿禾"}' in json.loads(r["body"])["messages"][1]["content"]
    and "甲私密" not in r["body"] for r in B.since(m0)))

fs = replies(push(group("@PairMemory 阿禾喝什么？", sender="xiaoman", chat="wrkOTHER")))
check("对应过的人在没允许的其他群里提问也不回答", "这个群还没开通" in text_of(fs))

check("太长的回答截到企业微信的上限内", len(wx.fit("甲" * 9000).encode()) <= wx.MAX_REPLY_BYTES and wx.fit("甲" * 9000).endswith("网页里看完整回答）"))

with s.connect(DB) as db:
    db.execute("DELETE FROM settings WHERE k='wx_last_shape'")
WeCom.send({"cmd": "aibot_new_thing", "headers": {"req_id": "x1"}, "body": {"nested": "secret-ish"}})
time.sleep(0.4)
with s.connect(DB) as db:
    shape = s.setting(db, "wx_last_shape")
check("认不出的消息只记录字段结构，不记录内容", shape and "nested" in shape and "secret-ish" not in shape)

push({"aibotid": BOT_ID, "msgtype": "event", "event": {"eventtype": "disconnected_event"}}, cmd="aibot_event_callback")
check("别处建立了新连接时让出，不抢回来", wait(lambda: wx.bot.state == "kicked") and (time.sleep(1.5) or wx.bot.state == "kicked"))
n = len(WeCom.subs)
st, _ = admin("/api/admin/wx/reconnect", {})
check("root 点「重新连接」后重新订阅", st == 200 and wait(lambda: wx.bot.state == "online" and len(WeCom.subs) == n + 1))

os.environ["PM_WECOM_SECRET"] = "wrong"
wx.reconnect()
check("Secret 不对时显示认证失败，不反复重试", wait(lambda: wx.bot.state == "auth_failed")
      and "Secret 不对" in (wx.admin_info(DB)["last_error"] or ""))
os.environ["PM_WECOM_SECRET"] = SECRET
wx.reconnect()
wait(lambda: wx.bot.state == "online")

check("日志不含 Secret 和问题", SECRET not in log.getvalue() and "阿禾喝什么" not in log.getvalue())
with s.connect(DB) as db:
    dump = "\n".join(str(tuple(r)) for r in db.execute("SELECT * FROM settings"))
check("数据库设置里不存 Secret", SECRET not in dump)

wx.bot.stop.set()
httpd.shutdown()
ws_srv.shutdown()
media.shutdown()
B.server.shutdown()
print("TOTAL", len(passed))
