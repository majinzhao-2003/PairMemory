"""Chat bot inside WeCom (企业微信): a WeCom "智能机器人" in API mode with a long connection.

PairMemory opens one WebSocket to WeCom (wss://openws.work.weixin.qq.com), subscribes with the bot's
Bot ID and Secret, receives the messages people send to the bot and answers on the same connection.
No public address, port forwarding or third-party program is needed; the NAS only dials out.

Who may ask:
- only WeCom members that root has mapped to a PairMemory account;
- in groups, only groups root has allowed (WeCom only delivers group messages that @ the bot);
- in a group, answers use shared memories only (both people read them); in a 1:1 chat the
  asker's private memories are used too.

Environment (docker-compose of PairMemory):
  PM_WECOM_BOT_ID   the bot's Bot ID
  PM_WECOM_SECRET   the bot's long-connection Secret (never shown in the web page or the log)
  PM_WECOM_URL      optional, only for tests (default wss://openws.work.weixin.qq.com)
  PM_PUBLIC_URL     optional HTTPS site origin, or put the origin alone in app/public-url.txt.
                    Without one, replies retain plain #numbers.
"""
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import queue
import re
import secrets
import socket
import ssl
import struct
import threading
import time
import urllib.parse

import brain as b
import store as s

DEFAULT_URL = "wss://openws.work.weixin.qq.com"
HEARTBEAT = 30
ACK_TIMEOUT = 8
MAX_REPLY_BYTES = 20000          # WeCom's limit is 20480 bytes per message
MAX_MEDIA_BYTES = 10 * 1024 * 1024
PENDING_IMAGE_SECONDS = 600
WORKERS = 2
HELP = ("我是 PairMemory。\n\n"
        "- 直接提问（群里请先 @我），我会查你们的聊天记录和记忆再回答；\n"
        "- 发 **#编号**（例如 #3）看那条消息前后的聊天；\n"
        "- 单聊里可以先发图片再提问，或者图文一起发，我会结合图片回答；\n"
        "- 你在提问里说的新情况（计划、偏好、日期），我会记进记忆：群里记成共同记忆，单聊记成你的私人记忆。")

SCHEMA = """
CREATE TABLE IF NOT EXISTS wx_people(wxid TEXT PRIMARY KEY, nick TEXT, account TEXT, first INTEGER, last INTEGER);
CREATE TABLE IF NOT EXISTS wx_chats(id TEXT PRIMARY KEY, name TEXT, allowed INTEGER NOT NULL DEFAULT 0,
 first INTEGER, last INTEGER);
CREATE TABLE IF NOT EXISTS wx_seen(id TEXT PRIMARY KEY, ts INTEGER);
"""

_pending = {}          # (chat, sender) -> [(time, mime, base64)]
_pending_lock = threading.Lock()
bot = None             # the running Bot, if any


def init(path):
    with s.connect(path) as db:
        db.executescript(SCHEMA)


def configured():
    return bool(os.environ.get("PM_WECOM_BOT_ID", "").strip() and os.environ.get("PM_WECOM_SECRET", "").strip())


def _note(path, key, value):
    try:
        with s.connect(path) as db:
            s.put(db, key, value)
    except Exception:
        pass


def _error(path, text):
    _note(path, "wx_last_error", f"{time.strftime('%m-%d %H:%M')} {text}"[:300])
    s.log(path, "system", "企业微信出错", detail=text, ok=False, via="企业微信")


# ---------- AES-256-CBC (WeCom encrypts pictures; the standard library has no AES) ----------

def _xt(a):
    a <<= 1
    return (a ^ 0x11B) if a & 0x100 else a


def _mul(a, n):
    r = 0
    while n:
        if n & 1:
            r ^= a
        a = _xt(a)
        n >>= 1
    return r


def _tables():
    inv = [0] * 256
    for a in range(1, 256):
        for c in range(1, 256):
            if _mul(a, c) == 1:
                inv[a] = c
                break
    sbox, sinv = [0] * 256, [0] * 256
    for a in range(256):
        x = inv[a]
        y = x
        for _ in range(4):
            x = ((x << 1) | (x >> 7)) & 0xFF
            y ^= x
        sbox[a] = y ^ 0x63
        sinv[y ^ 0x63] = a
    te, td = [[0] * 256 for _ in range(4)], [[0] * 256 for _ in range(4)]
    for a in range(256):
        e, d = sbox[a], sinv[a]
        w = (_mul(e, 2) << 24) | (e << 16) | (e << 8) | _mul(e, 3)
        v = (_mul(d, 14) << 24) | (_mul(d, 9) << 16) | (_mul(d, 13) << 8) | _mul(d, 11)
        for i in range(4):
            te[i][a], td[i][a] = w, v
            w = ((w >> 8) | (w << 24)) & 0xFFFFFFFF
            v = ((v >> 8) | (v << 24)) & 0xFFFFFFFF
    return sbox, sinv, te, td


