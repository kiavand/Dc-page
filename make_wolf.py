"""Talking wolf behind the desk (free 2D puppet).  Usage: python make_wolf.py job.json out/reel.mp4
Needs next to it: make_reel.py (voice + audio mix), wolf_desk.jpg, optional fonts/Vazirmatn-*.ttf"""
import asyncio, json, math, os, random, re, subprocess, sys, tempfile
from pathlib import Path
try:
    import cv2, numpy as np
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "numpy", "opencv-python-headless", "pillow"])
    import cv2, numpy as np
    from PIL import Image, ImageDraw, ImageFont
import make_reel as R

HERE = Path(__file__).resolve().parent
FPS, W, H, BW, BH = R.FPS, 1080, 1920, 756, 1344
EYE_LINE, HEADROOM = 770, 340      # height of the eyes on screen (of 1920)
ZWJ = "\u200c"
GOLD, CREAM = (243, 205, 110), (250, 244, 232)
R.CRF_FINAL = 23          # smaller file, so Telegram accepts it (limit 50 MB)

# ---------------- locations: coordinates are on the picture resized to 756x1344
# A new location = wolf_NAME.jpg/png + wolf_NAME.json (same keys as below) next to this file.
SCENES = {
    "wolf_desk": dict(eyes=[(325,475,21,16),(437,473,27,17)], brows=[(322,436),(437,431)],
                      lip_x=[322,331,348,374,394,414,435,448], lip_y=[584,586,584,587,585,572,550,536]),
    "wolf_city": dict(eyes=[(324,476,21,15),(436,476,28,15)], brows=[(321,440),(435,435)],
                      lip_x=[322,330,346,364,380,396,412,436], lip_y=[587,588,584,586,587,583,574,556]),
    "wolf_interview": dict(eyes=[(347,396,21,15),(458,394,29,16)], brows=[(345,355),(457,351)],
                           lip_x=[340,348,364,384,400,416,432,452], lip_y=[503,504,501,503,504,501,494,485],
                           face=(405,440), smile_y=484, jaw=(24,66),
                           cams=[(1.0,378,672),(1.25,398,560),(1.55,402,470)]),
}

def _loc(left, right, brows, mouth, **extra):
    """left/right eye = (x, y, half width, half height); mouth = 7 points along the lip line"""
    k = (right[0] - left[0]) / 112
    pts = [(mouth[0][0] - 8 * k, mouth[0][1] - 2 * k)] + mouth
    return dict(eyes=[tuple(int(round(v)) for v in e) for e in (left, right)], brows=brows,
                lip_x=[p[0] for p in pts], lip_y=[p[1] for p in pts], **extra)

SCENES.update(
    wolf_train=_loc((406,481,16,12), (492,479,21,13), [(400,454),(492,449)],
                    [(417,570),(430,567),(448,568),(461,569),(473,564),(481,557),(489,551)]),
    wolf_mountain=_loc((322,293,15,12), (410,292,21,13), [(318,267),(408,266)],
                       [(325,382),(338,379),(355,382),(369,383),(382,379),(392,374),(402,368)]),
    wolf_gym=_loc((326,282,16,13), (417,281,22,13), [(324,246),(416,241)],
                  [(329,374),(340,375),(357,377),(374,375),(388,370),(402,364),(413,358)]),
    wolf_board=_loc((445,444,12,9), (508,443,17,10), [(441,421),(507,418)],
                    [(448,510),(456,508),(468,510),(478,510),(488,506),(498,500),(509,491)]),
    wolf_cabin=_loc((399,530,16,13), (488,528,22,13), [(394,495),(489,492)],
                    [(398,623),(414,622),(434,624),(449,622),(460,617),(473,609),(486,600)]),
    wolf_podcast=_loc((371,525,17,13), (472,523,22,14), [(364,488),(475,483)],
                      [(373,628),(388,630),(406,630),(421,627),(436,621),(456,610),(470,602)]),
    wolf_cafe=_loc((374,520,16,13), (473,519,22,14), [(368,480),(470,477)],
                   [(371,624),(387,624),(405,627),(424,624),(442,615),(458,605),(470,598)]),
)
# these two have writing on the wall: stay wide so it is not cut
SCENES["wolf_gym"]["base"] = 1.0
SCENES["wolf_board"]["base"] = 1.0

# ---------------- which place fits which topic
TOPICS = {
    "wolf_desk": "کتاب دانش خرد مطالعه تجربه داستان حکمت آگاهی",
    "wolf_city": "پول ثروت درآمد سرمایه فروش کسب مدیریت رهبر موفقیت تومان مشتری",
    "wolf_interview": "سوال سؤال مصاحبه پرسیدن جواب راز نظر اعتماد معروف",
    "wolf_train": "مسیر سفر آینده مقصد تغییر حرکت راه فردا گذشته",
    "wolf_mountain": "هدف آرزو رویا انگیزه قله صعود چالش تسلیم امید شکست",
    "wolf_gym": "استمرار نظم عادت ورزش سلامت پشتکار تمرین تلاش بدن تنبلی",
    "wolf_board": "مرحله برنامه گام قدم روش تقسیم آموزش نقشه اولویت مهارت",
    "wolf_cabin": "احساس خاطره تنهایی غم مادر پدر خانواده عشق دلتنگی زمستان",
    "wolf_podcast": "نکته حرف گفتگو صحبت شنیدن ارتباط صدا کلام مذاکره",
    "wolf_cafe": "دوست رابطه آرامش فکر خلاقیت ایده نوشتن تنها قهوه",
}

def topic_scores(story, names):
    hook = R.norm(story.get("hook", ""))
    body = R.norm(" ".join(x for sc in story["scenes"][1:-1] for x in sc["say"]))
    out = {}
    for n in names:
        words = [R.norm(w) for w in TOPICS.get(n, "").split()]
        out[n] = sum(3 * (w in hook) + min(body.count(w), 3) for w in words)
    return out

# only this window (around the face) is ever changed, so the outline, hands and room stay perfectly still
DEFAULTS = dict(face=(390,510), smile_y=548, jaw=(27,82), close=0, teeth=1,
                cams=[(1.02,378,672),(1.2,385,640),(1.45,390,540)])

def find_locations():
    found = {}
    for p in sorted(HERE.glob("wolf_*")):
        if p.suffix.lower() not in (".jpg", ".jpeg", ".png"):
            continue
        side = p.with_suffix(".json")
        cfg = json.loads(side.read_text(encoding="utf-8")) if side.exists() else SCENES.get(p.stem)
        if cfg:
            found[p.stem] = (p, cfg)
    if not found:
        sys.exit("No location picture found (wolf_desk.jpg / wolf_city.png).")
    return found

