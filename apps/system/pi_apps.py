#!/usr/bin/env python3
"""Keeps the apps on this Pi up to date from one list on GitHub.

- It only looks. It installs something after you say yes in Telegram or on the main dashboard.
- Every file must match the fingerprint in the list, or nothing is installed.
- Each app runs as its own user without admin rights. An update can't change that.
- If a new version doesn't start, the old one comes back.
- It can renew itself the same way ("system" in the list), also only after your yes.
"""
import hashlib, json, os, re, shutil, subprocess, sys, time, urllib.request

E = os.environ.get
MY_VERSION = "2.0"
LIST = E("PIAPPS_LIST", "https://raw.githubusercontent.com/sikonev/Simon-pi/main")
SPARE = E("PIAPPS_SPARE", "https://api.github.com/repos/sikonev/Simon-pi/contents")    # a second way to the same files
ME = os.path.abspath(__file__)
BEAT = E("PIAPPS_BEAT", "/run/pi-apps.beat")                # touched every few seconds, so the dashboard sees that I'm alive
ROOT = E("PIAPPS_ROOT", "/opt/apps")
STATE = E("PIAPPS_STATE", "/var/lib/pi-apps/state.json")
WISH = E("PIAPPS_WISH", "/var/lib/pi-home/wish.json")      # written by the dashboard after your yes
UNITS = E("PIAPPS_UNITS", "/etc/systemd/system")
WAIT = float(E("PIAPPS_WAIT", "60"))
EVERY = float(E("PIAPPS_EVERY", "600"))
NAME, FILE, PACKAGE, VERSION = (re.compile(p) for p in (r"[a-z][a-z0-9-]{1,30}", r"\w[\w.-]{0,60}", r"[a-z0-9][a-z0-9+.-]{1,60}", r"\d+(\.\d+){0,2}"))
SERVICE = {"footage": "footage-bot", "home": "pi-home"}
UNIT = """[Unit]
Description={title}
After=network-online.target
Wants=network-online.target
[Service]
DynamicUser=yes
StateDirectory=app-{name}
Environment=HOME=/var/lib/app-{name} DATA=/var/lib/app-{name} PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 {root}/{name}/current/{main}
Restart=always
RestartSec=5
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
InaccessiblePaths=-/etc/footage -/var/lib/footage -/var/lib/pi-home -/mnt/footage
[Install]
WantedBy=multi-user.target
"""


# An app that you made in the chat. It gets internet and its own folder. It can't see your home network, the NAS or the other apps.
MADE = E("PIAPPS_MADE", "/var/lib/pi-home/made")
MADE_UNIT = """[Unit]
Description={title} (made in the chat)
After=network-online.target
[Service]
DynamicUser=yes
StateDirectory=app-{name}
RuntimeDirectory=app-{name}
RuntimeDirectoryMode=0755
Environment=HOME=/var/lib/app-{name} DATA=/var/lib/app-{name} SOCKET=/run/app-{name}/s PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 -I {root}/home/current/apprun.py {root}/{name}/current
Restart=always
RestartSec=5
CPUQuota=100%
LimitAS=800M
TasksMax=40
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
PrivateDevices=true
ProtectProc=invisible
ProtectKernelTunables=true
ProtectControlGroups=true
RestrictSUIDSGID=true
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
IPAddressDeny=localhost link-local multicast 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 100.64.0.0/10 fc00::/7
IPAddressAllow={dns}
InaccessiblePaths=-/etc/footage -/var/lib/footage -/var/lib/pi-home -/var/lib/pi-apps -/mnt/footage
[Install]
WantedBy=multi-user.target
"""


def fetch(url, limit, raw=False):
    headers = {"user-agent": "simon-pi", "cache-control": "no-cache"}
    if raw:
        headers["accept"] = "application/vnd.github.raw+json"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError("a file is too big")
    return data


def get(path, limit=5_000_000):
    """Three ways to the same file. The reasons are kept, so a problem can be seen and not only guessed."""
    why = []
    for name, way in (("direct", lambda: fetch(LIST + "/" + path, limit)), ("spare", lambda: fetch(SPARE + "/" + path, limit, True)),
                      ("curl", lambda: subprocess.run(["curl", "-fsS", "--max-time", "60", "--max-filesize", str(limit), LIST + "/" + path], capture_output=True, check=True, timeout=70).stdout)):
        try:
            return way()
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            why.append("{}: {} {}".format(name, type(e).__name__, str(getattr(e, "stderr", b"") or e)[:90]))
    raise OSError("; ".join(why))


def number(version):
    return tuple(int(x) for x in version.split("."))


