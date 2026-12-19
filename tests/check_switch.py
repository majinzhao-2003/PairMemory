"""A -> B -> A with two local mock services. Fictitious data only, no internet, prints no message text.

Run from the repository root:  python -B tests/check_switch.py
"""
import copy
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from mocks import Mock  # noqa: E402
import store as s   # noqa: E402
import brain as b   # noqa: E402

KEYS = {"PM_TEST_KEY_A": "TEST-SECRET-A", "PM_TEST_KEY_B": "TEST-SECRET-B"}
os.environ.update(KEYS)
DEMO = json.loads((APP / "demo.json").read_bytes())
NOW = int(time.time())
passed = []


def check(name, cond):
    if not cond:
        raise AssertionError(name)
    passed.append(name)
    print("PASS", name)


def batch(tag, count, ts):
    doc = copy.deepcopy(DEMO)
    doc["messages"] = [dict(sender="demo-a" if i % 2 else "demo-b", timestamp=ts + i * 60, type=0,
                            content=f"【{tag}】第{i}条") for i in range(count)]
    return s.packed(doc)


def drain(db):
    out = []
    while (r := b.work(db)) is not None:
        out.append(r["status"])
        if r["status"] == "failed":
            break
    return out


def secrets_ok(mock, own):
    """Body never contains any key; the header carries only this provider's own key."""
    for r in mock.got:
        if any(v in r["body"] for v in KEYS.values()):
            return False
        hdr = json.dumps(r["headers"])
        if any(v in hdr for k, v in KEYS.items() if k != own) or KEYS[own] not in hdr:
            return False
    return True


A, B = Mock("A", "gemini"), Mock("B", "openai")
print(sys.version.split()[0], "SQLite", s.sqlite3.sqlite_version)

