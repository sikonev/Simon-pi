# Simon Pi

The apps on my Raspberry Pi.

| Folder | What it is |
|---|---|
| `apps/home` | Dailies, the main dashboard. New small apps are made in its chat and stay on the Pi. |
| `apps/footage` | Copies footage from Dropbox to the SSD and the NAS. It only copies. |
| `apps/sessions` | Counts shoots from the calendar for each client, sends clients their balance and new reels, lets them book free times, and keeps a history with a weekly report. |
| `apps/downloads` | Takes links and shows how the browser on the Pi downloads them to the SSD. It can't write to the SSD itself. |
| `apps/system` | The app manager. Installs apps and updates, only after a yes. |

`setup/downloads` makes `Pi Downloads.command`, which is opened once on the Mac: the browser, its helper, and the folder in Finder (`bash setup/downloads/build.sh "Pi Downloads.command"`).

`pi.json` lists the versions and the fingerprint of every file. The Pi reads it every 10 minutes, and installs nothing by itself.

To publish a change: raise `version` and write `news` in the app's `app.json`, run `python3 publish.py`, commit and push.

Fonts: DM Sans, DM Serif Display and the others here are under the SIL Open Font License.