_AES = None


def _aes():
    global _AES
    if _AES is None:
        _AES = _tables()
    return _AES


def _keys(key):
    sbox, _, _, td = _aes()
    if len(key) != 32:
        raise s.Problem("图片密钥长度不对。")
    w = list(struct.unpack(">8I", key))
    rcon = 1
    for i in range(8, 60):
        t = w[i - 1]
        if i % 8 == 0:
            t = ((t << 8) | (t >> 24)) & 0xFFFFFFFF
            t = (sbox[t >> 24] << 24 | sbox[(t >> 16) & 255] << 16 | sbox[(t >> 8) & 255] << 8 | sbox[t & 255]) ^ (rcon << 24)
            rcon = _xt(rcon)
        elif i % 8 == 4:
            t = sbox[t >> 24] << 24 | sbox[(t >> 16) & 255] << 16 | sbox[(t >> 8) & 255] << 8 | sbox[t & 255]
        w.append(w[i - 8] ^ t)
    ek = [w[4 * r:4 * r + 4] for r in range(15)]
    dk = [ek[14]]
    for r in range(13, 0, -1):
        dk.append([td[0][sbox[x >> 24]] ^ td[1][sbox[(x >> 16) & 255]] ^ td[2][sbox[(x >> 8) & 255]] ^ td[3][sbox[x & 255]]
                   for x in ek[r]])
    dk.append(ek[0])
    return ek, dk


def aes_cbc_decrypt(key, iv, data):
    if not data or len(data) % 16:
        raise s.Problem("图片数据长度不对。")
    _, sinv, _, (t0, t1, t2, t3) = _aes()
    _, dk = _keys(key)
    words = struct.unpack(f">{len(data) // 4}I", data)
    prev = struct.unpack(">4I", iv)
    out = []
    last = dk[14]
    for i in range(0, len(words), 4):
        c = words[i:i + 4]
        k = dk[0]
        s0, s1, s2, s3 = c[0] ^ k[0], c[1] ^ k[1], c[2] ^ k[2], c[3] ^ k[3]
        for r in range(1, 14):
            k = dk[r]
            s0, s1, s2, s3 = (
                t0[s0 >> 24] ^ t1[(s3 >> 16) & 255] ^ t2[(s2 >> 8) & 255] ^ t3[s1 & 255] ^ k[0],
                t0[s1 >> 24] ^ t1[(s0 >> 16) & 255] ^ t2[(s3 >> 8) & 255] ^ t3[s2 & 255] ^ k[1],
                t0[s2 >> 24] ^ t1[(s1 >> 16) & 255] ^ t2[(s0 >> 8) & 255] ^ t3[s3 & 255] ^ k[2],
                t0[s3 >> 24] ^ t1[(s2 >> 16) & 255] ^ t2[(s1 >> 8) & 255] ^ t3[s0 & 255] ^ k[3])
        st = (s0, s1, s2, s3)
        for j in range(4):
            a, bb, cc, d = st[j], st[(j + 3) % 4], st[(j + 2) % 4], st[(j + 1) % 4]
            out.append(((sinv[a >> 24] << 24) | (sinv[(bb >> 16) & 255] << 16) | (sinv[(cc >> 8) & 255] << 8)
                        | sinv[d & 255]) ^ last[j] ^ prev[j])
        prev = c
    return struct.pack(f">{len(out)}I", *out)


