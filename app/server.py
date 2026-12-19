"""Home-network web service for the two accounts. Python standard library only.

Environment:
  PM_DB      database file, default /data/pairmemory.sqlite
  PM_PORT    listening port inside the container, default 8765
  PM_*_KEY   API keys, referenced by name from the admin page; never stored in the database
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
import urllib.parse

import brain as b
import clawbot
import store as s
import wechat as wx

HERE = Path(__file__).resolve().parent
DB = Path(os.environ.get("PM_DB", "/data/pairmemory.sqlite"))
claw = clawbot.Channel(DB)
PORT = int(os.environ.get("PM_PORT", "8765"))
MEDIA_ROOT = Path(os.environ.get("PM_MEDIA", "/import"))
TYPES = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif", "webp": "image/webp",
         "bmp": "image/bmp", "mp4": "video/mp4", "mov": "video/quicktime", "m4v": "video/mp4", "wav": "audio/wav",
         "mp3": "audio/mpeg", "m4a": "audio/mp4", "aac": "audio/aac", "ogg": "audio/ogg", "pdf": "application/pdf"}
SESSION_DAYS = 30
STATIC = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/app.css": ("app.css", "text/css")}
ACCOUNTS = """
CREATE TABLE IF NOT EXISTS accounts(id TEXT PRIMARY KEY, name TEXT NOT NULL, pw TEXT NOT NULL,
 admin INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, account TEXT NOT NULL, created INTEGER NOT NULL);
