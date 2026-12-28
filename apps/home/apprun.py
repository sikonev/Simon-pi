#!/usr/bin/env python3
"""
Runs one app that was made in the chat: python3 apprun.py <folder with app.py and page.html>
It gives the app a small toolbox called kit, and answers the main dashboard through a socket file. No open ports.
"""
import json, os, socketserver, sys, threading, time, traceback, types, urllib.request

FOLDER, DATA, SOCKET = os.path.realpath(sys.argv[1]), os.environ["DATA"], os.environ["SOCKET"]
os.umask(0o077)
lock, notes, jobs = threading.RLock(), [], []
kit = types.ModuleType("kit")
FILE = os.path.join(DATA, "data.json")
VERSION = os.path.basename(FOLDER)


def kept():
    try:
        with open(os.path.join(DATA, "version")) as f:
            return f.read().strip()
    except OSError:
        return ""


# A new version is on trial: it reads the data, but it can't save until the dashboard has tried it.
trial = kept() != VERSION


class Data(dict):
    """What the app remembers. Saved after every call, safely."""
    last = None

    def save(self):
        with lock:
            text = json.dumps(self, ensure_ascii=False)
            if text == self.last or trial:
                return
            if len(text) > 8_000_000:
                raise ValueError("the app keeps too much data")
            with open(FILE + ".new", "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.replace(FILE + ".new", FILE)
            self.last = text


data = Data()
if os.path.exists(FILE):
    with open(FILE, encoding="utf-8") as f:
        data.last = f.read()
    data.update(json.loads(data.last))


def get(url, headers=None, limit=4_000_000):
    if not str(url).startswith("https://"):
        raise ValueError("only https addresses")
    with urllib.request.urlopen(urllib.request.Request(url, headers=dict({"user-agent": "simon-pi"}, **(headers or {}))), timeout=20) as r:
        out = r.read(limit + 1)
    if len(out) > limit:
        raise ValueError("the answer is too big")
    return out.decode("utf-8", "replace")


def notify(text):
    with lock:
        if len(notes) < 5:
            notes.append(str(text)[:600])


def every(minutes, job):
    jobs.append([max(1, float(minutes)) * 60, job, 0])


kit.data, kit.notify, kit.every, kit.get_text = data, notify, every, get
kit.get_json = lambda url, headers=None: json.loads(get(url, headers))
sys.modules["kit"] = kit
app = types.ModuleType("app")
with open(os.path.join(FOLDER, "app.py"), encoding="utf-8") as f:
    exec(compile(f.read(), "app.py", "exec"), app.__dict__)


def why():
    """The last line that broke, in words that help to repair it."""
    kind, e, tb = sys.exc_info()
    lines = [x for x in traceback.extract_tb(tb) if x.filename == "app.py"]
    return "{}: {}{}".format(kind.__name__, e, " (app.py line {}, in {})".format(lines[-1].lineno, lines[-1].name) if lines else "")[:600]


def answer(q):
    global trial
    path = q.get("path")
    if path == "page":
        with open(os.path.join(FOLDER, "page.html"), encoding="utf-8") as f:
            return {"html": f.read()}
    if path == "summary":
        with lock:
            s = app.summary()
            data.save()
            out = {"line": str(s.get("line", ""))[:80], "big": str(s.get("big", ""))[:12], "notes": [], "trial": trial, "version": VERSION}
            if q.get("take") and not trial:           # only the regular round takes the messages, a test doesn't
                out["notes"] = notes[:]
                notes.clear()
        return out
    if path == "call":
        with lock:
            out = app.handle(str(q.get("action", "")), q.get("value"))
            data.save()
        return {"out": out}
    if path == "keep":
        with lock:
            trial = False
            data.save()
            with open(os.path.join(DATA, "version"), "w") as f:
                f.write(VERSION)
        return {"ok": True}
    return {"error": "not found"}


class Ask(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            out = answer(json.loads(self.rfile.readline(2_000_000)))
            text = json.dumps(out, ensure_ascii=False)
        except Exception:
            text = json.dumps({"error": why()})
            print(text, flush=True)
        try:
            self.wfile.write(text.encode() + b"\n")
        except OSError:
            pass


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def clock():
    while True:
        for j in jobs:
            if time.time() - j[2] >= j[0]:
                j[2] = time.time()
                try:
                    with lock:
                        j[1]()
                        data.save()
                except Exception:
                    print("every:", why(), flush=True)
        time.sleep(5)


if os.path.exists(SOCKET):
    os.unlink(SOCKET)
server = Server(SOCKET, Ask)
os.chmod(SOCKET, 0o666)
threading.Thread(target=clock, daemon=True).start()
print("Running", flush=True)
server.serve_forever()
