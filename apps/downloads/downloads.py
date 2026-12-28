#!/usr/bin/env python3
"""
Downloads: takes links, and shows what the browser on this Pi does with them.

  - the browser itself does the downloading, straight to the SSD. A small helper inside it asks here for new links
    and tells how far everything is, every 5 seconds
  - you get a message when a link is finished, when a page needs you, and when there isn't enough space
  - this program can't write to the SSD at all. It only looks how much space is left

The dashboard opens its page; nothing outside of this Pi can reach it.
"""
import json, os, re, secrets, threading, time, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

E = os.environ.get
HERE = os.path.dirname(os.path.abspath(__file__))
FILE = os.path.join(E("DATA", "/var/lib/app-downloads"), "data.json")
PORT = int(E("DOWNLOADS_PORT", "8083"))
SSD = E("DOWNLOADS_SSD", "/mnt/extra")
ANY_DISK = E("DOWNLOADS_ANY_DISK") == "1"             # only for tests
READY = E("DOWNLOADS_READY", "/etc/pi-downloads")     # written by Pi Downloads.command
SCREEN = "simon-pi.local:6080"
SPARE = 5 * 10 ** 9                                   # always stays free
now = time.time
lock = threading.RLock()
data = {"links": [], "commands": [], "jobs": [], "told": {}, "notes": []}
seen, saved, speeds, began = 0, "", {}, now()          # when the browser last said something; how fast each link is


class Problem(Exception):
    """Something he can read and fix."""


def load():
    try:
        with open(FILE, encoding="utf-8") as f:
            data.update(json.load(f))
    except (OSError, ValueError):
        pass


