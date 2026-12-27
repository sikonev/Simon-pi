#!/usr/bin/env python3
"""Run after changing an app: python3 publish.py. Writes the fingerprints of all files into apps.json."""
import hashlib, json, os
here = os.path.dirname(os.path.abspath(__file__))
apps = {}
for name in sorted(os.listdir(os.path.join(here, "apps"))):
    top = os.path.join(here, "apps", name)
    app = json.load(open(os.path.join(top, "app.json")))
    app["files"] = {f: hashlib.sha256(open(os.path.join(top, f), "rb").read()).hexdigest() for f in sorted(os.listdir(top)) if f != "app.json" and os.path.isfile(os.path.join(top, f))}
    apps[name] = app
json.dump(apps, open(os.path.join(here, "apps.json"), "w"), indent=1)
print({n: a["version"] for n, a in apps.items()})
