/*
Works inside the browser on the Pi. Every 5 seconds it tells the Downloads app how things are and gets new links from it.
  - It opens each link the way you would, and starts the downloads. If a page needs you, it says so and waits.
  - A lost connection: it goes on from where it stopped, again and again.
  - Not enough space: it waits, and goes on when there is room.
  - A name that exists already gets a number. Nothing here deletes or overwrites a file.
*/
const APP = "http://127.0.0.1:8083/api/browser", SPARE = 5e9, AT_ONCE = 2, now = () => Date.now();
let S = null, free = null, line = Promise.resolve();
const inTurn = job => (line = line.then(job).catch(e => console.log("Problem:", e && e.message)));

async function load() {
  if (S) return;
  S = (await chrome.storage.local.get("S")).S || { jobs: [], acks: [] };
}
const save = () => chrome.storage.local.set({ S });

// ------------------------------------------------------------------ names
const clean = t => String(t || "").normalize("NFC").replace(/[\u0000-\u001f\u007f\u200b-\u200f\u202a-\u202e\u2066-\u2069]/g, "").replace(/[<>:"\\|?*\/~]/g, "-").replace(/^[.\s]+|[.\s]+$/g, "").slice(0, 110) || "File";
function fileName(t) {
  const m = /^(.*?)(\.\w{1,8})?$/s.exec(String(t || "").trim());
  return clean(m[1]) + (m[2] || "");
}
const words = t => String(t).replace(/&#(\d+);/g, (_, n) => String.fromCodePoint(+n)).replace(/&#x([\da-f]+);/gi, (_, n) => String.fromCodePoint(parseInt(n, 16)))
  .replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&nbsp;/g, " ").replace(/&amp;/g, "&");
const base = p => String(p || "").split("/").pop();

// ------------------------------------------------------------------ what kind of link is it?
function kindOf(link) {
  const u = new URL(link), h = u.hostname.replace(/^www\./, ""), id = u.searchParams.get("id"), key = u.searchParams.get("resourcekey") || "";
  if (h === "gofile.io") return { kind: "gofile" };
  if (h === "drive.google.com" || h === "drive.usercontent.google.com" || h === "docs.google.com") {
    let m = /\/folders\/([\w-]{10,})/.exec(u.pathname) || (/folderview|\/open/.test(u.pathname) && id && u.pathname !== "/open" ? [0, id] : null);
    if (m) return { kind: "folder", id: m[1], key };
    m = /\/file\/(?:u\/\d+\/)?d\/([\w-]{10,})/.exec(u.pathname) || (h !== "docs.google.com" && id ? [0, id] : null);
    if (m) return { kind: "drive", id: m[1], key };
  }
  if (h === "dropbox.com" || h.endsWith(".dropbox.com")) { u.searchParams.set("dl", "1"); u.searchParams.delete("raw"); return { kind: "link", go: u.href }; }
  return { kind: "link", go: link };
}
const driveUrl = (id, key) => "https://drive.usercontent.google.com/download?id=" + id + "&export=download&confirm=t" + (key ? "&resourcekey=" + encodeURIComponent(key) : "");

/* Looks at the start of an answer, with your sign-ins: is it a file, or a page? */
async function look(url) {
  const stop = new AbortController(), t = setTimeout(() => stop.abort(), 45000);
  try {
    const r = await fetch(url, { credentials: "include", signal: stop.signal, cache: "no-store" });
    const type = r.headers.get("content-type") || "", file = /attachment/i.test(r.headers.get("content-disposition") || "");
    if (r.ok && (file || !/text\/html|application\/xhtml/i.test(type))) return { file: true, size: +r.headers.get("content-length") || 0, url };
    return { file: false, status: r.status, html: /html/i.test(type) ? (await r.text()).slice(0, 400000) : "", url: r.url };
  } finally { clearTimeout(t); stop.abort(); }
}
/* Google Drive sometimes puts a page with one more button in between. */
async function lookDrive(id, key) {
  let a = await look(driveUrl(id, key));
  const form = !a.file && /<form[^>]+id="download-form"[^>]*action="([^"]+)"/.exec(a.html || "");
  if (form) {
    const u = new URL(words(form[1]), a.url);
    for (const m of a.html.matchAll(/<input[^>]+type="hidden"[^>]*>/g)) {
      const n = /name="([^"]+)"/.exec(m[0]), v = /value="([^"]*)"/.exec(m[0]);
      if (n && v) u.searchParams.set(words(n[1]), words(v[1]));
    }
    if (/(^|\.)google\.com$/.test(u.hostname)) a = await look(u.href);
  }
  a.final = /quota|too many users/i.test(a.html || "");
  if (!a.file) a.why = a.final ? "Google has paused this file because it was downloaded too often. Try again tomorrow" : "Google doesn't hand it out. Sign in to Google in the Pi's browser, or ask for a link that anyone can open";
  return a;
}
async function listFolder(id, key, path, out, seen) {
  if (seen.has(id) || seen.size > 400) return;
  seen.add(id);
  const r = await fetch("https://drive.google.com/embeddedfolderview?id=" + id + (key ? "&resourcekey=" + encodeURIComponent(key) : ""), { credentials: "include", cache: "no-store" });
  const html = await r.text(), title = words((/<title>([^<]*)<\/title>/.exec(html) || [])[1] || "");
  if (!r.ok || !/flip-/.test(html)) throw Error("closed");
  if (!out.title) out.title = title;
  for (const m of html.matchAll(/<a\s[^>]*href="([^"]+)"[^>]*>(?:(?!<\/a>)[\s\S])*?class="flip-entry-title"[^>]*>([^<]*)</g)) {
    const u = words(m[1]), name = words(m[2]), k = new URL(u).searchParams.get("resourcekey") || "";
    const sub = /\/folders\/([\w-]{10,})/.exec(u), file = /\/file\/d\/([\w-]{10,})/.exec(u);
    if (sub) await listFolder(sub[1], k, path.concat(name), out, seen);
    else if (file) out.files.push({ drive: file[1], key: k, name, path });
    else out.files.push({ name, path, state: "skip", why: "It's a Google document, not a file" });
  }
}

