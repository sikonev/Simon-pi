"""Draws the iPhone widget as a picture, so it looks the same everywhere. Only drawing, no access to files."""
import io, os

HERE = os.path.dirname(os.path.abspath(__file__))
RED, WHITE, DIM, LINE = "#ff4430", "#ffffff", "#b3adab", "#3a3635"


def draw(family, width, height, data, scale=3):
    from PIL import Image, ImageDraw, ImageFont
    S = scale
    img = Image.new("RGB", (width * S, height * S), "#000000")
    d = ImageDraw.Draw(img)
    fonts = {}

    def font(name, size):
        key = (name, size)
        if key not in fonts:
            fonts[key] = ImageFont.truetype(os.path.join(HERE, name + ".ttf"), round(size * S))
        return fonts[key]

    def text(x, y, words, name="sans", size=12, color=DIM, right=False, room=None):
        """y is the base line. Long words end with three dots."""
        f = font(name, size)
        if room and f.getlength(words) > room * S:
            while words and f.getlength(words.rstrip(" ,") + "…") > room * S:
                words = words[:-1]
            words = words.rstrip(" ,") + "…"
        d.text((round(x * S), round(y * S)), words, font=f, fill=color, anchor="rs" if right else "ls")
        return f.getlength(words) / S

    def bar(x, y, w, part, h=5):
        d.rectangle([round(x * S), round(y * S), round((x + w) * S) - 1, round((y + h) * S) - 1], fill=LINE)
        if part:
            d.rectangle([round(x * S), round(y * S), round((x + w * min(1, part)) * S) - 1, round((y + h) * S) - 1], fill=RED)

    pad = 20 if family != "small" else 16
    inner = width - 2 * pad
    if family == "small":
        step = (height - 2 * pad + 14) / 3
        for i, r in enumerate(data["rooms"]):
            y = pad + i * step
            text(pad, y + 17, r["name"])
            text(width - pad, y + 18, (r["num"] + " " + r["unit"]).strip(), "serif-italic", 21, RED, right=True)
            bar(pad, y + 25, inner, r["used"])
    else:
        gap = 16
        col = (inner - 2 * gap) / 3
        top = pad if family == "large" else pad - 4
        for i, r in enumerate(data["rooms"]):
            x = pad + i * (col + gap)
            text(x, top + 10, r["name"])
            text(x - 1, top + 47, r["num"], "serif-italic", 38, RED)
            text(x, top + 65, (r["unit"] + " free").strip() if r["unit"] else "no answer")
            bar(x, top + 75, col, r["used"])
        if family == "medium":
            used = text(pad, height - pad + 3, data["line"], "sans", 12.5, WHITE, room=inner * .68)
            text(width - pad, height - pad + 3, data["count"], "sans", 12, right=True, room=inner - used - 10)
        else:
            y = top + 105
            if data["clear"]:
                text(pad, y, data["clear"], "sans", 13, WHITE, room=inner)
                y += 17
            else:
                y -= 8
            foot = height - pad - 26
            d.rectangle([pad * S, round(y * S), (width - pad) * S - 1, round(y * S) + S - 1], fill="#2c2a2a")
            text(pad, y + 34, data["title"], "serif", 22, WHITE)
            if data["when"]:
                text(width - pad, y + 34, data["when"], "serif-italic", 20, RED, right=True)
            y += 46
            fit = max(1, int((foot - y) // 40))
            for k, (a, b) in enumerate(data["rows"][:fit]):
                text(pad, y + 15 + k * 40, a, "sans-bold", 15, WHITE, room=inner)
                if b:
                    text(pad, y + 31 + k * 40, b, "sans", 12, room=inner)
            if not data["rows"]:
                text(pad, y + 14, data["empty"], "sans", 13, room=inner)
            d.rectangle([pad * S, round(foot * S), (width - pad) * S - 1, round(foot * S) + S - 1], fill="#2c2a2a")
            more = len(data["rows"]) - fit
            right = text(width - pad, height - pad, data["time"], "sans", 12, right=True)
            text(pad, height - pad, "{} more. ".format(more) * (more > 0) + data["next"], "sans", 12, room=inner - right - 12)
    out = io.BytesIO()
    img.quantize(64).save(out, "PNG")
    return out.getvalue()


def draw_pi(width, height, h, scale=3):
    """The small one about the Pi itself: white, with the last two hours as bars."""
    from PIL import Image, ImageDraw, ImageFont
    S, pad = scale, 16
    img = Image.new("RGB", (width * S, height * S), "#ffffff")
    d = ImageDraw.Draw(img)
    f = lambda name, size: ImageFont.truetype(os.path.join(HERE, name + ".ttf"), round(size * S))
    ink, soft, red = "#000000", "#6b6563", "#d22a1a"
    hot = (h["heat"] or 0) >= 75
    d.text((pad * S, 32 * S), "Pi", font=f("serif", 22), fill=ink, anchor="ls")
    if h["heat"]:
        d.text(((width - pad) * S, 32 * S), "{}°C".format(h["heat"]), font=f("sans-bold", 14), fill=red if hot else ink, anchor="rs")
    steps = ([None] * 24 + h["steps"])[-24:]
    top, foot, w = 46, height - 60, (width - 2 * pad) / 24
    for i, v in enumerate(steps):
        x = (pad + i * w) * S
        tall = max(2, (foot - top) * min(100, v) / 100) if v is not None else 2
        d.rectangle([round(x), round((foot - tall) * S), round(x + w * S * .68), round(foot * S)], fill="#dcd8d6" if v is None else red if i == 23 else ink)
    num = "{}%".format(h["cpu"] if h["cpu"] is not None else 0)
    big = f("serif-italic", 30)
    d.text((pad * S, (height - 29) * S), num, font=big, fill=red, anchor="ls")
    d.text(((pad + 6) * S + big.getlength(num), (height - 29) * S), "busy", font=f("sans", 12), fill=soft, anchor="ls")
    low = "Memory {}%".format(round(100 * h["mem"][0] / h["mem"][1])) if h["mem"][1] else ""
    d.text((pad * S, (height - 12) * S), low, font=f("sans", 11), fill=soft, anchor="ls")
    d.text(((width - pad) * S, (height - 12) * S), "up " + h["up"], font=f("sans", 11), fill=soft, anchor="rs")
    out = io.BytesIO()
    img.quantize(64).save(out, "PNG")
    return out.getvalue()