def pick_location(story):
    """The place that fits the topic best; among equally good ones, the one not used for the longest time."""
    locs = find_locations()
    base = os.environ.get("REEL_HISTORY_DIR")
    hist = Path(base) / "wolf_places.json" if base else None
    try:
        recent = json.loads(hist.read_text())
    except Exception:
        recent = []
    score = topic_scores(story, locs)
    top = max(score.values())
    good = [n for n in locs if score[n] >= max(1, top * .7)] or list(locs)
    if len(good) == 1 and recent[-2:] == [good[0]] * 2:      # not three times in a row
        second = sorted(locs, key=lambda n: -score[n])[1:3]
        good = second or good
    random.SystemRandom().shuffle(good)
    name = min(good, key=lambda n: max([i for i, r in enumerate(recent) if r == n] + [-1]))
    if hist:
        hist.parent.mkdir(parents=True, exist_ok=True)
        hist.write_text(json.dumps((recent + [name])[-20:]))
    print("Location:", name, "| scores:", {k: v for k, v in score.items() if v})
    related = [locs[n] for n in locs if n != name and score[n] >= max(2, top * .5)]
    return locs[name], related[:2]

def load_location(path, cfg):
    global BASE, LIDS, LIP, MW, EYES, BROWS, FACE, MOUTH, CFG, X0, X1, Y0, Y1, XX, YY
    CFG = {**DEFAULTS, **cfg}
    fx, fy = CFG["face"]
    k = 1.0
    if "face" not in cfg:                       # measure from the eyes
        k = (cfg["eyes"][1][0] - cfg["eyes"][0][0]) / 112
        fx, fy = int((cfg["eyes"][0][0] + cfg["eyes"][1][0]) / 2 + 10 * k), int(cfg["eyes"][0][1] + 36 * k)
        CFG.update(face=(fx, fy), smile_y=cfg["lip_y"][-1] - 2, jaw=(27 * k, 82 * k))
        if k < .92:                             # smaller face (full body picture): closer camera
            CFG["cams"] = [(1.0, 378, 672), (min(1.2 / k ** .8, 1.65), fx, fy + 90), (min(1.5 / k ** .8, 2.0), fx, fy + 30)]
        else:
            CFG["cams"] = [(1.02, 378, 672), (1.2, fx - 5, fy + 130), (1.42, fx, fy + 30)]
    CFG["k"] = k
    fx, fy = CFG["face"]
    X0, X1, Y0, Y1 = fx - 154, fx + 150, fy - 150, fy + 200
    YY, XX = np.mgrid[Y0:Y1, X0:X1].astype(np.float32)
    img = cv2.imread(str(path))
    small = img.shape[1] < BW
    img = cv2.resize(img, (BW, BH), interpolation=cv2.INTER_LANCZOS4)
    if small:                                   # gentle sharpening for low resolution pictures
        img = cv2.addWeighted(img, 1.35, cv2.GaussianBlur(img, (0, 0), 1.4), -.35, 0)
    EYES, BROWS = cfg["eyes"], cfg["brows"]
    lx, ly = cfg["lip_x"], cfg["lip_y"]
    MOUTH = (lx[0], lx[-1], (lx[0] + lx[-1]) / 2 - 8)
    LIP = np.interp(XX[0], lx, ly).astype(np.float32)[None, :].repeat(Y1 - Y0, 0)
    m = np.clip((XX - lx[0]) / (34 * k), 0, 1) * np.clip((lx[-1] - 6 * k - XX) / (62 * k), 0, 1)
    MW = m * m * (3 - 2 * m)
    mask = np.zeros(img.shape[:2], np.uint8)
    for (ex, ey, rx, ry) in EYES:
        cv2.ellipse(mask, (ex, ey), (rx + 2, ry + 2), 0, 0, 360, 255, -1)
    lids = cv2.GaussianBlur(cv2.inpaint(img, mask, 9, cv2.INPAINT_TELEA), (0, 0), 1).astype(np.float32)
    lids += cv2.GaussianBlur(np.random.RandomState(5).randn(BH, BW).astype(np.float32), (0, 0), .7)[..., None] * 8
    LIDS = lids[Y0:Y1, X0:X1]
    BASE = img.astype(np.float32)
    f = np.zeros(XX.shape, np.float32)
    cv2.ellipse(f, (fx - X0, fy - Y0), (int(92 * k), int(96 * k)), 0, 0, 360, 1.0, -1)
    FACE = cv2.GaussianBlur(f, (0, 0), 16 * k)

def remap(img, mx, my):
    return cv2.remap(img, mx.astype(np.float32), my.astype(np.float32), cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)

