# simon-pi

The apps that run on my Raspberry Pi. The Pi reads `apps.json`, tells me in Telegram when there is something new, and installs it only after I say yes.

| App | What it does |
|---|---|
| `apps/footage` | Copies footage from Dropbox to an editing SSD and a NAS archive, makes ProRes LT versions, and answers in Telegram. It only copies. It can't delete, move or overwrite files. |

## Adding or changing an app
1. Each app has its own folder in `apps/`, with an `app.json` (title, about, version, news, main file).
2. Raise the version, then run `python3 publish.py`. It writes the fingerprint of every file into `apps.json`.
3. The Pi checks each file against its fingerprint. If a new version doesn't start, the old one comes back.

No passwords, keys, client names or footage belong in here. Those stay on the Pi.

## Fonts
DM Serif Display and Inter, both under the SIL Open Font License 1.1.