def read_list():
    """Only entries that look right. A strange one is left out, the others still work."""
    apps = {}
    for name, a in json.loads(get("pi.json")).items():
        ok = (NAME.fullmatch(name) and isinstance(a, dict) and VERSION.fullmatch(str(a.get("version"))) and isinstance(a.get("files"), dict)
              and 0 < len(a["files"]) <= 40 and all(FILE.fullmatch(f) and re.fullmatch(r"[0-9a-f]{64}", str(h)) for f, h in a["files"].items())
              and a.get("main") in a["files"] and all(PACKAGE.fullmatch(str(p)) for p in a.get("packages", [])))
        if ok and not name.startswith("made-"):
            apps[name] = {"title": " ".join(str(a.get("title", name)).split())[:40], "about": str(a.get("about", ""))[:300], "news": str(a.get("news", ""))[:500],
                          "version": a["version"], "main": a["main"], "files": a["files"], "packages": a.get("packages", []), "check": a.get("check"),
                          "port": a.get("port") if isinstance(a.get("port"), int) else None}
    return apps


def installed(name):
    if name == "system":
        return MY_VERSION
    try:
        v = os.path.basename(os.readlink(os.path.join(ROOT, name, "current")))
        return v if VERSION.fullmatch(v) else None
    except OSError:
        return None


def systemctl(*args):
    return subprocess.run(["systemctl", *args], capture_output=True, text=True).returncode == 0


def point(name, version):
    link = os.path.join(ROOT, name, "current")
    if os.path.lexists(link + ".new"):
        os.unlink(link + ".new")
    os.symlink(version, link + ".new")
    os.replace(link + ".new", link)


def runs(name, check, need=8):
    """Did it start, and does it stay up?"""
    service, end, good = SERVICE.get(name, "app-" + name), time.time() + WAIT, 0
    while time.time() < end:
        time.sleep(1)
        ok = systemctl("is-active", "--quiet", service)
        if ok and isinstance(check, int):
            try:
                with urllib.request.urlopen("http://127.0.0.1:{}/".format(check), timeout=5) as r:
                    ok = r.status == 200
            except OSError:
                ok = False
        good = good + 1 if ok else 0
        if good >= need:                                 # longer than one restart, so a crash loop doesn't pass
            return True
    return False


def install(name, app):
    if name == "system":
        return renew(app)
    before, version = installed(name), app["version"]
    service = SERVICE.get(name, "app-" + name)
    files = {}
    for f, want in app["files"].items():
        files[f] = get("apps/{}/{}".format(name, f))
        if hashlib.sha256(files[f]).hexdigest() != want:
            raise ValueError("a file didn't match the list, so nothing was installed. Try again in 10 minutes")
        if f.endswith(".py"):
            compile(files[f], f, "exec")
    if app["packages"]:
        env = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
        if subprocess.run(["apt-get", "install", "-y", "-qq", "--no-remove", *app["packages"]], env=env, capture_output=True).returncode:
            raise ValueError("a needed program could not be installed")
    folder = os.path.join(ROOT, name, version)
    os.makedirs(folder, exist_ok=True)
    for f, data in files.items():
        with open(os.path.join(folder, f), "wb") as out:
            out.write(data)
        os.chmod(os.path.join(folder, f), 0o644)
    os.chmod(folder, 0o755)
    if name not in SERVICE:
        with open(os.path.join(UNITS, service + ".service"), "w") as out:
            out.write(UNIT.format(name=name, title=re.sub(r"[^\w ,.-]", "", app["title"]), main=app["main"], root=ROOT))
        systemctl("daemon-reload")
        systemctl("enable", "-q", service)
    point(name, version)
    systemctl("restart", service)
    if runs(name, app["check"]):
        return
    if before and before != version:
        point(name, before)
        systemctl("restart", service)
        raise ValueError("the new version didn't start, so I went back to the old one")
    systemctl("disable", "--now", service)
    os.unlink(os.path.join(ROOT, name, "current"))
    raise ValueError("it didn't start, so I turned it off again")


def made_unit(name):
    """The router is allowed for one thing: looking up addresses on the internet."""
    try:
        with open("/etc/resolv.conf") as f:
            dns = re.findall(r"^nameserver\s+([0-9a-fA-F.:]+)", f.read(), re.M)
    except OSError:
        dns = []
    text = MADE_UNIT.format(name=name, title=name[5:].replace("-", " "), root=ROOT, dns=" ".join(dns) or "127.0.0.53")
    path = os.path.join(UNITS, "app-" + name + ".service")
    try:
        with open(path) as f:
            if f.read() == text:
                return False
    except OSError:
        pass
    with open(path, "w") as f:
        f.write(text)
    return True


def made_names():
    return sorted(n for n in (os.listdir(ROOT) if os.path.isdir(ROOT) else []) if n.startswith("made-") and NAME.fullmatch(n) and installed(n))