def aes_cbc_encrypt(key, iv, data):
    """Only used by the tests (to play WeCom's side)."""
    if len(data) % 16:
        raise ValueError("pad first")
    sbox, _, (t0, t1, t2, t3), _ = _aes()
    ek, _ = _keys(key)
    words = struct.unpack(f">{len(data) // 4}I", data)
    prev = struct.unpack(">4I", iv)
    out = []
    for i in range(0, len(words), 4):
        k = ek[0]
        s0, s1, s2, s3 = (words[i + j] ^ prev[j] ^ k[j] for j in range(4))
        for r in range(1, 14):
            k = ek[r]
            s0, s1, s2, s3 = (
                t0[s0 >> 24] ^ t1[(s1 >> 16) & 255] ^ t2[(s2 >> 8) & 255] ^ t3[s3 & 255] ^ k[0],
                t0[s1 >> 24] ^ t1[(s2 >> 16) & 255] ^ t2[(s3 >> 8) & 255] ^ t3[s0 & 255] ^ k[1],
                t0[s2 >> 24] ^ t1[(s3 >> 16) & 255] ^ t2[(s0 >> 8) & 255] ^ t3[s1 & 255] ^ k[2],
                t0[s3 >> 24] ^ t1[(s0 >> 16) & 255] ^ t2[(s1 >> 8) & 255] ^ t3[s2 & 255] ^ k[3])
        st = (s0, s1, s2, s3)
        prev = []
        for j in range(4):
            a, bb, cc, d = st[j], st[(j + 1) % 4], st[(j + 2) % 4], st[(j + 3) % 4]
            prev.append(((sbox[a >> 24] << 24) | (sbox[(bb >> 16) & 255] << 16) | (sbox[(cc >> 8) & 255] << 8)
                         | sbox[d & 255]) ^ ek[14][j])
        out.extend(prev)
    return struct.pack(f">{len(out)}I", *out)


def decrypt_media(blob, aeskey):
    """WeCom: AES-256-CBC, key = base64(aeskey), IV = first 16 key bytes, PKCS#7 padded to 32 bytes."""
    try:
        key = base64.b64decode(aeskey + "=" * (-len(aeskey) % 4))
    except ValueError:
        raise s.Problem("图片密钥格式不对。") from None
    plain = aes_cbc_decrypt(key, key[:16], blob)
    pad = plain[-1]
    if not 1 <= pad <= 32 or plain[-pad:] != bytes([pad]) * pad:
        raise s.Problem("图片解密失败。")
    return plain[:-pad]


def public_host(host):
    """Pictures only come from WeCom's servers on the internet, never from the LAN or the NAS itself."""
    import ipaddress
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            return False
    return bool(infos)


def download(url, aeskey, limit=MAX_MEDIA_BYTES):
    for _ in range(4):
        u = urllib.parse.urlsplit(url)
        if u.scheme not in ("https", "http") or not u.hostname:
            raise s.Problem("图片地址不对。")
        if not public_host(u.hostname):
            raise s.Problem("图片地址不对。")
        cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
        conn = cls(u.hostname, u.port, timeout=30)   # WeCom is reachable directly, no proxy needed
        try:
            conn.request("GET", (u.path or "/") + ("?" + u.query if u.query else ""))
            r = conn.getresponse()
            if r.status in (301, 302, 303, 307, 308) and r.getheader("Location"):
                url = urllib.parse.urljoin(url, r.getheader("Location"))
                continue
            if r.status != 200:
                raise s.Problem(f"下载图片返回 {r.status}。")
            blob = r.read(limit + 1)
        except OSError as e:
            raise s.Problem("下载图片失败：" + type(e).__name__) from None
        finally:
            conn.close()
        if len(blob) > limit:
            raise s.Problem("图片太大。")
        return decrypt_media(blob, aeskey) if aeskey else blob
    raise s.Problem("图片地址跳转太多次。")


# ---------- a small WebSocket client (RFC 6455, text frames) ----------

class Closed(Exception):
    pass


