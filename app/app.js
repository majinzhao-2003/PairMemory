"use strict";
// PairMemory web page. All text from the server is set with textContent; no HTML from data.
const $ = (sel) => document.querySelector(sel);
let home = null;
let admin = null;
let current = "ask";

const ICONS = {
  ask: '<path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12Z"/><path d="M9.5 10a2.5 2.5 0 1 1 3.5 2.3c-.6.3-1 .8-1 1.5V14"/><path d="M12 17h.01"/>',
  chat: '<path d="M4 5h16v11H8l-4 4z"/><path d="M8 9h8M8 12h5"/>',
  memory: '<path d="M12 3l2.6 5.3 5.9.9-4.3 4.1 1 5.8L12 16.4 6.8 19.1l1-5.8L3.5 9.2l5.9-.9z"/>',
  import: '<path d="M12 4v11M7 10l5 5 5-5"/><path d="M4 18v2h16v-2"/>',
  settings: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
  admin: '<path d="M12 3l8 3v6c0 4.5-3.4 8.3-8 9-4.6-.7-8-4.5-8-9V6z"/><path d="M9 12l2 2 4-4"/>',
  logout: '<path d="M15 4h4v16h-4"/><path d="M10 8l-4 4 4 4M6 12h10"/>',
  close: '<path d="M6 6l12 12M18 6L6 18"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/>',
  send: '<path d="M4 12l16-8-6 16-2.5-6.5z"/>',
  file: '<path d="M14 3H6v18h12V7z"/><path d="M14 3v4h4"/>',
  left: '<path d="M15 6l-6 6 6 6"/>',
  right: '<path d="M9 6l6 6-6 6"/>',
  upload: '<path d="M12 16V5M7 10l5-5 5 5"/><path d="M4 19h16"/>',
  image: '<rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="9" cy="10" r="1.6"/><path d="M21 16l-5-5-8 8"/>',
  logs: '<path d="M6 3h9l4 4v14H6z"/><path d="M9 11h7M9 15h7M9 7h3"/>',
  empty: '<circle cx="12" cy="12" r="9"/><path d="M8 15s1.5-2 4-2 4 2 4 2M9 9h.01M15 9h.01"/>',
};

function icon(name) {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("viewBox", "0 0 24 24");
  s.setAttribute("class", "i");
  s.innerHTML = ICONS[name];   // fixed strings above, never data
  return s;
}

function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") e.className = v;
    else if (k === "on") e.addEventListener("click", v);
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k === "value") e.value = v;
    else e.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat()) if (k !== null && k !== undefined && k !== false) e.append(k instanceof Node ? k : String(k));
  return e;
}

function toast(text) {
  const t = $("#toast");
  t.textContent = text;
  t.classList.add("show");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => t.classList.remove("show"), 4200);
}

async function api(path, body, raw) {
  const opt = body === undefined ? {} : {
    method: "POST",
    headers: Object.assign({ "X-PM": "1" }, raw ? { "X-Name": encodeURIComponent(raw) } : { "Content-Type": "application/json" }),
    body: raw ? body : JSON.stringify(body),
  };
  const r = await fetch(path, opt);
  const data = await r.json().catch(() => ({ error: "服务没有正常回应。" }));
  if (r.status === 401 && !path.startsWith("/api/login")) { gate(); throw new Error(data.error); }
  if (!r.ok) throw new Error(data.error || "出错了。");
  return data;
}

function busy(btn, fn) {
  return async (...args) => {
    if (btn.disabled) return;
    btn.disabled = true;
    try { await fn(...args); } catch (e) { toast(e.message); } finally { btn.disabled = false; }
  };
}

const qs = (o) => Object.entries(o).filter(([, v]) => v !== "" && v !== undefined && v !== null)
  .map(([k, v]) => k + "=" + encodeURIComponent(v)).join("&");
const day = (when) => (when || "").slice(0, 10);
const fmt = (n) => Number(n || 0).toLocaleString("zh-CN");
const usd = (n) => (!n ? "$0" : "$" + (n >= 100 ? n.toFixed(0) : n >= 0.01 ? n.toFixed(2) : n.toFixed(4)));
const initial = (name) => (name || "?").trim().slice(0, 1);

/* ---------- sign in ---------- */

async function gate() {
  home = admin = null;
  hideDrawer();
  $("#view").replaceChildren();
  $("#shell").hidden = true;
  $("#gate").hidden = false;
  $("#me-name").textContent = "";
  $("#top-title").textContent = "";
  const d = await fetch("/api/me").then((r) => r.json()).catch(() => ({}));
  $("#setup-form").hidden = !d.setup;
  $("#login-form").hidden = !!d.setup;
  $("#root-form").hidden = !d.root_setup;
  $("#reset-form").hidden = !d.root_reset;
  $("#lp").value = "";
}

function wireGate() {
  $("#login-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    try {
      await api("/api/login", { name: $("#ln").value.trim(), password: $("#lp").value });
      $("#lp").value = "";
      await start();
    } catch (e) { toast(e.message); }
  });
  $("#setup-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    try {
      await api("/api/setup", {
        code: $("#code").value.trim(), root_password: $("#p0").value,
        people: [{ name: $("#n1").value, password: $("#p1").value }, { name: $("#n2").value, password: $("#p2").value }],
      });
      toast("设置完成，请登录。");
      await gate();
    } catch (e) { toast(e.message); }
  });
  $("#root-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    try {
      await api("/api/root-setup", { code: $("#rc").value.trim(), password: $("#rpw").value });
      $("#rpw").value = "";
      toast("root 已创建。现在可以用名字 root 登录。");
      $("#ln").value = "root";
      await gate();
    } catch (e) { toast(e.message); }
  });
  $("#reset-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    try {
      await api("/api/reset", { password: $("#rp").value });
      $("#rp").value = "";
      toast("root 密码已重设，请用新密码登录。");
      $("#ln").value = "root";
      await gate();
    } catch (e) { toast(e.message); }
  });
  for (const id of ["#logout", "#logout2"]) {
    $(id).append(icon("logout"));
    $(id).addEventListener("click", async () => { try { await api("/api/logout", {}); } catch (e) { /* already out */ } gate(); });
  }
  $("#drawer-close").append(icon("close"));
  $("#drawer-close").addEventListener("click", closeDrawer);
  $("#drawer").addEventListener("click", (ev) => { if (ev.target.id === "drawer") closeDrawer(); });
  document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") closeDrawer(); });
}

/* ---------- shell ---------- */

const PAGES = [
  { id: "ask", name: "问答", icon: "ask", hint: "问我任何关于你们聊天记录的事" },
  { id: "chat", name: "聊天记录", icon: "chat", hint: "像微信一样按类型、日期和人查找原话" },
  { id: "memory", name: "记忆", icon: "memory", hint: "从聊天里整理出来的长期记忆" },
  { id: "import", name: "导入", icon: "import", hint: "导入新的聊天记录，重复的会自动跳过" },
  { id: "settings", name: "我的", icon: "settings", hint: "账号与显示设置" },
  { id: "admin", name: "管理", icon: "admin", hint: "模型服务、用量费用、记忆整理和账号", root: true },
  { id: "logs", name: "日志", icon: "logs", hint: "谁在什么时候登录、做了什么，以及系统事件。不记录聊天内容。", root: true },
];

async function start() {
  home = await api("/api/home");
  $("#gate").hidden = true;
  $("#shell").hidden = false;
  $("#me-name").textContent = home.me.name;
  $("#me-role").textContent = home.me.root ? "超级管理员" : "普通账户";
  $("#me-avatar").textContent = initial(home.me.name);
  const ov = home.overview;
  $("#side-range").textContent = ov.total ? `${day(ov.first)} 至 ${day(ov.last)}` : "还没有聊天记录";
  const pages = PAGES.filter((p) => !p.root || home.me.root);
  for (const box of [$("#nav"), $("#tabbar")]) {
    box.replaceChildren(...pages.map((p) => el("a", { "data-page": p.id, on: () => go(p.id) }, icon(p.icon), el("span", {}, p.name))));
  }
  // A query parameter survives the external sign-in redirect. Do not read any
  // history until /api/home has accepted the user's own PairMemory session.
  const refs = new URLSearchParams(location.search).getAll("ref");
  if (refs.length === 1 && /^[1-9][0-9]{0,8}$/.test(refs[0])) {
    Object.assign(chatState, { q: "#" + refs[0], cat: "", speaker: "", date: "" });
    go("chat");
  } else {
    if (refs.length) {
      clearRef();
      toast("聊天编号无效，请核对后重新打开。");
    }
    go(location.hash.slice(1) || current);
  }
}

function go(id) {
  const page = PAGES.find((p) => p.id === id && (!p.root || home.me.root)) || PAGES[0];
  current = page.id;
  if (location.hash.slice(1) !== page.id) history.replaceState(null, "", "#" + page.id);
  document.querySelectorAll("[data-page]").forEach((a) => a.classList.toggle("on", a.dataset.page === page.id));
  $("#top-title").textContent = page.name;
  $("#shell").classList.toggle("chat-open", page.id === "chat");
  const view = $("#view");
  view.replaceChildren();
  window.scrollTo(0, 0);
  ({ ask: viewAsk, chat: viewChat, memory: viewMemory, import: viewImport, settings: viewSettings, admin: viewAdmin, logs: viewLogs })[page.id](view, page);
}

function head(page, ...right) {
  return el("div", { class: "page-head" }, el("div", {}, el("h2", {}, page.name), el("p", {}, page.hint)), el("div", { class: "row" }, ...right));
}

function openDrawer(title, body) {
  $("#drawer-title").textContent = title;
  $("#drawer-body").replaceChildren(body);
  $("#drawer").hidden = false;
}
function hideDrawer() { $("#drawer").hidden = true; $("#drawer-body").replaceChildren(); }
function clearRef() {
  const url = new URL(location.href);
  if (!url.searchParams.has("ref")) return;
  url.searchParams.delete("ref");
  history.replaceState(null, "", url);
  chatState.q = "";
}
function closeDrawer() {
  if ($("#drawer").hidden) return;
  hideDrawer();
  clearRef();
}

/* ---------- messages as bubbles ---------- */

function highlight(text, q) {
  const words = (q || "").split(/\s+/).filter(Boolean).map((w) => w.toLowerCase());
  if (!words.length) return [text];
  const out = [];
  const low = text.toLowerCase();
  let i = 0;
  while (i < text.length) {
    let best = -1, len = 0;
    for (const w of words) {
      const j = low.indexOf(w, i);
      if (j >= 0 && (best < 0 || j < best)) { best = j; len = w.length; }
    }
    if (best < 0) { out.push(text.slice(i)); break; }
    if (best > i) out.push(text.slice(i, best));
    out.push(el("mark", {}, text.slice(best, best + len)));
    i = best + len;
  }
  return out;
}

