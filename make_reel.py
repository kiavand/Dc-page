"""Persian Reel builder v8.0 (Dynamic Accents, Tick/Cross Symbols & Expressive Wolf Rig).

Input file (input.txt):
  # hook | tag
  [visual | wolf | dir] تیتر کوتاه :: متن کامل گفتار
"""
import array
import asyncio
import base64
import hashlib
import html
import io
import json
import math
import os
import random
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import wave
from pathlib import Path

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

W, H, FPS = 1080, 1920, 30
SAFE_TOP = 260
SAFE_SIDE = 76
MAX_CHARS = 72
OPENING_LEAD = 0.25
COVER_PAUSE = 0.35
COVER_MIN = 1.8
SCENE_PAUSE = 0.35
END_PAUSE = 0.40
XFADE = 0.25

GEMINI_MODEL = "gemini-3.8-flash-tts"
GEMINI_VOICE = "Algenib"
GEMINI_STYLE = "Say in a friendly, warm, confident and natural tone, in Iranian Persian (fa-IR)."
TTS_CACHE = os.environ.get("TTS_CACHE", "1") != "0"
BED_VOLUME = 0.32
SFX_VOLUME = 0.14
CRF_FINAL, PRESET_FINAL = 19, "medium"

BRAND_NAME = "آقای استمرار | Mr.Continuity"
CTA_SPEECH = "اگه برات مفید بود، ذخیره کن و برای دوستت بفرست."

FONT_LINK = ('<link rel="preconnect" href="https://fonts.googleapis.com">'
             '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
             '<link href="https://fonts.googleapis.com/css2?family=Lalezar&family=Vazirmatn:wght@400;600;700;800;900'
             '&display=swap" rel="stylesheet">')
FONT = "'Vazirmatn','Tahoma','DejaVu Sans',sans-serif"
DISPLAY = "'Lalezar','Vazirmatn','Tahoma','DejaVu Sans',sans-serif"

MARKS = re.compile("[\u064B-\u065F\u0670\u0640\u06D6-\u06ED]")
ZW = "\u200c"
PER = "\u0600-\u06FF"

# Dynamic color accents for rich, high-contrast minimalist scenes
ACCENT_CYCLE = [
    {"accent": "#F59E0B", "soft": "rgba(245,158,11,0.22)", "ok": "#10B981", "bad": "#EF4444"},
    {"accent": "#38BDF8", "soft": "rgba(56,189,248,0.22)", "ok": "#22C55E", "bad": "#F43F5E"},
    {"accent": "#A855F7", "soft": "rgba(168,85,247,0.22)", "ok": "#10B981", "bad": "#EF4444"},
    {"accent": "#10B981", "soft": "rgba(16,185,129,0.22)", "ok": "#34D399", "bad": "#F43F5E"},
    {"accent": "#FB7185", "soft": "rgba(251,113,133,0.22)", "ok": "#22C55E", "bad": "#EF4444"},
]


def strip_marks(s):
    return MARKS.sub("", (s or "").replace("\u06C0", "\u0647"))


def norm(s):
    return strip_marks(s).replace(ZW, "").replace("ي", "ی").replace("ك", "ک")


def fix_persian(s):
    s = (s or "").replace("ي", "ی").replace("ك", "ک")
    s = re.sub(r"[ \t]+", " ", s).strip()
    s = re.sub(rf"(?<![{PER}])(ن?می) (?=[{PER}])", rf"\1{ZW}", s)
    s = re.sub(rf"(?<![{PER}])(بی) (?=[{PER}]{{2,}})", rf"\1{ZW}", s)
    s = re.sub(rf"(?<=[{PER}]) (ها|های|هایی|هایش|هایت|هایم|هایمان|هایتان|هایشان)(?![{PER}])", rf"{ZW}\1", s)
    s = re.sub(rf"(?<=ه) (ام|ات|اش|ایم|اید|اند)(?![{PER}])", rf"{ZW}\1", s)
    s = re.sub(rf"(?<=[{PER}]) (تر|ترین)(?![{PER}])", rf"{ZW}\1", s)
    s = re.sub(rf"(?<=[{PER}]) ی(?![{PER}])", f"{ZW}ی", s)
    s = re.sub(rf"(?<=[{PER}])\?", "؟", s)
    s = re.sub(rf"(?<=[{PER}]),", "،", s)
    s = re.sub(rf"(?<=[{PER}]);", "؛", s)
    s = re.sub(r"\s+([،؛؟!:.])", r"\1", s)
    s = re.sub(rf"([،؛؟!:])(?=[{PER}])", r"\1 ", s)
    return s.translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


def clean_display(s):
    return re.sub(r"[\s،,؛;:.\-–—]+$", "", strip_marks(s)).strip()