// ------------------------------------------------------------------ links
const newFile = f => Object.assign({ name: "", path: [], size: 0, got: 0, total: 0, state: "wait", tries: 0, next: 0, why: "", dl: null }, f);
function needs(j, why) { j.state = "needs"; j.why = why; j.at = now(); }

async function openTab(j, url) {
  if (j.tab) try { await chrome.tabs.update(j.tab, { url, active: true }); return; } catch (e) {}
  j.tab = (await chrome.tabs.create({ url, active: true })).id;
}
async function closeTab(j) {
  if (!j.tab) return;
  try { if ((await chrome.tabs.query({})).length > 1) await chrome.tabs.remove(j.tab); } catch (e) {}
  j.tab = null;
}

async function start(j) {
  j.state = "opening"; j.why = ""; j.at = now();
  const k = kindOf(j.url);
  j.kind = k.kind;
  try {
    if (k.kind === "gofile") { j.todo = []; j.pathNow = []; j.seen = []; await openTab(j, j.url); return; }
    if (k.kind === "folder") {
      const out = { title: "", files: [] };
      try { await listFolder(k.id, k.key, [], out, new Set()); } catch (e) { if (e.message !== "closed") throw e; }
      if (!out.files.length) { await openTab(j, j.url); return needs(j, "I can't see files in this Google Drive folder. Sign in to Google there, or ask for a link that anyone can open"); }
      j.title = out.title || "Google Drive"; add(j, out.files); return;
    }
    if (k.kind === "drive") {
      const a = await lookDrive(k.id, k.key);
      if (a.final && !a.file) { j.state = "problem"; j.why = a.why; j.ended = now(); return; }
      if (!a.file) { await openTab(j, j.url); return needs(j, a.why); }
      add(j, [{ drive: k.id, key: k.key, size: a.size }]); return;
    }
    const a = await look(k.go);
    if (a.file) { add(j, [{ url: k.go, size: a.size }]); return; }
    await openTab(j, j.url);                          // a page with a button: the download is noticed when you press it
    needs(j, "This page wants you to press its download button");
  } catch (e) {
    j.fails = (j.fails || 0) + 1;
    if (j.fails < 40) { j.state = "queued"; j.next = now() + Math.min(300, 10 * j.fails) * 1000; j.why = "No connection to this site yet, I keep trying"; }
    else { j.state = "problem"; j.why = "I couldn't reach this link"; j.ended = now(); }
  }
}
function add(j, files) {
  for (const f of files) j.files.push(newFile(f));
  const several = j.files.length > 1 || j.files.some(f => f.path.length);
  j.folder = several ? clean(j.title || "Download") : "";
  if (!j.title) j.title = files[0].name || "";
  if (j.files.length) { j.state = "getting"; j.why = ""; j.at = now(); }
}

