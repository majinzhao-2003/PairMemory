"""Confirm bindings, actual outbound fields and speaker-specific results on fictitious data."""
import json
import os
from pathlib import Path
import sys
import tempfile

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
from mocks import Mock
import brain as b
import store as s

passed = []


def check(label, ok):
    if not ok:
        raise AssertionError(label)
    print("PASS", label)
    passed.append(label)


def payload(request):
    doc = json.loads(request["body"])
    return doc["contents"][0]["parts"][0]["text"]


def header(request):
    return json.loads(payload(request).splitlines()[0].removeprefix("账号对应："))


os.environ["PM_TEST_IDENTITY"] = "fixture-only"
model = Mock("local", "gemini")
with tempfile.TemporaryDirectory() as tmp:
    db = Path(tmp) / "test.sqlite"
    b.init(db)
    s.ingest(db, (APP / "demo.json").read_bytes(), "json")
    b.switch(db, "mock", "gemini", model.url + "/v1beta", "model", "PM_TEST_IDENTITY")
    b.grant(db, "root", "虚构样例首次整理", "history")
    with s.connect(db) as c:
        c.execute("CREATE TABLE accounts(id TEXT PRIMARY KEY,name TEXT,pw TEXT)")
        c.executemany("INSERT INTO accounts VALUES(?,?,'fixture-private')",
                      [("a", "甲君"), ("b", "乙君"), ("root", "管理员")])
        s.put(c, "speaker_a", "阿禾")
        s.put(c, "speaker_b", "小满")
        s.note(c, "a", "a", "甲私有计划")
        s.note(c, "b", "b", "乙私有计划")
        s.post(c, "a", "assistant", "我还不知道你是谁。")
    b.init(db)
    before = b.status(db)
    a = {"姓名": "甲君", "微信昵称": "阿禾"}
    other = {"姓名": "乙君", "微信昵称": "小满"}
    result = b.ask(db, "a", "PairMemory，你知道我是谁吗？")
    check("重开数据库后只按账号表和明确绑定回答", result["answer"].startswith("你是甲君，微信昵称是「阿禾」")
          and "你对象是乙君，微信昵称是「小满」" in result["answer"] and not model.got)
    model.plan = lambda _: {"searches": [{"speaker": "我", "order": "earliest", "limit": 1}],
                            "count": {"speaker": "乙君", "by": "day", "words": "南门"}}
    answer = b.ask(db, "a", "我是谁？我最早说了什么？我对象提过几次南门？")
    check("复合问题两次请求都用当前绑定", len(model.got) == 2 and all(
        header(r) == {"当前提问人": a, "对方": other} for r in model.got))
    check("检索条件按提问者筛选而非消息顺序", [q["id"] for q in answer["quotes"]] == [2])
    check("按对方姓名统计时只数对方的原话", "小满「南门」共 1 条" in payload(model.got[-1]))
    check("账号密码、平台 ID、管理员和对方私密笔记不外发",
          not any(m in model.text() for m in ("fixture-private", "demo-a", "demo-b", "管理员", "乙私有")))
    model.plan = lambda _: {"searches": [{"speaker": "我对象", "order": "earliest", "limit": 1}]}
    reply = b.ask(db, "b", "我对象最早发了什么？")
    check("另一个人发问时角色对调", header(model.got[-1]) == {"当前提问人": other, "对方": a}
          and [q["id"] for q in reply["quotes"]] == [2])
    check("身份问答没有触发补发旧记录", before["waiting"] == b.status(db)["waiting"]
          and all("整理长期记忆" not in r["body"] for r in model.got))
    check("正常整理只带姓名与微信昵称，不带个人记忆和提问角色",
          b.work(db)["status"] == "done" and header(model.got[-1]) == [a, other]
          and "私有" not in payload(model.got[-1]) and "当前提问人" not in payload(model.got[-1]))
    b.ping(db)
    check("测试连接不附带身份", "甲君" not in payload(model.got[-1]) and "小满" not in payload(model.got[-1]))
    with s.connect(db) as c:
        s.put(c, "speaker_a", "无效昵称")
    check("失效昵称不能充当绑定", "尚未绑定" in b.ask(db, "a", "我是谁")["answer"])
    model.plan = lambda _: {"searches": [{"speaker": "我", "order": "earliest"}],
                            "count": {"speaker": "我"}}
    reply = b.ask(db, "a", "我说过几句话？")
    check("无法确定说话人时不会将双方的消息都算为本人", not reply["quotes"]
          and "统计：" not in payload(model.got[-1]) and header(model.got[-1])["当前提问人"]["微信昵称"] is None)
    with s.connect(db) as c:
        s.put(c, "speaker_a", "小满")
        s.put(c, "speaker_b", "阿禾")
    with s.connect(db) as c:
        speakers = [r[0] for r in c.execute("SELECT speaker FROM records ORDER BY id")]
    check("修改绑定立即生效，不修改历史消息或重排整理任务",
          "你是甲君，微信昵称是「小满」" in b.ask(db, "a", "我是谁？")["answer"]
          and speakers == ["小满", "阿禾", "阿禾", "小满", "阿禾", "小满"]
          and b.status(db)["waiting"] == 0 and b.work(db) is None)
model.server.shutdown()
print("TOTAL", len(passed))
