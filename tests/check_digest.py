"""Digest robustness: refs written as "#123", notes with no usable refs, re-digesting the latest import."""
import copy
import json
import os
import sys
import tempfile
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import brain as b  # noqa: E402
import store as s  # noqa: E402
from mocks import Mock  # noqa: E402

passed = []


def check(name, cond):
    if not cond:
        raise AssertionError(name)
    passed.append(name)
    print("PASS", name)


DEMO = json.loads((APP / "demo.json").read_text(encoding="utf-8"))


def batch(tag, count, ts):
    doc = copy.deepcopy(DEMO)
    doc["messages"] = [dict(sender="demo-a" if i % 2 else "demo-b", timestamp=ts + i * 60, type=0,
                            content=f"【{tag}】第{i}条", platformMessageId=f"{tag}-{i}") for i in range(count)]
    return s.packed(doc)


def drain(db):
    out = []
    while (r := b.work(db)) is not None:
        out.append(r)
        if r["status"] == "failed":
            break
    return out


def ai_notes(db):
    with s.connect(db) as c:
        return [(r[0], json.loads(r[1])) for r in c.execute("SELECT body, refs FROM notes WHERE who='AI' ORDER BY id")]


os.environ["PM_TEST_KEY_D"] = "SECRET-D"
M = Mock("D", "openai")
with tempfile.TemporaryDirectory() as t:
    db = Path(t) / "pm.sqlite"
    b.init(db)
    s.ingest(db, batch("一", 6, 1751328000), "json")
    b.switch(db, "D", "openai", M.url + "/v1", "m", "PM_TEST_KEY_D", "root")
    b.grant(db, "root", "测试", "history")
    M.digest = "hash"
    r = drain(db)
    notes = ai_notes(db)
    check("模型把编号写成 #123 时也能存下记忆", r and r[-1]["status"] == "done" and r[-1]["notes"] == 1
          and notes and notes[-1][0] == "D 井号摘要" and len(notes[-1][1]) == 2)

    s.ingest(db, batch("二", 4, 1751400000), "json")
    b.release(db, "root")
    M.digest = "bad"
    r = drain(db)
    with s.connect(db) as c:
        waiting = c.execute("SELECT count(*) FROM records WHERE processed=0").fetchone()[0]
        err = c.execute("SELECT error FROM jobs ORDER BY id DESC LIMIT 1").fetchone()[0]
    check("给了记忆却没有一个可用编号时算失败，消息保持待整理", r[-1]["status"] == "failed" and waiting == 4
          and "没有可用的记录编号" in err)

    M.digest = "none"
    while (x := b.work(db)) is not None and x["status"] != "done":
        pass
    with s.connect(db) as c:
        waiting = c.execute("SELECT count(*) FROM records WHERE processed=0").fetchone()[0]
    before = len(ai_notes(db))
    check("模型确实觉得没有值得记的，算整理完", waiting == 0 and before == len(notes))

    n = b.redigest_last_import(db, "root")
    with s.connect(db) as c:
        waiting = c.execute("SELECT count(*) FROM records WHERE processed=0").fetchone()[0]
        old_done = c.execute("SELECT count(*) FROM records WHERE processed=1 AND body LIKE '【一】%'").fetchone()[0]
        now = s.setting(c, "digest_now")
    check("重新整理最近一次导入：只重置那次导入的消息，旧消息不动", n == 4 and waiting == 4 and old_done == 6 and now == "1")
    M.digest = "hash"
    drain(db)
    after = ai_notes(db)
    check("重新整理后生成新记忆", len(after) == before + 1 and all(i > 6 for i in after[-1][1]))
    check("已被记忆引用的消息不会再重置（避免重复记忆）", b.redigest_last_import(db, "root") == 2)
M.server.shutdown()
print("TOTAL", len(passed))
