"""Personal WeChat, separate from WeCom. One outbound iLink poller per bound account.

Protocol reference: https://github.com/Tencent/openclaw-weixin/blob/main/docs/protocol_zh_CN.md
Only self-binding and private text conversations. Never auto-enrol a sender on first contact.
"""
import base64
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import threading
import time
from urllib.parse import urlencode, urlsplit

import brain
import store
import wechat
from qrcodegen import QrCode

HOST = "ilinkai.weixin.qq.com"
VERSION = "3.0.0-beta-1"
ACCOUNTS = ("a", "b")
LIMIT = 4 * 1024 * 1024


class Expired(Exception):
    pass


def trusted_host(origin):
    """Only HTTPS iLink endpoints. Never forward a credential through a redirect."""
    u = urlsplit(origin)
    if (u.scheme != "https" or u.path not in ("", "/") or u.query or u.fragment or
            not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:weixin\.qq\.com|wechat\.com)", u.netloc)):
        raise ValueError("unexpected iLink host")
    return u.netloc


def request(host, method, data, token="", timeout=35):
    headers = {"iLink-App-Id": "bot", "iLink-App-ClientVersion": str(3 << 16)}
    path = "/ilink/bot/" + method
    body = None
    if method == "get_qrcode_status":
        path += "?" + urlencode(data)
    else:
        headers.update({"Content-Type": "application/json", "AuthorizationType": "ilink_bot_token",
                        "X-WECHAT-UIN": base64.b64encode(str(secrets.randbits(32)).encode()).decode()})
        if method == "get_bot_qrcode":
            path += "?bot_type=3"
        else:
            headers["Authorization"] = "Bearer " + token
            data = dict(data, base_info={"channel_version": VERSION, "bot_agent": "PairMemory/1.0"})
        body = json.dumps(data, ensure_ascii=False).encode()
    conn = http.client.HTTPSConnection(trusted_host("https://" + host), timeout=timeout)
    try:
        conn.request("GET" if body is None else "POST", path, body, headers)
        resp = conn.getresponse()
        if resp.status != 200:
            raise OSError("iLink HTTP error")
        raw = resp.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise ValueError("oversize iLink response")
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError("invalid iLink response")
        if -14 in (result.get("ret"), result.get("errcode")):
            raise Expired()
        if result.get("ret") or result.get("errcode"):
            raise OSError("iLink API error")
        return result
    finally:
        conn.close()


def qr_image(content):
    # Generate locally. No QR service, remote image, inline script or untrusted SVG markup.
    if not isinstance(content, str) or not 0 < len(content.encode()) <= 1500:
        raise ValueError("invalid QR content")
    qr = QrCode.encode_text(content, QrCode.Ecc.MEDIUM)
    n = qr.get_size()
    dots = "".join(f"M{x} {y}h1v1h-1z" for y in range(n) for x in range(n) if qr.get_module(x, y))
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="-4 -4 {n+8} {n+8}" shape-rendering="crispEdges">'
           f'<rect x="-4" y="-4" width="{n+8}" height="{n+8}" fill="white"/><path d="{dots}"/></svg>')
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode()


MAX_TEXT = 3600


def answer(path, account, text):
    if text in ("帮助", "help", "/help", "?", "？"):
        return "我是 PairMemory。直接发文字提问，或发 #编号 查看原话前后的聊天。新记忆会记到你的私人账号。"
    ref = re.fullmatch(r"#\s*([0-9]{1,9})", text)
    if ref:
        out = wechat.context_text(path, int(ref[1]))
    else:
        if len(text) > 500:
            return "问题太长，请分成几条发送，每条最多 500 字。"
        try:
            result = brain.ask(path, account, text, chan="clawbot")
        except Exception as e:
            store.log(path, "ask", "提问", store.account_name(path, account),
                      f"{len(text)} 字 · {str(e)[:100] if isinstance(e, store.Problem) else type(e).__name__}",
                      ok=False, via="普通微信")
            raise
        store.log(path, "ask", "提问", store.account_name(path, account), f"{len(text)} 字", via="普通微信")
        out = wechat.link_references(path, result["answer"])
        if result.get("remembered"):
            out += "\n\n已记进你的私人记忆：" + "；".join(result["remembered"])
    # Keep [#编号](链接) inline like WeCom does.
    out = out.strip()
    if len(out) > MAX_TEXT:
        short = out[:MAX_TEXT]
        if short.rfind("[#") > short.rfind(")"):   # never cut inside a link
            short = short[:short.rfind("[#")]
        if short.count("**") % 2:
            short += "**"
        out = short.rstrip() + "\n\n…回答较长，请到 PairMemory 查看。"
    return out or "未取得回答，请再试一次。"