def made(wish):
    """made-coffee, version 3: take it from the dashboard's folder. Version "off" stops it. Nothing is deleted."""
    name, version = wish["app"], wish["version"]
    service = "app-" + name
    if not NAME.fullmatch(name) or not re.fullmatch(r"\d{1,4}|off", version):
        raise ValueError("that isn't an app")
    if version == "off":
        systemctl("disable", "--now", service)
        return
    files, before = {}, installed(name)
    for f in ("app.py", "page.html"):
        with open(os.open(os.path.join(MADE, name[5:], version, f), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as src:
            files[f] = src.read(400_001)
        if len(files[f]) > 400_000:
            raise ValueError("the app is too big")
    compile(files["app.py"], "app.py", "exec")
    folder = os.path.join(ROOT, name, version)
    os.makedirs(folder, exist_ok=True)
    for f, data in files.items():
        with open(os.path.join(folder, f), "wb") as out:
            out.write(data)
        os.chmod(os.path.join(folder, f), 0o644)
    for d in (os.path.dirname(folder), folder):
        os.chmod(d, 0o755)
    if made_unit(name):
        systemctl("daemon-reload")
    systemctl("enable", "-q", service)
    point(name, version)
    systemctl("restart", service)
    if not runs(name, None, 3):
        if before and before != version:
            point(name, before)
            systemctl("restart", service)
        else:
            systemctl("disable", "--now", service)
        raise ValueError("it didn't start")


def renew(app):
    """My own new version. run.sh brings the old one back if the new one doesn't get going."""
    data = get("apps/system/pi_apps.py")
    if list(app["files"]) != ["pi_apps.py"] or hashlib.sha256(data).hexdigest() != app["files"]["pi_apps.py"]:
        raise ValueError("a file didn't match the list, so nothing was installed. Try again in 10 minutes")
    compile(data, "pi_apps.py", "exec")
    shutil.copy2(ME, ME + ".old")
    with open(ME + ".new", "wb") as f:
        f.write(data)
    with open(ME + ".try", "w") as f:
        f.write("0")
    os.replace(ME + ".new", ME)


def read_wish():
    """What you said yes to. Nothing but a name and a version is taken from this file."""
    try:
        with open(os.open(WISH, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as f:
            w = json.loads(f.read(2000))
        return {"id": str(w.get("id"))[:40], "app": str(w.get("app"))[:40], "version": str(w.get("version"))[:20]}
    except (OSError, ValueError, AttributeError):
        return None


def save(state):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE + ".new", "w") as f:
        json.dump(state, f)
    os.chmod(STATE + ".new", 0o644)
    os.replace(STATE + ".new", STATE)


def show(state, apps):
    state["apps"] = {n: {k: a[k] for k in ("title", "about", "news", "version", "port")} | {"have": installed(n),
                     "newer": bool(installed(n)) and number(a["version"]) > number(installed(n))} for n, a in apps.items()}
    save(state)


def main():
    try:
        with open(STATE) as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}
    state = {"apps": state.get("apps", {}), "last": state.get("last"), "error": "", "looked": state.get("looked", 0), "busy": "", "done": state.get("done"), "mine": MY_VERSION}
    first = read_wish()
    done = state["done"] or (first or {}).get("id")   # an old wish isn't a new yes
    if [n for n in made_names() if os.path.exists(os.path.join(UNITS, "app-" + n + ".service")) and made_unit(n)]:
        systemctl("daemon-reload")                    # the address of the router changed
    apps, turn, rounds = {}, 0, 0
    while True:
        rounds += 1
        try:
            with open(BEAT, "w") as f:
                f.write(str(int(time.time())))
        except OSError:
            pass
        if rounds == 2 and os.path.exists(ME + ".try"):
            os.unlink(ME + ".try")                    # I got through a whole round, so this version is good
        w = read_wish()
        new = w if w and w["id"] != done else None
        if new and new["app"].startswith("made-"):
            done, text = new["id"], ""
            state["done"], state["busy"] = done, new["app"]
            save(state)
            try:
                made(new)
            except Exception as e:
                text = str(e)[:200] if isinstance(e, ValueError) else "It didn't work: " + type(e).__name__
                print("Made:", new["app"], type(e).__name__, e, flush=True)
            state["busy"], state["made"] = "", {"id": new["id"], "app": new["app"], "version": new["version"], "problem": text, "at": time.time()}
            save(state)
            continue
        if new or abs(time.time() - turn) > EVERY:
            turn = time.time()
            try:
                apps, state["error"], state["looked"] = read_list(), "", time.time()
            except Exception as e:
                state["error"] = "The last check didn't work. " + str(e)[:400]
                print("List:", type(e).__name__, e, flush=True)
            show(state, apps) if apps else save(state)
        if new:
            done, a, text = new["id"], apps.get(new["app"]), ""
            state["done"] = done
            if new["app"] != "look":
                if state["error"]:
                    text = state["error"]
                elif not a or a["version"] != new["version"]:
                    text = "The list has changed. Look at it again first."
                else:
                    state["busy"] = new["app"]
                    save(state)
                    try:
                        install(new["app"], a)
                    except Exception as e:
                        text = str(e)[:200] if isinstance(e, ValueError) else "It didn't work: " + type(e).__name__
                        print("Install:", type(e).__name__, e, flush=True)
                    state["busy"] = ""
                state["last"] = {"id": new["id"], "app": new["app"], "title": a["title"] if a else new["app"], "version": new["version"], "problem": text, "at": time.time()}
                if new["app"] == "system" and not text:
                    save(state)
                    sys.exit(0)                       # systemd starts the new one
            show(state, apps) if apps else save(state)
        time.sleep(float(E("PIAPPS_PAUSE", "3")))


if __name__ == "__main__":
    main()