"""
failures = {}
fail_lock = threading.Lock()   # separate from lock, so a long import never holds up sign-ins
lock = threading.Lock()
_dummy = []


def dummy_hash():
    if not _dummy:
        _dummy.append(hash_pw(secrets.token_hex(16)))
    return _dummy[0]
wake = threading.Event()
SETUP = {"code": "", "root": ""}


def hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(16)
    return salt + "$" + hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 300_000).hex()


def pw_ok(pw, stored):
    salt = stored.split("$")[0]
    return hmac.compare_digest(hash_pw(pw, salt), stored)


_FINGERPRINTS = {}


def imported_as(f, st):
    """When this exact file was imported before (same bytes), else None. Hashes are cached per size/mtime."""
    key = (f.name, st.st_size, st.st_mtime_ns)
    if key not in _FINGERPRINTS:
        if st.st_size > 64 * 1024 * 1024:
            return None
        h = hashlib.sha256()
        with open(f, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        _FINGERPRINTS[key] = h.hexdigest()
    with s.connect(DB) as db:
        r = db.execute("SELECT created, added FROM imports WHERE fingerprint=?", (_FINGERPRINTS[key],)).fetchone()
    return dict(when=s.stamp(r["created"])[:16], added=r["added"]) if r else None


def token_key(token):
    return hashlib.sha256(token.encode()).hexdigest()


def init():
    DB.parent.mkdir(parents=True, exist_ok=True)
    b.init(DB)
    wx.init(DB)
    with s.connect(DB) as db:
        db.executescript(ACCOUNTS)
        empty = not db.execute("SELECT 1 FROM accounts").fetchone()
        has_root = db.execute("SELECT 1 FROM accounts WHERE id='root'").fetchone()
        # A restart cuts off the job that was in flight; let the worker retry it with the same provider.
        db.execute("UPDATE jobs SET status='failed' WHERE status='running'")
        db.execute("INSERT OR IGNORE INTO settings VALUES ('digest_mode', 'manual')")
    if empty:
        SETUP["code"] = secrets.token_hex(4).upper()
        print(f"[pairmemory] 首次设置码：{SETUP['code']}（只在本次启动有效）", flush=True)
    elif not has_root:
        SETUP["root"] = secrets.token_hex(4).upper()
        print(f"[pairmemory] root 超级管理员设置码：{SETUP['root']}（只在本次启动有效）", flush=True)


def worker():
    """Digest new records for the current provider: always in auto mode, otherwise after 'update memories'.

    Stops on failure and waits for the root account or 10 minutes.
    """
    while True:
        wait = 60
        try:
            with s.connect(DB) as db:
                paused = s.setting(db, "paused") == "1"
                go = s.setting(db, "digest_mode") == "auto" or s.setting(db, "digest_now") == "1"
            if not paused and go:
                batches = 0
                while True:
                    r = b.work(DB)
                    if r is None:
                        with s.connect(DB) as db:
                            left = b.budget_left(db)
                            if left > 0:   # finished; at the cap, carry on when the window moves
                                s.put(db, "digest_now", "0")
                        if batches:
                            s.log(DB, "system", "记忆整理完成" if left > 0 else "记忆整理到达每日上限",
                                  detail=f"本轮 {batches} 批")
                        break
                    if r["status"] == "failed":
                        with s.connect(DB) as db:
                            s.put(db, "worker_error", time.strftime("%Y-%m-%d %H:%M ") + r.get("error", ""))
                        s.log(DB, "system", "记忆整理失败", detail=str(r.get("error", ""))[:200], ok=False)
                        wait = 600
                        break
                    batches += 1
        except Exception as e:  # noqa: BLE001  keep the service alive, show the problem on the admin page
            with s.connect(DB) as db:
                s.put(db, "worker_error", time.strftime("%Y-%m-%d %H:%M ") + type(e).__name__)
            s.log(DB, "system", "记忆整理出错", detail=type(e).__name__, ok=False)
            wait = 600
        wake.wait(wait)
        wake.clear()


def names_of(db):
    return {r["id"]: r["name"] for r in db.execute("SELECT id, name FROM accounts")}


def my_speaker(db, account):
    """Which of the two chat speakers this account is, for left and right bubbles."""
    chosen = s.setting(db, "speaker_" + account)
    people = s.speakers(db)
    if chosen in people:
        return chosen
    if account == "b" and len(people) == 2:
        return people[1] if s.setting(db, "speaker_a") != people[1] else people[0]
    return people[0] if people else ""


def annotate(data):
    """Mark quotes that have a picture, video, voice or file behind them."""
    lists = [data.get(k) for k in ("hits", "quotes", "records") if isinstance(data, dict) and isinstance(data.get(k), list)]
    ids = [e["id"] for lst in lists for e in lst if isinstance(e, dict) and "id" in e]
    if not ids:
        return data
    with s.connect(DB) as db:
        found = dict(db.execute(f"SELECT record, path FROM media WHERE record IN ({','.join('?' * len(ids))})", ids))
    for lst in lists:
        for e in lst:
            p = found.get(e.get("id"))
            if p:
                ext = p.rsplit(".", 1)[-1].lower()
                kind = TYPES.get(ext, "file").split("/")[0]
                e["media"] = kind if kind in ("image", "video", "audio") else "file"
                if e["media"] == "file":
                    e["fname"] = p.rsplit("/", 1)[-1][-80:]
    return data


def device(ua):
    """A short, human label for the browser: no full user-agent string is kept."""
    ua = ua or ""
    os_name = next((n for k, n in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "安卓"), ("Windows", "Windows"),
                                   ("Mac OS", "Mac"), ("Linux", "Linux")) if k in ua), "")
    app = next((n for k, n in (("MicroMessenger", "微信内置浏览器"), ("wxwork", "企业微信内置浏览器"), ("Edg/", "Edge"),
                               ("Firefox", "Firefox"), ("Chrome", "Chrome"), ("Safari", "Safari")) if k in ua), "")
    return " · ".join(x for x in (os_name, app) if x) or "未知设备"


def reset_open():
    """True while a fresh (under 30 minutes) 'reset-password' file or folder sits in the data folder."""
    flag = DB.parent / "reset-password"
    try:
        return flag.stat().st_mtime >= time.time() - 1800
    except OSError:
        return False


class Handler(BaseHTTPRequestHandler):
    server_version = "PairMemory"
    sys_version = ""
    timeout = 120   # a connection that sends nothing for 2 minutes is dropped

    def log_message(self, fmt, *args):  # no query strings or bodies in logs
        sys.stdout.write(f"[http] {self.command} {self.path.split('?')[0]} {args[1] if len(args) > 1 else ''}\n")

    def send(self, code, data, ctype="application/json; charset=utf-8", headers=()):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; form-action 'none'")
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def fail(self, code, msg):
        self.send(code, {"error": msg})

    def origin(self):
        """(ip, via). Requests through the Cloudflare tunnel carry CF-Connecting-IP; the rest come from the LAN."""
        cf = (self.headers.get("CF-Connecting-IP") or "").strip()
        if cf:
            return cf[:64], "外网"
        return self.client_address[0], "内网"

    def log(self, kind, action, who="", detail="", ok=True):
        ip, via = self.origin()
        s.log(DB, kind, action, who, detail, ok, ip, via)

    def account(self):
        cookie = self.headers.get("Cookie", "")
        token = next((p.split("=", 1)[1] for p in cookie.split("; ") if p.startswith("pm=")), "")
        if not token:
            return None
        with s.connect(DB) as db:
            row = db.execute("SELECT a.id, a.name, a.admin, se.created FROM sessions se JOIN accounts a "
                             "ON a.id=se.account WHERE se.token=?", (token_key(token),)).fetchone()
        if not row or row["created"] < time.time() - SESSION_DAYS * 86400:
            return None
        return dict(id=row["id"], name=row["name"], root=row["id"] == "root", token=token)

    def body(self, limit=1 << 20):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise s.Problem("内容长度不对。") from None
        if n < 0:
            raise s.Problem("内容长度不对。")
        if n > limit:
            raise s.Problem("内容过大。")
        return self.rfile.read(n)

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        if u.path in STATIC:
            name, ctype = STATIC[u.path]
            return self.send(200, (HERE / name).read_bytes(), ctype + "; charset=utf-8")
        if u.path == "/favicon.ico":
            return self.send(204, b"", "image/x-icon")
        q = dict(urllib.parse.parse_qsl(u.query))
        me = self.account()
        if u.path == "/api/me":
            me = me and {k: me[k] for k in ("id", "name", "root")}
            return self.send(200, {"me": me, "setup": bool(SETUP["code"]), "root_setup": bool(SETUP["root"]),
                                   "root_reset": not me and reset_open()})
        if not me:
            return self.fail(401, "请先登录。")
        if u.path == "/api/media":
            try:
                return self.media(q)
            except (ValueError, OSError):
                return self.fail(404, "找不到这个文件。")
        if u.path == "/api/ask-image":
            return self.ask_image(q.get("n", ""), me)
        try:
            return self.send(200, annotate(self.get_api(u.path, q, me)))
        except KeyError:
            return self.fail(404, "没有这个地址。")
        except s.Problem as e:
            return self.fail(400, str(e))
        except ValueError:
            return self.fail(400, "参数格式不对。")

    def ask_image(self, name, me):
        """A picture attached to a question: only its asker and root can open it."""
        if not s.IMAGE_NAME.fullmatch(name):
            return self.fail(404, "找不到这张图片。")
        with s.connect(DB) as db:
            sql = "SELECT 1 FROM posts WHERE instr(images, ?) > 0" + ("" if me["root"] else " AND scope=?")
            ok = db.execute(sql, (f'"{name}"',) if me["root"] else (f'"{name}"', me["id"])).fetchone()
        target = s.image_dir(DB) / name
        if not ok or not target.is_file():
            return self.fail(404, "找不到这张图片。")
        ext = name.rsplit(".", 1)[1]
        ctype = {v: k for k, v in s.IMAGE_TYPES.items()}[ext]
        return self.send(200, target.read_bytes(), ctype)

    def media(self, q):
        with s.connect(DB) as db:
            row = db.execute("SELECT path FROM media WHERE record=?", (int(q.get("id", 0)),)).fetchone()
        root = MEDIA_ROOT.resolve()
        target = (root / row["path"]).resolve() if row else None
        if not target or root not in target.parents or not target.is_file():
            return self.fail(404, "找不到这个文件。")
        ext = target.suffix.lower().lstrip(".")
        ctype = TYPES.get(ext, "application/octet-stream")
        size = target.stat().st_size
        start, end, code = 0, size - 1, 200
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if m and size:
            if m.group(1):
                start, end = int(m.group(1)), min(int(m.group(2) or size - 1), size - 1)
            elif m.group(2):
                start = max(0, size - int(m.group(2)))
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            code = 206
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "private, max-age=86400")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; sandbox")
        if ctype == "application/octet-stream" or ext == "pdf":
            self.send_header("Content-Disposition", "attachment" if ctype == "application/octet-stream" else "inline")
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with open(target, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(1 << 20, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)

    def get_api(self, path, q, me):
        page = max(1, min(10000, int(q.get("page") or 1)))
        if path == "/api/me/clawbot" and not me["root"]:
            if q.get("owner", me["id"]) != me["id"]:
                raise s.Problem("登录账号已切换，请刷新页面。")
            return claw.info(me["id"], owner=True)
        if path == "/api/home":
            snap = s.snapshot(DB, me["id"])
            st = b.status(DB)
            with s.connect(DB) as db:
                imports = [dict(r) for r in db.execute(
                    "SELECT created, added, duplicates, skipped, first, last FROM imports ORDER BY id DESC LIMIT 12")]
                ov = s.overview(db)
                speakers = s.speakers(db)
                mine = my_speaker(db, "a" if me["root"] else me["id"])
                mode = s.setting(db, "digest_mode")
            for r in imports:
                for k in ("created", "first", "last"):
                    r[k] = s.stamp(r[k]) if r[k] else ""
            return dict(me={k: me[k] for k in ("id", "name", "root")}, stats=snap["stats"], overview=ov,
                        posts=snap["posts"], imports=imports, speakers=speakers, my_speaker=mine,
                        cats=s.CATS, digest_mode=mode,
                        status={k: st[k] for k in ("provider", "local_only", "held", "waiting")})
        if path == "/api/find":
            per = 40
            with s.connect(DB) as db:
                hits = s.search(db, q.get("q", ""), q.get("cat", ""), q.get("from", ""), q.get("to", ""),
                                q.get("speaker", ""), q.get("order", "latest"), per + 1, (page - 1) * per)
            return {"hits": hits[:per], "more": len(hits) > per, "page": page}
        if path == "/api/calendar":
            month = q.get("month", "")
            if not re.fullmatch(r"\d{4}-\d{2}", month):
                raise s.Problem("月份格式应为 2023-05。")
            y, m = map(int, month.split("-"))
            end = f"{y + (m == 12):04d}-{m % 12 + 1:02d}-01"
            with s.connect(DB) as db:
                rows = s.counts(db, "", month + "-01", end, "", "day")
            return {"days": {k: n for k, n in rows if k.startswith(month)}}
        if path == "/api/context":
            around = int(q["id"])
            before = max(0, min(200, int(q.get("before", 25))))
            after = max(0, min(200, int(q.get("after", 25))))
            with s.connect(DB) as db:
                r = db.execute("SELECT * FROM records WHERE id=?", (around,)).fetchone()
                if not r:
                    raise s.Problem("没有这条记录。")
                up = db.execute("SELECT * FROM records WHERE kind=? AND (ts,id)<(?,?) ORDER BY ts DESC, id DESC LIMIT ?",
                                (r["kind"], r["ts"], r["id"], before)).fetchall()
                down = db.execute("SELECT * FROM records WHERE kind=? AND (ts,id)>(?,?) ORDER BY ts, id LIMIT ?",
                                  (r["kind"], r["ts"], r["id"], after)).fetchall()
                rows = up[::-1] + [r] + list(down)
            return {"focus": r["id"], "hits": [dict(s.evidence(x), cat=x["cat"] or "text") for x in rows],
                    "top": len(up) < before, "bottom": len(down) < after}
        if path == "/api/records":
            ids = [int(x) for x in q.get("ids", "").split(",") if x.isdigit()][:60]
            with s.connect(DB) as db:
                rows = db.execute(f"SELECT * FROM records WHERE id IN ({','.join('?' * len(ids))})", ids) if ids else []
                return {"records": [s.evidence(x) for x in rows]}
        if path == "/api/notes":
            scope = q.get("scope", "")
            if me["root"] and scope == "all":
                with s.connect(DB) as db:
                    scopes = ["both"] + [k for k in names_of(db)]
            else:
                scopes = ["both", me["id"]]
            with s.connect(DB) as db:
                out = s.list_notes(db, scopes, q.get("q", "")[:100], q.get("who", ""), page, 30, q.get("order", "event"),
                                   q.get("date", ""))
                names = names_of(db)
            for n in out["notes"]:
                n["owner"] = "共同" if n["scope"] == "both" else ("仅自己" if n["scope"] == me["id"]
                                                                 else "仅" + names.get(n["scope"], n["scope"]))
                n["by"] = "AI" if n["who"] == "AI" else names.get(n["who"], n["who"])
            return out
        if path == "/api/nas-files":
            return {"files": self.nas_files()}
        if not me["root"]:
            raise s.Problem("只有 root 账户可以查看。")
        if path == "/api/admin":
            return self.admin_info()
        if path == "/api/admin/logs":
            return s.events(DB, q.get("kind", ""), q.get("q", ""), q.get("failed") == "1",
                            int(q["before"]) if q.get("before", "").isdigit() else 0)
        if path == "/api/admin/import-check":
            return s.import_check(DB)
        if path == "/api/posts":
            with s.connect(DB) as db:
                rows = [dict(r) for r in db.execute(
                    "SELECT id, role, body, created, refs, origin, images FROM posts WHERE scope=? ORDER BY id DESC LIMIT ? OFFSET ?",
                    (q.get("scope", ""), 60, (page - 1) * 60))]
            for r in rows:
                r["when"] = s.stamp(r.pop("created")) if r["created"] else ""
                r["refs"] = json.loads(r["refs"])
                r["images"] = json.loads(r["images"] or "[]")
            return {"posts": rows[::-1], "page": page}
        raise KeyError(path)

    def clear_info(self):
        with s.connect(DB) as db:
            people = [r[0] for r in db.execute("SELECT id FROM accounts WHERE id<>'root' ORDER BY id")]
            return s.clear_counts(db, people)

    def clean_up(self, what, d):
        """Root only, cannot be undone: delete Q&A and memories of any account."""
        with s.connect(DB) as db:
            people = [r[0] for r in db.execute("SELECT id FROM accounts WHERE id<>'root'")]
        scope = str(d.get("scope", ""))
        if what in ("qa", "qa-all", "notes-all") and scope not in people + (["both"] if what == "notes-all" else []):
            raise s.Problem("没有这个账号。")
        with lock:
            if what == "qa":
                return {"count": s.delete_qa(DB, scope, int(d.get("id", 0)))}
            if what == "qa-all":
                return {"count": s.clear_qa(DB, scope)}
            if what == "note":
                return {"count": s.delete_note(DB, int(d.get("id", 0)))}
            if what == "notes-all":
                who = str(d.get("who", ""))
                if who not in ("", "ai", "manual"):
                    raise s.Problem("类型不对。")
                return {"count": s.clear_notes(DB, scope, who)}
        raise KeyError(what)

    def nas_files(self):
        """ChatLab files placed at the top of the NAS export folder (mounted read-only).
        Files moved into a subfolder (e.g. 已导入/) are not listed; Weport's manifest is not a chat file."""
        root = MEDIA_ROOT
        if not root.is_dir():
            return []
        out = []
        for f in sorted(root.iterdir()):
            if (not f.is_file() or f.suffix.lower() not in (".json", ".jsonl") or f.name.startswith(".")
                    or f.name.lower() == "export-manifest.json"):
                continue
            st = f.stat()
            out.append(dict(name=f.name, size=st.st_size, modified=s.stamp(int(st.st_mtime)),
                            imported=imported_as(f, st)))
        out.sort(key=lambda x: (bool(x["imported"]), x["name"]))
        return out[:50]

    def admin_info(self):
        st = b.status(DB)
        with s.connect(DB) as db:
            db.execute("BEGIN")
            ep = b.current(db)
            ask_model, digest_model = b.models_of(db, ep) if ep else ("", "")
            settings = {k: s.setting(db, k) for k in ("ask_effort", "digest_effort", "paused", "worker_error", "daily_calls", "digest_mode",
                                                      "digest_now", "hold_days")}
            settings["daily_calls"] = settings["daily_calls"] or str(b.DAILY_CALLS)
            left = b.budget_left(db)
            accounts = [dict(id=r["id"], name=r["name"], speaker=s.setting(db, "speaker_" + r["id"]))
                        for r in db.execute("SELECT id, name FROM accounts ORDER BY id")]
            jobs = dict(db.execute("SELECT status, count(*) FROM jobs GROUP BY status").fetchall())
            grants = [dict(r) for r in db.execute(
                "SELECT g.id, g.count, g.reason, g.created, a.name who FROM grants g LEFT JOIN accounts a ON a.id=g.who "
                "ORDER BY g.id DESC LIMIT 10")]
            notes = dict(db.execute("SELECT CASE WHEN who='AI' THEN 'ai' ELSE 'manual' END, count(*) FROM notes "
                                    "WHERE active=1 GROUP BY 1").fetchall())
            env = {k: bool(os.environ.get(k)) for k in sorted({p["key_ref"] for p in b.PRESETS.values()})}
        preset = next((k for k, p in b.PRESETS.items() if b.same_service(ep, p)), "")
        name = ep["name"] if ep else ""
        if preset == "codex":
            name = b.PRESETS[preset]["name"]
        for g in grants:
            g["created"] = s.stamp(g["created"])
        for w in st["switches"]:
            w["started"] = s.stamp(w["started"])
        return dict(status=st, usage=b.usage(DB), settings=settings, budget_left=left, accounts=accounts,
                    jobs=jobs, grants=grants, notes=notes, keys=env, proxy=bool(os.environ.get("PM_PROXY")),
                    current=dict(preset=preset, name=name, ask_model=ask_model,
                                 digest_model=digest_model),
                    presets=[dict(id=k, name=p["name"], key_ref=p["key_ref"], base=p["base"]) for k, p in b.PRESETS.items()],
                    catalog=b.CATALOG, wx=wx.admin_info(DB), clear=self.clear_info(),
                    clawbot={account: claw.info(account) for account in clawbot.ACCOUNTS})

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        if self.headers.get("X-PM") != "1":   # blocks cross-site form posts
            return self.fail(403, "请求来源不对。")
        ip = self.origin()[0]   # behind the tunnel every visitor would otherwise share cloudflared's address
        try:
            if path == "/api/setup":
                return self.first_setup(json.loads(self.body()), ip)
            if path == "/api/root-setup":
                return self.root_setup(json.loads(self.body()), ip)
            if path == "/api/reset":
                return self.reset(json.loads(self.body()), ip)
            if path == "/api/login":
                return self.login(json.loads(self.body()), ip)
            me = self.account()
            if not me:
                return self.fail(401, "请先登录。")
            if path == "/api/logout":
                self.log("login", "退出登录", me["name"], device(self.headers.get("User-Agent")))
                with s.connect(DB) as db:
                    db.execute("DELETE FROM sessions WHERE token=?", (token_key(me["token"]),))
                return self.send(200, {"ok": True}, headers=[("Set-Cookie", "pm=; Max-Age=0; Path=/")])
            if path == "/api/import":
                name = urllib.parse.unquote(self.headers.get("X-Name", ""))
                return self.send(200, self.do_import(self.body(64 * 1024 * 1024), name, me))
            if path == "/api/import-nas":
                name = str(json.loads(self.body()).get("name", ""))
                if name not in {f["name"] for f in self.nas_files()}:
                    raise s.Problem("NAS 导出文件夹里没有这个文件。")
                target = MEDIA_ROOT / name
                if target.stat().st_size > 64 * 1024 * 1024:
                    raise s.Problem("单份请控制在 64 MiB 内，可按时间拆分导出。")
                return self.send(200, self.do_import(target.read_bytes(), name, me))
            limit = 40 * 1024 * 1024 if path == "/api/ask" else 1 << 20   # a question may carry pictures
            data = json.loads(self.body(limit) or b"{}")
            return self.send(200, annotate(self.post_api(path, data, me)))
        except KeyError:
            return self.fail(404, "没有这个地址。")
        except (s.Problem, ValueError) as e:
            return self.fail(400, str(e) if isinstance(e, s.Problem) else "格式不对。")

    def do_import(self, raw, name, me):
        suffix = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        try:
            with lock:
                r = s.ingest(DB, raw, suffix)
        except (s.Problem, ValueError) as e:
            self.log("op", "导入聊天记录", me["name"], f"{name[:80]} · 失败：{str(e)[:120]}", ok=False)
            raise
        self.log("op", "导入聊天记录", me["name"], f"{name[:80]} · 新增 {r.get('added', 0)}，重复 {r.get('duplicates', 0)}"
                 + (f"，不同版本 {r['differ']}" if r.get("differ") else ""))
        with s.connect(DB) as db:
            held = db.execute("SELECT count(*) FROM stamps WHERE held=1").fetchone()[0]
            pending = db.execute("SELECT count(*) FROM records WHERE processed=0 AND kind='chat'").fetchone()[0]
        for k in ("first", "last", "new_first", "new_last", "dup_first", "dup_last"):
            if k in r:
                r[k] = s.stamp(r[k])[:10] if r[k] else ""
        return dict(r, held=held, pending=pending)

    def root_setup(self, d, ip):
        """Create the root account once (code from the container log) and make the two people normal users."""
        if not SETUP["root"] or not self.throttle(ip):
            return self.fail(403, "root 已经设置过，或尝试次数过多。")
        if not hmac.compare_digest(str(d.get("code", "")).upper(), SETUP["root"]):
            self.throttle(ip, failed=True)
            return self.fail(403, "设置码不对，请在容器日志里查看 root 设置码。")
        pw = str(d.get("password", ""))
        if len(pw) < 10:
            return self.fail(400, "root 密码至少 10 位。")
        with s.connect(DB) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM accounts WHERE id='root'").fetchone():
                return self.fail(403, "root 已经设置过。")
            if db.execute("SELECT 1 FROM accounts WHERE name='root'").fetchone():
                return self.fail(400, "已有名为 root 的普通账号，请先改名。")
            db.execute("INSERT INTO accounts VALUES('root','root',?,1)", (hash_pw(pw),))
            db.execute("UPDATE accounts SET admin=0 WHERE id<>'root'")
        SETUP["root"] = ""
        print("[pairmemory] root 账户已创建，两个人的账号已改为普通账户", flush=True)
        self.log("op", "创建 root 账户", "root")
        return self.send(200, {"ok": True})

    def first_setup(self, d, ip):
        if not SETUP["code"] or not self.throttle(ip):
            return self.fail(403, "已经设置过，或尝试次数过多。")
        if not hmac.compare_digest(str(d.get("code", "")).upper(), SETUP["code"]):
            self.throttle(ip, failed=True)
            return self.fail(403, "设置码不对，请在容器日志里查看。")
        people = d.get("people") or []
        if len(people) != 2 or any(len(str(p.get("password", ""))) < 8 or not str(p.get("name", "")).strip()
                                   for p in people):
            return self.fail(400, "需要两个账号，每个密码至少 8 位。")
        if str(people[0]["name"]).strip() == str(people[1]["name"]).strip():
            return self.fail(400, "两个人的名字不能相同。")
        root_pw = str(d.get("root_password", ""))
        if len(root_pw) < 10:
            return self.fail(400, "root 密码至少 10 位。")
        if "root" in (str(people[0]["name"]).strip(), str(people[1]["name"]).strip()):
            return self.fail(400, "root 是超级管理员的登录名，请给两个人换个名字。")
        with s.connect(DB) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM accounts").fetchone():
                return self.fail(403, "已经设置过。")
            for i, p in enumerate(people):
                db.execute("INSERT INTO accounts VALUES(?,?,?,0)",
                           ("ab"[i], str(p["name"]).strip()[:20], hash_pw(str(p["password"]))))
            db.execute("INSERT INTO accounts VALUES('root','root',?,1)", (hash_pw(root_pw),))
        SETUP["code"] = SETUP["root"] = ""
        self.log("op", "首次设置", "", "创建两个账号和 root")
        return self.send(200, {"ok": True})

    def throttle(self, ip, failed=False, limit=5):
        """At most `limit` failures per 10 minutes for one key: an address, or 'name:' plus an account name."""
        now = time.time()
        with fail_lock:
            recent = [t for t in failures.get(ip, []) if t > now - 600]
            if failed:
                recent.append(now)
            failures[ip] = recent
            return len(recent) < limit

    def reset(self, d, ip):
        """Forgotten root password: whoever can create 'reset-password' in the NAS data folder may set a new one.
        Only root is reset this way; root resets the two people's passwords on the 管理 page."""
        if not self.throttle(ip):
            return self.fail(429, "尝试次数过多，请 10 分钟后再试。")
        if not reset_open():
            self.throttle(ip, failed=True)
            self.log("login", "重设 root 密码", "root", "没有有效的 reset-password", ok=False)
            return self.fail(403, "现在不能这样重设密码。")
        new_pw = str(d.get("password", ""))
        if len(new_pw) < 10:
            return self.fail(400, "root 密码至少 10 位。")
        with s.connect(DB) as db:
            if not db.execute("SELECT 1 FROM accounts WHERE id='root'").fetchone():
                return self.fail(403, "还没有 root 账户。")
            db.execute("UPDATE accounts SET pw=? WHERE id='root'", (hash_pw(new_pw),))
            db.execute("DELETE FROM sessions WHERE account='root'")
        flag = DB.parent / "reset-password"
        try:
            flag.rmdir() if flag.is_dir() else flag.unlink()
        except OSError:
            pass
        print("[pairmemory] 已通过 reset-password 重设 root 密码", flush=True)
        self.log("login", "重设 root 密码", "root", "通过 reset-password 文件")
        return self.send(200, {"ok": True})

    def login(self, d, ip):
        name = str(d.get("name", "")).strip()
        dev = device(self.headers.get("User-Agent"))
        if not self.throttle(ip):
            self.log("login", "登录", name, f"尝试次数过多，被暂时拦下 · {dev}", ok=False)
            return self.fail(429, "尝试次数过多，请 10 分钟后再试。")
        if not self.throttle("name:" + name, limit=10):   # many addresses guessing one account
            self.log("login", "登录", name, f"这个名字失败太多次，被暂时锁定 · {dev}", ok=False)
            return self.fail(429, "尝试次数过多，请 10 分钟后再试。")
        with s.connect(DB) as db:
            row = db.execute("SELECT * FROM accounts WHERE name=?", (name,)).fetchone()
        # Always hash once, so a wrong name takes as long as a wrong password.
        good = pw_ok(str(d.get("password", "")), row["pw"] if row else dummy_hash())
        if not row or not good:
            self.throttle(ip, failed=True)
            self.throttle("name:" + name, failed=True, limit=10)
            self.log("login", "登录", name, ("密码不对" if row else "没有这个名字") + f" · {dev}", ok=False)
            return self.fail(403, "名字或密码不对。")
        self.log("login", "登录", row["name"], dev)
        token = secrets.token_urlsafe(32)
        with s.connect(DB) as db:
            db.execute("DELETE FROM sessions WHERE created<?", (int(time.time()) - SESSION_DAYS * 86400,))
            db.execute("INSERT INTO sessions VALUES(?,?,?)", (token_key(token), row["id"], int(time.time())))
        cookie = f"pm={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={SESSION_DAYS * 86400}"
        if self.headers.get("X-Forwarded-Proto", "").lower() == "https" or self.headers.get("CF-Connecting-IP"):
            cookie += "; Secure"   # over the HTTPS tunnel; plain http on the LAN keeps working
        return self.send(200, {"ok": True}, headers=[("Set-Cookie", cookie)])

    OPS = {
        "/api/password": "修改自己的密码", "/api/me/speaker": "设置「我在聊天记录里是」",
        "/api/admin/models": "更换模型", "/api/admin/test": "测试模型连接", "/api/admin/switch": "切换模型服务",
        "/api/admin/clawbot/unbind": "解绑某人的普通微信", "/api/admin/wx/reconnect": "企业微信重新连接",
        "/api/admin/wx/person": "企业微信成员对应账号", "/api/admin/wx/chat": "企业微信群开关",
        "/api/admin/grant": "授权整理", "/api/admin/redigest": "重新整理最近一次导入",
        "/api/admin/release": "更新记忆", "/api/admin/password": "重设某人的密码", "/api/admin/settings": "修改整理设置",
        "/api/admin/clear/qa": "删除一条问答", "/api/admin/clear/qa-all": "清空问答",
        "/api/admin/clear/note": "删除一条记忆", "/api/admin/clear/notes-all": "清空记忆",
    }

    def post_api(self, path, d, me):
        """Run one action and write it to the log: who, what and counts, never chat or memory text."""
        if path == "/api/ask":
            n = len(d.get("images") or []) if isinstance(d, dict) else 0
            q = str(d.get("q", "")) if isinstance(d, dict) else ""
            try:
                out = self._post_api(path, d, me)
            except (s.Problem, ValueError, KeyError) as e:
                self.log("ask", "提问", me["name"], f"网页 · {len(q)} 字" + (f"，{n} 张图" if n else "") + f" · {str(e)[:100]}",
                         ok=False)
                raise
            self.log("ask", "提问", me["name"], f"网页 · {len(q)} 字" + (f"，{n} 张图" if n else ""))
            return out
        action = self.OPS.get(path)
        if path == "/api/note":
            action = ("删除记忆" if not str(d.get("body", "")).strip() else "修改记忆") if d.get("replaces") is not None \
                else "新增记忆"
        if path == "/api/me/clawbot":
            action = {"begin": "开始绑定普通微信", "unbind": "解绑普通微信", "pin": "提交微信验证数字"}.get(d.get("action"))
        if not action or path == "/api/admin/proxy-models":
            return self._post_api(path, d, me)
        detail = self.op_detail(path, d)
        try:
            out = self._post_api(path, d, me)
        except (s.Problem, ValueError, KeyError) as e:
            self.log("op", action, me["name"], (detail + " · " if detail else "") + str(e)[:120], ok=False)
            raise
        extra = ""
        if isinstance(out, dict):
            if "count" in out:
                extra = f"{out['count']} 条"
            elif "released" in out:
                extra = f"放行 {out['released']} 条"
            elif path == "/api/admin/test":
                extra = "成功" if out.get("ok") else "失败：" + str(out.get("error", ""))[:100]
        ok = not (path == "/api/admin/test" and isinstance(out, dict) and not out.get("ok"))
        self.log("op", action, me["name"], " · ".join(x for x in (detail, extra) if x), ok=ok)
        return out

    def op_detail(self, path, d):
        """Only labels and numbers: account names, ids, model names, settings."""
        if not isinstance(d, dict):
            return ""
        names = {}
        try:
            with s.connect(DB) as db:
                names = dict(db.execute("SELECT id, name FROM accounts").fetchall())
        except Exception:   # noqa: BLE001
            pass
        who = lambda k: names.get(str(d.get(k, "")), "共同" if d.get(k) == "both" else str(d.get(k, ""))[:20])
        if path == "/api/note":
            parts = [("#" + str(d["replaces"])) if d.get("replaces") is not None else ("共同" if d.get("shared") else "私人")]
            return " · ".join(parts)
        if path in ("/api/admin/models", "/api/admin/test"):
            keys = ("preset", "ask_model", "digest_model", "ask_effort", "digest_effort")
            return "，".join(f"{k}={str(d[k])[:40]}" for k in keys if d.get(k))
        if path == "/api/admin/switch":
            return f"{str(d.get('name', ''))[:30]} · {str(d.get('model', ''))[:40]}"
        if path in ("/api/admin/password", "/api/admin/clawbot/unbind"):
            return who("account")
        if path == "/api/admin/clear/qa":
            return f"{who('scope')} · 问题 #{d.get('id')}"
        if path == "/api/admin/clear/qa-all":
            return who("scope")
        if path == "/api/admin/clear/note":
            return f"#{d.get('id')}"
        if path == "/api/admin/clear/notes-all":
            return f"{who('scope')} · " + {"ai": "AI 整理的", "manual": "手动写的"}.get(d.get("who"), "全部")
        if path == "/api/admin/wx/person":
            return f"成员 {str(d.get('wxid', ''))[:24]} → {who('account') or '取消对应'}"
        if path == "/api/admin/wx/chat":
            return f"{str(d.get('name') or d.get('id', ''))[:30]} · {'允许' if d.get('allowed') else '关闭'}"
        if path == "/api/admin/settings":
            labels = {"paused": "暂停", "daily_calls": "每日上限", "digest_mode": "整理方式", "digest_model": "整理模型"}
            return "，".join(f"{labels[k]}={str(d[k])[:40]}" for k in labels if k in d)
        if path == "/api/admin/grant":
            return str(d.get("what", ""))[:20]
        return ""

    def _post_api(self, path, d, me):
        if path == "/api/me/clawbot":
            if d.get("owner", me["id"]) != me["id"]:
                raise s.Problem("登录账号已切换，请刷新页面。")
            return claw.change(me["id"], d.get("action"), d.get("pin", ""))
        if path == "/api/ask":
            return b.ask(DB, me["id"], str(d.get("q", "")), images=d.get("images"))
        if path == "/api/password":
            new_pw = str(d.get("new", ""))
            if len(new_pw) < 8:
                raise s.Problem("新密码至少 8 位。")
            with s.connect(DB) as db:
                row = db.execute("SELECT pw FROM accounts WHERE id=?", (me["id"],)).fetchone()
                if not pw_ok(str(d.get("old", "")), row["pw"]):
                    raise s.Problem("原密码不对。")
                db.execute("UPDATE accounts SET pw=? WHERE id=?", (hash_pw(new_pw), me["id"]))
                db.execute("DELETE FROM sessions WHERE account=? AND token<>?", (me["id"], token_key(me["token"])))
            return {"ok": True}
        if path == "/api/note":
            scope = "both" if d.get("shared") else me["id"]
            if d.get("replaces") is not None:
                # AI-written memories: only root edits or deletes them. Hand-written: only their author.
                with s.connect(DB) as db:
                    old = db.execute("SELECT scope, who FROM notes WHERE id=? AND active=1",
                                     (int(d["replaces"]) if str(d["replaces"]).isdigit() else -1,)).fetchone()
                if not old:
                    raise s.Problem("记忆已变更或不存在，请刷新。")
                if old["who"] == "AI" and not me["root"]:
                    raise s.Problem("AI 整理的记忆只有 root 能修改或删除。")
                if old["who"] != "AI" and old["who"] != me["id"]:
                    raise s.Problem("别人写的记忆只有写的人自己能修改或删除。")
                scope = old["scope"]
            refs = [int(x) for x in d.get("refs", []) if str(x).isdigit()][:20]
            with s.connect(DB) as db:
                s.note(db, scope, me["id"], str(d.get("body", "")).strip()[:1000], refs, d.get("replaces"))
            return {"ok": True}
        if path == "/api/me/speaker":
            account = me["id"]
            if me["root"] and d.get("account") in ("a", "b"):
                account = d["account"]
            with s.connect(DB) as db:
                if str(d.get("speaker", "")) not in s.speakers(db):
                    raise s.Problem("请选择聊天记录里的一个人。")
                s.put(db, "speaker_" + account, str(d["speaker"]))
            return {"ok": True}
        if not me["root"]:
            raise s.Problem("只有 root 账户可以操作。")
        if path.startswith("/api/admin/clear/"):
            return self.clean_up(path.rsplit("/", 1)[-1], d)
        if path == "/api/admin/proxy-models":
            return {"models": b.proxy_models()}
        if path in ("/api/admin/models", "/api/admin/test"):
            if not isinstance(d, dict):
                raise s.Problem("模型参数格式不对。")
            opts = dict(key=str(d.get("preset", "")), ask_model=d.get("ask_model", ""),
                        digest_model=d.get("digest_model", ""), ask_effort=d.get("ask_effort", ""),
                        digest_effort=d.get("digest_effort", ""))
            if path == "/api/admin/test":
                return b.ping(DB, candidate=opts if d else None)
            with lock:
                return b.use_preset(DB, who=me["id"], **opts)
        if path == "/api/admin/switch":   # free-form service; the web page uses presets
            with lock:
                e = b.switch(DB, str(d["name"]), str(d["protocol"]), str(d["base"]), str(d["model"]),
                             str(d["key_ref"]), me["id"])
            return {"epoch": e}
        if path == "/api/admin/clawbot/unbind":
            return claw.change(d.get("account"), "unbind")
        if path == "/api/admin/wx/reconnect":
            return wx.reconnect()
        if path == "/api/admin/wx/person":
            wx.map_person(DB, str(d.get("wxid", "")), str(d.get("account") or ""))
            return {"ok": True}
        if path == "/api/admin/wx/chat":
            wx.allow_chat(DB, str(d.get("id", "")), bool(d.get("allowed")), str(d.get("name") or ""))
            return {"ok": True}
        if path == "/api/admin/grant":
            return {"count": b.grant(DB, me["id"], str(d.get("reason", "")), str(d.get("what", "")))}
        if path == "/api/admin/redigest":
            with lock:
                n = b.redigest_last_import(DB, me["id"])
            wake.set()
            return {"count": n}
        if path == "/api/admin/release":
            with lock:
                n = b.release(DB, me["id"])
            wake.set()
            return {"released": n}
        if path == "/api/admin/password":
            new_pw = str(d.get("password", ""))
            if d.get("account") not in ("a", "b") or len(new_pw) < 8:
                raise s.Problem("请选择账号，新密码至少 8 位。")
            with s.connect(DB) as db:
                db.execute("UPDATE accounts SET pw=? WHERE id=?", (hash_pw(new_pw), d["account"]))
                db.execute("DELETE FROM sessions WHERE account=?", (d["account"],))
            return {"ok": True}
        if path == "/api/admin/logs/seen":
            return s.mark_seen(DB, str(d.get("kind", "")))
        if path == "/api/admin/settings" and "digest_model" in d:
            b.set_digest_model(DB, str(d["digest_model"]))
        if path == "/api/admin/settings":
            with s.connect(DB) as db:
                if "paused" in d:
                    s.put(db, "paused", "1" if d["paused"] else "0")
                    s.put(db, "worker_error", "")
                if "daily_calls" in d:
                    s.put(db, "daily_calls", str(max(0, min(5000, int(d["daily_calls"])))))
                if d.get("digest_mode") in ("auto", "manual"):
                    s.put(db, "digest_mode", d["digest_mode"])
            wake.set()
            return {"ok": True}
        raise KeyError(path)


def main():
    init()
    threading.Thread(target=worker, daemon=True).start()
    wx.start(DB)   # WeCom bot long connection, only when PM_WECOM_* are set
    claw.start()   # No outbound request until an account opts in.
    print(f"[pairmemory] 已启动，容器内端口 {PORT}", flush=True)
    s.log(DB, "system", "服务启动", detail=f"端口 {PORT}")
    ThreadingHTTPServer((os.environ.get("PM_BIND", "127.0.0.1"), PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