async function gofile(answer, tab) {
  const j = S.jobs.find(x => x.tab === tab && x.kind === "gofile" && x.state !== "stopped");
  if (!j || !answer) return;
  const d = answer.data || {};
  if (answer.status && answer.status !== "ok") {
    if (/notfound/i.test(answer.status)) { j.state = "problem"; j.why = "Gofile says that this doesn't exist any more"; j.ended = now(); return closeTab(j); }
    if (/password/i.test(answer.status)) return needs(j, "It has a password. Type it on the page and I'll take it from there");
    return needs(j, "Gofile doesn't show the files right now (" + String(answer.status).slice(0, 40) + "). Look at the page, or try again later");
  }
  if (d.password && d.passwordStatus && d.passwordStatus !== "passwordOk" || d.canAccess === false && !d.children) return needs(j, d.password ? "It has a password. Type it on the page and I'll take it from there" : "Gofile says that this link is private or has expired");
  const all = d.type === "file" ? [d] : Object.values(d.children || {}), fresh = all.filter(c => c && c.id && !j.seen.includes(c.id));
  if (!j.title) j.title = d.name && d.name !== d.code && !/^[\da-f-]{30,}$/.test(d.name) && d.name !== "root" ? d.name : "Gofile " + (/\/d\/([\w-]+)/.exec(j.url) || [0, ""])[1];
  const files = [];
  for (const c of fresh) {
    j.seen.push(c.id);
    if (c.type === "folder") { j.todo.push({ code: c.code || c.id, path: j.pathNow.concat(c.name || "Folder") }); continue; }
    const why = c.isFrozen ? "Gofile put it into its archive, only paying members get it" : c.overloaded || c.link === "overloaded" ? "Gofile has paused free downloads of it for now" : c.canAccess === false ? "It's private or has expired" : /^https:\/\/[\w.-]+\.gofile\.io\//.test(c.link || "") ? "" : "Gofile gives no download for it";
    files.push({ url: c.link, name: c.name || "File", size: +c.size || 0, path: j.pathNow, state: why ? "bad" : "wait", why });
  }
  const m = answer.metadata || d.metadata || {};
  j.more = m.hasNextPage === true || +m.page < +m.totalPages;
  if (files.length) add(j, files);
  const next = !j.more && j.todo.shift();
  if (next) { j.pathNow = next.path; j.at = now(); return openTab(j, "https://gofile.io/d/" + encodeURIComponent(next.code)); }
  if (!j.files.length) needs(j, "I see no files on this page");
}

// ------------------------------------------------------------------ downloads
const NET = /^(NETWORK_|SERVER_FAILED|SERVER_UNREACHABLE|SERVER_CONTENT_LENGTH_MISMATCH|CRASH|USER_SHUTDOWN|FILE_TRANSIENT_ERROR)/;

/* The browser asks for the name again when it goes on after a lost connection. Without this, the file would leave its folder. */
const names = new Map();
chrome.downloads.onDeterminingFilename.addListener((d, suggest) => {
  load().then(() => {
    const f = S.jobs.flatMap(j => j.files).find(x => x.dl === d.id), to = f ? f.to : names.get(d.url);
    to ? suggest({ filename: to, conflictAction: "uniquify" }) : suggest();
  }, () => suggest());
  return true;
});

async function begin(j, f) {
  let url = f.url;
  if (f.drive) {
    const a = await lookDrive(f.drive, f.key);
    if (!a.file) { f.state = "bad"; f.why = a.why; return; }
    url = a.url; f.size = f.size || a.size;
  } else if (j.kind === "gofile") {
    const a = await look(url);
    if (!a.file) {
      if (a.status >= 500 || a.status === 429) throw Error("busy");
      f.state = "bad"; f.why = "Gofile refused this file. Try again later"; return;
    }
  }
  const o = { url, conflictAction: "uniquify", saveAs: false };
  if (f.name) names.set(url, o.filename = f.to = [j.folder, ...f.path.map(clean), fileName(f.name)].filter(Boolean).join("/"));
  f.dl = await chrome.downloads.download(o);
  f.state = "going"; f.held = false;
}
function later(f) { f.tries++; f.next = now() + Math.min(300, 5 * 2 ** Math.min(f.tries, 6)) * 1000; }

/* First asks if the site still hands the file out. When a site says no in the middle, the browser would throw away what is there already. */
async function open(j, f) {
  if (f.drive) return (await lookDrive(f.drive, f.key)).file;
  if (!f.url) return true;
  const a = await look(f.url);
  if (!a.file && j.kind === "gofile" && a.status !== 429) await openTab(j, j.url);     // its page signs in again, and the next try works
  return a.file;
}