with tempfile.TemporaryDirectory() as t:
    db = Path(t) / "pm.sqlite"
    b.init(db)
    s.ingest(db, s.packed(DEMO), "json")                      # history stored before any provider
    with s.connect(db) as c:
        s.note(c, "both", "a", "【共同手动】阿禾喝热桂花乌龙不加糖")
        s.note(c, "a", "a", "【甲私密】阿禾喝乌龙别加糖")
        s.note(c, "b", "b", "【乙私密】阿禾喝东西爱挑剔")
        s.note(c, "both", "a", "【共同无关】周末修车")
        s.post(c, "a", "a", "【对话历史】甲之前问过的话")
        manual = {r["id"]: r["body"] for r in c.execute("SELECT * FROM notes WHERE who<>'AI'")}

    # 1. First provider A. Switching sends nothing, even with an unprocessed history.
    b.switch(db, "A", "gemini", A.url + "/v1beta", "mock-a", "PM_TEST_KEY_A")
    check("切到 A 时不外发，未授权的历史留在本地", drain(db) == [] and A.got == [] and b.status(db)["local_only"] == 6)

    # 2. The users' one-time authorization for the history goes only to A.
    check("显式授权 6 条历史给 A", b.grant(db, "admin", "两人同意交给首个服务建立记忆", "history") == 6)
    check("A 整理历史并写入带出处的摘要", drain(db) == ["done"] and len(A.got) == 1)
    with s.connect(db) as c:
        ai = c.execute("SELECT body, refs FROM notes WHERE who='AI'").fetchall()
    check("无效出处的摘要被丢弃", [r["body"] for r in ai] == ["A 摘要"] and json.loads(ai[0]["refs"]))

    # 3. A new batch arrives under A, but A is down: an unfinished old job.
    s.ingest(db, batch("X1积压", 3, NOW - 3600), "json")
    A.mode = "fail"
    check("A 故障，X1 任务失败待重试", drain(db) == ["failed"] and "X1积压" in A.text(1))
    A.mode = "ok"
    a_before_b = len(A.got)

    # 4. Switch to B. Nothing old goes to B: not history, not X1, not the failed job.
    b.switch(db, "B", "openai", B.url + "/v1", "mock-b", "PM_TEST_KEY_B")
    check("切到 B：旧任务作废，B 收到 0 个请求", drain(db) == [] and B.got == [])
    with s.connect(db) as c:
        check("切换前未处理的 X1 留在本地", c.execute("SELECT count(*) FROM jobs WHERE status='stale'").fetchone()[0] == 1
              and b.status(db)["local_only"] == 3)

    # 5. Restart: reopen and run a fresh worker. Still nothing old.
    b.init(db)
    check("重启后重新运行，B 仍为 0 请求、A 无新增", drain(db) == [] and B.got == [] and len(A.got) == a_before_b)

    # 6. Re-importing the same X1 file creates no new work.
    r = s.ingest(db, batch("X1积压", 3, NOW - 3600), "json")
    check("重复补交 X1 不产生新任务", r["added"] == 0 and drain(db) == [] and B.got == [])

    # 7. New records after the switch go to B only. A failure is retried on B, never on A.
    s.ingest(db, batch("X2新增", 4, NOW - 600), "json")
    B.mode = "fail"
    drain(db)
    B.mode = "ok"
    check("B 故障后重试仍只发给 B", drain(db) == ["done"] and len(B.got) == 2 and len(A.got) == a_before_b)
    body = B.text()
    check("B 只收到 X2，没有历史、X1 或其他标记",
          "X2新增" in body and not any(m in body for m in
          ["X1积压", "植物园", "桂花", "私密", "共同手动", "共同无关", "对话历史"]))

    # 8. A merged monthly export: old-dated lines first stored now still count as new (by first storage).
    s.ingest(db, batch("迟到补录", 2, NOW - 20 * 86400), "json")
    check("切换后首次入库的近期旧日期消息交给 B", drain(db) == ["done"] and "迟到补录" in B.text(2))
    # A whole old archive is held locally until an admin releases it.
    s.ingest(db, batch("旧档补录", 3, NOW - 400 * 86400), "json")
    check("整段旧档补录先留本地", drain(db) == [] and len(B.got) == 3 and b.status(db)["held"] == 3)

    # 9. Asking as account a through B: a search plan (question and history size only), then the answer
    # with the question, relevant notes allowed for a, and the original lines found locally.
    n = len(B.got)
    ans = b.ask(db, "a", "阿禾喝什么？")
    req = B.since(n)
    plan_req = req[0]["body"] if len(req) == 2 else ""
    q = req[1]["body"] if len(req) == 2 else ""
    check("提问发 2 个请求给 B（检索规划 + 回答），A 没有收到", len(req) == 2 and len(A.got) == a_before_b)
    check("检索规划只含问题和记录规模，不含原话、记忆或密钥",
          "检索计划" in plan_req and "阿禾喝什么" in plan_req and not any(
              m in plan_req for m in ["桂花", "植物园", "私密", "共同手动", "SECRET"]))
    check("回答请求含问题、甲可见的相关记忆和带日期的原话",
          all(m in q for m in ["阿禾喝什么", "【共同手动】", "【甲私密】", "热桂花乌龙", "2025-03-08"]))
    check("回答请求不含乙私密、无关记忆、对话历史、旧档和密钥",
          not any(m in q for m in ["乙私密", "共同无关", "对话历史", "旧档补录", "X2新增", "SECRET"]))
    check("回答附带 NAS 上的原话出处", ans["cites"] and all(e["text"] for e in ans["quotes"]) and ans["provider"] == "B")
    n = len(B.got)
    check("没有证据时也交给模型回答（原话写「无」），以便记下提问里说的新信息",
          b.ask(db, "a", "他们去火星了吗？") and len(B.got) == n + 2
          and "检索计划" in B.got[-2]["body"] and "相关原话：\\n无" in B.got[-1]["body"])
    # Facts the asker states in a question become memories: private in 1:1, shared in a group.
    B.remember = ["阿禾下周三要去上海出差"]
    r = b.ask(db, "a", "阿禾下周三要去上海出差，记一下")
    with s.connect(db) as c:
        mine = [x[0] for x in c.execute("SELECT body FROM notes WHERE scope='a' AND who='AI' AND body LIKE '%上海出差%'")]
    check("单聊里说的新信息记进提问人的私人记忆，并注明来源和日期",
          r["remembered"] == ["阿禾下周三要去上海出差"] and len(mine) == 1 and "在问答中提到" in mine[0])
    b.ask(db, "a", "阿禾下周三要去上海出差，记一下")
    with s.connect(db) as c:
        check("同一件事不会重复记", c.execute("SELECT count(*) FROM notes WHERE body LIKE '%上海出差%'").fetchone()[0] == 1)
    B.remember = ["两人计划明年春天去大理"]
    n = len(B.got)
    r = b.ask(db, "a", "阿禾喝什么？我们明年春天去大理", shared=True, chan="g1@chatroom")
    q = B.got[-1]["body"] if len(B.got) == n + 2 else ""
    with s.connect(db) as c:
        both = c.execute("SELECT count(*) FROM notes WHERE scope='both' AND body LIKE '%大理%'").fetchone()[0]
    check("群聊提问只用共同记忆，不带提问人的私人记忆和单聊对话", "【共同手动】" in q and "【甲私密】" not in q
          and "上海出差" not in q and "刚才的对话" not in q)
    check("群聊里说的新信息记进共同记忆", both == 1 and r["remembered"] == ["两人计划明年春天去大理"])
    B.remember = []
    # The model can look records up by date and order itself, which memories alone cannot answer.
    B.plan = lambda question: {"searches": [{"words": "", "order": "earliest", "limit": 2}], "count": None}
    n = len(B.got)
    ans = b.ask(db, "a", "我们第一次聊天是哪一天？")
    first = B.got[-1]["body"] if len(B.got) == n + 2 else ""
    check("问第一次聊天：按时间最早检索，回答请求带最早两条原话和日期",
          "周日去海边还是植物园" in first and "2025-03-07" in first and "下午三点在南门见" not in first)
    B.plan = lambda question: {"searches": [{"words": "", "from": "2025-03-08", "to": "2025-03-08"}]}
    n = len(B.got)
    b.ask(db, "a", "2025年3月8日我们聊了什么？")
    day = B.got[-1]["body"] if len(B.got) == n + 2 else ""
    check("问某一天：按日期范围检索当天原话", "下午三点在南门见" in day and "周日去海边还是植物园" not in day)
    B.plan = lambda question: {"searches": [], "count": {"words": "植物园", "by": "day"}}
    n = len(B.got)
    b.ask(db, "a", "植物园提过几次？")
    cnt = B.got[-1]["body"] if len(B.got) == n + 2 else ""
    check("问次数：本地统计后交给模型", "「植物园」共 3 条" in cnt)
    B.plan = lambda question: {"searches": [{"words": "旧档补录"}]}
    n = len(B.got)
    b.ask(db, "a", "旧档补录说了什么？")
    check("暂留本地的旧档不会因为检索被发出", "【旧档补录】" not in "".join(r["body"] for r in B.since(n)))
    B.plan = None
    try:
        b.ask(db, "both", "阿禾喝什么？")
    except s.Problem:
        check("共享范围不能直接提问（必须来自个人登录）", True)
    else:
        raise AssertionError("scope")

    # 10. Back to A. B's unfinished work stays local and A gets nothing automatically.
    s.ingest(db, batch("X3在B未处理", 2, NOW - 300), "json")
    B.mode = "fail"
    drain(db)
    B.mode = "ok"
    nb = len(B.got)
    b.switch(db, "A", "gemini", A.url + "/v1beta", "mock-a", "PM_TEST_KEY_A")
    check("切回 A：B 的旧任务不转给 A", drain(db) == [] and len(A.got) == a_before_b and len(B.got) == nb)
    with s.connect(db) as c:
        check("切回 A 复用同一服务配置", c.execute("SELECT count(*) FROM providers").fetchone()[0] == 2)
    s.ingest(db, batch("X4回到A", 2, NOW - 60), "json")
    drain(db)
    new_a = A.text(a_before_b)
    check("回到 A 后只把新记录交给 A",
          "X4回到A" in new_a and not any(m in new_a for m in ["X2新增", "X3在B未处理", "迟到补录", "旧档补录"]))

    # 11. A redirect to B is refused and not followed.
    s.ingest(db, batch("X5跳转", 1, NOW - 30), "json")
    A.mode, A.redirect = "redirect", B.url + "/v1/chat/completions"
    nb, na = len(B.got), len(A.got)
    check("A 要求跳转到 B 时拒绝跟随", drain(db) == ["failed"] and len(B.got) == nb and len(A.got) == na + 1)
    A.mode = "ok"

    # 12. Keys and confirmed memories.
    check("请求正文从不含密钥，每家只收到自己的密钥", secrets_ok(A, "PM_TEST_KEY_A") and secrets_ok(B, "PM_TEST_KEY_B"))
    with s.connect(db) as c:
        now_manual = {r["id"]: r["body"] for r in c.execute("SELECT * FROM notes WHERE who<>'AI' AND active=1")}
    check("多次切换不改写手动记忆", now_manual == manual)
    os.environ.pop("PM_TEST_KEY_A")
    try:
        b.ask(db, "a", "阿禾喝什么？")
    except s.Problem as e:
        check("缺少密钥时不发请求", "缺少环境变量" in str(e) and len(A.got) == na + 1)
    os.environ.update(KEYS)

    # 13. Releasing the held archive is an explicit, logged action, and only for the current provider.
    s.ingest(db, batch("旧档二", 2, NOW - 300 * 86400), "json")
    check("切回 A 后的旧档同样先留本地", drain(db) == ["done"] and b.status(db)["held"] == 5)
    check("放行只覆盖当前时期暂留的旧档", b.grant(db, "admin", "测试放行旧档", "held") == 2)
    check("放行后交给当前服务，B 时期的旧档和积压仍留本地",
          drain(db) == ["done"] and "旧档二" in A.text(len(A.got) - 1)
          and not any(m in A.text(na) for m in ["旧档补录", "X1积压", "X3在B未处理"]))
    try:
        b.grant(db, "admin", "试图转交 B 的积压", "backlog")
    except s.Problem:
        check("不能把前一家服务的积压转交给当前服务", b.status(db)["local_only"] == 5)
    else:
        raise AssertionError("backlog")
    st = b.status(db)
    print("STATUS", json.dumps({k: st[k] for k in ("epoch", "local_only", "held", "waiting", "failed_calls")}),
          json.dumps(st["sent"], ensure_ascii=False))

    # 13b. Hitting the daily cap pauses digesting without using up the job's attempts.
    with s.connect(db) as c:
        used = c.execute("SELECT count(*) FROM calls").fetchone()[0]
        s.put(c, "daily_calls", str(used))
    s.ingest(db, batch("上限测试", 2, NOW - 20), "json")
    n = len(A.got)
    check("达到上限时不发请求、不消耗重试次数", b.work(db) is None and len(A.got) == n)
    with s.connect(db) as c:
        s.put(c, "daily_calls", str(used + 5))
    check("调高上限后继续整理", drain(db) == ["done"] and "上限测试" in A.text(n))

    # 13c. A cheaper model for bulk digesting, same provider; questions keep the main model.
    b.set_digest_model(db, "mock-cheap")
    s.ingest(db, batch("便宜模型", 2, NOW - 10), "json")
    n = len(A.got)
    drain(db)
    check("整理改用便宜模型，仍发给同一家", len(A.got) == n + 1 and "/models/mock-cheap:" in A.got[-1]["path"])
    b.ask(db, "a", "阿禾喝什么？")
    check("提问仍用主模型", "/models/mock-a:" in A.got[-1]["path"])
    st = b.status(db)["sent"][0]
    check("分开记录输入和输出 tokens", st["tokens_in"] > 0 and st["tokens_out"] > 0 and "mock-cheap" in st["models"])
    b.switch(db, "B", "openai", B.url + "/v1", "mock-b", "PM_TEST_KEY_B")
    with s.connect(db) as c:
        check("换服务商时清空整理用模型", s.setting(c, "digest_model") == "")
    try:
        b.set_digest_model(db, "bad model;")
    except s.Problem:
        check("非法模型名被拒绝", True)

