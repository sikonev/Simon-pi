#!/usr/bin/env python3
"""
Sessions: how many shoots each client has left, from the calendar, and their Telegram messages.

  - at 9 pm it counts the shoots of the day that are still in the calendar ("Video Shoot for ...")
  - right after that the client gets the new balance from his own bot, with a link to all his videos of the year
  - 24 hours before a shoot the client is asked if it still fits, and answers with a button
  - new videos in the client's Google Drive folder are sent to him as a link
  - a client can book a free time himself, if you allow it and choose the times
  - everything that changes a number is also written into a history that is never changed. It's checked against
    the numbers, copied every day, and he gets it once a week
  - a new client starts in test: his messages come to you and not to him, until you turn him on

It only reads Google Drive. In the calendar it only adds the shoots that a client booked. It never changes or deletes anything there. The dashboard opens its page; nothing else can reach it.
"""
import ast, base64, calendar, csv, datetime, difflib, html, io, json, os, re, secrets, threading, time, urllib.error, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

E = os.environ.get
HERE = os.path.dirname(os.path.abspath(__file__))
FILE = os.path.join(E("DATA", "/var/lib/app-sessions"), "data.json")
PORT = int(E("SESSIONS_PORT", "8082"))
ZONE = ZoneInfo(E("SESSIONS_ZONE", "America/Los_Angeles"))
TELEGRAM = E("SESSIONS_TELEGRAM", "https://api.telegram.org")
GOOGLE_LOGIN = E("SESSIONS_LOGIN", "https://oauth2.googleapis.com/token")
DRIVE = E("SESSIONS_DRIVE", "https://www.googleapis.com/drive/v3/files")
EVENTS = E("SESSIONS_EVENTS", "https://www.googleapis.com/calendar/v3/calendars")
CALENDAR = re.compile(E("SESSIONS_CALENDAR", r"https://calendar\.google\.com/calendar/ical/[^/\s]+/private-[^/\s]+/basic\.ics"))
FOLDER = "application/vnd.google-apps.folder"
EVENING, MORNING, NIGHT, LATE = (21, 0), (9, 0), 21, 23   # count and tell at 9 pm (a later shoot when it ends, until 11 pm). New reels from 9 am until 9 pm
LOOK, QUIET, HOUR, DAY = 900, 900, 3600, 86400         # look every 15 minutes; a folder must be quiet for 15 minutes
now = time.time


class Problem(Exception):
    """Something he can read and fix."""


# ------------------------------------------------------------------ memory
lock = threading.RLock()
wake = threading.Event()
data = {}


HISTORY = os.path.join(os.path.dirname(FILE), "history.jsonl")
COPIES = os.path.join(os.path.dirname(FILE), "copies")
history = []                                           # every line of the file, oldest first


def load():
    """The numbers. If the file is damaged, the newest copy that can be read takes its place."""
    global data
    hurt = ""
    for path in [FILE] + sorted((os.path.join(COPIES, n) for n in (os.listdir(COPIES) if os.path.isdir(COPIES) else []) if n.endswith(".json")), reverse=True):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict) or not isinstance(data.get("clients"), dict):
                raise ValueError("not the numbers")
            break
        except FileNotFoundError:
            hurt, data = hurt or "missing", {}
        except (OSError, ValueError):
            if path == FILE:
                os.replace(FILE, FILE + ".damaged")
            hurt, data = "damaged", {}
    for key, empty in (("calendar", ""), ("keys", {}), ("clients", {}), ("notes", []), ("shoots", []), ("looked", 0), ("trouble", ""), ("said", {}), ("busy", []), ("writer", ""), ("writer_look", 0),
                       ("seen", {}), ("todo", []), ("reported", now()), ("copied", "")):
        data.setdefault(key, empty)
    history.clear()
    try:
        with open(HISTORY, encoding="utf-8") as f:
            for line in f:
                try:
                    history.append(json.loads(line))
                except ValueError:
                    print("History: a line can't be read", flush=True)
    except FileNotFoundError:
        pass
    if hurt and data["clients"]:
        note("The file with the numbers was {}. I took the last copy, from {}. Please look at the numbers once.".format(hurt, os.path.basename(path)[:10]))
    for i, c in data["clients"].items():               # from before there was a history
        if c["packs"] and not any(h["id"] == i for h in history):
            log(i, "set", "{} sessions left when the history began".format(balance(c)["left"]), left=balance(c)["left"])


def log(i, what, text, change=0, **more):
    """One line for the history. It goes to the disk together with the numbers, so the two can't drift apart."""
    with lock:
        c = data["clients"][i]
        data["todo"].append(dict({"n": secrets.token_hex(6), "at": now(), "id": i, "name": c["name"], "what": what, "text": text, "change": change, "left": balance(c)["left"] if c["packs"] else None}, **more))


def save():
    with lock:
        write(FILE, json.dumps(data, ensure_ascii=False))
        if data["todo"]:
            have = {h["n"] for h in history[-200:]}
            new = [h for h in data["todo"] if h["n"] not in have]
            with open(HISTORY, "a+b") as f:
                if f.tell() and not (f.seek(-1, 2), f.read(1))[1] == b"\n":
                    f.write(b"\n")                     # the power went off in the middle of a line
                f.write("".join(json.dumps(h, ensure_ascii=False) + "\n" for h in new).encode())
                f.flush()
                os.fsync(f.fileno())
            history.extend(new)
            data["todo"] = []
            write(FILE, json.dumps(data, ensure_ascii=False))