async function step(j, f, d) {
  if (!d) { f.state = "bad"; f.why = "It was removed from the browser's list"; return; }
  if (d.bytesReceived > f.got) f.tries = Math.min(f.tries, 1);
  f.got = d.bytesReceived; f.total = d.totalBytes > 0 ? d.totalBytes : f.size || 0;
  if (d.filename) f.name = base(d.filename);
  if (!j.title) j.title = f.name;
  f.ask = d.state !== "complete" && !["safe", "accepted"].includes(d.danger) && !/^(deepScanned|allowlisted|asyncScanning)/.test(d.danger);
  f.held = f.held && d.paused;
  f.lost = false;
  if (d.state === "complete") {
    f.got = f.total = d.fileSize > 0 ? d.fileSize : d.bytesReceived;
    if (f.size && f.got !== f.size) { f.state = "bad"; f.why = "It arrived with a different size than the site said. The file is still there, but check it"; }
    else f.state = "done";
    return;
  }
  if (d.state !== "interrupted" || d.paused) return;
  if (d.error === "USER_CANCELED") { f.state = "bad"; f.why = "Cancelled in the browser"; return; }
  if (d.error === "FILE_NO_SPACE") { f.held = true; f.full = true; return; }
  f.lost = true;
  if (now() < f.next) return;
  if (d.canResume && (NET.test(d.error) || f.tries < 6)) {
    later(f);
    try { if (await open(j, f)) await chrome.downloads.resume(d.id); } catch (e) {}
  } else if (f.tries < 8 && (f.url || f.drive)) { later(f); f.state = "wait"; f.dl = null; f.got = 0; f.again = true; }   // this site can't go on in the middle, so it starts again
  else { f.state = "bad"; f.why = "The site stopped it" + (d.error ? " (" + d.error.toLowerCase().replace(/_/g, " ") + ")" : "") + ". Open the link again"; }
}

async function downloads() {
  const list = {};
  for (const d of await chrome.downloads.search({ limit: 0 })) list[d.id] = d;
  let going = 0, room = free === null ? -1 : free - SPARE;
  for (const j of S.jobs) for (const f of j.files) if (f.state === "going") {
    const d = list[f.dl];
    await step(j, f, d);
    if (f.state !== "going") continue;
    if (j.state === "stopped") { if (d.state === "in_progress" && !d.paused) await chrome.downloads.pause(d.id).catch(() => {}); f.held = false; continue; }
    const rest = Math.max(0, (f.total || 0) - f.got), fits = room > 0 && rest <= room;
    if (fits) {
      room -= rest;
      if (f.held || j.wake) { const full = f.full; f.held = f.full = false; if (d.paused || full) await chrome.downloads.resume(d.id).catch(() => {}); }
      if (!d.paused || j.wake) going++;
    } else if (!f.held && !d.paused) {
      f.held = true;
      if (d.state === "in_progress") await chrome.downloads.pause(d.id).catch(() => {});
    }
  }
  for (const j of S.jobs) {
    j.wake = false; j.room = false;
    if (j.state === "getting") for (const f of j.files) {
      if (f.state === "going" && f.held) j.room = true;
      if (f.state !== "wait" || going >= AT_ONCE || now() < f.next) continue;
      if (room <= 0 || f.size > room) { j.room = true; break; }
      try { await begin(j, f); if (f.state === "going") { going++; room -= f.size; } } catch (e) { later(f); f.lost = true; if (f.tries > 40) { f.state = "bad"; f.why = "The connection never came back"; } }
    }
  }
}

function settle() {
  for (const j of S.jobs) {
    if (j.state === "opening" && now() - j.at > 60000) needs(j, "The page is open, but no download started. Press its download button there");
    if (j.state !== "getting") continue;
    const open = j.files.filter(f => f.state === "wait" || f.state === "going"), ask = open.find(f => f.ask);
    j.why = ask ? "The browser wants your yes to keep " + ask.name + ". Click Keep there" : "";
    j.ask = !!ask;
    if (open.length) continue;
    if (j.kind === "gofile" && j.todo && j.todo.length && now() - j.at < 60000) continue;
    if (j.more) { needs(j, "This folder has more pages. Open the next page there and I'll get those files too"); j.more = false; continue; }
    const good = j.files.some(f => f.state === "done");
    j.state = good ? "done" : "problem"; j.ended = now();
    if (!good) j.why = (j.files.find(f => f.why) || {}).why || "Nothing could be downloaded";
    else if (j.todo && j.todo.length) j.why = "Some folders inside it could not be opened";
    closeTab(j);
  }
}