function viewer(src) {
  const v = el("div", { class: "viewer", on: () => v.remove() }, el("img", { src, alt: "" }));
  document.body.append(v);
}

function mediaOf(e) {
  const src = "/api/media?id=" + e.id;
  if (e.media === "image") {
    const img = el("img", { src, loading: "lazy", alt: e.text, class: "thumb" });
    img.addEventListener("click", (ev) => { ev.stopPropagation(); viewer(src); });
    return img;
  }
  if (e.media === "video") return el("video", { src, controls: true, preload: "metadata", class: "thumb" });
  if (e.media === "audio") return el("audio", { src, controls: true, preload: "none" });
  if (e.media === "file") {
    return el("a", { class: "file", href: src, target: "_blank", rel: "noopener" }, icon("file"),
      el("div", { class: "grow" }, el("div", {}, e.fname || e.text), el("div", { class: "tiny muted" }, "点击打开")));
  }
  return null;
}

function bubble(e, opt = {}) {
  const mine = e.who === home.my_speaker;
  const m = e.media ? mediaOf(e) : null;
  const content = m || highlight(e.text, opt.q);
  const b = el("div", { class: "bubble" + (m && e.media !== "audio" ? " media-only" : "") }, content);
  if (opt.click) b.addEventListener("click", (ev) => { if (!ev.target.closest("a,video,audio,img")) opt.click(e); });
  return el("div", { class: "msg" + (mine ? " mine" : "") + (opt.focus ? " focus" : "") + (opt.click ? " clickable" : ""), "data-id": e.id },
    el("div", { class: "avatar" + (mine ? "" : " them") }, initial(e.who)),
    el("div", { class: "bubble-wrap" }, el("div", { class: "meta" }, `${e.who} · ${opt.full ? e.when : e.when.slice(11)}`), b));
}

function chatList(items, opt = {}) {
  const box = el("div", { class: "chat" });
  let last = "";
  for (const e of items) {
    if (day(e.when) !== last) {
      last = day(e.when);
      box.append(el("div", { class: "day-sep" }, el("span", {}, last)));
    }
    box.append(bubble(e, opt));
  }
  return box;
}

/* Conversation around one message, with more on either side. */
async function context(id, title) {
  const body = el("div", {}, el("p", { class: "muted small" }, "正在加载聊天上下文…"));
  openDrawer(title || "前后文", body);
  let items = [];
  let top = false, bottom = false;
  const draw = () => {
    const up = el("button", { class: "btn" }, "加载更早的消息");
    const down = el("button", { class: "btn" }, "加载更晚的消息");
    up.addEventListener("click", busy(up, () => more("before")));
    down.addEventListener("click", busy(down, () => more("after")));
    body.replaceChildren(top ? el("div", { class: "day-sep" }, el("span", {}, "已经是最早的消息")) : el("div", { class: "load-more" }, up),
      chatList(items, { focus: false }), bottom ? el("div", { class: "day-sep" }, el("span", {}, "已经是最新的消息")) : el("div", { class: "load-more" }, down));
    const f = body.querySelector(`[data-id="${id}"]`);
    if (f) f.classList.add("focus");
  };
  const more = async (dir) => {
    const edge = dir === "before" ? items[0] : items[items.length - 1];
    const d = await api("/api/context?" + qs({ id: edge.id, before: dir === "before" ? 40 : 0, after: dir === "after" ? 40 : 0 }));
    const fresh = d.hits.filter((h) => h.id !== edge.id);
    if (dir === "before") { items = fresh.concat(items); top = d.top; } else { items = items.concat(fresh); bottom = d.bottom; }
    draw();
  };
  try {
    const d = await api("/api/context?id=" + id);
    items = d.hits; top = d.top; bottom = d.bottom;
    draw();
    const f = body.querySelector(".focus");
    if (f) f.scrollIntoView({ block: "center" });
  } catch (e) { body.replaceChildren(el("p", { class: "err" }, e.message)); }
}

function evidence(list) {
  return el("div", { class: "evidence" }, list.map((e) => el("button", { class: "ev", on: () => context(e.id, `${day(e.when)} 的聊天`) },
    el("span", { class: "when" }, e.when), el("span", { class: "who" }, `${e.who} · #${e.id}`),
    el("span", { class: "txt" }, e.media ? (e.fname || e.text) : e.text))));
}

function empty(text) { return el("div", { class: "empty" }, icon("empty"), el("p", {}, text)); }

/* ---------- 问答 ---------- */

/* Record numbers such as #3 become buttons that open that conversation in the side panel. */
function recordLink(id) {
  return el("button", { class: "rid", type: "button", title: "查看这条消息的前后文", on: () => context(Number(id), `#${id} 前后的聊天`) }, "#" + id);
}

/* Inline Markdown the model uses: **bold**, `code` and #record numbers. Text only, never HTML. */
function inline(text) {
  const out = [];
  const re = /\*\*([^*\n]+?)\*\*|`([^`\n]+)`|#(\d{1,9})(?!\d)/g;
  const plain = (t) => t && out.push(t.replace(/\*\*/g, ""));
  let i = 0, m;
  while ((m = re.exec(text))) {
    plain(text.slice(i, m.index));
    if (m[1] !== undefined) out.push(el("strong", {}, ...inline(m[1])));
    else if (m[2] !== undefined) out.push(el("code", {}, m[2]));
    else out.push(recordLink(m[3]));
    i = re.lastIndex;
  }
  plain(text.slice(i));
  return out;
}

/* A small, safe Markdown subset: headings, - lists, numbered lines, quotes, rules and the 【原话】 style labels. */
function answerText(text) {
  const box = el("div", { class: "a-text" });
  let list = null;
  const lines = String(text || "").replace(/\r/g, "").split("\n").flatMap((l) => l.split(/(?=【(?:原话|推测|建议)】)/));
  for (const raw of lines) {
    const line = raw.trim();
    let m;
    if (!line) { list = null; continue; }
    if (/^(-{3,}|\*{3,}|_{3,})$/.test(line)) { box.append(el("hr")); list = null; continue; }
    if ((m = line.match(/^[-*•·]\s+(.*)$/))) {
      if (!list) { list = el("ul", { class: "md-ul" }); box.append(list); }
      list.append(el("li", {}, ...inline(m[1])));
      continue;
    }
    list = null;
    if ((m = line.match(/^#{1,6}\s+(.*)$/))) box.append(el("h4", { class: "md-h" }, ...inline(m[1].replace(/\*\*/g, ""))));
    else if ((m = line.match(/^>\s?(.*)$/))) box.append(el("blockquote", {}, ...inline(m[1])));
    else if ((m = line.match(/^(?:\*\*)?【([^】]{1,6})】(?:\*\*)?\s*(.*)$/))) box.append(el("p", {}, el("span", { class: "tag" }, `【${m[1]}】`), ...inline(m[2])));
    else if ((m = line.match(/^(\d{1,2})[.、)]\s*(.*)$/))) box.append(el("p", { class: "md-ol" }, el("span", { class: "num" }, m[1] + "."), el("span", {}, ...inline(m[2]))));
    else box.append(el("p", {}, ...inline(line)));
  }
  return box;
}

/* The question bubble, with any pictures attached to it. */
function questionBubble(p) {
  const srcs = (p.images || []).map((n) => "/api/ask-image?n=" + encodeURIComponent(n)).concat(p.local || []);
  const pics = srcs.length ? el("div", { class: "q-pics" }, srcs.map((src) => {
    const img = el("img", { src, alt: "附图", loading: "lazy" });
    img.addEventListener("click", () => viewer(src));
    return img;
  })) : null;
  return el("div", { class: "q" }, pics, p.body ? el("div", {}, ...inline(p.body)) : null, p.when ? el("div", { class: "tiny" }, p.when) : null);
}

/* Pictures are shrunk in the browser (longest side 1600 px, JPEG) before they are sent. */
async function shrinkImage(file) {
  const bmp = await createImageBitmap(file);
  const k = Math.min(1, 1600 / Math.max(bmp.width, bmp.height));
  const c = document.createElement("canvas");
  c.width = Math.max(1, Math.round(bmp.width * k));
  c.height = Math.max(1, Math.round(bmp.height * k));
  const g = c.getContext("2d");
  g.fillStyle = "#fff";
  g.fillRect(0, 0, c.width, c.height);
  g.drawImage(bmp, 0, 0, c.width, c.height);
  bmp.close();
  return c.toDataURL("image/jpeg", 0.85);
}

function answerCard(a) {
  const body = el("div", { class: "a-body" }, answerText(a.answer));
  if (a.quotes && a.quotes.length) body.append(el("div", { class: "tiny muted" }, "依据的原话（点开看前后文）"), evidence(a.quotes));
  if (a.notes && a.notes.length) {
    body.append(el("details", { class: "more" }, el("summary", {}, `用到的记忆 ${a.notes.length} 条`),
      el("div", { class: "notes" }, a.notes.map((n) => el("div", { class: "small" }, n.when ? el("b", {}, n.when + "  ") : null, n.text, " ",
        refChips(n.refs))))));
  }
  if (a.searched && a.searched.length) {
    body.append(el("details", { class: "more" }, el("summary", {}, "我查了哪些记录"), el("ul", { class: "small muted" }, a.searched.map((s) => el("li", {}, s)))));
  }
  if (a.remembered && a.remembered.length) {
    body.append(el("div", { class: "remembered small" }, icon("memory"), el("span", {}, "已记进记忆：" + a.remembered.join("；"))));
  }
  if (a.provider) body.append(el("div", { class: "tiny muted" }, "回答来自 " + a.provider));
  return el("div", { class: "a" }, el("span", { class: "logo" }, "P"), body);
}

function refChips(refs) {
  return (refs || []).map((r) => el("button", { class: "ref", on: () => context(r.id, `${r.date || ""} 的聊天`) }, `${r.date || ""} #${r.id}`));
}

