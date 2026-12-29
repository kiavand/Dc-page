"""Talking wolf behind the desk (free 2D puppet).  Usage: python make_wolf.py job.json out/reel.mp4
Needs next to it: make_reel.py (voice + audio mix), wolf_desk.jpg, optional fonts/Vazirmatn-*.ttf"""
import asyncio, json, math, os, random, subprocess, sys, tempfile
from pathlib import Path
try:
    import cv2, numpy as np
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "numpy", "opencv-python-headless", "pillow"])
    import cv2, numpy as np
    from PIL import Image, ImageDraw, ImageFont
import make_reel as R

os.environ.setdefault("GEMINI_TTS_STYLE",
    "مثل یک قصه‌گوی مرد باتجربه، گرم، صمیمی و پرهیجان بخوان؛ با مکث‌های طبیعی، "
    "و لحن را با معنا عوض کن: شادی، تعجب، غم و تأکید")

HERE = Path(__file__).resolve().parent
FPS, W, H, BW, BH = R.FPS, 1080, 1920, 756, 1344
GOLD, CREAM = (243, 205, 110), (250, 244, 232)
R.CRF_FINAL = 23          # smaller file, so Telegram accepts it (limit 50 MB)

# ---------------- rig (coordinates belong to wolf_desk.jpg, 756x1344)
BASE = cv2.resize(cv2.imread(str(HERE / "wolf_desk.jpg")), (BW, BH)).astype(np.float32)
YY, XX = np.mgrid[0:BH, 0:BW].astype(np.float32)

def soft(mask, k):
    return cv2.GaussianBlur(mask, (0, 0), k)

def poly(pts, blur=1.5):
    m = np.zeros((BH, BW), np.float32)
    cv2.fillPoly(m, [np.array(pts, np.int32)], 1.0)
    return soft(m, blur)

PAWS = []
for disp, pivot, sign in (
    ([(122,240),(180,207),(250,210),(320,240),(385,300),(396,335),(354,350),(345,368),(300,362),(240,372),(188,362),(148,328),(128,288)], (176, 902), 1),
    ([(452,385),(498,318),(560,283),(640,272),(735,264),(768,258),(806,262),(836,305),(832,385),(780,392),(700,414),(640,422),(578,448),(520,442),(452,418)], (503, 940), -1)):
    pts = [(100 + x / 2, 780 + y / 2) for x, y in disp]
    PAWS.append((poly(pts, 1.2), pivot, sign))
hole = sum(p[0] for p in PAWS)
HOLE = cv2.dilate((hole > .1).astype(np.uint8), np.ones((5, 5), np.uint8))
CLEAN = cv2.inpaint(BASE.astype(np.uint8), HOLE, 7, cv2.INPAINT_TELEA).astype(np.float32)

def _paint(pts, color, grain):
    m = poly([(100 + x / 2, 780 + y / 2) for x, y in pts], .8) * HOLE
    noise = cv2.GaussianBlur(np.random.RandomState(3).randn(BH, BW).astype(np.float32), (0, 0), .8) * grain
    CLEAN[...] = CLEAN * (1 - m[..., None]) + (np.array(color, np.float32) + noise[..., None]) * m[..., None]

_b = BASE.astype(np.uint8)
_paint([(0,405),(175,318),(860,385),(725,475)], np.median(_b[990:1000, 300:330].reshape(-1,3), 0), 9)
_paint([(12,385),(170,322),(488,328),(318,418)], np.percentile(_b[955:975, 120:190].reshape(-1,3), 80, 0), 5)

_em = np.zeros((BH, BW), np.uint8)
for _e in ((325,475,23,18), (437,473,29,19)):
    cv2.ellipse(_em, _e[:2], _e[2:], 0, 0, 360, 255, -1)
LIDS = cv2.GaussianBlur(cv2.inpaint(_b, _em, 9, cv2.INPAINT_TELEA), (0, 0), 1).astype(np.float32)
LIDS += cv2.GaussianBlur(np.random.RandomState(5).randn(BH, BW).astype(np.float32), (0, 0), .7)[..., None] * 8