// ------------------------------------------------------------------ the Downloads app
async function report() {
  const short = f => ({ name: f.name, got: f.got, total: f.total || f.size, state: f.state, why: f.why, lost: !!f.lost });
  const jobs = S.jobs.map(j => ({ id: j.id, url: j.url, state: j.state, why: j.why, title: j.title, folder: j.folder || "", room: !!j.room, ask: !!j.ask, born: j.born, ended: j.ended || 0,
    count: j.files.length, done: j.files.filter(f => f.state === "done").length, got: j.files.reduce((n, f) => n + (f.state === "skip" ? 0 : f.got), 0), total: j.files.reduce((n, f) => n + (f.state === "skip" || f.state === "bad" ? 0 : f.total || f.size || 0), 0),
    unsure: j.files.some(f => ["wait", "going"].includes(f.state) && !f.total && !f.size), lost: j.files.some(f => f.lost), now: j.files.filter(f => f.state === "going").slice(0, 4).map(short), bad: j.files.filter(f => ["bad", "skip"].includes(f.state)).slice(0, 20).map(short) }));
  let r;
  try { r = await (await fetch(APP, { method: "POST", headers: { "content-type": "application/json", "x-home": "1" }, body: JSON.stringify({ jobs, acks: S.acks }) })).json(); } catch (e) { return; }
  free = typeof r.free === "number" ? r.free : null;
  S.acks = [];
  for (const l of r.links || []) if (!S.jobs.some(j => j.id === l.id)) S.jobs.push({ id: l.id, url: l.url, state: "queued", why: "", title: "", files: [], born: now() });
  for (const c of r.commands || []) {
    S.acks.push(c.id);
    const j = S.jobs.find(x => x.id === c.job);
    if (!j) continue;
    if (c.what === "stop" && ["queued", "opening", "getting", "needs"].includes(j.state)) { j.before = j.state; j.state = "stopped"; j.why = ""; }
    if (c.what === "go") {
      j.fails = 0; j.next = 0;
      if (j.state === "stopped" && j.files.length) { j.state = "getting"; j.wake = true; j.at = now(); }
      else if (j.files.some(f => f.state === "done" || f.state === "going")) {     // only what is missing
        for (const f of j.files) if (f.state === "bad" && (f.url || f.drive)) Object.assign(f, { state: "wait", dl: null, got: 0, tries: 0, next: 0, why: "" });
        j.state = "getting"; j.ended = 0; j.at = now();
      } else if (j.state !== "getting" && j.state !== "opening") { j.files = []; j.state = "queued"; j.title = ""; j.ended = 0; }
    }
  }
  const over = S.jobs.filter(j => ["done", "problem"].includes(j.state)).sort((a, b) => b.ended - a.ended).slice(40);
  if (over.length) S.jobs = S.jobs.filter(j => !over.includes(j));
}

let waiting = false;
const tick = () => { if (waiting) return; waiting = true; return inTurn(async () => {
  waiting = false;
  await load();
  await report();
  await downloads();
  if (!S.jobs.some(j => j.state === "opening")) {
    const j = S.jobs.find(x => x.state === "queued" && (x.next || 0) <= now());
    if (j) await start(j);
  }
  settle();
  await save();
}); };

chrome.downloads.onCreated.addListener(d => inTurn(async () => {
  if (d.byExtensionId === chrome.runtime.id || d.state !== "in_progress" || now() - Date.parse(d.startTime) > 60000) return;
  await load();
  if (S.jobs.some(j => j.files.some(f => f.dl === d.id))) return;
  // You pressed a button on a page. It belongs to the link that is open in front, or it stands for itself.
  const [front] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  let j = S.jobs.find(x => x.state === "opening" && x.tab) || S.jobs.find(x => x.state === "needs" && front && x.tab === front.id);
  if (!j) { j = { id: "own" + d.id + "-" + now(), url: d.url.startsWith("http") ? d.url : "", kind: "own", title: "", files: [], born: now() }; S.jobs.push(j); }
  j.files.push(newFile({ dl: d.id, state: "going" }));
  j.state = "getting"; j.why = ""; j.at = now();
  await save();
}));
chrome.runtime.onMessage.addListener((m, from) => { if (m && m.gofile && from.tab) inTurn(async () => { await load(); await gofile(m.gofile, from.tab.id); await save(); }); });

chrome.alarms.create("tick", { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener(tick);
chrome.runtime.onStartup.addListener(tick);
chrome.runtime.onInstalled.addListener(tick);
setInterval(tick, 5000);
tick();