class WebSocket:
    GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

    def __init__(self, url, timeout=20):
        u = urllib.parse.urlsplit(url)
        if u.scheme not in ("ws", "wss") or not u.hostname:
            raise s.Problem("长连接地址不对。")
        port = u.port or (443 if u.scheme == "wss" else 80)
        sock = socket.create_connection((u.hostname, port), timeout=timeout)
        if u.scheme == "wss":
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=u.hostname)
        self.sock, self.buf, self.lock = sock, b"", threading.Lock()
        key = base64.b64encode(os.urandom(16)).decode()
        host = u.hostname + (f":{u.port}" if u.port else "")
        req = (f"GET {u.path or '/'}{'?' + u.query if u.query else ''} HTTP/1.1\r\nHost: {host}\r\n"
               f"Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
               "Sec-WebSocket-Version: 13\r\nUser-Agent: PairMemory\r\n\r\n")
        sock.sendall(req.encode())
        while b"\r\n\r\n" not in self.buf:
            chunk = sock.recv(4096)
            if not chunk or len(self.buf) > 65536:
                raise s.Problem("长连接握手失败。")
            self.buf += chunk
        head, self.buf = self.buf.split(b"\r\n\r\n", 1)
        lines = head.decode("latin-1").split("\r\n")
        if " 101 " not in lines[0] + " ":
            raise s.Problem("长连接被拒绝：" + lines[0][:80])
        accept = base64.b64encode(hashlib.sha1((key + self.GUID).encode()).digest()).decode()
        got = {ln.split(":", 1)[0].strip().lower(): ln.split(":", 1)[1].strip() for ln in lines[1:] if ":" in ln}
        if got.get("sec-websocket-accept") != accept:
            raise s.Problem("长连接握手校验不对。")
        self.parts, self.part_op = [], 0

    def settimeout(self, t):
        self.sock.settimeout(t)

    def _frame(self, opcode, data):
        n = len(data)
        head = bytes([0x80 | opcode])
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", n)
        mask = os.urandom(4)
        if n:
            m = (mask * (n // 4 + 1))[:n]
            data = (int.from_bytes(data, "big") ^ int.from_bytes(m, "big")).to_bytes(n, "big")
        return head + mask + data

    def send(self, text, opcode=1):
        data = text.encode() if isinstance(text, str) else text
        with self.lock:
            self.sock.sendall(self._frame(opcode, data))

    def _parse(self):
        buf = self.buf
        if len(buf) < 2:
            return None
        fin, op, masked, n = buf[0] & 0x80, buf[0] & 0x0F, buf[1] & 0x80, buf[1] & 0x7F
        i = 2
        if n == 126:
            if len(buf) < 4:
                return None
            n, i = struct.unpack(">H", buf[2:4])[0], 4
        elif n == 127:
            if len(buf) < 10:
                return None
            n, i = struct.unpack(">Q", buf[2:10])[0], 10
        if n > 16 * 1024 * 1024:
            raise Closed("帧太大")
        mask = b""
        if masked:
            if len(buf) < i + 4:
                return None
            mask, i = buf[i:i + 4], i + 4
        if len(buf) < i + n:
            return None
        data = buf[i:i + n]
        if mask and n:
            m = (mask * (n // 4 + 1))[:n]
            data = (int.from_bytes(data, "big") ^ int.from_bytes(m, "big")).to_bytes(n, "big")
        self.buf = buf[i + n:]
        return bool(fin), op, data

    def recv(self):
        """Next text message, or None when the socket timeout passes first. Raises Closed."""
        while True:
            got = self._parse()
            if got is None:
                try:
                    chunk = self.sock.recv(65536)
                except socket.timeout:
                    return None
                except OSError as e:
                    raise Closed(type(e).__name__) from None
                if not chunk:
                    raise Closed("对方关闭")
                self.buf += chunk
                continue
            fin, op, data = got
            if op == 9:
                self.send(data, 10)
            elif op == 8:
                try:
                    self.send(data[:2], 8)
                except OSError:
                    pass
                raise Closed("对方关闭")
            elif op in (1, 2, 0):
                if op:
                    self.parts, self.part_op = [data], op
                else:
                    self.parts.append(data)
                if fin:
                    msg = b"".join(self.parts)
                    self.parts = []
                    return msg.decode("utf-8", "replace")

    def close(self):
        try:
            self.send(b"\x03\xe8", 8)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


# ---------- the long connection ----------

def req_id(prefix):
    return f"{prefix}_{int(time.time() * 1000)}_{secrets.token_hex(4)}"


class Bot:
    def __init__(self, path):
        self.path = path
        self.ws = None
        self.state = "connecting"
        self.since = int(time.time())
        self.acks = {}
        self.ack_lock = threading.Lock()
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.jobs = queue.Queue()

    # state shown on the admin page
    def _set(self, state):
        if state != self.state and state in ("online", "auth_failed", "kicked"):
            s.log(self.path, "system", {"online": "企业微信已连上", "auth_failed": "企业微信 Bot ID 或 Secret 不对",
                                        "kicked": "企业微信被别处的连接顶掉"}[state], ok=state == "online", via="企业微信")
        self.state, self.since = state, int(time.time())

    def run(self):
        fails = 0
        while not self.stop.is_set():
            self.wake.clear()
            try:
                self._session()
                fails = 0
            except Closed as e:
                if self.state != "kicked":
                    _error(self.path, "企业微信长连接断开：" + str(e))
            except (OSError, s.Problem, ValueError) as e:
                fails += 1
                _error(self.path, "连接企业微信失败：" + (str(e) if isinstance(e, s.Problem) else type(e).__name__))
            finally:
                if self.ws:
                    self.ws.close()
                    self.ws = None
                self._fail_acks()
            if self.stop.is_set():
                break
            if self.state == "kicked":   # another program logged in with this bot; wait for root
                self.wake.wait()
                continue
            if self.state not in ("auth_failed",):
                self._set("connecting")
            delay = 300 if self.state == "auth_failed" else min(60, 2 ** min(fails, 6))
            self.wake.wait(delay)

    def _session(self):
        url = os.environ.get("PM_WECOM_URL", "").strip() or DEFAULT_URL
        self.ws = WebSocket(url)
        self.ws.settimeout(1)
        sub = req_id("aibot_subscribe")
        self.ws.send(json.dumps({"cmd": "aibot_subscribe", "headers": {"req_id": sub},
                                 "body": {"bot_id": os.environ.get("PM_WECOM_BOT_ID", "").strip(),
                                          "secret": os.environ.get("PM_WECOM_SECRET", "").strip()}}))
        deadline = time.time() + 20
        while True:
            if time.time() > deadline:
                raise s.Problem("订阅没有回应")
            raw = self.ws.recv()
            if raw is None:
                continue
            f = self._decode(raw)
            if f and str((f.get("headers") or {}).get("req_id", "")).startswith("aibot_subscribe"):
                if f.get("errcode") not in (0, None):
                    self._set("auth_failed")
                    raise s.Problem(f"Bot ID 或 Secret 不对（{f.get('errcode')} {str(f.get('errmsg') or '')[:80]}）")
                break
            if f:
                self._dispatch(f)
        self._set("online")
        _note(self.path, "wx_last_error", "")
        last_ping, missed = time.time(), 0
        while not self.stop.is_set() and not self.wake.is_set():
            if time.time() - last_ping >= HEARTBEAT:
                if missed >= 2:
                    raise Closed("心跳没有回应")
                missed += 1
                last_ping = time.time()
                self.ws.send(json.dumps({"cmd": "ping", "headers": {"req_id": req_id("ping")}}))
            raw = self.ws.recv()
            if raw is None:
                continue
            f = self._decode(raw)
            if not f:
                continue
            rid = str((f.get("headers") or {}).get("req_id", ""))
            if not f.get("cmd") and rid.startswith("ping"):
                missed = 0
                continue
            if self._dispatch(f) == "kicked":
                return

    def _decode(self, raw):
        try:
            f = json.loads(raw)
        except ValueError:
            return None
        return f if isinstance(f, dict) else None

    def _dispatch(self, f):
        cmd = f.get("cmd") or ""
        rid = str((f.get("headers") or {}).get("req_id", ""))
        if cmd == "aibot_msg_callback":
            self.jobs.put(f)
            _note(self.path, "wx_last_push", str(int(time.time())))
            return None
        if cmd == "aibot_event_callback":
            ev = ((f.get("body") or {}).get("event") or {})
            kind = ev.get("eventtype") if isinstance(ev, dict) else ""
            if kind == "disconnected_event":
                self._set("kicked")
                _error(self.path, "这个机器人在别处建立了新的长连接，PairMemory 已让出。确认后在管理页点「重新连接」。")
                return "kicked"
            if kind == "enter_chat":
                self.jobs.put(f)
            return None
        if not cmd:
            with self.ack_lock:
                waiter = self.acks.pop(rid, None)
            if waiter:
                waiter[1].update(f)
                waiter[0].set()
                return None
        if cmd not in ("ping",):
            _note(self.path, "wx_last_shape", json.dumps(shape(f), ensure_ascii=False)[:2000])
        return None

    def _fail_acks(self):
        with self.ack_lock:
            items, self.acks = list(self.acks.values()), {}
        for ev, box in items:
            box.update(errcode=-1, errmsg="连接断开")
            ev.set()

    def send_frame(self, cmd, rid, body):
        """Send one frame and wait for WeCom's receipt. Returns the receipt (errcode 0 = delivered)."""
        ws = self.ws
        if not ws or self.state != "online":
            raise s.Problem("企业微信长连接没连上。")
        ev, box = threading.Event(), {}
        with self.ack_lock:
            self.acks[rid] = (ev, box)
        try:
            ws.send(json.dumps({"cmd": cmd, "headers": {"req_id": rid}, "body": body}, ensure_ascii=False))
        except OSError:
            with self.ack_lock:
                self.acks.pop(rid, None)
            raise s.Problem("发送失败，连接断了。") from None
        if not ev.wait(ACK_TIMEOUT):
            with self.ack_lock:
                self.acks.pop(rid, None)
            return {"errcode": None, "errmsg": "没有回执"}
        if box.get("errcode") not in (0, None):
            _error(self.path, f"企业微信拒收回复（{box.get('errcode')} {str(box.get('errmsg') or '')[:80]}）")
        return box

    def worker(self):
        while not self.stop.is_set():
            try:
                f = self.jobs.get(timeout=1)
            except queue.Empty:
                continue
            try:
                handle(self.path, f, self)
            except Exception as e:  # keep serving; the admin page shows the last problem
                _error(self.path, f"{type(e).__name__}: {str(e)[:160]}")


def start(path):
    """Start the long connection (once per process) when the bot is configured."""
    global bot
    if bot or not configured():
        return bot
    bot = Bot(path)
    threading.Thread(target=bot.run, daemon=True, name="wecom").start()
    for i in range(WORKERS):
        threading.Thread(target=bot.worker, daemon=True, name=f"wecom-{i}").start()
    return bot


def reconnect():
    if not bot:
        raise s.Problem("还没有配置企业微信机器人（PM_WECOM_BOT_ID / PM_WECOM_SECRET）。")
    bot._set("connecting")
    bot.wake.set()
    return {"ok": True}


# ---------- one incoming message ----------

def shape(x, depth=0):
    """Keys and types only (never values), to adapt to format changes without logging chat content."""
    if depth > 3:
        return "…"
    if isinstance(x, dict):
        return {k: shape(v, depth + 1) for k, v in list(x.items())[:40]}
    if isinstance(x, list):
        return [shape(x[0], depth + 1)] if x else []
    return type(x).__name__


def parse(body):
    """One aibot_msg_callback body -> dict(id, chat, sender, group, kind, text, images, quote)."""
    group = body.get("chattype") == "group"
    sender = str((body.get("from") or {}).get("userid") or "")
    chat = str(body.get("chatid") or "") if group else sender
    kind = str(body.get("msgtype") or "")
    texts, images = [], []

    def take(t, item):
        if not isinstance(item, dict):
            return
        if t == "text":
            texts.append(str((item.get("text") or {}).get("content") or ""))
        elif t == "voice":
            texts.append(str((item.get("voice") or {}).get("content") or ""))
        elif t == "image":
            img = item.get("image") or {}
            if img.get("url"):
                images.append((str(img["url"]), str(img.get("aeskey") or "")))
        elif t == "mixed":
            for it in ((item.get("mixed") or {}).get("msg_item") or [])[:20]:
                if isinstance(it, dict):
                    take(str(it.get("msgtype") or ""), it)

    take(kind, body)
    quote_text, quote_images = [], []
    q = body.get("quote")
    if isinstance(q, dict):
        keep_t, keep_i = texts[:], images[:]
        texts.clear()
        images.clear()
        take(str(q.get("msgtype") or ""), q)
        quote_text, quote_images = texts[:], images[:]
        texts[:], images[:] = keep_t, keep_i
    text = "\n".join(t for t in texts if t).strip()
    if group:   # WeCom only sends group messages that @ the bot; drop the leading @name(s)
        text = re.sub(r"^(\s*@[^\s\u2005]{1,40}[\s\u2005]*)+", "", text)
    return dict(id=str(body.get("msgid") or ""), chat=chat, sender=sender, group=group, kind=kind,
                text=text.replace("\u2005", " ").strip(), images=images[:4],
                quote="\n".join(t for t in quote_text if t).strip()[:300], quote_images=quote_images[:2])


def _remember_person(db, sender, group, chat):
    now = int(time.time())
    db.execute("INSERT INTO wx_people(wxid,nick,first,last) VALUES(?,?,?,?) ON CONFLICT(wxid) DO UPDATE SET last=excluded.last",
               (sender, "", now, now))
    if group and chat:
        db.execute("INSERT INTO wx_chats(id,first,last) VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET last=excluded.last",
                   (chat, now, now))
    row = db.execute("SELECT account FROM wx_people WHERE wxid=?", (sender,)).fetchone()
    return row[0] if row else None


def link_origin():
    """Only a configured HTTPS hostname, never a URL supplied by a message or by the model."""
    url = os.environ.get("PM_PUBLIC_URL", "").strip()
    if not url:
        try:
            url = Path(__file__).with_name("public-url.txt").read_text(encoding="utf-8-sig").strip()
        except (OSError, UnicodeError):
            return ""
    label = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    if len(url) > 263 or not re.fullmatch(rf"https://(?:{label}\.)+[A-Za-z]{{2,63}}/?", url):
        return ""
    return url.rstrip("/")


PUBLIC_URL = link_origin()
_REF = re.compile(
    r"\[#[1-9][0-9]{0,8}\](?:\([^()\n]*\))?"   # model-generated reference link
    r"|`#[1-9][0-9]{0,8}`"                            # inline code
    r"|https?://[^\s，。；（）【】<>\[\]]+"              # leave URL fragments alone
    r"|(?<![A-Za-z0-9_/#])#[1-9][0-9]{0,8}(?![A-Za-z0-9_])")


def link_references(path, text):
    """Format the WeCom copy only. Resolve IDs in batches without loading chat text."""
    if not PUBLIC_URL or "#" not in text:
        return text
    refs = [(m, int(re.search(r"#([0-9]+)", m[0])[1])) for m in _REF.finditer(text)
            if not m[0].startswith("http")]
    if not refs:
        return text
    numbers = sorted({number for _, number in refs})
    known = set()
    with s.connect(path) as db:
        for i in range(0, len(numbers), 500):
            batch = numbers[i:i + 500]
            marks = ",".join("?" for _ in batch)
            known.update(r[0] for r in db.execute(
                f"SELECT id FROM records WHERE kind='chat' AND id IN ({marks})", batch))
    parts, offset = [], 0
    for match, number in refs:
        parts.append(text[offset:match.start()])
        parts.append(f"[#{number}]({PUBLIC_URL}/?ref={number})" if number in known else f"#{number}")
        offset = match.end()
    return "".join(parts) + text[offset:]


def context_text(path, rid):
    with s.connect(path) as db:
        r = db.execute("SELECT * FROM records WHERE id=?", (rid,)).fetchone()
        if not r:
            return f"没有 #{rid} 这条记录。"
        up = db.execute("SELECT * FROM records WHERE kind=? AND (ts,id)<(?,?) ORDER BY ts DESC, id DESC LIMIT 6",
                        (r["kind"], r["ts"], r["id"])).fetchall()
        down = db.execute("SELECT * FROM records WHERE kind=? AND (ts,id)>(?,?) ORDER BY ts, id LIMIT 6",
                          (r["kind"], r["ts"], r["id"])).fetchall()
    lines = []
    for x in up[::-1] + [r] + list(down):
        e = s.evidence(x)
        t = re.sub(r"\s+", " ", e["text"])[:200]
        lines.append(f"**▶ [{e['when']} {e['who']}] {t}**" if x["id"] == r["id"] else f"[{e['when']} {e['who']}] {t}")
    return link_references(path, f"#{rid} 前后的聊天：") + "\n\n" + "\n\n".join(lines)


def fit(text, limit=MAX_REPLY_BYTES):
    data = (text.strip() or "（空）").encode()
    if len(data) <= limit:
        return data.decode()
    short = data[:limit - 120].decode("utf-8", "ignore").rstrip()
    # Keep a partial Markdown destination from becoming a different record number.
    if PUBLIC_URL and short.rfind("[#") > short.rfind(")"):
        short = short[:short.rfind("[#")].rstrip()
    return short + "\n\n……（太长，后面省略了，可以在网页里看完整回答）"


def _pics(urls):
    out = []
    for url, key in urls:
        blob = download(url, key)
        got = b.read_images([base64.b64encode(blob).decode()])
        if got:
            out.append((got[0][0], got[0][1]))
    return out


def handle(path, f, bot):
    body = f.get("body") or {}
    rid = str((f.get("headers") or {}).get("req_id", ""))
    if f.get("cmd") == "aibot_event_callback":   # someone opened the 1:1 chat today: say hello (within 5 s)
        sender = str((body.get("from") or {}).get("userid") or "")
        if sender:
            with s.connect(path) as db:
                _remember_person(db, sender, False, "")
        bot.send_frame("aibot_respond_welcome_msg", rid, {"msgtype": "text", "text": {"content": HELP.replace("**", "")}})
        return
    m = parse(body)
    if not m["sender"] or not m["chat"]:
        return

    def reply(text, sid=None, finish=True):
        return bot.send_frame("aibot_respond_msg", rid, {"msgtype": "stream", "stream": {
            "id": sid or req_id("stream"), "finish": finish, "content": fit(text)}})

    with s.connect(path) as db:
        if m["id"]:
            if db.execute("INSERT OR IGNORE INTO wx_seen VALUES(?,?)", (m["id"], int(time.time()))).rowcount == 0:
                return
            db.execute("DELETE FROM wx_seen WHERE ts<?", (int(time.time()) - 7 * 86400,))
        account = _remember_person(db, m["sender"], m["group"], m["chat"])
        allowed = not m["group"] or bool(db.execute("SELECT allowed FROM wx_chats WHERE id=?", (m["chat"],)).fetchone()[0])
    if not account:
        s.log(path, "ask", "未开通的成员发来消息", m["sender"][:40], ok=False, via="企业微信")
        return reply("你还没开通。请 root 在 PairMemory 管理页的「企业微信机器人」里，把你（"
                     f"{m['sender']}）对应到你的账号后再问。")
    if not allowed:
        s.log(path, "ask", "未开通的群里有人提问", s.account_name(path, account), ok=False, via="企业微信")
        return reply("这个群还没开通。请 root 在 PairMemory 管理页的「企业微信机器人」里允许这个群。")
    key = (m["chat"], m["sender"])
    if m["kind"] in ("file", "video"):
        return reply("暂时只看得懂文字、语音和图片。")
    if m["images"] and not m["text"]:   # a picture alone: keep it for the next question in this chat
        try:
            pics = _pics(m["images"])
        except s.Problem as e:
            return reply(f"这张图片取不到（{e}），可以再发一次，或直接用文字问。")
        with _pending_lock:
            now = time.time()
            keep = [p for p in _pending.get(key, []) if now - p[0] < PENDING_IMAGE_SECONDS]
            _pending[key] = (keep + [(now, *p) for p in pics])[-4:]
        return reply("收到图片，想问什么？（10 分钟内提问，我会结合图片回答）")
    text = m["text"]
    if not text or text in ("帮助", "/help", "help", "？", "?"):
        return reply(HELP)
    ref = re.fullmatch(r"#\s*(\d{1,9})", text)
    if ref and not m["images"]:
        return reply(context_text(path, int(ref.group(1))))
    sid = req_id("stream")
    reply("正在翻聊天记录和记忆……", sid, finish=False)
    try:
        with _pending_lock:
            now = time.time()
            pics = [(mime, data) for t, mime, data in _pending.pop(key, []) if now - t < PENDING_IMAGE_SECONDS]
        pics += _pics(m["images"] + m["quote_images"])
        question = text if not m["quote"] else f"{text}\n（我引用的消息：{m['quote']}）"
        a = b.ask(path, account, question[:500], images=[f"data:{mime};base64,{data}" for mime, data in pics[:4]] or None,
                  shared=m["group"], chan=m["chat"] if m["group"] else "")
        out = link_references(path, a["answer"])
        if a.get("remembered"):
            out += "\n\n> 已记进" + ("共同" if m["group"] else "你的私人") + "记忆：" + "；".join(a["remembered"])
        s.log(path, "ask", "提问", s.account_name(path, account), _ask_detail(m["group"], text, pics), via="企业微信")
    except s.Problem as e:
        out = "出错了：" + str(e)
        s.log(path, "ask", "提问", s.account_name(path, account), _ask_detail(m["group"], text, []) + " · " + str(e)[:100],
              ok=False, via="企业微信")
    reply(out, sid, finish=True)


def _ask_detail(group, text, pics):
    return ("群聊" if group else "单聊") + f" · {len(text)} 字" + (f"，{len(pics[:4])} 张图" if pics else "")


# ---------- admin ----------

STATES = {"connecting": "连接中", "online": "已连上", "auth_failed": "Bot ID 或 Secret 不对", "kicked": "被别处的连接顶掉了"}


def admin_info(path):
    with s.connect(path) as db:
        people = [dict(r) for r in db.execute("SELECT wxid, nick, account, last FROM wx_people ORDER BY last DESC LIMIT 30")]
        chats = [dict(r) for r in db.execute("SELECT id, name, allowed, last FROM wx_chats ORDER BY last DESC LIMIT 30")]
        info = dict(configured=configured(), bot_id=os.environ.get("PM_WECOM_BOT_ID", "").strip(),
                    last_push=s.setting(db, "wx_last_push"), last_error=s.setting(db, "wx_last_error"),
                    last_shape=s.setting(db, "wx_last_shape"))
    info["state"] = bot.state if bot else ("off" if not configured() else "connecting")
    info["state_text"] = STATES.get(info["state"], "没启动")
    info["since"] = s.stamp(bot.since) if bot else ""
    for r in people + chats:
        r["last"] = s.stamp(r["last"]) if r.get("last") else ""
    if info["last_push"]:
        info["last_push"] = s.stamp(int(info["last_push"]))
    return dict(info, people=people, chats=chats)


def map_person(path, wxid, account):
    with s.connect(path) as db:
        if account and not db.execute("SELECT 1 FROM accounts WHERE id=? AND id<>'root'", (account,)).fetchone():
            raise s.Problem("没有这个账号。")
        if db.execute("UPDATE wx_people SET account=? WHERE wxid=?", (account or None, wxid)).rowcount != 1:
            raise s.Problem("没有这个成员。")


def allow_chat(path, chat, allowed, name=""):
    with s.connect(path) as db:
        if db.execute("UPDATE wx_chats SET allowed=?, name=CASE WHEN ?<>'' THEN ? ELSE name END WHERE id=?",
                      (1 if allowed else 0, name, name[:40], chat)).rowcount != 1:
            raise s.Problem("没有这个群。")