def save():
    global saved
    text = json.dumps(data, ensure_ascii=False)
    if text != saved:
        with open(FILE + ".new", "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(FILE + ".new", FILE)
        saved = text


def size(n):
    return "{:.1f} TB".format(n / 1e12) if n >= 1e12 else "{:.0f} GB".format(n / 1e9) if n >= 1e10 else "{:.1f} GB".format(n / 1e9) if n >= 1e9 else "{:.0f} MB".format(max(1, n / 1e6)) if n else "0 MB"


def disk():
    """Free and total space on the SSD, or nothing when it isn't there. Then it would be the memory card."""
    try:
        if not ANY_DISK and os.stat(SSD).st_dev == os.stat("/").st_dev:
            return None
        s = os.statvfs(SSD)
        return s.f_bavail * s.f_frsize, s.f_blocks * s.f_frsize
    except OSError:
        return None


def awake():
    return now() - seen < 60


def tell(text):
    data["notes"] = (data["notes"] + [{"id": secrets.token_hex(6), "text": text}])[-20:]


def name_of(j):
    return j.get("title") or urllib.parse.urlsplit(j.get("url", "")).hostname or "The download"


def missing(j):
    """What couldn't be downloaded, in short."""
    bad = j.get("bad") or []
    if not bad:
        return ""
    return "\n\nNot downloaded:\n" + "\n".join("- {}: {}.".format(b["name"], b["why"].rstrip(".")) for b in bad[:6]) + ("\n- and {} more".format(len(bad) - 6) if len(bad) > 6 else "")


def news(j):
    """One message for each thing that matters, and never the same one twice in a row."""
    s, title = j["state"], name_of(j)
    key = "room" if s == "getting" and j.get("room") else "ask" if s == "getting" and j.get("ask") else s
    if key == "getting" or data["told"].get(j["id"]) == key:
        if key == "getting" and data["told"].get(j["id"]) in ("needs", "room", "ask", "done", "problem"):
            data["told"][j["id"]] = key                # it goes on, so a new stop is news again
        return
    data["told"][j["id"]] = key
    where = "Downloads / " + j["folder"] if j.get("folder") else "Downloads"
    if key == "done":
        many = "{} files, ".format(j["done"]) if j["done"] > 1 else ""
        tell("{} is on the SSD. {}{}. You find it in Finder, in {}.{}{}".format(title, many, size(j["got"]), where, "\n\n" + j["why"] + "." if j.get("why") else "", missing(j)))
    elif key in ("needs", "ask"):
        tell("{} needs you. {}.\n\nOpen the Pi's browser at home: http://{}".format(title, j["why"].rstrip("."), SCREEN))
    elif key == "problem":
        tell("{} didn't work. {}.".format(title, j["why"].rstrip(".")))
    elif key == "room":
        d = disk()
        rest = max(0, j["total"] - j["got"])
        tell("{} waits, because the SSD is too full. It still needs {} and {} can be used. Make room in the Downloads folder, and it goes on by itself.".format(title, size(rest), size(max(0, d[0] - SPARE))) if d else
             "{} waits, because I can't see the SSD. Check that it's plugged into the Pi, then restart the Pi.".format(title))


def from_browser(q):
    """The helper in the browser: takes what it says, gives it new links and buttons that you pressed."""
    global seen
    jobs = [j for j in q.get("jobs") or [] if isinstance(j, dict) and j.get("id")][:200]
    t = now()
    for j in jobs:
        at, got, fast = speeds.get(j["id"], (t, j["got"], 0))
        if t - at >= 4:
            speed = max(0, j["got"] - got) / (t - at)
            speeds[j["id"]] = t, j["got"], speed if not fast or not speed else fast * .7 + speed * .3
        elif j["id"] not in speeds:
            speeds[j["id"]] = t, j["got"], 0
        news(j)
    have = {j["id"] for j in jobs}
    for i in [i for i in speeds if i not in have]:
        del speeds[i]
    data["told"] = {i: v for i, v in data["told"].items() if i in have}
    data["jobs"], seen = jobs, t
    data["links"] = [l for l in data["links"] if l["id"] not in have]
    data["commands"] = [c for c in data["commands"] if c["id"] not in (q.get("acks") or [])]
    save()
    d = disk()
    return {"free": d[0] if d else None, "links": data["links"], "commands": data["commands"]}


def add(text):
    found = re.findall(r"https?://[^\s<>\"']+", str(text or ""))
    if not found:
        raise Problem("Paste a link that starts with https://")
    new = []
    for url in found[:20]:
        url = url.rstrip(".,;)")
        host = urllib.parse.urlsplit(url).hostname
        if not host or len(url) > 3000:
            raise Problem("This doesn't look like a link")
        if any(l["url"] == url for l in data["links"]) or any(j["url"] == url and j["state"] not in ("done", "problem") for j in data["jobs"]):
            continue
        data["links"].append({"id": secrets.token_hex(6), "url": url, "born": now() * 1000})
        new.append(host)
    return "It's already in the list." if not new else ("Got it. " if len(new) == 1 else "Got {} links. ".format(len(new))) + (
        "The browser on your Pi isn't running, so it starts when that's back." if not awake() else "The SSD isn't there, so it waits." if not disk() else "I'll tell you when it's on the SSD.")


def act(action, v):
    v = v if isinstance(v, dict) else {}
    said = ""
    if action == "add":
        said = add(v.get("url"))
    elif action in ("stop", "go"):
        j = next((j for j in data["jobs"] if j["id"] == v.get("id")), None)
        if not j:
            raise Problem("This download isn't in the list any more")
        data["commands"].append({"id": secrets.token_hex(6), "job": j["id"], "what": action})
        data["told"].pop(j["id"], None) if action == "go" else None
        said = "Stopping it. What's already there stays." if action == "stop" else "Going on."
    elif action != "state":
        raise Problem("I don't know that button")
    save()
    return dict(state(), said=said)


def left(j):
    fast, rest = speeds.get(j["id"], (0, 0, 0))[2], j["total"] - j["got"]
    if j["unsure"] or fast < 20000 or rest <= 0:
        return ""
    m = rest / fast / 60
    return "less than a minute left" if m < 1 else "about {:.0f} min left".format(m) if m < 90 else "about {:.0f} hours left".format(m / 60)


def state():
    d, out = disk(), []
    for j in data["jobs"]:
        s = j["state"]
        fast = speeds.get(j["id"], (0, 0, 0))[2]
        out.append({"id": j["id"], "name": name_of(j), "state": "room" if s == "getting" and j["room"] else "needs" if s == "getting" and j.get("ask") else s, "why": j["why"], "percent": min(100, int(100 * j["got"] / j["total"])) if j["total"] and not j["unsure"] else None,
                    "got": size(j["got"]), "total": size(j["total"]) if j["total"] and not j["unsure"] else "", "count": j["count"], "done": j["done"], "speed": size(fast) + " a second" if fast > 20000 and s == "getting" else "", "left": left(j) if s == "getting" else "",
                    "lost": j["lost"], "now": [n["name"] for n in j["now"]], "bad": [{"name": b["name"], "why": b["why"]} for b in j["bad"]], "folder": j["folder"], "ended": j["ended"] / 1000, "born": j["born"], "need": size(max(0, j["total"] - j["got"]))})
    out += [{"id": l["id"], "name": urllib.parse.urlsplit(l["url"]).hostname, "state": "queued", "why": "", "born": l["born"], "waiting": True} for l in data["links"]]
    out.sort(key=lambda j: j["born"])
    busy = [j for j in out if j["state"] not in ("done", "problem")]
    over = sorted((j for j in out if j["state"] in ("done", "problem")), key=lambda j: -j["ended"])[:30]
    return {"busy": busy, "over": over, "free": size(max(0, d[0] - SPARE)) if d else "", "used": round(100 * (1 - d[0] / d[1])) if d else 0, "disk": bool(d), "ready": os.path.exists(READY), "awake": awake(), "just": now() - began < 60, "screen": SCREEN, "now": now()}


ACTIONS = """state, no value: all downloads with their progress, and the free space on the SSD
add, {"url": "https://..."}: downloads this link to the SSD, for Gofile, Google Drive, Dropbox and most other sites. Call it right away when he sends a link to files
stop, {"id": id from state}: stops one, what is there stays
go, {"id": id from state}: goes on with one, or tries it again"""


def summary():
    s = state()
    going = [j for j in s["busy"] if j["state"] in ("getting", "opening", "queued")]
    first = next((j for j in going if j.get("percent") is not None), None)
    line = "Set it up on your Mac" if not s["ready"] else "The SSD isn't there" if not s["disk"] else "The browser isn't running" if not s["awake"] and not s["just"] else \
        "One needs you" if any(j["state"] == "needs" for j in s["busy"]) else "The SSD is too full" if any(j["state"] == "room" for j in s["busy"]) else \
        (first["left"][0].upper() + first["left"][1:] if first and first["left"] else "Downloading") if going else "free on the SSD"
    return {"line": line, "big": "{}%".format(first["percent"]) if first else s["free"] if s["disk"] and not going else "", "ok": True, "inside": True, "piece": "folder", "notes": data["notes"][:5], "actions": ACTIONS}


class Page(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, body, code=200):
        body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json; charset=utf-8")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/":
            return self.reply({"ok": True})
        if self.path == "/api/summary":
            with lock:
                return self.reply(summary())
        self.reply({"error": "not found"}, 404)

    def do_POST(self):
        origin = self.headers.get("origin", "")
        helper = self.path == "/api/browser"           # only the helper in the browser, never a website that is open there
        if self.headers.get("x-home") != "1" or self.headers.get("host", "").split(":")[0] not in ("127.0.0.1", "localhost") or (not origin.startswith("chrome-extension://") if helper else origin):
            return self.reply({"error": "no"}, 403)
        try:
            q = json.loads(self.rfile.read(min(int(self.headers.get("content-length", 0)), 3_000_000)) or b"{}")
            with lock:
                if helper:
                    return self.reply(from_browser(q))
                if self.path == "/api/told":
                    data["notes"] = [n for n in data["notes"] if n["id"] not in (q.get("ids") or [])]
                    save()
                    return self.reply({"ok": True})
                if self.path != "/api/app":
                    return self.reply({"error": "not found"}, 404)
                if q.get("open"):
                    with open(os.path.join(HERE, "page.html"), encoding="utf-8") as f:
                        return self.reply({"html": f.read()})
                self.reply({"out": act(str(q.get("action", "")), q.get("value"))})
        except Problem as e:
            self.reply({"error": str(e) + "."})
        except Exception as e:
            print("Page:", type(e).__name__, e, flush=True)
            self.reply({"error": "Something went wrong. Try again."})


def main():
    os.umask(0o077)
    load()
    print("Downloads is running", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Page).serve_forever()


if __name__ == "__main__":
    main()
