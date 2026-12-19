"""Check a real ChatLab export on your own computer before importing it. Prints structure and counts only.

Usage from the repository root:
  python -B tests/check_export.py "CHATLAB-JSONL/example.jsonl"

Nothing is uploaded, nothing leaves this computer, and no message text, names or file names are printed.
The import itself is rehearsed in a temporary database that is deleted afterwards.
"""
from collections import Counter
from pathlib import Path
import io
import json
import re
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import store as s   # noqa: E402
import brain as b   # noqa: E402

PATHLIKE = re.compile(r"[\\/].+\.([A-Za-z0-9]{2,5})$")


def shape(v):
    if isinstance(v, str):
        m = PATHLIKE.search(v)
        return f"路径(.{m.group(1).lower()})" if m and len(v) < 400 else "文字"
    return type(v).__name__


def mask(v):
    parts = re.split(r"[\\/]", v.strip())
    keep = {"media", ".", ".."}
    out = [x if x in keep or re.fullmatch(r"[A-Za-z]:", x) else "<名>" for x in parts[:-1]]
    ext = parts[-1].rsplit(".", 1)[-1].lower() if "." in parts[-1] else ""
    return "/".join(out + ["<名>." + ext if ext else "<名>"])


def rows(raw, suffix):
    if suffix == "json":
        doc = json.loads(raw.decode("utf-8-sig"))
        yield {"_type": "header", **{k: v for k, v in doc.items() if k not in ("members", "messages")}}
        for m in doc.get("members", []):
            yield dict(m, _type="member")
        for m in doc.get("messages", []):
            yield dict(m, _type="message")
    else:
        for line in io.BytesIO(raw[3:] if raw.startswith(b"\xef\xbb\xbf") else raw):
            if line.strip():
                yield json.loads(line)


def main(path):
    path = Path(path)
    suffix = path.suffix.lower().lstrip(".")
    raw = path.read_bytes()
    print(f"文件大小 {len(raw) / 1024 / 1024:.1f} MB（上限 64 MB）", "超出上限，需要拆分" if len(raw) > 64 << 20 else "")
    kinds, keys, shapes, types, exts = Counter(), Counter(), {}, Counter(), Counter()
    media_keys, found, missing, no_id, ms, text_ok = Counter(), 0, 0, 0, 0, 0
    recognized, other = Counter(), Counter()
    cats, tags = Counter(), {}
    first = last = None
    senders = set()
    header = {}
    members = 0
    for r in rows(raw, suffix):
        kind = r.get("_type", "?")
        kinds[kind] += 1
        if kind == "header":
            header = r
        elif kind == "member":
            members += 1
        elif kind == "message":
            senders.add(str(r.get("sender")))
            for k, v in r.items():
                keys[k] += 1
                shapes.setdefault(k, Counter())[shape(v)] += 1
                if isinstance(v, str) and k not in ("content",) and PATHLIKE.search(v) and len(v) < 400:
                    media_keys[k] += 1
                    exts[PATHLIKE.search(v).group(1).lower()] += 1
                    p = Path(v.replace("\\", "/"))
                    target = p if p.is_absolute() else path.parent / p
                    if target.exists():
                        found += 1
                    else:
                        missing += 1
            c = r.get("content")
            if isinstance(c, str) and PATHLIKE.search(c.strip()) and "\n" not in c and len(c) < 400:
                rel, _ = s.media_of(c)
                if rel:
                    recognized[mask(c)] += 1
                    if (path.parent / rel).exists():
                        found += 1
                    else:
                        missing += 1
                else:
                    other[mask(c)] += 1
            types[str(r.get("type"))] += 1
            if isinstance(c, str) and c.strip():
                rel, label = s.media_of(c)
                mt = r.get("type") if isinstance(r.get("type"), int) else 0
                cats[s.category(mt, label, rel)] += 1
                if mt in (7, 24, 99, 27):
                    # Only a short leading [tag] and whether a web address is present; never the text.
                    m = re.match(r"\s*\[([^\]\n]{1,6})\]", c)
                    tag = ("[" + m.group(1) + "]") if m else "无标签"
                    tag += "+网址" if re.search(r"https?://", c) else ""
                    tags.setdefault(mt, Counter())[tag] += 1
            if not r.get("platformMessageId"):
                no_id += 1
            ts = r.get("timestamp")
            if isinstance(ts, (int, float)):
                ms += ts > 1e11
                first = ts if first is None else min(first, ts)
                last = ts if last is None else max(last, ts)
            if isinstance(r.get("content"), str) and r["content"].strip():
                text_ok += 1
    meta = header.get("meta", {})
    print("行类型", dict(kinds))
    print("聊天类型", meta.get("type"), "平台", meta.get("platform"), "成员数", members, "发言人数", len(senders))
    print("消息字段", {k: dict(shapes[k]) for k in keys})
    print("消息 type 分布", dict(types.most_common(12)))
    print("有文字的消息", text_ok, "缺少 platformMessageId", no_id)
    if first is not None:
        unit = "毫秒（需要换算）" if ms else "秒"
        print("时间单位", unit, "范围", s.stamp(first / (1000 if ms else 1)), "至", s.stamp(last / (1000 if ms else 1)))
    print("其他字段里的文件路径", dict(media_keys), dict(exts.most_common(10)))
    print("正文里识别为媒体的路径样式", dict(recognized.most_common(6)), f"文件存在 {found}，找不到 {missing}")
    print("正文里像路径但未识别的样式", dict(other.most_common(6)))
    print("检索分类", {s.CATS.get(k, k): n for k, n in cats.most_common()})
    for mt, cnt in sorted(tags.items()):
        print(f"type {mt} 的开头标签（只列出现 3 次以上的）", {k: n for k, n in cnt.most_common(12) if n >= 3})

    with tempfile.TemporaryDirectory() as t:
        db = Path(t) / "rehearsal.sqlite"
        b.init(db)
        start = time.time()
        try:
            r = s.ingest(db, raw, suffix)
            print("演练导入结果", r)
        except s.Problem as e:
            print("演练导入被拒绝：", e)
        print(f"演练耗时 {time.time() - start:.0f} 秒")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
