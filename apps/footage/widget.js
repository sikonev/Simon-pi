// Footage widget. Paste this into Scriptable, then add a Scriptable widget to the Home Screen.
// Large and medium show your footage. Small shows how the Pi is doing (write "space" as its Parameter for free space).
// The key only opens this picture. It can't start, change or read anything else.
const URL_ = "@@URL@@/app", KEY = "@@KEY@@", BOT = "@@BOT@@"
const family = config.widgetFamily || "large"
const kind = family === "small" && args.widgetParameter !== "space" ? "pi" : "footage"
const s = Device.screenSize(), h = Math.max(s.width, s.height)
const sizes = [[956, 364, 382, 170], [926, 364, 382, 170], [912, 364, 382, 170], [896, 360, 379, 169], [874, 338, 354, 158], [844, 338, 354, 158], [812, 329, 345, 155], [667, 321, 324, 148], [0, 292, 311, 141]]
const [, wide, tall, small] = sizes.find(x => h >= x[0])
const size = family === "small" ? [small, small] : family === "medium" ? [wide, small] : [wide, tall]
const fm = FileManager.local(), file = fm.joinPath(fm.documentsDirectory(), kind + "-" + family + ".png")
let img = null, say = ""
try {
  const r = new Request(URL_)
  r.method = "POST"
  r.timeoutInterval = 20
  r.headers = { "content-type": "application/json" }
  r.body = JSON.stringify({ init: "widget=" + KEY + "&hash=", path: "widget", data: { kind, family, w: size[0], h: size[1] } })
  const a = await r.loadJSON()
  if (a.png) {
    const d = Data.fromBase64String(a.png)
    img = Image.fromData(d)
    fm.write(file, d)
  } else say = a.error === "owner" ? "This key is old. Copy the script again." : "Your Pi isn't answering."
} catch (e) { say = "No connection." }
if (!img && fm.fileExists(file)) img = fm.readImage(file)
const w = new ListWidget()
w.backgroundColor = kind === "pi" ? Color.white() : Color.black()
if (img) w.backgroundImage = img
else { const t = w.addText(say); t.textColor = kind === "pi" ? Color.black() : Color.white(); t.font = Font.systemFont(14) }
w.url = BOT
w.refreshAfterDate = new Date(Date.now() + 15 * 60000)
Script.setWidget(w)
if (!config.runsInWidget) await w.presentLarge()
Script.complete()
