"""Shapes seen in a real ChatLab JSONL export (checked by structure only), rebuilt with fictitious data."""
import json
import sys
import tempfile
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
import store as s  # noqa: E402

passed = []


def check(name, cond):
    if not cond:
        raise AssertionError(name)
    passed.append(name)
    print("PASS", name)


def jsonl(messages, members=("demo-a", "demo-b", "fw-1", "fw-2")):
    rows = [{"_type": "header", "meta": {"name": "虚构", "platform": "wechat", "type": "private"}}]
    rows += [{"_type": "member", "platformId": m, "accountName": {"demo-a": "小满", "demo-b": "阿禾"}.get(m, "转发里的人")}
             for m in members]
    rows += [dict(m, _type="message") for m in messages]
    return "\n".join(json.dumps(r, ensure_ascii=False) for r in rows).encode()


def msg(i, sender, content, t=0, **kw):
    return dict(sender=sender, accountName="", timestamp=1751328000 + i * 60, type=t, content=content,
                platformMessageId=f"m{i}", **kw)


with tempfile.TemporaryDirectory() as t:
    db = Path(t) / "t.sqlite"
    s.init(db)
    first = [msg(1, "demo-a", "周日见"), msg(2, "demo-b", "media/阿禾/IMG_001.jpg"),
             msg(3, "demo-a", "media\\小满\\v.mp4"), msg(4, "demo-b", "media/阿禾/a.wav"),
             msg(5, "demo-a", "media/x/report.pdf", 4), msg(6, "demo-b", "好的", 25, replyToMessageId="m1"),
             msg(7, "demo-a", "[聊天记录]", 7, chatRecords=[{"sender": "fw-1", "content": "转发内容"}]),
             msg(8, "demo-b", None)]
    r = s.ingest(db, jsonl(first), "jsonl")
    check("成员表多出转发里的人时，按实际发言的两人导入", r["added"] == 7 and r["skipped"] == 1)
    with s.connect(db) as c:
        bodies = [x[0] for x in c.execute("SELECT body FROM records ORDER BY id")]
        media = [x[0] for x in c.execute("SELECT path FROM media ORDER BY record")]
    check("媒体路径换成标签，文字里不留文件名", bodies[1:5] == ["[图片]", "[视频]", "[语音]", "[文件 .pdf]"]
          and not any("media" in b for b in bodies))
    check("媒体路径另存，统一为正斜杠", media == ["media/阿禾/IMG_001.jpg", "media/小满/v.mp4", "media/阿禾/a.wav",
                                         "media/x/report.pdf"])
    r = s.ingest(db, jsonl([msg(9, "demo-a", "只有我说话的一周")], members=("demo-a", "demo-b")), "jsonl")
    check("之后只有一人发言的补交也能导入", r["added"] == 1)
    for name, bad in [("第三人发言被拒绝", [msg(10, "demo-a", "x"), msg(11, "demo-b", "y"), msg(12, "fw-1", "z")]),
                      ("另一对联系人被拒绝", [msg(13, "demo-a", "x"), msg(14, "fw-2", "y")]),
                      ("发言人不在成员表被拒绝", [msg(15, "demo-a", "x"), msg(16, "ghost", "y")])]:
        try:
            s.ingest(db, jsonl(bad, members=("demo-a", "demo-b", "fw-1", "fw-2")), "jsonl")
        except s.Problem:
            check(name, s.snapshot(db, "both")["stats"]["total"] == 8)
        else:
            raise AssertionError(name)
    with s.connect(db) as c:
        rid, old = c.execute("SELECT id, body FROM records WHERE uid IS NOT NULL ORDER BY id LIMIT 1").fetchone()
    first = s.ingest(db, jsonl([msg(1, "demo-a", "两次导出内容不同的同一条"), msg(20, "demo-b", "再次导出时的新消息")],
                               members=("demo-a", "demo-b")), "jsonl")
    with s.connect(db) as c:
        kept = c.execute("SELECT body FROM records WHERE id=?", (rid,)).fetchone()[0]
        aside = c.execute("SELECT body FROM record_versions WHERE record=?", (rid,)).fetchone()
    check("重叠导出里同一条消息内容不同：保留原版本、新版本另存，新消息照常导入",
          first["added"] == 1 and first["differ"] == 1 and first["differ_ids"] == [rid] and kept == old
          and aside and aside[0] == "两次导出内容不同的同一条")
    first_only = [msg(1, "demo-a", "x")]
    with tempfile.TemporaryDirectory() as t2:
        db2 = Path(t2) / "t.sqlite"
        s.init(db2)
        try:
            s.ingest(db2, jsonl(first_only), "jsonl")
        except s.Problem as e:
            check("首次导入只有一人发言时拒绝", "两个人" in str(e))
        else:
            raise AssertionError("single")
print("TOTAL", len(passed))