# 14. Concurrent imports and switches: every record lands on exactly one side of each boundary.
with tempfile.TemporaryDirectory() as t:
    db = Path(t) / "race.sqlite"
    b.init(db)
    b.switch(db, "A", "gemini", A.url + "/v1beta", "mock-a", "PM_TEST_KEY_A")
    errors = []

    def importer(k):
        try:
            for j in range(8):
                s.ingest(db, batch(f"并发{k}-{j}", 5, NOW - 5000 + k * 400 + j * 30), "json")
        except Exception as e:  # noqa: BLE001
            errors.append(repr(e))

    def switcher():
        try:
            for i in range(6):
                b.switch(db, "AB"[i % 2], "openai" if i % 2 else "gemini",
                         (B.url + "/v1") if i % 2 else (A.url + "/v1beta"), "mock", f"PM_TEST_KEY_{'AB'[i % 2]}")
                time.sleep(0.01)
        except Exception as e:  # noqa: BLE001
            errors.append(repr(e))

    ts = [threading.Thread(target=importer, args=(k,)) for k in range(4)] + [threading.Thread(target=switcher)]
    [x.start() for x in ts]
    [x.join() for x in ts]
    with s.connect(db) as c:
        eps = c.execute("SELECT id, boundary FROM epochs ORDER BY id").fetchall()
        bad = 0
        for i, e in enumerate(eps):
            hi = eps[i + 1]["boundary"] if i + 1 < len(eps) else 1 << 62
            bad += c.execute("SELECT count(*) FROM records r JOIN stamps st ON st.record=r.id "
                             "WHERE r.id>? AND r.id<=? AND st.epoch<>?", (e["boundary"], hi, e["id"])).fetchone()[0]
        total = c.execute("SELECT count(*) FROM records").fetchone()[0]
        stamped = c.execute("SELECT count(*) FROM stamps").fetchone()[0]
    check("并发导入与切换串行化，160 条记录各自落在唯一分界内",
          not errors and total == 160 and stamped == 160 and bad == 0 and len(eps) == 7)