function viewAsk(view) {
  const thread = el("div", { class: "thread" });
  const input = el("textarea", { rows: 1, placeholder: "例如：我们第一次聊天是哪一天？", maxlength: 500 });
  const send = el("button", { class: "btn primary", "aria-label": "发送" }, icon("send"));
  const posts = home.posts || [];
  const ov = home.overview;
  if (!posts.length) {
    thread.append(el("div", { class: "hello" }, el("span", { class: "logo" }, "P"), el("h3", {}, "想知道什么？"),
      el("p", { class: "muted small" }, ov.total ? `我会自己去查 ${day(ov.first)} 到 ${day(ov.last)} 的 ${fmt(ov.total)} 条聊天记录，再结合记忆回答。` : "导入聊天记录后就可以提问了。"),
      el("div", { class: "suggest" }, ["我们第一次聊天是哪一天？", "去年她生日那天我们聊了什么？", "她喜欢喝什么？", "我们哪个月聊得最多？"]
        .map((s) => el("button", { class: "chip", on: () => { input.value = s; ask(); } }, s)))));
  }
  for (const p of posts) {
    if (p.role === "user") thread.append(questionBubble(p));
    else {
      const card = answerCard({ answer: p.body, quotes: [], provider: p.origin === "local" ? "" : p.origin });
      thread.append(card);
      if (p.refs && p.refs.length) {
        api("/api/records?ids=" + p.refs.slice(0, 12).join(",")).then((d) => {
          if (d.records.length) card.querySelector(".a-body").insertBefore(evidence(d.records), card.querySelector(".a-body").children[1] || null);
        }).catch(() => {});
      }
    }
  }
  const pics = [];
  const strip = el("div", { class: "pics", hidden: true });
  const fileIn = el("input", { type: "file", accept: "image/*", multiple: true, hidden: true });
  const attach = el("button", { class: "attach", type: "button", "aria-label": "附图片", title: "附图片（也可以直接粘贴或拖进来）" }, icon("image"));
  const drawPics = () => {
    strip.hidden = !pics.length;
    strip.replaceChildren(...pics.map((src, i) => el("div", { class: "pic" }, el("img", { src, alt: "" }),
      el("button", { class: "x", type: "button", "aria-label": "移除这张图片", on: () => { pics.splice(i, 1); drawPics(); } }, icon("close")))));
  };
  const addFiles = async (files) => {
    for (const f of files) {
      if (!f.type.startsWith("image/")) continue;
      if (pics.length >= 4) { toast("一次最多附 4 张图片。"); break; }
      try { pics.push(await shrinkImage(f)); } catch { toast("这张图片打不开，换成 JPG 或 PNG 试试。"); }
    }
    drawPics();
  };
  attach.addEventListener("click", () => fileIn.click());
  fileIn.addEventListener("change", () => { addFiles([...fileIn.files]); fileIn.value = ""; });
  input.addEventListener("paste", (ev) => {
    const files = [...(ev.clipboardData?.files || [])].filter((f) => f.type.startsWith("image/"));
    if (files.length) { ev.preventDefault(); addFiles(files); }
  });
  const ask = busy(send, async () => {
    const q = input.value.trim();
    const imgs = pics.splice(0);
    if (!q && !imgs.length) return;
    input.value = "";
    drawPics();
    thread.querySelector(".hello")?.remove();
    thread.append(questionBubble({ body: q, local: imgs }));
    const wait = el("div", { class: "a" }, el("span", { class: "logo" }, "P"),
      el("div", { class: "a-body" }, el("div", { class: "row small muted" }, el("span", { class: "typing" }, el("i"), el("i"), el("i")), "正在查聊天记录…")));
    thread.append(wait);
    wait.scrollIntoView({ block: "end", behavior: "smooth" });
    try {
      const a = await api("/api/ask", { q, images: imgs });
      wait.replaceWith(answerCard(a));
      home.posts.push({ role: "user", body: q, local: imgs }, { role: "assistant", body: a.answer, refs: [], origin: a.provider });
    } catch (e) {
      wait.replaceWith(el("div", { class: "a" }, el("span", { class: "logo" }, "P"), el("div", { class: "a-body err" }, e.message)));
    }
    thread.lastElementChild.scrollIntoView({ block: "start", behavior: "smooth" });
  });
  send.addEventListener("click", ask);
  input.addEventListener("keydown", (ev) => { if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); ask(); } });
  input.addEventListener("input", () => { input.style.height = "auto"; input.style.height = Math.min(160, input.scrollHeight) + "px"; });
  const box = el("div", { class: "box" }, attach, input, send, fileIn);
  box.addEventListener("dragover", (ev) => { ev.preventDefault(); box.classList.add("drag"); });
  box.addEventListener("dragleave", () => box.classList.remove("drag"));
  box.addEventListener("drop", (ev) => { ev.preventDefault(); box.classList.remove("drag"); addFiles([...ev.dataTransfer.files]); });
  view.append(el("div", { class: "ask-page" }, el("div", {}), thread,
    el("div", { class: "composer" }, strip, box,
      el("div", { class: "tiny muted", }, "只用你们的聊天记录和记忆回答；#编号、原话都可以点开核对。附的图片会发给当前模型服务。"))));
  setTimeout(() => (thread.lastElementChild || input).scrollIntoView({ block: "end" }), 50);
  input.focus();
}

/* ---------- 聊天记录 ---------- */

const CHAT_TABS = [["", "全部"], ["media", "图片与视频"], ["file", "文件"], ["link", "链接"], ["music", "音乐"], ["mini", "小程序"],
  ["channels", "视频号"], ["voice", "语音"], ["date", "日期"]];
const chatState = { q: "", cat: "", speaker: "", order: "latest", month: "", date: "" };

function viewChat(view, page) {
  const st = chatState;
  const input = el("input", { type: "search", placeholder: "搜索聊天内容，多个词用空格分开；输入 #编号 直接打开那条消息", value: st.q });
  const tabs = el("div", { class: "chips" });
  const who = el("div", { class: "seg" });
  const order = el("div", { class: "seg" });
  const out = el("div", { class: "chat-scroll" });
  const drawTabs = () => {
    tabs.replaceChildren(...CHAT_TABS.map(([k, name]) => el("button", { class: "chip" + (st.cat === k ? " on" : ""), on: () => { st.cat = k; st.date = ""; drawTabs(); run(); } }, name)));
    who.replaceChildren(...[["", "全部"], ...home.speakers.map((s) => [s, s])].map(([k, name]) =>
      el("button", { class: st.speaker === k ? "on" : "", on: () => { st.speaker = k; drawTabs(); run(); } }, name)));
    order.replaceChildren(...[["latest", "从最新看"], ["earliest", "从最早看"]].map(([k, name]) =>
      el("button", { class: st.order === k ? "on" : "", on: () => { st.order = k; drawTabs(); run(); } }, name)));
    order.hidden = st.cat === "date";
  };
  let request = 0;
  let boundaryDay = "";
  const run = async (pageNo = 1) => {
    if (!out.isConnected) return;
    const ticket = ++request;
    const more = pageNo > 1;
    if (!more) out.scrollTop = 0;
    if (st.cat === "date" && !st.date) return calendar(out, ticket);
    const byId = st.q.match(/^#\s*(\d{1,9})$/);
    if (byId && !more) {
      out.replaceChildren(el("div", { class: "row" }, el("span", { class: "muted small" }, "按编号查找："), recordLink(byId[1])));
      return context(Number(byId[1]), `#${byId[1]} 前后的聊天`);
    }
    const params = { q: st.q, speaker: st.speaker, page: pageNo };
    if (st.cat === "date") Object.assign(params, { from: st.date, to: st.date, order: "earliest" });
    else Object.assign(params, { cat: st.cat, order: st.order });
    const gallery = st.cat === "media" && !st.q;
    const backwards = params.order === "latest" && !gallery;
    if (!more) out.replaceChildren(el("p", { class: "muted small" }, "正在查找…"));
    try {
      const d = await api("/api/find?" + qs(params));
      if (ticket !== request || !out.isConnected) return;
      // Keep the current message in place when inserting an older page above it.
      const anchor = backwards && more && out.querySelector(".msg");
      const y = anchor && anchor.getBoundingClientRect().top;
      if (!more) out.replaceChildren();
      out.querySelector(".load-more")?.remove();
      if (st.cat === "date") {
        if (!more) out.append(el("div", { class: "row between" }, el("b", {}, st.date + " 的聊天"),
          el("button", { class: "btn", on: () => { st.date = ""; run(); } }, icon("left"), "返回日历")));
      }
      if (!d.hits.length && !more) out.append(empty(st.q ? "没有找到包含这些词的消息。" : "这里还没有内容。"));
      else if (gallery) out.append(mediaGrid(d.hits));
      else if (d.hits.length) {
        // /api/find orders by (timestamp, id). Read newest pages first but
        // always render bubbles in chronological order, even for tied timestamps.
        const nextDay = day(d.hits[d.hits.length - 1].when);
        const sameDay = more && boundaryDay && boundaryDay === day(d.hits[0].when);
        const batch = chatList(backwards ? d.hits.reverse() : d.hits, {
          q: st.q, full: st.cat !== "date", click: st.cat === "date" ? null : (e) => context(e.id, `${day(e.when)} 的聊天`),
        });
        const list = out.querySelector(".chat");
        if (!list) out.append(batch);
        else {
          // Keep a single date heading when the same day spans two pages.
          if (sameDay) (backwards ? list : batch).firstElementChild.remove();
          if (backwards) list.prepend(...batch.children);
          else list.append(...batch.children);
        }
        boundaryDay = nextDay;
      }
      if (d.more) {
        const b = el("button", { class: "btn" }, backwards ? "加载更早的消息" : "加载更多");
        b.addEventListener("click", busy(b, () => run(pageNo + 1)));
        const row = el("div", { class: "load-more" }, b);
        if (backwards) out.prepend(row);
        else out.append(row);
      }
      if (anchor) out.scrollTop += anchor.getBoundingClientRect().top - y;
      else if (backwards) out.scrollTop = out.scrollHeight;
    } catch (e) {
      if (ticket !== request || !out.isConnected) return;
      if (more) toast(e.message);
      else out.replaceChildren(el("p", { class: "err" }, e.message));
    }
  };
  out.addEventListener("scroll", () => {
    if (out.scrollTop <= 64) out.querySelector(":scope > .load-more:first-child button")?.click();
  });
  let timer = 0;
  input.addEventListener("input", () => {
    clearTimeout(timer);
    if (input.value.trim().startsWith("#")) return;   // #编号 opens on Enter, not on every digit
    timer = setTimeout(() => { st.q = input.value.trim(); run(); }, 350);
  });
  input.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { clearTimeout(timer); st.q = input.value.trim(); run(); } });
  drawTabs();
  view.append(head(page), el("div", { class: "toolbar" }, el("div", { class: "search" }, icon("search"), input), tabs,
    el("div", { class: "row between" }, who, order)), out);
  run();

  async function calendar(box, ticket) {
    if (!st.month) st.month = day(home.overview.last).slice(0, 7) || new Date().toISOString().slice(0, 7);
    const [y, m] = st.month.split("-").map(Number);
    const d = await api("/api/calendar?month=" + st.month).catch((e) => { toast(e.message); return { days: {} }; });
    if (ticket !== request || !box.isConnected) return;
    const shift = (n) => { const t = new Date(y, m - 1 + n, 1); st.month = `${t.getFullYear()}-${String(t.getMonth() + 1).padStart(2, "0")}`; run(); };
    const grid = el("div", { class: "cal-grid" }, ...["一", "二", "三", "四", "五", "六", "日"].map((w) => el("div", { class: "wd" }, w)));
    const firstDay = (new Date(y, m - 1, 1).getDay() + 6) % 7;
    for (let i = 0; i < firstDay; i++) grid.append(el("div"));
    const days = new Date(y, m, 0).getDate();
    const max = Math.max(1, ...Object.values(d.days));
    for (let i = 1; i <= days; i++) {
      const key = `${st.month}-${String(i).padStart(2, "0")}`;
      const n = d.days[key] || 0;
      const lv = n ? 1 + Math.min(3, Math.floor((n / max) * 4)) : 0;
      grid.append(el("button", { class: `cal-day${n ? " has l" + lv : ""}`, disabled: !n, title: n ? `${n} 条消息` : "",
        on: () => { st.date = key; run(); } }, String(i), n ? el("small", {}, String(n)) : null));
    }
    const total = Object.values(d.days).reduce((a, b) => a + b, 0);
    box.replaceChildren(el("div", { class: "card cal" }, el("div", { class: "cal-head" },
      el("button", { class: "icon-btn", on: () => shift(-1), "aria-label": "上个月" }, icon("left")),
      el("div", { class: "stack", style: null }, el("b", {}, `${y} 年 ${m} 月`)),
      el("button", { class: "icon-btn", on: () => shift(1), "aria-label": "下个月" }, icon("right"))),
      grid, el("p", { class: "tiny muted" }, total ? `这个月有 ${Object.keys(d.days).length} 天聊过天，共 ${fmt(total)} 条。颜色越深聊得越多，点日期查看当天的聊天。` : "这个月没有聊天记录。"),
      el("div", { class: "row" }, el("label", { class: "grow" }, "直接跳到", el("input", { type: "date", min: day(home.overview.first), max: day(home.overview.last),
        onchange: (ev) => { if (ev.target.value) { st.date = ev.target.value; st.month = st.date.slice(0, 7); run(); } } })))));
  }
}