class Channel:
    """One instance per server. Serialize binding changes, never hold the lock during network I/O."""

    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()
        self.links = {}

    def file(self, account):
        if account not in ACCOUNTS:
            raise store.Problem("请使用你自己的普通账号绑定微信。")
        return self.path.with_name(self.path.name + ".clawbot-" + account + ".json")

    def start(self):
        for account in ACCOUNTS:
            f = self.file(account)
            if not f.exists() or account in self.links:
                continue
            link = Link(self, account)
            self.links[account] = link
            try:
                saved = json.loads(f.read_bytes())
                with store.connect(self.path) as db:
                    binding = store.setting(db, "clawbot_" + account)
                if not binding or binding != saved["binding"]:
                    raise ValueError("binding does not belong to this account and database")
                link.binding = binding
                link.credentials(saved)
                link.cursor = saved["cursor"]
                link.seen = saved["seen"]
                link.paired = True
                link.state = "connecting"
            except (OSError, KeyError, TypeError, ValueError):
                link.state = "invalid"
        for link in self.links.values():
            if link.paired:
                link.start()

    def info(self, account, owner=False):
        with self.lock:
            link = self.links.get(account)
            if not link:
                return {"state": "off"}
            data = dict(state=link.state, last=link.last, issue=link.issue)
            if owner and link.state in ("scan", "scanned", "pin"):
                data["qr"] = link.qr
            if owner and link.state == "verify":
                data["code"] = link.code
            return data

    def change(self, account, action, pin=""):
        with self.lock:
            f = self.file(account)
            link = self.links.get(account)
            if action == "unbind":
                try:
                    f.unlink(missing_ok=True)
                except OSError:
                    raise store.Problem("无法删除绑定，请检查 NAS 数据目录的写入权限。") from None
                if link:
                    link.stop.set()
                    del self.links[account]
                with store.connect(self.path) as db:
                    db.execute("DELETE FROM settings WHERE k=?", ("clawbot_" + account,))
            elif action == "begin":
                if f.exists() or (link and link.state not in ("expired", "failed", "duplicate")):
                    raise store.Problem("已有绑定或正在扫码，请先取消或解绑。")
                self.links[account] = Link(self, account)
                self.links[account].start()
            elif action == "pin":
                if not link or link.state != "pin" or not re.fullmatch(r"[0-9]{1,12}", str(pin)):
                    raise store.Problem("请按手机上的提示输入数字。")
                link.pin = str(pin)
                link.state = "scanned"
            else:
                raise store.Problem("不支持的微信操作。")
            return {"ok": True}


