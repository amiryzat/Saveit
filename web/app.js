// Saveit: no framework, no build step. All text enters the page through textContent, never as HTML.
const app = document.getElementById("app");
const live = document.getElementById("live");
const IOS = /iPhone|iPad|iPod/.test(navigator.userAgent) || (/Mac/.test(navigator.userAgent) && navigator.maxTouchPoints > 1);
const SHARE_MAX = 80 * 1024 * 1024; // files above this are never held in browser memory
const NAMES = { instagram: "Instagram", tiktok: "TikTok", youtube: "YouTube", x: "X", reddit: "Reddit", vimeo: "Vimeo", direct: "File", stream: "Stream", import: "Imported file", other: "Web page" };
const SHAPES = { reel: "Reel", story: "Story", shorts: "Short", photo: "photos", video: "video", post: "post", short: "share link" };
const ACTIVE = ["queued", "downloading", "converting"];
let flash = null, user = null, batch = null, timer = 0, delay = 800, sig = "";
const choice = { off: new Set(), quality: {}, mode: localStorage.getItem("mode") || "compat" };
const held = new Map(); // item id -> File waiting for the tap that opens the share sheet

// ---------- helpers ----------
function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k in el && !k.startsWith("aria") && k !== "list") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...kids.flat().filter((x) => x != null && x !== false));
  return el;
}
const say = (t) => { if (live.textContent !== t) live.textContent = t; };
const mb = (n) => (n >= 1e9 ? (n / 1e9).toFixed(1) + " GB" : n >= 1e6 ? Math.round(n / 1e6) + " MB" : Math.max(1, Math.round(n / 1e3)) + " KB");
const clock = (s) => { s = Math.round(s); return s >= 3600 ? `${(s / 3600) | 0}:${String(((s % 3600) / 60) | 0).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}` : `${(s / 60) | 0}:${String(s % 60).padStart(2, "0")}`; };
const ago = (t) => { const m = (Date.now() / 1000 - t) / 60; return m < 1 ? "just now" : m < 60 ? `${m | 0} min ago` : m < 1440 ? `${(m / 60) | 0} h ago` : `${(m / 1440) | 0} d ago`; };
const count = (n, one, many = one + "s") => `${n} ${n === 1 ? one : many}`;

async function api(path, body, method) {
  let r;
  try {
    r = await fetch(path, { method: method || (body === undefined ? "GET" : "POST"), headers: { "x-saveit": "1", ...(body ? { "content-type": "application/json" } : {}) }, body: body ? JSON.stringify(body) : undefined });
  } catch {
    throw { code: "offline", title: "You're offline.", hint: "Anything already started keeps going. Reconnect to see it." };
  }
  const d = await r.json().catch(() => ({}));
  if (r.ok) return d;
  if (r.status === 401 && d.code === "signed_out") {
    if (user?.guest) throw (flash = { code: "gone", title: "That batch isn't here any more.", hint: "If this keeps happening, allow cookies for this site." });
    user = null; showLogin();
  }
  throw { title: "Something went wrong in the app.", hint: "Try again.", ...d, code: d.code || "http" };
}
const errBox = (e) => h("div", { className: "err", role: "alert" }, h("b", {}, e.title), e.hint || "");
function page(...kids) { clearTimeout(timer); app.classList.remove("has-bar"); app.replaceChildren(...kids); }
const top_ = (...right) => h("header", {}, h("a", { className: "name", href: "#", onclick: (e) => { e.preventDefault(); go(""); } }, h("img", { src: "/icon.svg", alt: "" }), "Saveit"), ...right);
function go(hash) { history.pushState(null, "", hash ? "#" + hash : "/"); route(); }