def parse(text):
    hook, tag, scenes = None, None, []
    for raw in text.splitlines():
        line = fix_persian(raw.strip())
        if not line:
            continue
        if line.startswith("#") and hook is None:
            hook = line.lstrip("#").strip()
            if "|" in hook:
                hook, tag = [x.strip() for x in hook.split("|", 1)]
            continue

        visual, wolf, pdir = "stat", "happy", "up"
        m = re.match(r"^\[([^\]]+)\]\s*(.*)$", line)
        if m:
            parts = [p.strip().lower() for p in m.group(1).split("|")]
            if parts and parts[0]:
                visual = parts[0]
            if len(parts) > 1 and parts[1]:
                wolf = parts[1]
            if len(parts) > 2 and parts[2]:
                pdir = parts[2]
            line = m.group(2).strip()

        title, body = "", line
        if "::" in line:
            title, body = [x.strip() for x in line.split("::", 1)]
        if not title:
            title = " ".join(clean_display(body).split()[:3])
        scenes.append({"title": title, "text": body, "visual": visual, "wolf": wolf, "dir": pdir})

    if hook is None and scenes:
        hook = re.split(r"[.؟?!]", scenes[0]["text"])[0].strip()
    return hook or "آقای استمرار", tag, scenes


# ------------------------------------------------------------------ Gemini TTS
class TTSQuotaExhausted(RuntimeError):
    pass


class TTSConfigError(RuntimeError):
    pass


EXIT_QUOTA, EXIT_CONFIG = 3, 4


def notify_telegram(text):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        return
    try:
        data = urllib.parse.urlencode({"chat_id": chat, "text": text[:3900]}).encode("utf-8")
        req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data)
        urllib.request.urlopen(req, timeout=20).read()
    except Exception:
        pass


def _pcm_to_wav(raw, mime=""):
    if raw[:4] == b"RIFF":
        return raw
    m = re.search(r"rate=(\d+)", mime or "")
    rate = int(m.group(1)) if m else 24000
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(raw)
    return buf.getvalue()


