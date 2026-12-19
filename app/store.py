"""The original evidence, hand-edited memories, and model inferences have different lifetimes."""
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import re
import sqlite3
import time

CN = timezone(timedelta(hours=8))


class Problem(Exception):
    pass


def stamp(ts):
    return datetime.fromtimestamp(ts, CN).strftime("%Y-%m-%d %H:%M")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def packed(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()


def words(s):
    s = s.casefold()
    for token in re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", s):
        if token.isascii() or len(token) < 2:
            yield token
        else:
            yield from (token[i:i+2] for i in range(len(token)-1))


def terms(q):
    expanded = q
    for hints, extras in [
        ("时间|几点|改约|见面|最后约|地点|在哪|哪里", "上午 下午 改去 见面 南门 北门 改成"),
        ("口味|饮料|喝什么|奶茶|饮品", "热饮 无糖 加糖 咖啡 喜欢"),
        ("想买|愿望|礼物|送什么", "喜欢 想要 想买 礼物"),
    ]:
        if re.search(hints, q):
            expanded += " " + extras
    stop = {"我们","什么","时候","怎么","你们","一下","知道","之前","最近","哪个","的","了","我","你","她","他","在","是"}
    return [t for t in dict.fromkeys(words(expanded)) if t not in stop][:32]


SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS records(
 id INTEGER PRIMARY KEY, uid TEXT UNIQUE NOT NULL, ts INTEGER NOT NULL, speaker TEXT NOT NULL,
 body TEXT NOT NULL, kind TEXT NOT NULL, processed INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS rec_time ON records(ts,id);
CREATE INDEX IF NOT EXISTS todo ON records(processed,ts,id);
CREATE TABLE IF NOT EXISTS imports(
 id INTEGER PRIMARY KEY, fingerprint TEXT UNIQUE, created INTEGER, added INTEGER, duplicates INTEGER,
 skipped INTEGER, first INTEGER, last INTEGER);
CREATE TABLE IF NOT EXISTS notes(
 id INTEGER PRIMARY KEY, scope TEXT NOT NULL, body TEXT NOT NULL, created INTEGER NOT NULL,
 who TEXT NOT NULL, refs TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, replaces INTEGER);
CREATE TABLE IF NOT EXISTS posts(
 id INTEGER PRIMARY KEY, scope TEXT NOT NULL, role TEXT NOT NULL, body TEXT NOT NULL,
 created INTEGER, refs TEXT NOT NULL, origin TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS scope_time ON posts(scope,id);
CREATE TABLE IF NOT EXISTS media(record INTEGER PRIMARY KEY, path TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS record_versions(
 record INTEGER NOT NULL, fingerprint TEXT NOT NULL, ts INTEGER, body TEXT NOT NULL, created INTEGER,
 PRIMARY KEY(record, fingerprint));
CREATE TABLE IF NOT EXISTS events(
 id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, kind TEXT NOT NULL, who TEXT NOT NULL DEFAULT '', action TEXT NOT NULL,
 detail TEXT NOT NULL DEFAULT '', ok INTEGER NOT NULL DEFAULT 1, ip TEXT NOT NULL DEFAULT '', via TEXT NOT NULL DEFAULT '',
 times INTEGER NOT NULL DEFAULT 1);
CREATE INDEX IF NOT EXISTS events_kind ON events(kind, id);
CREATE TABLE IF NOT EXISTS calls(
 id INTEGER PRIMARY KEY, created INTEGER, scope TEXT, kind TEXT, model TEXT, request_hash TEXT,
 size INTEGER, status TEXT, tokens INTEGER DEFAULT 0);
"""


@contextmanager
def connect(path):
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=30000")
    try:
        with db:
            yield db
    finally:
        db.close()


def init(path):
    with connect(path) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)
        # Later columns: message type and search category; when the memory's events happened.
        for table, cols in (("records", ("mtype INTEGER", "cat TEXT")), ("notes", ("first INTEGER", "last INTEGER")),
                            ("posts", ("images TEXT", "chan TEXT"))):
            have = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
            for col in cols:
                if col.split()[0] not in have:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {col}")
        db.execute("CREATE INDEX IF NOT EXISTS rec_cat ON records(cat,ts)")
        db.execute("CREATE INDEX IF NOT EXISTS note_first ON notes(active,first)")
        db.execute("UPDATE records SET cat='doc' WHERE kind='doc' AND cat IS NULL")
        # Media already stored before categories existed can be classified from the file type alone.
        db.execute("UPDATE records SET cat=CASE WHEN lower(substr(m.path,-4)) IN "
                   "('.jpg','jpeg','.png','.gif','webp','.bmp','heic','.mp4','.mov','.m4v','.avi','.mkv') THEN 'media' "
                   "WHEN lower(substr(m.path,-4)) IN ('.wav','.mp3','.m4a','.amr','silk','.aac','.ogg') THEN 'voice' "
                   "ELSE 'file' END FROM media m WHERE m.record=records.id AND records.cat IS NULL")
        db.execute("UPDATE notes SET first=(SELECT min(r.ts) FROM json_each(notes.refs) j JOIN records r ON r.id=j.value),"
                   " last=(SELECT max(r.ts) FROM json_each(notes.refs) j JOIN records r ON r.id=j.value)"
                   " WHERE first IS NULL AND refs<>'[]'")
        try:
            db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS idx USING fts5(content)")
        except sqlite3.OperationalError:
            # Some builds of Python ship SQLite with no FTS extension.
            pass


def setting(db, key):
    row = db.execute("SELECT v FROM settings WHERE k=?", (key,)).fetchone()
    return row[0] if row else ""


def put(db, key, value):
    db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, value))


def parse_chat(raw, suffix):
    if suffix == "json":
        doc = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(doc, dict):
            raise Problem("请选择 ChatLab 私聊 JSON。")
        meta, members, messages = doc["meta"], doc["members"], doc["messages"]
        if not isinstance(messages, list):
            raise Problem("找不到消息数组。")
    else:
        # Stream the lines: a large export should not be held as Python objects all at once.
        stream = io.BytesIO(raw[3:] if raw.startswith(b"\xef\xbb\xbf") else raw)
        lines = (json.loads(s) for s in stream if s.strip())
        header = next(lines, {})
        if header.get("_type") != "header":
            raise Problem("JSONL 缺少 ChatLab 文件头。")
        meta, members, first = header["meta"], [], None
        for row in lines:
            if row.get("_type") == "member":
                members.append(row)
            elif row.get("_type") == "message":
                first = row
                break
            else:
                raise Problem("JSONL 含有无法辨认的行。")

        def rest():
            if first is not None:
                yield first
            for row in lines:
                if row.get("_type") != "message":
                    raise Problem("JSONL 的成员行必须写在消息之前，或含有无法辨认的行。")
                yield row
        messages = rest()
    if meta["type"] != "private" or not isinstance(members, list):
        raise Problem("这里只接收两个人的私聊。群聊未导入。")
    # Exports may list people who only appear inside forwarded records; the pair is who actually speaks.
    if suffix == "json":
        senders = {str(m["sender"]) for m in messages}
    else:
        senders = set()
        for s in io.BytesIO(raw):
            if b'"message"' in s:
                row = json.loads(s)
                if row.get("_type") == "message":
                    senders.add(str(row["sender"]))
    people = {str(m["platformId"]): str(m.get("accountName") or "").strip()[:40] for m in members}
    return str(meta["platform"]), people, senders, messages


def resolve_pair(db, platform, people, senders):
    """Return (pair fingerprint, {id: display name}) for the two people of this database."""
    stored = json.loads(setting(db, "pair_ids") or "[]")
    ids = sorted(senders)
    if len(ids) > 2:
        raise Problem("发现第三人或未知身份的消息，整份文件未导入。")
    if len(ids) < 2:
        if not stored or not set(ids) <= set(stored):
            raise Problem("首次导入的文件里要有两个人的发言。")
        ids = stored
    if any(k in ("", "None") for k in ids) or (people and not set(ids) <= set(people)):
        raise Problem("发言人缺少稳定 ID 或不在成员列表里，整份未导入。")
    pair = sha(packed([platform, ids]))
    if setting(db, "pair") not in ("", pair):
        raise Problem("这份记录属于另一对联系人，已拒绝合并。")
    # Keep the names of the first import: a nickname changed later must not split one person in two.
    known = json.loads(setting(db, "pair_names") or "{}")
    names = {k: known.get(k) or people.get(k) or ("成员甲" if i == 0 else "成员乙") for i, k in enumerate(ids)}
    return pair, names


MEDIA = [("[图片]", "jpg jpeg png webp bmp heic"), ("[动图]", "gif"), ("[视频]", "mp4 mov m4v avi mkv"),
         ("[语音]", "wav mp3 m4a amr silk aac ogg")]
MEDIA_PATH = re.compile(r"(?:\./)?(media[\\/][^\n]{1,300}\.([A-Za-z0-9]{2,5}))")


def media_of(text):
    """An export may put the file path in place of the text. Keep the path aside, store a label as text."""
    m = MEDIA_PATH.fullmatch(text.strip())
    if not m:
        return None, text
    ext = m.group(2).lower()
    label = next((lab for lab, exts in MEDIA if ext in exts.split()), f"[文件 .{ext}]")
    return m.group(1).replace("\\", "/"), label


MEDIA_KINDS = {"media": "jpg jpeg png webp bmp heic gif mp4 mov m4v avi mkv", "voice": "wav mp3 m4a amr silk aac ogg"}
# Search categories, as in WeChat's chat search. ChatLab types: 4 file, 7 link, 24 share, 1/3 image/video, 2 voice.
CATS = {"text": "文字", "media": "图片与视频", "file": "文件", "link": "链接", "music": "音乐", "mini": "小程序",
        "channels": "视频号", "voice": "语音", "other": "其他", "doc": "补充资料"}
TAGS = [("music", r"\[(?:音乐|歌曲|音频)\]|music\.163|y\.qq\.com|kugou|kuwo|music\.apple"),
        ("mini", r"\[小程序\]|weixin://dl/business|wxapp|appid="),
        ("channels", r"\[视频号|channels\.weixin|finder|视频号")]


def category(mtype, body, path):
    """Which search tab a message belongs to. Works from the type number, the file type and short markers."""
    if path:
        ext = path.rsplit(".", 1)[-1].lower()
        return next((k for k, exts in MEDIA_KINDS.items() if ext in exts.split()), "file")
    if mtype in (1, 3):
        return "media"
    if mtype == 2:
        return "voice"
    if mtype == 4:
        return "file"
    if mtype in (7, 24, 99):
        head = body[:300]
        for cat, rx in TAGS:
            if re.search(rx, head, re.I):
                return cat
        if mtype == 7 or re.search(r"https?://", head):
            return "link"
        return "other"
    return "text"


def has_index(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='idx'").fetchone())


def ingest(path, raw, suffix):
    try:
        return _ingest(path, raw, suffix)
    except (KeyError, TypeError, AttributeError, ValueError) as e:
        if isinstance(e, KeyError):
            detail = "缺少字段 " + str(e)
        elif isinstance(e, UnicodeDecodeError):
            detail = "不是 UTF-8 编码"
        else:
            detail = type(e).__name__
        raise Problem(f"文件格式与 ChatLab 不符（{detail}），整份未导入。") from None


def _ingest(path, raw, suffix):
    if len(raw) > 64 * 1024 * 1024:
        raise Problem("单份请控制在 64 MiB 内，可按月份拆分。")
    fingerprint = sha(raw)
    if suffix in ("txt", "md"):
        body = raw.decode("utf-8-sig").strip()
        if not body:
            raise Problem("资料是空的。")
        now = int(time.time())
        messages = ({"sender": "note", "timestamp": now, "content": body[i:i+1400],
                     "platformMessageId": fingerprint + "-" + str(i)} for i in range(0, len(body), 1400))
        pair, names, kind = "", {"note": "补充资料"}, "doc"
    elif suffix in ("json", "jsonl"):
        platform, people, senders, messages = parse_chat(raw, suffix)
        pair, kind = None, "chat"
    else:
        raise Problem("只接收 ChatLab JSON、JSONL 或 UTF-8 文本资料。")
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        if kind == "chat":
            pair, names = resolve_pair(db, platform, people, senders)
        previous = db.execute("SELECT * FROM imports WHERE fingerprint=?", (fingerprint,)).fetchone()
        # The same file again: nothing to do, unless older records still lack their message type.
        backfill = kind == "chat" and db.execute(
            "SELECT 1 FROM records WHERE kind='chat' AND mtype IS NULL LIMIT 1").fetchone() is not None
        if previous and not backfill:
            return dict(added=0, duplicates=previous["added"] + previous["duplicates"],
                        skipped=previous["skipped"], repeated=True, first=previous["first"], last=previous["last"])
        indexed = has_index(db)
        added = duplicates = skipped = filled = differ = 0
        differ_ids = []
        start = end = None
        new_range, dup_range = [None, None], [None, None]
        seen = Counter()
        for msg in messages:
            sender = str(msg["sender"])
            if sender not in names:
                raise Problem("发现第三人或未知身份的消息，整份文件未导入。")
            ts = int(msg["timestamp"])
            if not 946684800 <= ts <= 4102444800:
                raise Problem("时间戳应为秒级 Unix 时间，请核对格式。")
            text = msg.get("content")
            if not isinstance(text, str) or not text.strip() or text.startswith("data:"):
                skipped += 1
                continue
            if len(text) > 100000:
                raise Problem("单条内容过长，请先另存为文本资料。")
            media, mtype = None, None
            if kind == "chat":
                media, text = media_of(text)
                mtype = msg.get("type")
                mtype = int(mtype) if isinstance(mtype, (int, float)) or str(mtype).isdigit() else 0
            cat = category(mtype, text, media) if kind == "chat" else "doc"
            mid = msg.get("platformMessageId")
            if mid is None or mid == "":
                base = sha(packed([pair, sender, ts, msg.get("type", 0), text]))
                seen[base] += 1
                uid = base + "-" + str(seen[base])
            else:
                uid = sha(packed([kind, pair, sender, str(mid)]))
            cur = db.execute("INSERT OR IGNORE INTO records(uid,ts,speaker,body,kind,mtype,cat) VALUES(?,?,?,?,?,?,?)",
                             (uid, ts, names[sender], text, kind, mtype, cat))
            if not cur.rowcount:
                old = db.execute("SELECT id,ts,body,mtype FROM records WHERE uid=?", (uid,)).fetchone()
                if old["body"] != text or (kind == "chat" and old["ts"] != ts):
                    # Another export of the same message differs (edited, recalled, re-rendered): keep the
                    # stored version so record numbers, quotes and memories stay valid, and file the new one aside.
                    db.execute("INSERT OR IGNORE INTO record_versions(record,fingerprint,ts,body,created) VALUES(?,?,?,?,?)",
                               (old["id"], fingerprint, ts, text, int(time.time())))
                    differ += 1
                    if len(differ_ids) < 20:
                        differ_ids.append(old["id"])
                if old["mtype"] is None and mtype is not None:
                    db.execute("UPDATE records SET mtype=?, cat=? WHERE id=?", (mtype, cat, old["id"]))
                    filled += 1
                duplicates += 1
                rng = dup_range
            else:
                if media:
                    db.execute("INSERT OR IGNORE INTO media(record,path) VALUES(?,?)", (cur.lastrowid, media))
                if indexed:
                    db.execute("INSERT INTO idx(rowid,content) VALUES (?,?)",
                               (cur.lastrowid, " ".join(words(names[sender] + " " + text))))
                added += 1
                rng = new_range
            rng[0] = ts if rng[0] is None else min(ts, rng[0])
            rng[1] = ts if rng[1] is None else max(ts, rng[1])
            start = ts if start is None else min(ts, start)
            end = ts if end is None else max(ts, end)
        if not added and not duplicates:
            raise Problem("未找到可用文字。图片、语音及附件需要先转成文字。")
        if pair:
            put(db, "pair", pair)
            put(db, "pair_ids", json.dumps(sorted(names)))
            put(db, "pair_names", json.dumps(names, ensure_ascii=False))
        if not previous:
            db.execute("INSERT INTO imports(fingerprint,created,added,duplicates,skipped,first,last) "
                       "VALUES(?,?,?,?,?,?,?)", (fingerprint, int(time.time()), added, duplicates, skipped, start, end))
        return dict(added=added, duplicates=duplicates, skipped=skipped, repeated=bool(previous), filled=filled,
                    differ=differ, differ_ids=differ_ids,
                    first=start, last=end, new_first=new_range[0], new_last=new_range[1],
                    dup_first=dup_range[0], dup_last=dup_range[1])


def evidence(r):
    return dict(id=r["id"], when=stamp(r["ts"]), who=r["speaker"], text=r["body"])


def find(db, q, limit=24, exact=False):
    cols = "r.id,r.ts,r.speaker,r.body"
    if not q:
        return [evidence(r) for r in db.execute(
            f"SELECT {cols} FROM records r ORDER BY ts DESC,id DESC LIMIT ?", (limit,))]
    tokens = terms(q)
    if not exact and tokens and has_index(db):
        query = " OR ".join('"' + t + '"' for t in tokens)
        rows = db.execute(f"SELECT {cols} FROM idx JOIN records r ON r.id=idx.rowid "
                          "WHERE idx MATCH ? ORDER BY rank,r.ts DESC,r.id DESC LIMIT ?", (query,limit)).fetchall()
    else:
        keys = [q] if exact or not tokens else tokens
        match = " OR ".join("instr(lower(r.speaker || ' ' || r.body),?)" for _ in keys)
        rows = db.execute(f"SELECT {cols} FROM records r WHERE {match} ORDER BY ts DESC,id DESC LIMIT ?",
                          [s.casefold() for s in keys]+[limit]).fetchall()
    return [evidence(r) for r in rows]


def day_start(text):
    """'2023-05-20' (China time) to a timestamp; '' to None."""
    if not text:
        return None
    try:
        return int(datetime.strptime(str(text)[:10], "%Y-%m-%d").replace(tzinfo=CN).timestamp())
    except ValueError:
        raise Problem("日期格式应为 2023-05-20。") from None


def fts_phrases(q):
    """Each word of the query as one phrase of index tokens, or None when a word cannot use the index."""
    out = []
    for kw in q.split():
        toks = list(words(kw))
        if not toks:
            continue
        if len(toks) == 1 and not toks[0].isascii() and len(toks[0]) < 2:
            return None   # a single Chinese character only exists inside longer tokens
        out.append('"' + " ".join(toks) + '"')
    return out


def search(db, q="", cat="", start="", end="", speaker="", order="latest", limit=30, offset=0, any_word=False,
           skip_held=False):
    """Chat search with WeChat-like filters. Every word must appear in the text unless any_word (then ranked).

    The index narrows the candidates; the text itself decides, so a speaker's name never counts as a match.
    """
    where, args = ["1=1"], []
    if cat == "media":
        where.append("r.cat='media'")
    elif cat:
        if cat not in CATS:
            raise Problem("没有这个分类。")
        where.append("r.cat=?")
        args.append(cat)
    lo, hi = day_start(start), day_start(end)
    if lo is not None:
        where.append("r.ts>=?")
        args.append(lo)
    if hi is not None:
        where.append("r.ts<?")
        args.append(hi + 86400)
    if speaker:
        where.append("r.speaker=?")
        args.append(speaker)
    if skip_held:
        where.append("r.id NOT IN (SELECT record FROM stamps WHERE held=1)")
    q = q.strip()[:200]
    kws = [kw.casefold() for kw in q.split()][:8]
    if kws:
        where.append("(" + (" OR " if any_word else " AND ").join(["instr(lower(r.body),?)"] * len(kws)) + ")")
        args.extend(kws)
    phrases = fts_phrases(q) if q else []
    sort = {"earliest": "r.ts ASC, r.id ASC", "latest": "r.ts DESC, r.id DESC"}.get(order)
    cols = "r.id,r.ts,r.speaker,r.body,r.cat"
    if q and phrases and has_index(db):
        match = (" OR " if any_word else " AND ").join(phrases)
        sql = (f"SELECT {cols} FROM idx JOIN records r ON r.id=idx.rowid WHERE idx MATCH ? AND "
               + " AND ".join(where) + f" ORDER BY {sort or 'rank, r.ts DESC'} LIMIT ? OFFSET ?")
        rows = db.execute(sql, [match] + args + [limit, offset]).fetchall()
    else:
        sql = f"SELECT {cols} FROM records r WHERE " + " AND ".join(where) + f" ORDER BY {sort or 'r.ts DESC, r.id DESC'} LIMIT ? OFFSET ?"
        rows = db.execute(sql, args + [limit, offset]).fetchall()
    return [dict(evidence(r), cat=r["cat"] or "text") for r in rows]


def counts(db, q="", start="", end="", speaker="", by="month"):
    """How many matching messages per month (or day / year). Used to answer 'how often' and 'when most'."""
    fmt = {"day": "%Y-%m-%d", "month": "%Y-%m", "year": "%Y"}[by]
    where, args = ["r.kind='chat'"], []
    lo, hi = day_start(start), day_start(end)
    if lo is not None:
        where.append("r.ts>=?")
        args.append(lo)
    if hi is not None:
        where.append("r.ts<?")
        args.append(hi + 86400)
    if speaker:
        where.append("r.speaker=?")
        args.append(speaker)
    group = f"strftime('{fmt}', r.ts + 28800, 'unixepoch')"
    phrases = fts_phrases(q) if q.strip() else []
    for kw in q.split()[:8]:
        where.append("instr(lower(r.body),?)")
        args.append(kw.casefold())
    if q.strip() and phrases and has_index(db):
        sql = (f"SELECT {group} k, count(*) n FROM idx JOIN records r ON r.id=idx.rowid WHERE idx MATCH ? AND "
               + " AND ".join(where) + " GROUP BY k ORDER BY k")
        args = [" AND ".join(phrases)] + args
    else:
        sql = f"SELECT {group} k, count(*) n FROM records r WHERE " + " AND ".join(where) + " GROUP BY k ORDER BY k"
    return [(r["k"], r["n"]) for r in db.execute(sql, args)]


def overview(db):
    """Range and size of the chat history, without any message text."""
    row = db.execute("SELECT min(ts) a, max(ts) z, count(*) n FROM records WHERE kind='chat'").fetchone()
    people = [dict(name=r[0], count=r[1]) for r in db.execute(
        "SELECT speaker, count(*) FROM records WHERE kind='chat' GROUP BY speaker ORDER BY speaker")]
    return dict(first=stamp(row["a"]) if row["a"] else "", last=stamp(row["z"]) if row["z"] else "",
                total=row["n"], people=people)


def speakers(db):
    names = json.loads(setting(db, "pair_names") or "{}")
    if names:
        return sorted(set(names.values()))
    return [r[0] for r in db.execute("SELECT DISTINCT speaker FROM records WHERE kind='chat' LIMIT 3")]


def ref_dates(db, ids):
    """{record id: 'YYYY-MM-DD'} for the evidence of memories."""
    ids = sorted({int(i) for i in ids})[:2000]
    if not ids:
        return {}
    return {r[0]: stamp(r[1])[:10] for r in db.execute(
        f"SELECT id, ts FROM records WHERE id IN ({','.join('?' * len(ids))})", ids)}


def span(first, last):
    if not first:
        return ""
    a, z = stamp(first)[:10], stamp(last or first)[:10]
    return a if a == z else f"{a} 至 {z}"


def list_notes(db, scopes, q="", who="", page=1, per=30, order="event", date=""):
    """One page of memories with when they happened (from their evidence) and dated references.

    date (YYYY-MM-DD) picks the page where that day falls in the chosen order, instead of page.
    """
    where = [f"active=1 AND scope IN ({','.join('?' * len(scopes))})"]
    args = list(scopes)
    if who == "ai":
        where.append("who='AI'")
    elif who == "manual":
        where.append("who<>'AI'")
    elif who == "private":
        where.append("scope<>'both'")
    for kw in q.split()[:5]:
        where.append("instr(lower(body),?)")
        args.append(kw.casefold())
    cond = " AND ".join(where)
    total = db.execute(f"SELECT count(*) FROM notes WHERE {cond}", args).fetchone()[0]
    sort = {"event": "coalesce(first, created) DESC, id DESC", "event_asc": "coalesce(first, created) ASC, id ASC",
            "created": "id DESC"}.get(order, "id DESC")
    if date:
        try:
            day0 = int(datetime.strptime(str(date)[:10], "%Y-%m-%d").replace(tzinfo=CN).timestamp())
        except ValueError:
            raise Problem("日期格式不对。") from None
        key = {"event": "coalesce(first, created) >= ?", "event_asc": "coalesce(first, created) < ?",
               "created": "created >= ?"}.get(order, "created >= ?")
        edge = day0 if order == "event_asc" else day0 + 86400
        before = db.execute(f"SELECT count(*) FROM notes WHERE {cond} AND {key}", args + [edge]).fetchone()[0]
        page = min(before, max(total - 1, 0)) // per + 1
    rows = [dict(r) for r in db.execute(
        f"SELECT id, scope, body, who, refs, created, first, last FROM notes WHERE {cond} ORDER BY {sort} "
        "LIMIT ? OFFSET ?", args + [per, (max(1, page) - 1) * per])]
    dates = ref_dates(db, [i for r in rows for i in json.loads(r["refs"])])
    for r in rows:
        r["refs"] = [dict(id=i, date=dates.get(i, "")) for i in json.loads(r["refs"])]
        r["when"] = span(r.pop("first"), r.pop("last"))
        r["created"] = stamp(r["created"])
    return dict(total=total, page=max(1, page), per=per, notes=rows)


def related(db, q):
    hits = find(db, q, 10)
    chosen = {h["id"]: h for h in hits}
    for h in hits[:4]:
        r = db.execute("SELECT * FROM records WHERE id=?", (h["id"],)).fetchone()
        for sign, order in (("<", "DESC"), (">", "ASC")):
            row = db.execute(f"SELECT * FROM records WHERE kind=? AND (ts,id){sign}(?,?) "
                             f"AND ts BETWEEN ? AND ? ORDER BY ts {order}, id {order} LIMIT 1",
                             (r["kind"],r["ts"],r["id"],r["ts"]-1200,r["ts"]+1200)).fetchone()
            if row and r["kind"] == "chat":
                chosen[row["id"]] = evidence(row)
    return sorted(chosen.values(), key=lambda x: (x["when"],x["id"]))


def note(db, scope, who, body, refs=(), replaces=None):
    if replaces is not None:
        edited = db.execute("UPDATE notes SET active=0 WHERE id=? AND scope=? AND active=1", (replaces,scope))
        if edited.rowcount != 1:
            raise Problem("记忆已变更或不在此空间。")
    if body:
        refs = list(refs)
        first = last = None
        if refs:
            first, last = db.execute(f"SELECT min(ts), max(ts) FROM records WHERE id IN ({','.join('?' * len(refs))})",
                                     refs).fetchone()
        db.execute("INSERT INTO notes(scope,body,created,who,refs,replaces,first,last) VALUES(?,?,?,?,?,?,?,?)",
                   (scope,body,int(time.time()),who,json.dumps(refs),replaces,first,last))


def relevant_notes(db, q, scope):
    # Keep manual corrections authoritative and private notes out of every other scope.
    keys = terms(q)
    rows = db.execute("SELECT id,scope,body,who,refs FROM notes WHERE active=1 AND scope IN ('both',?) "
                      "ORDER BY id DESC", (scope,))
    scored = sorted(rows, key=lambda r: (sum(t in r["body"].casefold() for t in keys), r["who"] != "AI"),
                    reverse=True)
    return [dict(text=r["body"],source="AI 整理" if r["who"]=="AI" else "手动记录",
                 refs=json.loads(r["refs"])) for r in scored[:10]]


def post(db, scope, role, body, refs=(), origin="user", images=(), chan=""):
    """chan is empty for the web page and 1:1 chats, or a group chat id, so follow-ups stay in place."""
    db.execute("INSERT INTO posts(scope,role,body,created,refs,origin,images,chan) VALUES(?,?,?,?,?,?,?,?)",
               (scope,role,body,int(time.time()),json.dumps(refs,ensure_ascii=False),origin,
                json.dumps(list(images)) if images else None, chan or None))


IMAGE_TYPES = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif"}
IMAGE_NAME = re.compile(r"[0-9a-f]{32}\.(jpg|png|webp|gif)")


def image_dir(path):
    """Pictures attached to questions stay on the NAS next to the database."""
    return Path(path).parent / "ask-images"


def save_image(path, mime, data):
    name = hashlib.sha256(data).hexdigest()[:32] + "." + IMAGE_TYPES[mime]
    d = image_dir(path)
    d.mkdir(exist_ok=True)
    target = d / name
    if not target.exists():
        tmp = target.with_suffix(".part")
        tmp.write_bytes(data)
        tmp.replace(target)
    return name


def snapshot(path, scope):
    with connect(path) as db:
        stats = dict(db.execute("SELECT count(*) total,coalesce(sum(processed),0) done,"
                                "max(CASE WHEN kind='chat' THEN ts END) latest FROM records").fetchone())
        stats["latest"] = stamp(stats["latest"]) if stats["latest"] else ""
        stats["notes"] = db.execute("SELECT count(*) FROM notes WHERE active=1 AND scope IN ('both',?)",
                                    (scope,)).fetchone()[0]
        logs = [dict(r) for r in db.execute("SELECT created,added,duplicates,skipped FROM imports ORDER BY id DESC LIMIT 6")]
        notes = [dict(r) for r in db.execute("SELECT id,body,scope,who,refs,created FROM notes "
                  "WHERE active=1 AND scope IN ('both',?) ORDER BY id DESC LIMIT 100", (scope,))]
        posts = [dict(r) for r in db.execute("SELECT * FROM posts WHERE scope=? ORDER BY id DESC LIMIT 40", (scope,))]
        for r in logs + notes + posts:
            r["when"] = stamp(r.pop("created"))
            if "refs" in r:
                r["refs"] = json.loads(r["refs"])
            if "images" in r:
                r["images"] = json.loads(r["images"] or "[]")
        return dict(stats=stats, notes=notes, imports=logs, posts=posts[::-1])


def import_check(path):
    """Counts only (no chat text): how differing versions and the newest import's records differ."""
    from collections import Counter as C
    with connect(path) as db:
        last = db.execute("SELECT added FROM imports ORDER BY id DESC LIMIT 1").fetchone()
        n_new = last[0] if last else 0
        vers = db.execute("SELECT r.ts AS ots, v.ts AS nts, r.body AS ob, v.body AS nb, r.mtype AS mt, r.cat AS cat "
                          "FROM record_versions v JOIN records r ON r.id=v.record").fetchall()
        new = db.execute("SELECT id, ts, speaker, body, mtype, cat FROM records WHERE kind='chat' "
                         "ORDER BY id DESC LIMIT ?", (n_new,)).fetchall()
        new_ids = {r["id"] for r in new}
        calls = [dict(r) for r in db.execute(
            "SELECT created, model, status, tokens_in, tokens_out, substr(coalesce(error,''),1,120) error "
            "FROM calls WHERE kind='digest' ORDER BY id DESC LIMIT 6")]
        for c in calls:
            c["created"] = stamp(c["created"])
        jobs = [dict(r) for r in db.execute(
            "SELECT j.id, j.status, j.attempts, substr(coalesce(j.error,''),1,120) error, count(ji.record) records "
            "FROM jobs j LEFT JOIN job_items ji ON ji.job=j.id GROUP BY j.id ORDER BY j.id DESC LIMIT 4")]
        made = db.execute("SELECT count(*) FROM notes WHERE who='AI' AND scope='both' AND created>?",
                          (int(time.time()) - 86400,)).fetchone()[0]
        twins = near = 0
        for r in new:
            same = db.execute("SELECT id, ts FROM records WHERE kind='chat' AND speaker=? AND body=? AND ts BETWEEN ? AND ?",
                              (r["speaker"], r["body"], r["ts"] - 300, r["ts"] + 300)).fetchall()
            others = [x for x in same if x["id"] not in new_ids]
            if any(x["ts"] == r["ts"] for x in others):
                twins += 1
            elif others:
                near += 1
    label = re.compile(r"^\[[^\]]{1,12}\]$")
    kinds, delta, month, mt, cat = C(), C(), C(), C(), C()
    for v in vers:
        d = v["nts"] - v["ots"]
        if v["ob"] == v["nb"]:
            kinds["只有时间不同"] += 1
        elif " ".join(v["ob"].split()) == " ".join(v["nb"].split()):
            kinds["只差空白/换行"] += 1
        elif label.match(v["ob"]) or label.match(v["nb"]):
            kinds["一边是[图片]这类标签"] += 1
        elif v["nb"].startswith(v["ob"]) or v["ob"].startswith(v["nb"]):
            kinds["一边是另一边的开头（截断/追加）"] += 1
        elif v["ob"] in v["nb"] or v["nb"] in v["ob"]:
            kinds["一边包含另一边"] += 1
        else:
            kinds["其他文字不同"] += 1
        delta["0" if d == 0 else "整小时差" if d % 3600 == 0 else "≤60秒" if abs(d) <= 60 else "其他"] += 1
        month[stamp(v["ots"])[:7]] += 1
        mt[str(v["mt"])] += 1
        cat[str(v["cat"])] += 1
    nm, nmt = C(stamp(r["ts"])[:7] for r in new), C(str(r["mtype"]) for r in new)
    return {"不同版本": dict(总数=len(vers), 怎么不同=dict(kinds), 时间差=dict(delta), 按月=dict(sorted(month.items())),
                         消息类型=dict(mt.most_common(8)), 分类=dict(cat.most_common(8))),
            "最近一次新增": dict(总数=len(new), 同人同文同一秒已存在=twins, 同人同文5分钟内已存在=near,
                           按月=dict(sorted(nm.items())), 消息类型=dict(nmt.most_common(8))),
            "最近的整理": dict(最近24小时新增AI记忆=made, 整理调用=calls, 整理任务=jobs)}


# ---------- root clean-up (cannot be undone) ----------

def _drop_images(path, db, names):
    """Delete ask-image files that no remaining post refers to."""
    folder = image_dir(path)
    for n in set(names):
        if IMAGE_NAME.fullmatch(n) and not db.execute("SELECT 1 FROM posts WHERE instr(images, ?) > 0",
                                                      (f'"{n}"',)).fetchone():
            (folder / n).unlink(missing_ok=True)


def delete_qa(path, scope, qid):
    """Delete one question and the answer that follows it in the same conversation."""
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        q = db.execute("SELECT id, role, coalesce(chan,'') chan FROM posts WHERE id=? AND scope=?", (qid, scope)).fetchone()
        if not q:
            raise Problem("没有这条问答。")
        ids = [q["id"]]
        if q["role"] == "user":
            nxt = db.execute("SELECT id, role FROM posts WHERE scope=? AND coalesce(chan,'')=? AND id>? ORDER BY id LIMIT 1",
                             (scope, q["chan"], q["id"])).fetchone()
            if nxt and nxt["role"] != "user":
                ids.append(nxt["id"])
        marks = ",".join("?" * len(ids))
        images = [n for (raw,) in db.execute(f"SELECT images FROM posts WHERE id IN ({marks})", ids)
                  for n in json.loads(raw or "[]")]
        db.execute(f"DELETE FROM posts WHERE id IN ({marks})", ids)
        _drop_images(path, db, images)
    return len(ids)


def clear_qa(path, scope):
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        images = [n for (raw,) in db.execute("SELECT images FROM posts WHERE scope=?", (scope,))
                  for n in json.loads(raw or "[]")]
        n = db.execute("DELETE FROM posts WHERE scope=?", (scope,)).rowcount
        _drop_images(path, db, images)
    return n


def delete_note(path, nid):
    """Delete a memory and every earlier version of it, so its text is really gone."""
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT id, replaces FROM notes WHERE id=?", (nid,)).fetchone()
        if not row:
            raise Problem("没有这条记忆。")
        ids, prev = [row["id"]], row["replaces"]
        while prev is not None and len(ids) < 1000:
            r = db.execute("SELECT id, replaces FROM notes WHERE id=?", (prev,)).fetchone()
            if not r:
                break
            ids.append(r["id"])
            prev = r["replaces"]
        db.execute(f"DELETE FROM notes WHERE id IN ({','.join('?' * len(ids))})", ids)
    return len(ids)


def clear_notes(path, scope, who=""):
    """who: '' all, 'ai' only AI-written, 'manual' only hand-written. Old versions go too."""
    extra = {"": "", "ai": " AND who='AI'", "manual": " AND who<>'AI'"}[who]
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        return db.execute("DELETE FROM notes WHERE scope=?" + extra, (scope,)).rowcount


def clear_counts(db, accounts):
    posts = dict(db.execute("SELECT scope, count(*) FROM posts WHERE role='user' GROUP BY scope").fetchall())
    notes = {}
    for scope, who, n in db.execute("SELECT scope, who='AI', count(*) FROM notes WHERE active=1 GROUP BY scope, who='AI'"):
        d = notes.setdefault(scope, {"ai": 0, "manual": 0})
        d["ai" if who else "manual"] += n
    return {"posts": {a: posts.get(a, 0) for a in accounts},
            "notes": {k: notes.get(k, {"ai": 0, "manual": 0}) for k in list(accounts) + ["both"]}}


# ---------- logs for root: sign-ins, actions, questions and system events. Never chat text. ----------

EVENT_KINDS = ("login", "op", "ask", "system")
EVENT_DAYS = 365


def log(path, kind, action, who="", detail="", ok=True, ip="", via=""):
    """Write one log line. Logging must never break the thing being logged.

    The same line again within 10 minutes (a reconnect loop, say) only bumps a counter.
    """
    if kind not in EVENT_KINDS:
        return
    row = (str(who or "")[:40], str(action)[:60], str(detail or "")[:300], 1 if ok else 0, str(ip or "")[:64],
           str(via or "")[:20])
    now = int(time.time())
    try:
        with connect(path) as db:
            last = db.execute("SELECT id, who, action, detail, ok, ip, via, ts FROM events WHERE kind=? "
                              "ORDER BY id DESC LIMIT 1", (kind,)).fetchone()
            if last and tuple(last)[1:7] == row and last["ts"] >= now - 600 and kind != "login":
                db.execute("UPDATE events SET ts=?, times=times+1 WHERE id=?", (now, last["id"]))
                return
            cur = db.execute("INSERT INTO events(ts,kind,who,action,detail,ok,ip,via) VALUES(?,?,?,?,?,?,?,?)",
                             (now, kind) + row)
            if cur.lastrowid % 500 == 0:
                db.execute("DELETE FROM events WHERE ts<?", (now - EVENT_DAYS * 86400,))
    except Exception:   # noqa: BLE001
        pass


def account_name(path, account):
    try:
        with connect(path) as db:
            row = db.execute("SELECT name FROM accounts WHERE id=?", (account,)).fetchone()
        return row[0] if row else str(account or "")
    except Exception:   # noqa: BLE001
        return str(account or "")


def events(path, kind="", q="", failed=False, before=0, size=50):
    """Newest first. before: an event id, for the next page."""
    where, args = [], []
    if kind in EVENT_KINDS:
        where.append("kind=?"); args.append(kind)
    if failed:
        where.append("ok=0")
    q = str(q or "").strip()[:40]
    if q:
        where.append("(who LIKE ? OR action LIKE ? OR detail LIKE ? OR ip LIKE ? OR via LIKE ?)")
        args += ["%" + q.replace("%", "").replace("_", "") + "%"] * 5
    if before:
        where.append("id<?"); args.append(int(before))
    sql = "SELECT * FROM events" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY id DESC LIMIT ?"
    size = max(1, min(200, int(size)))
    with connect(path) as db:
        rows = [dict(r) for r in db.execute(sql, args + [size + 1])]
        counts = dict(db.execute("SELECT kind, count(*) FROM events GROUP BY kind").fetchall())
        bad = {}
        for k in EVENT_KINDS:   # failures root has not looked at yet
            seen = int(setting(db, "logs_seen_" + k) or 0)
            n = db.execute("SELECT count(*) FROM events WHERE kind=? AND ok=0 AND id>?", (k, seen)).fetchone()[0]
            if n:
                bad[k] = n
    more = len(rows) > size
    rows = rows[:size]
    for r in rows:
        r["when"] = stamp(r["ts"])
    return {"events": rows, "more": more, "counts": counts, "unread": bad}


def mark_seen(path, kind=""):
    """Root has looked at this kind of log (or all of them): clear its red count."""
    with connect(path) as db:
        top = db.execute("SELECT coalesce(max(id), 0) FROM events").fetchone()[0]
        for k in ([kind] if kind in EVENT_KINDS else EVENT_KINDS):
            put(db, "logs_seen_" + k, str(top))
    return {"ok": True}