function mediaGrid(items) {
  const box = el("div", {});
  let month = "", grid = null;
  for (const e of items) {
    const mo = e.when.slice(0, 7);
    if (mo !== month) {
      month = mo;
      grid = el("div", { class: "grid-media" });
      box.append(el("div", { class: "month-head" }, mo.replace("-", " 年 ") + " 月"), grid);
    }
    const src = "/api/media?id=" + e.id;
    const cell = el("button", { class: "cell", title: `${e.who} · ${e.when}` },
      e.media === "video" ? el("video", { src, preload: "metadata", muted: true }) : el("img", { src, loading: "lazy", alt: "" }),
      el("span", {}, e.media === "video" ? "视频 · " + day(e.when).slice(5) : day(e.when).slice(5)));
    cell.addEventListener("click", () => (e.media === "image" ? viewer(src) : context(e.id, `${day(e.when)} 的聊天`)));
    cell.addEventListener("contextmenu", (ev) => { ev.preventDefault(); context(e.id, `${day(e.when)} 的聊天`); });
    grid.append(cell);
  }
  box.append(el("p", { class: "tiny muted" }, "点图片看大图；点视频打开它所在的聊天。"));
  return box;
}

/* ---------- 记忆 ---------- */

const memState = { q: "", who: "", order: "event", page: 1, scope: "" };

function viewMemory(view, page) {
  const st = memState;
  const input = el("input", { type: "search", placeholder: "搜索记忆", value: st.q });
  const filters = el("div", { class: "chips" });
  const sort = el("select", { onchange: (ev) => { st.order = ev.target.value; st.page = 1; load(); } },
    ...[["event", "按发生时间：新→旧"], ["event_asc", "按发生时间：旧→新"], ["created", "按记录时间"]].map(([k, n]) => el("option", { value: k }, n)));
  sort.value = st.order;
  const list = el("div", { class: "notes" });
  const pager = el("div", { class: "pager" });
  let jumpDate = "";
  const drawFilters = () => {
    const opts = [["", "全部"], ["ai", "AI 整理"], ["manual", "手动记录"], ["private", "私人记忆"]];
    filters.replaceChildren(...opts.map(([k, n]) => el("button", { class: "chip" + (st.who === k ? " on" : ""), on: () => { st.who = k; st.page = 1; drawFilters(); load(); } }, n)),
      ...(home.me.root ? [el("button", { class: "chip" + (st.scope === "all" ? " on" : ""), on: () => { st.scope = st.scope === "all" ? "" : "all"; st.page = 1; drawFilters(); load(); } }, "包含每个人的私密记忆")] : []));
  };
  const load = async () => {
    list.replaceChildren(el("p", { class: "muted small" }, "正在读取…"));
    try {
      const d = await api("/api/notes?" + qs({ q: st.q, who: st.who, order: st.order, page: st.page, scope: st.scope, date: jumpDate }));
      const target = jumpDate;
      jumpDate = "";
      st.page = d.page;
      list.replaceChildren(...(d.notes.length ? d.notes.map(noteCard) : [empty("没有符合条件的记忆。")]));
      if (target) {   // bring the first memory on or past that day into view
        const asc = st.order === "event_asc";
        const card = [...list.querySelectorAll(".note")].find((c) => {
          const day = c.dataset.day || "";
          return asc ? day >= target : day <= target;
        });
        if (card) { card.classList.add("flash"); setTimeout(() => card.scrollIntoView({ block: "center", behavior: "smooth" }), 50); }
      }
      const pages = Math.max(1, Math.ceil(d.total / d.per));
      pager.replaceChildren(...pageBar(st.page, pages, d.total, (n) => { st.page = n; load(); window.scrollTo(0, 0); },
        (date) => { jumpDate = date; load(); }));
    } catch (e) { list.replaceChildren(el("p", { class: "err" }, e.message)); }
  };
  let timer = 0;
  input.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => { st.q = input.value.trim(); st.page = 1; load(); }, 350); });
  const add = el("details", { class: "card" }, el("summary", { class: "row" }, el("b", {}, "＋ 自己写一条记忆")), noteForm({}, load));
  drawFilters();
  view.append(head(page), el("div", { class: "toolbar" }, el("div", { class: "search" }, icon("search"), input),
    el("div", { class: "row between" }, filters, el("div", {}, sort))), add, el("div", { style: null }, list), pager);
  add.style.marginBottom = "14px";
  load();

  function noteCard(n) {
    const [a, z] = (n.when || "").split(" 至 ");
    const card = el("div", { class: "card note", "data-day": (a || n.created || "").slice(0, 10) });
    const date = el("div", { class: "date" }, a || day(n.created), z ? el("small", {}, "至 " + z) : null,
      el("small", {}, n.when ? "发生时间" : "记录于"));
    const foot = el("div", { class: "foot" },
      el("span", { class: "badge ok" }, n.by === "AI" ? "AI 整理" : "手动 · " + n.by),
      el("span", { class: "badge" }, n.owner), n.refs.length ? el("span", { class: "tiny muted" }, "依据") : null, refChips(n.refs));
    // AI memories: only root edits or deletes them. Hand-written ones: only their author. Root may also wipe any memory.
    const canEdit = n.who === "AI" ? home.me.root : n.who === home.me.id;
    const edit = canEdit ? el("button", { class: "link small", on: () => card.replaceChildren(noteForm(n, load)) }, "修改") : "";
    let del = "";
    if (home.me.root) {
      del = el("button", { class: "link small", on: async () => {
        if (!confirm(`彻底删除这条${n.owner}记忆？删除后无法恢复。`)) return;
        try { await clearIt("note", { id: n.id }, "这条记忆"); load(); } catch (e) { toast(e.message); }
      } }, "删除");
    } else if (canEdit) {
      del = el("button", { class: "link small", on: async () => {
        if (!confirm("删除这条记忆？")) return;
        try { await api("/api/note", { body: "", replaces: n.id, scope: n.scope }); toast("已删除"); load(); } catch (e) { toast(e.message); }
      } }, "删除");
    }
    if (edit || del) foot.append(el("span", { class: "grow" }), edit, del);
    card.append(date, el("div", {}, el("div", { class: "body" }, n.body), foot,
      el("div", { class: "tiny muted" }, n.when ? `生成于 ${n.created}` : "")));
    return card;
  }
}

/* Page numbers with gaps (1 … 4 5 [6] 7 8 … 40), a page box and, when onDate is given, a date box. */
function pageBar(page, pages, total, onPage, onDate) {
  const nums = [...new Set([1, page - 2, page - 1, page, page + 1, page + 2, pages])].filter((n) => n >= 1 && n <= pages).sort((x, y) => x - y);
  const out = [el("button", { class: "btn", disabled: page <= 1, "aria-label": "上一页", on: () => onPage(page - 1) }, icon("left"))];
  nums.forEach((n, i) => {
    if (i && n - nums[i - 1] > 1) out.push(el("span", { class: "muted gap" }, "…"));
    out.push(el("button", { class: "btn num" + (n === page ? " on" : ""), "aria-current": n === page ? "page" : null, on: () => n !== page && onPage(n) }, String(n)));
  });
  out.push(el("button", { class: "btn", disabled: page >= pages, "aria-label": "下一页", on: () => onPage(page + 1) }, icon("right")));
  const box = el("input", { type: "number", min: 1, max: pages, inputmode: "numeric", placeholder: String(page), "aria-label": "跳到第几页" });
  const jump = () => { const n = Math.round(Number(box.value)); if (n >= 1 && n <= pages) onPage(n); else toast(`请输入 1 到 ${pages} 之间的页码`); };
  box.addEventListener("keydown", (ev) => { if (ev.key === "Enter") jump(); });
  const tools = [el("span", { class: "small muted" }, `共 ${fmt(total)} 条，${pages} 页`),
    el("label", { class: "row jump small" }, "跳到第", box, "页", el("button", { class: "btn", on: jump }, "跳转"))];
  if (onDate) {
    const date = el("input", { type: "date", "aria-label": "跳到某一天" });
    date.addEventListener("change", () => date.value && onDate(date.value));
    tools.push(el("label", { class: "row jump small" }, "按日期", date));
  }
  return [el("div", { class: "pages" }, ...out), el("div", { class: "pages tools" }, ...tools)];
}