def rig(s):
    """s: mouth, round, blink, brow, worry, smile, rot, nod"""
    k = CFG["k"]
    mx, my = XX.copy(), YY.copy()
    for i, (bx, by) in enumerate(BROWS):
        g = np.exp(-(((XX - bx) / (40 * k)) ** 2 + ((YY - by) / (19 * k)) ** 2))
        inner = np.clip((XX - bx) / (40 * k) * (1 if i == 0 else -1), -1, 1)
        my += g * (s["brow"] * 9 + s["worry"] * 8 * inner) * k
    g = np.exp(-(((XX - MOUTH[1] + 8 * k) / (28 * k)) ** 2 + ((YY - CFG["smile_y"]) / (28 * k)) ** 2))
    my += g * s["smile"] * 6 * k
    # a very small head move that fades out long before the outline
    a = math.radians(s["rot"])
    my += FACE * (-(XX - CFG["face"][0]) * math.sin(a) - s["nod"])
    mx += FACE * ((YY - CFG["face"][1] - 50) * math.sin(a))
    img = remap(BASE, mx, my)
    face = img
    op = s["mouth"]
    if op > .02 or CFG["close"]:
        width = 1 - .25 * s["round"]
        mw = np.clip(MW * width + MW ** 3 * (1 - width), 0, 1)
        d = (op * 30 * k - CFG["close"] * max(0, 1 - op * 3)) * mw    # negative = close the mouth
        full, end = CFG["jaw"]
        fade = np.clip((LIP + end - YY) / (end - full), 0, 1)
        jaw = remap(face, XX - X0, np.where(YY > LIP, YY - d * fade, YY) - Y0)
        inside = np.clip(YY - LIP + .5, 0, 1) * np.clip(LIP + d - YY + .5, 0, 1) * np.clip(d / 2.5, 0, 1)
        depth = np.clip((YY - LIP) / np.maximum(d, 1), 0, 1)
        col = np.dstack([18 + 8 * depth, 14 + 6 * depth, 42 + 22 * depth]).astype(np.float32)
        tongue = np.clip(1 - (((XX - MOUTH[2]) / (28 * k)) ** 2 + ((depth - 1.05) / .55) ** 2), 0, 1)[..., None]
        col = col * (1 - tongue) + np.array([105, 95, 180], np.float32) * tongue
        teeth = (np.clip((5 * k - (YY - LIP)) / 2, 0, 1) * np.clip(1 - np.abs(XX - MOUTH[2]) / (32 * k), 0, 1)
                 * np.clip((op - .25) * 4, 0, 1) * CFG["teeth"])[..., None]
        col = col * (1 - teeth) + np.array([200, 216, 226], np.float32) * teeth
        inside = cv2.GaussianBlur(inside.astype(np.float32), (0, 0), .8)[..., None]
        img = jaw * (1 - inside) + col * inside
    if s["blink"] > .03:
        for (ex, ey, rx, ry) in EYES:
            eye = np.clip((1.12 - np.sqrt(((XX - ex) / rx) ** 2 + ((YY - ey) / ry) ** 2)) * 7, 0, 1)
            arch = np.sqrt(np.clip(1 - ((XX - ex) / (rx * 1.1)) ** 2, 0, 1))
            edge = ey - ry * 1.15 * arch + 1.75 * ry * arch * s["blink"]
            lid = (eye * np.clip(edge - YY + .5, 0, 1))[..., None]
            img = img * (1 - lid) + LIDS * lid
            line = (np.clip(1 - np.abs(YY - edge) / 2.4, 0, 1) * np.clip((1 - np.abs(XX - ex) / (rx * 1.05)) * 4, 0, 1)
                    * min(s["blink"] * 1.5, 1))[..., None]
            img = img * (1 - line) + np.array([26, 34, 50], np.float32) * line
    out = BASE.copy()
    out[Y0:Y1, X0:X1] = img
    return np.clip(out, 0, 255).astype(np.uint8)

# ---------------- variety: every video gets a different mix, never the same choice twice in a row
VARIETY = dict(
    accent=[(243,205,110), (96,214,205), (255,138,110), (150,220,120), (190,165,255)],
    subtitle=["box", "color", "underline"],
    title=["dark", "paper", "ribbon"],
    board=["notebook", "cards", "timeline"],
    icons=["pop", "slide", "drop"],
    air=["dust", "bokeh", "rays", "snow"],
    camera=[(0,1,0,2), (1,0,2,0), (0,2,1,1), (1,1,0,2)],
    transition=["flash", "wipe"],
    place=["single", "tour"],
)
STYLE = {}

def pick_style():
    base = os.environ.get("REEL_HISTORY_DIR")
    hist = Path(base) / "wolf_style.json" if base else None
    try:
        last = json.loads(hist.read_text())
    except Exception:
        last = {}
    rnd, new = random.SystemRandom(), {}
    for key, options in VARIETY.items():
        new[key] = rnd.choice([i for i in range(len(options)) if i != last.get(key)])
        STYLE[key] = options[new[key]]
    if hist:
        hist.parent.mkdir(parents=True, exist_ok=True)
        hist.write_text(json.dumps(new))
    print("Style:", new)

ORDINALS = ["اول", "دوم", "سوم", "چهارم", "پنجم", "ششم", "هفتم", "هشتم", "نهم", "دهم"]

def stage_of(text):
    """'مرحله سوم: تبدیل آرزو به هدف.' -> (3, 'تبدیل آرزو به هدف')"""
    m = re.search(r"(?:مرحله|قدم|گام)(?:\u200c?ی)?\s+(" + "|".join(ORDINALS) + r")(?:ی|مین)?\s*[:،\-]?\s*([^.!؟]*)",
                  R.strip_marks(text).replace("ي", "ی"))
    return (ORDINALS.index(m.group(1)) + 1, m.group(2).strip()) if m else None

def big_number(text):
    m = re.search(r"([0-9۰-۹]+)\s*(میلیارد|میلیون|هزار|درصد|برابر)(\s*(?:تومان|دلار))?", text)
    if not m:
        return None
    return int(m.group(1)), (m.group(2) + (m.group(3) or "")).strip()

def fa(n):
    return str(n).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))

def label(d, x, y, text, size, fill, anchor="mm", weight="Black"):
    d.text((x, y), text, font=font(size, weight), anchor=anchor, direction="rtl", language="fa", fill=fill)

def drop_repeated_hook(story):
    """The hook already has its own scene: remove the same sentence from the first scenes of the text."""
    key = lambda x: re.sub(r"[^\w]", "", R.norm(x))
    hook = key(story["hook"])
    scenes = story["scenes"]
    for sc in scenes[1:3]:
        if sc["layout"] != "outro":
            sc["say"] = [x for x in sc["say"] if key(x) != hook]
    story["scenes"] = [sc for sc in scenes if sc["say"]]

def add_headroom(img, pad):
    """extra sky / ceiling above the picture, so a face near the top can be framed lower"""
    big = cv2.copyMakeBorder(img, pad, 0, 0, 0, cv2.BORDER_REFLECT_101)
    soft = cv2.GaussianBlur(big[:pad + 60], (0, 0), 9)
    w = np.clip((pad + 40 - np.arange(pad + 60)) / 80, 0, 1).astype(np.float32)[:, None, None]
    big[:pad + 60] = (big[:pad + 60] * (1 - w) + soft * w).astype(np.uint8)
    return big