def _gemini_request(text, api_key):
    url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
           f"{GEMINI_MODEL}:generateContent?key={urllib.parse.quote(api_key)}")
    payload = json.dumps({
        "contents": [{"parts": [{"text": f"{GEMINI_STYLE}\n\n{text}"}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": GEMINI_VOICE}}},
        },
    }).encode("utf-8")
    req = urllib.request.Request(url, data=payload,
                                 headers={"Content-Type": "application/json", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")
        if e.code == 429 or "RESOURCE_EXHAUSTED" in body:
            notify_telegram("⛔ سهمیه روزانه صدای Gemini TTS تمام شد. ساخت ویدیوها موقتاً متوقف شد.")
            raise TTSQuotaExhausted("Gemini TTS quota exhausted")
        if e.code in (401, 403):
            notify_telegram("⛔ کلید GEMINI_API_KEY نامعتبر است.")
            raise TTSConfigError("Invalid GEMINI_API_KEY")
        raise RuntimeError(f"Gemini TTS HTTP {e.code}: {body[:200]}")

    for cand in data.get("candidates") or []:
        for part in (cand.get("content") or {}).get("parts") or []:
            inline = part.get("inlineData") or part.get("inline_data")
            if inline and inline.get("data"):
                return _pcm_to_wav(base64.b64decode(inline["data"]),
                                   inline.get("mimeType") or inline.get("mime_type") or "")
    raise RuntimeError("Gemini TTS returned no audio")


async def synth(text):
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise TTSConfigError("Missing GEMINI_API_KEY")
    cache_dir = Path(os.environ.get("TTS_CACHE_DIR", ".tts_cache"))
    cache_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(f"{GEMINI_MODEL}|{GEMINI_VOICE}|{text}".encode("utf-8")).hexdigest()[:24]
    cached = cache_dir / f"{key}.wav"
    if TTS_CACHE and cached.exists() and cached.stat().st_size > 800:
        return cached.read_bytes()
    wav = await asyncio.to_thread(_gemini_request, text, api_key)
    if TTS_CACHE:
        cached.write_bytes(wav)
    return wav


def _wav_samples(wav_bytes):
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        rate = wf.getframerate()
        ch = wf.getnchannels()
        raw = wf.readframes(wf.getnframes())
    a = array.array("h")
    a.frombytes(raw[:len(raw) - len(raw) % 2])
    if ch > 1:
        a = array.array("h", (sum(a[i:i + ch]) // ch for i in range(0, len(a) - ch + 1, ch)))
    return a, rate


def _envelope_db(s, rate, hop):
    env = []
    for i in range(0, max(1, len(s) - hop), hop):
        w = s[i:i + hop]
        rms = math.sqrt(sum(x * x for x in w) / len(w)) if w else 0.0
        env.append(20.0 * math.log10(rms / 32768.0 + 1e-9))
    return env


def split_narration(wav, texts):
    if len(texts) <= 1:
        return [wav]
    s, rate = _wav_samples(wav)
    hop = max(1, int(rate * 0.01))
    env = _envelope_db(s, rate, hop)
    total_frames = len(env)
    weights = [max(1, len(strip_marks(t))) for t in texts]
    tot_w = sum(weights)

    cuts = []
    acc = 0
    for w in weights[:-1]:
        acc += w
        target = int(total_frames * (acc / tot_w))
        lo = max(10, target - int(1.2 / 0.01))
        hi = min(total_frames - 10, target + int(1.2 / 0.01))
        if hi <= lo:
            best = max(0, min(total_frames - 1, target))
        else:
            best = min(range(lo, hi), key=lambda idx: env[idx])
        cuts.append(best * 0.01)

    pts = [0.0] + cuts + [len(s) / rate]
    parts = []
    for a, b in zip(pts, pts[1:]):
        seg = s[int(a * rate):int(b * rate)]
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(rate)
            wf.writeframes(seg.tobytes())
        parts.append(buf.getvalue())
    return parts


def num_to_words_fa(n):
    if n < 0:
        return "منفی " + num_to_words_fa(-n)
    ones = ["", "یک", "دو", "سه", "چهار", "پنج", "شش", "هفت", "هشت", "نه",
            "ده", "یازده", "دوازده", "سیزده", "چهارده", "پانزده", "شانزده", "هفده", "هجده", "نوزده"]
    tens = ["", "", "بیست", "سی", "چهل", "پنجاه", "شصت", "هفتاد", "هشتاد", "نود"]
    hundreds = ["", "صد", "دویست", "سیصد", "چهارصد", "پانصد", "ششصد", "هفتصد", "هشتصد", "نهصد"]
    if n == 0:
        return "صفر"
    if n < 20:
        return ones[n]
    if n < 100:
        return tens[n // 10] + (" و " + ones[n % 10] if n % 10 else "")
    if n < 1000:
        return hundreds[n // 100] + (" و " + num_to_words_fa(n % 100) if n % 100 else "")
    for val, name in ((1_000_000_000, "میلیارد"), (1_000_000, "میلیون"), (1000, "هزار")):
        if n >= val:
            head = "" if (val == 1000 and n // val == 1) else num_to_words_fa(n // val) + " "
            return head + name + (" و " + num_to_words_fa(n % val) if n % val else "")
    return str(n)


def speakable(text):
    t = text.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789"))
    t = re.sub(r"(\d+)\s*[%٪]", lambda m: num_to_words_fa(int(m.group(1))) + " درصد", t)
    t = re.sub(r"\b\d{1,12}\b", lambda m: num_to_words_fa(int(m.group(0))), t)
    return t


# ------------------------------------------------------------------ Audio helpers
def run(cmd):
    p = subprocess.run([str(x) for x in cmd], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"Command failed: {' '.join(str(x) for x in cmd[:6])}\n{p.stderr[-800:]}")
    return p.stdout


def duration(path):
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
               "-of", "default=noprint_wrappers=1:nokey=1", str(path)])
    return float(out.strip())


def to_wav(src, dst, pad):
    run(["ffmpeg", "-y", "-i", str(src),
         "-af", f"silenceremove=start_periods=1:start_threshold=-42dB:start_duration=0.05,"
                f"areverse,silenceremove=start_periods=1:start_threshold=-42dB:start_duration=0.08,"
                f"areverse,apad=pad_dur={pad:.3f}",
         "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le", str(dst)])


def silence_wav(dst, seconds):
    run(["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
         "-t", f"{max(0.02, seconds):.3f}", "-c:a", "pcm_s16le", str(dst)])


def concat_wavs(paths, dst, d):
    lst = d / f"cat_{os.urandom(3).hex()}.txt"
    lines = [f"file '{Path(p).resolve().as_posix()}'" for p in paths]
    lst.write_text("\n".join(lines), encoding="utf-8")
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(dst)])


def make_sfx(events, total, path):
    rate = 48000
    n = max(1, int(total * rate))
    buf = [0.0] * n
    rnd = random.Random(42)

    def add_tone(t0, dur, f0, f1, vol):
        s0 = int(t0 * rate)
        m = int(dur * rate)
        for i in range(m):
            if s0 + i >= n:
                break
            p = i / max(1, m)
            freq = f0 + (f1 - f0) * p
            env = math.sin(math.pi * p) ** 1.5
            buf[s0 + i] += math.sin(2 * math.pi * freq * (i / rate)) * env * vol

    for t0, kind in events:
        if kind == "impact":
            add_tone(t0, 0.35, 130, 42, 0.45)
        elif kind == "whoosh":
            s0 = int(t0 * rate)
            m = int(0.32 * rate)
            for i in range(m):
                if s0 + i >= n:
                    break
                p = i / max(1, m)
                buf[s0 + i] += rnd.uniform(-1, 1) * (math.sin(math.pi * p) ** 2) * 0.22
        elif kind == "pop":
            add_tone(t0, 0.09, 420, 820, 0.35)

    out = array.array("h", (max(-32767, min(32767, int(x * 32767))) for x in buf))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(out.tobytes())


def make_bed(total, path):
    rate = 48000
    n = max(1, int(total * rate))
    freqs = (110.0, 164.81, 220.0, 261.63)
    out = array.array("h")
    for i in range(n):
        t = i / rate
        fade = min(1.0, t / 1.2, max(0.0, (total - t) / 1.5))
        s = sum(math.sin(2 * math.pi * f * t + idx) for idx, f in enumerate(freqs)) / len(freqs)
        out.append(int(s * fade * 0.14 * 32767))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(out.tobytes())


# ------------------------------------------------------------------ Expressive Wolf Rig + Directional Pointers
def pointer_arrow_svg(pdir, accent):
    if not pdir or pdir == "none":
        return ""
    angles = {
        "right": 0,
        "down": 90,
        "left": 180,
        "up": 270,
        "up_right": 315,
        "up_left": 225,
    }
    deg = angles.get(pdir, 270)
    return f"""
    <div class="dir-arrow" style="transform: rotate({deg}deg);">
      <svg width="56" height="56" viewBox="0 0 24 24" fill="none">
        <path d="M5 12H18M18 12L12.5 6.5M18 12L12.5 17.5"
              stroke="{accent}" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round"/>
      </svg>
    </div>"""


def wolf_svg(wolf="happy", pdir="up", pal=None):
    if wolf == "none":
        return ""
    pal = pal or ACCENT_CYCLE[0]
    accent = pal["accent"]
    suit = (wolf == "suit")
    shirt_color = "#1E293B" if suit else "#F8FAFC"
    shirt_stroke = accent if suit else "#0F172A"

    eyes_svg = """
      <circle cx="95" cy="67" r="5" fill="#0F172A"/>
      <circle cx="96.5" cy="65.5" r="1.8" fill="#FFFFFF"/>
      <circle cx="117" cy="67" r="5" fill="#0F172A"/>
      <circle cx="118.5" cy="65.5" r="1.8" fill="#FFFFFF"/>
    """
    brows_svg = ""
    mouth_svg = '<path d="M115 86 Q125 93 135 86" stroke="#0F172A" stroke-width="2.8" stroke-linecap="round"/>'
    extra_fx = ""

    if wolf == "happy":
        mouth_svg = '<path d="M113 85 Q125 97 137 85 Z" fill="#EF4444" stroke="#0F172A" stroke-width="2.2"/>'
        extra_fx = f'<circle cx="152" cy="40" r="5" fill="{accent}"/>'
    elif wolf == "sad":
        brows_svg = """
          <line x1="88" y1="60" x2="101" y2="56" stroke="#0F172A" stroke-width="2.6" stroke-linecap="round"/>
          <line x1="112" y1="56" x2="125" y2="60" stroke="#0F172A" stroke-width="2.6" stroke-linecap="round"/>
        """
        mouth_svg = '<path d="M115 92 Q125 84 135 92" stroke="#0F172A" stroke-width="2.8" stroke-linecap="round"/>'
    elif wolf == "cry":
        brows_svg = """
          <line x1="87" y1="61" x2="101" y2="55" stroke="#0F172A" stroke-width="2.8" stroke-linecap="round"/>
          <line x1="112" y1="55" x2="126" y2="61" stroke="#0F172A" stroke-width="2.8" stroke-linecap="round"/>
        """
        mouth_svg = '<ellipse cx="125" cy="91" rx="8" ry="6" fill="#0F172A"/>'
        extra_fx = """
          <path d="M95 73 C91 81, 91 88, 95 90 C99 88, 99 81, 95 73 Z" fill="#38BDF8"/>
          <path d="M117 73 C113 81, 113 88, 117 90 C121 88, 121 81, 117 73 Z" fill="#38BDF8"/>
        """
    elif wolf == "upset":
        brows_svg = """
          <line x1="88" y1="56" x2="102" y2="62" stroke="#0F172A" stroke-width="3" stroke-linecap="round"/>
          <line x1="111" y1="62" x2="125" y2="56" stroke="#0F172A" stroke-width="3" stroke-linecap="round"/>
        """
        mouth_svg = '<path d="M115 89 L135 89" stroke="#0F172A" stroke-width="3" stroke-linecap="round"/>'
    elif wolf == "question":
        eyes_svg = """
          <circle cx="95" cy="67" r="6" fill="#0F172A"/>
          <circle cx="96.5" cy="65" r="2" fill="#FFFFFF"/>
          <circle cx="117" cy="66" r="4.5" fill="#0F172A"/>
        """
        mouth_svg = '<circle cx="125" cy="89" r="5" fill="none" stroke="#0F172A" stroke-width="2.6"/>'
        extra_fx = f'<text x="150" y="42" fill="{accent}" font-size="30" font-weight="900">؟</text>'
    elif wolf == "understand":
        mouth_svg = '<path d="M114 86 Q125 95 136 86" stroke="#0F172A" stroke-width="2.8" stroke-linecap="round"/>'
        extra_fx = f"""
          <circle cx="148" cy="34" r="13" fill="{accent}" opacity="0.25"/>
          <path d="M148 25 L148 39 M141 32 L155 32" stroke="{accent}" stroke-width="3" stroke-linecap="round"/>
        """
    elif wolf == "fear":
        eyes_svg = """
          <circle cx="95" cy="67" r="7.5" fill="#FFFFFF" stroke="#0F172A" stroke-width="2.5"/>
          <circle cx="96" cy="67" r="3" fill="#0F172A"/>
          <circle cx="117" cy="67" r="7.5" fill="#FFFFFF" stroke="#0F172A" stroke-width="2.5"/>
          <circle cx="118" cy="67" r="3" fill="#0F172A"/>
        """
        mouth_svg = '<ellipse cx="125" cy="91" rx="7" ry="8" fill="#0F172A"/>'
    elif wolf == "run":
        extra_fx = f"""
          <line x1="22" y1="125" x2="52" y2="125" stroke="{accent}" stroke-width="3.5" stroke-linecap="round"/>
          <line x1="16" y1="145" x2="48" y2="145" stroke="#94A3B8" stroke-width="3" stroke-linecap="round"/>
        """
    elif wolf == "choice":
        extra_fx = f"""
          <text x="148" y="38" fill="#22C55E" font-size="22" font-weight="900">✓</text>
          <text x="52" y="38" fill="#EF4444" font-size="22" font-weight="900">✕</text>
        """

    tie = f'<polygon points="101,115 95,148 101,157 107,148" fill="{accent}"/>' if suit else ""
    run_cls = " wolf-run" if wolf == "run" else ""

    return f"""
    <div class="wolf-wrap{run_cls}">
      <div class="wolf-glow" style="background: radial-gradient(circle, {pal['soft']} 0%, transparent 72%);"></div>
      {pointer_arrow_svg(pdir, accent)}
      <svg width="235" height="245" viewBox="0 0 215 230" fill="none" xmlns="http://www.w3.org/2000/svg">
        <path d="M62 162 C28 158, 22 128, 42 122 C54 118, 64 136, 70 148 Z"
              fill="#64748B" stroke="#0F172A" stroke-width="3"/>
        <path d="M35 130 C28 124, 34 118, 44 122" stroke="#F8FAFC" stroke-width="4" stroke-linecap="round"/>

        <rect x="78" y="172" width="16" height="36" rx="7" fill="#64748B" stroke="#0F172A" stroke-width="3"/>
        <rect x="108" y="172" width="16" height="36" rx="7" fill="#64748B" stroke="#0F172A" stroke-width="3"/>
        <ellipse cx="88" cy="208" rx="13" ry="6" fill="#E2E8F0"/>
        <ellipse cx="118" cy="208" rx="13" ry="6" fill="#E2E8F0"/>

        <rect x="70" y="106" width="62" height="72" rx="22"
              fill="{shirt_color}" stroke="{shirt_stroke}" stroke-width="3.5"/>
        {tie}

        <polygon points="68,54 62,20 88,42" fill="#475569" stroke="#0F172A" stroke-width="3"/>
        <polygon points="71,49 67,28 83,42" fill="#CBD5E1"/>
        <polygon points="118,42 140,18 134,54" fill="#475569" stroke="#0F172A" stroke-width="3"/>
        <polygon points="121,42 135,27 131,49" fill="#CBD5E1"/>

        <ellipse cx="101" cy="74" rx="37" ry="33" fill="#64748B" stroke="#0F172A" stroke-width="3.5"/>
        <path d="M72 78 C78 96, 124 96, 130 78 C122 84, 80 84, 72 78 Z" fill="#E2E8F0"/>
        <ellipse cx="123" cy="79" rx="18" ry="13" fill="#F8FAFC" stroke="#0F172A" stroke-width="3"/>
        <ellipse cx="136" cy="75" rx="6" ry="4.5" fill="#0F172A"/>
        {eyes_svg}
        {brows_svg}
        {mouth_svg}

        <path d="M67 52 C70 30, 128 30, 132 52 Z" fill="#F8FAFC" stroke="#0F172A" stroke-width="3.5"/>
        <path d="M88 34 L112 34" stroke="{accent}" stroke-width="3.5" stroke-linecap="round"/>
        <path d="M95 51 L148 53 C152 53, 152 58, 145 58 L95 56 Z" fill="#CBD5E1" stroke="#0F172A" stroke-width="3"/>

        <rect x="56" y="116" width="15" height="42" rx="7.5" transform="rotate(12 56 116)"
              fill="{shirt_color}" stroke="{shirt_stroke}" stroke-width="3"/>
        <rect x="131" y="116" width="15" height="42" rx="7.5" transform="rotate(-12 131 116)"
              fill="{shirt_color}" stroke="{shirt_stroke}" stroke-width="3"/>
        {extra_fx}
      </svg>
    </div>"""


# ------------------------------------------------------------------ Visual Stage Templates (with ✓ and ✕)
def stage_graphic(visual, title, body, idx, pal):
    clean_body = clean_display(body)
    nums = re.findall(r"[۰-۹0-9,،.+٪$]+", clean_body)
    big_num = nums[0] if nums else "۱۰۰٪"
    accent = pal["accent"]
    ok_c = pal["ok"]
    bad_c = pal["bad"]

    if visual in ("compare", "choice"):
        parts = re.split(r"\s+(?:در برابر|یا|ولی|اما|و)\s+", title)
        right_lbl = parts[0] if parts else "گزینه اول"
        left_lbl = parts[1] if len(parts) > 1 else "گزینه دوم"
        return f"""
        <div class="stage-grid-2">
          <div class="node-col">
            <div class="circle-icon" style="border-color: {ok_c};">
              <span class="sym-big" style="color: {ok_c};">✓</span>
            </div>
            <div class="node-label">{html.escape(right_lbl)}</div>
          </div>
          <div class="v-dashed"></div>
          <div class="node-col">
            <div class="circle-icon" style="border-color: {bad_c};">
              <span class="sym-big" style="color: {bad_c};">✕</span>
            </div>
            <div class="node-label">{html.escape(left_lbl)}</div>
          </div>
        </div>"""

    if visual == "verdict":
        is_bad = any(k in norm(title + " " + clean_body) for k in ("غلط", "اشتباه", "ممنوع", "بده", "نکن"))
        sym = "✕" if is_bad else "✓"
        col = bad_c if is_bad else ok_c
        return f"""
        <div class="outline-box center-box" style="border-color: {col};">
          <div class="verdict-circle" style="background: {col}; color: #09090B;">{sym}</div>
          <div class="stat-main" style="color: {col};">{html.escape(title)}</div>
          <div class="stat-sub">{html.escape(clean_body[:70])}</div>
        </div>"""

    if visual == "checklist":
        chunks = [c.strip() for c in re.split(r"[،؛.]", clean_body) if len(c.strip()) > 3][:3]
        while len(chunks) < 3:
            chunks.append(["اشتباه رایج اول", "استمرار روزانه", "اقدام هدفمند"][len(chunks)])
        rows = ""
        for i, item in enumerate(chunks):
            is_ok = (i > 0)
            mark = "✓" if is_ok else "✕"
            bg_c = ok_c if is_ok else bad_c
            rows += f"""
            <div class="chk-row">
              <span class="chk-badge" style="background: {bg_c}; color: #09090B;">{mark}</span>
              <span class="chk-text">{html.escape(item[:30])}</span>
            </div>"""
        return f"""
        <div class="outline-box" style="border-color: {accent};">
          <div class="box-pill" style="border-color: {accent};">{html.escape(title)}</div>
          {rows}
        </div>"""

    if visual == "curve":
        return f"""
        <div class="chart-box">
          <div class="stat-top">روند استمرار<br><span style="color: {accent};">{html.escape(big_num)}</span></div>
          <svg width="780" height="480" viewBox="0 0 780 480" fill="none">
            <line x1="90" y1="420" x2="720" y2="420" stroke="#94A3B8" stroke-width="3"/>
            <line x1="90" y1="420" x2="90" y2="40" stroke="#94A3B8" stroke-width="3"/>
            <path d="M110 405 C 320 395, 510 285, 665 65" stroke="{accent}" stroke-width="7" stroke-linecap="round"/>
            <circle cx="665" cy="65" r="13" fill="{accent}"/>
            <rect x="230" y="325" width="185" height="42" rx="10" fill="#111827" stroke="{bad_c}" stroke-width="2"/>
            <text x="322" y="353" fill="#F8FAFC" font-size="22" font-family="Vazirmatn, Tahoma, sans-serif" text-anchor="middle">✕ فقط شانس!</text>
            <rect x="445" y="275" width="205" height="42" rx="10" fill="#111827" stroke="{ok_c}" stroke-width="2"/>
            <text x="547" y="303" fill="#F8FAFC" font-size="22" font-family="Vazirmatn, Tahoma, sans-serif" text-anchor="middle">✓ اثر مرکب</text>
          </svg>
        </div>"""

    if visual == "steps":
        return f"""
        <div class="steps-box">
          <div class="step-metric">
            <div class="step-sub">گام عملی</div>
            <div class="step-val" style="color: {accent};">{html.escape(big_num)}</div>
          </div>
          <svg width="820" height="340" viewBox="0 0 820 340" fill="none">
            <rect x="120" y="220" width="170" height="44" rx="10" fill="#111827" stroke="#94A3B8" stroke-width="3"/>
            <rect x="315" y="165" width="170" height="44" rx="10" fill="#111827" stroke="{accent}" stroke-width="3"/>
            <rect x="510" y="110" width="170" height="44" rx="10" fill="#111827" stroke="{ok_c}" stroke-width="3.5"/>
            <path d="M290 242 L315 187 M485 187 L510 132" stroke="{accent}" stroke-width="3" stroke-dasharray="6 5"/>
          </svg>
        </div>"""

    if visual == "launch":
        return f"""
        <div class="launch-box">
          <div class="ver-tag" style="border-color: {accent}; color: {accent};">نسخه {(idx % 3) + 1}</div>
          <svg width="310" height="330" viewBox="0 0 240 260" fill="none">
            <path d="M120 25 C155 70, 160 130, 148 180 L92 180 C80 130, 85 70, 120 25 Z"
                  fill="#111827" stroke="{accent}" stroke-width="5"/>
            <circle cx="120" cy="105" r="18" stroke="#FFFFFF" stroke-width="4"/>
            <path d="M92 145 L62 180 L92 180 Z" fill="{accent}"/>
            <path d="M148 145 L178 180 L148 180 Z" fill="{accent}"/>
            <path d="M104 190 Q120 240 136 190" stroke="{ok_c}" stroke-width="5" stroke-linecap="round"/>
          </svg>
        </div>"""

    return f"""
    <div class="outline-box center-box" style="border-color: {accent};">
      <div class="stat-main" style="color: {accent};">{html.escape(title)}</div>
      <div class="stat-sub">{html.escape(clean_body[:70])}</div>
    </div>"""


def scene_html(title, body, visual, wolf, pdir, idx, total_scenes):
    pal = ACCENT_CYCLE[idx % len(ACCENT_CYCLE)]
    accent = pal["accent"]
    prog = int(((idx + 1) / max(1, total_scenes)) * 100)

    return f"""<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
{FONT_LINK}
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    width: {W}px; height: {H}px; overflow: hidden;
    background: #060608;
    background-image: radial-gradient(rgba(255,255,255,0.08) 1px, transparent 0);
    background-size: 28px 28px;
    color: #FFFFFF;
    font-family: {FONT};
    position: relative;
  }}
  .top-bar {{
    position: absolute; top: 140px; left: 140px; right: 140px; height: 5px;
    background: rgba(255,255,255,0.12); border-radius: 99px; overflow: hidden;
  }}
  .top-bar > span {{
    display: block; height: 100%; width: {prog}%; background: {accent};
  }}
  .pill-header {{
    position: absolute; top: {SAFE_TOP}px; left: 50%; transform: translateX(-50%);
    background: #F8FAFC; color: #09090B;
    border: 3px solid {accent};
    font-weight: 900; font-size: 40px;
    padding: 14px 44px; border-radius: 999px;
    white-space: nowrap;
    box-shadow: 0 0 36px {pal['soft']};
  }}
  .stage-area {{
    position: absolute; top: 405px; left: {SAFE_SIDE}px; right: {SAFE_SIDE}px; height: 810px;
    display: flex; align-items: center; justify-content: center;
  }}
  .stage-grid-2 {{
    display: flex; align-items: center; justify-content: space-around; width: 100%;
  }}
  .node-col {{ display: flex; flex-direction: column; align-items: center; gap: 24px; }}
  .circle-icon {{
    width: 155px; height: 155px; border-radius: 50%;
    border: 4px solid #FFFFFF; background: #0D0E12;
    display: flex; align-items: center; justify-content: center;
  }}
  .sym-big {{ font-size: 74px; font-weight: 900; line-height: 1; }}
  .verdict-circle {{
    width: 92px; height: 92px; border-radius: 50%;
    font-size: 52px; font-weight: 900;
    display: flex; align-items: center; justify-content: center;
    margin: 0 auto 22px;
  }}
  .node-label {{ font-size: 40px; font-weight: 800; }}
  .v-dashed {{ height: 340px; border-left: 3px dashed rgba(255,255,255,0.28); }}
  .outline-box {{
    width: 820px; border: 3px solid rgba(255,255,255,0.75);
    border-radius: 32px; padding: 54px 44px 44px; position: relative;
    background: rgba(12,13,18,0.88);
  }}
  .center-box {{ text-align: center; padding: 58px 48px; }}
  .box-pill {{
    position: absolute; top: -28px; left: 50%; transform: translateX(-50%);
    background: #111827; border: 2.5px solid #FFFFFF; color: #FFFFFF;
    padding: 8px 32px; border-radius: 999px; font-size: 30px; font-weight: 800;
  }}
  .chk-row {{
    display: flex; align-items: center; gap: 24px;
    padding: 18px 16px; border-bottom: 1px solid rgba(255,255,255,0.1);
    font-size: 36px; font-weight: 700;
  }}
  .chk-row:last-child {{ border-bottom: none; }}
  .chk-badge {{
    width: 52px; height: 52px; border-radius: 50%;
    display: flex; align-items: center; justify-content: center;
    font-size: 30px; font-weight: 900; flex-shrink: 0;
  }}
  .stat-main {{ font-family: {DISPLAY}; font-size: 70px; line-height: 1.25; margin-bottom: 20px; }}
  .stat-sub {{ font-size: 36px; color: #E2E8F0; line-height: 1.55; font-weight: 600; }}
  .chart-box, .steps-box, .launch-box {{
    display: flex; flex-direction: column; align-items: center; width: 100%;
  }}
  .stat-top {{ text-align: center; font-size: 30px; color: #94A3B8; margin-bottom: 10px; }}
  .stat-top span {{ font-size: 58px; font-weight: 900; }}
  .step-metric {{ text-align: center; margin-bottom: 14px; }}
  .step-sub {{ font-size: 30px; color: #94A3B8; }}
  .step-val {{ font-size: 64px; font-weight: 900; }}
  .ver-tag {{
    border: 2.5px solid #FFFFFF; border-radius: 16px; padding: 10px 28px;
    font-size: 34px; font-weight: 800; margin-bottom: 22px;
  }}
  .caption-strip {{
    position: absolute; bottom: 420px; left: {SAFE_SIDE}px; right: {SAFE_SIDE}px;
    text-align: center; font-size: 36px; font-weight: 700; color: #F1F5F9;
    line-height: 1.5; text-shadow: 0 2px 14px #000;
  }}
  .floor-line {{
    position: absolute; bottom: 355px; left: 0; right: 0;
    border-top: 4px dashed rgba(255,255,255,0.34);
  }}
  .wolf-wrap {{
    position: absolute; bottom: 346px; right: 135px;
    display: flex; align-items: center; justify-content: center;
  }}
  .wolf-run {{ right: 195px; }}
  .wolf-glow {{
    position: absolute; width: 230px; height: 230px; border-radius: 50%;
    z-index: -1;
  }}
  .dir-arrow {{
    position: absolute; top: -48px; left: 50%; margin-left: -28px;
  }}
  .watermark {{
    position: absolute; bottom: 295px; left: 50%; transform: translateX(-50%);
    font-size: 24px; color: rgba(255,255,255,0.42);
  }}
</style>
</head>
<body>
  <div class="top-bar"><span></span></div>
  <div class="pill-header">{html.escape(title)}</div>
  <div class="stage-area">
    {stage_graphic(visual, title, body, idx, pal)}
  </div>
  <div class="caption-strip">{html.escape(clean_display(body))}</div>
  <div class="floor-line"></div>
  {wolf_svg(wolf, pdir, pal)}
  <div class="watermark">{html.escape(BRAND_NAME)}</div>
</body>
</html>"""


async def render_frames(html_jobs):
    from playwright.async_api import async_playwright
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page(viewport={"width": W, "height": H}, device_scale_factor=1)
        for html_str, png_path in html_jobs:
            await page.set_content(html_str, wait_until="load")
            try:
                await asyncio.wait_for(page.evaluate("document.fonts.ready"), timeout=4.0)
            except Exception:
                pass
            await page.screenshot(path=str(png_path))
        await browser.close()


def render_clip(png_path, dur, out_mp4):
    frames = max(1, int(round(dur * FPS)))
    vf = (f"scale=1110:1974,"
          f"zoompan=z='1+0.025*on/{frames}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
          f"d={frames}:s={W}x{H}:fps={FPS},format=yuv420p")
    run(["ffmpeg", "-y", "-loop", "1", "-i", str(png_path),
         "-vf", vf, "-t", f"{dur:.3f}", "-r", str(FPS),
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(out_mp4)])


async def build(hook, scenes, d, dst):
    all_items = [{"title": hook, "text": hook, "visual": "compare", "wolf": "question", "dir": "up"}] + scenes
    all_items.append({"title": "آقای استمرار", "text": CTA_SPEECH, "visual": "curve", "wolf": "suit", "dir": "up_right"})

    spoken_list = [speakable(item["text"]) for item in all_items]
    full_tts_text = "\n".join(spoken_list)
    full_wav = await synth(full_tts_text)
    wav_parts = split_narration(full_wav, spoken_list)

    html_jobs = []
    audio_parts = []
    clips = []
    sfx_events = [(0.05, "impact")]
    t_cursor = 0.0

    for idx, (item, raw_w) in enumerate(zip(all_items, wav_parts)):
        raw_p = d / f"raw_{idx}.wav"
        pad_p = d / f"pad_{idx}.wav"
        raw_p.write_bytes(raw_w)
        pad = COVER_PAUSE if idx == 0 else (END_PAUSE if idx == len(all_items) - 1 else SCENE_PAUSE)
        to_wav(raw_p, pad_p, pad)
        dur = max(COVER_MIN if idx == 0 else 1.5, duration(pad_p))
        if duration(pad_p) < dur:
            sil = d / f"sil_{idx}.wav"
            silence_wav(sil, dur - duration(pad_p))
            merged = d / f"m_{idx}.wav"
            concat_wavs([pad_p, sil], merged, d)
            pad_p = merged

        audio_parts.append(pad_p)
        if idx > 0:
            sfx_events.append((t_cursor, "whoosh" if idx % 2 else "pop"))
        t_cursor += dur

        png_p = d / f"frame_{idx}.png"
        mp4_p = d / f"clip_{idx}.mp4"
        html_jobs.append((
            scene_html(item["title"], item["text"], item["visual"],
                       item["wolf"], item.get("dir", "up"), idx, len(all_items)),
            png_p
        ))
        clips.append((png_p, dur, mp4_p))

    await render_frames(html_jobs)
    for png_p, dur, mp4_p in clips:
        render_clip(png_p, dur, mp4_p)

    voice_wav = d / "voice.wav"
    concat_wavs(audio_parts, voice_wav, d)
    total_dur = duration(voice_wav)

    sfx_wav = d / "sfx.wav"
    bed_wav = d / "bed.wav"
    make_sfx(sfx_events, total_dur, sfx_wav)
    make_bed(total_dur, bed_wav)

    vid_list = d / "vids.txt"
    vid_list.write_text("\n".join(f"file '{c[2].resolve().as_posix()}'" for c in clips), encoding="utf-8")
    raw_vid = d / "raw_vid.mp4"
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(vid_list), "-c", "copy", str(raw_vid)])

    Path(dst).parent.mkdir(parents=True, exist_ok=True)
    run([
        "ffmpeg", "-y",
        "-i", str(raw_vid),
        "-i", str(voice_wav),
        "-i", str(sfx_wav),
        "-i", str(bed_wav),
        "-filter_complex",
        f"[1:a]aresample=48000,highpass=f=85,acompressor=threshold=-18dB:ratio=3,asplit=2[vx][vx_sc];"
        f"[2:a]volume={SFX_VOLUME}[s];"
        f"[3:a]volume={BED_VOLUME}[b];"
        f"[b][vx_sc]sidechaincompress=threshold=0.02:ratio=6:attack=20:release=250[bd];"
        f"[vx][s][bd]amix=inputs=3:duration=first:dropout_transition=2[a]",
        "-map", "0:v", "-map", "[a]",
        "-c:v", "libx264", "-crf", str(CRF_FINAL), "-preset", PRESET_FINAL, "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(dst)
    ])


def main():
    if len(sys.argv) < 3:
        sys.exit("Usage: python make_reel.py input.txt out/reel.mp4")
    src = Path(sys.argv[1]).read_text(encoding="utf-8")
    hook, _, scenes = parse(src)
    with tempfile.TemporaryDirectory() as td:
        try:
            asyncio.run(build(hook, scenes, Path(td), sys.argv[2]))
        except TTSQuotaExhausted:
            sys.exit(EXIT_QUOTA)
        except TTSConfigError:
            sys.exit(EXIT_CONFIG)


if __name__ == "__main__":
    main()