function noteForm(n, done) {
  const text = el("textarea", { rows: 3, maxlength: 1000, placeholder: "例如：她不喝冰的，点奶茶要热的、少糖。" });
  text.value = n.body || "";
  const shared = el("input", { type: "checkbox" });
  shared.checked = n.id ? n.scope === "both" : true;
  const save = el("button", { class: "btn primary" }, n.id ? "保存修改" : "保存");
  save.addEventListener("click", busy(save, async () => {
    const body = { body: text.value.trim(), refs: (n.refs || []).map((r) => r.id) };
    if (n.id) Object.assign(body, { replaces: n.id, scope: n.scope }); else body.shared = shared.checked;
    await api("/api/note", body);
    toast("已保存");
    done();
  }));
  return el("div", { class: "stack", style: null }, text, el("div", { class: "row between" },
    n.id ? el("span", { class: "small muted" }, n.scope === "both" ? "两个人都能看到" : "本人和管理员可查看") :
      el("label", { class: "row small" }, shared, "两个人都能看到（不勾选时仅本人和管理员可查看）"),
    el("div", { class: "row" }, n.id ? el("button", { class: "btn", on: done }, "取消") : null, save)));
}

/* ---------- 导入 ---------- */

function importResult(r) {
  const range = (a, z) => (a ? (a === z ? a : `${a} 至 ${z}`) : "");
  return el("div", { class: "result" },
    el("b", {}, r.repeated && !r.added ? "这份文件以前导入过。" : `新增 ${fmt(r.added)} 条`),
    r.added ? el("div", { class: "small" }, "新增的消息时间：" + range(r.new_first, r.new_last)) : null,
    r.duplicates ? el("div", { class: "small" }, `重复 ${fmt(r.duplicates)} 条已自动跳过（${range(r.dup_first, r.dup_last)}）`) : null,
    r.differ ? el("div", { class: "small" }, `其中 ${fmt(r.differ)} 条和以前导入的内容不一样（可能是撤回、编辑或导出工具的差别），保留了原来的版本，新版本另存备查：`,
      ...(r.differ_ids || []).flatMap((id) => [" ", recordLink(id)]), r.differ > (r.differ_ids || []).length ? " …" : "") : null,
    r.filled ? el("div", { class: "small" }, `顺便补全了 ${fmt(r.filled)} 条旧消息的类型（用于按图片、链接等分类查找）`) : null,
    r.skipped ? el("div", { class: "small muted" }, `${fmt(r.skipped)} 条没有文字内容，未导入`) : null,
    el("div", { class: "small" }, `目前还有 ${fmt(r.pending)} 条聊天没整理进记忆。` + (home.me.root ? "到「管理」点「更新记忆」即可整理。" : "请 root 账户点「更新记忆」。")));
}