def draw_board(canvas, done, age, drop=0, life=2.8):
    """the growing list of steps: notebook, cards or timeline"""
    if not (done and 0 <= age < life):
        return
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    accent, style, ink = STYLE["accent"] + (255,), STYLE["board"], (35, 24, 14, 255)
    rows = done[-3:]
    top, rh = 120, 88
    bottom = top + 40 + rh * len(rows)
    if style == "notebook":
        d.rounded_rectangle([110, top, 970, bottom], 24, fill=(246, 237, 214, 248))
        for i in range(len(rows)):
            d.line([140, top + 20 + rh * (i + 1), 940, top + 20 + rh * (i + 1)], fill=(120, 150, 190, 130), width=3)
        d.line([870, top + 10, 870, bottom - 10], fill=(200, 80, 70, 170), width=4)
    for i, (num, text) in enumerate(rows):
        y = top + 20 + rh * i + rh // 2
        new = i == len(rows) - 1
        dx = int((1 - min(back(age / .45), 1)) * 500) if new and style != "notebook" else 0
        if style == "cards":
            d.rounded_rectangle([110 + dx, y - 44, 970 + dx, y + 44], 22, fill=(20, 13, 8, 235), outline=accent, width=4 if new else 2)
        if style == "timeline":
            d.rounded_rectangle([110 + dx, y - 40, 830 + dx, y + 40], 40, fill=(20, 13, 8, 225))
            if i:
                d.line([920, y - rh + 34, 920, y - 34], fill=accent, width=8)
        d.ellipse([886 + dx, y - 34, 954 + dx, y + 34], fill=accent)
        label(d, 920 + dx, y - 3, fa(num), 42, ink)
        f, size = font(44), 44
        while text_w(f, text) > 620 and size > 26:
            size -= 2
            f = font(size)
        label(d, 845 + dx if style != "timeline" else 800 + dx, y - 2, text, size, ink if style == "notebook" else CREAM, "rm")
        p = min(max((age - .5) / .3, 0), 1) if new else 1
        col = (40, 140, 70, 255) if style == "notebook" else accent
        pts = [(150, y), (172, y + 20), (212, y - 24)]
        if p > 0:
            d.line([pts[0], (150 + 22 * min(p * 2, 1), y + 20 * min(p * 2, 1))], fill=col, width=11)
        if p > .5:
            d.line([pts[1], (172 + 40 * (p - .5) * 2, y + 20 - 44 * (p - .5) * 2)], fill=col, width=11)
    im.putalpha(im.getchannel("A").point(lambda a: int(a * min(1, age / .2, (life - age) / .3))))
    canvas.alpha_composite(im, (0, drop))

def draw_air(d, parts, t):
    kind, accent = STYLE["air"], STYLE["accent"]
    if kind == "rays":
        for i in range(4):
            x = 150 + i * 290 + 70 * math.sin(t * .35 + i)
            d.polygon([(x, 0), (x + 60, 0), (x - 260, H), (x - 420, H)], fill=(255, 225, 170, 14))
    for x, y, r, v in parts:
        if kind == "bokeh":
            r, v, col = r * 6, v * .5, accent + (28,)
        elif kind == "snow":
            v, col = -v * 3, (255, 255, 255, 110)
        else:
            col = (255, 215, 140, 75)
        yy_ = (y - t * v) % H
        xx_ = x + 18 * math.sin(t * .6 + y)
        d.ellipse([xx_ - r, yy_ - r, xx_ + r, yy_ + r], fill=col)

# ---------------- text overlays
def font(size, weight="Black"):
    for p in (HERE / "fonts" / f"Vazirmatn-{weight}.ttf", HERE / f"Vazirmatn-{weight}.ttf"):
        if p.exists():
            return ImageFont.truetype(str(p), size)
    return ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", size)

def text_w(f, t):
    return f.getlength(t, direction="rtl", language="fa")

def draw_words(d, words, active, cy, size, pill=False):
    f = font(size)
    lines, cur = [], []
    for i, w in enumerate(words):
        if cur and text_w(f, " ".join([words[j] for j in cur] + [w])) > 920:
            lines.append(cur); cur = []
        cur.append(i)
    lines.append(cur)
    lh = int(size * 1.55)
    y = cy - lh * len(lines) // 2
    space = text_w(f, " ")
    for line in lines:
        total = sum(text_w(f, words[i]) for i in line) + space * (len(line) - 1)
        x = W / 2 + total / 2
        if pill:
            d.rounded_rectangle([W/2 - total/2 - 34, y - 6, W/2 + total/2 + 34, y + lh - 8], 26, fill=(14, 9, 6, 215), outline=STYLE.get("accent", GOLD), width=4)
        for i in line:
            ww = text_w(f, words[i])
            hot = i == active
            accent = STYLE.get("accent", GOLD)
            look = STYLE.get("subtitle", "box")
            boxed = hot and look == "box"
            if boxed:
                d.rounded_rectangle([x - ww - 10, y + 4, x + 10, y + lh - 16], 18, fill=accent)
            if hot and look == "underline":
                d.rounded_rectangle([x - ww, y + lh - 20, x, y + lh - 8], 6, fill=accent)
            d.text((x, y + lh / 2 - 6), words[i], font=f, anchor="rm", direction="rtl", language="fa",
                   fill=(25, 15, 8) if boxed else accent if hot else CREAM, stroke_width=0 if boxed else 6, stroke_fill=(10, 6, 4))
            x -= ww + space
        y += lh

def back(p):
    p = max(0, min(p, 1)) - 1
    return 1 + 2.7 * p ** 3 + 1.7 * p ** 2