LIP_X = [322, 331, 348, 374, 394, 414, 435, 448]
LIP_Y = [584, 586, 584, 587, 585, 572, 550, 536]
LIP = np.interp(XX[0], LIP_X, LIP_Y).astype(np.float32)[None, :].repeat(BH, 0)
MW = np.clip((XX - 322) / 34, 0, 1) * np.clip((442 - XX) / 62, 0, 1)
MW = MW * MW * (3 - 2 * MW)
EYES = [(325, 475, 21, 16), (437, 473, 27, 17)]
BROWS = [(322, 436), (437, 431)]
HEAD = np.zeros((BH, BW), np.float32)
cv2.ellipse(HEAD, (400, 452), (168, 182), 0, 0, 360, 1.0, -1)
cv2.rectangle(HEAD, (262, 280), (560, 470), 1.0, -1)
HEAD = soft(HEAD, 20)

def remap(img, mx, my):
    return cv2.remap(img, mx.astype(np.float32), my.astype(np.float32), cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)

def rig(s):
    """s: mouth, round, blink, brow, worry, smile, rot, nod, dx, lift_l, lift_r, t"""
    img = BASE.copy()
    for (mask, pivot, sign), lift in zip(PAWS, (s["lift_l"], s["lift_r"])):
        if lift > .01:
            img = img * (1 - HOLE[..., None]) + CLEAN * HOLE[..., None]
            break
    for (mask, pivot, sign), lift in zip(PAWS, (s["lift_l"], s["lift_r"])):
        if s["lift_l"] <= .01 and s["lift_r"] <= .01:
            break
        M = cv2.getRotationMatrix2D(pivot, sign * 17 * lift, 1 + .05 * lift)
        M[1, 2] -= 24 * lift
        M[0, 2] += sign * 10 * lift * math.sin(s["t"] * 5.5)
        m = cv2.warpAffine(mask, M, (BW, BH))
        paw = cv2.warpAffine(BASE, M, (BW, BH), borderMode=cv2.BORDER_REFLECT)
        shadow = np.roll(soft(m, 9), int(8 + 26 * lift), 0) * .38 * min(lift * 3, 1)
        img *= (1 - shadow)[..., None]
        img = img * (1 - m[..., None]) + paw * m[..., None]
    # brows
    mx, my = XX.copy(), YY.copy()
    for i, (bx, by) in enumerate(BROWS):
        g = np.exp(-(((XX - bx) / 40) ** 2 + ((YY - by) / 19) ** 2))
        inner = np.clip((XX - bx) / 40 * (1 if i == 0 else -1), -1, 1)
        my += g * (s["brow"] * 13 + s["worry"] * 11 * inner)
    # smile lifts the mouth corner and cheeks
    g = np.exp(-(((XX - 440) / 30) ** 2 + ((YY - 545) / 30) ** 2))
    my += g * s["smile"] * 7
    img = remap(img, mx, my)
    # jaw
    op = s["mouth"]
    if op > .02:
        width = 1 - .25 * s["round"]
        mw = np.clip(MW * width + MW ** 3 * (1 - width), 0, 1)
        d = op * 34 * mw
        fade = np.clip((LIP + 105 - YY) / 70, 0, 1)
        jaw = remap(img, XX, np.where(YY > LIP, YY - d * fade, YY))
        inside = np.clip(YY - LIP + .5, 0, 1) * np.clip(LIP + d - YY + .5, 0, 1) * np.clip(d / 2.5, 0, 1)
        depth = np.clip((YY - LIP) / np.maximum(d, 1), 0, 1)
        col = np.dstack([18 + 8 * depth, 14 + 6 * depth, 42 + 22 * depth]).astype(np.float32)
        tongue = np.clip(1 - (((XX - 378) / 30) ** 2 + ((depth - 1.05) / .55) ** 2), 0, 1)[..., None]
        col = col * (1 - tongue) + np.array([105, 95, 185], np.float32) * tongue
        teeth = (np.clip((6 - (YY - LIP)) / 2, 0, 1) * np.clip(1 - np.abs(XX - 376) / 34, 0, 1) * np.clip((op - .25) * 4, 0, 1))[..., None]
        col = col * (1 - teeth) + np.array([205, 222, 232], np.float32) * teeth
        inside = soft(inside.astype(np.float32), .8)[..., None]
        img = jaw * (1 - inside) + col * inside
    # eyelids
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
    # head motion + breathing
    a = math.radians(s["rot"])
    px, py = 392, 650
    rx = px + (XX - px) * math.cos(a) + (YY - py) * math.sin(a) - s["dx"]
    ry = py - (XX - px) * math.sin(a) + (YY - py) * math.cos(a) - s["nod"]
    mx = XX + HEAD * (rx - XX)
    my = YY + HEAD * (ry - YY)
    chest = np.exp(-(((XX - 390) / 170) ** 2 + ((YY - 730) / 110) ** 2))
    my += chest * 3.0 * math.sin(s["t"] * 1.7)
    return np.clip(remap(img, mx, my), 0, 255).astype(np.uint8)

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
            d.rounded_rectangle([W/2 - total/2 - 34, y - 6, W/2 + total/2 + 34, y + lh - 8], 26, fill=(14, 9, 6, 215), outline=GOLD, width=3)
        for i in line:
            ww = text_w(f, words[i])
            hot = i == active
            if hot:
                d.rounded_rectangle([x - ww - 10, y + 4, x + 10, y + lh - 16], 18, fill=GOLD)
            d.text((x, y + lh / 2 - 6), words[i], font=f, anchor="rm", direction="rtl", language="fa",
                   fill=(25, 15, 8) if hot else CREAM, stroke_width=0 if hot else 6, stroke_fill=(10, 6, 4))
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
    scenes = story["scenes"]
    await R.prepare_voice([s["say"] for s in scenes])
    audio, lines, t0 = [], [], 0.0
    for i, sc in enumerate(scenes):
        wav, timing, dur = await R.build_scene_audio(i, sc["say"], d, min_total=2.2, lead=.25 if i == 0 else 0,
                                                     final_pause=.8 if i == len(scenes) - 1 else .4)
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
    vig = (1 - .42 * np.clip(np.sqrt(((xx - W/2) / W) ** 2 + ((yy - H*.45) / H) ** 2) * 1.9 - .45, 0, 1))[..., None]

    frames = d / "frames"
    frames.mkdir()
    st = dict(brow=0, worry=0, smile=0, lid=0, rot=0, lift_l=0, lift_r=0)
    events = [(.05, "impact", .7)]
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
        # gestures: alternate right / left / both hands, rest between
        g = L["j"] % 4
        env = 1.0 if (talking and local > .25 and t < L["vb"] - .35) else 0.0
        beat = .78 + .22 * math.sin(t * 6.3)
        want_l = env * beat * (1 if g in (1, 2) else 0) * (.6 if L["emo"] == "sad" else 1)
        want_r = env * beat * (1 if g in (0, 2) else 0) * (.6 if L["emo"] == "sad" else 1)
        for key, goal, k in (("brow", brow, .14), ("worry", worry, .12), ("smile", smile, .12), ("lid", lid, .15),
                             ("rot", tilt, .07), ("lift_l", want_l, .13), ("lift_r", want_r, .13)):
            st[key] += (goal - st[key]) * k
        blink = max([1 - abs(t - b - .09) / .1 for b in blinks] + [0])
        chuckle = math.sin(t * 19) * 4 if (L["emo"] == "laugh" and local < 1.2) else 0
        frame = rig(dict(mouth=float(amp[f]), round=float(rnd_m[f]), blink=max(st["lid"], min(blink, 1)),
                         brow=st["brow"] - .25 * float(amp[f]), worry=st["worry"], smile=st["smile"],
                         rot=st["rot"] + 1.1 * math.sin(t * 1.3), nod=5 * float(amp[f]) + 2 * math.sin(t * 2.1) + chuckle,
                         dx=4 * math.sin(t * .8), lift_l=st["lift_l"], lift_r=st["lift_r"], t=t))
        # virtual camera: wide / medium / close, cut on each sentence, slow push
        shot = 0 if si == 0 and L["j"] == 0 else (2 if L["emo"] in ("shock", "sad", "laugh") else (0, 1, 0, 2)[L["j"] % 4])
        if shot != shot_prev:
            events.append((max(t - .1, 0), "whoosh", .45)); shot_prev = shot
        z, cx, cy = ((1.02, 378, 672), (1.2, 385, 640), (1.45, 390, 540))[shot]
        z += .045 * min(local / max(L["b"] - L["a"], 1), 1)
        cw, ch = BW / z, BH / z
        jolt = 9 * math.sin(local * 50) * max(0, 1 - local / .35) if L["emo"] == "shock" else 0
        x0 = min(max(cx - cw / 2 + jolt, 0), BW - cw); y0 = min(max(cy - ch / 2, 0), BH - ch)
        M = np.float32([[W / cw, 0, -x0 * W / cw], [0, H / ch, -y0 * H / ch]])
        out = cv2.warpAffine(frame, M, (W, H), flags=cv2.INTER_CUBIC)
        out = (out * vig).astype(np.uint8)

        im = Image.fromarray(cv2.cvtColor(out, cv2.COLOR_BGR2RGB)).convert("RGBA")
        over = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        dr = ImageDraw.Draw(over)
        for x, y, r, v in dust:
            yy_ = (y - t * v) % H; xx_ = x + 18 * math.sin(t * .6 + y)
            dr.ellipse([xx_ - r, yy_ - r, xx_ + r, yy_ + r], fill=(255, 215, 140, 70))
        dr.rounded_rectangle([60, 70, 60 + 960 * t / total, 80], 5, fill=GOLD)
        hook = sc["layout"] == "hook"
        title = story["hook"] if hook else (R.strip_marks(sc.get("title", "")) or "درس امروز")
        if hook or t - sc["_a"] < 3.2:
            draw_words(dr, R.fix_persian(R.strip_marks(title)).split(), -1, 230, 66 if hook else 54, pill=True)
        im.alpha_composite(over)
        if not hook:
            for k, key in enumerate(sc.get("keys", [])[:2]):
                at = sc["_a"] + (.5 + k * .45) * (sc["_b"] - sc["_a"]) * .7
                if 0 <= t - at < 2.0:
                    sticker(im, R.strip_marks(key["word"]), (250, 830)[(si + k) % 2], 430, t - at, tilt=(-7, 7)[(si + k) % 2])
        mark = {"shock": "!", "think": "؟", "laugh": "ها ها!"}.get(L["emo"])
        if mark and local < 1.4 and not hook:
            sticker(im, mark, 880, 620, local, 90, -10)
        over = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        dr = ImageDraw.Draw(over)
        words = L["words"]
        if words and L["a"] <= t:
            frac = min(max((t - L["va"]) / max(L["vb"] - L["va"], .2), 0), .999)
            weights = np.cumsum([len(w) + 1 for w in words])
            active = int(np.searchsorted(weights, frac * weights[-1], side="right"))
            chunk = active // 5 * 5
            draw_words(dr, words[chunk:chunk + 5], active - chunk, 1540, 62)
        dr.text((W / 2, 1840), "آقای استمرار", font=font(34, "Bold"), anchor="mm", direction="rtl", language="fa",
                fill=(243, 205, 110, 190))
        im.alpha_composite(over)
        im.convert("RGB").save(frames / f"{f:06d}.jpg", quality=92)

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