function viewImport(view, page) {
  const out = el("div", {});
  const fileInput = el("input", { type: "file", accept: ".json,.jsonl,.txt,.md", hidden: true });
  const drop = el("div", { class: "drop", tabindex: 0 }, icon("upload"), el("b", {}, "点这里选择文件，或把文件拖进来"),
    el("span", { class: "small muted" }, "ChatLab JSON / JSONL（单份 64 MB 以内），或 UTF-8 的 TXT、MD 补充资料"));
  const upload = async (f) => {
    out.replaceChildren(el("div", { class: "result" }, `正在导入 ${f.name}…大文件可能要一两分钟，请不要关闭页面。`));
    try {
      const r = await api("/api/import", await f.arrayBuffer(), f.name);
      out.replaceChildren(importResult(r));
      home = await api("/api/home");
    } catch (e) { out.replaceChildren(el("div", { class: "result bad" }, e.message)); }
  };
  drop.addEventListener("click", () => fileInput.click());
  drop.addEventListener("keydown", (ev) => { if (ev.key === "Enter") fileInput.click(); });
  fileInput.addEventListener("change", () => { if (fileInput.files[0]) upload(fileInput.files[0]); fileInput.value = ""; });
  drop.addEventListener("dragover", (ev) => { ev.preventDefault(); drop.classList.add("over"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", (ev) => { ev.preventDefault(); drop.classList.remove("over"); if (ev.dataTransfer.files[0]) upload(ev.dataTransfer.files[0]); });

  const nas = el("div", { class: "files" }, el("p", { class: "muted small" }, "正在读取…"));
  api("/api/nas-files").then((d) => {
    const row = (f) => {
      const b = el("button", { class: "btn" }, f.imported ? "再导入" : "导入");
      b.addEventListener("click", busy(b, async () => {
        out.replaceChildren(el("div", { class: "result" }, `正在导入 ${f.name}…`));
        try { out.replaceChildren(importResult(await api("/api/import-nas", { name: f.name }))); home = await api("/api/home"); }
        catch (e) { out.replaceChildren(el("div", { class: "result bad" }, e.message)); }
      }));
      return el("div", { class: "f" }, icon("file"), el("div", { class: "grow" }, el("div", {}, f.name),
        el("div", { class: "tiny muted" }, `${(f.size / 1048576).toFixed(1)} MB · 修改于 ${f.modified}` +
          (f.imported ? ` · ${f.imported.when} 已导入（新增 ${fmt(f.imported.added)} 条）` : ""))), b);
    };
    const fresh = d.files.filter((f) => !f.imported), done = d.files.filter((f) => f.imported);
    nas.replaceChildren(
      ...(fresh.length ? fresh.map(row) : [el("p", { class: "muted small" }, "没有待导入的新文件。把新导出的 .jsonl 放进 NAS 的 CHATLAB-JSONL 文件夹后刷新。")]),
      done.length ? el("details", { class: "more" }, el("summary", {}, `已导入过的文件（${done.length}）`), ...done.map(row),
        el("p", { class: "tiny muted" }, "嫌多可以在 NAS 文件管理里把它们移进 CHATLAB-JSONL 下的「已导入」文件夹，这里就不再显示。media 文件夹不要动，网页看图片要用。")) : "");
  }).catch((e) => nas.replaceChildren(el("p", { class: "err" }, e.message)));

  const history = el("table", {}, el("tr", {}, el("th", {}, "导入时间"), el("th", { class: "num" }, "新增"), el("th", { class: "num" }, "重复"), el("th", {}, "文件里的时间范围")),
    ...home.imports.map((r) => el("tr", {}, el("td", {}, r.created), el("td", { class: "num" }, fmt(r.added)), el("td", { class: "num" }, fmt(r.duplicates)),
      el("td", {}, r.first ? `${day(r.first)} 至 ${day(r.last)}` : ""))));
  view.append(head(page), out, el("div", { class: "cards" },
    el("div", { class: "card" }, el("h3", {}, "从电脑上传"), drop, fileInput),
    el("div", { class: "card" }, el("h3", {}, "从 NAS 导出文件夹导入"), el("p", { class: "small muted" },
      "把新导出的 .jsonl 和 media 文件夹一起复制到 NAS 的 CHATLAB-JSONL 文件夹（同名的覆盖、合并即可），图片视频也能一起看。"), nas)),
  el("div", { class: "card" }, el("h3", {}, "说明"), el("ul", { class: "small muted" },
    el("li", {}, "可以导入几年前的，也可以导入最新的；和以前导入过的重叠也没关系，同一条消息只会存一次。"),
    el("li", {}, "默认手动整理。开启自动整理后，符合条件的新消息会发给当前整理模型。"),
    el("li", {}, "只接收你们两个人的私聊；出现第三个人或另一对联系人会整份拒绝，不会混进来。"))),
  el("div", { class: "card" }, el("h3", {}, "导入记录"), el("div", { class: "table-wrap" }, history)));
}

/* ---------- 我的 ---------- */

const clawStates = {
  off: "未绑定", starting: "正在获取二维码…", scan: "等待扫码", scanned: "请在微信确认",
  pin: "微信要求验证", verify: "等待配对", connecting: "正在连接", online: "已连接",
  retry: "网络异常，正在重试", invalid: "连接失效，请解绑后重试", expired: "配对已过期，请重新扫码",
  duplicate: "该微信已关联其他账号", failed: "绑定失败，请检查网络或微信插件后重试",
};

function clawCard() {
  const { name, id: owner } = home.me;
  const body = el("div", { class: "stack" }, "正在读取…");
  const card = el("div", { class: "card stack", id: "clawbot" }, el("h3", {}, "普通微信 · PairMemory"), body);
  let timer, version = 0, previous = "";
  const path = "/api/me/clawbot";
  function action(label, kind, fn) {
    const button = el("button", { class: "btn " + kind }, label);
    button.addEventListener("click", busy(button, fn));
    return button;
  }
  async function change(action, pin) {
    if (action === "unbind" && !confirm("确定断开这个微信？已保存的问答和记忆会保留。")) return;
    clearTimeout(timer);
    version++;
    try { await api(path, { action, pin, owner }); }
    finally { await refresh(); }
  }
  function draw(d) {
    const state = d.state;
    const canStart = ["off", "expired", "duplicate", "failed"].includes(state);
    const connected = ["online", "connecting", "retry", "invalid"].includes(state);
    const tip = (msg) => el("p", { class: "small muted" }, msg);
    body.replaceChildren(el("div", { class: "row between" }, el("b", {}, name),
      el("span", { class: "badge " + (state === "online" ? "ok" : "warn") }, clawStates[state])));
    if (d.issue) body.append(el("p", { class: "err small" }, d.issue));
    if (canStart) {
      body.append(tip("用自己的微信扫码，在「微信 ClawBot」里向 PairMemory 发文字或 #编号。只处理发给机器人的消息。"),
        tip("若 ClawBot 已连接其他助手，重新绑定可能断开原连接。"),
        action("绑定我的微信", "primary", () => change("begin")));
      return;
    }
    if (state === "scan" || state === "scanned") {
      body.append(tip("请用本人的微信扫一扫并确认。不要转发二维码。"),
        el("img", { src: d.qr, width: "224", height: "224", alt: "微信 ClawBot 绑定二维码" }));
    } else if (state === "pin") {
      const pin = el("input", { type: "text", inputmode: "numeric", maxlength: 12, autocomplete: "off" });
      body.append(el("label", {}, "输入本次绑定时微信显示的数字", pin),
        action("提交验证", "primary", () => change("pin", pin.value.trim())));
    } else if (state === "verify") {
      body.append(tip("请在 5 分钟内打开微信的「微信 ClawBot」会话，只发送下面六位数字。请勿转发。"),
        el("h2", { id: "claw-code" }, d.code), tip("配对成功之前，PairMemory 不会读取你的记忆。"));
    } else if (connected) {
      body.append(tip("在微信 ClawBot 里发送「我是谁」验证身份，发送 #编号 查看原话。"),
        tip("最近收到消息　" + (d.last || "本次启动后暂无")));
    }
    body.append(action(connected ? "解除绑定" : "取消绑定", "danger", () => change("unbind")));
  }
  async function refresh() {
    if (!card.isConnected) return;
    const v = ++version;
    clearTimeout(timer);
    try {
      const data = await api(path + "?" + qs({ owner }));
      if (!card.isConnected || version !== v) return;
      const key = JSON.stringify(data);
      if (key !== previous) { draw(data); previous = key; }
      if (["starting", "scan", "scanned", "pin", "verify", "connecting", "retry", "online"].includes(data.state))
        timer = setTimeout(refresh, data.state === "online" ? 15000 : 1600);
    } catch (e) {
      if (version !== v || !card.isConnected) return;
      previous = "";
      body.replaceChildren(el("p", { class: "err" }, e.message), action("重新读取", "", refresh));
    }
  }
  timer = setTimeout(refresh, 0);
  return card;
}

function viewSettings(view, page) {
  const oldPw = el("input", { type: "password", autocomplete: "current-password" });
  const newPw = el("input", { type: "password", autocomplete: "new-password", minlength: 8 });
  const save = el("button", { class: "btn primary" }, "修改密码");
  save.addEventListener("click", busy(save, async () => {
    await api("/api/password", { old: oldPw.value, new: newPw.value });
    oldPw.value = newPw.value = "";
    toast("密码已修改。其他设备上的登录已退出。");
  }));
  const speakerSel = el("select", {}, ...home.speakers.map((s) => el("option", { value: s }, s)));
  speakerSel.value = home.my_speaker;
  speakerSel.addEventListener("change", async () => {
    try { await api("/api/me/speaker", { speaker: speakerSel.value }); home.my_speaker = speakerSel.value; toast("已保存：你的消息会显示在右边。"); }
    catch (e) { toast(e.message); }
  });
  const ov = home.overview;
  view.append(head(page), el("div", { class: "cards" },
    el("div", { class: "card" }, el("h3", {}, "账号"), el("dl", { class: "kv" }, el("dt", {}, "名字"), el("dd", {}, home.me.name),
      el("dt", {}, "身份"), el("dd", {}, home.me.root ? "root 超级管理员" : "普通账户"))),
    home.me.root ? null : clawCard(),
    home.me.root ? null : el("div", { class: "card" }, el("h3", {}, "我在聊天记录里是"), el("p", { class: "small muted" }, "选好后，你说的话显示在右边，对方的在左边。"), speakerSel),
    el("div", { class: "card stack" }, el("h3", {}, "修改密码"), el("label", {}, "原密码", oldPw), el("label", {}, "新密码（至少 8 位）", newPw), el("div", { class: "row end" }, save)),
    el("div", { class: "card" }, el("h3", {}, "资料概况"), el("dl", { class: "kv" },
      el("dt", {}, "聊天记录"), el("dd", {}, `${fmt(ov.total)} 条`), el("dt", {}, "时间范围"), el("dd", {}, ov.total ? `${day(ov.first)} 至 ${day(ov.last)}` : "—"),
      ...ov.people.flatMap((p) => [el("dt", {}, p.name), el("dd", {}, `${fmt(p.count)} 条`)]),
      el("dt", {}, "已整理进记忆"), el("dd", {}, `${fmt(home.stats.done)} 条`), el("dt", {}, "当前模型服务"), el("dd", {}, home.status.provider ? home.status.provider.name : "未配置")))));
}

/* ---------- 管理（root） ---------- */

async function viewAdmin(view, page) {
  view.append(head(page), el("p", { class: "muted small" }, "正在读取…"));
  try { admin = await api("/api/admin"); } catch (e) { view.lastChild.replaceWith(el("p", { class: "err" }, e.message)); return; }
  const A = admin;
  view.lastChild.remove();
  view.append(serviceCard(A), usageCard(A), digestCard(A), wechatCard(A), clawAdmin(A), accountsCard(A), clearCard(A), paramsCard(A));
}

const DEFAULT_MODELS = { aistudio: ["gemini-4-neon", "gemini-4-hydrogen"], codex: ["gpt-6.3-astra", "gpt-6-luna"] };

const EFFORT_LABELS = {
  "": "跟随代理", none: "关闭", minimal: "最低", low: "低", medium: "中", high: "高",
  xhigh: "很高", max: "最大", ultra: "超高", persistent: "持续",
};

function modelPicker(role, title) {
  const model = el("select", { id: role + "-model" });
  const custom = el("input", { id: role + "-custom", placeholder: "输入服务提供的完整模型 ID", maxlength: 120,
    "aria-label": title + " ID", autocomplete: "off", spellcheck: "false", hidden: true });
  const strength = el("select", { id: role + "-effort" });
  const effortField = el("label", {}, "思考强度", strength);
  const value = () => model.value === "*" ? custom.value.trim() : model.value;
  let live = [];
  function efforts(selected) {
    const offered = live.find((m) => m.id === value())?.efforts;
    const levels = offered?.length ? offered : ["low", "medium", "high", "xhigh"];
    const options = new Set(["", ...levels]);
    if (selected) options.add(selected);
    strength.replaceChildren(...Array.from(options, (v) =>
      el("option", { value: v }, v ? `${EFFORT_LABELS[v] || v} · ${v}` : EFFORT_LABELS[""])));
    strength.value = selected;
  }
  model.addEventListener("change", () => {
    custom.hidden = model.value !== "*";
    efforts("");
    if (!custom.hidden) custom.focus();
  });
  function fill(service, catalog, models, selected, effort) {
    const proxy = service === "codex";
    const manual = selected === "*";
    live = proxy ? models : [];
    const options = new Map(live.map((m) => [m.id, m.id]));
    if (!live.length) {
      for (const m of catalog.filter((m) => m.service === service)) {
        options.set(m.id, proxy || !m.price ? m.id : `${m.label} · $${m.price[0]} / $${m.price[1]}`);
      }
    }
    if (selected && !manual && !options.has(selected)) options.set(selected, selected + "（列表外）");
    model.replaceChildren(...Array.from(options, ([id, label]) => el("option", { value: id }, label)));
    model.append(el("option", { value: "*" }, "手动输入模型 ID…"));
    if (selected) model.value = selected;
    custom.hidden = !manual;
    effortField.hidden = !proxy;
    efforts(proxy ? effort : "");
  }
  return { model, strength, value, fill, box: el("div", { class: "stack" },
    el("label", {}, title, model), custom, effortField) };
}

function serviceCard(A) {
  const cur = A.current;
  const preset = el("select", { id: "model-service" }, ...A.presets.map((p) => el("option", { value: p.id }, p.name)));
  preset.value = cur.preset || "codex";
  const keyState = el("div", { class: "small" });
  const ask = modelPicker("ask", "问答用模型");
  const digest = modelPicker("digest", "整理记忆用模型");
  const hint = el("p", { class: "tiny muted" });
  const status = el("span", { class: "tiny muted", role: "status" });
  const refresh = el("button", { class: "btn small", type: "button" }, "刷新模型列表");
  const catalogRow = el("div", { class: "row between" }, status, refresh);
  let models = [];
  function draw() {
    const p = A.presets.find((x) => x.id === preset.value);
    const ok = A.keys[p.key_ref];
    keyState.replaceChildren(el("span", { class: "badge " + (ok ? "ok" : "warn") }, ok ? "密钥已配置" : "密钥未配置"), " ",
      el("span", { class: "muted" }, ok ? p.key_ref : `需在服务端配置 ${p.key_ref}`));
    const same = preset.value === cur.preset;
    const proxy = preset.value === "codex";
    const defaults = DEFAULT_MODELS[preset.value] || [];
    ask.fill(p.id, A.catalog, models, same ? cur.ask_model : defaults[0], same ? A.settings.ask_effort : "");
    digest.fill(p.id, A.catalog, models, same ? cur.digest_model : defaults[1], same ? A.settings.digest_effort : "");
    catalogRow.hidden = !proxy;
    hint.textContent = proxy
      ? "强度越高，推理通常越慢。可用档位和额度以代理与上游模型为准。切换整理模型后只自动整理新导入的记录。"
      : "直连 Google AI Studio，使用独立的 API 密钥。价格按每百万输入和输出 token 估算。";
    if (proxy && !models.length && !refresh.disabled) refresh.click();
  }
  refresh.addEventListener("click", busy(refresh, async () => {
    status.textContent = "正在读取代理模型…";
    try {
      const r = await api("/api/admin/proxy-models", {});
      if (!r.models.length) throw new Error("代理未列出模型。");
      models = r.models;
      status.textContent = `代理列出 ${models.length} 个模型，可手动输入其他 ID`;
      if (preset.value === "codex") {
        for (const pick of [ask, digest]) pick.fill("codex", A.catalog, models, pick.model.value, pick.strength.value);
      }
    } catch (e) {
      status.textContent = e.message + " 已保留原选项，可手填模型 ID。";
    }
  }));
  preset.addEventListener("change", draw);
  draw();
  const settings = () => {
    if (!ask.value() || !digest.value()) throw new Error("请填写问答和整理记忆的模型 ID。");
    return { preset: preset.value, ask_model: ask.value(), digest_model: digest.value(),
      ask_effort: ask.strength.value, digest_effort: digest.strength.value };
  };
  const test = el("button", { class: "btn" }, "测试连接");
  const save = el("button", { class: "btn primary" }, "保存");
  const result = el("p", { class: "small muted", role: "status" });
  const card = el("div", { class: "card stack model-card" }, el("h3", {}, "模型服务"),
    el("p", { class: "small muted" }, cur.name ? `当前使用 ${cur.name}。问答用 ${cur.ask_model}，整理记忆用 ${cur.digest_model}。` : "还没有配置模型服务。"),
    el("div", { class: "grid2" }, el("label", {}, "服务商", preset),
      el("div", { class: "stack" }, el("span", { class: "small muted" }, "密钥"), keyState)),
    catalogRow, el("div", { class: "grid2" }, ask.box, digest.box), hint,
    el("p", { class: "tiny muted" }, "测试当前选择只发送测试文字，可能消耗额度。保存后才会应用到 PairMemory。"),
    result, el("div", { class: "row end" }, test, save));
  card.addEventListener("input", () => { result.textContent = ""; });
  test.addEventListener("click", busy(test, async () => {
    const opts = settings();
    result.textContent = "正在测试所选模型…";
    try {
      const r = await api("/api/admin/test", opts);
      if (result.textContent) result.textContent = "连接正常 · " + r.model;
    } catch (e) {
      if (result.textContent) result.textContent = e.message;
    }
  }));
  save.addEventListener("click", busy(save, async () => {
    const opts = settings();
    const boundary = cur.preset !== opts.preset || (opts.preset === "codex" && opts.digest_model !== cur.digest_model);
    if (boundary && !confirm("保存后，旧的待整理记录会留在本地，未完成的整理任务会停止。新模型只自动整理之后导入的记录。已有记忆保留，问答可使用相关原话。继续吗？")) return;
    await api("/api/admin/models", opts);
    toast("已保存模型设置。");
    if (card.isConnected) go("admin");
  }));
  return card;
}

function usageCard(A) {
  const t = A.usage.total;
  const rows = A.usage.models.map((m) => el("tr", {},
    el("td", {}, el("div", {}, m.model || "（未知）"), el("div", { class: "tiny muted" }, m.provider)),
    el("td", { class: "small" }, Object.entries(m.kinds).map(([k, n]) => `${k} ${fmt(n)}`).join("、")),
    el("td", { class: "num" }, fmt(m.calls), m.failed ? el("div", { class: "tiny muted" }, `失败 ${fmt(m.failed)}`) : null),
    el("td", { class: "num" }, fmt(m.tokens_in)), el("td", { class: "num" }, fmt(m.tokens_out)),
    el("td", { class: "num" }, m.priced ? usd(m.cost) : m.subscription ? "订阅额度" : "—", m.estimated ? el("div", { class: "tiny muted" }, "含估算") : null),
    el("td", { class: "num" }, m.priced ? usd(m.cost_1d) : m.subscription ? fmt(m.calls_1d) + " 次" : "—")));
  return el("div", { class: "card" }, el("h3", {}, "用量与费用"),
    el("div", { class: "tiles" }, tile("累计花费（估算）", usd(t.cost)), tile("近 24 小时", usd(t.cost_1d)), tile("近 30 天", usd(t.cost_30d)),
      tile("调用次数", fmt(t.calls)), tile("今天还可调用", fmt(Math.max(0, A.budget_left)))),
    el("div", { class: "table-wrap" }, el("table", {}, el("tr", {}, el("th", {}, "模型 / 服务"), el("th", {}, "用途"), el("th", { class: "num" }, "次数"),
      el("th", { class: "num" }, "输入 tokens"), el("th", { class: "num" }, "输出 tokens"), el("th", { class: "num" }, "费用"), el("th", { class: "num" }, "近 24 小时")), ...rows)),
    el("p", { class: "tiny muted" }, "Google 直连费用按调用当天的价格估算。代理调用的实际费用和额度请查看代理后台。"));
}

function tile(name, value) { return el("div", { class: "tile" }, el("small", {}, name), el("b", {}, value)); }

function digestCard(A) {
  const st = A.status, set = A.settings;
  const pending = st.waiting + st.held;
  const mode = el("div", { class: "seg" }, ...[["manual", "手动（点按钮才整理）"], ["auto", "自动（新记录随时整理）"]].map(([k, n]) =>
    el("button", { class: set.digest_mode === k ? "on" : "", on: async () => { try { await api("/api/admin/settings", { digest_mode: k }); go("admin"); } catch (e) { toast(e.message); } } }, n)));
  const run = el("button", { class: "btn primary big" }, "更新记忆");
  run.addEventListener("click", busy(run, async () => {
    const r = await api("/api/admin/release", {});
    toast(`已开始整理${r.released ? `（放行 ${fmt(r.released)} 条）` : ""}，可以离开页面，稍后回来看进度。`);
    setTimeout(() => go("admin"), 1500);
  }));
  const redo = el("button", { class: "btn" }, "重新整理最近一次导入的消息");
  redo.addEventListener("click", busy(redo, async () => {
    if (!confirm("把最近一次导入里还没有任何 AI 记忆引用的消息重新交给当前模型整理一遍？已有记忆不变。")) return;
    const r = await api("/api/admin/redigest", {});
    toast(r.count ? `已重新排队 ${fmt(r.count)} 条，正在整理。` : "没有需要重新整理的消息。");
    setTimeout(() => go("admin"), 1500);
  }));
  const cap = el("input", { type: "number", min: 0, max: 5000, value: set.daily_calls });
  const saveCap = el("button", { class: "btn" }, "保存上限");
  saveCap.addEventListener("click", busy(saveCap, async () => { await api("/api/admin/settings", { daily_calls: cap.value }); toast("已保存"); go("admin"); }));
  const pause = el("button", { class: "btn" + (set.paused === "1" ? " primary" : "") }, set.paused === "1" ? "继续外发" : "暂停所有外发");
  pause.addEventListener("click", busy(pause, async () => { await api("/api/admin/settings", { paused: set.paused !== "1" }); go("admin"); }));
  const running = set.digest_now === "1" || set.digest_mode === "auto";
  return el("div", { class: "card stack" }, el("h3", {}, "记忆整理"),
    el("div", { class: "tiles" }, tile("等待整理", fmt(pending)), tile("已整理的消息", fmt(home.stats.done)), tile("AI 记忆", fmt(A.notes.ai || 0)), tile("手动记忆", fmt(A.notes.manual || 0))),
    el("div", { class: "row between" }, el("div", { class: "small" }, set.paused === "1" ? el("span", { class: "badge warn" }, "已暂停外发") :
      running && pending ? el("span", { class: "badge ok" }, "正在整理…") : el("span", { class: "badge" }, pending ? "等待点「更新记忆」" : "全部整理完了")), run),
    set.worker_error ? el("div", { class: "result bad small" }, "最近的问题：" + set.worker_error) : null,
    el("div", { class: "row" }, redo),
    st.local_only ? el("p", { class: "tiny muted" }, `另有 ${fmt(st.local_only)} 条是在以前的服务时期没整理完的，按约定留在本地、不会自动重发。`) : null,
    el("label", {}, "整理方式", mode),
    el("div", { class: "row" }, el("label", { class: "grow" }, "每 24 小时最多调用次数（问答和整理一起算）", cap), saveCap, pause));
}

function accountsCard(A) {
  const rows = A.accounts.filter((a) => a.id !== "root").map((a) => {
    const sp = el("select", {}, el("option", { value: "" }, "（未设置）"), ...home.speakers.map((s) => el("option", { value: s }, s)));
    sp.value = a.speaker || "";
    sp.addEventListener("change", async () => { try { await api("/api/me/speaker", { account: a.id, speaker: sp.value }); toast("已保存"); } catch (e) { toast(e.message); } });
    const pw = el("input", { type: "password", placeholder: "新密码（至少 8 位）", autocomplete: "new-password" });
    const set = el("button", { class: "btn" }, "重设");
    set.addEventListener("click", busy(set, async () => { await api("/api/admin/password", { account: a.id, password: pw.value }); pw.value = ""; toast(`已重设 ${a.name} 的密码`); }));
    const view = el("button", { class: "btn" }, "查看问答");
    view.addEventListener("click", () => postsOf(a));
    return el("div", { class: "card", style: null }, el("div", { class: "row between" }, el("div", { class: "row" }, el("div", { class: "avatar" }, initial(a.name)), el("b", {}, a.name)), view),
      el("div", { class: "grid2" }, el("label", {}, "在聊天记录里是", sp), el("label", {}, "重设密码", el("div", { class: "row" }, el("div", { class: "grow" }, pw), set))));
  });
  return el("div", { class: "card" }, el("h3", {}, "账号"), el("div", { class: "stack" }, ...rows));
}

function clawAdmin(A) {
  const card = el("div", { class: "card stack" }, el("h3", {}, "普通微信 · ClawBot"),
    el("p", { class: "small muted" }, "请两人各自登录普通账号，在「我的」中扫码绑定。这里可以查看状态或断开连接。"));
  for (const a of A.accounts.filter((a) => a.id !== "root")) {
    const d = A.clawbot?.[a.id] || { state: "off" };
    const btn = el("button", { class: "btn danger" }, "断开连接");
    btn.addEventListener("click", busy(btn, async () => {
      if (!confirm(`确认断开 ${a.name} 的普通微信连接？`)) return;
      await api("/api/admin/clawbot/unbind", { account: a.id });
      if (card.isConnected) go("admin");
    }));
    card.append(el("div", { class: "row between" }, el("div", {}, el("b", {}, a.name), "　", clawStates[d.state],
      el("div", { class: "tiny muted" }, d.issue || (d.last ? "最近收到消息　" + d.last : ""))),
      d.state === "off" ? null : btn));
  }
  return card;
}

/* WeCom intelligent bot */
function wechatCard(A) {
  const W = A.wx || {};
  const card = el("div", { class: "card stack" }, el("h3", {}, "企业微信机器人"));
  if (!W.configured) {
    card.append(el("p", { class: "small muted" }, "还没有接上企业微信。在企业微信里建一个「智能机器人」（API 模式、长连接），把它的 Bot ID 和 Secret 写进 PairMemory 的 Compose：PM_WECOM_BOT_ID、PM_WECOM_SECRET，重启后这里会显示连接状态。"));
    return card;
  }
  const ok = W.state === "online";
  const again = el("button", { class: "btn" }, "重新连接");
  again.addEventListener("click", busy(again, async () => { await api("/api/admin/wx/reconnect", {}); toast("正在重新连接"); setTimeout(() => go("admin"), 2500); }));
  card.append(
    el("div", { class: "row between" }, el("div", { class: "small" }, "长连接：", el("span", { class: "badge " + (ok ? "ok" : "warn") }, W.state_text), W.since ? el("span", { class: "tiny muted" }, "  自 " + W.since) : ""), again),
    el("div", { class: "tiny muted" }, `Bot ID：${W.bot_id}；最近一次收到消息：${W.last_push || "还没有"}`));
  if (W.last_error) card.append(el("div", { class: "tiny err" }, "最近的问题：" + W.last_error));
  if (W.last_shape) card.append(el("details", { class: "more" }, el("summary", {}, "收到过认不出的消息格式（只有字段名，没有内容）"), el("pre", { class: "tiny" }, W.last_shape)));
  const accounts = A.accounts.filter((a) => a.id !== "root");
  const people = (W.people || []).map((p) => {
    const sel = el("select", {}, el("option", { value: "" }, "不回答此人"), ...accounts.map((a) => el("option", { value: a.id }, a.name)));
    sel.value = p.account || "";
    sel.addEventListener("change", async () => { try { await api("/api/admin/wx/person", { wxid: p.wxid, account: sel.value }); toast("已保存"); } catch (e) { toast(e.message); } });
    return el("div", { class: "row between wx-row" }, el("div", {}, el("b", {}, p.wxid), el("div", { class: "tiny muted" }, `企业微信账号 · ${p.last}`)), sel);
  });
  const chats = (W.chats || []).map((c) => {
    const name = el("input", { value: c.name || "", placeholder: "给这个群起个名字" });
    const tog = el("button", { class: "btn" + (c.allowed ? " primary" : "") }, c.allowed ? "已允许回答" : "不回答");
    tog.addEventListener("click", busy(tog, async () => { await api("/api/admin/wx/chat", { id: c.id, allowed: !c.allowed, name: name.value.trim() }); go("admin"); }));
    return el("div", { class: "row between wx-row" }, el("div", { class: "grow" }, name, el("div", { class: "tiny muted" }, `${c.id} · ${c.last}`)), tog);
  });
  card.append(el("h4", {}, "谁可以问"),
    people.length ? el("div", { class: "stack" }, ...people) : el("p", { class: "small muted" }, "还没有人给机器人发过消息。你们各自在企业微信里给机器人发一句话，刷新后在这里把人对应到账号。"),
    el("h4", {}, "在哪些群里回答"),
    chats.length ? el("div", { class: "stack" }, ...chats) : el("p", { class: "small muted" }, "机器人还没在群里收到过消息。把它加进群、在群里 @它 说一句后刷新。"),
    el("p", { class: "tiny muted" }, "群里要 @机器人 才回答，只用共同记忆；单聊直接回答，会用提问人的私人记忆。"));
  return card;
}

/* Root only. Deleting cannot be undone, so every bulk action asks the user to type 删除. */
function sure(what) {
  return prompt(`${what}\n删除后无法恢复。确定的话请输入：删除`) === "删除";
}

async function clearIt(what, body, label) {
  const r = await api("/api/admin/clear/" + what, body);
  toast(`已删除${label}（${fmt(r.count)} 条）`);
  return r;
}

function clearCard(A) {
  const C = A.clear || { posts: {}, notes: {} };
  const N = (k) => C.notes[k] || { ai: 0, manual: 0 };
  const act = (text, ask, what, body, label) => {
    const b = el("button", { class: "btn" }, text);
    b.addEventListener("click", busy(b, async () => { if (!sure(ask)) return; await clearIt(what, body, label); go("admin"); }));
    return b;
  };
  const rows = A.accounts.filter((a) => a.id !== "root").map((a) => el("div", { class: "row between wx-row" },
    el("b", {}, a.name),
    el("div", { class: "row" },
      act(`清空问答（${fmt(C.posts[a.id] || 0)} 次提问）`, `删除 ${a.name} 的全部问答（网页、企业微信、普通微信里问过的都算，连同提问附的图片）？`, "qa-all", { scope: a.id }, `${a.name} 的问答`),
      act(`清空私人记忆（${fmt(N(a.id).ai + N(a.id).manual)} 条）`, `删除 ${a.name} 的全部私人记忆（AI 记的和手写的）？`, "notes-all", { scope: a.id }, `${a.name} 的私人记忆`))));
  const both = N("both");
  return el("div", { class: "card stack" }, el("h3", {}, "清除问答和记忆"),
    el("p", { class: "tiny muted" }, "只有 root 能用。删除是真删除，不能恢复；聊天原文不受影响。单条的问答在「账号 → 查看问答」里删，单条的记忆在「记忆」页里删。"),
    ...rows,
    el("div", { class: "row between wx-row" }, el("b", {}, "共同记忆"), el("div", { class: "row" },
      act(`清空 AI 记的（${fmt(both.ai)} 条）`, "删除共同记忆里所有 AI 整理的记忆？手写的保留。之后可以在「记忆整理」里重新整理。", "notes-all", { scope: "both", who: "ai" }, "共同记忆里的 AI 记忆"),
      act(`全部清空（${fmt(both.ai + both.manual)} 条）`, "删除全部共同记忆（AI 记的和手写的）？", "notes-all", { scope: "both" }, "全部共同记忆"))));
}

async function postsOf(a) {
  const body = el("div", { class: "thread" });
  const load = async () => {
    try {
      const d = await api("/api/posts?scope=" + a.id);
      const wipe = el("button", { class: "btn" }, "清空全部问答");
      wipe.addEventListener("click", busy(wipe, async () => {
        if (!sure(`删除 ${a.name} 的全部问答？`)) return;
        await clearIt("qa-all", { scope: a.id }, `${a.name} 的问答`); load(); go("admin");
      }));
      const item = (p) => {
        if (p.role !== "user") return answerCard({ answer: p.body, provider: p.origin === "local" ? "" : p.origin });
        const del = el("button", { class: "link small qa-del", on: async () => {
          if (!confirm("删除这条提问和它的回答？删除后无法恢复。")) return;
          try { await clearIt("qa", { scope: a.id, id: p.id }, "这条问答"); load(); } catch (e) { toast(e.message); }
        } }, "删除这条问答");
        return el("div", { class: "qa-q" }, questionBubble(p), del);
      };
      body.replaceChildren(...(d.posts.length ? [el("div", { class: "row between" }, el("span", { class: "tiny muted" }, "最近 60 条"), wipe), ...d.posts.map(item)]
        : [empty("还没有问答。")]));
    } catch (e) { body.replaceChildren(el("p", { class: "err" }, e.message)); }
  };
  openDrawer(`${a.name} 的问答`, body);
  load();
}

function paramsCard(A) {
  const st = A.status;
  const kv = (pairs) => el("dl", { class: "kv" }, ...pairs.flatMap(([k, v]) => [el("dt", {}, k), el("dd", {}, v)]));
  return el("div", { class: "card stack" }, el("h3", {}, "全部参数"),
    kv([["网络代理", A.proxy ? "已配置 PM_PROXY（用于外部模型请求）" : "未配置"],
      ...Object.entries(A.keys).map(([k, v]) => [k, v ? "已配置" : "未配置"]),
      ...A.presets.map((p) => [p.name + " 地址", p.base]),
      ["旧档暂留天数", (A.settings.hold_days || "45") + " 天：切换服务后新导入、但比切换早这么多天的消息先留本地"],
      ["暂留的旧档", fmt(st.held) + " 条"], ["整理任务", Object.entries(A.jobs).map(([k, n]) => `${k} ${n}`).join("、") || "无"]]),
    el("details", { class: "more" }, el("summary", {}, `服务切换记录（${st.switches.length}）`),
      el("table", {}, ...st.switches.map((w) => el("tr", {}, el("td", {}, "#" + w.id), el("td", {}, w.name), el("td", {}, w.started), el("td", { class: "small muted" }, `分界 #${w.boundary}`))))),
    el("details", { class: "more" }, el("summary", {}, `放行记录（${A.grants.length}）`),
      el("table", {}, ...A.grants.map((g) => el("tr", {}, el("td", {}, g.created), el("td", {}, g.who || ""), el("td", { class: "num" }, fmt(g.count)), el("td", { class: "small muted" }, g.reason))))));
}

/* ---------- boot ---------- */

window.addEventListener("hashchange", () => { if (home) { closeDrawer(); go(location.hash.slice(1)); } });
wireGate();
start().catch(() => { if ($("#gate").hidden) gate(); });

/* ---------- 日志（root） ---------- */

const logState = { kind: "", q: "", failed: false };

function viewLogs(view, page) {
  const st = logState;
  const kinds = [["", "全部"], ["login", "登录"], ["op", "操作"], ["ask", "提问"], ["system", "系统"]];
  const labels = { login: "登录", op: "操作", ask: "提问", system: "系统" };
  const tabs = el("div", { class: "chips" });
  const input = el("input", { type: "search", placeholder: "按人、事件、IP 搜索", value: st.q });
  const list = el("div", { class: "logs" });
  const more = el("div", { class: "load-more" });
  const summary = el("div", { class: "small muted" });
  let before = 0;
  const drawTabs = (d) => {
    tabs.replaceChildren(...kinds.map(([k, n]) => {
      const bad = d && k ? (d.unread[k] || 0) : 0;
      return el("button", { class: "chip" + (st.kind === k ? " on" : ""), on: () => { st.kind = k; load(); } }, n,
        bad ? el("span", { class: "count bad" }, String(bad)) : null);
    }), el("button", { class: "chip" + (st.failed ? " on" : ""), on: () => { st.failed = !st.failed; load(); } }, "只看失败"));
  };
  const row = (e) => el("div", { class: "log" + (e.ok ? "" : " bad") },
    el("div", { class: "log-when" }, e.when.slice(5), el("small", {}, e.when.slice(0, 4))),
    el("div", { class: "log-main" },
      el("div", { class: "row" }, el("span", { class: "badge " + (e.ok ? "" : "warn") }, labels[e.kind] || e.kind),
        el("b", {}, e.action), e.who ? el("span", { class: "log-who" }, e.who) : null,
        e.times > 1 ? el("span", { class: "tiny muted" }, `×${e.times}`) : null,
        el("span", { class: "grow" }), el("span", { class: "badge " + (e.ok ? "ok" : "warn") }, e.ok ? "成功" : "失败")),
      e.detail ? el("div", { class: "small log-detail" }, e.detail) : null,
      e.via || e.ip ? el("div", { class: "tiny muted" }, [e.via, e.ip].filter(Boolean).join(" · ")) : null));
  const load = async (append) => {
    if (!append) { before = 0; list.replaceChildren(el("p", { class: "muted small" }, "正在读取…")); }
    try {
      if (!append && st.kind) await api("/api/admin/logs/seen", { kind: st.kind }).catch(() => {});
      const d = await api("/api/admin/logs?" + qs({ kind: st.kind, q: st.q, failed: st.failed ? 1 : "", before: before || "" }));
      drawTabs(d);
      const rows = d.events.map(row);
      if (append) list.append(...rows); else list.replaceChildren(...(rows.length ? rows : [empty("没有符合条件的日志。")]));
      before = d.events.length ? d.events[d.events.length - 1].id : 0;
      const total = Object.values(d.counts).reduce((a, b) => a + b, 0);
      const bad = Object.values(d.unread).reduce((a, b) => a + b, 0);
      summary.replaceChildren(`共 ${fmt(total)} 条日志，保留一年。`, bad ? `有 ${fmt(bad)} 条新的失败没看过。` : "没有新的失败。",
        bad ? " " : "", bad ? el("button", { class: "link small", on: async () => { await api("/api/admin/logs/seen", {}); load(); } }, "全部标为已看") : "");
      more.replaceChildren(...(d.more ? [el("button", { class: "btn", on: () => load(true) }, "加载更早的")] : []));
    } catch (e) { list.replaceChildren(el("p", { class: "err" }, e.message)); }
  };
  let timer = 0;
  input.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => { st.q = input.value.trim(); load(); }, 350); });
  drawTabs(null);
  view.append(head(page), el("div", { class: "toolbar" }, el("div", { class: "search" }, icon("search"), input), tabs, summary),
    el("div", { class: "card logs-card" }, list), more);
  load();
}