def sticker(canvas, label, x, y, age, size=64, tilt=0):
    f = font(size)
    tw = int(text_w(f, label)) + 70
    th = int(size * 1.7)
    im = Image.new("RGBA", (tw, th), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([2, 2, tw - 3, th - 3], 24, fill=(244, 232, 208, 245), outline=(176, 134, 46), width=5)
    d.text((tw / 2, th / 2), label, font=f, anchor="mm", direction="rtl", language="fa", fill=(30, 20, 10))
    k = max(.05, back(age / .4))
    im = im.resize((max(1, int(tw * k)), max(1, int(th * k)))).rotate(tilt + 2 * math.sin(age * 2.5), expand=True, resample=Image.BICUBIC)
    canvas.alpha_composite(im, (int(x - im.width / 2), int(y - im.height / 2 + 6 * math.sin(age * 3))))

# ---------------- professional icons (drawn as vectors, no emoji fonts needed)
ICON_WORDS = {
    "bulb": ("ایده", "فکر", "خلاق", "راه حل", "نکته", "الهام"), "money": ("پول", "درآمد", "ثروت", "سود", "هزینه", "فروش", "دلار", "تومان"),
    "heart": ("عشق", "دل", "محبت", "احساس", "مهربان", "قلب"), "target": ("هدف", "تمرکز", "مقصد"),
    "clock": ("زمان", "وقت", "ساعت", "دقیقه", "فردا", "امروز", "صبر"), "book": ("کتاب", "یاد", "آموزش", "مطالعه", "درس"),
    "growth": ("رشد", "پیشرفت", "افزایش", "موفق", "نتیجه"), "fire": ("انگیزه", "اشتیاق", "شور", "استمرار", "پشتکار"),
    "trophy": ("برنده", "پیروز", "قهرمان", "جایزه", "افتخار"), "warning": ("خطر", "اشتباه", "مراقب", "هرگز", "مشکل", "ترس"),
    "people": ("آدم", "مردم", "تیم", "دوست", "مشتری", "انسان", "رابطه"), "key": ("کلید", "راز", "رمز"),
    "ear": ("شنیدن", "بشنو", "گوش", "شنونده"), "chat": ("حرف", "صحبت", "گفت", "بگو", "کلام", "نام"),
    "rocket": ("شروع", "پرواز", "سریع", "اقدام"), "star": ("ارزش", "مهم", "بهترین", "خاص", "طلایی"),
}
_ICON_CACHE = {}

def icons_in(word):
    w = R.norm(word).strip("،.؟!؛:«»()")
    for kind, keys in ICON_WORDS.items():
        for k in keys:
            k = R.norm(k)
            if w == k or (len(k) > 2 and w.startswith(k) and w[len(k):].strip(ZWJ) in
                          ("ها", "های", "ی", "ان", "ش", "ت", "م", "تر", "ترین", "یت", "مند")):
                return kind
    return None

def icon_image(kind):
    if kind in _ICON_CACHE:
        return _ICON_CACHE[kind]
    im = Image.new("RGBA", (800, 800), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    g, c, k = GOLD + (255,), CREAM + (255,), (22, 15, 10, 255)
    d.ellipse([20, 20, 780, 780], fill=(20, 13, 8, 232), outline=g, width=26)
    d.ellipse([66, 66, 734, 734], outline=(243, 205, 110, 90), width=6)
    L = lambda pts, col=c, w=44: (d.line(pts, fill=col, width=w, joint="curve"),
                                  [d.ellipse([x - w/2, y - w/2, x + w/2, y + w/2], fill=col) for x, y in (pts[0], pts[-1])])
    P = lambda pts, col=c: d.polygon(pts, fill=col)
    E = lambda x, y, r, col=c: d.ellipse([x - r, y - r, x + r, y + r], fill=col)
    if kind == "bulb":
        E(400, 340, 160, g); d.rounded_rectangle([330, 470, 470, 590], 30, fill=c); L([(350, 640), (450, 640)])
        for a, b in (((400, 110), (400, 140)), ((175, 200), (210, 225)), ((625, 200), (590, 225))): L([a, b], g, 28)
    elif kind == "money":
        E(400, 400, 220, g); d.text((400, 392), "$", font=font(330), anchor="mm", fill=k)
    elif kind == "heart":
        col = (232, 90, 90, 255); E(320, 340, 110, col); E(480, 340, 110, col); P([(218, 385), (582, 385), (400, 600)], col)
    elif kind == "target":
        for r, col in ((230, c), (170, k), (115, g), (55, k)): E(390, 410, r, col)
        E(390, 410, 24, c); L([(390, 410), (590, 210)], (232, 90, 90, 255), 38)
    elif kind == "clock":
        E(400, 400, 230, c); E(400, 400, 190, k); L([(400, 400), (400, 260)]); L([(400, 400), (505, 450)], g)
    elif kind == "book":
        P([(390, 260), (170, 215), (170, 545), (390, 600)]); P([(410, 260), (630, 215), (630, 545), (410, 600)], g)
    elif kind == "growth":
        for i, h in enumerate((130, 220, 320)): d.rounded_rectangle([200 + i*150, 600 - h, 300 + i*150, 600], 18, fill=(c, c, g)[i])
        L([(200, 360), (550, 185)], g, 36); P([(510, 140), (625, 150), (555, 250)], g)
    elif kind == "fire":
        P([(400, 140), (545, 340), (585, 470), (530, 590), (400, 640), (270, 590), (215, 470), (265, 340), (330, 390)], (240, 130, 50, 255))
        P([(405, 360), (490, 500), (460, 590), (400, 615), (340, 590), (310, 505)], g)
    elif kind == "trophy":
        d.pieslice([250, 40, 550, 500], 0, 180, fill=g); d.rectangle([250, 210, 550, 272], fill=g)
        d.arc([170, 230, 320, 400], 80, 270, fill=g, width=34); d.arc([480, 230, 630, 400], 270, 100, fill=g, width=34)
        d.rectangle([370, 490, 430, 570], fill=c); d.rounded_rectangle([290, 565, 510, 625], 18, fill=c)
    elif kind == "warning":
        P([(400, 150), (650, 590), (150, 590)], g); L([(400, 310), (400, 450)], k, 52); E(400, 525, 30, k)
    elif kind == "people":
        for x, y, r, col in ((250, 340, 62, g), (550, 340, 62, g), (400, 300, 82, c)):
            E(x, y, r, col); d.pieslice([x - r*1.6, y + r*1.15, x + r*1.6, y + r*4.3], 180, 360, fill=col)
    elif kind == "key":
        E(290, 330, 130, g); E(290, 330, 52, k); L([(370, 405), (590, 610)], g, 62); L([(500, 530), (565, 465)], g, 46); L([(580, 605), (640, 545)], g, 46)
    elif kind == "ear":
        d.arc([230, 150, 540, 500], 150, 40, fill=c, width=56); L([(515, 405), (430, 500), (420, 585), (350, 630), (290, 585)], c, 56)
        d.arc([320, 245, 450, 400], 160, 20, fill=g, width=38)
    elif kind == "chat":
        d.rounded_rectangle([170, 205, 630, 525], 90, fill=c); P([(270, 500), (245, 645), (400, 515)])
        for x in (290, 400, 510): E(x, 365, 34, k)
    elif kind == "rocket":
        P([(400, 130), (500, 290), (500, 520), (300, 520), (300, 290)]); E(400, 320, 52, k)
        P([(300, 400), (205, 560), (300, 520)], g); P([(500, 400), (595, 560), (500, 520)], g); P([(340, 540), (460, 540), (400, 665)], (240, 130, 50, 255))
    elif kind in ("question", "exclaim"):
        d.text((400, 395), "؟" if kind == "question" else "!", font=font(470), anchor="mm", fill=g)
    elif kind == "laugh":
        E(400, 400, 220, g)
        for x in (320, 480): d.arc([x - 55, 300, x + 55, 390], 190, 350, fill=k, width=30)
        d.pieslice([275, 330, 525, 560], 0, 180, fill=k)
    elif kind == "bookmark":
        P([(270, 180), (530, 180), (530, 630), (400, 525), (270, 630)], g)
    elif kind == "send":
        P([(165, 390), (640, 175), (485, 635), (380, 470)]); L([(380, 470), (625, 190)], k, 22)
    elif kind == "follow":
        E(350, 300, 92); d.pieslice([200, 420, 500, 800], 180, 360, fill=c); L([(560, 290), (560, 430)], g); L([(490, 360), (630, 360)], g)
    else:
        P([(400 + (235 if i % 2 == 0 else 100) * math.sin(i * math.pi / 5),
            410 - (235 if i % 2 == 0 else 100) * math.cos(i * math.pi / 5)) for i in range(10)], g)
    _ICON_CACHE[kind] = im
    return im

def show_icon(canvas, kind, x, y, age, life=1.9, size=210):
    if not 0 <= age < life:
        return
    k = max(.05, back(age / .38)) * min(1, (life - age) / .25)
    move = STYLE.get("icons", "pop")
    ease = min(back(age / .45), 1.15)
    if move == "slide":
        x = x + (1 - ease) * (-320 if x < W / 2 else 320)
    elif move == "drop":
        y = y - (1 - ease) * 330
    if move != "pop":
        k = min(1, (life - age) / .25)
    n = max(2, int(size * max(k, .05)))
    y += 9 * math.sin(age * 3.2)
    fx = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(fx)
    if age < .6:
        r = size * (.45 + age * 1.1); a = int(255 * (1 - age / .6))
        d.ellipse([x - r, y - r, x + r, y + r], outline=GOLD + (a,), width=6)
        for i in range(8):
            u = i * math.pi / 4
            d.line([x + r * math.cos(u), y + r * math.sin(u), x + (r + 26) * math.cos(u), y + (r + 26) * math.sin(u)], fill=CREAM + (a,), width=7)
    d.ellipse([x - n*.5, y - n*.5 + 14, x + n*.5, y + n*.5 + 14], fill=(0, 0, 0, 80))
    canvas.alpha_composite(fx)
    im = icon_image(kind).resize((n, n), Image.LANCZOS).rotate(7 * math.sin(age * 4) * max(0, 1 - age), resample=Image.BICUBIC)
    canvas.alpha_composite(im, (int(x - n / 2), int(y - n / 2)))

def pulse(t, at, rise=.22, hold=.55, fall=.45):
    u = t - at
    if u < 0 or u > rise + hold + fall:
        return 0.0
    v = u / rise if u < rise else (1.0 if u < rise + hold else 1 - (u - rise - hold) / fall)
    return v * v * (3 - 2 * v)

# ---------------- acting
EMO = {  # brow(- = up), worry, smile, eyelid, head tilt
    "happy": (-.25, 0, .8, .12, 1.6), "laugh": (-.45, 0, 1.0, .55, 2.6), "shock": (-1.0, 0, 0, 0, -1.0),
    "sad": (.1, 1.0, -.6, .3, -2.6), "think": (-.35, .25, 0, .16, 3.0), "serious": (.55, 0, -.1, .14, 0),
    "warm": (-.15, 0, .5, .08, -1.4)}
POSE_EMO = {"laugh": "laugh", "celebrate": "laugh", "shock": "shock", "panic": "shock", "think": "think", "skeptic": "serious",
            "secret": "serious", "love": "warm", "wave": "happy", "thumbs": "happy", "smug": "happy", "idea": "happy"}

def emotion(text, pose):
    t = R.norm(text)
    for emo, keys in (("sad", ("غم", "ناراحت", "گریه", "شکست", "تنها", "افسوس", "ناامید", "درد", "متاسف")),
                      ("laugh", ("خنده", "خندید", "خنده‌دار", "هاها")),
                      ("shock", ("تعجب", "باورت", "ناگهان", "یهو", "عجیب", "شوک"))):
        if any(R.norm(k) in t for k in keys):
            return emo
    if "!" in text: return "shock"
    if "؟" in text: return "think"
    return POSE_EMO.get(pose, "warm")

def mouth_track(wav, n):
    s, rate = R._wav_samples(Path(wav).read_bytes())
    x = np.array(s, np.float32) / 32768
    hop, win = rate / FPS, int(rate * .045)
    amp, rnd = np.zeros(n), np.zeros(n)
    for i in range(n):
        seg = x[int(i * hop):int(i * hop) + win]
        if len(seg) < 64: continue
        amp[i] = math.sqrt(float(np.mean(seg ** 2)))
        sp = np.abs(np.fft.rfft(seg * np.hanning(len(seg))))
        cen = float((sp * np.fft.rfftfreq(len(seg), 1 / rate)).sum() / (sp.sum() + 1e-9))
        rnd[i] = np.clip((1700 - cen) / 1100, 0, 1)
    ref = np.percentile(amp[amp > .005], 92) if (amp > .005).any() else 1
    amp = np.clip((amp / ref - .08) / .92, 0, 1) ** .8
    for i in range(1, n):
        amp[i] = amp[i - 1] + (amp[i] - amp[i - 1]) * (.75 if amp[i] > amp[i - 1] else .55)
        rnd[i] = rnd[i - 1] * .6 + rnd[i] * .4
    return amp, rnd

async def build(story, d, dst):
    drop_repeated_hook(story)
    pick_style()
    first, related = pick_location(story)
    places = [first] + (related if STYLE["place"] == "tour" else [])
    load_location(*first)
    place_now = 0
    scenes = story["scenes"]
    await R.prepare_voice([s["say"] for s in scenes])
    audio, lines, t0 = [], [], 0.0
    for i, sc in enumerate(scenes):
        wav, timing, dur = await R.build_scene_audio(i, sc["say"], d, min_total=0, lead=.1 if i == 0 else .35 if stage_of(" ".join(sc["say"])) else 0,
                                                     final_pause=.6 if i == len(scenes) - 1 else .3)
        for j, (txt, a, b) in enumerate(timing):
            prof = R.voiced_profile(d / f"a{i:02d}_{j:02d}.wav") or [(0, b - a)]
            words = R.fix_persian(R.strip_marks(txt)).split()
            lines.append(dict(a=t0 + a, b=t0 + b, va=t0 + a + prof[0][0], vb=t0 + a + prof[-1][1], words=words,
                              emo=emotion(txt, sc["pose"]), scene=i, j=len(lines)))
        audio.append(wav)
        sc["_a"], sc["_b"] = t0, t0 + dur
        t0 += dur
    total = t0
    voice = d / "voice.wav"
    R.concat_wavs(audio, voice, d)
    n = int(total * FPS)
    amp, rnd_m = mouth_track(voice, n)

    rng = random.Random(len(story["hook"]))
    blinks, t = [], 1.2
    while t < total:
        blinks.append(t); t += rng.uniform(2.2, 4.6)
    dust = [(rng.uniform(0, W), rng.uniform(0, H), rng.uniform(1.5, 4), rng.uniform(8, 30)) for _ in range(38)]
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    vig = (1 - .24 * np.clip(np.sqrt(((xx - W/2) / W) ** 2 + ((yy - H*.45) / H) ** 2) * 1.9 - .45, 0, 1))[..., None]

    # word timing -> icons, zoom punches and light accents
    events = [(.05, "impact", .7)]
    icon_events, punches, last_icon = [], [], -9.0
    for L in lines:
        if not L["words"] or scenes[L["scene"]]["layout"] == "outro":
            continue
        weights = np.cumsum([len(w) + 1 for w in L["words"]])
        keys = [R.norm(k["word"]) for k in scenes[L["scene"]].get("keys", [])]
        span = max(L["vb"] - L["va"], .2)
        for i, w in enumerate(L["words"]):
            at = L["va"] + span * (weights[i] - len(w) - 1) / weights[-1]
            kind = icons_in(w)
            important = kind or any(k and k in R.norm(w) for k in keys)
            if important and at > 2 and (not punches or at - punches[-1] > 4.0):
                punches.append(at)
            if kind and at - last_icon > 2.1:
                icon_events.append((at, kind)); last_icon = at
        mood = {"shock": "exclaim", "think": "question", "laugh": "laugh"}.get(L["emo"])
        if mood and all(abs(L["va"] - a) > 2.0 for a, _ in icon_events):
            icon_events.append((L["va"], mood)); last_icon = max(last_icon, L["va"])
    events += [(max(a, 0), "pop", .7) for a, _ in icon_events]
    radial = np.clip(1 - np.sqrt(((xx - W * .5) / (W * .62)) ** 2 + ((yy - H * .44) / (H * .36)) ** 2), 0, 1)[..., None]
    lesson = R.strip_marks(scenes[-1]["d"].get("lesson") or "")

    # steps of the story ("مرحله اول ...") and big numbers
    stages, numbers = [], []
    for L in lines:
        text = " ".join(L["words"])
        found = stage_of(text)
        if found and found[0] not in [s_[1] for s_ in stages]:
            title_ = found[1] or R.strip_marks(scenes[L["scene"]].get("title", "")) or "قدم بعد"
            stages.append((L["a"], found[0], title_))
        num = big_number(text)
        if num:
            at_ = L["va"] + (L["vb"] - L["va"]) * .5
            at_ = max([at_] + [a_ + 2.9 for a_, _, _ in stages if a_ <= at_ < a_ + 2.8])   # not over the step list
            if scenes[L["scene"]]["layout"] != "outro":
                numbers.append((at_, *num))
    events += [(a, "stamp", .55) for a, _, _ in stages]
    events += [(a, "ding", .7) for a, _, _ in numbers]

    frames = d / "frames"
    frames.mkdir()
    st = dict(brow=0, worry=0, smile=0, lid=0, rot=0)
    cur, shot_prev = 0, -1
    for f in range(n):
        t = f / FPS
        while cur + 1 < len(lines) and t >= lines[cur + 1]["a"]:
            cur += 1
        L = lines[cur]
        si = L["scene"]; sc = scenes[si]
        brow, worry, smile, lid, tilt = EMO[L["emo"]]
        local = t - L["a"]
        talking = L["va"] <= t <= L["vb"]
        for key, goal, k in (("brow", brow, .14), ("worry", worry, .12), ("smile", smile, .12), ("lid", lid, .15),
                             ("rot", tilt * .45, .07)):
            st[key] += (goal - st[key]) * k
        blink = max([1 - abs(t - b - .09) / .1 for b in blinks] + [0])
        chuckle = math.sin(t * 19) * 1.6 if (L["emo"] == "laugh" and local < 1.2) else 0
        passed = [s_ for s_ in stages if s_[0] <= t]
        if len(places) > 1:                              # tour: a new place at every step (or every few lines)
            idx = len(passed) if stages else L["j"] // 4
            idx = 0 if sc["layout"] == "outro" else idx % len(places)
            if idx != place_now:
                place_now = idx
                load_location(*places[idx])
        frame = rig(dict(mouth=float(amp[f]), round=float(rnd_m[f]), blink=max(st["lid"], min(blink, 1)),
                         brow=st["brow"] - .25 * float(amp[f]), worry=st["worry"], smile=st["smile"],
                         rot=st["rot"] + .35 * math.sin(t * 1.3), nod=2.2 * float(amp[f]) + .7 * math.sin(t * 2.1) + chuckle))
        # one steady framing: the eyes stay at the same height in every location,
        # and the camera moves only on a key word
        since = t - passed[-1][0] if passed else 9
        punch = max([pulse(t, a - .08) for a in punches] + [0])
        k_face = CFG["k"]
        base = CFG.get("base") or min(max(1.0 / k_face ** .9, 1.04), 1.4)
        z = base * (1 + .075 * punch)
        fx, ey = CFG["face"][0], EYES[0][1]
        ex = min(max(fx - BW / base / 2, 0), BW - BW / base)        # framing without the punch
        sx = (fx - ex) * base * W / BW                              # face position on screen stays fixed
        x0 = min(max(fx - sx * BW / (W * z), 0), BW - BW / z)
        y0 = min(ey - EYE_LINE * BH / (H * z), BH - BH / z)
        M = np.float32([[W * z / BW, 0, -x0 * W * z / BW], [0, H * z / BH, -(y0 + HEADROOM) * H * z / BH]])
        frame = add_headroom(frame, HEADROOM)
        out = cv2.warpAffine(frame, M, (W, H), flags=cv2.INTER_CUBIC)
        light = out.astype(np.float32) * vig
        if punch > .01:                                  # spotlight on the important moment
            light *= 1 - .20 * punch * (1 - radial)
            light += radial * punch * np.array([8, 20, 34], np.float32)
        if L["emo"] == "sad":
            light *= np.array([1.0, .93, .86], np.float32)
        elif L["emo"] == "shock" and local < .2:
            light += 55 * (1 - local / .2)
        if STYLE["transition"] == "flash" and since < .25:
            light += 90 * (1 - since / .25)
        out = np.clip(light, 0, 255).astype(np.uint8)

        drop = 0
        im = Image.fromarray(cv2.cvtColor(out, cv2.COLOR_BGR2RGB)).convert("RGBA")
        over = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        dr = ImageDraw.Draw(over)
        accent = STYLE["accent"] + (255,)
        draw_air(dr, dust, t)
        dr.rounded_rectangle([60, 70, 60 + 960 * t / total, 80], 5, fill=accent)
        if STYLE["transition"] == "wipe" and since < .45:
            x = W - (W + 500) * since / .45
            dr.polygon([(x, 0), (x + 190, 0), (x - 10, H), (x - 200, H)], fill=STYLE["accent"] + (170,))
        hook = sc["layout"] == "hook"
        outro = sc["layout"] == "outro"
        board_on = bool(passed) and since < 2.8 and not outro
        number_on = any(0 <= t - a_ < 2.2 for a_, _, _ in numbers) and not outro
        if hook:                                         # the hook is shown once, big, while it is spoken
            words = R.fix_persian(R.strip_marks(story["hook"])).split()
            frac = min(max((t - L["va"]) / max(L["vb"] - L["va"], .2), 0), .999)
            draw_words(dr, words, int(frac * len(words)), 290 + drop, 78, pill=True)
        elif not (board_on or number_on):
            title = "درس امروز" if outro else R.strip_marks(sc.get("title", ""))
            if passed and not outro:
                title = f"مرحله {fa(passed[-1][1])}"
            if title and (outro or passed or t - sc["_a"] < 2.6):
                size = 52
                tw = text_w(font(size), title)
                if STYLE["title"] == "paper":
                    dr.rounded_rectangle([W/2 - tw/2 - 36, 190 + drop, W/2 + tw/2 + 36, 280 + drop], 14, fill=(246, 237, 214, 245))
                    label(dr, W / 2, 232 + drop, title, size, (35, 24, 14, 255))
                elif STYLE["title"] == "ribbon":
                    dr.polygon([(x_, y_ + drop) for x_, y_ in ((1080, 188), (1080 - tw - 110, 188), (1080 - tw - 70, 235), (1080 - tw - 110, 282), (1080, 282))], fill=accent)
                    label(dr, 1080 - 40, 232 + drop, title, size, (25, 15, 8, 255), "rm")
                else:
                    dr.rounded_rectangle([W/2 - tw/2 - 36, 190 + drop, W/2 + tw/2 + 36, 280 + drop], 45, fill=(14, 9, 6, 225), outline=accent, width=4)
                    label(dr, W / 2, 232 + drop, title, size, CREAM)
        im.alpha_composite(over)
        if not (hook or outro):
            for k, (at, kind) in enumerate(icon_events):
                show_icon(im, kind, (130, 950)[k % 2], 640, t - at, size=170)
        if board_on:
            draw_board(im, [(n_, x_) for a_, n_, x_ in stages if a_ <= t], since, min(drop, 880))
        for at, value, unit in numbers:
            age = t - at
            if 0 <= age < 2.2 and not outro:
                card = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                dc = ImageDraw.Draw(card)
                dc.rounded_rectangle([190, 130, 890, 400], 48, fill=(14, 9, 6, 232), outline=STYLE["accent"] + (255,), width=6)
                label(dc, W / 2, 225, fa(int(value * min(1, age / .9))), 150, STYLE["accent"] + (255,))
                label(dc, W / 2, 340, unit, 62, CREAM)
                card.putalpha(card.getchannel("A").point(lambda a_: int(a_ * min(1, age / .2, (2.2 - age) / .3))))
                im.alpha_composite(card, (0, min(drop, 880)))
        if outro:
            age = t - sc["_a"]
            if lesson and .2 < age < 1.2:
                card = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                draw_words(ImageDraw.Draw(card), R.fix_persian(lesson).split(), -1, 368, 50, pill=True)
                im.alpha_composite(card, (0, min(drop, 880)))
            ask = R.strip_marks(scenes[-1]["d"].get("question") or "")
            if ask and age > 1.2:
                card = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                draw_words(ImageDraw.Draw(card), R.fix_persian(ask).split(), -1, 368, 56, pill=True)
                im.alpha_composite(card, (0, min(drop, 880)))
            for k, (kind, caption) in enumerate((("follow", "فالو کن"), ("bookmark", "ذخیره کن"), ("send", "بفرست"))):
                a_ = age - .5 - k * .35
                if a_ >= 0:
                    x = 850 - k * 310
                    show_icon(im, kind, x, 1090, a_, life=99, size=150)
                    sticker(im, caption, x, 1200, a_, 40)
        over = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        dr = ImageDraw.Draw(over)
        words = L["words"]
        if words and L["a"] <= t and not hook:
            frac = min(max((t - L["va"]) / max(L["vb"] - L["va"], .2), 0), .999)
            weights = np.cumsum([len(w) + 1 for w in words])
            active = int(np.searchsorted(weights, frac * weights[-1], side="right"))
            chunk = active // 5 * 5
            draw_words(dr, words[chunk:chunk + 5], active - chunk, 1420, 66)
        dr.text((W / 2, 1840), "آقای استمرار", font=font(34, "Bold"), anchor="mm", direction="rtl", language="fa",
                fill=(243, 205, 110, 190))
        im.alpha_composite(over)
        im.convert("RGB").save(frames / f"{f:06d}.jpg", quality=93)

    sfx, bed = d / "sfx.wav", R.pick_music(story["hook"])
    music = bed is not None
    R.make_sfx(events, total, sfx)
    if not music:
        bed = d / "bed.wav"; R.make_bed(total, bed)
    dst.parent.mkdir(parents=True, exist_ok=True)
    R.assemble(frames, voice, sfx, bed, music, total, dst)
    print(f"Build completed: {dst} ({total:.1f}s)")

def main():
    src, dst = Path(sys.argv[1]), Path(sys.argv[2])
    story = R.normalize_story(json.loads(src.read_text(encoding="utf-8")))
    try:
        with tempfile.TemporaryDirectory() as t:
            asyncio.run(build(story, Path(t), dst))
    except R.TTSQuotaExhausted:
        sys.exit(R.EXIT_QUOTA)
    except R.TTSConfigError:
        sys.exit(R.EXIT_CONFIG)

if __name__ == "__main__":
    main()
