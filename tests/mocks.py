"""Local stand-ins for a Gemini and an OpenAI-compatible service. They record every full request."""
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Mock:
    """Records every full HTTP request it receives and answers like the real protocol."""

    def __init__(self, name, protocol):
        self.name, self.protocol, self.mode, self.got, self.redirect = name, protocol, "ok", [], ""
        self.plan = None   # optional: question -> search plan
        self.catalog = []
        self.lookups = []
        self.images = []   # pictures in the last request (data URLs or mime types)
        self.remember = []   # facts the mock answer asks to remember
        self.digest = None   # None: default notes; "hash": refs written as "#123"; "bad": only unknown refs; "none": no notes
        mock = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                mock.lookups.append((self.path, self.headers.get("Authorization")))
                if self.path != "/v1/models" or mock.mode == "fail":
                    self.send_error(404)
                    return
                data = json.dumps({"data": mock.catalog}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                mock.got.append(dict(path=self.path, headers=dict(self.headers), body=body.decode()))
                if mock.mode == "fail":
                    self.send_response(500)
                    self.end_headers()
                    return
                if mock.mode == "redirect":
                    self.send_response(302)
                    self.send_header("Location", mock.redirect)
                    self.end_headers()
                    return
                doc = json.loads(body)
                if mock.protocol in ("gemini", "vertex"):
                    system, text = doc["systemInstruction"]["parts"][0]["text"], doc["contents"][0]["parts"][0]["text"]
                    mock.images = [p["inlineData"]["mimeType"] for p in doc["contents"][0]["parts"][1:]]
                else:
                    system, text = doc["messages"][0]["content"], doc["messages"][1]["content"]
                    if isinstance(text, list):   # text plus attached pictures
                        mock.images = [p["image_url"]["url"] for p in text if p["type"] == "image_url"]
                        text = next(p["text"] for p in text if p["type"] == "text")
                    # Like the Codex upstream: json_object needs "json" in the input messages, not only in system.
                    if doc.get("response_format", {}).get("type") == "json_object" and "json" not in text.lower():
                        data = json.dumps({"error": {"message": "input messages must contain the word 'json'"}}).encode()
                        self.send_response(400)
                        self.send_header("Content-Length", str(len(data)))
                        self.end_headers()
                        self.wfile.write(data)
                        return
                    text = text.replace("\n\n（只返回 json 对象。）", "")
                ids = [int(x) for x in re.findall(r"\[#(\d+) ", text)]
                if "检索计划" in system:
                    import store   # the app folder is on sys.path in every check
                    question = text.rsplit("问题：", 1)[-1]
                    out = mock.plan(question) if mock.plan else {
                        "searches": [{"words": w, "limit": 10} for w in store.terms(question)[:6]]}
                elif "整理长期记忆" in system:
                    out = {"notes": [{"text": f"{mock.name} 摘要", "refs": ids[:1]},
                                     {"text": "无出处的摘要", "refs": [999999]}]}
                    if mock.digest == "hash":
                        out = {"notes": [{"text": f"{mock.name} 井号摘要", "refs": [f"#{i}" for i in ids[:2]]}]}
                    elif mock.digest == "bad":
                        out = {"notes": [{"text": "编号都不对", "refs": ["#999999"]}]}
                    elif mock.digest == "none":
                        out = {"notes": []}
                else:
                    out = {"answer": f"【原话】见引用。【推测】无。({mock.name})", "cites": ids[:2],
                           "remember": mock.remember}
                out = json.dumps(out, ensure_ascii=False)
                if mock.protocol in ("gemini", "vertex"):
                    reply = {"candidates": [{"content": {"parts": [{"text": out}]}}],
                             "usageMetadata": {"totalTokenCount": 11, "promptTokenCount": 8}}
                else:
                    reply = {"choices": [{"message": {"content": out}}], "usage": {"total_tokens": 7}}
                data = json.dumps(reply).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def since(self, n):
        return self.got[n:]

    def text(self, n=0):
        return "\n".join(r["body"] for r in self.got[n:])