# 15. Proxy: only the CONNECT line reaches the proxy; the key and the text stay inside TLS.
import socket  # noqa: E402
seen = []
lsock = socket.socket()
lsock.bind(("127.0.0.1", 0))
lsock.listen(1)


def fake_proxy():
    c, _ = lsock.accept()
    seen.append(c.recv(65536))
    c.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
    c.close()


threading.Thread(target=fake_proxy, daemon=True).start()
os.environ["PM_PROXY"] = f"http://127.0.0.1:{lsock.getsockname()[1]}"
ep = {"protocol": "gemini", "base": "https://generativelanguage.googleapis.com/v1beta", "model": "m",
      "key_ref": "PM_TEST_KEY_A"}
try:
    b.http_post(*b.build(ep, "规则", "【不该被代理看到】"))
except s.Problem:
    pass
got = seen[0].decode(errors="replace") if seen else ""
check("代理只收到 CONNECT 目标，看不到密钥和正文",
      got.startswith("CONNECT generativelanguage.googleapis.com:443") and "SECRET" not in got and "不该" not in got)
check("本地网络的服务不走代理", b.proxy_for("192.0.2.10") is None and b.proxy_for("ollama") is None)
os.environ.pop("PM_PROXY")

# 16. Vertex AI next to AI Studio: picked from presets, models from dropdowns, cost per model.
V = Mock("V", "vertex")
KEYS["PM_TEST_KEY_V"] = "TEST-SECRET-V"
os.environ.update(KEYS)
b.PRESETS["test_aistudio"] = dict(name="AI Studio 测试", protocol="gemini", base=A.url + "/v1beta", key_ref="PM_TEST_KEY_A")
b.PRESETS["test_vertex"] = dict(name="Vertex 测试", protocol="vertex", base=V.url + "/v1", key_ref="PM_TEST_KEY_V")
with tempfile.TemporaryDirectory() as t:
    db = Path(t) / "v.sqlite"
    b.init(db)
    s.ingest(db, s.packed(DEMO), "json")
    r1 = b.use_preset(db, "test_aistudio", "gemini-4-neon", "gemini-4-hydrogen", "root")
    r2 = b.use_preset(db, "test_aistudio", "gemini-4-neon", "gemini-3.8-flash", "root")
    with s.connect(db) as c:
        check("同一服务只换模型不算切换", r1["switched"] and not r2["switched"]
              and c.execute("SELECT count(*) FROM epochs").fetchone()[0] == 1
              and b.models_of(c, b.current(c)) == ("gemini-4-neon", "gemini-3.8-flash"))
    b.grant(db, "root", "测试", "history")
    drain(db)
    n = len(A.got)
    b.ask(db, "a", "阿禾喝什么？")
    check("问答用问答模型，整理用整理模型", "/models/gemini-3.8-flash:" in A.got[n - 1]["path"]
          and all("/models/gemini-4-neon:" in r["path"] for r in A.got[n:]))
    r3 = b.use_preset(db, "test_vertex", "gemini-4-neon", "gemini-4-hydrogen", "root")
    s.ingest(db, batch("Vertex新增", 3, NOW - 100), "json")
    drain(db)
    b.ask(db, "a", "阿禾喝什么？")
    check("切到 Vertex：新记录只交给 Vertex，走 publishers 地址和自己的密钥",
          r3["switched"] and V.got and all("/v1/publishers/google/models/" in r["path"] for r in V.got)
          and "Vertex新增" in V.text() and secrets_ok(V, "PM_TEST_KEY_V") and "Vertex新增" not in A.text())
    u = b.usage(db)
    by = {(m["provider"], m["model"]): m for m in u["models"]}
    hyd = by.get(("Vertex 测试", "gemini-4-hydrogen"))
    check("费用按服务和模型分开统计",
          len(by) == 4 and hyd and hyd["kinds"] == {"整理记忆": 1} and hyd["cost"] > 0
          and abs(u["total"]["cost"] - sum(m["cost"] for m in u["models"])) < 1e-5)
    os.environ["PM_VERTEX_PROJECT"] = "my-project-123"
    path = b.build(dict(protocol="vertex", base="https://aiplatform.googleapis.com/v1", model="gemini-4-neon",
                        key_ref="PM_TEST_KEY_V"), "x", "y")[3]
    check("设置项目 ID 时改用项目地址", path == "/v1/projects/my-project-123/locations/global/publishers/google/models/gemini-4-neon:generateContent")
    os.environ.pop("PM_VERTEX_PROJECT")
    with s.connect(db) as c:
        c.execute("UPDATE stamps SET held=1 WHERE record IN (SELECT id FROM records WHERE body LIKE '%Vertex新增%' LIMIT 1)")
        c.execute("UPDATE records SET processed=0 WHERE body LIKE '%Vertex新增%'")
        c.execute("DELETE FROM job_items")
    n = b.release(db, "root")
    with s.connect(db) as c:
        check("更新记忆按钮放行暂留旧档并要求立即整理", n == 1 and s.setting(c, "digest_now") == "1")
os.environ["PM_TEST_KEY_V"] = os.environ.get("PM_TEST_KEY_V", "test")
body = json.loads(b.build(dict(protocol="gemini", base="https://x/v1beta", model="m", key_ref="PM_TEST_KEY_V"),
                          "x", "y", [("image/png", "QUJD")])[5])
check("Gemini 请求把图片放在 inlineData 里", body["contents"][0]["parts"][1] == {"inlineData": {"mimeType": "image/png", "data": "QUJD"}})
V.server.shutdown()
A.server.shutdown()
B.server.shutdown()
print("TOTAL", len(passed))