class Link(threading.Thread):
    def __init__(self, channel, account):
        super().__init__(daemon=True)
        self.channel, self.account = channel, account
        self.stop = threading.Event()
        self.state, self.issue, self.last = "starting", "", ""
        self.qr = self.pin = self.code = ""
        self.paired = False
        self.binding = ""
        self.attempts = 0
        self.host, self.token, self.bot, self.user = HOST, "", "", ""
        self.cursor, self.seen = "", []
        self.deadline = time.monotonic() + 300

    def credentials(self, saved):
        self.host = trusted_host(saved.get("baseurl") or "https://" + HOST)
        self.token, self.bot, self.user = (saved[k] for k in ("bot_token", "ilink_bot_id", "ilink_user_id"))
        if not all(isinstance(v, str) and v.strip() for v in (self.token, self.bot, self.user)):
            raise ValueError("incomplete credentials")

    def save(self):
        # Keep the token out of the web database, exports, logs and API responses.
        with self.channel.lock:
            if self.stop.is_set() or not self.paired:
                return
            f = self.channel.file(self.account)
            data = dict(binding=self.binding, baseurl="https://" + self.host, bot_token=self.token, ilink_bot_id=self.bot,
                        ilink_user_id=self.user, cursor=self.cursor, seen=self.seen)
            temp = tempfile.NamedTemporaryFile(dir=f.parent, mode="w", delete=False, encoding="utf-8")
            try:
                with temp:
                    json.dump(data, temp)
                os.replace(temp.name, f)
            finally:
                Path(temp.name).unlink(missing_ok=True)

    def bind(self):
        r = request(HOST, "get_bot_qrcode", {"local_token_list": []}, timeout=15)
        if not r.get("qrcode"):
            raise ValueError("missing QR identifier")
        self.qr = qr_image(r["qrcode_img_content"])
        self.state = "scan"
        host = HOST
        while not self.stop.wait(0.8) and time.monotonic() < self.deadline:
            if self.state == "pin":
                continue
            query = {"qrcode": r["qrcode"]}
            if self.pin:
                query["verify_code"] = self.pin
            try:
                status = request(host, "get_qrcode_status", query)
            except (TimeoutError, http.client.RemoteDisconnected):
                continue
            state = status.get("status", "wait")
            if "need_verifycode" in state:
                self.issue = "数字不匹配，请按手机提示重新输入。" if self.pin else ""
                self.pin, self.state = "", "pin"
            elif state == "scaned_but_redirect":
                host = trusted_host("https://" + status["redirect_host"])
            elif state == "scaned":
                self.pin, self.state, self.issue = "", "scanned", ""
            elif state == "confirmed":
                with self.channel.lock:
                    if self.stop.is_set():
                        return False
                    self.credentials(status)
                    for other in self.channel.links.values():
                        if (other is not self and (other.paired or other.state == "verify")
                                and (other.user == self.user or other.bot == self.bot)):
                            self.state = "duplicate"
                            return False
                    self.code = f"{secrets.randbelow(1000000):06d}"
                    self.deadline = time.monotonic() + 300
                    self.qr, self.pin, self.issue, self.state = "", "", "", "verify"
                    return True
            elif state != "wait":
                self.state = "expired" if state in ("expired", "verify_code_blocked") else "failed"
                return False
        self.state = "expired"
        return False

    def reply(self, context, text):
        if self.stop.is_set():
            return
        msg = dict(from_user_id="", to_user_id=self.user, client_id="pm-" + secrets.token_hex(12),
                   message_type=2, message_state=2, context_token=context,
                   item_list=[{"type": 1, "text_item": {"text": text}}])
        request(self.host, "sendmessage", {"msg": msg}, self.token, 15)

    def receive(self, msg):
        if (self.stop.is_set() or not isinstance(msg, dict) or msg.get("message_type") != 1
                or msg.get("group_id") or msg.get("from_user_id") != self.user or msg.get("delete_time_ms")
                or (msg.get("to_user_id") and msg["to_user_id"] != self.bot) or not msg.get("context_token")):
            return
        mid = str(msg.get("message_id") or msg.get("client_id") or msg.get("seq") or "")
        if not mid or mid in self.seen:
            return
        self.seen = (self.seen + [mid])[-256:]
        items = msg.get("item_list") or []
        if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
            return
        text = "\n".join(str((i.get("text_item") or {}).get("text") or "")
                         for i in items if i.get("type") == 1).strip()
        self.last = store.stamp(time.time())
        self.issue = ""
        if not self.paired:
            if time.monotonic() >= self.deadline or text != self.code:
                self.attempts += 1
                if self.attempts >= 5:
                    raise Expired()
                self.issue = "请向微信 ClawBot 发送这里显示的六位配对码。"
                return
            with self.channel.lock:
                if self.stop.is_set():
                    return
                self.binding = secrets.token_hex(16)
                with store.connect(self.channel.path) as db:
                    store.put(db, "clawbot_" + self.account, self.binding)
                self.paired = True
                self.save()
                self.code, self.state = "", "online"
            store.log(self.channel.path, "system", "普通微信绑定成功", store.account_name(self.channel.path, self.account),
                      via="普通微信")
            out = "PairMemory 已连接。可以直接用文字提问，或发送 #编号 看原话。"
        else:
            self.save()  # Claim before calling the model, including across restarts.
            if self.stop.is_set():
                return
            if not text or any(i.get("type") != 1 for i in items):
                out = "普通微信入口暂时只处理文字。图片请发到企业微信或网页。"
            else:
                try:
                    out = answer(self.channel.path, self.account, text)
                except Exception:
                    out = "PairMemory 暂时没能回答，请稍后再试或在网页检查模型服务。"
        try:
            self.reply(msg["context_token"], out)
        except (OSError, http.client.HTTPException, ValueError):
            self.issue = "回复未能送达，请检查连接后重新提问。"

    def poll(self):
        delay, timeout = 2, 40
        while not self.stop.is_set():
            if not self.paired and time.monotonic() >= self.deadline:
                raise Expired()
            try:
                data = request(self.host, "getupdates", {"get_updates_buf": self.cursor}, self.token, timeout)
            except (OSError, http.client.HTTPException, ValueError):
                if self.paired:
                    self.state = "retry"
                else:
                    self.issue = "微信连接暂时中断，正在重新连接。"
                self.stop.wait(delay)
                delay = min(delay * 2, 60)
                continue
            delay = 2
            if self.paired:
                self.state = "online"
            if isinstance(data.get("longpolling_timeout_ms"), int):
                timeout = max(10, min(65, data["longpolling_timeout_ms"] / 1000 + 5))
            for msg in data.get("msgs") or []:
                if self.stop.is_set():
                    return
                self.receive(msg)
            cursor = data.get("get_updates_buf")
            if cursor and cursor != self.cursor:
                self.cursor = cursor
                self.save()
            self.stop.wait(0.3)

    def run(self):
        try:
            if self.paired or self.bind():
                self.poll()
        except Expired:
            self.state = "invalid" if self.paired else "expired"
        except (OSError, http.client.HTTPException):
            self.state = "invalid" if self.paired else "failed"
            self.issue = "无法保存微信连接，请检查数据目录权限。" if self.paired else "微信接口连接失败，请检查 NAS 网络。"
        except Exception:
            self.state = "invalid" if self.paired else "failed"
            self.issue = "未能处理返回的数据，请检查微信版本或重新绑定。"
        finally:
            if self.state in ("invalid",) and not self.stop.is_set():
                store.log(self.channel.path, "system", "普通微信连接失效",
                          store.account_name(self.channel.path, self.account), self.issue, ok=False, via="普通微信")
            self.qr = self.pin = self.code = self.token = ""