def write(path, text):
    with open(path + ".new", "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(path + ".new", path)


def copy():
    """One copy for each day, for 90 days. A pack or a corrected number is copied right away."""
    os.makedirs(COPIES, exist_ok=True)
    day = local(now()).strftime("%Y-%m-%d")
    with lock:
        write(os.path.join(COPIES, day + ".json"), json.dumps(data, ensure_ascii=False))
        data["copied"] = day
    for old in sorted(n for n in os.listdir(COPIES) if n.endswith(".json"))[:-90]:
        os.remove(os.path.join(COPIES, old))


def by_history(i):
    """Sessions left, worked out only from the history."""
    left = None
    for h in history + data["todo"]:
        if h["id"] == i:
            left = h["left"] if h["what"] == "set" else (left or 0) + h["change"]
    return left


def check():
    """Everything that doesn't fit together, in words."""
    out, t = [], now()
    shoots = {s["id"] for s in data["shoots"]}
    for i, c in data["clients"].items():
        if not c["packs"]:
            continue
        if by_history(i) != balance(c)["left"]:
            out.append("{}: the history says {} left, the app says {}".format(c["name"], by_history(i), balance(c)["left"]))
        lost = [x for s, x in c["sessions"].items() if t - x["end"] < 55 * DAY and not x.get("kept") and not shoots & set(x.get("ids", [s]))]
        if lost and data["calendar"]:
            out.append("{}: {} counted shoot{} not in the calendar ({})".format(c["name"], len(lost), " is" if len(lost) == 1 else "s are", ", ".join(day_text(x["start"]) for x in lost[:5])))
        late = [p for p in projects(i) if not p["repeats"] and c["since"] < p["end"] and due(p) < t - HOUR and not counted_ids(c) & set(p["ids"])]
        if late:
            out.append("{}: {} in the calendar, not counted{}".format(c["name"], ", ".join(whens(p, day_text) for p in late[:5]), ", because {} said no".format(c["name"]) if all(answer_of(c, p) == "no" for p in late) else ""))
    if data["trouble"]:
        out.append("I can't read your calendar: " + data["trouble"])
    return out


def watch():
    """Remembers every shoot in the calendar and writes down when one is new, moved or gone."""
    t, there, gone = now(), {s["id"]: s for s in data["shoots"]}, []
    for s in data["shoots"]:
        i = whose(s["who"])
        if not i or s["repeats"]:
            continue
        old = data["seen"].get(s["id"])
        if not old or old["id"] != i:
            log(i, "planned", "Shoot in the calendar: {}".format(when_text(s["start"])), start=s["start"])
        elif old["start"] != s["start"]:
            log(i, "moved", "Shoot moved from {} to {}".format(when_text(old["start"]), when_text(s["start"])), start=s["start"])
        data["seen"][s["id"]] = {"id": i, "start": s["start"], "end": s["end"]}
    for k, x in list(data["seen"].items()):
        c = data["clients"].get(x["id"])
        if not c or x["end"] < t - 59 * DAY:
            del data["seen"][k]
        elif k not in there or whose(there[k]["who"]) != x["id"]:
            x.setdefault("missing", t)
            if t - x["missing"] >= 600:                # seen twice, so it isn't a hiccup
                del data["seen"][k]
                if k not in counted_ids(c):            # a counted one is handled when counting
                    gone.append(c["name"] + ", " + when_text(x["start"]))
                    log(x["id"], "removed", "Shoot removed from the calendar: {}. Not counted".format(when_text(x["start"])), start=x["start"], end=x["end"], sid=k)
    if len(gone) > 2:
        note("{} shoots disappeared from your calendar at once:\n{}\n\nIf that was a mistake, Google Calendar keeps deleted events in its trash for about 30 days. The history here still has them.".format(len(gone), "\n".join(gone)))


def report_file():
    """The whole history as a table. No keys, no bot tokens, no addresses."""
    f = io.StringIO()
    w = csv.writer(f)
    w.writerow(["Date", "Time", "Client", "What happened", "Change", "Sessions left"])
    for h in sorted(history + data["todo"], key=lambda h: h["at"]):
        text = h["name"], h["text"]
        w.writerow([local(h["at"]).strftime("%Y-%m-%d"), clock_text(h["at"])] + ["'" + x if x[:1] in "=+-@" else x for x in text] + [h["change"] or "", "" if h["left"] is None else h["left"]])
    return "\ufeff" + f.getvalue()


def report():
    """What he gets on Sunday evening."""
    t, lines = now(), []
    everything = history + data["todo"]
    lines.append("Weekly report, {} to {}".format(day_text(t - 6 * DAY).split(", ")[1], day_text(t).split(", ")[1]))
    for i, c in sorted(data["clients"].items(), key=lambda x: x[1]["born"]):
        if not c["packs"] or c.get("hidden"):
            continue
        week = [h for h in everything if h["id"] == i and h["at"] > t - 7 * DAY and h["what"] in ("set", "pack", "counted", "back", "kept", "moved", "removed", "booked", "confirmed", "declined")]
        planned = [p for p in projects(i) if p["start"] > t]
        lines.append("\n".join(["{}: {}".format(c["name"], left_text(c).lower())] + ["- " + h["text"] for h in week[-12:]] + (["- Next: " + "; ".join(whens(p) for p in planned[:3])] if planned else ["- No shoot planned"])))
    strange = sorted({s["who"] for s in data["shoots"] if not whose(s["who"]) and t - 7 * DAY < s["end"] <= t})
    if strange:
        lines.append("In the calendar, but not a client here: " + ", ".join(strange))
    bad = check()
    lines.append("Check: " + ("everything matches, the packs, the history and the calendar." if not bad else "please look at this.\n" + "\n".join("- " + b for b in bad)))
    note("\n\n".join(lines)[:1450], "Sessions {}.csv".format(local(t).strftime("%Y-%m-%d")))
    data["reported"] = t


def care():
    """After each good look at the calendar: the check, the daily copy, and on Sunday after 9 pm the report."""
    with lock:
        t, d = now(), local(now())
        for i, c in data["clients"].items():
            if c["packs"]:
                once("history:" + i, by_history(i) != balance(c)["left"], "{}: the history says {} left, the app says {}. Please look at it and correct the number on the Sessions page.".format(c["name"], by_history(i), balance(c)["left"]))
        sunday = datetime.datetime.combine(d.date() - datetime.timedelta(days=(d.weekday() + 1) % 7), datetime.time(EVENING[0], EVENING[1]), ZONE)
        if sunday > d:
            sunday -= datetime.timedelta(days=7)
        if data["reported"] < sunday.timestamp() + 60 and any(c["packs"] for c in data["clients"].values()) and MORNING[0] <= d.hour:
            report()
        save()
        if data["copied"] != d.strftime("%Y-%m-%d") and (d.hour, d.minute) >= EVENING or not data["copied"]:
            copy()
            save()


def note(text, file=""):
    """A message for Simon. The dashboard's bot brings it to him, and the history as a file when it has a file name."""
    with lock:
        data["notes"] = (data["notes"] + [dict({"id": secrets.token_hex(6), "text": text}, **({"file": file} if file else {}))])[-40:]


def once(key, wrong, text=""):
    """Tell him about a problem one time, and again only after it was solved in between."""
    with lock:
        if wrong and not data["said"].get(key):
            data["said"][key] = True
            note(text)
        elif not wrong:
            data["said"].pop(key, None)


# ------------------------------------------------------------------ time
def local(at):
    return datetime.datetime.fromtimestamp(at, ZONE)


def clock_before(at, clock):
    """The last time it was 9 pm (or another time of day)."""
    d = local(at)
    t = d.replace(hour=clock[0], minute=clock[1], second=0, microsecond=0)
    if t > d:
        t = datetime.datetime.combine(d.date() - datetime.timedelta(days=1), datetime.time(*clock), ZONE)
    return t.timestamp()


def due(shoot):
    """9 pm on the day of the shoot, or its end if that's later."""
    return max(shoot["end"], datetime.datetime.combine(local(shoot["parts"][-1]["start"]).date(), datetime.time(*EVENING), ZONE).timestamp())


def ask_time(shoot):
    """24 hours before the shoot, but not at night."""
    d = local(shoot["start"] - DAY)
    if d.hour < MORNING[0]:
        d = d.replace(hour=MORNING[0], minute=0)
    elif d.hour >= NIGHT:
        d = d.replace(hour=NIGHT - 1, minute=45)
    return d.timestamp()


def day_text(at):
    d = local(at)
    return "{} {}".format(d.strftime("%a, %b"), d.day)


def clock_text(at):
    """6 pm, 4:45 pm. Also in the Russian messages."""
    d = local(at)
    return "{}{} {}".format(d.hour % 12 or 12, ":{:02d}".format(d.minute) if d.minute else "", "pm" if d.hour > 11 else "am")


def when_text(at):
    return "{}, {}".format(day_text(at), clock_text(at))


def whens(p, how=when_text):
    """A shoot, or the two days of one."""
    return " and ".join(how(x["start"]) for x in p["parts"])


# ------------------------------------------------------------------ internet
def fetch(url, body=None, headers=None, limit=30_000_000):
    q = urllib.request.Request(url, body, dict({"user-agent": "simon-pi"}, **(headers or {})))
    with urllib.request.urlopen(q, timeout=40) as r:
        out = r.read(limit + 1)
    if len(out) > limit:
        raise ValueError("too big")
    return out


def telegram(token, method, **fields):
    try:
        r = json.loads(fetch("{}/bot{}/{}".format(TELEGRAM, token, method), json.dumps(fields).encode(), {"content-type": "application/json"}))
    except urllib.error.HTTPError as e:
        try:
            words = str(json.loads(e.read(5000)).get("description", ""))
        except (ValueError, AttributeError, OSError):
            words = ""
        if e.code == 401 or e.code == 404:
            raise Problem("Telegram doesn't know this bot token any more")
        if e.code == 409:
            raise Problem("this bot is still connected to another program, such as PythonAnywhere")
        if e.code == 403:
            raise Problem("the client has blocked the bot or never pressed Start")
        if "chat not found" in words:
            raise Problem("the client has to press Start in the bot first")
        raise Problem("Telegram said: " + (words[:120] or str(e.code)))
    except (OSError, ValueError):
        raise ConnectionError("Telegram can't be reached")
    return r.get("result")


passes = {}


def drive_pass(mail, scope="drive.readonly"):
    """Google's pass for one service account, valid for an hour. For Drive it can only read."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    if passes.get(mail + scope, (0, 0))[1] > now() + 120:
        return passes[mail + scope][0]
    b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=")
    t = int(now())
    text = b64(b'{"alg":"RS256","typ":"JWT"}') + b"." + b64(json.dumps({"iss": mail, "scope": "https://www.googleapis.com/auth/" + scope,
                                                                       "aud": "https://oauth2.googleapis.com/token", "iat": t, "exp": t + 3600}).encode())
    key = serialization.load_pem_private_key(data["keys"][mail].encode(), None)
    signed = text + b"." + b64(key.sign(text, padding.PKCS1v15(), hashes.SHA256()))
    try:
        r = json.loads(fetch(GOOGLE_LOGIN, urllib.parse.urlencode({"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": signed.decode()}).encode()))
    except urllib.error.HTTPError as e:
        raise Problem("Google refused the key of " + mail.split("@")[0] if e.code in (400, 401, 403) else "Google has a problem")
    passes[mail + scope] = r["access_token"], now() + r.get("expires_in", 3600)
    return passes[mail + scope][0]


def drive(mail, path="", **fields):
    fields["supportsAllDrives"] = "true"
    return json.loads(fetch(DRIVE + path + "?" + urllib.parse.urlencode(fields), headers={"authorization": "Bearer " + drive_pass(mail)}))


def drive_key(folder, first=""):
    """The key that can see this folder."""
    if not data["keys"]:
        raise Problem("the Google key is missing")
    why = None
    for mail in sorted(data["keys"], key=lambda m: m != first):
        try:
            if drive(mail, "/" + urllib.parse.quote(folder), fields="id,trashed").get("trashed"):
                raise Problem("the Drive folder is in the trash")
            return mail
        except urllib.error.HTTPError as e:
            if e.code not in (403, 404):
                raise ConnectionError("Google Drive has a problem")
        except Problem as e:
            why = e
    raise why or Problem("none of your Google keys can open this Drive folder")


def drive_tree(mail, top):
    """Every folder below the client's folder with the files that are directly in it."""
    folders, level = {top: {"name": "", "files": {}, "in": ""}}, [top]
    for _ in range(8):
        below = []
        for i in range(0, len(level), 25):
            some, page = " or ".join("'{}' in parents".format(f) for f in level[i:i + 25]), None
            while True:
                more = {"pageToken": page} if page else {}
                r = drive(mail, q="({}) and trashed = false".format(some), pageSize="1000", includeItemsFromAllDrives="true",
                          fields="nextPageToken,incompleteSearch,files(id,name,mimeType,createdTime,parents)", **more)
                if r.get("incompleteSearch"):
                    raise ConnectionError("Google Drive gave half an answer")
                for f in r.get("files", []):
                    if f["mimeType"] == FOLDER:
                        if f["id"] not in folders:
                            folders[f["id"]] = {"name": f["name"], "files": {}, "in": next(p for p in f["parents"] if p in folders)}
                            below.append(f["id"])
                    else:
                        for p in f.get("parents", []):
                            if p in folders:
                                folders[p]["files"][f["id"]] = datetime.datetime.fromisoformat(f["createdTime"].replace("Z", "+00:00")).timestamp()
                page = r.get("nextPageToken")
                if not page:
                    break
        level = below
        if not level:
            break
    return folders


def year_folder(tree, top):
    """The newest folder that is called like a year and has something in it. The new year's one counts from its first video."""
    full = set()
    for f, x in tree.items():
        while x["files"] and f and f not in full:
            full.add(f)
            f = tree[f]["in"]
    years = [(x["name"].strip(), f) for f, x in tree.items() if x["in"] == top and f in full and re.fullmatch(r"20\d\d", x["name"].strip())]
    return max(years)[::-1] if years else (top, "")


# ------------------------------------------------------------------ the calendar
def ics_time(params, value):
    if len(value) == 8:                                # a whole day
        return datetime.datetime.strptime(value, "%Y%m%d").replace(tzinfo=ZONE).timestamp(), True
    zone = re.search(r"TZID=\"?([^;:\"]+)", params)
    t = datetime.datetime.strptime(value.rstrip("Z"), "%Y%m%dT%H%M%S")
    try:
        z = datetime.timezone.utc if value.endswith("Z") else ZoneInfo(zone[1]) if zone else ZONE
    except (KeyError, ValueError, OSError):
        z = ZONE
    return t.replace(tzinfo=z).timestamp(), False


def busy_times(events, start, end):
    """When the calendar is full, as bare times without names. Events that Google shows as free don't count."""
    from dateutil.rrule import rrulestr
    out, moved = [], {(x["UID"][1], ics_time(*x["RECURRENCE-ID"])[0]) for x in events if "RECURRENCE-ID" in x and "UID" in x}
    for x in events:
        try:
            a, whole = ics_time(*x["DTSTART"])
            b = ics_time(*x["DTEND"])[0] if "DTEND" in x else a + (DAY if whole else HOUR)
            if x.get("TRANSP", ("", ""))[1] == "TRANSPARENT" or x.get("STATUS", ("", ""))[1] == "CANCELLED":
                continue
            times = [a]
            if "RRULE" in x and b - a < 40 * DAY:
                zone = re.search(r"TZID=\"?([^;:\"]+)", x["DTSTART"][0])
                first = datetime.datetime.fromtimestamp(a, ZoneInfo(zone[1]) if zone else ZONE)
                rule = re.sub(r"UNTIL=(\d{8})(?!T)", r"UNTIL=\1T235959Z", x["RRULE"][1])
                off = {ics_time(m, v)[0] for m, vs in x.get("EXDATE", []) for v in vs.split(",")}
                times = [d.timestamp() for d in rrulestr(rule, dtstart=first).between(local(start - (b - a)), local(end), inc=True)]
                times = [t for t in times if t not in off and (x.get("UID", ("", ""))[1], t) not in moved]
            out += [[t, t + b - a] for t in times if t < end and t + b - a > start]
        except (ValueError, KeyError, TypeError, OSError) as e:
            print("Busy:", type(e).__name__, flush=True)
    return sorted(out)


def read_calendar(text):
    """Only the shoots and the busy times leave this function. The names of all other events are forgotten."""
    if "BEGIN:VCALENDAR" not in text[:200] or "END:VCALENDAR" not in text[-200:]:
        raise ConnectionError("the calendar came only in part")
    shoots, events, x, depth = [], [], None, 0
    for line in re.sub(r"\r?\n[ \t]", "", text).splitlines():
        if line == "BEGIN:VEVENT":
            x, depth = {}, 0
        elif line == "END:VEVENT" and x is not None:
            if "DTSTART" in x:
                events.append(x)
            who = re.match(r"\s*video\s*shoot\s*(?:for|with|[:-])?\s+(.+)", x.get("SUMMARY", ("", ""))[1], re.I)
            if who and x.get("STATUS", ("", ""))[1] != "CANCELLED" and "DTSTART" in x:
                try:
                    start, whole = ics_time(*x["DTSTART"])
                    end = ics_time(*x["DTEND"])[0] if "DTEND" in x else start + (DAY if whole else 0)
                except ValueError:
                    x = None
                    continue
                name = re.sub(r"\\(.)", r"\1", who[1]).strip()[:60]
                shoots.append({"id": x.get("UID", ("", ""))[1] + x.get("RECURRENCE-ID", ("", ""))[1], "who": name, "start": start, "end": end - 3 * HOUR if whole else end, "repeats": "RRULE" in x})
            x = None
        elif x is not None:
            if line.startswith("BEGIN:"):
                depth += 1                             # a reminder inside of the event
            elif line.startswith("END:"):
                depth -= 1
            elif not depth and ":" in line:
                m = re.match(r"([A-Z-]+)((?:;[^:\"]*(?:\"[^\"]*\")?)*):(.*)", line)
                if m and m[1] == "EXDATE":
                    x.setdefault("EXDATE", []).append((m[2], m[3]))
                elif m:
                    x[m[1]] = m[2], m[3]
    return sorted(shoots, key=lambda s: s["start"]), busy_times(events, now() - DAY, now() + 100 * DAY)


def plain(name):
    return " ".join(re.sub(r"[^\w]+", " ", name.casefold()).split())


def whose(who):
    """The client of a shoot. "Rinat" and "Rinat, second day" are Rinat, "Renat" isn't until you say so."""
    who = plain(who)
    for i, c in data["clients"].items():
        if any(who == n or who.startswith(n + " ") for n in c["names"]):
            return i
    return None


def projects(i):
    """The shoots of one client. With "two days are one", a shoot and the ones on the same or the next day are one."""
    out, c = [], data["clients"][i]
    pair, counted = c.get("pair"), {y: k for k, x in c["sessions"].items() for y in x.get("ids", [k])}
    def together(p, s):
        """What was counted stays as it was counted. Only a day that isn't counted yet can join."""
        mine, his = next((counted[y] for y in p["ids"] if y in counted), None), counted.get(s["id"])
        if his:
            return his == mine
        return pair and not s["repeats"] and 0 <= (local(s["start"]).date() - local(c["sessions"][mine]["start"] if mine else p["start"]).date()).days <= 1
    for s in data["shoots"]:
        if whose(s["who"]) != i:
            continue
        if out and together(out[-1], s):
            p = out[-1]
            p["parts"].append(s)
            p["ids"].append(s["id"])
            p["end"] = max(p["end"], s["end"])
        else:
            out.append({"id": s["id"], "ids": [s["id"]], "start": s["start"], "end": s["end"], "repeats": s["repeats"], "parts": [s]})
    return out


def counted_ids(c):
    return {y for s, x in c["sessions"].items() for y in x.get("ids", [s])}


def maybe(who):
    """A name that is written a little differently."""
    who, best = plain(who), (0.7, None)
    for i, c in data["clients"].items():
        for n in c["names"]:
            best = max(best, (difflib.SequenceMatcher(None, who, n).ratio(), i), key=lambda b: b[0])
    return best[1]


def ask_key(shoot):
    """A shoot that moved to another time is asked about again."""
    return "+".join("{}|{}".format(x["id"], int(x["start"])) for x in shoot["parts"])


def answer_of(c, shoot):
    """yes, no, wait (asked, no answer yet) or nothing."""
    a = c.get("asks", {}).get(ask_key(shoot))
    return (a["answer"] or "wait") if a else ""


# ------------------------------------------------------------------ counting
def balance(c):
    """left: over all packs. size and used: of the pack that is running now."""
    used, size, inside = sum(p["used"] for p in c["packs"]) + len(c["sessions"]), 0, 0
    left, rest = sum(p["size"] for p in c["packs"]) - used, used
    for n, p in enumerate(c["packs"]):
        size, inside = p["size"], min(rest, p["size"])
        if rest < p["size"] or n == len(c["packs"]) - 1:
            break
        rest -= p["size"]
    return {"left": left, "size": size, "used": inside}


def left_text(c):
    b = balance(c)
    return "No sessions left" if b["left"] <= 0 else "{} session{} left{}".format(b["left"], "" if b["left"] == 1 else "s", " of {}".format(b["size"]) if b["left"] <= b["size"] else "")


def count():
    """Runs after each good look at the calendar."""
    t = now()
    shoots = {s["id"]: s for s in data["shoots"]}
    for i, c in data["clients"].items():
        if not c["packs"]:
            continue
        # gone from the calendar, moved to a later day, or it has another name now
        mine = projects(i)
        there = {s for s, x in shoots.items() if x["end"] <= t and whose(x["who"]) == i}
        gone = [s for s, x in c["sessions"].items() if t - x["end"] < 21 * DAY and not x.get("kept") and not there & set(x.get("ids", [s]))]
        for s, x in c["sessions"].items():
            if s not in gone:
                x.pop("missing", None)
        once("gone:" + i, len(gone) > 2, "{} counted shoots of {} disappeared from the calendar at once. I changed nothing. If that's right, correct the number on the Sessions page.".format(len(gone), c["name"]))
        if len(gone) <= 2:
            for s in gone:
                x = c["sessions"][s]
                x.setdefault("missing", t)
                if t - x["missing"] >= 600:            # seen twice, so it isn't a hiccup
                    del c["sessions"][s]
                    log(i, "back", "Shoot on {} is gone from the calendar, session given back".format(day_text(x["start"])), 1, start=x["start"], end=x["end"], sid=s, told=x.get("told"))
                    note("{}'s shoot on {} isn't in the calendar any more, so I gave the session back. {}.{} If it did happen, open Sessions and tap Count it in the history.".format(
                        c["name"], day_text(x["start"]), left_text(c), " " + c["name"] + " already got the lower number, the next message will be right." if x.get("told") and c["live"] else ""))
        have = counted_ids(c)
        for p in mine:                                 # the second day came into the calendar after the first was counted
            for s, x in c["sessions"].items():
                if set(p["ids"]) & set(x.get("ids", [s])):
                    x["ids"] = sorted((set(p["ids"]) - have) | set(x.get("ids", [s])))
        new = [p for p in mine if not have & set(p["ids"]) and not p["repeats"] and c["since"] < p["end"] and due(p) <= t]
        for s in new:
            if answer_of(c, s) == "no":
                once("no:" + ask_key(s), True, "{} said no to the shoot on {}, but it's still in your calendar. I didn't count it. If it did happen, open {} in Sessions and tap It happened.".format(c["name"], whens(s, day_text), c["name"]))
        new = [s for s in new if answer_of(c, s) != "no"]
        for s in new:
            c["sessions"][s["id"]] = {"start": s["start"], "end": s["end"], "counted": t, "told": False, "ids": s["ids"]}
            log(i, "counted", "Shoot on {} counted".format(whens(s, day_text)), -1, start=s["start"], sid=s["id"])
        if new:
            b = balance(c)
            text = "{}: {} counted. {}.".format(c["name"], "the shoot on " + whens(new[0], day_text) if len(new) == 1 else "{} shoots".format(len(new)), left_text(c))
            if b["left"] < 0:
                text = "{}: the shoot on {} isn't covered by a pack. {} extra now. Add a pack on the Sessions page, or charge it as a single session.".format(c["name"], whens(new[-1], day_text), -b["left"])
            elif b["left"] < 2:
                text += " A good moment to offer a new pack."
            if b["left"] >= 0:
                text += " If it didn't happen, delete it from the calendar and I give the session back."
            note(text)
    for s in shoots.values():
        if s["repeats"] and whose(s["who"]):
            once("repeat:" + s["id"], True, "The shoot for {} is a repeating event. I can't count those. Please put each shoot into the calendar by itself.".format(s["who"]))


def look_calendar():
    if not data["calendar"]:
        return False
    try:
        try:
            shoots, busy = read_calendar(fetch(data["calendar"]).decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            raise Problem("the calendar address doesn't work any more. Copy it again from Google Calendar") if e.code in (400, 401, 403, 404, 410) else ConnectionError("Google Calendar has a problem")
        except (OSError, ValueError) as e:
            raise e if isinstance(e, ConnectionError) else ConnectionError("Google Calendar can't be reached")
    except (Problem, ConnectionError) as e:
        with lock:
            data["trouble"] = str(e)
            once("calendar", isinstance(e, Problem) or now() - data["looked"] > DAY, "I can't read your calendar, so nothing is counted: {}.".format(e))
            save()
        return False
    with lock:
        data["shoots"], data["busy"], data["looked"], data["trouble"] = [s for s in shoots if s["end"] > now() - 60 * DAY], busy, now(), ""
        once("calendar", False)
        watch()
        count()
        settle_wishes()
        save()
    return True


# ------------------------------------------------------------------ messages to clients
def shoots_ru(n):
    return "съёмка" if n % 10 == 1 and n % 100 != 11 else "съёмки" if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else "съёмок"


def balance_message(c):
    b = balance(c)
    n, size = b["left"], b["size"]
    if c["lang"] == "en":
        if n == 0:
            return "We just finished your {0}-pack: {0} of {0} sessions are done. Thank you!".format(size)
        return "Session done! You have {} session{} left{}.".format(n, "" if n == 1 else "s", " of {}".format(size) if n <= size else "")
    if n == 0:
        return "Мы закончили твой пакет: {0} из {0} съёмок готово. Спасибо!".format(size)
    return "Съёмка прошла! У тебя {} {} {}{}.".format("осталась" if shoots_ru(n) == "съёмка" else "осталось", n, shoots_ru(n), " из {}".format(size) if n <= size else "")


MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
DAYS = "понедельник вторник среда четверг пятница суббота воскресенье".split()


def ru_when(p):
    return " и ".join("{} {}, {}, {}".format(d.day, MONTHS[d.month - 1], DAYS[d.weekday()], clock_text(d.timestamp())) for d in (local(x["start"]) for x in p["parts"]))


def ask_message(c, shoot):
    d, days = local(shoot["start"]), (local(shoot["start"]).date() - local(now()).date()).days
    if c["lang"] == "en":
        return "{} shoot: {}. Does it still work for you?".format({0: "Today's", 1: "Tomorrow's"}.get(days, "Your next"), whens(shoot))
    return "{} съёмка: {}. Всё в силе?".format({0: "Сегодня", 1: "Завтра"}.get(days, "Скоро"), ru_when(shoot))


def ask_words(c):
    """The two buttons, and what the message says after a tap."""
    return {"yes": "Yes, I'll be there", "no": "No, I can't", "yes_after": "Great, see you there!", "no_after": "Got it, I'll tell Simon."} if c["lang"] == "en" else \
        {"yes": "Да, буду", "no": "Нет, не смогу", "yes_after": "Отлично, до встречи!", "no_after": "Хорошо, передам Семёну."}


def ru_day(at):
    d = local(at)
    return "{} {}, {}".format(d.day, MONTHS[d.month - 1], DAYS[d.weekday()])


def span(c, a, b):
    return ("{} to {}" if c["lang"] == "en" else "с {} до {}").format(clock_text(a), clock_text(b))


def days_word(c):
    return "Shoot schedule" if c["lang"] == "en" else "Расписание съёмок"


def days_message(c, i):
    """All coming shoots of this one client. Nothing else from the calendar is ever shown to him."""
    en, lines = c["lang"] == "en", []
    for p in [p for p in projects(i) if p["end"] > now()][:20]:
        note_ = {"yes": "confirmed" if en else "подтверждено", "no": "you can't make it" if en else "под вопросом"}.get(answer_of(c, p), "")
        lines.append((p["start"], "\n".join("{}\n{}".format(day_text(s["start"]) if en else ru_day(s["start"]), span(c, s["start"], s["end"])) for s in p["parts"]) + (", " + note_ if note_ else "")))
    for w in c.get("wishes", []):
        lines.append((w["start"], "{}\n{}{}".format(day_text(w["start"]) if en else ru_day(w["start"]), span(c, w["start"], w["end"]), "" if w.get("ok") else ", waiting for Simon" if en else ", ждёт подтверждения")))
    lines = [x for _, x in sorted(lines)]
    if not lines:
        return "No shoots are planned yet." if en else "Пока съёмок в расписании нет."
    return ("Our next shoots:" if en else "Ближайшие съёмки:") + "\n\n" + "\n\n".join(lines)


def pack_message(c, i, size):
    """After he paid: the new pack, what he has now, and the next shoot. It's written for the moment after adding it."""
    n, d = balance(c)["left"], next((p for p in projects(i) if p["start"] > now()), None)
    if c["lang"] == "en":
        text = "Payment received, thank you! Your new pack is ready: {} session{}.".format(size, "" if size == 1 else "s")
        if n != size and n > 0:
            text += " You have {} session{} in total now.".format(n, "" if n == 1 else "s")
        return text + ("\n\nNext shoot: {}.".format(whens(d)) if d else "")
    text = "Оплата получена, спасибо! Новый пакет готов: {} {}.".format(size, shoots_ru(size))
    if n > size:
        text += " Вместе с остатком у тебя теперь {} {}.".format(n, shoots_ru(n))
    elif 0 < n < size:
        text += " С учётом прошлых съёмок у тебя {} {} {}.".format("осталась" if shoots_ru(n) == "съёмка" else "осталось", n, shoots_ru(n))
    return text + ("\n\nСледующая съёмка: {}.".format(ru_when(d)) if d else "")


def tell_mail(i):
    """What you sent with a button. If Telegram is away it stays here and goes out later."""
    c = data["clients"][i]
    while c.get("mail"):
        deliver(c, c["mail"][0], all_videos(c), extras(c))
        c["mail"].pop(0)
        save()


def all_videos(c):
    """The words and the address for the button under the balance."""
    f, year = c.get("year") or (c["folder"], "")
    words = ("All your {} projects".format(year) if year else "All your projects") if c["lang"] == "en" else "Все твои проекты" + (" за {} год".format(year) if year else "")
    return (words, "https://drive.google.com/drive/folders/" + f) if f else ("", "")


def reels_message(c, new, more):
    link = lambda f: '<a href="https://drive.google.com/drive/folders/{}">{}</a>'.format(f[0], html.escape(f[1] or c["name"]))
    ru, parts = c["lang"] != "en", []
    if new:
        parts.append(("Вот новые проекты:" if ru else "Your new projects:") + "\n" + "\n".join(map(link, new)))
    if more:
        parts.append(("Добавлено новое видео:" if ru else "A new video was added:") + "\n" + "\n".join(map(link, more)))
    hello = html.escape(secrets.choice(c["hello"])) if c.get("hello") else "Готово, держи!" if ru else "It's ready!"
    return hello + "\n\n" + "\n\n".join(parts)


def deliver(c, text, button=("", ""), choice=None):
    """To the client when he is turned on, otherwise to Simon. The button sits under the message and opens a page."""
    if c["live"] and c["token"] and c["chat"]:
        keys = ([[{"text": button[0], "url": button[1]}]] if button[1] else []) + [[{"text": a, "callback_data": b}] for a, b in choice or []]
        return telegram(c["token"], "sendMessage", chat_id=c["chat"], text=text, parse_mode="HTML", link_preview_options={"is_disabled": True},
                 **({"reply_markup": {"inline_keyboard": keys}} if keys else {}))
    if c["token"]:
        note("Test. {} would get:\n\n{}".format(c["name"], html.unescape(re.sub(r'<a href="([^"]+)">(.*?)</a>', r"\2: \1", text))) + ("\n\nButton: {}\n{}".format(*button) if button[1] else "") + ("\n\n{}: {}".format("Buttons" if len(choice) > 1 else "Button", " / ".join(a for a, _ in choice)) if choice else ""))
    return None


def try_to(c, i, what, job):
    """Runs one job for one client. A problem waits an hour, and he is told once."""
    if c["wait"].get(what, 0) > now():
        return
    try:
        job()
        c["wait"].pop(what, None)
        c["bad"].pop(what, None)
        once(what + ":" + i, False)
    except Exception as e:
        known = isinstance(e, (Problem, ConnectionError))
        if not known:
            print(what, i, type(e).__name__, flush=True)
        c["wait"][what] = now() + (HOUR if isinstance(e, Problem) else 600)
        c["bad"][what] = str(e) if known else "something went wrong ({})".format(type(e).__name__)
        once(what + ":" + i, isinstance(e, Problem), "{}: {} didn't work, {}. I keep trying.".format(c["name"], {"balance": "sending the balance", "reels": "looking for new reels", "mail": "sending your message", "ask": "sending the reminder"}[what], e))
    save()


def tell_balance(i):
    """Right after counting. The calendar was read a moment ago, so a shoot that was deleted isn't told."""
    c, t = data["clients"][i], now()
    waiting = [x for x in c["sessions"].values() if not x["told"]]
    if not waiting or not MORNING[0] <= local(t).hour < LATE:
        return
    if any("missing" in x for x in c["sessions"].values()):
        return
    if balance(c)["left"] >= 0:
        deliver(c, balance_message(c), all_videos(c), extras(c))
    for x in waiting:
        x["told"] = True


HOOK = "the buttons of this bot still go to PythonAnywhere. Open the client in Sessions and tap Move the buttons here"


def ask_shoots(i):
    """The reminder with Yes and No, and a word to Simon when nobody answers."""
    c, t = data["clients"][i], now()
    asks = c.setdefault("asks", {})
    for k in [k for k, a in asks.items() if a["start"] < t - 30 * DAY]:
        del asks[k]
    for s in projects(i):
        if s["start"] <= t or not c["packs"]:
            continue
        a, k = asks.get(ask_key(s)), ask_key(s)
        if not a and c.get("remind", True) and c["token"] and ask_time(s) <= t <= s["start"] - 6 * HOUR and MORNING[0] <= local(t).hour < NIGHT:
            if c["live"] and c.get("hook"):
                raise Problem(HOOK)
            code, w = secrets.token_hex(6), ask_words(c)
            m = deliver(c, ask_message(c, s), choice=[(w["yes"], "yes:" + code), (w["no"], "no:" + code)])
            asks[k] = {"start": s["start"], "when": whens(s), "code": code, "text": ask_message(c, s), "answer": "" if m else "test", "message": (m or {}).get("message_id")}
            save()
        elif a and not a["answer"] and not a.get("nudged") and s["start"] - t < 4 * HOUR:
            a["nudged"] = True
            note("{} hasn't answered about the shoot at {} yet.".format(c["name"], whens(s)))


def show_days(i):
    c = data["clients"][i]
    with lock:
        text = days_message(c, i)
    telegram(c["token"], "sendMessage", chat_id=c["chat"], text=text, **keyboard([[(book_word(c), "cal:")]] if c.get("slots") else []))


# ---- a client books a time himself
NOTICE, AHEAD = DAY, 90 * DAY                          # not later than 24 hours before, not further than 90 days
GAP = 1.5 * HOUR                                       # this long before and after must be free too
MONTH_NAMES = "Январь Февраль Март Апрель Май Июнь Июль Август Сентябрь Октябрь Ноябрь Декабрь".split()


def keyboard(rows):
    return {"reply_markup": {"inline_keyboard": [[{"text": a, "callback_data": b} for a, b in row] for row in rows]}}


def book_word(c):
    return "Book a shoot" if c["lang"] == "en" else "Записаться на съёмку"


def extras(c):
    """The buttons under the balance and the new pack."""
    return [(days_word(c), "days")] + ([(book_word(c), "cal:")] if c.get("slots") else [])


def read_slots(text):
    """11 am to 1 pm, 6 pm to 8 pm"""
    out = []
    for a in filter(None, (x.strip() for x in re.split(r"[,;\n]", str(text)))):
        m = re.fullmatch(r"(\d{1,2})(?::(\d\d))?\s*(am|pm)\s*(?:to|-|until|till)\s*(\d{1,2})(?::(\d\d))?\s*(am|pm)", a.lower().replace(".", ""))
        if not m or not (1 <= int(m[1]) <= 12 and 1 <= int(m[4]) <= 12):
            raise Problem("Write the times like this: 11 am to 1 pm, 6 pm to 8 pm.")
        f, t = (int(h) % 12 * 60 + int(n or 0) + (720 if x == "pm" else 0) for h, n, x in ((m[1], m[2], m[3]), (m[4], m[5], m[6])))
        if t <= f:
            raise Problem("{} ends before it starts.".format(a))
        out.append([f, t])
    return sorted(out)[:6]


def slot_time(day, slot):
    at = lambda m: datetime.datetime.combine(day, datetime.time(m // 60, m % 60), ZONE).timestamp()
    return at(slot[0]), at(slot[1])


def free_slots(c, day):
    """The numbers of the times on this day that are free in Simon's calendar and with the other clients, with 1.5 hours around them."""
    full = data["busy"] + [[w["start"], w["end"]] for x in data["clients"].values() for w in x.get("wishes", [])]
    out = []
    for n, slot in enumerate(c.get("slots") or []):
        a, b = slot_time(day, slot)
        if now() + NOTICE <= a <= now() + AHEAD and not any(x < b + GAP and y > a - GAP for x, y in full):
            out.append(n)
    return out


def month_keys(c, month):
    """One month as buttons. Only days with a free time have a number."""
    en, first = c["lang"] == "en", local(now()).date().replace(day=1)
    try:
        y, m = map(int, month.split("-"))
        show = datetime.date(y, m, 1)
    except ValueError:
        show = first
    last = local(now() + AHEAD).date().replace(day=1)
    if not month:                                      # start with the first month that has a free day
        while show < last and not any(free_slots(c, show.replace(day=d)) for d in range(1, calendar.monthrange(show.year, show.month)[1] + 1)):
            show = (show + datetime.timedelta(days=32)).replace(day=1)
    show = min(max(show, first), last)
    rows = [[(("{} {}".format(show.strftime("%B"), show.year)) if en else "{} {}".format(MONTH_NAMES[show.month - 1], show.year), "none")],
            [(d, "none") for d in ("Su Mo Tu We Th Fr Sa" if en else "Вс Пн Вт Ср Чт Пт Сб").split()]]
    for week in calendar.Calendar(6).monthdatescalendar(show.year, show.month):
        rows.append([(str(d.day), "day:" + d.isoformat()) if d.month == show.month and free_slots(c, d) else ("·" if d.month == show.month else " ", "none") for d in week])
    back, on = (show - datetime.timedelta(days=1)).replace(day=1), (show + datetime.timedelta(days=32)).replace(day=1)
    turn = ([("← " + (back.strftime("%B") if en else MONTH_NAMES[back.month - 1]), "cal:" + back.strftime("%Y-%m"))] if show > first else []) + \
        ([((on.strftime("%B") if en else MONTH_NAMES[on.month - 1]) + " →", "cal:" + on.strftime("%Y-%m"))] if show < last else [])
    return rows + ([turn] if turn else [])


def booking(i, what, rest, message):
    """The steps: month, day, time, and one last question. Every step checks again that the time is free."""
    c = data["clients"][i]
    en = c["lang"] == "en"
    def show(text, rows=()):
        telegram(c["token"], *(("editMessageText",) if message else ("sendMessage",)), chat_id=c["chat"], text=text, **({"message_id": message} if message else {}), **keyboard(rows))
    if not c.get("slots"):
        return show("Booking is closed right now." if en else "Запись сейчас закрыта.")
    other = [("← Another day" if en else "← Другой день", "cal:" + rest[:7])]
    if what == "cal":
        return show("Choose a day. Days with a number are free." if en else "Выбери день. Свободны дни с числом.", month_keys(c, rest))
    try:
        day, _, n = rest.partition("/")
        date = datetime.date.fromisoformat(day)
        n = int(n or 0)
        slot = c["slots"][n]
    except (ValueError, IndexError):
        return show("Choose a day." if en else "Выбери день.", month_keys(c, ""))
    a, b = slot_time(date, slot)
    name = lambda at: day_text(at) if en else ru_day(at)
    if what == "day":
        free = free_slots(c, date)
        return show("{}. {}".format(name(a), "Choose a time." if en else "Выбери время.") if free else "This day is full now." if en else "Этот день уже занят.",
                    [[(span(c, *slot_time(date, c["slots"][k])).removeprefix("с "), "time:{}/{}".format(day, k))] for k in free] + [other])
    text = "{}, {}".format(name(a), span(c, a, b))
    if what == "time":
        return show(text + ". " + ("Book it?" if en else "Записать?"), [[("Yes, book it" if en else "Да, записать", "book:" + rest)], other])
    look_calendar()                                    # the newest state, right before it counts
    with sending, lock:
        if any(w["start"] == a for w in c.get("wishes", [])):
            return
        if n not in free_slots(c, date):
            return show("This time was just taken. Choose another one." if en else "Это время уже занято. Выбери другое.", [other])
        c["wishes"] = c.get("wishes", []) + [{"start": a, "end": b, "at": now(), "message": message}]
        save()
    with sending, lock:                                # nothing is booked without Simon's yes
        planned = len([p for p in projects(i) if p["end"] > now()]) + len(c["wishes"])
        over = " It's more than the pack covers, so talk about a new one." if c["packs"] and planned > balance(c)["left"] else ""
        when = wish_text({"start": a, "end": b})
        log(i, "booked", "{} asked to book: {}".format(c["name"], when), start=a)
        note("{} wants to book a shoot: {}.{}\n\nOpen Sessions and tap Confirm{}".format(c["name"], when, over, ", and it's in your calendar." if data["writer"] else " or say no. Or add it to your calendar here, that confirms it too:\n" + add_link(c, a, b)))
        save()
    show(text + ("\n\nSent to Simon. You'll get the confirmation here." if en else "\n\nОтправлено Семёну. Подтверждение придёт сюда."))


def add_link(c, a, b):
    """Opens Google Calendar with the shoot filled in. He only has to save it."""
    stamp = lambda x: datetime.datetime.fromtimestamp(x, datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return "https://calendar.google.com/calendar/render?" + urllib.parse.urlencode({"action": "TEMPLATE", "text": "Video Shoot for " + c["name"], "dates": stamp(a) + "/" + stamp(b)})


def wish_text(w):
    return "{}, {} to {}".format(day_text(w["start"]), clock_text(w["start"]), clock_text(w["end"]))


def confirmed(c, a, b):
    return "{}: {}, {}.".format("Your shoot is confirmed" if c["lang"] == "en" else "Съёмка подтверждена", day_text(a) if c["lang"] == "en" else ru_day(a), span(c, a, b))


def confirm(c, i, w):
    """His yes. The client hears it right away. The shoot goes into the calendar, or he gets the link for it."""
    done = False
    try:
        done = write_shoot(c, w["start"], w["end"])
    except Exception as e:
        print("Confirm:", type(e).__name__, flush=True)
    if not w.get("ok"):
        c["mail"] = c.get("mail", []) + [confirmed(c, w["start"], w["end"])]
        log(i, "confirmed", "You confirmed {}".format(wish_text(w)), start=w["start"])
    if done:                                           # it's in his calendar already, so there is nothing left to do
        c["wishes"].remove(w)
    else:
        w.update(ok=True, asked=now())
        note("{}, {} is confirmed. Tap here and then Save, so that it's in your calendar and gets counted:\n{}".format(c["name"], wish_text(w), add_link(c, w["start"], w["end"])))


def calendar_id():
    m = re.search(r"/ical/([^/]+)/", data["calendar"])
    return urllib.parse.quote(urllib.parse.unquote(m[1]), safe="") if m else ""


def look_writer():
    """Is there a key that may add events to the calendar? Looked up once an hour."""
    if now() - data["writer_look"] < HOUR or not data["calendar"] or not any(c.get("slots") for c in data["clients"].values()):
        return
    data["writer_look"], found = now(), ""
    for mail in sorted(data["keys"]):
        try:
            r = json.loads(fetch("{}/{}/events?maxResults=1&fields=accessRole".format(EVENTS, calendar_id()), headers={"authorization": "Bearer " + drive_pass(mail, "calendar.events")}))
            if r.get("accessRole") in ("writer", "owner"):
                found = mail
                break
        except (Problem, OSError, ValueError):
            pass
    data["writer"] = found


def write_shoot(c, a, b):
    """Adds the shoot to Simon's calendar. True when Google has it."""
    data["writer_look"] = 0 if not data["writer"] else data["writer_look"]
    look_writer()
    if not data["writer"]:
        return False
    iso = lambda x: local(x).isoformat()
    r = json.loads(fetch("{}/{}/events".format(EVENTS, calendar_id()), json.dumps({"summary": "Video Shoot for " + c["name"], "description": "Booked by {} in Telegram".format(c["name"]),
        "start": {"dateTime": iso(a), "timeZone": str(ZONE)}, "end": {"dateTime": iso(b), "timeZone": str(ZONE)}}).encode(), {"content-type": "application/json", "authorization": "Bearer " + drive_pass(data["writer"], "calendar.events")}))
    with lock:                                         # the calendar's address can be a little late, so it's remembered right away
        s = {"id": r["iCalUID"], "who": c["name"], "start": a, "end": b, "repeats": False}
        data["fresh"] = [x for x in data.get("fresh", []) if x["at"] > now() - DAY] + [{"at": now(), "shoot": s}]
        data["shoots"] = sorted([x for x in data["shoots"] if x["id"] != s["id"]] + [s], key=lambda x: x["start"])
        data["busy"] = sorted(data["busy"] + [[a, b]])
    return True


def settle_wishes():
    """A booking that waited for Simon is confirmed as soon as the shoot is in the calendar."""
    ids = {s["id"] for s in data["shoots"]}
    for x in data.get("fresh", []):                    # booked a moment ago and not in the calendar's address yet
        if now() - x["at"] < HOUR and x["shoot"]["id"] not in ids:
            data["shoots"] = sorted(data["shoots"] + [x["shoot"]], key=lambda s: s["start"])
            data["busy"] = sorted(data["busy"] + [[x["shoot"]["start"], x["shoot"]["end"]]])
    data["fresh"] = [x for x in data.get("fresh", []) if now() - x["at"] < HOUR and x["shoot"]["id"] not in ids]
    for i, c in data["clients"].items():
        for w in list(c.get("wishes", [])):
            p = next((s for s in data["shoots"] if whose(s["who"]) == i and s["start"] < w["end"] and s["end"] > w["start"]), None)
            if p:
                c["wishes"].remove(w)
                if not w.get("ok") or abs(p["start"] - w["start"]) > 60:
                    c["mail"] = c.get("mail", []) + [confirmed(c, p["start"], p["end"])]
            elif w["end"] < now() if w.get("ok") else w["start"] < now():
                c["wishes"].remove(w)
                if w.get("ok"):                        # confirmed, but he never saved it in the calendar
                    log(i, "removed", "Confirmed shoot was never in the calendar: {}. Not counted".format(when_text(w["start"])), start=w["start"], end=w["end"], sid="booked-{}".format(int(w["start"])))
                    note("{}'s confirmed shoot on {} isn't in your calendar, so I didn't count it. If it happened, open {} in Sessions and tap Count it in the history.".format(c["name"], day_text(w["start"]), c["name"]))
            elif w.get("ok") and (now() - w["asked"] > DAY or w["start"] - now() < 26 * HOUR and now() - w["asked"] > 6 * HOUR) and MORNING[0] <= local(now()).hour < NIGHT:
                w["asked"] = now()
                note("{}, {} is confirmed but still not in your calendar. Tap here and then Save:\n{}".format(c["name"], wish_text(w), add_link(c, w["start"], w["end"])))


def tapped(i, q):
    """The client pressed Yes or No."""
    c = data["clients"][i]
    chat = str(((q.get("message") or {}).get("chat") or {}).get("id", ""))
    what, _, code = str(q.get("data", "")).partition(":")
    try:
        telegram(c["token"], "answerCallbackQuery", callback_query_id=q["id"])      # stops the little clock on the button
    except (Problem, ConnectionError):
        pass
    if chat == c["chat"] and what == "days":
        return show_days(i)
    if chat == c["chat"] and what in ("cal", "day", "time", "book"):
        # from the buttons under a normal message it opens as a new one, so the message stays
        own = str((q["message"].get("reply_markup") or {})).count("callback_data") and any(x in str(q["message"].get("reply_markup")) for x in ("'none'", "time:", "book:", "← "))
        return booking(i, what, code, q["message"].get("message_id") if own else None)
    if chat != c["chat"] or what not in ("yes", "no"):
        return
    with sending, lock:
        a = next((a for a in c.get("asks", {}).values() if a["code"] == code), None)
        if not a or a["answer"]:
            return
        a["answer"], when = what, a.get("when") or when_text(a["start"])
        note("{} confirmed the shoot: {}.".format(c["name"], when) if what == "yes" else
             "{} can't make the shoot: {}. It's still in your calendar, so move it or delete it. If you move it, I ask {} again.".format(c["name"], when, c["name"]))
        save()
    try:
        telegram(c["token"], "editMessageText", chat_id=c["chat"], message_id=a["message"], text=a["text"] + "\n\n" + ask_words(c)[what + "_after"])
    except (Problem, ConnectionError) as e:
        print("Answer:", e, flush=True)


def listen(i, offset, wait=25):
    """One round of listening for taps in one client's bot."""
    c = data["clients"][i]
    c["hook"] = bool((telegram(c["token"], "getWebhookInfo") or {}).get("url"))
    if c["hook"]:
        return offset
    for u in telegram(c["token"], "getUpdates", offset=offset, timeout=wait, allowed_updates=["callback_query", "message"]) or []:
        offset, m = u["update_id"] + 1, u.get("message") or {}
        try:
            if u.get("callback_query"):
                tapped(i, u["callback_query"])
            elif str((m.get("chat") or {}).get("id", "")) == c["chat"] and str(m.get("text", "")).split("@")[0].strip().lower() in ("/shoots", "/start", days_word(c).lower()):
                show_days(i)
            elif str((m.get("chat") or {}).get("id", "")) == c["chat"] and str(m.get("text", "")).split("@")[0].strip().lower() in ("/book", book_word(c).lower()):
                booking(i, "cal", "", None)
        except (Problem, ConnectionError) as e:        # one answer that didn't get through must not come again and again
            print("Answer:", e, flush=True)
    return offset


def ear(i):
    """Listens as long as the client is turned on."""
    offset, token, menu = 0, data["clients"][i]["token"], ""
    while data["clients"][i]["live"] and data["clients"][i]["token"] == token:
        try:
            c = data["clients"][i]
            want = [("shoots", days_word(c))] + ([("book", book_word(c))] if c.get("slots") else [])
            offset = listen(i, offset, 25 if menu == want else 0)
            if not c["hook"] and menu != want:         # the blue Menu button next to the message field
                telegram(token, "setMyCommands", commands=[{"command": a, "description": b} for a, b in want])
                menu = want
            pause = 30 if data["clients"][i]["hook"] else 0.5
        except Exception as e:
            print("Listen:", i, type(e).__name__, flush=True)
            pause = 20
        time.sleep(pause)
    ears.pop(i, None)


ears = {}


def ears_loop():
    while True:
        for i, c in list(data["clients"].items()):
            if c["live"] and i not in ears:
                ears[i] = threading.Thread(target=ear, args=(i,), daemon=True)
                ears[i].start()
        time.sleep(2)


def tell_reels(i):
    c, t = data["clients"][i], now()
    if not c["folder"]:
        return
    c["key"] = drive_key(c["folder"], c["key"])
    tree = drive_tree(c["key"], c["folder"])
    c["year"] = year_folder(tree, c["folder"])
    if c["files"] is None:                             # the first look: everything that is there now is old
        c["files"] = {f: sorted(x["files"]) for f, x in tree.items()}
        return
    new, more = [], []
    for f, x in tree.items():
        fresh = set(x["files"]) - set(c["files"].get(f, []))
        if fresh and t - max(x["files"][a] for a in fresh) >= QUIET:
            (more if c["files"].get(f) else new).append((f, x["name"]))
    if (new or more) and MORNING[0] <= local(t).hour < NIGHT:
        for a in range(0, len(new + more), 20):
            part = (new + more)[a:a + 20]
            deliver(c, reels_message(c, [f for f in part if f in new], [f for f in part if f in more]))
            for f, _ in part:
                c["files"][f] = sorted(set(c["files"].get(f, [])) | set(tree[f]["files"]))
            save()


def tick():
    for i, c in list(data["clients"].items()):
        if c.get("mail"):
            with sending:
                try_to(c, i, "mail", lambda: tell_mail(i))
    fresh = look_calendar()
    if fresh:
        care()
    look_writer()
    for i in list(data["clients"]):
        with sending:
            c = data["clients"].get(i)
            if not c:
                continue
            try_to(c, i, "reels", lambda: tell_reels(i))       # first, because it also finds the folder of the year
            if fresh:
                try_to(c, i, "balance", lambda: tell_balance(i))
                try_to(c, i, "ask", lambda: ask_shoots(i))


sending = threading.RLock()                            # so that a press on the page and a message never cross


def loop():
    while True:
        try:
            tick()
        except Exception as e:
            print("Round:", type(e).__name__, e, flush=True)
        # just after 9 pm and 9 am too, so that everything happens on time
        t = now()
        soon = min([clock_before(t + DAY, c) for c in (EVENING, MORNING)] + [ask_time(s) for s in list(data["shoots"]) if ask_time(s) > t]) + 5
        wake.wait(max(5, min(LOOK, soon - t if soon > t else LOOK)))
        wake.clear()


# ------------------------------------------------------------------ the page
def new_client(name):
    return {"name": name, "names": [plain(name)], "token": "", "bot": "", "chat": "", "person": "", "folder": "", "key": "", "hello": [], "lang": "ru", "live": False,
            "packs": [], "since": now(), "sessions": {}, "old": [], "files": None, "wait": {}, "bad": {}, "born": now()}


def client_name(text):
    name = " ".join(re.sub(r"[^\w '.-]", " ", str(text or "")).split())[:30]
    if not plain(name):
        raise Problem("Write the client's name, as it stands in your calendar.")
    return name


def number(v, low, high, what):
    if not re.fullmatch(r"\s*\d{1,3}\s*", str(v)) or not low <= int(v) <= high:
        raise Problem("{} must be a number from {} to {}.".format(what, low, high))
    return int(v)


def folder_id(text):
    m = re.search(r"folders/([\w-]{15,80})", text) or re.fullmatch(r"\s*([\w-]{15,80})\s*", text)
    if not m:
        raise Problem("That isn't the link of a Drive folder.")
    return m[1]


def set_bot(c, token, chat=None):
    if not re.fullmatch(r"\d{5,15}:[\w-]{30,60}", token):
        raise Problem("That doesn't look like a bot token.")
    if any(x is not c and x["token"] == token for x in data["clients"].values()):
        raise Problem("Another client already has this bot.")
    me = telegram(token, "getMe")
    if token != c["token"]:
        c["live"] = False
    c.update(token=token, bot=me.get("username", ""))
    if chat:
        c.update(chat=str(chat), person="")
        try:
            who = telegram(token, "getChat", chat_id=c["chat"])
            c["person"] = " ".join(x for x in (who.get("first_name"), who.get("last_name")) if x)[:40]
        except Problem as e:
            c["bad"]["balance"] = str(e)


def take_files(files):
    """The Sending_Bot files from PythonAnywhere and Google's key files. They are read, never run."""
    said, bad = [], []
    for f in files[:20]:
        name, text = str(f.get("name", ""))[:100], str(f.get("text", ""))
        try:
            if name.lower().endswith(".json"):
                k = json.loads(text)
                if not isinstance(k, dict) or k.get("type") != "service_account" or "PRIVATE KEY" not in str(k.get("private_key")) or "@" not in str(k.get("client_email")):
                    raise Problem("isn't a Google key")
                data["keys"][k["client_email"]] = k["private_key"]
                for old in [x for x in passes if x.startswith(k["client_email"])]:
                    passes.pop(old)
                data["writer_look"] = 0
                said.append("Google key")
            elif name.lower().endswith(".py"):
                found = {}
                for n in ast.parse(text).body:
                    if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                        try:
                            found[n.targets[0].id] = ast.literal_eval(n.value)
                        except ValueError:
                            pass
                token = str(found.get("TELEGRAM_TOKEN") or found.get("BOT_TOKEN") or "")
                folder = next((str(v) for k, v in found.items() if k.endswith("FOLDER_ID")), "")
                who = re.search(r"bot[_ -]+([^\W\d_]+)", name, re.I)
                if not token or not who:
                    raise Problem("has no bot in it")
                who = client_name(who[1].capitalize())
                i = whose(who) or plain(who)
                c = data["clients"].get(i) or new_client(who)
                set_bot(c, token, found.get("CHAT_ID"))
                if folder and folder != c["folder"]:
                    c.update(folder=folder_id(folder), files=None, key="", year=None)
                if isinstance(found.get("greetings"), list):
                    c["hello"] = [str(g)[:300] for g in found["greetings"]][:200]
                    data["clients"][i] = c
                said.append(c["name"])
            else:
                raise Problem("isn't a .py or .json file")
        except Problem as e:
            bad.append("{} {}".format(name, e))
        except (ValueError, SyntaxError, TypeError):
            bad.append("{} can't be read".format(name))
    for c in data["clients"].values():
        c["wait"] = {}
    if bad:
        save()
        raise Problem("{}{}.".format("Added: " + ", ".join(said) + ". But " if said else "", "; ".join(bad)))


HOME_ONLY = {"files", "calendar", "bot", "folder"}
CHAT = {"state", "pack", "left", "report"}


def act(action, v, home=False, chat=False):
    v = v if isinstance(v, dict) else {}
    if action in HOME_ONLY and not home:
        raise Problem("Keys and addresses can only be changed at home, not in Telegram.")
    if chat and action not in CHAT:
        raise Problem("The chat can only look, add a pack and correct a number. The rest is on the Sessions page.")
    with sending, lock:
        i = str(v.get("id", ""))
        if chat and i not in data["clients"]:
            i = whose(i) or i
        c = data["clients"].get(i)
        if action == "state":
            return state()
        if action == "report":
            report()
            save()
            return state()
        if action == "files":
            take_files([f for f in v.get("files") or [] if isinstance(f, dict)])
        elif action == "calendar":
            url = str(v.get("url", "")).strip()
            if "/public/" in url:
                raise Problem("That's the public address. You need the secret address, further down on the same page.")
            if not CALENDAR.fullmatch(url):
                raise Problem("That isn't the secret address in iCal format. It ends with basic.ics.")
            try:
                shoots, busy = read_calendar(fetch(url).decode("utf-8", "replace"))
            except (OSError, ValueError):
                raise Problem("Google doesn't answer to this address. Copy it again.")
            data.update(calendar=url, shoots=[s for s in shoots if s["end"] > now() - 60 * DAY], busy=busy, looked=now(), trouble="", writer_look=0)
        elif action == "add":
            name = client_name(v.get("name"))
            if whose(name):
                raise Problem("{} is already here.".format(name))
            size = number(v.get("size"), 1, 100, "The pack")
            left = number(v.get("left"), 0, size, "Left")
            c = data["clients"][plain(name)] = new_client(name)
            c["packs"] = [{"size": size, "used": size - left, "at": now()}]
            log(plain(name), "set", "Started with {} of {} left".format(left, size))
        elif action == "alias":
            if not c:
                raise Problem("This client isn't here any more.")
            name = plain(str(v.get("who", "")))
            if name and not whose(name):
                c["names"].append(name)
                count()
        elif not c:
            raise Problem("There is no client with that name.")
        elif action == "pack":
            size = number(v.get("size"), 1, 100, "The pack")
            if not c["packs"]:
                c["since"] = now()
            c["packs"].append({"size": size, "used": 0, "at": now()})
            log(i, "pack", "Paid, new pack of {}".format(size), size)
            if v.get("tell") in (True, "1") and c["token"] and c["chat"]:
                c["mail"] = c.get("mail", []) + [pack_message(c, i, size)]
                c["wait"].pop("mail", None)
        elif action == "left":                         # his number is right as of now. Older shoots are not counted again
            size = number(v.get("size", balance(c)["size"]), 1, 100, "The pack")
            left = number(v.get("left"), 0, size, "Left")
            c["old"] = (c["old"] + [{"start": x["start"]} for x in c["sessions"].values()])[-100:]
            c.update(packs=[{"size": size, "used": size - left, "at": now()}], sessions={}, since=now())
            log(i, "set", "You set the number: {} of {} left".format(left, size))
        elif action == "live":
            if v.get("on") and not (c["token"] and c["chat"]):
                raise Problem("{} has no bot yet.".format(c["name"]))
            if v.get("on") and not c["packs"]:
                raise Problem("First enter how many sessions {} has left.".format(c["name"]))
            if v.get("on"):
                c["hook"] = bool((telegram(c["token"], "getWebhookInfo") or {}).get("url"))
                c["asks"] = {k: a for k, a in c.get("asks", {}).items() if a["answer"] != "test"}
            c["live"] = v.get("on") is True
        elif action == "unhook":                       # his yes: from now on the taps come here
            telegram(c["token"], "deleteWebhook")
            c["hook"] = False
            c["wait"].pop("ask", None)
        elif action == "pair":
            c["pair"] = v.get("on") is True
        elif action == "slots":
            c["slots"] = read_slots(v.get("slots", "")) if v.get("on") is not False else []
            data["writer_look"] = 0
        elif action == "confirm":
            w = next((w for w in c.get("wishes", []) if str(int(w["start"])) == str(v.get("code"))), None)
            if not w:
                raise Problem("This request isn't here any more. It may already be in your calendar.")
            confirm(c, i, w)
            c["wait"].pop("mail", None)
        elif action == "writer":
            data["writer_look"] = 0
            look_writer()
            if not data["writer"]:
                raise Problem("I can't add to your calendar yet. " + ("Google may need a minute after you share it." if data["keys"] else "The calendar key is missing."))
            for k, x in data["clients"].items():       # what he has confirmed already goes in now
                for w in [w for w in x.get("wishes", []) if w.get("ok")]:
                    confirm(x, k, w)
        elif action == "decline":
            for w in [w for w in c.get("wishes", []) if str(int(w["start"])) == str(v.get("code"))]:
                c["wishes"].remove(w)
                log(i, "declined", "You said no to {}".format(wish_text(w)), start=w["start"])
                c["mail"] = c.get("mail", []) + [("That time doesn't work: {}, {}. Please choose another one." if c["lang"] == "en" else "Это время не подходит: {}, {}. Выбери, пожалуйста, другое.").format(day_text(w["start"]) if c["lang"] == "en" else ru_day(w["start"]), span(c, w["start"], w["end"]))]
        elif action == "remind":
            c["remind"] = v.get("on") is True
        elif action == "happened":
            for a in c.get("asks", {}).values():
                if a["code"] == str(v.get("code")):
                    a["answer"] = "yes"
            count()
        elif action == "keep":                         # it did happen, whatever the calendar says
            h = next((h for h in history if h["n"] == str(v.get("code")) and h["id"] == i and h.get("sid")), None)
            if not h or h["sid"] in counted_ids(c) or h["at"] < c["since"]:
                raise Problem("This shoot is already in the number.")
            c["sessions"][h["sid"]] = {"start": h["start"], "end": h["end"], "counted": now(), "told": bool(h.get("told")), "ids": [h["sid"]], "kept": True}
            log(i, "kept", "Shoot on {} counted, you said it happened".format(day_text(h["start"])), -1, start=h["start"], sid=h["sid"])
        elif action == "lang":
            c["lang"] = "en" if v.get("lang") == "en" else "ru"
        elif action == "bot":
            set_bot(c, str(v.get("token", "")).strip())
            c.update(chat="", person="", live=False)
        elif action == "find":
            if not c["token"]:
                raise Problem("Add the bot first.")
            people = {}
            for u in telegram(c["token"], "getUpdates", timeout=0, allowed_updates=["message"]) or []:
                x = (u.get("message") or {}).get("chat") or {}
                if x.get("type") == "private":
                    people[str(x["id"])] = " ".join(y for y in (x.get("first_name"), x.get("last_name")) if y)[:40]
            if not people:
                raise Problem("Nobody has written to @{} yet. Ask {} to press Start there, then try again.".format(c["bot"], c["name"]))
            if len(people) > 1 and str(v.get("chat")) not in people:
                return dict(state(), people=[{"chat": a, "name": b} for a, b in people.items()])
            chosen = str(v.get("chat")) if str(v.get("chat")) in people else next(iter(people))
            c.update(chat=chosen, person=people[chosen], bad={})
        elif action == "folder":
            c.update(folder=folder_id(str(v.get("link", ""))), files=None, key="", wait={}, year=None)
        elif action == "off":                          # nothing is lost, he can come back
            c.update(live=False, hidden=v.get("on") is not True)
        else:
            raise Problem("I don't know that button.")
        save()
        if action in ("add", "pack", "left", "keep", "files", "bot", "calendar"):
            copy()
            save()
        wake.set()
        return state()


def state():
    """What the page shows. No keys, no tokens."""
    t, clients = now(), []
    for i, c in sorted(data["clients"].items(), key=lambda x: x[1]["born"]):
        mine, have = projects(i), counted_ids(c)
        next_ = next((p for p in mine if p["end"] > t), None)
        past = [p for p in mine if c["packs"] and c["since"] < p["end"] <= t and not have & set(p["ids"]) and not p["repeats"]]
        nos = [p for p in past if answer_of(c, p) == "no"]
        waits = [p for p in past if p not in nos]
        clients.append(dict(balance(c), id=i, name=c["name"], setup=not c["packs"], text=left_text(c), live=c["live"], hidden=bool(c.get("hidden")), lang=c["lang"], bot=c["bot"], chat=bool(c["chat"]), person=c["person"],
                            folder=bool(c["folder"]), folder_ok=c["files"] is not None, next=whens(next_) if next_ else "", pair=bool(c.get("pair")), slots=", ".join("{} to {}".format(*(clock_text(x) for x in slot_time(local(t).date(), z))) for z in c.get("slots") or []), book_word=book_word(c),
                            wishes=[{"when": wish_text(w), "code": str(int(w["start"])), "ok": bool(w.get("ok"))} for w in c.get("wishes", [])], tonight=bool(waits), answer=answer_of(c, next_) if next_ else "", hook=c["live"] and bool(c.get("hook")), remind=c.get("remind", True),
                            nos=[{"when": whens(s), "code": c["asks"][ask_key(s)]["code"]} for s in nos],
                            ask=ask_message(c, next_ or {"start": t + DAY, "parts": [{"start": t + DAY}]}), ask_keys=[ask_words(c)["yes"], ask_words(c)["no"]], days=days_message(c, i), days_word=days_word(c),
                            past=[{"at": day_text(h["at"]), "text": h["text"], "left": h["left"], "code": h["n"] if h["what"] in ("removed", "back") and h["start"] < t and h["at"] > t - 45 * DAY and h["at"] >= c["since"] and h["sid"] not in have else ""}
                                  for h in [h for h in history if h["id"] == i][:-41:-1]],
                            message=balance_message(c) if c["packs"] and balance(c)["left"] >= 0 else "", link=all_videos(c)[0], renew={n: pack_message(dict(c, packs=c["packs"] + [{"size": n, "used": 0}]), i, n) for n in range(1, 13)} if c["bot"] and c["packs"] else {}, bad=[b[0].upper() + b[1:] for b in c["bad"].values()]))
    other = {}
    for s in data["shoots"]:
        if not whose(s["who"]) and s["end"] > t - 14 * DAY:
            other.setdefault(plain(s["who"]), {"who": s["who"], "when": when_text(s["start"]), "maybe": maybe(s["who"])})
    coming = []
    for i, c in data["clients"].items():
        for p in projects(i) if not c.get("hidden") else []:
            if p["end"] > t:
                asks = c.get("remind", True) and c["token"] and c["packs"] and t < ask_time(p)
                coming.append((p["start"], {"id": i, "name": c["name"], "when": whens(p), "answer": answer_of(c, p), "asks": day_text(ask_time(p)).split(", ")[1] if asks else ""}))
    coming = [x for _, x in sorted(coming, key=lambda x: x[0])[:6]]
    bad = check()
    return {"check": bad, "copied": data["copied"], "coming": coming, "clients": clients, "calendar": bool(data["calendar"]), "trouble": data["trouble"], "keys": len(data["keys"]), "writes": bool(data["writer"]), "mails": sorted(data["keys"], key=lambda m: "calendar" not in m)[:1] if any("calendar" in m for m in data["keys"]) else [], "looked": data["looked"], "now": t, "other": list(other.values())[:12]}


ACTIONS = """state, no value: all clients, sessions left, last and next shoots
pack, {"id": client name, "size": 8, "tell": false}: the client paid for another pack. tell true also sends the client a message, only when he asks for that
left, {"id": client name, "size": 8, "left": 3}: correct the number, as of now
report, no value: sends him the weekly report right now, with the whole history as a file"""


def summary():
    on = [c for c in data["clients"].values() if c["packs"] and not c.get("hidden")]
    low = [c["name"] for c in on if balance(c)["left"] < 2]
    soon = next(((c, s) for i, c in data["clients"].items() for s in projects(i) if s["start"] > now() and s["start"] - now() < DAY + 2 * HOUR and answer_of(c, s) in ("yes", "no", "wait")), None)
    answer = "{} {}".format(soon[0]["name"], {"yes": "confirmed, " + clock_text(soon[1]["start"]), "no": "can't make it", "wait": "hasn't answered"}[answer_of(*soon)]) if soon else ""
    line = "Set it up" if not on or not data["calendar"] else "Calendar problem" if data["trouble"] and now() - data["looked"] > 6 * HOUR else answer if answer else \
        (low[0] if len(low) == 1 else "{} clients".format(len(low))) + " almost done" if low else "sessions left"
    return {"line": line, "big": str(sum(max(0, balance(c)["left"]) for c in on)) if on else "", "ok": True, "inside": True, "piece": "calendar", "notes": data["notes"][:5], "actions": ACTIONS}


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
        if self.headers.get("x-home") != "1" or self.headers.get("host", "").split(":")[0] not in ("127.0.0.1", "localhost"):
            return self.reply({"error": "no"}, 403)
        try:
            q = json.loads(self.rfile.read(min(int(self.headers.get("content-length", 0)), 3_000_000)) or b"{}")
            if self.path == "/api/told":
                with lock:
                    data["notes"] = [n for n in data["notes"] if n["id"] not in (q.get("ids") or [])]
                    save()
                return self.reply({"ok": True})
            if self.path == "/api/file":               # the file that belongs to a report
                with lock:
                    return self.reply({"text": report_file()})
            if self.path != "/api/app":
                return self.reply({"error": "not found"}, 404)
            if q.get("open"):
                with open(os.path.join(HERE, "page.html"), encoding="utf-8") as f:
                    return self.reply({"html": f.read()})
            self.reply({"out": dict(act(str(q.get("action", "")), q.get("value"), q.get("home") is True, q.get("chat") is True), home=q.get("home") is True)})
        except (Problem, ConnectionError) as e:
            text = str(e)
            self.reply({"error": text[:1].upper() + text[1:] + ("" if text.endswith(".") else ".")})
        except Exception as e:
            print("Page:", type(e).__name__, flush=True)
            self.reply({"error": "Something went wrong. Try again."})


def main():
    os.umask(0o077)
    load()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Page)
    threading.Thread(target=loop, daemon=True).start()
    threading.Thread(target=ears_loop, daemon=True).start()
    print("Sessions is running", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