// ---------- links, recognised as you type ----------
const HOSTS = "instagram\\.com|instagr\\.am|tiktok\\.com|youtube\\.com|youtu\\.be|twitter\\.com|x\\.com|t\\.co|vimeo\\.com|reddit\\.com|redd\\.it";
const LINK = new RegExp(`https?://[^\\s<>"'“”‘’]+|(?<![\\w@./-])(?:[a-z0-9-]+\\.)*(?:${HOSTS})/[^\\s<>"'“”‘’]+`, "gi");
function look(text) {
  return [...text.matchAll(LINK)].map(([raw]) => {
    let u; try { u = new URL(raw.includes("://") ? raw : "https://" + raw); } catch { return { name: "Unreadable link", bad: true }; }
    const on = (...d) => d.some((x) => u.hostname === x || u.hostname.endsWith("." + x)), p = u.pathname;
    const is = (name, hit, what) => (hit ? { name: `${name} ${what}` } : { name, bad: true });
    if (on("instagram.com", "instagr.am")) return is("Instagram", /\/(p|reels?|tv)\/|\/share\/|\/stories\/(?!highlights)[^/]+\/\d/.test(p), /\/reels?\//.test(p) ? "Reel" : p.startsWith("/stories") ? "Story" : p.startsWith("/share") ? "share link" : "post");
    if (on("tiktok.com")) return is("TikTok", /\/(video|photo|v)\/\d|^\/t\//.test(p) || /^(vm|vt)\./.test(u.hostname), p.includes("/photo/") ? "photos" : p.includes("/video/") ? "video" : "share link");
    if (on("youtube.com", "youtu.be")) return is("YouTube", on("youtu.be") || /^\/(shorts|live|embed)\//.test(p) || u.searchParams.has("v"), p.startsWith("/shorts") ? "Short" : "video");
    if (on("x.com", "twitter.com", "t.co")) return is("X", on("t.co") || /\/status\//.test(p), on("t.co") ? "share link" : "post");
    if (on("reddit.com", "redd.it")) return { name: "Reddit post" };
    if (on("vimeo.com")) return { name: "Vimeo video" };
    return { name: /\.(m3u8|mpd)$/i.test(p) ? "Stream" : /\.(jpe?g|png|webp|gif|avif|heic|mp4|m4v|mov|webm|mkv)$/i.test(p) ? "File" : "Web page", host: u.hostname };
  });
}

// ---------- sign in ----------
function showLogin() {
  const name = h("input", { name: "username", autocomplete: "username", value: "owner", autocapitalize: "none", required: true });
  const pw = h("input", { type: "password", name: "password", autocomplete: "current-password", required: true });
  const out = h("div"), btn = h("button", { className: "btn" }, "Sign in");
  page(h("main", { className: "login" }, h("h1", {}, "Saveit"), h("p", { className: "soft" }, "For the owner and invited people."),
    h("form", { onsubmit: async (e) => {
      e.preventDefault(); btn.disabled = true; out.replaceChildren();
      try { await api("/api/login", { name: name.value, password: pw.value }); batch = null; await boot(); } catch (x) { out.replaceChildren(errBox(x)); btn.disabled = false; pw.select(); }
    } }, h("label", { className: "field" }, "Name", name), h("label", { className: "field" }, "Password", pw), out, btn)));
}

// ---------- home ----------
let key = crypto.randomUUID();
async function showHome() {
  const out = h("div"), found = h("ul", { className: "found" }), past = h("section", { hidden: true });
  const box = h("textarea", { id: "links", placeholder: "Paste one or more links", inputMode: "url", autocapitalize: "none", autocomplete: "off", spellcheck: false, value: sessionStorage.getItem("draft") || "" });
  const btn = h("button", { className: "btn", type: "submit" }, "Show media");
  const read = () => {
    const f = look(box.value), n = f.length;
    sessionStorage.setItem("draft", box.value);
    btn.disabled = !n;
    btn.textContent = n > 1 ? `Show media from ${n} links` : "Show media";
    found.replaceChildren(...f.map((x) => h("li", {}, h("b", {}, x.name), h("span", { className: "soft small" }, x.bad ? "Needs a link to one post" : x.host || ""))));
    return f;
  };
  box.addEventListener("input", () => { key = crypto.randomUUID(); read(); });
  const submit = async (e) => {
    e?.preventDefault(); btn.disabled = true; out.replaceChildren();
    try {
      batch = await api("/api/batches", { text: box.value, key }); // same key until the text changes, so a retry can't make two
      sessionStorage.removeItem("draft"); key = crypto.randomUUID(); resetChoice(); go("b=" + batch.id);
    } catch (x) { out.replaceChildren(errBox(x)); btn.disabled = false; }
  };
  const paste = h("button", { className: "quiet", type: "button", onclick: async () => {
    try { const t = await navigator.clipboard.readText(); if (!t) throw 0; box.value = t; box.dispatchEvent(new Event("input")); btn.focus(); }
    catch { box.focus(); out.replaceChildren(h("p", { className: "soft small" }, "Couldn't read the clipboard. Touch and hold in the box, then tap Paste.")); }
  } }, "Paste");
  const clear = h("button", { className: "quiet", type: "button", onclick: () => { box.value = ""; box.dispatchEvent(new Event("input")); box.focus(); } }, "Clear");
  const file = h("input", { type: "file", accept: "video/*", "aria-label": "Import a video to convert", onchange: () => file.files[0] && upload(file.files[0], out) });
  page(top_(h("button", { className: "quiet", onclick: () => go("status") }, user.stale ? "Status: check overdue" : "Status")),
    h("main", {}, h("h1", {}, "What do you want to keep?"),
      h("form", { onsubmit: submit }, h("div", { className: "drop" }, h("label", { className: "sr", htmlFor: "links" }, "Links"), box, h("div", { className: "row" }, paste, clear)), found, btn), out,
      h("p", { className: "soft small" }, h("span", { className: "pickfile quiet" }, "Import a video to convert", file)), past,
      h("section", {}, h("p", { className: "soft small" }, "Save only what's yours or what you have permission to keep."))));
  read();
  if (flash) { out.replaceChildren(errBox(flash)); flash = null; }
  try {
    const list = await api("/api/batches");
    if (list.length) { past.hidden = false; past.append(h("h2", {}, "Recent"), h("ul", { className: "list" }, list.map((b) => {
      const its = b.links.flatMap((l) => l.items), ready = its.filter((i) => i.status === "ready").length, busy = its.some((i) => ACTIVE.includes(i.status));
      const names = [...new Set(b.links.filter((l) => l.status !== "duplicate").map((l) => (l.by ? l.by : NAMES[l.platform] || "Link")))].join(", ");
      const st = busy ? "Saving" : ready ? `${ready} ready` : its.some((i) => i.status === "expired") ? "Expired" : its.length ? "Not saved" : b.links.some((l) => ["queued", "resolving"].includes(l.status)) ? "Looking" : "Failed";
      return h("li", {}, h("a", { href: "#b=" + b.id, onclick: (e) => { e.preventDefault(); resetChoice(); go("b=" + b.id); } }, h("span", {}, names), h("span", { className: "end soft small" }, `${st}, ${ago(b.created)}`)));
    }))); }
  } catch { /* the main action still works without the list */ }
}
function upload(f, out) {
  if (f.size > user.max_bytes) return out.replaceChildren(errBox({ title: "That file is over the size limit.", hint: `The limit is ${mb(user.max_bytes)}.` }));
  const bar = h("progress", { max: 1, value: 0, "aria-label": "Upload" }), x = new XMLHttpRequest();
  out.replaceChildren(h("p", { className: "small" }, "Uploading " + f.name), bar);
  x.upload.onprogress = (e) => { bar.value = e.loaded / e.total; };
  x.onload = () => { let d = {}; try { d = JSON.parse(x.responseText); } catch { /* handled below */ } if (x.status === 200) { batch = d; resetChoice(); go("b=" + d.id); } else out.replaceChildren(errBox({ title: d.title || "The upload failed.", hint: d.hint || "Try again." })); };
  x.onerror = () => out.replaceChildren(errBox({ title: "The upload was interrupted.", hint: "Try again." }));
  x.open("POST", "/api/import?name=" + encodeURIComponent(f.name)); x.setRequestHeader("x-saveit", "1"); x.send(f);
}

// ---------- one batch ----------
function resetChoice() { choice.off.clear(); choice.quality = {}; held.clear(); sig = ""; }
const all = () => batch.links.flatMap((l) => l.items);
const quality = (i) => i.quality && !choice.quality[i.id] && i.status !== "available" ? i.quality : choice.quality[i.id] || (i.kind === "video" && i.options.some((o) => o.q === choice.mode) ? choice.mode : i.options[0].q);
const open = (i) => ["available", "failed", "cancelled", "expired"].includes(i.status);
const picked = () => all().filter((i) => open(i) && !choice.off.has(i.id));

function optionText(o) {
  const size = o.height ? `${Math.min(o.width || o.height, o.height)}p` : "";
  const name = o.q === "best" ? "Best" : "MP4";
  const extra = [o.fps > 31 ? `${Math.round(o.fps)} fps` : "", o.audio === false ? "no sound" : "", o.size ? "about " + mb(o.size) : "", o.convert === "yes" ? "converts" : o.convert === "maybe" ? "converts if needed" : ""].filter(Boolean);
  return [`${name} ${size}`.trim(), ...extra].join(", ");
}
const STAGE = { downloading: "Downloading", merging: "Joining sound", refreshing: "Refreshing link", checking: "Checking", waiting: "Waiting to convert", converting: "Converting", retrying: "Retrying soon" };
const stateText = (i) => { const pct = i.total && i.done ? ` ${Math.min(99, Math.round((100 * i.done) / i.total))}%` : ""; return i.status === "queued" && !i.stage ? "Queued" : (STAGE[i.stage] || "Working") + (["downloading", "converting"].includes(i.stage) ? pct : ""); };
const HOW = { original: "original file", repackaged: "repackaged, same picture", converted: "converted to H.264" };
function factText(i) {
  const f = i.info; if (!f) return "";
  return [`${f.width}×${f.height}`, f.duration ? clock(f.duration) : "", mb(f.size), f.vcodec && !f.acodec ? "no sound" : "", f.how === "original" && f.vcodec && f.vcodec !== "h264" ? f.vcodec.toUpperCase() : "", HOW[f.how]].filter(Boolean).join(", ");
}

function frame(l, i) {
  const can = open(i), on = !choice.off.has(i.id), what = `${i.kind === "video" ? "Video" : "Photo"} ${i.index}`;
  const ring = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  ring.setAttribute("viewBox", "0 0 100 100"); ring.setAttribute("preserveAspectRatio", "none"); ring.setAttribute("class", "ring"); ring.setAttribute("aria-hidden", "true");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", "M4 46C2 14 8 4 48 3c42-1 49 8 49 47 0 40-6 47-50 47C8 97 2 88 5 38"); ring.append(path);
  const img = i.thumb && h("img", { src: `/api/items/${i.id}/thumb`, alt: "", loading: "lazy", decoding: "async", onerror: (e) => e.target.replaceWith(h("span", { className: "blank" }, "No preview")) });
  const pick = h("button", { className: "pick", type: "button", "data-k": "p" + i.id, "aria-pressed": can ? String(on) : null, "aria-label": what + (i.duration ? `, ${clock(i.duration)}` : ""), disabled: !can,
    onclick: () => { choice.off[choice.off.has(i.id) ? "delete" : "add"](i.id); pick.setAttribute("aria-pressed", String(!choice.off.has(i.id))); drawBar(); } },
  img || h("span", { className: "blank" }, i.kind === "video" ? "Video" : "Photo"), h("span", { className: "no" }, String(i.index)), i.duration && h("span", { className: "len" }, clock(i.duration)), can && ring);
  const box = h("div", { className: "frame" }, pick);
  if (can) {
    if (i.status !== "available") box.append(h("div", { className: "facts" }, i.status === "failed" ? h("span", {}, h("b", { className: "bad" }, i.error.title), " ", i.error.hint) : i.status === "expired" ? "Expired. Save again to get it back." : "Cancelled"));
    if (i.kind === "video") box.append(h("div", { className: "meta" }, h("select", { "data-k": "q" + i.id, "aria-label": `Quality for video ${i.index}`, onchange: (e) => { choice.quality[i.id] = e.target.value; drawBar(); } }, i.options.map((o) => h("option", { value: o.q, selected: o.q === quality(i) }, optionText(o))))));
    else box.append(h("div", { className: "facts" }, i.width ? `Original, ${i.width}×${i.height}` : "Original size"));
  } else if (i.status === "ready") {
    box.append(h("div", { className: "facts" }, factText(i)), h("div", { className: "meta" }, h("button", { className: "save", "data-k": "s" + i.id, "aria-label": `Save ${what.toLowerCase()} to this device`, onclick: (e) => saveOne([i], e.currentTarget) }, held.has(i.id) ? "Tap to finish" : "Save")));
  } else box.append(h("div", { className: "meta" }, h("div", { className: "state" }, h("progress", { max: 1, value: i.total ? i.done / i.total : null, "data-p": i.id, "aria-label": `${what} progress` }), h("span", { "data-t": i.id }, stateText(i))),
    h("button", { className: "quiet small", "aria-label": `Cancel ${what.toLowerCase()}`, "data-k": "c" + i.id, onclick: () => act(`/api/items/${i.id}/cancel`) }, "Cancel")));
  return box;
}

function strip(l) {
  const where = [NAMES[l.platform] || "Link", SHAPES[l.shape]].filter(Boolean).join(" ");
  if (["queued", "resolving"].includes(l.status)) return h("article", { className: "sheet", "aria-busy": "true" }, h("header", {}, h("h2", {}, where), h("span", { className: "soft small" }, "Looking")), h("div", { className: "loading", "aria-hidden": "true" }, h("i"), h("i")));
  if (l.status === "duplicate") return h("article", { className: "sheet" }, h("h2", {}, where), h("p", { className: "soft" }, "Already in this batch, so it's shown once."));
  if (l.status === "failed") {
    const c = l.error.code, app_ = /^https:/.test(l.url) && ["login_required", "private", "geo", "bot_check", "unavailable", "unsupported"].includes(c);
    return h("article", { className: "sheet" }, h("h2", {}, where), errBox(l.error),
      !["choose_item", "highlight", "needs_https", "bad_link", "drm"].includes(c) && h("button", { className: "quiet", "data-k": "r" + l.id, onclick: () => act(`/api/links/${l.id}/retry`) }, "Try this link again"), " ",
      app_ && h("a", { className: "quiet", href: l.url, target: "_blank", rel: "noopener noreferrer" }, "Open the original"));
  }
  const n = l.items.length;
  return h("article", { className: "sheet" }, h("header", {}, h("h2", {}, l.platform === "import" ? l.title : l.by || where), h("span", { className: "soft small" }, n > 1 ? `${where}, ${n} items` : l.by ? where : "")),
    l.items.some((i) => i.muted) && h("p", { className: "small" }, "This saves without sound. Instagram muted the music in the country our server is in."),
    h("div", { className: "frames" + (n === 1 ? " one" : "") }, l.items.map((i) => frame(l, i))));
}

function drawBar() {
  app.querySelector(".bar")?.remove();
  const its = all(), sel = picked(), ready = its.filter((i) => i.status === "ready"), busy = its.filter((i) => ACTIVE.includes(i.status));
  if (!its.length) return app.classList.remove("has-bar");
  const top = h("div", { className: "top" }), rows = [top];
  if (busy.length) {
    top.append(h("span", { "data-sum": "" }, sumText()), h("button", { className: "quiet small", onclick: async () => { for (const i of busy) await act(`/api/items/${i.id}/cancel`); } }, "Cancel all"));
    rows.push(h("p", { className: "soft small" }, "You can leave. This keeps going."));
  } else if (sel.length) {
    const vids = sel.filter((i) => i.kind === "video" && i.options.length > 1), size = sel.reduce((n, i) => n + (i.options.find((o) => o.q === quality(i))?.size || 0), 0);
    top.append(h("span", {}, `${sel.length} of ${its.length - ready.length} picked${size ? ", about " + mb(size) : ""}`), its.length > 1 && h("button", { className: "quiet small", onclick: () => { its.filter(open).forEach((i) => choice.off.add(i.id)); draw(true); } }, "Pick none"));
    if (vids.length) rows.push(h("fieldset", { className: "seg" }, h("legend", { className: "sr" }, "Video quality"), [["compat", "Compatible MP4"], ["best", "Best available"]].map(([v, t]) => h("label", {}, h("input", { type: "radio", name: "mode", value: v, checked: choice.mode === v, onchange: () => { choice.mode = v; localStorage.setItem("mode", v); choice.quality = {}; for (const i of vids) if (i.quality) choice.quality[i.id] = v; draw(true); } }), t))));
    const flat = vids.map((i) => [i.options.find((o) => o.q === "best"), i.options.find((o) => o.q === quality(i))]).find(([b, o]) => b && o && o.height && b.height > o.height && !o.q.includes(":"));
    if (flat) rows.push(h("p", { className: "soft small" }, `Best goes up to ${Math.min(flat[0].width || 1e9, flat[0].height)}p, but it may not play in Photos.`));
    rows.push(h("button", { className: "btn", "data-k": "go", onclick: start }, `Get ${count(sel.length, "item")}`));
  } else if (!ready.length) top.append(h("span", { className: "soft" }, "Nothing picked"), h("button", { className: "quiet small", onclick: () => { choice.off.clear(); draw(true); } }, "Pick all"));
  if (!busy.length && !sel.length && ready.length) {
    const size = ready.reduce((n, i) => n + i.info.size, 0), left = Math.max(1, Math.round((Math.min(...ready.map((i) => i.expires)) - Date.now() / 1000) / 60));
    top.append(h("span", {}, `${count(ready.length, "file")} ready, ${mb(size)}`), h("span", { className: "soft" }, `Deleted in ${left} min`));
    const sheet = IOS && size <= SHARE_MAX && navigator.canShare;
    rows.push(h("button", { className: "btn", "data-k": "all", onclick: (e) => (sheet || ready.length === 1 ? saveOne(ready, e.currentTarget) : download("zip")) }, ready.every((i) => held.has(i.id)) && sheet ? "Tap to finish" : sheet ? (ready.length > 1 ? "Save all to Photos" : "Save to Photos") : ready.length > 1 ? "Download all as ZIP" : "Download"));
    if (sheet) rows.push(h("div", { className: "after soft small" }, "Then pick Save Image or Video", h("button", { className: "quiet small", onclick: () => download(ready.length > 1 ? "zip" : ready[0].id) }, ready.length > 1 ? "Get ZIP" : "Use Files")));
  }
  app.append(h("div", { className: "bar" }, h("div", {}, rows)));
  app.classList.add("has-bar");
}
function sumText() { const w = all().filter((i) => i.quality && !["cancelled", "expired"].includes(i.status)), d = w.filter((i) => !ACTIVE.includes(i.status)).length; return `${d} of ${w.length} done`; }

function draw(force) {
  const now = JSON.stringify([batch.links.map((l) => [l.status, l.error, l.items.map((i) => [i.id, i.status, i.error, i.expires])])]);
  if (!force && now === sig && app.querySelector("[data-batch]")) { // only progress moved: leave focus, menus and images alone
    for (const i of all()) {
      const p = app.querySelector(`[data-p="${i.id}"]`), t = app.querySelector(`[data-t="${i.id}"]`);
      if (p) { if (i.total) p.value = i.done / i.total; else p.removeAttribute("value"); }
      if (t) t.textContent = stateText(i);
    }
    return;
  }
  sig = now;
  const focus = document.activeElement?.dataset?.k, y = scrollY;
  app.classList.remove("has-bar");
  app.replaceChildren(top_(h("button", { className: "quiet", onclick: async () => { if (!all().some((i) => i.status === "ready" || ACTIVE.includes(i.status)) || confirm("Delete these files now?")) { await api(`/api/batches/${batch.id}`, undefined, "DELETE").catch(() => {}); batch = null; go(""); } } }, "Delete")),
    h("main", { "data-batch": "" }, h("h1", { className: "sr" }, "Your links"), h("div", { id: "note" }), batch.links.map(strip)));
  drawBar();
  if (focus) app.querySelector(`[data-k="${focus}"]`)?.focus({ preventScroll: true });
  scrollTo(0, y);
  const its = all(), busy = its.some((i) => ACTIVE.includes(i.status)), bad = its.filter((i) => i.status === "failed").length;
  say(batch.links.some((l) => ["queued", "resolving"].includes(l.status)) ? "Looking for media" : busy ? sumText() : its.some((i) => i.status === "ready") ? `${count(its.filter((i) => i.status === "ready").length, "file")} ready${bad ? `, ${bad} failed` : ""}` : `${count(its.length, "item")} found`);
}
const note = (e) => app.querySelector("#note")?.replaceChildren(e ? errBox(e) : "");

async function act(path, body = null) {
  try { batch = await api(path, body || undefined, "POST"); note(); draw(); poll(true); } catch (e) { note(e); }
}
function start() {
  const items = Object.fromEntries(picked().map((i) => [i.id, quality(i)]));
  app.querySelector('[data-k="go"]').disabled = true;
  act(`/api/batches/${batch.id}/save`, { items }).then(() => { choice.quality = {}; const b = app.querySelector('[data-k="go"]'); if (b) b.disabled = false; });
}
function poll(soon) {
  clearTimeout(timer);
  if (!batch || document.hidden) return;
  if (!batch.links.some((l) => ["queued", "resolving"].includes(l.status) || l.items.some((i) => ACTIVE.includes(i.status)))) {
    const next = Math.min(...all().filter((i) => i.status === "ready").map((i) => i.expires * 1000 - Date.now()));
    if (Number.isFinite(next)) timer = setTimeout(refresh, Math.min(Math.max(next + 25000, 5000), 60000));
    return;
  }
  delay = soon ? 700 : Math.min(delay * 1.15, 3000);
  timer = setTimeout(refresh, delay);
}
async function refresh() {
  if (!batch) return;
  const id = batch.id;
  try {
    const b = await api(`/api/batches/${id}`);
    if (batch?.id !== id) return;
    const moved = JSON.stringify(b) !== JSON.stringify(batch);
    batch = b; note(); draw(); if (all().some((i) => i.status === "ready") && !moved) drawBar(); poll(moved);
  } catch (e) {
    if (e.code === "gone") { batch = null; return go(""); }
    if (e.code !== "signed_out") { note(e); timer = setTimeout(refresh, 4000); }
  }
}

// ---------- getting files onto the device ----------
async function download(what) {
  try {
    const links = await api(`/api/batches/${batch.id}/links`, undefined, "POST");
    if (!links[what]) return refresh();
    h("a", { href: links[what], download: "" }).click(); // the server streams it; nothing is held in memory here
    say("Download started");
  } catch (e) { note(e); }
}
async function saveOne(its, btn) {
  const size = its.reduce((n, i) => n + i.info.size, 0);
  if (!IOS || size > SHARE_MAX || !navigator.canShare) return download(its[0].id);
  try {
    if (!its.every((i) => held.has(i.id))) {
      btn.disabled = true; btn.textContent = "Fetching";
      const links = await api(`/api/batches/${batch.id}/links`, undefined, "POST");
      for (const i of its) if (!held.has(i.id)) {
        const r = await fetch(links[i.id]);
        if (!r.ok) throw await r.json();
        held.set(i.id, new File([await r.blob()], i.filename, { type: r.headers.get("content-type") }));
      }
      btn.disabled = false;
    }
    const files = its.map((i) => held.get(i.id));
    if (!navigator.canShare({ files })) return download(its.length > 1 ? "zip" : its[0].id);
    await navigator.share({ files });
    its.forEach((i) => held.delete(i.id));
    say("Handed to the share sheet"); // whether it reached Photos is something only the person can see
    draw(true);
  } catch (e) {
    btn.disabled = false;
    if (e?.name === "NotAllowedError" && btn.dataset.again) { its.forEach((i) => held.delete(i.id)); draw(true); download(its.length > 1 ? "zip" : its[0].id); } // this browser won't open the sheet: give the file instead
    else if (e?.name === "NotAllowedError") { btn.dataset.again = "1"; btn.textContent = "Tap to finish"; say("Ready. Tap again to open the share sheet."); } // iOS wants a fresh tap after a long fetch
    else if (e?.name === "AbortError") draw(true);
    else { draw(true); note(e?.title ? e : { title: "Couldn't fetch the file.", hint: "Try again, or save to Files." }); }
  }
}

// ---------- status and phone setup ----------
const CAP = { download_verified: "Working", requires_connection: "Needs a signed-in account", temporarily_degraded: "Failing now", untested: "Not tested", preview_only: "Preview only", unsupported: "Not supported" };
async function showStatus() {
  const body = h("div", {}, h("p", { className: "soft" }, "Loading"));
  page(top_(h("button", { className: "quiet", onclick: () => go("") }, "Back")), h("main", {}, h("h1", {}, "Status"), body));
  const fill = async () => {
    try {
      const d = user.admin ? await api("/api/health") : { capabilities: await api("/api/status") };
      const flag = (k, t, v) => h("li", {}, h("div", {}, h("label", { className: "toggle", htmlFor: k }, t), h("span", { className: "toggle" }, h("input", { type: "checkbox", id: k, checked: v, onchange: (e) => api("/api/health/flags", { [k]: e.target.checked }) }))));
      const kv = (a, b) => h("li", {}, h("div", {}, h("span", {}, a), h("span", { className: "end soft small" }, b)));
      body.replaceChildren(...[
        d.stale && errBox({ title: d.last_daily ? "The daily check is overdue." : "The daily check hasn't run yet.", hint: "Open the Daily workflow on GitHub and make sure it's enabled." }),
        h("section", {}, h("h2", {}, "What works"), h("ul", { className: "list" }, d.capabilities.map((c) => h("li", {}, h("div", {}, h("span", {}, c.name), h("span", { className: "end small" }, h("span", { className: c.status === "temporarily_degraded" ? "bad" : "" }, CAP[c.status] || c.status), h("br"), h("span", { className: "soft" }, c.last_ok ? "checked " + ago(c.last_ok) : c.detail || ""))))))),
        ...(user.admin ? [
          h("section", {}, h("h2", {}, "Checks"), h("ul", { className: "list" }, kv("Last check", d.last_run ? `${d.last_run.kind}, ${ago(d.last_run.finished)}` : "none yet"), kv("Next daily check", nextDaily()),
            kv("Last 24 hours", `${d.ok_24h} worked, ${d.failures_24h.reduce((n, f) => n + f.n, 0)} didn't`), ...d.failures_24h.slice(0, 6).map((f) => kv(f.route, `${f.code.replaceAll("_", " ")}, ${count(f.links, "link")}`)), ...Object.entries(d.versions).map(([k, v]) => kv(k, v))),
          h("button", { className: "btn", disabled: d.running, onclick: async (e) => { e.target.disabled = true; e.target.textContent = "Checking"; await api("/api/health/check", undefined, "POST").catch(() => {}); timer = setTimeout(fill, 5000); } }, d.running ? "Checking" : "Check everything now")),
          h("section", {}, h("h2", {}, "Controls"), d.budget > 0 && h("p", { className: "soft" }, `Free hosting used this month: about $${d.cost.toFixed(2)}. Saveit pauses at $${d.budget.toFixed(2)}, before Fly would charge.`), h("ul", { className: "list" }, flag("pause_jobs", "Pause new jobs", d.paused), flag("pause_convert", "Pause conversions", d.convert_paused)))] : []),
        setup(), h("section", {}, user.guest ? h("button", { className: "quiet", onclick: showLogin }, "Owner sign in") : h("button", { className: "quiet", onclick: async () => { await api("/api/logout", undefined, "POST").catch(() => {}); user = null; go(""); boot(); } }, "Sign out")),
      ].filter(Boolean));
      if (d.running) timer = setTimeout(fill, 5000);
    } catch (e) { if (e.code !== "signed_out") body.replaceChildren(errBox(e)); }
  };
  fill();
}
function nextDaily() { const d = new Date(); d.setUTCHours(19, 17, 0, 0); if (d < new Date()) d.setUTCDate(d.getUTCDate() + 1); return d.toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit", timeZone: "Asia/Kuala_Lumpur" }) + " Malaysia time"; }
function setup() {
  const url = `${location.origin}/#u=`;
  const iphone = [h("p", {}, "Add Saveit to your share sheet with the Shortcuts app:"), h("ol", {},
    h("li", {}, "In Shortcuts, make a new shortcut called Saveit. In its details, turn on Show in Share Sheet and accept URLs and Text."),
    h("li", {}, "Add Get URLs from Input."), h("li", {}, "Add Combine Text, with New Lines."), h("li", {}, "Add URL Encode."),
    h("li", {}, "Add Text. Type this, then insert the encoded text straight after it: ", h("code", {}, url)), h("li", {}, "Add Open URLs.")),
  h("p", { className: "soft small" }, "To save here: share a post, tap Saveit, then Show media. The shortcut opens your default browser. For an icon, tap your browser's Share button, then Add to Home Screen.")];
  const android = [h("p", {}, "In Chrome, open the menu and tap Install app or Add to Home screen, then Install. Saveit then appears when you share a link from another app."), h("p", { className: "soft small" }, "In Brave, do the same. If Saveit doesn't show up when you share, install it from Chrome, or copy the link and paste it here.")];
  return h("section", {}, h("h2", {}, IOS ? "Set up your iPhone" : "Set up your phone"), ...(IOS ? iphone : [h("p", {}, h("b", {}, "Android")), ...android, h("p", {}, h("b", {}, "iPhone")), ...iphone]));
}

// ---------- start ----------
async function route() {
  if (!user) return showLogin();
  const at = location.hash.slice(1);
  held.clear();
  if (at === "status") { batch = null; return showStatus(); }
  if (at.startsWith("b=")) {
    const id = at.slice(2);
    if (batch?.id !== id) { resetChoice(); batch = null; page(top_()); try { batch = await api("/api/batches/" + encodeURIComponent(id)); } catch (e) { return e.code === "signed_out" ? 0 : (app.append(errBox(e)), 0); } }
    sig = ""; draw(true); return poll(true);
  }
  batch = null; showHome();
}
function takeShared() { // a link handed over by the share sheet: read it, then wipe it from the address bar and history
  if (!location.hash.startsWith("#u=")) return;
  let t = location.hash.slice(3); try { t = decodeURIComponent(t); } catch { /* use it as it came */ }
  history.replaceState(null, "", "/"); sessionStorage.setItem("draft", t.slice(0, 20000)); key = crypto.randomUUID();
}
async function boot() {
  try { user = await api("/api/me"); route(); } catch (e) { if (e.code !== "signed_out") page(top_(), errBox(e), h("button", { className: "btn", onclick: boot }, "Try again")); }
}
addEventListener("popstate", route);
addEventListener("hashchange", () => { if (location.hash.startsWith("#u=")) { takeShared(); route(); } });
document.addEventListener("visibilitychange", () => { if (!document.hidden && batch) refresh(); });
addEventListener("online", () => batch && refresh());
takeShared();
boot();
navigator.serviceWorker?.register("/sw.js").catch(() => {});
