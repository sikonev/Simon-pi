"""
The ad blocker's tile and page. AdGuard Home runs next to the dashboard on this Pi.
This reads its numbers and can pause it. It doesn't change anything else in it.
"""
import base64, json, os, time, urllib.error, urllib.request

ADDRESS = os.environ.get("HOME_ADBLOCK", "http://127.0.0.1:3000")
direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Problem(Exception):
    pass


def short(n):
    return "{:,}".format(n) if n < 100000 else "{:.0f}K".format(n / 1000) if n < 10 ** 6 else "{:.1f}M".format(n / 10 ** 6)


class AdBlock:
    def __init__(self, memory):
        self.m, self.tile, self.bad = memory, None, 0

    def ask(self, path, body=None, login=None):
        login = login or self.m.get("adblock_login")
        q = urllib.request.Request(ADDRESS + "/control/" + path, None if body is None else json.dumps(body).encode(),
                                   {"content-type": "application/json", "authorization": "Basic " + base64.b64encode(login.encode()).decode()})
        try:
            with direct.open(q, timeout=10) as r:
                got = r.read(3_000_000)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise PermissionError
            raise Problem("Too many tries. Wait 15 minutes and try again." if e.code == 429 else "The ad blocker said no. Try again.")
        except OSError:
            raise ConnectionError
        try:
            return json.loads(got) if got.strip() not in (b"", b"OK") else {}
        except ValueError:
            raise Problem("The ad blocker gave a strange answer.")

    def there(self):
        """Is it installed? Without the password it answers 401."""
        try:
            direct.open(ADDRESS + "/control/status", timeout=5).close()
        except urllib.error.HTTPError as e:
            return e.code == 401
        except OSError:
            pass
        return False

    # ---- the tile
    def look(self):
        """Every 20 seconds. A wrong password is tried once and then forgotten, so that it doesn't lock itself out."""
        if not self.m.get("adblock_login"):
            self.tile = {"line": "Connect it", "big": "", "ok": True, "v": 0} if self.there() else None
            return
        try:
            s, n = self.ask("status"), self.ask("stats")
            left = s.get("protection_disabled_duration") or 0
            on = s.get("protection_enabled") is True
            self.bad = 0
            self.tile = {"line": "blocked in 24 hours" if on else "Paused, {} min left".format(-(-left // 60000)) if left else "Turned off", "big": short(blocked(n)) if on else "", "ok": True, "v": str(s.get("version", ""))[:20]}
        except PermissionError:
            self.m.set("adblock_login", "")
            self.tile = {"line": "Needs its password", "big": "", "ok": True, "v": 0}
        except (ConnectionError, Problem, KeyError, TypeError, ValueError):
            self.bad += 1
            if self.bad >= 3 or not self.tile:
                self.tile = {"line": "Not answering" if self.bad >= 3 else "Starting", "big": "", "ok": self.bad < 3, "v": (self.tile or {}).get("v", 0)}

    def entry(self):
        return [dict(self.tile, id="adblock", title="Ad blocker", about="Blocks ads on the devices that use this Pi", piece="bars", inside=True)] if self.tile else []

    # ---- the page and the chat
    def state(self):
        if not self.m.get("adblock_login"):
            return {"login": False}
        s, n, c = self.ask("status"), self.ask("stats"), self.ask("clients")
        names = {x.get("ip"): x.get("name") for x in c.get("auto_clients") or []}
        for x in c.get("clients") or []:
            names.update({i: x.get("name") for i in x.get("ids") or []})
        rows = lambda key: [(k, v) for x in n.get(key) or [] for k, v in x.items()]
        own = {"127.0.0.1", "::1"} | {str(a).rsplit(":", 1)[0] for a in s.get("dns_addresses") or []}
        steps = [int(x) for x in n.get("blocked_filtering") or []][-24:]
        total, stopped = int(n.get("num_dns_queries") or 0), blocked(n)
        return {"login": True, "on": s.get("protection_enabled") is True, "left": int(s.get("protection_disabled_duration") or 0) // 1000, "total": total, "blocked": stopped,
                "percent": round(100 * stopped / total) if total else 0, "steps": steps if n.get("time_units") == "hours" else [],
                "top": rows("top_blocked_domains")[:5], "devices": [(tidy(names.get(ip)) or ip, k) for ip, k in rows("top_clients") if ip not in own][:8]}

    def pause(self, minutes):
        minutes = max(0, min(180, int(minutes or 0)))
        self.ask("protection", {"enabled": not minutes, "duration": minutes * 60000})
        self.look()

    def call(self, action, value, home):
        try:
            if action == "login":
                if not home:
                    raise Problem("Enter the password at home, not in Telegram.")
                login = "simon:" + str(value or "")
                try:
                    self.ask("status", login=login)
                except PermissionError:
                    raise Problem("That password isn't right. It's the one for the ad blocker's own page.")
                self.m.set("adblock_login", login)
                self.look()
            elif action == "pause":
                self.pause(value)
            elif action != "state":
                raise Problem("I don't know that button.")
            return {"out": dict(self.state(), home=home, now=time.time())}
        except PermissionError:
            self.m.set("adblock_login", "")
            return {"out": {"login": False, "home": home}}
        except ConnectionError:
            return {"error": "The ad blocker isn't answering. It starts again by itself, try in a moment."}
        except Problem as e:
            return {"error": str(e)}

    def chat(self, i):
        """For the assistant: look, pause or turn on again."""
        if not self.m.get("adblock_login"):
            return "The ad blocker isn't connected to the dashboard. He opens its tile at home and enters its password."
        what = i.get("do")
        try:
            if what in ("pause", "resume"):
                self.pause((i.get("minutes") or 10) if what == "pause" else 0)
            return json.dumps(self.state(), ensure_ascii=False)
        except PermissionError:
            return "The saved password doesn't work any more. He opens the tile at home and enters it again."
        except ConnectionError:
            return "The ad blocker isn't answering."
        except Problem as e:
            return str(e)


def blocked(n):
    return sum(int(n.get(k) or 0) for k in ("num_blocked_filtering", "num_replaced_safebrowsing", "num_replaced_parental"))


def tidy(name):
    return str(name or "").removesuffix(".").removesuffix(".attlocal.net")[:40]


PAGE = """<style>
.h{display:flex;gap:3px;height:56px;align-items:flex-end;margin:18px 0 22px}.h i{flex:1;background:var(--main);min-height:3px;border-radius:3px}.h i.no{background:rgba(var(--t),.12)}
.row span:first-child{overflow-wrap:anywhere}.row span:last-child{font-variant-numeric:tabular-nums;color:var(--dim)}.go{display:flex;gap:10px;flex-wrap:wrap;margin-top:14px}#e{color:var(--bad);font-weight:600;margin-top:14px}
</style><div id="p"><p class="soft">Looking</p></div><p id="e" role="alert" hidden></p>
<script>
const $=i=>document.getElementById(i),esc=t=>String(t??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])),n=x=>Number(x).toLocaleString('en-US');
let busy=false,was='';
function draw(s){const k=JSON.stringify({...s,now:0,left:s.left?1:0});
 if(!s.login){if(was==='login')return;was='login';$('p').innerHTML=s.home?`<h1>Connect it once</h1><p>Enter the password you chose for the ad blocker's own page. It stays on this Pi.</p><form id="f"><label>Password<input id="w" type="password" autocomplete="off"></label><button>Connect</button></form>`:`<h1>Connect it at home</h1><p>Open this page at home in the browser, and enter the ad blocker's password there once.</p>`;return}
 if(k===was)return;was=k;const m=Math.max(1,...s.steps),t=s.left?new Date(Date.now()+s.left*1000).toLocaleTimeString('en-US',{hour:'numeric',minute:'2-digit'}):'';
 const list=(h,a)=>a.length?`<h2>${h}</h2><div class="list">${a.map(x=>`<div class="row"><span>${esc(x[0])}</span><span>${n(x[1])}</span></div>`).join('')}</div>`:'';
 $('p').innerHTML=`<div class="big">${n(s.blocked)}</div><p>ads and trackers blocked in the last 24 hours. That's ${s.percent}% of ${n(s.total)} lookups.</p>
 ${s.steps.length?`<div class="h" role="img" aria-label="Blocked in each of the last 24 hours">${s.steps.map(v=>v?`<i style="height:${Math.max(6,100*v/m)}%"></i>`:'<i class="no"></i>').join('')}</div>`:''}
 <div class="card">${s.on?`<b>Is a site broken?</b><p class="soft" style="margin:2px 0 0">Pause the blocker and load it again.</p><div class="go"><button class="plain" data-m="10">Pause 10 min</button><button class="plain" data-m="60">Pause 1 hour</button></div>`:`<b>${t?'Paused until '+t:'Turned off'}</b><p class="soft" style="margin:2px 0 0">Ads are not blocked now.</p><div class="go"><button data-m="0">Turn it on</button></div>`}</div>
 ${list('Blocked most',s.top)}${list('Lookups by device',s.devices)}<p class="soft">To unblock one site for good, open simon-pi.local:3000 at home.</p>`}
async function go(a,v){busy=true;try{draw(await api(a,v));$('e').hidden=true}catch(x){$('e').textContent=x.message;$('e').hidden=false;if(was==='')$('p').innerHTML=''}busy=false}
document.addEventListener('click',e=>{const b=e.target.closest('[data-m]');if(b&&!busy){b.disabled=true;go('pause',+b.dataset.m).then(()=>{b.disabled=false})}});
document.addEventListener('submit',e=>{e.preventDefault();const v=$('w').value;if(v&&!busy)go('login',v)});
go('state');setInterval(()=>{if(!document.hidden&&!busy&&was!=='login')go('state')},15000);
</script>"""
