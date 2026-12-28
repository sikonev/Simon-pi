"""The small iPhone widget: how the Pi is doing. Sky by day, deep blue by night."""
import io, os

HERE = os.path.dirname(os.path.abspath(__file__))
DAY = (("#dce8f8", "#f1f4fa", "#e6edf8"), ((.30, .02, .9, .34, "#9cc6f2", .9), (1.0, .42, .7, .34, "#86b9f0", .75), (.05, 1.0, .9, .3, "#a9cdf4", .7), (.45, .66, .7, .3, "#ffffff", .9)), "#0a0a0a", "#3a4250", "#c4301c", "#c9d3e2")
NIGHT = (("#06206f", "#030d38", "#020822"), ((.30, .02, .9, .36, "#1f55ff", .6), (1.0, .42, .7, .34, "#1238c4", .65), (.05, 1.0, .9, .3, "#0b2690", .6), (.45, .66, .6, .3, "#01051a", .7)), "#f2f6ff", "#becaec", "#ff9a85", "#23336b")


def draw_pi(width, height, h, name="Pi", night=False, scale=3):
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
    S, pad = scale, 16
    ramp, clouds, ink, soft, bad, empty = NIGHT if night else DAY
    rgb = lambda c: tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))
    w, t = width // 2, height // 2                    # the sky is soft, so half the size is enough
    line = Image.new("RGB", (1, 3))
    for i, c in enumerate(ramp):
        line.putpixel((0, i), rgb(c))
    sky = line.resize((w, t), Image.BILINEAR)
    for x, y, cw, ch, c, o in clouds:
        m = Image.new("L", (w, t), 0)
        ImageDraw.Draw(m).ellipse([(x - cw / 2) * w, (y - ch / 2) * t, (x + cw / 2) * w, (y + ch / 2) * t], fill=round(255 * o))
        sky.paste(rgb(c), (0, 0), m.filter(ImageFilter.GaussianBlur(w * .13)))
    img = sky.resize((width * S, height * S), Image.BICUBIC)
    d = ImageDraw.Draw(img)
    f = lambda bold, size: ImageFont.truetype(os.path.join(HERE, "dm-bold.ttf" if bold else "dm.ttf"), round(size * S))
    def text(x, y, words, font, fill, tight=0.0, right=False):
        """Letters one after another, so they can sit closer together."""
        step = font.size * tight
        x = x * S - (sum(font.getlength(c) - step for c in words) if right else 0)
        for c in words:
            d.text((x, y * S), c, font=font, fill=fill, anchor="ls")
            x += font.getlength(c) - step
        return x / S
    hot = (h["heat"] or 0) >= 75
    size = 17
    while size > 11 and f(True, size).getlength(name) > (width - 2 * pad - (44 if h["heat"] else 0)) * S:
        size -= 1
    text(pad, 31, name, f(True, size), ink, .03)
    if h["heat"]:
        text(width - pad, 31, "{}°C".format(h["heat"]), f(False, 14), bad if hot else ink, .02, True)
    steps = ([None] * 24 + h["steps"])[-24:]
    top, foot, w = 46, height - 68, (width - 2 * pad) / 24
    for i, v in enumerate(steps):
        x = (pad + i * w) * S
        tall = max(3, (foot - top) * min(100, v) / 100) if v is not None else 3
        d.rounded_rectangle([round(x), round((foot - tall) * S), round(x + w * S * .66), round(foot * S)], radius=round(1.4 * S), fill=empty if v is None else ink)
    end = text(pad, height - 31, "{}%".format(h["cpu"] if h["cpu"] is not None else 0), f(True, 33), ink, .05)
    text(end + 6, height - 31, "busy", f(False, 13), soft, .02)
    text(pad, height - 13, "Memory {}%".format(round(100 * h["mem"][0] / h["mem"][1])) if h["mem"][1] else "", f(False, 12), soft, .02)
    text(width - pad, height - 13, "up " + h["up"].replace(" days", "d").replace(" day", "d").replace(" hr", "h").replace(" min", "m"), f(False, 12), soft, .02, True)
    out = io.BytesIO()
    img.save(out, "PNG", compress_level=6)
    return out.getvalue()
