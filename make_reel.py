"""Persian explainer-Reel builder v8 - "Mr. Estemrar's Case Files" (the wolf agent, dark-gold dossier look).

Look (copied from the reference video): pure black stage, one dashed ground line, a small white pill title per
scene, minimal white line-art diagrams (compare cards, check-lists, big counters, growth graphs, stairs, bars,
crowds, timelines, loops ...) that pop / draw in exactly when the narrator says the matching sentence, and ONE
recurring character (the wolf in the black suit) who stands on the ground line and reacts in a new pose.

Input  : a storyboard JSON (made by bot.py) -> see normalize_story() for the schema.
Usage  : python make_reel.py job.json out/reel.mp4
Output : reel.mp4 (1080x1920, 30 fps) in the given folder.
Voice  : Gemini TTS (Algenib), one request per reel, cached; stops + notifies when the free quota ends.
Render : every scene is an HTML page with a deterministic seek(t) animation; Chromium (Playwright) screenshots
         the frames, ffmpeg adds voice + sound design.  Identical frames are rendered only once.

Env knobs: WOLF_H (character height px, default 300), REEL_FPS (30), SUBTITLES=1 (boxless captions under the
           ground line), RENDER_WORKERS (3), TTS_CACHE=0, GEMINI_TTS_STYLE.
"""
import array
import asyncio
import base64
import bisect
import hashlib
import html
import io
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import wave
from pathlib import Path

# Shared User-Agent used by bot.py for reliable Telegram/API requests.
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

# ------------------------------------------------------------------ config
W, H = 1080, 1920
FPS = int(os.environ.get("REEL_FPS", "30") or 30)
GROUND = 1630                         # y of the dashed ground line (the wolf's feet)
TITLE_Y = 320                         # y of the pill title
ZONE_SCALE, ZONE_ORIGIN_Y = 1.0, 800  # diagrams use the full 430..1190 canvas; the camera push (CAM) scales around the origin
CAM = float(os.environ.get("CAM_PUSH", "0.03") or 0.03)   # slow zoom of the diagram area over a scene
KEY_Y = 1450                          # y of the keyword chips (the band beside the wolf)
BRAND_FA, BRAND_EN = "آقای استمرار", "Mr.Continuity"   # minimal brand line under the ground line
WOLF_H = int(os.environ.get("WOLF_H", "400") or 400)   # character height in px (reference video: ~14%, now ~21%)
SUBTITLES = os.environ.get("SUBTITLES", "0").strip() == "1"
RENDER_WORKERS = int(os.environ.get("RENDER_WORKERS", "3") or 3)

OPENING_LEAD = 0.25               # silence before the very first word
PAUSE_SENT = 0.38                 # pause after . ! ? ...
PAUSE_CLAUSE = 0.16               # pause after ، ؛ :
PAUSE_CONT = 0.10                 # pause when a sentence continues
SCENE_PAUSE = 0.45                # pause at the end of each scene (the exit animation lives here)
END_PAUSE = 0.50
EXIT_T = 0.28                     # every element fades out during the last EXIT_T seconds of its scene
MIN_SCENE = 2.6                   # a scene lasts at least this long (s)
MUSIC_VOLUME = 0.12
SFX = True
BED = True
BED_VOLUME = 0.40
SFX_VOLUME = 0.14
CRF_FINAL, PRESET_FINAL = 17, "veryfast"

GEMINI_MODEL = "gemini-3.8-flash-tts"
GEMINI_VOICE = os.environ.get("GEMINI_VOICE", "").strip() or "Charon"   # deep, warm storyteller. Alternatives: Enceladus (breathy, whispery), Algenib (gravelly), Gacrux (mature)
GEMINI_STYLE = ("لحن: راوی گرم، عمیق و مرموز؛ آهسته و صمیمی، مثل کسی که ماجرایی شگفت‌انگیز را فقط برای یک شنونده تعریف می‌کند؛ "
                "روی کلمه‌های هیجان‌انگیز کمی نجوا و روی خبرهای خوب لبخند در صدا؛ تلفظ شفاف و فارسی ایرانی؛ هرگز رباتی و یکنواخت نخوان.")
TTS_PROMPT_HEAD = ("متن زیر را بخوان. این متن فارسی (ایران) است؛ فقط و فقط به زبان فارسی صحبت کن و هرگز انگلیسی نخوان. "
                   "دقیقاً همین متن را بخوان، بدون اضافه کردن، حذف کردن یا تغییر هیچ کلمه‌ای. یادداشت کارگردان را بلند نخوان. "
                   "در هر خط‌شکن مکث کوتاه و در هر خط خالی مکث کمی بلندتر بگذار.\n\n### یادداشت کارگردان\n")
TTS_LANG = os.environ.get("TTS_LANG", "fa-IR").strip()                 # language hint sent to Gemini (set empty to disable)
_LANG_STATE = {"on": bool(TTS_LANG)}


def _speech_config():
    cfg = {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": GEMINI_VOICE}}}
    if _LANG_STATE["on"]:
        cfg["languageCode"] = TTS_LANG
    return cfg


TTS_CACHE = os.environ.get("TTS_CACHE", "1") != "0"
HOOK_SPEAK = True

BRAND_NAME = "آقای استمرار"
SLOGAN = "با آقای استمرار، انگیزه بساز"
CTA_ITEMS = (("user_plus", "فالو کن"), ("bookmark", "ذخیره کن"), ("send", "برای دوستت بفرست"))
CTA_SPEECH = "اگه به دردت خورد، ذخیره کن و برای دوستت بفرست."
TEASER = "پرونده رو باز کن"
FILE_NAME = "پرونده‌ی استمرار"          # case-file identity: every reel is a numbered file
TEASERS = ("باورت نمی‌شه!", "این یکی دیوانه‌کننده‌ست!", "صبر کن ببینم...", "جدی می‌گم، شوکه می‌شی!", "اینو احتمالاً نمی‌دونستی!",
           "این واقعاً عجیبه!", "حواست رو جمع کن!", "یه چیز غیرقابل‌باور!")   # fallback surprise lines above the hook
STAMP_TEXT = "فاش شد"                     # the red stamp that lands on the key reveal of the reel
LESSON_LABEL = "درس امروز"
ASK_DEFAULT = "نظرت چیه؟ توی کامنت بنویس."

FONT_LINK = ('<link rel="preconnect" href="https://fonts.googleapis.com">'
             '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
             '<link href="https://fonts.googleapis.com/css2?family=Vazirmatn:wght@400;600;700;800;900'
             '&display=swap" rel="stylesheet">')
FONT = "'Vazirmatn','Estedad','Tahoma','DejaVu Sans',sans-serif"
FONT_RENDERING = ("font-kerning:normal;font-feature-settings:'kern' 1,'liga' 1,'calt' 1;"
                  "font-synthesis:none;text-rendering:optimizeLegibility;")

# ------------------------------------------------------------------ text
MARKS = re.compile("[\u064B-\u065F\u0670\u0640\u06D6-\u06ED]")
ZW = "\u200c"
PER = "\u0600-\u06FF"


def strip_marks(s):
    return MARKS.sub("", (s or "").replace("\u06C0", "\u0647"))


def norm(s):
    return strip_marks(s).replace(ZW, "").replace("ي", "ی").replace("ك", "ک")


def fix_persian(s):
    """Standard Persian typography: ی/ک, نیم‌فاصله, punctuation, digits."""
    s = (s or "").replace("ي", "ی").replace("ك", "ک")
    s = re.sub(r"[ \t]+", " ", s).strip()
    s = re.sub(rf"(?<![{PER}])(ن?می) (?=[{PER}])", rf"\1{ZW}", s)            # می‌کند
    s = re.sub(rf"(?<![{PER}])(بی) (?=[{PER}]{{2,}})", rf"\1{ZW}", s)          # بی‌نقص
    s = re.sub(rf"(?<=[{PER}]) (ها|های|هایی|هایش|هایت|هایم|هایمان|هایتان|هایشان)(?![{PER}])",
               rf"{ZW}\1", s)                                                   # هزینه‌هایش
    s = re.sub(rf"(?<=ه) (ام|ات|اش|ایم|اید|اند)(?![{PER}])", rf"{ZW}\1", s)     # داشته‌اند
    s = re.sub(rf"(?<=[{PER}]) (تر|ترین)(?![{PER}])", rf"{ZW}\1", s)           # بزرگ‌تر
    s = re.sub(rf"(?<=[{PER}]) ی(?![{PER}])", f"{ZW}ی", s)                      # همه‌ی ما
    s = re.sub(rf"(?<=[{PER}])\?", "؟", s)
    s = re.sub(rf"(?<=[{PER}]),", "،", s)
    s = re.sub(rf"(?<=[{PER}]);", "؛", s)
    s = re.sub(r"\s+([،؛؟!:.])", r"\1", s)
    s = re.sub(rf"([،؛؟!:])(?=[{PER}])", r"\1 ", s)
    return s.translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


def clean_display(s):
    """Subtitle text: no dangling comma/colon/period at the end."""
    return re.sub(r"[\s،,؛;:.\-–—]+$", "", strip_marks(s)).strip()



_GEMINI_API = "https://generativelanguage.googleapis.com/v1beta/models"
TTS_CACHE_DIR = Path(os.environ.get("TTS_CACHE_DIR") or (Path(__file__).resolve().parent / ".tts_cache"))
TTS_STATE_DIR = Path(os.environ.get("TTS_STATE_DIR") or "state")   # committed by the workflow
TTS_NOTICE_HOURS = 6              # same Telegram notice is repeated at most this often (bot runs every 5 min)
TTS_CACHE_DAYS = 14               # cached sentences unused for this long are deleted
_TTS_PRUNED = False
_TTS_RECOVERED = False


class TTSQuotaExhausted(RuntimeError):
    """Free quota is used up (or the rate limit will not clear soon): generation must stop."""


class TTSConfigError(RuntimeError):
    """Missing / invalid GEMINI_API_KEY or unknown model: retrying will not help."""


EXIT_QUOTA, EXIT_CONFIG = 3, 4                        # process exit codes, read by bot.py


class _RateLimited(Exception):
    def __init__(self, exhausted, retry, detail):
        super().__init__(detail)
        self.exhausted, self.retry = exhausted, retry


# ---- Telegram notices (deduplicated, because a pending job is retried every 5 minutes)
def _notice_path():
    return TTS_STATE_DIR / "tts_notices.json"


def _load_notices():
    try:
        return json.loads(_notice_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_notices(data):
    try:
        TTS_STATE_DIR.mkdir(parents=True, exist_ok=True)
        _notice_path().write_text(json.dumps(data), encoding="utf-8")
    except OSError:
        pass


def notify_telegram(key, text):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        return
    data = _load_notices()
    now = time.time()
    if now - float(data.get(key, 0)) < TTS_NOTICE_HOURS * 3600:
        return
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=json.dumps({"chat_id": chat, "text": text}).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": UA}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            resp.read()
    except Exception as exc:                      # never print the exception: the URL contains the bot token
        print(f"[TTS] Telegram notice failed ({type(exc).__name__}).", flush=True)
        return
    data[key] = now
    _save_notices(data)


def _clear_notice(key):
    data = _load_notices()
    if key in data:
        data.pop(key)
        _save_notices(data)


# ---- Gemini request
def _pcm_to_wav(raw, mime=""):
    """Gemini returns raw 16-bit PCM (24 kHz mono); wrap it in a WAV header (WAV is passed through)."""
    if raw[:4] == b"RIFF":
        return raw
    m = re.search(r"rate=(\d+)", mime or "")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(m.group(1)) if m else 24000)
        wf.writeframes(raw)
    return buf.getvalue()


def _quota_info(body):
    """Read a 429 body -> (exhausted, retry_seconds). Per-minute limits clear soon; daily/zero quota does not."""
    try:
        err = json.loads(body).get("error", {})
    except ValueError:
        return True, None
    retry, daily = None, False
    for det in err.get("details", []):
        kind = str(det.get("@type", ""))
        if kind.endswith("RetryInfo"):
            m = re.match(r"([\d.]+)s", str(det.get("retryDelay", "")))
            if m:
                retry = float(m.group(1))
        if kind.endswith("QuotaFailure"):
            for v in det.get("violations", []):
                if "PerDay" in str(v.get("quotaId", "")) or "PerDay" in str(v.get("quotaMetric", "")):
                    daily = True
    return (daily or retry is None or retry > 90), retry


def _gemini_request(text, api_key):
    style = os.environ.get("GEMINI_TTS_STYLE", "").strip() or GEMINI_STYLE
    prompt = (TTS_PROMPT_HEAD + f"{style}\n\n### متن (فقط همین را بخوان)\n{text}")
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": _speech_config(),
        },
    }
    req = urllib.request.Request(
        f"{_GEMINI_API}/{GEMINI_MODEL}:generateContent",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=300) as resp:
            result = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        if e.code == 429:
            exhausted, retry = _quota_info(body)
            raise _RateLimited(exhausted, retry, body[:200]) from None
        if e.code == 400 and _LANG_STATE["on"] and "language" in body.lower():
            _LANG_STATE["on"] = False          # this model does not accept a language hint: retry without it
            return _gemini_request(text, api_key)
        if e.code in (400, 401, 403, 404):
            raise TTSConfigError(f"Gemini HTTP {e.code}: {body[:300]}") from None
        raise RuntimeError(f"HTTP {e.code}: {body[:200]}") from None

    for cand in result.get("candidates", []):
        for part in cand.get("content", {}).get("parts", []):
            inline = part.get("inlineData") or part.get("inline_data")
            if inline and inline.get("data"):
                wav = _pcm_to_wav(base64.b64decode(inline["data"]),
                                  inline.get("mimeType") or inline.get("mime_type") or "")
                with wave.open(io.BytesIO(wav), "rb") as wf:
                    secs = wf.getnframes() / float(wf.getframerate())
                if len(wav) < 1024 or secs < 0.1:
                    raise RuntimeError("Gemini returned too-short audio")
                return wav
    reason = (result.get("promptFeedback") or {}).get("blockReason")
    raise RuntimeError(f"Gemini returned no audio (blockReason={reason})")


def _prune_cache():
    global _TTS_PRUNED
    if _TTS_PRUNED:
        return
    _TTS_PRUNED = True
    limit = time.time() - TTS_CACHE_DAYS * 86400
    try:
        for f in [*TTS_CACHE_DIR.glob("*.wav"), *TTS_CACHE_DIR.glob("img_*.jpg")]:
            if f.stat().st_mtime < limit:
                f.unlink(missing_ok=True)
    except OSError:
        pass


async def synth(text):
    """WAV bytes for `text` (Gemini 3.8 Flash TTS, voice Algenib, friendly Persian), cached on disk."""
    global _TTS_RECOVERED
    text = (text or "").strip()
    if not text:
        raise ValueError("TTS received empty text.")

    # 1) cache first: an identical sentence is never requested twice
    style = os.environ.get("GEMINI_TTS_STYLE", "").strip() or GEMINI_STYLE
    cache_file = None
    if TTS_CACHE:
        key = hashlib.sha1("\x00".join([GEMINI_MODEL, GEMINI_VOICE, style, text]).encode("utf-8")).hexdigest()
        cache_file = TTS_CACHE_DIR / f"{key}.wav"
        _prune_cache()
        if cache_file.exists() and cache_file.stat().st_size >= 1024:
            os.utime(cache_file)                     # keep recently used entries
            return cache_file.read_bytes()

    # 2) request
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        notify_telegram("config", "❌ کلید GEMINI_API_KEY تنظیم نشده؛ تولید صدا انجام نشد.")
        raise TTSConfigError("GEMINI_API_KEY is missing")

    wav = None
    for attempt in range(1, 4):
        try:
            wav = await asyncio.to_thread(_gemini_request, text, api_key)
            break
        except _RateLimited as rl:
            if rl.exhausted or attempt == 3:
                print("[TTS] Gemini quota exhausted - generation stopped.", flush=True)
                notify_telegram(
                    "quota",
                    "⚠️ سهمیه‌ی رایگان Gemini TTS تمام شد و تولید ریل متوقف شد.\n"
                    "ادامه‌ی تولید پولی فقط با فعال کردن پرداخت (Billing) برای پروژه‌ی این کلید در "
                    "Google AI Studio انجام می‌شود.")
                raise TTSQuotaExhausted("Gemini TTS free quota exhausted") from None
            wait = min((rl.retry or 30) + 1, 90)
            print(f"[TTS] Gemini per-minute limit - waiting {wait:.0f}s...", flush=True)
            await asyncio.sleep(wait)
        except TTSConfigError as exc:
            print(f"[TTS] {str(exc)[:200]}", flush=True)
            notify_telegram("config", "❌ مشکل در کلید یا مدل Gemini TTS؛ تولید صدا متوقف شد. "
                                      "GEMINI_API_KEY را بررسی کن.")
            raise
        except Exception as exc:
            print(f"[TTS] Gemini attempt {attempt}/3 failed: {type(exc).__name__}: {str(exc)[:200]}", flush=True)
            if attempt == 3:
                raise RuntimeError(f"Gemini TTS failed after 3 attempts: {exc}") from exc
            await asyncio.sleep(2 ** attempt)

    if not _TTS_RECOVERED:                           # a request worked -> allow a fresh notice next time
        _TTS_RECOVERED = True
        _clear_notice("quota")
        _clear_notice("config")
    if cache_file is not None:
        try:
            TTS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            cache_file.write_bytes(wav)
        except OSError:
            pass
    return wav


async def tts(text, out_wav):
    """One sentence -> WAV file (used when a chunk has no part of the whole-reel narration)."""
    Path(out_wav).write_bytes(await synth(text))


# ------------------------------------------------------------------ one request per reel
# The whole narration is spoken in ONE request (1 request per reel instead of one per sentence), so the
# voice, pace and emotion stay continuous. The audio is then cut back into the on-screen sentence chunks by
# lining the cuts up with the real pauses in the audio (dynamic programming: cut on quiet moments, keep each
# piece close to the length its text should take). Set TTS_MODE=sentence to go back to one request per sentence.
TTS_MODE = os.environ.get("TTS_MODE", "reel").strip().lower()
_VOICE_PARTS = {}                 # (scene index, chunk index) -> WAV bytes of that chunk


def _wav_samples(wav_bytes):
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        rate, ch, width = wf.getframerate(), wf.getnchannels(), wf.getsampwidth()
        raw = wf.readframes(wf.getnframes())
    if width != 2:
        raise RuntimeError("Unexpected WAV sample width")
    s = array.array("h")
    s.frombytes(raw)
    if sys.byteorder == "big":
        s.byteswap()
    if ch > 1:
        s = s[::ch]
    return s, rate


def _envelope_db(s, rate, hop):
    n = max(int(rate * hop), 1)
    out = []
    for i in range(0, len(s) - n + 1, n):
        ss = sum(x * x for x in s[i:i + n]) / n
        out.append(10.0 * math.log10(ss + 1.0))
    return out


def _align_cuts(env, hop, weights, strong):
    """Cut times (N-1) that split the audio into N pieces: on quiet moments, with piece lengths that follow the
    text weights. Returns None if no consistent solution exists (caller falls back to proportional cuts)."""
    N = len(weights)
    if N <= 1:
        return []
    n = len(env)
    ref = sorted(env)[int(0.9 * (n - 1))]
    r = [e - ref for e in env]
    loud = [x > -25 for x in r]
    first = next((i for i in range(n - 2) if loud[i] and loud[i + 1] and loud[i + 2]), 0)
    last = next((i for i in range(n - 1, 1, -1) if loud[i] and loud[i - 1] and loud[i - 2]), n - 1)
    t0, t1 = first * hop, (last + 1) * hop
    span = max(t1 - t0, 0.5)
    sm = []
    for i in range(n):
        w = r[max(i - 2, 0):i + 3]
        sm.append(sum(w) / len(w))

    cands = {}                                         # frame -> silence length (s)
    i = 0
    while i < n:                                       # real pauses
        if r[i] < -28:
            j = i
            while j < n and r[j] < -28:
                j += 1
            if (j - i) * hop >= 0.10 and t0 < i * hop and j * hop < t1:
                cands[(i + j) // 2] = (j - i) * hop
            i = j
        else:
            i += 1
    for i in range(3, n - 3):                          # quiet dips inside speech
        if i not in cands and t0 < i * hop < t1 and sm[i] <= sm[i - 1] and sm[i] < sm[i + 1]:
            cands[i] = 0.0
    step = max(int(0.25 / hop), 1)
    for i in range(int(t0 / hop) + step, int(t1 / hop), step):   # grid, so a cut always exists
        cands.setdefault(i, 0.0)
    frames = sorted(cands)
    times = [f * hop for f in frames]
    pen = [min(max((sm[f] + 35.0) / 35.0, 0.0), 1.0) for f in frames]      # 0 = quiet, 1 = loud
    sil = [cands[f] for f in frames]
    K = len(frames)

    total_w = float(sum(weights))
    exp = [span * w / total_w for w in weights]

    def seg_cost(i, d):
        dev = (d - exp[i]) / max(exp[i], 0.6)
        return 1.5 * dev * dev

    def cut_cost(k, s):
        reward = (0.4 + 0.6 * s) * min(sil[k], 0.6) / 0.6
        return 0.7 * pen[k] - 1.0 * reward

    INF = float("inf")
    prev_t, prev_c, prev_k = [t0], [0.0], [-1]
    back = []
    for i in range(1, N):                              # choose cut i (end of piece i-1)
        lo_d, hi_d = 0.15, 3.5 * exp[i - 1] + 1.0
        cur_t, cur_c, cur_k, bk = [], [], [], {}
        for k in range(K):
            tk = times[k]
            lo = bisect.bisect_left(prev_t, tk - hi_d)
            hi = bisect.bisect_right(prev_t, tk - lo_d)
            best, arg = INF, None
            for j in range(lo, hi):
                c = prev_c[j] + seg_cost(i - 1, tk - prev_t[j])
                if c < best:
                    best, arg = c, j
            if arg is not None:
                cur_t.append(tk)
                cur_c.append(best + cut_cost(k, strong[i - 1]))
                cur_k.append(k)
                bk[k] = prev_k[arg]
        if not cur_k:
            return None
        back.append(bk)
        prev_t, prev_c, prev_k = cur_t, cur_c, cur_k
    best, arg = INF, None
    for j in range(len(prev_t)):
        d = t1 - prev_t[j]
        if d < 0.15:
            continue
        c = prev_c[j] + seg_cost(N - 1, d)
        if c < best:
            best, arg = c, prev_k[j]
    if arg is None:
        return None
    cuts = [arg]
    for layer in range(N - 1, 1, -1):
        arg = back[layer - 1][arg]
        cuts.append(arg)
    cuts.reverse()
    return [times[k] for k in cuts], [sil[k] for k in cuts]


def _align_hier(env, hop, base, kinds):
    """Two stages: (1) cut the audio into sentences on the long, reliable pauses; (2) inside every sentence, place
    the remaining cuts using that sentence's own speaking speed. Returns (cut times, silence lengths) or None."""
    N = len(base)
    if N <= 1:
        return [], []
    weights = [base[i] + 5.0 * kinds[i] for i in range(N)]
    groups, a = [], 0
    for i in range(N - 1):
        if kinds[i] >= 1.0:
            groups.append((a, i + 1))
            a = i + 1
    groups.append((a, N))
    total = len(env) * hop
    gcuts, gsils = [], []
    if len(groups) > 1:
        res = _align_cuts(env, hop, [sum(weights[x:y]) for x, y in groups], [1.0] * (len(groups) - 1))
        if res is None:
            return None
        gcuts, gsils = res
    bounds = [0.0] + gcuts + [total]
    cuts, sils = [], []
    for gi, (x, y) in enumerate(groups):
        if gi > 0:
            cuts.append(bounds[gi])
            sils.append(gsils[gi - 1])
        if y - x < 2:
            continue
        w = [base[i] + 5.0 * kinds[i] for i in range(x, y - 1)] + [base[y - 1]]
        sub = env[int(bounds[gi] / hop):int(bounds[gi + 1] / hop)]
        res = _align_cuts(sub, hop, w, kinds[x:y - 1]) if len(sub) > 20 else None
        if res is None:                                # proportional inside this sentence
            dur, acc, tw = bounds[gi + 1] - bounds[gi], 0.0, float(sum(w))
            sc, ss = [], []
            for v in w[:-1]:
                acc += v
                sc.append(dur * acc / tw)
                ss.append(0.0)
        else:
            sc, ss = res
        cuts += [bounds[gi] + c for c in sc]
        sils += ss
    return cuts, sils


def _split_wav(s, rate, cut_times):
    pts = [0] + [int(t * rate) for t in cut_times] + [len(s)]
    parts = []
    for a, b in zip(pts, pts[1:]):
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(rate)
            wf.writeframes(s[a:b].tobytes())
        parts.append(buf.getvalue())
    return parts


def split_narration(wav, texts, kinds):
    """texts: spoken text per chunk; kinds: 0 = continues, 0.5 = clause end, 1 = sentence/scene end (for the
    chunk before the cut). Returns one WAV (bytes) per chunk."""
    s, rate = _wav_samples(wav)
    if len(texts) == 1:
        return [wav]
    base = [float(max(len(re.sub(r"[\W_]+", "", t)), 1)) for t in texts]
    hop = 0.01
    res = _align_hier(_envelope_db(s, rate, hop), hop, base, kinds)
    if res is None:                                    # proportional fallback
        total = len(s) / float(rate)
        weights = [base[i] + 5.0 * kinds[i] for i in range(len(base))]
        acc, cuts, sils = 0.0, [], []
        for w in weights[:-1]:
            acc += w
            cuts.append(total * acc / sum(weights))
            sils.append(0.0)
    else:
        cuts, sils = res
    on_pause = sum(1 for x in sils if x >= 0.10)
    print(f"[TTS] narration {len(s) / float(rate):.1f}s split into {len(texts)} chunks "
          f"({on_pause}/{len(sils)} cuts on real pauses).", flush=True)
    return _split_wav(s, rate, cuts)




# ------------------------------------------------------------------ audio helpers
def run(cmd):
    try:
        subprocess.run(cmd, check=True, capture_output=True)
    except subprocess.CalledProcessError as e:
        tail = (e.stderr or b"").decode("utf-8", "replace")[-1500:]
        raise RuntimeError(f"Command failed: {' '.join(map(str, cmd[:6]))} ...\n{tail}") from e


def duration(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "default=nw=1:nk=1", str(path)],
                       capture_output=True, text=True, check=True)
    return float(r.stdout.strip())


TRIM = ("silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.03,areverse,"
        "silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.06,areverse")


def to_wav(src, dst, pad):
    """Trim TTS leading/trailing silence, then add our own punctuation-aware pause."""
    run(["ffmpeg", "-y", "-i", str(src), "-ar", "44100", "-ac", "2",
         "-af", f"{TRIM},apad=pad_dur={pad:.3f}", str(dst)])


def silence_wav(dst, seconds):
    run(["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
         "-t", f"{seconds:.3f}", str(dst)])


def concat_wavs(paths, dst, d):
    lst = d / (dst.stem + "_list.txt")
    lst.write_text("".join(f"file '{p}'\n" for p in paths), encoding="utf-8")
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(dst)])


# --- speech preparation: numbers and Latin terms are converted for the voice only ---------------
SPEECH_LEXICON = {      # Latin / symbol -> how the voice should say it (extend freely)
    "AI": "ای آی", "ChatGPT": "چت جی پی تی", "GPT": "جی پی تی", "Instagram": "اینستاگرام",
    "YouTube": "یوتیوب", "Telegram": "تلگرام", "WhatsApp": "واتس اپ", "Google": "گوگل",
    "SEO": "اس ای او", "CEO": "سی ای او", "KPI": "کی پی آی", "OK": "اوکی", "ok": "اوکی",
    "online": "آنلاین", "Online": "آنلاین", "offline": "آفلاین", "Mr.Continuity": "آقای استمرار",
    "BTC": "بیت کوین", "ETH": "اتریوم", "USDT": "تتر", "NFT": "ان اف تی", "VIP": "وی آی پی",
}
_ONES = ["صفر", "یک", "دو", "سه", "چهار", "پنج", "شش", "هفت", "هشت", "نه", "ده", "یازده", "دوازده",
         "سیزده", "چهارده", "پانزده", "شانزده", "هفده", "هجده", "نوزده"]
_TENS = ["", "", "بیست", "سی", "چهل", "پنجاه", "شصت", "هفتاد", "هشتاد", "نود"]
_HUND = ["", "صد", "دویست", "سیصد", "چهارصد", "پانصد", "ششصد", "هفتصد", "هشتصد", "نهصد"]
_SCALE = [(10 ** 12, "تریلیون"), (10 ** 9, "میلیارد"), (10 ** 6, "میلیون"), (10 ** 3, "هزار")]


def num_to_words_fa(n):
    """Integer -> Persian words ('۹۰' -> 'نود', '۱۴۰۳' -> 'هزار و چهارصد و سه')."""
    if n == 0:
        return _ONES[0]
    parts = []
    for size, name in _SCALE:
        if n >= size:
            q, n = divmod(n, size)
            parts.append(("" if (q == 1 and size == 1000) else num_to_words_fa(q) + " ") + name)
    if n:
        h, r = divmod(n, 100)
        if h:
            parts.append(_HUND[h])
        if r:
            parts.append(_ONES[r] if r < 20 else _TENS[r // 10] + (" و " + _ONES[r % 10] if r % 10 else ""))
    return " و ".join(parts)


def speakable(text):
    """What the voice should read: digits/percent -> words, Latin terms -> Persian."""
    t = (text or "").translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
    for key in sorted(SPEECH_LEXICON, key=len, reverse=True):
        t = re.sub(rf"(?<![A-Za-z]){re.escape(key)}(?![A-Za-z])", SPEECH_LEXICON[key], t)
    t = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", t)

    def num(m):
        whole, frac = m.group(1), m.group(2)
        out = num_to_words_fa(int(whole)) if len(whole) < 15 else whole
        if frac:
            out += " ممیز " + " ".join(_ONES[int(c)] for c in frac)
        return out
    t = re.sub(r"(\d+)(?:[.٫](\d+))?", num, t)
    return re.sub(r"\s*[%٪]", " درصد", t)


def tts_safe_text(text):
    """Remove pictographs/emoji and ZWNJ before TTS (TTS may reject emoji)."""
    kept = [c for c in (text or "") if unicodedata.category(c)[0] in {"L", "N", "M", "P", "Z"}]
    return re.sub(r"\s+", " ", "".join(kept)).strip()


def chunk_pause(chunk, last, final_pause):
    if last:
        return final_pause
    end = strip_marks(chunk).rstrip()[-1:]
    if end in ".؟?!…":
        return PAUSE_SENT
    if end in "،,؛;:":
        return PAUSE_CLAUSE
    return PAUSE_CONT


async def build_scene_audio(idx, chunks, d, min_total=0.0, final_pause=SCENE_PAUSE, lead=0.0):
    wavs, timing, t = [], [], 0.0
    if lead > 0:
        lead_wav = d / f"a{idx:02d}_lead.wav"
        silence_wav(lead_wav, lead)
        wavs.append(lead_wav)
        t += lead
    for j, ch in enumerate(chunks):
        raw_audio = d / f"a{idx:02d}_{j:02d}_raw.wav"
        wav = d / f"a{idx:02d}_{j:02d}.wav"
        pause = chunk_pause(ch, j == len(chunks) - 1, final_pause)
        spoken = tts_safe_text(speakable(ch))
        if spoken:
            part = _VOICE_PARTS.get((idx, j))
            if part is not None:
                raw_audio.write_bytes(part)
                if pause == PAUSE_CONT:        # cut inside a sentence: re-join seamlessly, add no gap
                    pause = 0.0
            else:
                await tts(spoken, raw_audio)
            to_wav(raw_audio, wav, pause)
        else:
            silence_wav(wav, pause + 0.6)   # emoji-only chunk: shown, not spoken
        dur = duration(wav)
        timing.append((ch, t, t + dur))
        wavs.append(wav)
        t += dur
    if t < min_total:
        extra = d / f"a{idx:02d}_extra.wav"
        silence_wav(extra, min_total - t)
        wavs.append(extra)
        t = min_total
    scene_wav = d / f"scene{idx:02d}.wav"
    concat_wavs(wavs, scene_wav, d)
    return scene_wav, timing, duration(scene_wav)




# ------------------------------------------------------------------ sound design (no assets needed)
SR = 44100


def _whoosh(rnd, dur=0.42, vol=0.35):
    n = int(dur * SR)
    out, lp, slow = [0.0] * n, 0.0, 0.0
    ks = 1 - math.exp(-2 * math.pi * 180 / SR)
    for i in range(n):
        x = i / n
        a = 1 - math.exp(-2 * math.pi * (260 + 2200 * x) / SR)
        lp += a * (rnd.uniform(-1, 1) - lp)
        slow += ks * (lp - slow)
        out[i] = (lp - slow) * (math.sin(math.pi * x) ** 2) * vol * 3.2
    return out


def _pop(rnd, vol=0.55):
    n = int(0.11 * SR)
    return [(math.sin(2 * math.pi * 1500 * (i / SR)) * math.exp(-(i / SR) * 70)
             + rnd.uniform(-1, 1) * math.exp(-(i / SR) * 400) * 0.35) * vol for i in range(n)]


def _impact(rnd, vol=0.6):
    n = int(0.9 * SR)
    out, lp = [0.0] * n, 0.0
    for i in range(n):
        t = i / SR
        lp += 0.05 * (rnd.uniform(-1, 1) - lp)
        out[i] = (math.sin(2 * math.pi * 52 * t) * math.exp(-t * 4.5) * 0.9
                  + math.sin(2 * math.pi * 118 * t) * math.exp(-t * 9) * 0.35
                  + lp * math.exp(-t * 14) * 1.4) * vol
    return out


def _ding(vol=0.5):
    n = int(1.4 * SR)
    return [(math.sin(2 * math.pi * 1318.5 * (i / SR)) + 0.5 * math.sin(2 * math.pi * 1975.5 * (i / SR))
             + 0.25 * math.sin(2 * math.pi * 2637 * (i / SR))) * math.exp(-(i / SR) * 4.2) * vol * 0.45
            for i in range(n)]


def make_sfx(events, total, path):
    """events: [(time_s, 'impact'|'whoosh'|'pop'|'ding')]  (never placed on top of speech) -> stereo wav, same length as the reel."""
    rnd = random.Random(7)
    buf = [0.0] * int((total + 1.5) * SR)
    for ev in events:                      # (time, kind) or (time, kind, gain)
        t, kind = ev[0], ev[1]
        gain = ev[2] if len(ev) > 2 else 1.0
        snd = [v * gain for v in {"impact": lambda: _impact(rnd), "whoosh": lambda: _whoosh(rnd),
                                  "pop": lambda: _pop(rnd), "ding": _ding,
                                  "paper": lambda: _paper(rnd), "stamp": lambda: _stamp(rnd)}[kind]()]
        start = max(int(t * SR), 0)
        for i, v in enumerate(snd):
            if start + i >= len(buf):
                break
            buf[start + i] += v
    pcm = array.array("h")
    for v in buf:
        v = max(-1.0, min(1.0, v))
        pcm.append(int(v * 32000))
        pcm.append(int(v * 32000))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def make_bed(total, path):
    """Warm A-major drone pad (soft sines + slow tremolo) used when ./music has no tracks."""
    d = total + 1.0
    freqs = (110.0, 164.81, 220.5, 277.18, 329.63, 441.0)
    cmd = ["ffmpeg", "-y"]
    for f in freqs:
        cmd += ["-f", "lavfi", "-i", f"sine=f={f}:d={d:.2f}:r={SR}"]
    ins = "".join(f"[{i}:a]" for i in range(len(freqs)))
    fc = (f"{ins}amix=inputs={len(freqs)}:normalize=0,tremolo=f=0.17:d=0.4,lowpass=f=1100,"
          f"volume=0.07,afade=t=in:d=2,afade=t=out:st={max(d - 2.5, 0):.2f}:d=2.5[o]")
    run(cmd + ["-filter_complex", fc, "-map", "[o]", "-ac", "2", str(path)])




# ------------------------------------------------------------------ icons
# 230 detailed icons: 120x120 grid. classes: f=soft fill, d=light detail, s=solid.
ICONS = {
 "robot": "<path d='M60 10v12M54 10h12'/><rect class='f' x='24' y='31' width='72' height='58' rx='18'/><path d='M24 49H13v23h11M96 49h11v23H96M39 89v12M81 89v12M45 101h30M39 54h10M71 54h10'/><rect class='f' x='43' y='43' width='34' height='23' rx='7'/><circle cx='51' cy='54' r='3' fill='currentColor'/><circle cx='69' cy='54' r='3' fill='currentColor'/><path d='M49 76h22M60 22v9'/>",
 "bitcoin": "<circle cx='60' cy='60' r='49'/><circle cx='60' cy='60' r='40'/><path d='M49 27v66M68 27v66M42 37h25c19 0 22 23 4 26 22 2 20 29 0 29H42M42 37h29M42 89h29'/><path d='M43 18v8M77 18v8M43 94v8M77 94v8'/>",
 "shop": "<path class='f' d='M18 48h84v57H18Z'/><path d='m13 48 10-27h74l10 27M13 48c0 10 16 10 16 0 0 10 16 10 16 0 0 10 16 10 16 0 0 10 16 10 16 0 0 10 16 10 16 0'/><path class='f' d='M38 105V72h24v33M74 69h16v16H74Z'/>",
 "tree": "<path class='f' d='M60 12 27 52h18L22 78h29v29h18V78h29L75 52h18Z'/><path d='M60 82v25'/>",
 "brain": "<path class='f' d='M48 20c-13-12-31-2-29 13-13 8-9 27 3 31-5 15 8 27 22 20 5 10 18 9 20-2V22C60 12 51 12 48 20Z'/><path class='f' d='M72 20c13-12 31-2 29 13 13 8 9 27-3 31 5 15-8 27-22 20-5 10-18 9-20-2V22c0-10 9-10 16-2Z'/><path d='M38 31c10 1 14 9 12 18M31 58c10-5 18 1 19 10M83 31c-10 1-14 9-12 18M90 58c-10-5-18 1-19 10'/>",
 "target": "<circle class='f' cx='60' cy='60' r='48'/><circle cx='60' cy='60' r='35'/><circle class='f' cx='60' cy='60' r='22'/><circle class='s' cx='60' cy='60' r='8'/><path d='M62 58 100 20'/><path class='d' d='M84 28l8 8M92 20l8 8'/>",
 "growth": "<path d='M16 14v92h92'/><path class='f' d='M28 88 50 66l16 12 32-40v68H28Z'/><path d='m28 88 22-22 16 12 32-40'/><path d='M80 38h18v18'/><circle class='s' cx='50' cy='66' r='3.5'/><circle class='s' cx='66' cy='78' r='3.5'/>",
 "book": "<path class='f' d='M15 25c20-7 34-2 45 8v61C49 83 34 79 15 86Z'/><path class='f' d='M105 25c-20-7-34-2-45 8v61c11-11 26-15 45-8Z'/><path d='M29 42c8-2 15 0 22 4M29 55c8-2 15 0 22 4M91 42c-8-2-15 0-22 4M91 55c-8-2-15 0-22 4'/>",
 "heart": "<path class='f' d='M60 106C20 78 8 54 8 38 8 22 21 11 36 11c10 0 19 5 24 15 5-10 14-15 24-15 15 0 28 11 28 27 0 16-12 40-52 68Z'/><path class='d' d='M24 36c0-7 5-12 12-12'/>",
 "time": "<circle cx='60' cy='60' r='42'/><path d='M60 34v28l20 13'/>",
 "question": "<path d='M38 42c2-27 42-31 48-6 4 18-22 21-25 39'/><circle cx='60' cy='91' r='3'/>",
 "network": "<circle cx='60' cy='22' r='10'/><circle cx='25' cy='86' r='10'/><circle cx='95' cy='86' r='10'/><circle cx='60' cy='62' r='12'/><path d='M55 32 42 52M65 32 78 52M50 70 32 79M70 70 88 79'/>",
 "people": "<circle cx='60' cy='31' r='13'/><circle cx='28' cy='43' r='10'/><circle cx='92' cy='43' r='10'/><path d='M34 95V83c0-15 12-26 26-26s26 11 26 26v12M9 91V78c0-10 8-18 18-18M111 91V78c0-10-8-18-18-18'/>",
 "spark": "<path class='f' d='m60 8 12 37 37 15-37 12-12 37-12-37L11 60l37-15Z'/><path class='f' d='m97 9 4 12 12 4-12 4-4 12-4-12-12-4 12-4Z'/>",
 "bulb": "<path class='f' d='M60 8C38 8 24 24 24 44c0 14 8 22 14 30 3 4 4 8 4 12h36c0-4 1-8 4-12 6-8 14-16 14-30C96 24 82 8 60 8Z'/><path d='M44 98h32M48 108h24'/><path class='d' d='M50 86V66l10-12 10 12v20M38 40c0-9 6-17 14-20'/>",
 "shield": "<path class='f' d='M60 8 104 22V58C104 86 84 104 60 112 36 104 16 86 16 58V22Z'/><path class='d' d='M60 20 94 31V58C94 79 79 93 60 100 41 93 26 79 26 58V31Z'/><path d='m42 60 14 14 24-28'/>",
 "chat": "<path class='f' d='M18 23h84v58H55L32 99V81H18Z'/><path d='M34 42h52M34 58h38'/>",
 "trophy": "<path class='f' d='M34 12h52v34c0 18-12 30-26 30S34 64 34 46Z'/><path d='M34 22H16c0 22 8 32 20 36M86 22h18c0 22-8 32-20 36'/><path d='M60 76v16M44 108h32M50 92h20v16H50Z'/><path class='s' d='m60 26 4 9 10 1-7 7 2 10-9-5-9 5 2-10-7-7 10-1Z'/>",
 "compass": "<circle class='f' cx='60' cy='60' r='52'/><circle class='d' cx='60' cy='60' r='45'/><path class='d' d='M60 25L60 16M74.9 24L76.8 19.3M87.6 32.4L91.1 28.9M96 45.1L100.7 43.2M95 60L104 60M96 74.9L100.7 76.8M87.6 87.6L91.1 91.1M74.9 96L76.8 100.7M60 95L60 104M45.1 96L43.2 100.7M32.4 87.6L28.9 91.1M24 74.9L19.3 76.8M25 60L16 60M24 45.1L19.3 43.2M32.4 32.4L28.9 28.9M45.1 24L43.2 19.3'/><g transform='rotate(40 60 60)'><path class='s' d='M60 22 72 60H48Z'/><path class='f' d='M48 60h24L60 98Z'/></g><circle cx='60' cy='60' r='6' class='f'/><circle class='s' cx='60' cy='60' r='2.5'/>",
 "scales": "<path d='M60 16v90M40 108h40'/><path d='M18 28h84'/><circle class='s' cx='60' cy='14' r='5'/><path d='M18 28 6 70M18 28l12 42M102 28 90 70M102 28l12 42'/><path class='f' d='M4 70a14 14 0 0 0 28 0Z'/><path class='f' d='M88 70a14 14 0 0 0 28 0Z'/>",
 "calendar": "<rect class='f' x='18' y='25' width='84' height='78' rx='8'/><path d='M18 44h84M39 15v20M81 15v20M36 61h12M56 61h12M76 61h12M36 78h12M56 78h12'/>",
 "handshake": "<path class='f' d='m12 48 20-20 20 4 10 10 10-8 16 2 20 18-18 22-14-4-12 10-12-5-10 1-18-20Z'/><path d='m42 49 18 16c6 5 13-3 8-8M52 42l22 18c6 5 13-3 8-8M32 28l-9-9M88 36l10-8'/>",
 "lightning": "<path class='f' d='M68 8 25 66h28l-5 46 47-65H65Z'/>",
 "flag": "<path d='M25 108V12M27 18h65L78 40l14 20H27'/>",
 "mountain": "<path class='f' d='m8 100 35-62 18 28 13-19 38 53Z'/><path d='m30 61 13-23 18 28 13-19 12 19'/>",
 "lock": "<rect class='f' x='20' y='52' width='80' height='58' rx='11'/><path d='M34 52V38a26 26 0 0 1 52 0v14'/><circle class='s' cx='60' cy='76' r='8'/><path class='d' d='M60 82v16'/>",
 "eye": "<path class='f' d='M6 60C22 34 40 24 60 24s38 10 54 36C98 86 80 96 60 96S22 86 6 60Z'/><circle class='d' cx='60' cy='60' r='23'/><circle class='s' cx='60' cy='60' r='10'/><circle class='d' cx='69' cy='51' r='3'/>",
 "puzzle": "<path class='f' d='M20 20h25a12 12 0 1 1 24 0h31v31a12 12 0 1 0 0 24v25H69a12 12 0 1 0-24 0H20V69a12 12 0 1 0 0-24Z'/>",
 "woman": "<circle class='f' cx='60' cy='28' r='17'/><path class='d' d='M43 34c-6 12-4 26 0 34M77 34c6 12 4 26 0 34'/><path class='f' d='M60 52c-16 0-24 12-26 24l-10 32h72L86 76C84 64 76 52 60 52Z'/>",
 "man": "<circle class='f' cx='60' cy='30' r='18'/><path class='f' d='M22 108V84c0-14 10-24 24-24h28c14 0 24 10 24 24v24Z'/><path class='d' d='M60 60v22'/>",
 "sun": "<circle class='f' cx='60' cy='60' r='24'/><circle class='d' cx='60' cy='60' r='32'/><path d='M94 60L108 60M89.4 77L96.4 81M77 89.4L84 101.6M60 94L60 102M43 89.4L36 101.6M30.6 77L23.6 81M26 60L12 60M30.6 43L23.6 39M43 30.6L36 18.4M60 26L60 18M77 30.6L84 18.4M89.4 43L96.4 39'/><circle class='s' cx='60' cy='60' r='5'/>",
 "moon": "<path class='f' d='M83 17c-7 4-13 13-15 24-5 25 12 49 37 54-8 10-22 16-37 16-28 0-50-22-50-50S40 11 68 11c5 0 10 2 15 6Z' />",
 "sleep": "<path d='M14 83h92M23 83V58h74v25M23 58l10-17h25l10 17M42 27h16l-16 16h17M75 17h17L75 34h18' />",
 "tools": "<path class='f' d='M22 18a25 25 0 0 0 31 31l43 43-14 14-43-43A25 25 0 0 1 22 18Z'/><path d='m75 19 8-8a19 19 0 0 1 24 24l-18 18-14-14 18-18' />",
 "cigarette": "<path class='f' d='m23 82 67-39 13 22-67 39Z'/><path d='m79 50 13 22M18 91l12 20M72 29c-9-10 7-13 0-24M92 25c-9-10 7-13 0-24' />",
 "bird": "<path class='f' d='M12 72c8-26 30-40 52-34 12 3 20 11 24 22l22 6-22 8c-6 20-28 30-52 22-12-4-20-12-24-24Z'/><circle class='s' cx='80' cy='54' r='3.5'/><path class='d' d='M30 72c14-8 30-6 42 4M42 94l-6 14M62 98l-2 10'/>",
 "lion": "<path class='f' d='M60 9 72 18 88 15 94 31 108 41 101 58 108 75 93 86 88 103 70 100 60 112 48 100 30 103 25 86 10 75 17 58 10 41 26 31 31 15 48 18Z'/><path d='M39 51q8-8 16 0M65 51q8-8 16 0M55 67l5 5 5-5M60 72v10M48 86q12 9 24 0' />",
 "fox": "<path class='f' d='M20 23 46 35 60 24 74 35 100 23 94 72 60 105 26 72Z'/><path d='M39 57l14 5M81 57l-14 5M53 76l7 7 7-7M60 83v8' />",
 "wolf": "<path class='f' d='M17 18 43 32 60 25 77 32 103 18 98 66 84 91 60 108 36 91 22 66Z'/><path d='M39 55l14 5M81 55l-14 5M53 75l7 7 7-7M60 82l-9 9M60 82l9 9M46 38l-8-11M74 38l8-11' />",
 "sheep": "<path class='f' d='M35 45c-13-12 1-30 16-21 7-17 29-13 31 3 17-5 27 13 16 25 15 14 3 32-12 29-8 17-29 17-36 2-17 8-31-9-21-23-14-3-15-24 6-15Z'/><path class='f' d='M48 52h24c12 0 17 9 14 21l-8 20H42l-8-20c-3-12 2-21 14-21Z'/><path d='M49 65h1M71 65h1M55 79q5 5 10 0M42 91v15M78 91v15' />",
 "cow": "<path class='f' d='M30 35 13 18 11 51 28 59M90 35l17-17 2 33-17 8M34 43c0-18 12-28 26-28s26 10 26 28v40c0 16-12 27-26 27S34 99 34 83Z'/><path d='M44 58h1M75 58h1M44 82c8 12 24 12 32 0M48 82v8M72 82v8' />",
 "phone": "<path class='f' d='M34 15 20 29c-5 5 1 25 22 46s41 27 46 22l14-14-22-20-13 12c-9-5-17-13-22-22l12-13Z'/><path d='M70 18c17 4 28 15 32 32M70 34c9 2 14 7 16 16'/>",
 "megaphone": "<path class='f' d='M15 48h22l57-25v74L37 72H15Z'/><path d='m37 72 9 28h19L54 79M15 48v24M105 44l9-8M105 72l9 8'/>",
 "gear": "<path class='f' d='M53.6 23.6 L54.3 13.4 L65.7 13.4 L66.4 23.6 A37 37 0 0 1 81.2 29.7 L88.9 23 L97 31.1 L90.3 38.8 A37 37 0 0 1 96.4 53.6 L106.6 54.3 L106.6 65.7 L96.4 66.4 A37 37 0 0 1 90.3 81.2 L97 88.9 L88.9 97 L81.2 90.3 A37 37 0 0 1 66.4 96.4 L65.7 106.6 L54.3 106.6 L53.6 96.4 A37 37 0 0 1 38.8 90.3 L31.1 97 L23 88.9 L29.7 81.2 A37 37 0 0 1 23.6 66.4 L13.4 65.7 L13.4 54.3 L23.6 53.6 A37 37 0 0 1 29.7 38.8 L23 31.1 L31.1 23 L38.8 29.7 A37 37 0 0 1 53.6 23.6Z'/><circle class='f' cx='60' cy='60' r='17'/><circle class='d' cx='60' cy='60' r='8'/>",
 "crown": "<path class='f' d='M12 90 12 40 36 62 60 24 84 62 108 40 108 90Z'/><path class='f' d='M12 90h96v16H12Z'/><path class='d' d='M36 62v28M84 62v28M60 40v50'/><g class='s'><circle cx='12' cy='36' r='6'/><circle cx='60' cy='18' r='6'/><circle cx='108' cy='36' r='6'/></g><path class='d' d='M30 98h6M54 98h12M84 98h6'/>",
 "stairs": "<path d='M15 100V80h22V60h22V40h22V20h24'/><path d='M78 20h27v27M105 20 70 55'/><path d='M15 109h90'/>",
 "home": "<path d='M6 58 60 10l54 48'/><path class='f' d='M20 50v58h80V50L60 14Z'/><rect class='d' x='47' y='72' width='26' height='36' rx='4'/><circle class='d' cx='60' cy='46' r='8'/>",
 "warning": "<path class='f' d='M60 12 110 104H10Z'/><path d='M60 42v29'/><circle cx='60' cy='86' r='4' fill='currentColor'/>",
 "star": "<path class='f' d='M60 12 L72.3 45 L107.6 46.5 L80 68.5 L89.4 102.5 L60 83 L30.6 102.5 L40 68.5 L12.4 46.5 L47.7 45Z'/><path class='d' d='M60 34 L67.1 52.3 L86.6 53.3 L71.4 65.7 L76.5 84.7 L60 74 L43.5 84.7 L48.6 65.7 L33.4 53.3 L52.9 52.3Z'/>",
 "car": "<path class='f' d='m18 70 10-30h64l10 30v25H18Z'/><path d='M28 40 40 20h40l12 20M18 70h84M32 95v10M88 95v10'/><circle cx='34' cy='75' r='7'/><circle cx='86' cy='75' r='7'/>",
 "mask": "<path class='f' d='M18 38Q60 8 102 38v28Q60 108 18 66Z'/><path d='M28 51q14-12 28 0M64 51q14-12 28 0M35 72q25 17 50 0'/><path d='M18 42 9 35M102 42l9-7' />",
 "ear": "<path d='M31 61V48c0-21 13-35 31-35s31 14 31 34c0 17-10 23-19 32-6 6-7 15-15 20-11 7-24-1-24-13'/><path d='M48 51c0-9 6-15 14-15s14 6 14 14c0 9-7 13-13 19-4 4-4 10-9 13'/><path d='M42 91q-2 12 9 16' />",
 "sleep_symbol": "<path d='M18 28h34L18 61h35M65 16h37L65 53h37M48 76h55L48 111h55'/><path class='f' d='m20 12 3 8 8 3-8 3-3 8-3-8-8-3 8-3Z'/> ",
 "traffic_light": "<rect class='f' x='37' y='10' width='46' height='91' rx='12'/><circle cx='60' cy='31' r='10'/><circle cx='60' cy='56' r='10'/><circle cx='60' cy='81' r='10'/><path d='M60 101v10M48 111h24'/>",
 "banknote": "<rect class='f' x='6' y='28' width='108' height='64' rx='9'/><rect class='d' x='15' y='37' width='90' height='46' rx='5'/><circle class='f' cx='60' cy='60' r='16'/><circle class='d' cx='60' cy='60' r='9'/><g class='s'><circle cx='27' cy='48' r='3.5'/><circle cx='93' cy='48' r='3.5'/><circle cx='27' cy='72' r='3.5'/><circle cx='93' cy='72' r='3.5'/></g><path class='d' d='M36 60h10M74 60h10'/>",
 "road": "<path d='M37 110 49 10M83 110 71 10'/><path d='M60 16v17M60 48v18M60 83v18'/><path d='M37 110h46'/>",
 "airplane": "<path class='f' d='M60 8 70 51l38 21v12L69 73l-3 27 12 9v6l-18-6-18 6v-6l12-9-3-27-39 11V72l38-21Z'/><path d='M49 49h22'/>",
 "train": "<rect class='f' x='25' y='12' width='70' height='86' rx='16'/><path d='M25 62h70M39 28h16v19H39ZM65 28h16v19H65ZM39 98l-10 13M81 98l10 13M39 82h42'/><circle cx='42' cy='70' r='4'/><circle cx='78' cy='70' r='4'/>",
 "u_turn": "<path d='M38 106V48c0-17 10-27 25-27s25 10 25 27v12'/><path d='m70 49 18 18 18-18'/><path d='M38 78h25'/>",
 "stop_sign": "<path class='f' d='m39 10 42 0 29 29v42l-29 29H39L10 81V39Z'/><path class='f' d='M34 48h52v24H34Z'/><path d='M43 60h34'/>",
 "speaker": "<path class='f' d='M14 46h23l42-25v78L37 74H14Z'/><path d='M37 74 46 105h18L55 84'/><path d='M91 43q18 17 0 34M100 31q29 29 0 58'/>",
 "mobile": "<rect class='f' x='31' y='9' width='58' height='102' rx='11'/><path d='M45 21h30M53 96h14'/><circle cx='60' cy='84' r='3'/>",
 "motorcycle": "<circle cx='28' cy='86' r='18'/><circle cx='94' cy='86' r='18'/><path d='m28 86 23-34h22l21 34H60L48 65M51 52h-9M72 52l10-12h12M60 86l-9-34'/><path d='M78 36h15'/>",
 "building": "<path d='M18 108V20h84v88M18 42h84M18 64h84M18 86h84'/><path d='M31 30h8M53 30h8M75 30h8M31 52h8M53 52h8M75 52h8M31 74h8M53 74h8M75 74h8M49 108V91h22v17'/>",
 "dumbbell": "<path d='M12 43v34M25 32v56M25 60h70M95 32v56M108 43v34'/><path d='M12 60h13M95 60h13'/>",
 "location": "<path class='f' d='M60 112C38 86 22 70 22 50a38 38 0 0 1 76 0c0 20-16 36-38 62Z'/><circle class='d' cx='60' cy='50' r='15'/><circle class='s' cx='60' cy='50' r='5'/>",
 "wallet": "<rect class='d' x='20' y='14' width='66' height='34' rx='6'/><rect class='f' x='8' y='32' width='104' height='72' rx='13'/><path class='d' d='M20 46h58' stroke-dasharray='5 6'/><path class='f' d='M82 58h30v30H82a15 15 0 0 1 0-30Z'/><circle class='s' cx='96' cy='73' r='4.5'/><path class='d' d='M20 92h50' stroke-dasharray='5 6'/>",
 "coins": "<ellipse class='f' cx='60' cy='30' rx='36' ry='13'/><ellipse class='d' cx='60' cy='30' rx='23' ry='7.5'/><path d='M24 30v20c0 7 16 13 36 13s36-6 36-13V30M24 50v20c0 7 16 13 36 13s36-6 36-13V50M24 70v20c0 7 16 13 36 13s36-6 36-13V70'/><path class='d' d='M40 66v9M60 70v9M80 66v9M40 86v9M60 90v9M80 86v9'/><path class='s' d='M56 28h8v4h-8z'/>",
 "piggy": "<path class='f' d='M22 66c0-20 16-34 38-34 8 0 14 2 20 5l14-7-3 17c5 4 8 10 8 17 0 8-4 13-10 17v12H74v-7H48v7H36V86C27 80 22 74 22 66Z'/><circle class='s' cx='84' cy='58' r='3.5'/><path class='d' d='M50 44h24'/><circle class='f' cx='62' cy='16' r='8'/><path class='d' d='M62 12v8'/>",
 "bank": "<path class='f' d='M10 44 60 14l50 30Z'/><path d='M24 54v38M44 54v38M76 54v38M96 54v38M14 100h92M8 110h104'/><circle class='d' cx='60' cy='34' r='7'/>",
 "card": "<rect class='f' x='10' y='26' width='100' height='68' rx='11'/><path d='M10 46h100'/><rect class='d' x='22' y='62' width='22' height='16' rx='4'/><path class='d' d='M56 70h14M76 70h14M56 82h34'/>",
 "chart_bar": "<path d='M16 14v92h92'/><rect class='f' x='28' y='64' width='16' height='42' rx='2'/><rect class='f' x='54' y='44' width='16' height='62' rx='2'/><rect class='f' x='80' y='22' width='16' height='84' rx='2'/>",
 "chart_down": "<path d='M16 14v92h92'/><path class='f' d='M28 36 50 58l16-12 32 40v20H28Z'/><path d='m28 36 22 22 16-12 32 40'/><path d='M80 86h18V68'/>",
 "pie": "<circle cx='60' cy='62' r='44'/><path class='f' d='M60 62V18a44 44 0 0 1 44 44Z'/><path class='d' d='M60 62 91 93'/>",
 "calculator": "<rect class='f' x='24' y='10' width='72' height='100' rx='11'/><rect class='d' x='34' y='20' width='52' height='22' rx='5'/><g class='s'><circle cx='40' cy='60' r='4.5'/><circle cx='60' cy='60' r='4.5'/><circle cx='80' cy='60' r='4.5'/><circle cx='40' cy='78' r='4.5'/><circle cx='60' cy='78' r='4.5'/><circle cx='80' cy='78' r='4.5'/><circle cx='40' cy='96' r='4.5'/><circle cx='60' cy='96' r='4.5'/></g><rect class='s' x='73' y='90' width='14' height='12' rx='3'/>",
 "percent": "<circle class='f' cx='36' cy='36' r='15'/><circle class='f' cx='84' cy='84' r='15'/><path d='M92 22 28 98'/>",
 "price_tag": "<path class='f' d='M12 62V16h46l50 50-42 42Z'/><circle class='s' cx='34' cy='38' r='6'/><path class='d' d='M54 62l20 20M44 72l16 16'/>",
 "cart": "<path d='M8 20h18l14 58h56'/><path class='f' d='M32 36h78l-12 34H42Z'/><circle class='f' cx='50' cy='96' r='8'/><circle class='f' cx='88' cy='96' r='8'/><path class='d' d='M54 42v22M70 42v22M86 42v22'/>",
 "diamond": "<path class='f' d='M30 14h60l22 28-52 64L8 42Z'/><path class='d' d='M8 42h104M44 42l16 64 16-64M44 42l-14-28M76 42l14-28M44 42l16-28 16 28'/>",
 "gold_bar": "<path class='f' d='M10 106V88l12-18h76l12 18v18Z'/><path d='M10 88h100'/><path class='f' d='M32 70l10-22h36l10 22'/><path class='d' d='M42 48v22M78 48v22M22 98h20M62 98h20'/>",
 "hourglass": "<path d='M28 10h64M28 110h64'/><path class='f' d='M34 10c0 30 26 32 26 50S34 80 34 110h52c0-30-26-32-26-50s26-20 26-50Z'/><path class='d' d='M44 22c4 12 16 16 16 26 0-10 12-14 16-26M46 100h28'/>",
 "key": "<circle class='f' cx='38' cy='40' r='24'/><circle class='d' cx='38' cy='40' r='9'/><path d='M55 57 106 108M86 88l12-12M96 98l10-10'/>",
 "rocket": "<path class='f' d='M60 8c22 16 28 44 22 74H38c-6-30 0-58 22-74Z'/><circle class='d' cx='60' cy='42' r='10'/><path d='M38 66 22 90l6 14 16-8M82 66l16 24-6 14-16-8'/><path class='f' d='M50 86v12l10 16 10-16V86Z'/>",
 "medal": "<path d='M34 8 52 44M86 8 68 44'/><circle class='f' cx='60' cy='76' r='30'/><circle class='d' cx='60' cy='76' r='21'/><path class='s' d='m60 62 4 9 10 1-7 7 2 10-9-5-9 5 2-10-7-7 10-1Z'/>",
 "grad_cap": "<path class='f' d='M60 20 8 44l52 24 52-24Z'/><path d='M28 56v24c0 12 64 12 64 0V56M108 48v30'/><circle class='s' cx='108' cy='84' r='5'/>",
 "pencil": "<path class='f' d='M20 100l6-24L78 24l18 18-52 52Z'/><path d='m26 76 18 18M66 36l18 18'/><path class='d' d='M16 110h56'/><path d='m82 20 8-8 18 18-8 8'/>",
 "checklist": "<rect class='f' x='22' y='16' width='76' height='94' rx='10'/><rect class='f' x='42' y='8' width='36' height='16' rx='6'/><path class='d' d='m34 50 6 6 10-12M34 76l6 6 10-12'/><path d='M62 50h24M62 76h24M34 98h28'/>",
 "magnifier": "<circle class='f' cx='50' cy='50' r='32'/><path d='M74 74l32 32'/><path class='d' d='M34 46a18 18 0 0 1 16-16'/>",
 "fire": "<path class='f' d='M60 8c4 20 28 28 28 56a28 28 0 0 1-56 0c0-16 8-24 16-34 2 10 6 16 12 16-2-14-2-24 0-38Z'/><path class='d' d='M60 108a13 13 0 0 1-13-13c0-12 9-16 11-26 8 6 15 14 15 26a13 13 0 0 1-13 13Z'/>",
 "sprout": "<path d='M60 108V56'/><path class='f' d='M60 74C36 76 22 62 22 40c24-2 38 10 38 34Z'/><path class='f' d='M60 58C58 34 72 18 98 18c2 26-12 42-38 40Z'/><path class='d' d='M30 46l20 20M70 42l14-8'/><path d='M30 108h60'/>",
 "drop": "<path class='f' d='M60 8C86 40 100 56 100 76a40 40 0 0 1-80 0C20 56 34 40 60 8Z'/><path class='d' d='M38 82a22 22 0 0 0 16 20'/>",
 "battery": "<rect class='f' x='10' y='36' width='88' height='48' rx='10'/><path d='M106 52v16'/><g class='s'><rect x='20' y='46' width='16' height='28' rx='3'/><rect x='42' y='46' width='16' height='28' rx='3'/><rect x='64' y='46' width='16' height='28' rx='3'/></g>",
 "heartbeat": "<path class='f' d='M60 104 18 64C-4 40 28 10 50 30l10 10 10-10c22-20 54 10 32 34Z'/><path class='d' d='M16 64h28l8-16 14 32 10-22 6 6h22'/>",
 "medical": "<rect class='f' x='16' y='16' width='88' height='88' rx='18'/><path d='M60 34v52M34 60h52'/>",
 "runner": "<circle class='f' cx='74' cy='18' r='9'/><path d='M68 34 54 64 34 70M54 64l20 20-8 24M54 64 38 84 20 92M64 42l18 10 14-10'/>",
 "apple": "<path class='f' d='M60 36C50 28 20 30 22 62c2 26 20 46 32 46 4 0 4-2 6-2s2 2 6 2c12 0 30-20 32-46 2-32-28-34-38-26Z'/><path d='M60 36c0-12 4-20 12-26'/><path class='f' d='M64 24c6-8 16-8 22-4-4 8-14 10-22 4Z'/>",
 "coffee": "<path class='f' d='M18 44h66v30c0 18-12 30-33 30S18 92 18 74Z'/><path d='M84 52h8a12 12 0 0 1 0 24h-8M12 114h78'/><path class='d' d='M34 14c-6 8 6 10 0 20M52 14c-6 8 6 10 0 20M70 14c-6 8 6 10 0 20'/>",
 "alarm": "<circle class='f' cx='60' cy='66' r='36'/><path class='d' d='M60 44v22l14 10'/><path d='M20 28 36 14M100 28 84 14M34 102l-8 10M86 102l8 10'/>",
 "stopwatch": "<circle class='f' cx='60' cy='68' r='38'/><path d='M48 10h24M60 10v20M98 26l8 8'/><path class='d' d='M60 68 80 46M60 36v6M92 68h-6M60 100v-6M28 68h6'/><circle class='s' cx='60' cy='68' r='4'/>",
 "sunrise": "<path class='f' d='M20 84a40 40 0 0 1 80 0Z'/><path d='M8 84h104M30 98h60M44 110h32'/><path class='d' d='M60 14v14M22 32l10 10M98 32 88 42M6 60h12M102 60h12'/>",
 "envelope": "<rect class='f' x='10' y='26' width='100' height='68' rx='10'/><path d='m12 32 48 36 48-36'/><path class='d' d='M12 90 44 60M108 90 76 60'/>",
 "bell": "<path class='f' d='M28 88h64c-9-9-12-20-12-36 0-17-8-29-20-32-12 3-20 15-20 32 0 16-3 27-12 36Z'/><path d='M60 12v8M50 98a10 10 0 0 0 20 0'/><path class='d' d='M44 56c0-10 4-18 10-22'/>",
 "thumbs_up": "<path class='f' d='M10 54h24v54H10Z'/><path class='f' d='M34 56 50 18c9 0 15 7 13 17l-3 15h34c8 0 13 6 11 14l-8 34c-2 6-6 10-13 10H34Z'/>",
 "dialog": "<path class='f' d='M10 16h66v44H40L24 74V60H10Z'/><path class='f' d='M48 66h62v34H98v14L80 100H48Z'/><path class='d' d='M24 32h38M24 44h24M62 80h36'/>",
 "video": "<rect class='f' x='8' y='34' width='72' height='54' rx='10'/><path class='f' d='M80 54 112 36v50L80 70Z'/><circle class='s' cx='24' cy='48' r='4'/>",
 "microphone": "<rect class='f' x='42' y='8' width='36' height='60' rx='18'/><path d='M28 52c0 22 14 34 32 34s32-12 32-34M60 86v20M42 110h36'/><path class='d' d='M42 28h36M42 42h36'/>",
 "share": "<circle class='f' cx='26' cy='60' r='12'/><circle class='f' cx='90' cy='26' r='12'/><circle class='f' cx='90' cy='94' r='12'/><path d='M37 54 79 32M37 66 79 88'/>",
 "link": "<path d='M52 70a18 18 0 0 1 0-26l16-16a18 18 0 0 1 26 26l-8 8'/><path d='M68 50a18 18 0 0 1 0 26L52 92a18 18 0 0 1-26-26l8-8'/><path class='d' d='M48 72 72 48'/>",
 "globe": "<circle class='f' cx='60' cy='60' r='48'/><ellipse class='d' cx='60' cy='60' rx='20' ry='48'/><path class='d' d='M12 60h96M20 36h80M20 84h80'/>",
 "laptop": "<rect class='f' x='20' y='18' width='80' height='58' rx='7'/><path d='M6 92h108l-10 12H16Z'/><path class='d' d='M32 34h28M32 46h44M32 58h20'/>",
 "code": "<path d='m38 34-26 26 26 26M82 34l26 26-26 26'/><path class='d' d='M70 22 50 98'/>",
 "database": "<ellipse class='f' cx='60' cy='26' rx='40' ry='14'/><path d='M20 26v68c0 8 18 14 40 14s40-6 40-14V26'/><path class='d' d='M20 50c0 8 18 14 40 14s40-6 40-14M20 72c0 8 18 14 40 14s40-6 40-14'/>",
 "cloud": "<path class='f' d='M32 94a22 22 0 0 1-2-44 30 30 0 0 1 58-6 25 25 0 0 1 2 50Z'/><path class='d' d='M60 86V58M48 70l12-12 12 12'/>",
 "wifi": "<path d='M12 46a68 68 0 0 1 96 0M28 62a45 45 0 0 1 64 0M44 78a22 22 0 0 1 32 0'/><circle class='s' cx='60' cy='94' r='6'/>",
 "chip": "<rect class='f' x='32' y='32' width='56' height='56' rx='9'/><rect class='d' x='46' y='46' width='28' height='28' rx='4'/><path d='M44 32V14M60 32V14M76 32V14M44 106V88M60 106V88M76 106V88M32 44H14M32 60H14M32 76H14M106 44H88M106 60H88M106 76H88'/>",
 "fingerprint": "<path d='M22 50c4-18 18-30 38-30s34 12 38 30M32 62c0-16 12-26 28-26s28 10 28 26v10'/><path class='d' d='M44 70c0-10 6-16 16-16s16 6 16 16v12c0 12 2 18 8 26M56 70v12c0 14 4 22 12 28M32 82c0 14 4 22 10 30M20 70v6'/>",
 "blockchain": "<rect class='f' x='6' y='42' width='30' height='30' rx='6'/><rect class='f' x='45' y='42' width='30' height='30' rx='6'/><rect class='f' x='84' y='42' width='30' height='30' rx='6'/><path d='M36 57h9M75 57h9'/><path class='d' d='M14 52h14M14 62h14M53 52h14M53 62h14M92 52h14M92 62h14M21 42V26h78v16M21 72v22h78V72'/>",
 "cube": "<path class='f' d='M60 8 104 30v50L60 106 16 80V30Z'/><path class='d' d='M16 30 60 54l44-24M60 54v52'/>",
 "infinity": "<path class='f' d='M60 60c-9-14-19-24-31-24C16 36 8 47 8 60s8 24 21 24c12 0 22-10 31-24s19-24 31-24c13 0 21 11 21 24s-8 24-21 24c-12 0-22-10-31-24Z'/>",
 "repeat": "<path d='M22 52V42c0-10 8-18 18-18h46'/><path d='m76 10 14 14-14 14'/><path d='M98 68v10c0 10-8 18-18 18H34'/><path d='m44 82-14 14 14 14'/>",
 "calendar_check": "<rect class='f' x='16' y='22' width='88' height='84' rx='9'/><path d='M16 44h88M38 12v20M82 12v20'/><path d='m38 76 14 14 30-30'/>",
 "smile": "<circle class='f' cx='60' cy='60' r='48'/><path class='d' d='M42 48v8M78 48v8'/><path d='M36 72c6 16 42 16 48 0'/>",
 "sad": "<circle class='f' cx='60' cy='60' r='48'/><path class='d' d='M42 48v8M78 48v8'/><path d='M38 86c6-14 38-14 44 0'/>",
 "anchor": "<circle class='f' cx='60' cy='22' r='10'/><path d='M60 32v76M42 52h36M12 72c4 24 24 38 48 38s44-14 48-38'/><path d='m12 72-4-16M12 72l14-6M108 72l4-16M108 72l-14-6'/>",
 "door": "<rect class='f' x='28' y='10' width='64' height='100' rx='5'/><rect class='d' x='40' y='24' width='40' height='34' rx='3'/><rect class='d' x='40' y='68' width='40' height='30' rx='3'/><circle class='s' cx='82' cy='62' r='4'/>",
 "ladder": "<path d='M34 8v104M86 8v104M34 28h52M34 50h52M34 72h52M34 94h52'/><path class='d' d='M20 112h80'/>",
 "bridge": "<path d='M6 66h108M34 66V24M86 66V24'/><path class='d' d='M6 54 34 24 60 66 86 24l28 30M46 40v26M74 40v26M20 42v24M100 42v24'/><path class='f' d='M6 90h108v18H6Z'/>",
 "umbrella": "<path class='f' d='M10 60C10 32 32 12 60 12s50 20 50 48Z'/><path d='M10 60c8-8 18-8 25 0 8-8 17-8 25 0 8-8 17-8 25 0 8-8 17-8 25 0M60 60v38a10 10 0 0 1-20 0'/><path class='d' d='M36 56C38 36 48 22 60 14M84 56C82 36 72 22 60 14'/>",
 "flask": "<path d='M44 10h32'/><path class='f' d='M50 10v36L22 96c-5 9 0 16 9 16h58c9 0 14-7 9-16L70 46V10'/><path class='d' d='M34 82h52'/><circle class='s' cx='52' cy='94' r='4'/><circle class='s' cx='70' cy='88' r='3'/>",
 "atom": "<ellipse class='f' cx='60' cy='60' rx='50' ry='19'/><ellipse cx='60' cy='60' rx='50' ry='19' transform='rotate(60 60 60)'/><ellipse cx='60' cy='60' rx='50' ry='19' transform='rotate(120 60 60)'/><circle class='s' cx='60' cy='60' r='8'/>",
 "palette": "<path class='f' d='M60 10C31 10 10 32 10 60s20 50 46 50c9 0 12-6 9-13s1-13 11-13h14c17 0 30-10 30-26C110 30 88 10 60 10Z'/><g class='s'><circle cx='34' cy='56' r='6'/><circle cx='48' cy='34' r='6'/><circle cx='74' cy='32' r='6'/><circle cx='90' cy='52' r='6'/></g>",
 "camera": "<path class='f' d='M10 40h26l8-14h32l8 14h26v66H10Z'/><circle class='d' cx='60' cy='72' r='24'/><circle cx='60' cy='72' r='12'/><circle class='s' cx='96' cy='52' r='3'/>",
 "music": "<path d='M42 92V24l60-14v68'/><path class='d' d='M42 44l60-14'/><ellipse class='f' cx='30' cy='94' rx='14' ry='11'/><ellipse class='f' cx='90' cy='80' rx='14' ry='11'/>",
 "headphones": "<path d='M16 72V62c0-26 20-46 44-46s44 20 44 46v10'/><rect class='f' x='10' y='68' width='22' height='38' rx='9'/><rect class='f' x='88' y='68' width='22' height='38' rx='9'/>",
 "gift": "<rect class='f' x='16' y='54' width='88' height='54' rx='4'/><rect class='f' x='10' y='36' width='100' height='18' rx='4'/><path d='M60 36v72'/><path class='d' d='M60 36C44 36 32 28 38 18s22 0 22 18c0-18 14-28 24-18s-6 18-24 18Z'/>",
 "waves": "<path class='d' d='M8 36c12-12 24-12 36 0s24 12 36 0 24-12 32-4'/><path d='M8 62c12-12 24-12 36 0s24 12 36 0 24-12 32-4'/><path d='M8 88c12-12 24-12 36 0s24 12 36 0 24-12 32-4'/>",
 "candles": "<path d='M30 12v16M30 76v22M60 8v22M60 88v18M90 24v12M90 94v16'/><rect class='f' x='20' y='28' width='20' height='48' rx='3'/><rect class='s' x='50' y='30' width='20' height='58' rx='3'/><rect class='f' x='80' y='36' width='20' height='58' rx='3'/>",
 "safe": "<rect class='f' x='10' y='14' width='100' height='88' rx='10'/><rect class='d' x='24' y='28' width='72' height='60' rx='6'/><circle cx='60' cy='58' r='16'/><path class='d' d='M60 46v24M48 58h24'/><path d='M28 102v8M92 102v8'/>",
 "receipt": "<path class='f' d='M24 8h72v104l-12-8-12 8-12-8-12 8-12-8-12 8Z'/><path class='d' d='M38 32h44M38 50h44M38 68h24'/><circle class='s' cx='76' cy='78' r='4'/>",
 "document": "<path class='f' d='M28 8h44l24 24v80H28Z'/><path d='M72 8v24h24'/><path class='d' d='M40 52h40M40 68h40M40 84h24'/>",
 "person": "<circle class='f' cx='60' cy='34' r='20'/><path class='f' d='M20 108c0-24 18-40 40-40s40 16 40 40Z'/>",
 "thought": "<path class='f' d='M28 72a20 20 0 0 1-2-40 26 26 0 0 1 50-4 22 22 0 0 1 14 44Z'/><circle class='f' cx='40' cy='90' r='7'/><circle class='f' cx='28' cy='104' r='4'/>",
 "exclamation": "<circle class='f' cx='60' cy='60' r='48'/><path d='M60 30v36'/><circle class='s' cx='60' cy='82' r='5'/>",
 "check": "<circle class='f' cx='60' cy='60' r='48'/><path d='m36 62 16 16 32-34'/>",
 "cross": "<circle class='f' cx='60' cy='60' r='48'/><path d='M42 42 78 78M78 42 42 78'/>",
 "gauge": "<path class='f' d='M14 84a46 46 0 1 1 92 0Z'/><path d='M60 84 82 50'/><circle class='s' cx='60' cy='84' r='6'/><path class='d' d='M22 66l6 3M32 46l5 5M60 34v7M88 46l-5 5M98 66l-6 3'/>",
 "podium": "<path class='f' d='M8 108V72h32v36ZM40 108V46h40v62ZM80 108V84h32v24Z'/><path class='s' d='m60 14 5 11 12 1-9 8 3 12-11-6-11 6 3-12-9-8 12-1Z'/>",
 "signpost": "<path d='M60 8v102M40 110h40'/><path class='f' d='M22 20h56l12 12-12 12H22Z'/><path class='f' d='M98 56H44L32 68l12 12h54Z'/>",
 "balloon": "<path class='f' d='M60 8c20 0 34 16 34 36 0 22-16 38-34 46-18-8-34-24-34-46C26 24 40 8 60 8Z'/><path d='m54 98 6-8 6 8Z'/><path d='M60 98c-10 6 10 12 0 22'/><path class='d' d='M42 34c2-8 8-14 16-16'/>",
 "boat": "<path class='f' d='M8 70h104l-16 28H24Z'/><path d='M60 70V10'/><path class='f' d='M64 14 98 62H64Z'/><path class='f' d='M56 24 28 62h28Z'/><path class='d' d='M10 110c12-8 24-8 36 0s24 8 36 0 20-6 28 0'/>",
 "lock_open": "<rect class='f' x='20' y='52' width='80' height='56' rx='9'/><path d='M36 52V36a24 24 0 0 1 46-9'/><circle class='s' cx='60' cy='76' r='5'/><path class='d' d='M60 80v12'/>",
 "turtle": "<path class='f' d='M20 80c0-26 18-42 42-42s42 16 42 42Z'/><path class='d' d='M62 38v42M38 50l14 14M86 50 72 64'/><path d='M104 80c4-10 8-14 14-12M30 80v14M80 80v14M20 80c-6 2-10 6-12 12'/>",
 "bookmark": "<path class='f' d='M30 10h60v100L60 84 30 110Z'/><path class='d' d='M46 32h28'/>",
 "user_plus": "<circle class='f' cx='46' cy='34' r='18'/><path class='f' d='M8 106c0-22 16-38 38-38s38 16 38 38Z'/><path d='M96 38v28M82 52h28'/>",
 "dollar": "<circle class='f' cx='60' cy='60' r='50'/><circle class='d' cx='60' cy='60' r='41'/><path d='M60 22v76M81 45c-4-8-12-12-21-12-12 0-21 6-21 14 0 20 42 10 42 30 0 8-9 14-21 14-9 0-17-4-21-12'/>",
 "newspaper": "<rect class='f' x='12' y='20' width='96' height='80' rx='8'/><path class='d' d='M26 36h40v28H26ZM76 36h20M76 50h20M26 78h70M26 90h50'/>",
 "map": "<path class='f' d='M10 24 40 12l40 12 30-12v84L80 108 40 96 10 108Z'/><path class='d' d='M40 12v84M80 24v84'/>",
 "send": "<path class='f' d='M10 56 110 10 80 108 58 78Z'/><path d='M58 78 110 10M58 78 56 104 72 90'/>",
 "layers": "<path class='f' d='M60 12 110 38 60 64 10 38Z'/><path d='m10 60 50 26 50-26M10 82l50 26 50-26'/>",
 "funnel": "<path class='f' d='M10 16h100L72 62v40l-24 8V62Z'/>",
 "cat": "<path class='f' d='M20 16 46 34c9-3 19-3 28 0l26-18 6 46c0 28-18 44-46 44S14 90 14 62Z'/><circle class='s' cx='42' cy='60' r='4.5'/><circle class='s' cx='78' cy='60' r='4.5'/><path class='s' d='M54 72h12l-6 7Z'/><path d='M60 79v6M60 85q-6 6-12 2M60 85q6 6 12 2'/><path class='d' d='M6 68l24 5M8 84l22-5M114 68l-24 5M112 84l-22-5'/>",
 "dog": "<path class='f' d='M38 22h44c10 0 16 10 16 24v22c0 24-16 40-38 40S22 92 22 68V46c0-14 6-24 16-24Z'/><path class='f' d='M36 24C20 18 8 34 10 62c1 10 9 14 15 8l5-28Z'/><path class='f' d='M84 24c16-6 28 10 26 38-1 10-9 14-15 8l-5-28Z'/><circle class='s' cx='46' cy='54' r='4.5'/><circle class='s' cx='74' cy='54' r='4.5'/><path class='f' d='M44 76h32v8c0 12-7 20-16 20s-16-8-16-20Z'/><path class='s' d='M53 78h14l-7 8Z'/><path d='M60 86v8'/>",
 "rabbit": "<path class='f' d='M46 54C32 40 32 10 44 8c10-1 10 26 2 46Z'/><path class='f' d='M74 54C88 40 88 10 76 8c-10-1-10 26-2 46Z'/><path class='f' d='M24 80c0-20 14-32 36-32s36 12 36 32c0 20-14 30-36 30S24 100 24 80Z'/><circle class='s' cx='45' cy='76' r='4.5'/><circle class='s' cx='75' cy='76' r='4.5'/><path class='s' d='M54 86h12l-6 6Z'/><path d='M60 92v5M60 97q-6 5-11 1M60 97q6 5 11 1'/>",
 "mouse": "<circle class='f' cx='28' cy='34' r='17'/><circle class='f' cx='92' cy='34' r='17'/><path class='f' d='M24 62c0-22 16-36 36-36s36 14 36 36c0 22-16 38-36 44C40 100 24 84 24 62Z'/><circle class='s' cx='44' cy='58' r='4.5'/><circle class='s' cx='76' cy='58' r='4.5'/><circle class='s' cx='60' cy='88' r='5.5'/><path class='d' d='M6 78l28 6M8 94l26-6M114 78l-28 6M112 94l-26-6'/>",
 "horse": "<path class='f' d='M38 34 28 12 52 28Z'/><path class='f' d='M82 34 92 12 68 28Z'/><path class='f' d='M42 28h36l8 46c2 22-6 36-26 36S32 96 34 74Z'/><path class='d' d='M60 30v10M60 46v8'/><circle class='s' cx='45' cy='56' r='4.5'/><circle class='s' cx='75' cy='56' r='4.5'/><circle class='s' cx='52' cy='96' r='3.5'/><circle class='s' cx='68' cy='96' r='3.5'/><path d='M40 84h40'/>",
 "donkey": "<path class='f' d='M47 38C30 32 22 14 28 6c10 2 24 14 28 32Z'/><path class='f' d='M73 38c17-6 25-24 19-32-10 2-24 14-28 32Z'/><path class='f' d='M42 34h36l8 40c2 22-6 34-26 34S32 96 34 74Z'/><path class='f' d='M40 84h40v6c0 12-8 18-20 18s-20-6-20-18Z'/><circle class='s' cx='45' cy='58' r='4.5'/><circle class='s' cx='75' cy='58' r='4.5'/><circle class='s' cx='52' cy='96' r='3.5'/><circle class='s' cx='68' cy='96' r='3.5'/>",
 "goat": "<path class='f' d='M46 34C28 34 18 20 22 6c18 2 32 12 34 28Z'/><path class='f' d='M74 34c18 0 28-14 24-28-18 2-32 12-34 28Z'/><path class='f' d='M42 32h36l6 40c2 20-6 32-24 32S34 92 36 72Z'/><path class='f' d='M38 46 14 42l8 16 18 0Z'/><path class='f' d='M82 46l24-4-8 16-18 0Z'/><circle class='s' cx='48' cy='58' r='4.5'/><circle class='s' cx='72' cy='58' r='4.5'/><path class='d' d='M54 92h12'/><path d='M54 104l6 12 6-12'/>",
 "bear": "<circle class='f' cx='28' cy='30' r='16'/><circle class='f' cx='92' cy='30' r='16'/><path class='f' d='M60 22c26 0 44 18 44 42s-18 44-44 44S16 88 16 64 34 22 60 22Z'/><path class='f' d='M42 80c0-8 8-14 18-14s18 6 18 14-8 14-18 14-18-6-18-14Z'/><circle class='s' cx='42' cy='54' r='4.5'/><circle class='s' cx='78' cy='54' r='4.5'/><path class='s' d='M53 72h14l-7 8Z'/><path d='M60 80v6M60 86q-6 5-10 2M60 86q6 5 10 2'/>",
 "panda": "<circle class='s' cx='28' cy='30' r='15'/><circle class='s' cx='92' cy='30' r='15'/><path class='f' d='M60 22c26 0 44 18 44 42s-18 44-44 44S16 88 16 64 34 22 60 22Z'/><path class='f' d='M38 50c8-6 16 0 14 10-2 10-12 10-16 2-2-4-1-9 2-12Z'/><path class='f' d='M82 50c-8-6-16 0-14 10 2 10 12 10 16 2 2-4 1-9-2-12Z'/><circle class='s' cx='44' cy='57' r='3.5'/><circle class='s' cx='76' cy='57' r='3.5'/><path class='s' d='M53 74h14l-7 8Z'/><path d='M60 82v6M60 88q-6 5-10 2M60 88q6 5 10 2'/>",
 "monkey": "<circle class='f' cx='14' cy='62' r='13'/><circle class='f' cx='106' cy='62' r='13'/><path class='f' d='M60 14c26 0 42 16 42 42s-16 50-42 50-42-24-42-50S34 14 60 14Z'/><path class='d' d='M38 52c0-12 10-14 22-4 12-10 22-8 22 4 0 8-6 12-12 16 8 4 10 12 6 20-6 8-30 8-36 0-4-8-2-16 6-20-6-4-8-8-8-16Z'/><circle class='s' cx='50' cy='54' r='4'/><circle class='s' cx='70' cy='54' r='4'/><circle class='s' cx='56' cy='76' r='2.5'/><circle class='s' cx='64' cy='76' r='2.5'/><path d='M50 90q10 6 20 0'/>",
 "elephant": "<path class='f' d='M32 28C8 20 2 52 10 74c5 12 18 10 24 0Z'/><path class='f' d='M88 28c24-8 30 24 22 46-5 12-18 10-24 0Z'/><path class='f' d='M34 20c8-8 44-8 52 0 6 6 6 22 2 36-3 10-8 14-12 18H44c-4-4-9-8-12-18-4-14-4-30 2-36Z'/><path class='f' d='M48 66h24v34c0 10-6 14-12 14s-12-4-12-14Z'/><circle class='s' cx='46' cy='46' r='4.5'/><circle class='s' cx='74' cy='46' r='4.5'/><path class='d' d='M48 82h24M48 94h24'/>",
 "giraffe": "<path d='M50 22V10M70 22V10'/><circle class='s' cx='50' cy='8' r='5'/><circle class='s' cx='70' cy='8' r='5'/><path class='f' d='M42 38 20 32l8 16 14-2ZM78 38l22-6-8 16-14-2Z'/><path class='f' d='M42 24h36l4 36c0 12-4 20-10 24H48c-6-4-10-12-10-24Z'/><path class='f' d='M48 84 40 114h40l-8-30'/><circle class='s' cx='49' cy='48' r='4.5'/><circle class='s' cx='71' cy='48' r='4.5'/><path class='d' d='M48 70h24'/><circle class='s' cx='53' cy='99' r='3.5'/><circle class='s' cx='67' cy='93' r='3.5'/>",
 "camel": "<path d='M38 86v24M52 86v24M82 86v24M96 86v24'/><path class='f' d='M32 72c0-6 6-10 12-10 2-14 16-18 22-6 4-12 20-14 24 0 8-2 14 4 14 12 0 6-2 10-4 14H36c-2-2-4-6-4-10Z'/><path class='f' d='M34 70 46 66 36 30 18 36Z'/><path class='f' d='M6 30c0-8 6-12 14-12h12c6 0 8 4 6 10l-8 10H12c-4 0-6-4-6-8Z'/><circle class='s' cx='24' cy='26' r='3'/><path class='d' d='M10 34h10'/><path class='d' d='M110 76v18'/>",
 "tiger": "<circle class='f' cx='26' cy='30' r='13'/><circle class='f' cx='94' cy='30' r='13'/><path class='f' d='M60 20c28 0 46 16 46 42 0 26-18 46-46 46S14 88 14 62 32 20 60 20Z'/><path class='d' d='M60 22v14M46 24l5 12M74 24l-5 12M14 56l14 4M16 74l14-3M106 56l-14 4M104 74l-14-3'/><circle class='s' cx='44' cy='56' r='4.5'/><circle class='s' cx='76' cy='56' r='4.5'/><path class='s' d='M54 70h12l-6 7Z'/><path d='M60 77v6M60 83q-8 7-14 3M60 83q8 7 14 3'/>",
 "leopard": "<circle class='f' cx='26' cy='30' r='13'/><circle class='f' cx='94' cy='30' r='13'/><path class='f' d='M60 20c28 0 46 16 46 42 0 26-18 46-46 46S14 88 14 62 32 20 60 20Z'/><circle class='s' cx='38' cy='38' r='3'/><circle class='s' cx='82' cy='38' r='3'/><circle class='s' cx='60' cy='32' r='3'/><circle class='s' cx='24' cy='62' r='3'/><circle class='s' cx='96' cy='62' r='3'/><circle class='s' cx='28' cy='80' r='3'/><circle class='s' cx='92' cy='80' r='3'/><path class='d' d='M44 62q-3 12 3 24M76 62q3 12-3 24'/><circle class='s' cx='44' cy='56' r='4.5'/><circle class='s' cx='76' cy='56' r='4.5'/><path class='s' d='M54 72h12l-6 7Z'/><path d='M60 79v5M60 84q-7 6-12 2M60 84q7 6 12 2'/>",
 "deer": "<path d='M46 34C40 24 38 14 34 6M38 20 24 16M36 28 20 28M74 34c6-10 8-20 12-28M82 20l14-4M84 28l16 0'/><path class='f' d='M40 40 18 36l12 14 12-2ZM80 40l22-4-12 14-12-2Z'/><path class='f' d='M40 34h40l-6 44c-1 16-8 28-14 28s-13-12-14-28Z'/><circle class='s' cx='49' cy='58' r='4.5'/><circle class='s' cx='71' cy='58' r='4.5'/><circle class='s' cx='60' cy='98' r='5.5'/>",
 "pig": "<path class='f' d='M20 38 36 14 52 28Z'/><path class='f' d='M100 38 84 14 68 28Z'/><path class='f' d='M60 24c26 0 42 16 42 40 0 26-18 42-42 42S18 90 18 64 34 24 60 24Z'/><rect class='f' x='40' y='66' width='40' height='28' rx='14'/><circle class='s' cx='52' cy='80' r='3.8'/><circle class='s' cx='68' cy='80' r='3.8'/><circle class='s' cx='42' cy='52' r='4.5'/><circle class='s' cx='78' cy='52' r='4.5'/>",
 "koala": "<circle class='f' cx='22' cy='36' r='20'/><circle class='d' cx='22' cy='36' r='9'/><circle class='f' cx='98' cy='36' r='20'/><circle class='d' cx='98' cy='36' r='9'/><path class='f' d='M60 24c26 0 42 16 42 40 0 26-18 42-42 42S18 90 18 64 34 24 60 24Z'/><path class='s' d='M52 62h16c4 0 6 6 4 12-2 6-6 8-12 8s-10-2-12-8c-2-6 0-12 4-12Z'/><circle class='s' cx='40' cy='52' r='4.5'/><circle class='s' cx='80' cy='52' r='4.5'/><path d='M60 84v6M60 90q-6 4-10 1M60 90q6 4 10 1'/>",
 "squirrel": "<path class='f' d='M62 96c20 6 44-14 38-44-3-14-14-26-30-26 12 12 14 30-6 48Z'/><path class='f' d='M30 54c4-8 26-8 32 2 6 12 4 32-6 42-10 8-26 6-30-8-4-12-4-26 4-36Z'/><circle class='f' cx='38' cy='36' r='15'/><path class='f' d='M42 24 52 10 54 28Z'/><circle class='s' cx='32' cy='33' r='3.2'/><circle class='s' cx='24' cy='40' r='3'/><path class='d' d='M40 74q8 4 8 16'/><path d='M42 104h14'/>",
 "hedgehog": "<path class='f' d='M14 84 20 66 14 56 28 54 28 40 42 44 48 30 58 38 66 26 72 40 86 34 86 48 100 46 96 58 108 64 100 74 108 86Z'/><path class='f' d='M8 88c2-10 10-16 24-16 6 8 6 16 0 22-14 2-22 0-24-6Z'/><circle class='s' cx='9' cy='84' r='3.5'/><circle class='s' cx='24' cy='80' r='3.5'/><path d='M46 98v10M80 98v10'/>",
 "bat": "<path class='f' d='M48 52C36 36 22 30 6 32c6 8 6 16 2 24 8-2 14 2 16 10 6-6 12-6 18 0 2-6 4-10 6-14Z'/><path class='f' d='M72 52c12-16 26-22 42-20-6 8-6 16-2 24-8-2-14 2-16 10-6-6-12-6-18 0-2-6-4-10-6-14Z'/><path class='f' d='M60 34c8 0 12 8 12 20v28c0 8-6 14-12 14s-12-6-12-14V54c0-12 4-20 12-20Z'/><path class='f' d='M50 38 46 20l12 12ZM70 38l4-18-12 12Z'/><circle class='s' cx='55' cy='52' r='3'/><circle class='s' cx='65' cy='52' r='3'/><path class='d' d='M55 66l2 4 3-3 3 3 2-4'/>",
 "rhino": "<path class='f' d='M36 32 24 10 46 22ZM84 32l12-22-22 12Z'/><path class='f' d='M32 40c0-14 12-22 28-22s28 8 28 22l6 36c2 22-10 34-34 34S24 98 26 76Z'/><path class='f' d='M50 72 60 30 70 72Z'/><circle class='s' cx='38' cy='56' r='4'/><circle class='s' cx='82' cy='56' r='4'/><circle class='s' cx='47' cy='94' r='3.5'/><circle class='s' cx='73' cy='94' r='3.5'/>",
 "hippo": "<circle class='f' cx='38' cy='30' r='12'/><circle class='f' cx='82' cy='30' r='12'/><path class='f' d='M20 62c0-24 18-34 40-34s40 10 40 34v24c0 14-12 22-40 22S20 100 20 86Z'/><circle class='s' cx='38' cy='30' r='4'/><circle class='s' cx='82' cy='30' r='4'/><circle class='s' cx='46' cy='72' r='4'/><circle class='s' cx='74' cy='72' r='4'/><path d='M28 92h64'/><path class='d' d='M10 46l8 4M110 46l-8 4'/>",
 "gorilla": "<path class='f' d='M60 14c22 0 36 10 38 26 8 6 10 18 8 30-2 22-18 38-46 38S16 92 14 70c-2-12 0-24 8-30 2-16 16-26 38-26Z'/><path class='d' d='M32 50q28-16 56 0'/><circle class='s' cx='46' cy='58' r='4.5'/><circle class='s' cx='74' cy='58' r='4.5'/><circle class='s' cx='55' cy='76' r='2.8'/><circle class='s' cx='65' cy='76' r='2.8'/><path d='M42 90q18 10 36 0'/>",
 "unicorn": "<path class='f' d='M38 36 26 18 50 32Z'/><path class='f' d='M82 36 94 18 70 32Z'/><path class='f' d='M42 32h36l8 42c2 22-6 36-26 36S32 96 34 74Z'/><path class='f' d='M54 32 60 2 66 32Z'/><path class='d' d='M55 22l9-3M56 13l7-2'/><circle class='s' cx='45' cy='58' r='4.5'/><circle class='s' cx='75' cy='58' r='4.5'/><circle class='s' cx='52' cy='98' r='3.5'/><circle class='s' cx='68' cy='98' r='3.5'/><path class='d' d='M98 50l3 7 7 3-7 3-3 7-3-7-7-3 7-3Z'/>",
 "chicken": "<path class='f' d='M26 28 30 14 36 22 41 12 46 24Z'/><circle class='f' cx='36' cy='38' r='14'/><path class='s' d='M24 36 8 40l16 6Z'/><path class='f' d='M28 50c-3 10 3 14 7 9Z'/><path class='f' d='M36 52c10-4 34-4 46 8 10 10 8 26-2 34-10 8-30 6-40-4Z'/><path class='f' d='M80 62 104 34 108 62 102 84 84 84Z'/><circle class='s' cx='32' cy='35' r='3'/><path class='d' d='M52 70q12 8 24 0'/><path d='M54 94v14M70 94v14M50 108h8M66 108h8'/>",
 "chick": "<path d='M54 28q4-12 12 0M60 26v-8'/><circle class='f' cx='60' cy='66' r='36'/><path class='s' d='M52 62h16l-8 11Z'/><circle class='s' cx='44' cy='54' r='4'/><circle class='s' cx='76' cy='54' r='4'/><path class='d' d='M22 70q-8 10 2 20M98 70q8 10-2 20'/><path d='M48 102v8M72 102v8M42 110h12M66 110h12'/>",
 "duck": "<path class='f' d='M36 52c-4 14 2 36 24 42 22 6 44-6 44-26-12 6-22 0-24-12-4-12-24-18-44-4Z'/><circle class='f' cx='38' cy='38' r='15'/><path class='s' d='M24 38 6 42l18 8Z'/><circle class='s' cx='36' cy='33' r='3'/><path class='d' d='M62 74q12 6 24-2'/><path class='d' d='M10 108q8-6 16 0 8 6 16 0 8-6 16 0 8 6 16 0 8-6 16 0'/>",
 "swan": "<path class='f' d='M30 88c0-14 14-24 32-24 22 0 38 8 38 22 0 10-14 18-34 18S30 98 30 88Z'/><path class='f' d='M36 76c-10-14-10-36 4-44 8-4 18 0 16 10-2 6-8 8-8 16 0 8 4 12 10 14Z'/><path class='s' d='M38 30 22 34l16 6Z'/><circle class='s' cx='46' cy='34' r='2.8'/><path class='d' d='M62 84q14 8 28 0'/>",
 "eagle": "<path class='f' d='M54 46C40 30 24 28 6 36c8 4 12 10 12 18 8-2 14 2 18 10 6-6 14-8 20-6Z'/><path class='f' d='M66 46c14-16 30-18 48-10-8 4-12 10-12 18-8-2-14 2-18 10-6-6-14-8-20-6Z'/><path class='d' d='M16 44l14 8M12 54l16 6M104 44l-14 8M108 54l-16 6'/><path class='f' d='M52 30c0-8 4-12 8-12s8 4 8 12v26c0 10-4 20-8 28-4-8-8-18-8-28Z'/><path class='f' d='M50 84h20l6 26H44Z'/><path class='s' d='M55 26h10l-5 12Z'/><circle class='s' cx='56' cy='24' r='2'/><circle class='s' cx='64' cy='24' r='2'/>",
 "owl": "<path class='f' d='M32 30c0-10 8-16 16-12l12 6 12-6c8-4 16 2 16 12v46c0 16-14 28-28 28S32 92 32 76Z'/><circle class='f' cx='46' cy='52' r='14'/><circle class='f' cx='74' cy='52' r='14'/><circle class='s' cx='46' cy='52' r='5'/><circle class='s' cx='74' cy='52' r='5'/><path class='s' d='M54 64h12l-6 12Z'/><path class='d' d='M46 88q14 8 28 0M50 100q10 6 20 0'/><path d='M46 110h10M64 110h10'/>",
 "parrot": "<path class='f' d='M40 48c-4 24-2 40 14 52l10 12 4-14c8-16 4-38-8-50Z'/><circle class='f' cx='54' cy='34' r='18'/><path class='s' d='M38 28c-14-4-20 8-14 20 6-4 12-8 14-14Z'/><circle class='s' cx='54' cy='30' r='3.5'/><path class='d' d='M58 64q10 12 6 30M44 70q8 6 8 20'/><path d='M82 98h28'/>",
 "peacock": "<path class='f' d='M8 74C8 36 30 10 60 10s52 26 52 64Z'/><path class='d' d='M60 70 16 48M60 70 30 22M60 70 60 12M60 70 90 22M60 70 104 48'/><circle class='s' cx='60' cy='24' r='5'/><circle class='s' cx='32' cy='34' r='5'/><circle class='s' cx='88' cy='34' r='5'/><circle class='s' cx='18' cy='56' r='5'/><circle class='s' cx='102' cy='56' r='5'/><path class='f' d='M60 114c-12 0-14-24-12-40 2-8 6-12 12-12s10 4 12 12c2 16 0 40-12 40Z'/><circle class='f' cx='60' cy='56' r='9'/><path d='M60 47v-8M56 40l4-6 4 6'/><path class='s' d='M56 58h8l-4 6Z'/>",
 "penguin": "<path class='f' d='M60 10c-16 0-26 14-26 34 0 14-6 22-6 40 0 16 14 26 32 26s32-10 32-26c0-18-6-26-6-40 0-20-10-34-26-34Z'/><path class='d' d='M46 56c0 22 4 38 14 46 10-8 14-24 14-46 0-8-6-14-14-14S46 48 46 56Z'/><circle class='s' cx='50' cy='32' r='3.5'/><circle class='s' cx='70' cy='32' r='3.5'/><path class='s' d='M54 38h12l-6 10Z'/><path d='M30 62 16 88M90 62l14 26M44 112h14M62 112h14'/>",
 "dove": "<path class='f' d='M14 74c6-12 20-20 34-16 6-12 22-26 46-30-2 16-10 30-24 38 8 2 18 0 26-6-4 18-22 30-44 30-14 4-28 2-38-4-2-4-2-8 0-12Z'/><circle class='f' cx='30' cy='56' r='11'/><path class='s' d='M20 56 6 60l14 4Z'/><circle class='s' cx='28' cy='53' r='2.8'/><path class='d' d='M58 66q10-14 26-22M66 76q12-8 26-12'/>",
 "flamingo": "<path class='f' d='M44 60c8-8 28-8 38 4 4 8-2 18-12 20H48c-8-4-10-14-4-24Z'/><path d='M46 62C26 56 28 28 44 22c8-3 16 4 14 12'/><path class='s' d='M56 28l12 6-12 4Z'/><circle class='s' cx='47' cy='28' r='2.5'/><path d='M62 84v26M72 84v20l8 6M56 110h12'/><path class='d' d='M78 70q8 4 16 0'/>",
 "stork": "<path class='f' d='M30 58c10-10 40-10 54 4 6 8 2 20-10 24H40c-10-4-14-16-10-28Z'/><path d='M36 58 30 30'/><circle class='f' cx='30' cy='24' r='8'/><path class='s' d='M24 22 2 26l22 4Z'/><circle class='s' cx='30' cy='22' r='2.5'/><path d='M52 86v24M66 86v18M48 110h10M62 104h10'/><path class='d' d='M84 66l22 10-8 4'/>",
 "crow": "<circle class='f' cx='34' cy='46' r='13'/><path class='s' d='M22 44 4 50l18 4Z'/><circle class='s' cx='31' cy='43' r='3'/><path class='f' d='M34 56c14-8 36-6 48 8l22 10-24 4c-8 14-24 20-40 14-8-6-10-20-6-36Z'/><path class='d' d='M60 72q14 4 26 0'/><path d='M54 94v10M68 92v12'/><path d='M12 108h96'/>",
 "hoopoe": "<path class='f' d='M30 36 22 14 32 24 36 8 42 24 50 12 50 36Z'/><circle class='f' cx='38' cy='46' r='13'/><path d='M26 46C14 48 8 54 4 62'/><circle class='s' cx='36' cy='43' r='3'/><path class='f' d='M40 56c14-6 34-4 44 10l20 8-22 6c-6 14-22 22-38 16-10-6-10-24-4-40Z'/><path class='d' d='M56 68h26M54 78h26M52 88h24'/><path d='M52 98v10M66 98v10'/>",
 "nightingale": "<circle class='f' cx='40' cy='46' r='13'/><path class='s' d='M28 43 10 38l18 8ZM28 49l-18 6 18 0Z'/><circle class='s' cx='40' cy='42' r='3'/><path class='f' d='M38 56c14-8 34-6 44 8l18 8-20 4c-6 14-20 20-34 14-8-6-10-18-8-34Z'/><path d='M52 96v10M66 96v10'/><circle class='s' cx='82' cy='30' r='4.5'/><path d='M86 30V12l12 4'/><circle class='s' cx='100' cy='46' r='3.5'/><path d='M103 46V32l9 3'/>",
 "phoenix": "<path d='M34 28c-4-8 0-14 4-20 2 8 8 10 6 20'/><circle class='f' cx='40' cy='38' r='11'/><path class='s' d='M30 36 16 40l14 4Z'/><circle class='s' cx='38' cy='35' r='2.6'/><path class='f' d='M44 46c16-4 32 4 38 20 4 12-2 26-14 32-12-4-22-14-26-28-2-8-2-18 2-24Z'/><path class='f' d='M60 54C66 38 84 24 108 24 98 40 94 56 78 68Z'/><path class='d' d='M74 48l18-12M78 58l18-10'/><path class='f' d='M66 96C56 106 38 114 16 110 30 102 48 98 64 92Z'/><path class='f' d='M72 98C72 110 62 118 46 118 54 110 62 106 68 96Z'/>",
 "seagull": "<path class='f' d='M4 50C20 34 42 36 56 54L64 54C78 36 100 34 116 50 100 52 90 62 80 74L60 70 40 74C30 62 20 52 4 50Z'/><path class='f' d='M54 62h12l4 32-10 14-10-14Z'/><circle class='f' cx='60' cy='56' r='8'/><path class='s' d='M54 56 44 60l10 2Z'/><circle class='s' cx='58' cy='54' r='2'/>",
 "fish": "<path class='f' d='M8 60C22 38 50 30 74 40c8 4 14 10 18 20-4 10-10 16-18 20-24 10-52 2-66-20Z'/><path class='f' d='M90 60l22-18v36Z'/><path class='d' d='M56 42 62 28 76 42M44 48q-6 12 0 24'/><circle class='s' cx='26' cy='57' r='4'/><path class='d' d='M58 56q6 4 0 8M70 56q6 4 0 8'/>",
 "dolphin": "<path class='f' d='M6 86 22 78C26 52 50 32 78 36c14 2 22 12 24 24 6-8 14-12 20-10-2 14-12 24-26 26-8 20-34 30-62 20Z'/><path class='f' d='M50 38 56 18 74 38Z'/><circle class='s' cx='34' cy='72' r='3.5'/><path class='d' d='M48 86l-8 14 18-6'/><path class='d' d='M10 86q8 6 16 4'/>",
 "whale": "<path class='f' d='M6 76c0-22 22-34 48-34 28 0 46 14 46 34 0 16-18 26-44 26-30 0-50-8-50-26Z'/><path class='f' d='M96 70c10-6 16-16 12-26 8 0 12 8 10 16-2 8-8 14-16 18Z'/><circle class='s' cx='28' cy='66' r='3.8'/><path class='d' d='M8 80q22 10 46 6'/><path d='M44 38c-4-8-12-10-14-20M44 38c4-8 12-10 14-20'/><path class='d' d='M56 90q-6 8-16 8'/>",
 "shark": "<path class='f' d='M6 76C24 56 50 48 76 56c14 4 24 14 28 24l10-16v36l-10-16c-8 10-20 16-32 16-28 4-52-4-66-24Z'/><path class='f' d='M50 56 62 22 84 58Z'/><circle class='s' cx='26' cy='70' r='3.5'/><path class='d' d='M10 80l6 6 6-6 6 6 6-6 6 6'/><path class='d' d='M40 66q-4 8 0 14'/>",
 "octopus": "<path class='f' d='M26 52c0-24 14-38 34-38s34 14 34 38c0 8-4 14-8 18H34c-4-4-8-10-8-18Z'/><path d='M36 70c-4 14-14 20-24 16M48 72c-2 14-8 26-16 32M60 72v34M72 72c2 14 8 26 16 32M84 70c4 14 14 20 24 16'/><circle class='s' cx='46' cy='48' r='5'/><circle class='s' cx='74' cy='48' r='5'/><path class='d' d='M50 62q10 6 20 0'/>",
 "crab": "<path class='f' d='M30 66c0-14 14-22 30-22s30 8 30 22-14 22-30 22-30-8-30-22Z'/><path d='M32 58 20 44M88 58l12-14'/><path class='f' d='M20 44c-10 0-16-10-12-22 8 4 12 8 14 14 4-6 10-6 16-4-2 8-8 14-18 12Z'/><path class='f' d='M100 44c10 0 16-10 12-22-8 4-12 8-14 14-4-6-10-6-16-4 2 8 8 14 18 12Z'/><path d='M34 74 14 86M38 80 24 98M86 74l20 12M82 80l14 18'/><path d='M48 46v-10M72 46v-10'/><circle class='s' cx='48' cy='32' r='4.5'/><circle class='s' cx='72' cy='32' r='4.5'/><path class='d' d='M50 70q10 6 20 0'/>",
 "starfish": "<path class='f' d='M60 8 73 44 112 46 82 70 92 108 60 87 28 108 38 70 8 46 47 44Z'/><circle class='d' cx='60' cy='58' r='4'/><path class='d' d='M60 30v14M32 56l12 4M88 56l-12 4M44 88l10-10M76 88 66 78'/>",
 "jellyfish": "<path class='f' d='M20 58c0-26 18-44 40-44s40 18 40 44Z'/><path d='M30 58c-4 14 4 22 0 36M46 58c-4 14 4 26 0 44M62 58c-4 14 4 26 0 44M78 58c-4 14 4 26 0 44M92 58c-4 14 4 22 0 36'/><circle class='s' cx='46' cy='38' r='4'/><circle class='s' cx='74' cy='38' r='4'/><path class='d' d='M50 48q10 6 20 0'/>",
 "snake": "<rect class='f' x='14' y='84' width='92' height='24' rx='12'/><rect class='f' x='24' y='62' width='72' height='24' rx='12'/><rect class='f' x='34' y='42' width='52' height='22' rx='11'/><path class='f' d='M42 44C36 36 38 20 50 14c10-5 22 0 24 12 1 8-4 14-10 18Z'/><circle class='s' cx='52' cy='26' r='3.2'/><circle class='s' cx='64' cy='26' r='3.2'/><path d='M58 38v8M58 46l-5 5M58 46l5 5'/><path class='d' d='M30 96h14M64 96h14M42 74h14M68 74h10'/>",
 "frog": "<path class='f' d='M20 64c0-18 16-30 40-30s40 12 40 30c0 20-16 36-40 36S20 84 20 64Z'/><circle class='f' cx='38' cy='36' r='13'/><circle class='f' cx='82' cy='36' r='13'/><circle class='s' cx='38' cy='36' r='5'/><circle class='s' cx='82' cy='36' r='5'/><circle class='s' cx='54' cy='58' r='2.3'/><circle class='s' cx='66' cy='58' r='2.3'/><path d='M30 72q30 24 60 0'/><path d='M18 86 8 104l20-4M102 86l10 18-20-4'/>",
 "lizard": "<path class='f' d='M60 6c8 0 12 8 12 16l-2 12c8 4 14 12 14 22l-2 10c-2 12-4 22-8 32-2 8-8 14-14 14s-12-6-14-14c-4-10-6-20-8-32l-2-10c0-10 6-18 14-22l-2-12c0-8 4-16 12-16Z'/><path d='M36 50 16 42 12 56 34 62M84 50l20-8 4 14-22 6M38 86 18 94l6 12 18-10M82 86l20 8-6 12-18-10'/><circle class='s' cx='54' cy='20' r='3'/><circle class='s' cx='66' cy='20' r='3'/><path class='d' d='M60 36v56M52 48h16M52 62h16M54 76h12'/>",
 "crocodile": "<path class='f' d='M4 74c0-8 6-10 12-10h40c6-8 16-10 24-6 8-6 22-4 30 4 6 6 8 12 6 20-6-2-12 0-16 6-6-4-14-4-22 2-8 4-22 4-32-2H14C8 88 4 82 4 74Z'/><path class='d' d='M8 72l5 6 5-6 5 6 5-6 5 6 5-6M62 52l4-8 6 6 6-8 6 8 6-6 4 8'/><circle class='s' cx='62' cy='64' r='3'/><path d='M98 90l8 10M72 92l-2 10'/>",
 "butterfly": "<path class='f' d='M58 54C50 28 20 14 10 30c-6 12 6 28 24 30 8 0 16 0 24-6Z'/><path class='f' d='M62 54C70 28 100 14 110 30c6 12-6 28-24 30-8 0-16 0-24-6Z'/><path class='f' d='M58 62c-8 2-18 6-24 12-10 12-2 30 12 30 10 0 14-14 12-42Z'/><path class='f' d='M62 62c8 2 18 6 24 12 10 12 2 30-12 30-10 0-14-14-12-42Z'/><path d='M60 40v52M60 40 50 22M60 40l10-18'/><circle class='s' cx='30' cy='36' r='4'/><circle class='s' cx='90' cy='36' r='4'/>",
 "bee": "<path class='f' d='M46 46C36 26 22 24 22 36s14 14 24 10Z'/><path class='f' d='M74 46c10-20 24-22 24-10s-14 14-24 10Z'/><path class='f' d='M36 66c0-14 10-22 24-22s24 8 24 22-10 28-24 28-24-14-24-28Z'/><path class='d' d='M42 56h36M38 68h44M44 80h32'/><circle class='f' cx='60' cy='38' r='10'/><circle class='s' cx='56' cy='36' r='2.5'/><circle class='s' cx='64' cy='36' r='2.5'/><path d='M54 29 48 18M66 29l6-11M60 94v10'/>",
 "ant": "<circle class='f' cx='26' cy='58' r='11'/><ellipse class='f' cx='52' cy='62' rx='11' ry='9'/><ellipse class='f' cx='84' cy='64' rx='19' ry='15'/><circle class='s' cx='22' cy='55' r='2.5'/><path d='M20 48 10 34M28 47l4-14M48 70 40 94M54 71l2 24M60 68l14 26M46 55 38 38M58 56l8-18'/>",
 "spider": "<circle class='f' cx='60' cy='78' r='17'/><circle class='f' cx='60' cy='50' r='11'/><circle class='s' cx='55' cy='47' r='2.5'/><circle class='s' cx='65' cy='47' r='2.5'/><path d='M50 46 22 24 10 34M50 54 14 52 6 68M52 66 20 80 12 98M54 78 36 106M70 46l28-22 12 10M70 54l36-2 8 16M68 66l32 14 8 18M66 78l18 28'/><path class='d' d='M52 74q8 6 16 0M54 84q6 4 12 0'/>",
 "ladybug": "<path class='f' d='M40 28c0-10 10-18 20-18s20 8 20 18Z'/><circle class='f' cx='60' cy='68' r='38'/><path d='M60 30v76M48 12 42 2M72 12l6-10'/><circle class='s' cx='40' cy='58' r='5'/><circle class='s' cx='80' cy='58' r='5'/><circle class='s' cx='42' cy='84' r='5'/><circle class='s' cx='78' cy='84' r='5'/>",
 "snail": "<circle class='f' cx='70' cy='54' r='32'/><path class='d' d='M70 54m-3 0a3 3 0 1 1 6 0a9 9 0 1 1-18 0a16 16 0 1 1 32 0a23 23 0 1 1-46 0'/><path class='f' d='M10 100c0-10 10-14 24-14h66c0 10-12 16-32 16H22c-6 0-12-2-12-2Z'/><path d='M16 88 10 66M26 86 26 64'/><circle class='s' cx='10' cy='64' r='4'/><circle class='s' cx='26' cy='62' r='4'/>",
 "scorpion": "<path class='f' d='M44 80c0-12 8-20 16-20s16 8 16 20-8 24-16 24-16-12-16-24Z'/><path d='M60 60c0-30 24-40 36-30 8 8 2 22-10 22'/><path class='s' d='M86 52 92 66 98 50Z'/><path class='f' d='M42 70C30 66 22 56 24 44 36 46 42 54 46 62Z'/><path class='f' d='M78 70c12-4 20-14 18-26-12 2-18 10-22 18Z'/><path d='M44 84 24 92M46 94 30 106M76 84l20 8M74 94l16 12'/><path class='d' d='M52 76h16M52 88h16'/>",
 "fly": "<path class='f' d='M50 56 16 34 10 62 42 76Z'/><path class='f' d='M70 56l34-22 6 28-32 14Z'/><ellipse class='f' cx='60' cy='72' rx='13' ry='22'/><circle class='f' cx='60' cy='40' r='11'/><circle class='s' cx='53' cy='38' r='5'/><circle class='s' cx='67' cy='38' r='5'/><path d='M49 70 30 84M49 80 36 100M71 70l19 14M71 80l13 20'/><path class='d' d='M54 66h12M54 76h12'/>",
 "grasshopper": "<path class='f' d='M22 66c6-12 22-14 34-8 12 6 24 8 38 4l14-8-6 16c-12 10-26 12-40 6-10 6-26 4-40-10Z'/><circle class='f' cx='20' cy='60' r='9'/><circle class='s' cx='17' cy='58' r='2.5'/><path d='M14 52 6 40M22 52l4-12'/><path d='M60 64 80 36 104 90'/><path d='M104 90l8 4M36 76 30 96M48 80l-2 18'/>",
 "dragonfly": "<path d='M60 14v96'/><path class='f' d='M60 36C42 20 20 22 10 32c12 10 34 12 50 6Z'/><path class='f' d='M60 36c18-16 40-14 50-4-12 10-34 12-50 6Z'/><path class='f' d='M60 48C44 40 26 48 20 60c14 4 30 0 40-4Z'/><path class='f' d='M60 48c16-8 34 0 40 12-14 4-30 0-40-4Z'/><circle class='f' cx='60' cy='20' r='8'/><circle class='s' cx='56' cy='18' r='2.5'/><circle class='s' cx='64' cy='18' r='2.5'/>",
 "caterpillar": "<circle class='f' cx='20' cy='82' r='10'/><circle class='f' cx='38' cy='72' r='11'/><circle class='f' cx='58' cy='66' r='12'/><circle class='f' cx='80' cy='66' r='12'/><circle class='f' cx='100' cy='74' r='13'/><circle class='s' cx='104' cy='70' r='2.8'/><path d='M104 62 108 50M96 62l-2-12'/><path class='d' d='M20 92v8M38 83v10M58 78v14M80 78v14'/>",
 "ostrich": "<path class='f' d='M96 62 112 48 114 74 102 84Z'/><path class='f' d='M28 62C24 46 26 30 30 22h12c2 12 2 28 2 40Z'/><circle class='f' cx='34' cy='15' r='9'/><path class='s' d='M26 14 10 16l16 6Z'/><circle class='s' cx='36' cy='12' r='2.5'/><path class='f' d='M26 74c0-14 16-22 36-22s40 8 40 22-16 24-40 24-36-10-36-24Z'/><path class='d' d='M54 70q14 8 30 0'/><path d='M54 96v14M74 96v14M48 110h12M68 110h12'/>",
 "kangaroo": "<path d='M42 20 34 2M50 18 58 4'/><circle class='f' cx='46' cy='30' r='13'/><circle class='s' cx='33' cy='34' r='3.2'/><circle class='s' cx='44' cy='27' r='2.6'/><path class='f' d='M44 42c-8 18-10 38 4 50h28c10-14 8-36-6-48Z'/><path class='f' d='M76 92C92 98 108 106 114 116 96 116 80 108 68 98Z'/><path class='d' d='M50 58l-12 8M58 58l-6 10M52 74q10 8 20 0'/><path d='M54 92v14l-12 6'/>",
 "seal": "<path class='f' d='M6 84c0-18 18-32 44-32 16 0 28 6 36 14l24-6-10 18 10 18-26-2c-8 10-22 16-38 16-24 0-40-10-40-26Z'/><circle class='s' cx='26' cy='72' r='3.8'/><circle class='s' cx='10' cy='80' r='3.5'/><path class='d' d='M4 90l-4 2M16 86l-8 6M22 82l-6 10'/><path class='d' d='M56 90q8 6 18 2'/>",
 "raccoon": "<circle class='f' cx='26' cy='30' r='13'/><circle class='f' cx='94' cy='30' r='13'/><path class='f' d='M60 20c28 0 46 16 46 42 0 26-18 46-46 46S14 88 14 62 32 20 60 20Z'/><path class='d' d='M16 56c14-10 30-10 44-2 14-8 30-8 44 2l-4 16c-12 4-24 0-40-10-16 10-28 14-40 10Z'/><circle class='s' cx='42' cy='60' r='4.5'/><circle class='s' cx='78' cy='60' r='4.5'/><path class='d' d='M60 26v12'/><circle class='s' cx='60' cy='84' r='5'/><path d='M60 89v5M60 94q-6 5-10 2M60 94q6 5 10 2'/>",
 "dragon": "<path class='f' d='M38 32 24 6 48 24ZM82 32 96 6 72 24Z'/><path class='f' d='M60 20c22 0 36 14 38 32l10 22-24 6-4 22H40l-4-22-24-6 10-22c2-18 16-32 38-32Z'/><path class='d' d='M36 44l16 6M84 44l-16 6'/><circle class='s' cx='46' cy='54' r='4'/><circle class='s' cx='74' cy='54' r='4'/><circle class='s' cx='53' cy='80' r='3'/><circle class='s' cx='67' cy='80' r='3'/><path class='d' d='M46 98l4 10 4-10M66 98l4 10 4-10'/><path class='d' d='M26 84c-8 4-14 2-18-4M94 84c8 4 14 2 18-4'/>"
}

# icon -> Persian keywords (phrases contain spaces)
KEYWORDS = {
 "brain": [
  "ذهن",
  "مغز",
  "هوش",
  "تمرکز",
  "روانشناسی",
  "ذهنیت",
  "تفکر",
  "شناخت",
  "روان",
  "روانی",
  "پدیده",
  "سندروم"
 ],
 "thought": [
  "فکر کردن",
  "تصور کن",
  "فکر",
  "تفکر",
  "خیال",
  "تصور",
  "ذهنیت",
  "اندیشه"
 ],
 "wallet": [
  "کیف پول",
  "کیفپول",
  "هزینه",
  "ها",
  "خرج",
  "کردن",
  "بودجه",
  "حقوق",
  "مخارج"
 ],
 "coins": [
  "سکه",
  "سرمایه",
  "ثروت",
  "پول",
  "مالی",
  "اقتصاد",
  "دارایی",
  "ثروتمند"
 ],
 "piggy": [
  "کنار می گذارد",
  "کنار بگذار",
  "ذخیره پول",
  "صرفه جویی",
  "پس انداز",
  "پسانداز",
  "کنار",
  "میگذارد",
  "اندوخته"
 ],
 "banknote": [
  "پول نقد",
  "برگ پول",
  "ورق پول",
  "اسکناس",
  "نقدی",
  "درآمد",
  "دستمزد"
 ],
 "bank": [
  "بانک",
  "وام",
  "بدهی",
  "قسط",
  "اعتبار",
  "بانکی"
 ],
 "card": [
  "کارت",
  "اعتباری",
  "پرداخت",
  "کارتی"
 ],
 "chart_bar": [
  "آمار",
  "نمودار",
  "داده",
  "گزارش",
  "تحلیل",
  "بازده"
 ],
 "growth": [
  "افزایش درآمد",
  "دو برابر",
  "رشد",
  "پیشرفت",
  "افزایش",
  "توسعه",
  "بهبود",
  "صعود",
  "ترقی",
  "برابر"
 ],
 "chart_down": [
  "کاهش",
  "افت",
  "ضرر",
  "سقوط",
  "ریزش",
  "نزول",
  "زیان",
  "ورشکستگی"
 ],
 "pie": [
  "تنوع",
  "سهم",
  "تقسیم",
  "سبد",
  "پرتفو",
  "پرتفوی",
  "توزیع"
 ],
 "calculator": [
  "حساب و کتاب",
  "محاسبه",
  "حساب",
  "حسابداری",
  "ارقام",
  "محاسبات",
  "ریاضی"
 ],
 "percent": [
  "درصد",
  "تخفیف",
  "نرخ",
  "بهره",
  "سود",
  "کارمزد"
 ],
 "price_tag": [
  "قیمت",
  "برچسب",
  "ارزان",
  "گران"
 ],
 "cart": [
  "مصرف گرایی",
  "سبد خرید",
  "خرید",
  "مصرف",
  "مشتری",
  "سفارش"
 ],
 "shop": [
  "کسب و کار",
  "مغازه",
  "فروشگاه",
  "کسبوکار",
  "تجارت",
  "کارآفرینی",
  "استارتاپ",
  "بیزینس",
  "فروش"
 ],
 "diamond": [
  "الماس",
  "گرانبها",
  "لوکس",
  "جواهر",
  "ممتاز",
  "برند",
  "کیفیت",
  "کمالگرایی",
  "بینقص",
  "بی نقص",
  "کمال"
 ],
 "gold_bar": [
  "سرمایه گذاری",
  "طلا",
  "شمش",
  "طلایی",
  "سرمایهگذاری"
 ],
 "hourglass": [
  "زمان",
  "مهلت",
  "وقت",
  "فرصت",
  "دیر",
  "تاخیر",
  "صبر",
  "منتظر",
  "انتظار",
  "عمر"
 ],
 "time": [
  "ساعت",
  "دقیقه",
  "ثانیه",
  "زمانبندی"
 ],
 "alarm": [
  "زود بیدار",
  "زنگ ساعت",
  "بیدار",
  "صبح",
  "یادآور"
 ],
 "stopwatch": [
  "زمان سنجی",
  "سرعت",
  "مسابقه",
  "رکورد",
  "سریع",
  "تایمر"
 ],
 "infinity": [
  "بی نهایت",
  "استمرار",
  "همیشه",
  "بینهایت",
  "ابدی",
  "پایدار",
  "پیوسته",
  "تداوم",
  "همیشگی",
  "دائم"
 ],
 "repeat": [
  "هر روز",
  "تکرار",
  "عادت",
  "روتین",
  "روزانه",
  "چرخه",
  "مداوم",
  "دوباره",
  "ادامه",
  "پشتکار"
 ],
 "calendar": [
  "برنامه ریزی",
  "ماه بعد",
  "ماه",
  "ماهانه",
  "تقویم",
  "برنامهریزی",
  "هفته",
  "هفتگی",
  "سال",
  "سالانه",
  "تاریخ"
 ],
 "calendar_check": [
  "برنامه روزانه",
  "چالش",
  "چک",
  "تیک",
  "روزشمار",
  "تکمیل"
 ],
 "sunrise": [
  "شروع روز",
  "صبح",
  "طلوع",
  "صبحگاهی",
  "سحر",
  "آغاز",
  "فردا"
 ],
 "sun": [
  "خورشید",
  "آفتاب",
  "روشنایی",
  "روز",
  "آفتابی",
  "گرما",
  "نور"
 ],
 "moon": [
  "ماه کامل",
  "نیمه شب",
  "مهتاب",
  "هلال",
  "شب",
  "شبانه"
 ],
 "sleep": [
  "استراحت شبانه",
  "اتاق خواب",
  "بی خوابی",
  "خواب",
  "خوابیدن",
  "بیخوابی",
  "چرت",
  "تخت"
 ],
 "sleep_symbol": [
  "خواب آلودگی",
  "خواب آلود",
  "نماد خواب",
  "zzz"
 ],
 "target": [
  "هدف",
  "هدفگذاری",
  "گذاری",
  "نتیجه",
  "اولویت",
  "مقصد",
  "هدفمند",
  "موفقیت"
 ],
 "flag": [
  "نقطه شروع",
  "خط پایان",
  "ماموریت",
  "پرچم",
  "پیشرو",
  "مأموریت"
 ],
 "mountain": [
  "قله",
  "صعود",
  "سخت",
  "دشوار",
  "کوه",
  "کوهنوردی",
  "بلندپروازی",
  "مانع",
  "موانع",
  "چالش",
  "پشتکار"
 ],
 "stairs": [
  "قدم به قدم",
  "گام به گام",
  "به تدریج",
  "گام",
  "قدم",
  "پله",
  "مرحله",
  "مراحل",
  "تدریجی"
 ],
 "ladder": [
  "مسیر شغلی",
  "نردبان",
  "شغلی",
  "ارتقا"
 ],
 "trophy": [
  "پیروزی",
  "جایزه",
  "قهرمان",
  "دستاورد",
  "برنده",
  "قهرمانی",
  "جام",
  "فتح",
  "موفقیت",
  "به دست آوردی",
  "به دست آورده"
 ],
 "medal": [
  "مدال",
  "رتبه",
  "افتخار",
  "برتر",
  "نخست",
  "عالی",
  "ماهر",
  "توانایی",
  "استعداد",
  "شایستگی",
  "لیاقت"
 ],
 "podium": [
  "رقابت",
  "جایگاه",
  "رده",
  "رقیب",
  "پیشتاز"
 ],
 "crown": [
  "رهبری",
  "رهبر",
  "مدیر",
  "مدیریت",
  "نفوذ",
  "اثرگذاری",
  "پادشاه",
  "برتری",
  "شاه"
 ],
 "rocket": [
  "اندازی",
  "راهاندازی",
  "جهش",
  "اوج",
  "پرتاب",
  "انقلاب",
  "شتاب"
 ],
 "bulb": [
  "راه حل",
  "ایده",
  "خلاقیت",
  "الهام",
  "راهکار",
  "نوآوری",
  "بینش",
  "کشف",
  "ابتکار"
 ],
 "book": [
  "کتاب",
  "مطالعه",
  "آموزش",
  "دانش",
  "درس",
  "یادگیری",
  "دوره",
  "کلاس",
  "آموزشی"
 ],
 "grad_cap": [
  "دانشگاه",
  "تحصیل",
  "مدرک",
  "دانشجو",
  "علم",
  "تخصص",
  "مهارت",
  "تحصیلات"
 ],
 "pencil": [
  "نوشتن",
  "بنویس",
  "یادداشت",
  "نوشته",
  "قلم",
  "ثبت",
  "مداد",
  "نویسنده",
  "متن"
 ],
 "checklist": [
  "نقشه راه",
  "چک لیست",
  "برنامه",
  "لیست",
  "کارها",
  "وظیفه",
  "وظایف",
  "فهرست"
 ],
 "magnifier": [
  "جستجو",
  "بررسی",
  "دقت",
  "جزئیات",
  "تحقیق",
  "نکته",
  "انتقاد",
  "نقد",
  "بازخورد",
  "ایراد"
 ],
 "fire": [
  "انگیزه",
  "شور",
  "اشتیاق",
  "آتش",
  "داغ",
  "هیجان",
  "تلاش",
  "پرانرژی"
 ],
 "sprout": [
  "رشد شخصی",
  "بذر",
  "جوانه",
  "کاشتن",
  "پرورش",
  "بالندگی",
  "نهال"
 ],
 "tree": [
  "دراز مدت",
  "درخت",
  "ریشه",
  "پایه",
  "ثمر",
  "میوه",
  "بلندمدت"
 ],
 "drop": [
  "قطره قطره",
  "قطره",
  "آب",
  "جریان",
  "نقدینگی",
  "جاری"
 ],
 "battery": [
  "شارژ",
  "خستگی",
  "باتری",
  "نیرو",
  "توان",
  "قدرت",
  "انرژی"
 ],
 "heartbeat": [
  "سلامت",
  "سلامتی",
  "قلب",
  "ورزش",
  "تندرستی",
  "تپش",
  "قلبی"
 ],
 "medical": [
  "پزشک",
  "درمان",
  "دارو",
  "بیمار",
  "بیماری",
  "بهداشت",
  "مراقبت"
 ],
 "runner": [
  "فعالیت بدنی",
  "دویدن",
  "دونده",
  "حرکت",
  "تمرین",
  "ماراتن"
 ],
 "dumbbell": [
  "تمرین قدرتی",
  "دمبل",
  "وزنه",
  "بدنسازی",
  "باشگاه",
  "عضله"
 ],
 "apple": [
  "غذای سالم",
  "تغذیه",
  "غذا",
  "میوه",
  "رژیم",
  "خوراک",
  "سیب"
 ],
 "coffee": [
  "قهوه",
  "چای",
  "صبحانه",
  "نوشیدنی",
  "کافه",
  "فنجان"
 ],
 "people": [
  "آدم ها",
  "تیم",
  "گروه",
  "جمع",
  "جمعیت",
  "افراد",
  "آدمها",
  "مردم",
  "همکاران",
  "جامعه",
  "دیگران"
 ],
 "person": [
  "نفر دوم",
  "نفر اول",
  "نفر",
  "فرد",
  "شخص",
  "خودت",
  "انسان",
  "کسی",
  "آدم"
 ],
 "woman": [
  "زن",
  "زنان",
  "زنانه",
  "خانم",
  "دختر",
  "دختران",
  "بانوان"
 ],
 "man": [
  "مرد",
  "مردان",
  "مردها",
  "مردانه",
  "آقا",
  "آقایان",
  "پسر",
  "پسران"
 ],
 "handshake": [
  "دست دادن",
  "مشارکت",
  "توافق",
  "همکاری",
  "معامله",
  "قرارداد",
  "شراکت",
  "پیمان",
  "اعتماد",
  "قول",
  "وعده",
  "پذیرش",
  "پذیرفتن"
 ],
 "heart": [
  "عشق",
  "علاقه",
  "محبت",
  "احساس",
  "عاطفه",
  "مهربانی",
  "قلب",
  "خانواده",
  "دوستی",
  "رابطه",
  "احترام",
  "مهر",
  "ترس",
  "نگرانی",
  "اضطراب",
  "عزت نفس",
  "خودشناسی",
  "خودپذیری"
 ],
 "smile": [
  "خنده",
  "شادی",
  "خوشحال",
  "شاد",
  "رضایت",
  "آرامش",
  "خوشبخت",
  "خوشحالی",
  "مثبت",
  "مثبتاندیشی"
 ],
 "sad": [
  "غم",
  "ناراحت",
  "غمگین",
  "افسردگی",
  "نا",
  "امید",
  "ناامیدی",
  "گریه",
  "ناراحتی",
  "ناکافی",
  "ناتوان",
  "ضعف",
  "بیارزش"
 ],
 "ear": [
  "شنیدن حرف",
  "گوش دادن",
  "گوش",
  "شنیدن",
  "شنونده"
 ],
 "eye": [
  "چشم",
  "دیدن",
  "مشاهده",
  "توجه",
  "آگاهی",
  "نگاه",
  "دید",
  "دیده"
 ],
 "mask": [
  "ظاهر و باطن",
  "چهره واقعی",
  "نیت پنهان",
  "پشت چهره",
  "لبخند",
  "ظاهرش",
  "فریب",
  "ریاکار",
  "دورویی",
  "نقاب",
  "تظاهر",
  "ماسک",
  "ایمپاستر",
  "ایمپوستر",
  "فریبکار",
  "شیاد",
  "جعلی",
  "ساختگی"
 ],
 "shield": [
  "امنیت",
  "محافظت",
  "حریم",
  "حفاظت",
  "دفاع",
  "ایمن",
  "اطمینان",
  "اعتبار",
  "اعتماد به نفس",
  "خودباوری",
  "خودباور"
 ],
 "lock": [
  "حریم خصوصی",
  "قفل",
  "محرمانه",
  "رمز",
  "پسورد",
  "رمزگذاری"
 ],
 "lock_open": [
  "استقلال مالی",
  "آزادی",
  "رها",
  "آزاد",
  "رهایی",
  "دسترسی",
  "باز",
  "کردن"
 ],
 "key": [
  "کلید موفقیت",
  "رمز موفقیت",
  "کلید",
  "راز",
  "راهگشا"
 ],
 "door": [
  "شروع جدید",
  "ورود",
  "خروج",
  "دروازه",
  "آستانه"
 ],
 "compass": [
  "مسیر درست",
  "جهت یابی",
  "انتخاب",
  "جهت",
  "قطب",
  "راهنما",
  "هدایت",
  "باور",
  "اعتقاد",
  "ایمان"
 ],
 "signpost": [
  "مسیر زندگی",
  "مسیر",
  "دوراهی",
  "تصمیم",
  "گزینه",
  "ها"
 ],
 "road": [
  "جاده",
  "بزرگراه",
  "اتوبان",
  "سفر"
 ],
 "map": [
  "نقشه",
  "برنامه",
  "مقصد",
  "مسیریابی"
 ],
 "location": [
  "مکان",
  "موقعیت",
  "آدرس",
  "لوکیشن",
  "جایگاه",
  "محل",
  "منطقه"
 ],
 "warning": [
  "هشدار",
  "خطر",
  "ریسک",
  "احتیاط",
  "مراقب",
  "مواظب",
  "خطرناک",
  "تله",
  "دام"
 ],
 "exclamation": [
  "فراموش نکن",
  "نکته مهم",
  "دقت کن",
  "مهم",
  "توجه",
  "حتما",
  "اساسی",
  "نکته"
 ],
 "question": [
  "چالش",
  "سوال",
  "سؤال",
  "چرا",
  "چطور",
  "چگونه",
  "پرسش",
  "مشکل",
  "شاید",
  "آیا",
  "ابهام"
 ],
 "check": [
  "انجام شد",
  "درست",
  "صحیح",
  "تایید",
  "موفق",
  "کامل",
  "قبول"
 ],
 "cross": [
  "غلط",
  "اشتباه",
  "نادرست",
  "ممنوع",
  "خطا",
  "شکست",
  "لغو",
  "اشتباهات"
 ],
 "gear": [
  "سیستم سازی",
  "گردش کار",
  "سیستم",
  "فرایند",
  "فرآیند",
  "اتوماسیون",
  "روال",
  "مکانیزم",
  "ساختار",
  "تنظیمات",
  "بهینه"
 ],
 "tools": [
  "جعبه ابزار",
  "ابزار",
  "آچار",
  "چکش",
  "تعمیر",
  "ساختن",
  "ساخت",
  "اصلاح"
 ],
 "puzzle": [
  "حل مسئله",
  "پیچیده",
  "ترکیب",
  "معما",
  "قطعه",
  "قطعات",
  "هماهنگی",
  "اجزا"
 ],
 "network": [
  "نتورک",
  "شبکه",
  "ارتباط",
  "اینترنت",
  "ارتباطات",
  "نتورکینگ",
  "اتصال",
  "دیجیتال",
  "آنلاین",
  "فناوری",
  "تکنولوژی"
 ],
 "link": [
  "لینک",
  "پیوند",
  "زنجیره",
  "وابسته",
  "وابستگی",
  "زنجیر",
  "سازی"
 ],
 "globe": [
  "جهان",
  "دنیا",
  "بین",
  "المللی",
  "جهانی",
  "کره",
  "زمین",
  "سراسر"
 ],
 "laptop": [
  "کار آنلاین",
  "نرم افزار",
  "وب سایت",
  "لپ تاپ",
  "کامپیوتر",
  "دورکاری",
  "وبسایت",
  "پروژه"
 ],
 "code": [
  "برنامه نویسی",
  "کد",
  "کدنویسی",
  "برنامهنویس",
  "الگوریتم",
  "اسکریپت",
  "api",
  "ربات",
  "تلگرام"
 ],
 "database": [
  "پایگاه داده",
  "داده ها",
  "دیتا",
  "اطلاعات",
  "دیتابیس",
  "آرشیو",
  "تاریخچه"
 ],
 "cloud": [
  "فضای ابری",
  "ابر",
  "ابری",
  "آپلود",
  "دانلود",
  "هاست",
  "سرور",
  "سرویس",
  "پلتفرم"
 ],
 "wifi": [
  "شبکه اجتماعی",
  "وای فای",
  "سیگنال",
  "آنتن",
  "وصل"
 ],
 "chip": [
  "تراشه",
  "پردازنده",
  "سخت",
  "افزار",
  "پردازش",
  "دستگاه",
  "ماشین"
 ],
 "robot": [
  "دستیار هوشمند",
  "هوش مصنوعی",
  "مدل زبانی",
  "چت بات",
  "ربات",
  "ai",
  "چتبات",
  "خودکار",
  "اتوماتیک",
  "هوشمند",
  "gpt"
 ],
 "fingerprint": [
  "منحصر به فرد",
  "اثر انگشت",
  "برند شخصی",
  "هویت",
  "اصالت",
  "امضا",
  "شخصیت"
 ],
 "blockchain": [
  "قرارداد هوشمند",
  "smart contract",
  "بلاکچین",
  "بلاک",
  "چین",
  "غیرمتمرکز",
  "دیفای",
  "زنجیره",
  "بلوک",
  "دی",
  "سی",
  "اسمارت",
  "کانترکت",
  "dapp"
 ],
 "bitcoin": [
  "ارز دیجیتال",
  "بیت کوین",
  "رمز ارز",
  "بیتکوین",
  "ارزدیجیتال",
  "کریپتو",
  "رمزارز",
  "اتریوم",
  "کوین",
  "توکن",
  "bitcoin",
  "btc",
  "eth"
 ],
 "candles": [
  "تحلیل تکنیکال",
  "بازار مالی",
  "معامله",
  "تریدر",
  "ترید",
  "بازار",
  "کندل",
  "بورس",
  "سهام",
  "فارکس",
  "نوسان"
 ],
 "cube": [
  "بسته بندی",
  "بسته",
  "محصول",
  "جعبه",
  "ارسال",
  "مکعب",
  "ماژول",
  "بلوک"
 ],
 "layers": [
  "چند لایه",
  "لایه",
  "ها",
  "سطح",
  "سطوح",
  "پشته"
 ],
 "funnel": [
  "کانال فروش",
  "قیف فروش",
  "فیلتر",
  "قیف",
  "جذب",
  "غربال",
  "حذف"
 ],
 "megaphone": [
  "اطلاع رسانی",
  "جذب مخاطب",
  "تبلیغ",
  "بازاریابی",
  "محتواسازی",
  "معرفی",
  "کمپین",
  "تبلیغات",
  "اعلام",
  "برندینگ"
 ],
 "speaker": [
  "صدای بلند",
  "بلندگو",
  "اسپیکر",
  "صدا"
 ],
 "microphone": [
  "صحبت کردن",
  "میکروفون",
  "سخنرانی",
  "پادکست",
  "مصاحبه",
  "سخنران",
  "بیان",
  "ارائه"
 ],
 "dialog": [
  "پرسش و پاسخ",
  "گفت وگو",
  "گفتگو",
  "مذاکره",
  "بحث",
  "مکالمه",
  "بازخورد",
  "نظر دیگران"
 ],
 "chat": [
  "پیام",
  "محتوا",
  "نظر",
  "کامنت",
  "دایرکت",
  "چت",
  "پیامک",
  "صحبت",
  "متن",
  "حرف",
  "کلام"
 ],
 "phone": [
  "تماس",
  "تلفن",
  "پیگیری",
  "فالوآپ",
  "پاسخگویی",
  "زنگ",
  "مشاوره"
 ],
 "mobile": [
  "شبکه های اجتماعی",
  "موبایل",
  "گوشی",
  "اپلیکیشن",
  "اپ",
  "تلگرام",
  "اینستاگرام",
  "نوتیفیکیشن"
 ],
 "envelope": [
  "ایمیل",
  "نامه",
  "پست",
  "خبرنامه",
  "نگاری",
  "صندوق"
 ],
 "send": [
  "ارسال",
  "بفرست",
  "انتقال",
  "منتشر",
  "انتشار",
  "ریل",
  "پست"
 ],
 "share": [
  "اشتراک گذاری",
  "به اشتراک",
  "اشتراک",
  "پخش"
 ],
 "bell": [
  "اعلان",
  "نوتیف",
  "یادآوری",
  "اطلاع",
  "فالو"
 ],
 "thumbs_up": [
  "لایک",
  "پسند",
  "بهترین",
  "موافق",
  "خوب",
  "تشویق",
  "حمایت",
  "تعریف",
  "تحسین",
  "ستایش"
 ],
 "video": [
  "ویدیو",
  "فیلم",
  "ریلز",
  "ریل",
  "ضبط",
  "فیلمبرداری",
  "کلیپ",
  "یوتیوب"
 ],
 "camera": [
  "عکس",
  "تصویر",
  "دوربین",
  "عکاسی",
  "قاب",
  "لحظه",
  "خاطره",
  "سلفی",
  "کادر"
 ],
 "palette": [
  "رنگ",
  "طراحی",
  "هنر",
  "نقاشی",
  "زیبایی",
  "استایل",
  "سبک",
  "طراح",
  "گرافیک"
 ],
 "music": [
  "موسیقی",
  "آهنگ",
  "ریتم",
  "نوا",
  "نغمه",
  "ساز",
  "ملودی",
  "آواز"
 ],
 "headphones": [
  "کتاب صوتی",
  "هدفون",
  "صوتی"
 ],
 "gift": [
  "هدیه",
  "کادو",
  "بخشش",
  "سورپرایز",
  "پاداش",
  "بونوس",
  "رایگان",
  "بخشیدن"
 ],
 "waves": [
  "فراز و نشیب",
  "روند بازار",
  "موج",
  "پرنوسان",
  "دریا",
  "روند"
 ],
 "umbrella": [
  "امنیت مالی",
  "بیمه",
  "پشتوانه",
  "محافظ",
  "پناهگاه",
  "پوشش",
  "سپر",
  "سایه"
 ],
 "anchor": [
  "ثبات",
  "محکم",
  "استوار",
  "پایبندی",
  "تعهد",
  "ماندگار",
  "لنگر"
 ],
 "bridge": [
  "پل",
  "عبور",
  "گذار",
  "گذر",
  "شکاف"
 ],
 "boat": [
  "کشتی",
  "قایق",
  "ماجراجویی",
  "ساحل",
  "ناخدا",
  "بادبان"
 ],
 "airplane": [
  "هواپیما",
  "پرواز",
  "فرودگاه",
  "بلیط",
  "مسافرت",
  "مهاجرت",
  "جهانگردی"
 ],
 "car": [
  "ماشین",
  "خودرو",
  "رانندگی",
  "اتومبیل",
  "سواری"
 ],
 "train": [
  "قطار",
  "ریل",
  "ایستگاه",
  "ترن"
 ],
 "motorcycle": [
  "موتور",
  "موتورسیکلت",
  "سیکلت",
  "موتورسوار"
 ],
 "traffic_light": [
  "راهنمایی و رانندگی",
  "چراغ راهنمایی",
  "چراغ قرمز",
  "چراغ سبز",
  "ترافیک"
 ],
 "u_turn": [
  "دور زدن",
  "یوتیرن",
  "برگشت",
  "بازگشت",
  "تغییر",
  "مسیر",
  "برگرد",
  "پشیمانی",
  "دگرگونی"
 ],
 "stop_sign": [
  "علامت ایست",
  "ایست",
  "توقف",
  "متوقف",
  "قطع",
  "بس کن"
 ],
 "building": [
  "آسمان خراش",
  "ساختمان",
  "برج",
  "مجتمع",
  "شرکت",
  "سازمان",
  "اداره",
  "دفتر",
  "کارخانه",
  "املاک",
  "شهر"
 ],
 "home": [
  "سبک زندگی",
  "خانه",
  "منزل",
  "مسکن",
  "زندگی",
  "کاشانه",
  "اجاره"
 ],
 "cigarette": [
  "سیگار",
  "سیگاری",
  "دود",
  "فندک",
  "تنباکو",
  "اعتیاد",
  "قلیان",
  "دخانیات"
 ],
 "scales": [
  "قانون",
  "تعادل",
  "عدالت",
  "منصفانه",
  "توازن",
  "داوری",
  "بالانس",
  "سنجش",
  "ترازو",
  "مقایسه"
 ],
 "lightning": [
  "برق",
  "ناگهانی",
  "جرقه",
  "ضربه",
  "شوک",
  "فوری"
 ],
 "spark": [
  "درخشان",
  "جادو",
  "معجزه",
  "زیبا"
 ],
 "star": [
  "ستاره",
  "درخشش",
  "ویژه",
  "برجسته",
  "خاص",
  "نمره",
  "امتیاز"
 ],
 "lion": [
  "شیر",
  "جنگل",
  "نر",
  "ماده",
  "شجاعت",
  "شجاع",
  "جرات",
  "شیر ژیان",
  "سلطان جنگل",
  "شیر نر",
  "شیرها"
 ],
 "fox": [
  "روباه",
  "ها",
  "صفت"
 ],
 "wolf": [
  "گرگ",
  "گرگها",
  "ها",
  "گرگینه",
  "شغال",
  "گرگ ها"
 ],
 "sheep": [
  "گوسفند",
  "گوسفندها",
  "میش",
  "بره",
  "قوچ",
  "بره ها",
  "گله"
 ],
 "cow": [
  "گاو",
  "گاوها",
  "گوساله",
  "گاومیش",
  "گاو نر",
  "ورزا"
 ],
 "bird": [
  "پرنده",
  "پرندگان",
  "بال",
  "پرواز",
  "آزادی",
  "استقلال"
 ],
 "turtle": [
  "آهسته و پیوسته",
  "آرام آرام",
  "لاک پشت",
  "آهسته",
  "صبوری",
  "لاکپشت",
  "لاک‌پشت‌ها",
  "سنگ پشت"
 ],
 "flask": [
  "آزمایش",
  "آزمون",
  "علمی",
  "تست",
  "آزمایشگاه",
  "نمونه",
  "امتحان"
 ],
 "atom": [
  "فیزیک",
  "اتم",
  "کوانتوم",
  "بنیان",
  "اساس",
  "بنیادی",
  "هسته"
 ],
 "safe": [
  "امنیت سرمایه",
  "گاوصندوق",
  "نگهداری",
  "خزانه",
  "صندوق"
 ],
 "receipt": [
  "فاکتور",
  "رسید",
  "صورتحساب",
  "قبض",
  "پرداخت",
  "حسابرسی",
  "مخارج"
 ],
 "document": [
  "سند",
  "مدرک",
  "پرونده",
  "مقاله",
  "مدارک",
  "برگه",
  "شرایط",
  "توافقنامه",
  "قرارداد"
 ],
 "newspaper": [
  "خبر",
  "اخبار",
  "روزنامه",
  "رسانه",
  "تیتر",
  "اطلاعیه"
 ],
 "bookmark": [
  "نشانه گذاری",
  "ذخیره کن",
  "ذخیره",
  "نشان",
  "بوکمارک",
  "نگه",
  "دار",
  "سیو"
 ],
 "user_plus": [
  "همراه شو",
  "دنبال کن",
  "ثبت نام",
  "فالو کن",
  "عضو شو",
  "فالو",
  "پیوستن",
  "عضویت"
 ],
 "balloon": [
  "باد کردن",
  "تورم",
  "بادکنک",
  "متورم",
  "انبساط"
 ],
 "dollar": [
  "دلار",
  "ارز",
  "یورو",
  "نرخ"
 ],
 "gauge": [
  "سطح انرژی",
  "عملکرد",
  "میزان",
  "سنجش",
  "شاخص",
  "کارایی",
  "بازدهی"
 ],
 "cat": ["گربه", "گربه‌ها", "گربه‌ای", "بچه گربه", "گربه سیاه", "گربه وحشی", "میو"],
 "dog": ["سگ", "سگ‌ها", "توله", "توله سگ", "سگ نگهبان", "سگ ولگرد", "سگی"],
 "rabbit": ["خرگوش", "خرگوش‌ها", "خرگوشی"],
 "mouse": ["موش", "موش‌ها", "موشی", "موش صحرایی", "موش و گربه"],
 "horse": ["اسب", "اسب‌ها", "اسبی", "اسب سواری", "اسبسواری", "سوارکار", "اسب سوار"],
 "donkey": ["الاغ", "الاغ‌ها", "خر", "خرها"],
 "goat": ["بز", "بزها", "بزغاله", "بز کوهی"],
 "bear": ["خرس", "خرس‌ها", "خرس قطبی"],
 "panda": ["پاندا", "پاندا‌ها"],
 "monkey": ["میمون", "میمون‌ها", "بوزینه", "شامپانزه"],
 "elephant": ["فیل", "فیل‌ها", "فیلبان", "فیلی"],
 "giraffe": ["زرافه", "زرافه‌ها"],
 "camel": ["شتر", "شترها", "شتر سواری", "شترسواری", "کاروان"],
 "tiger": ["ببر", "ببرها", "ببر بنگال", "ببری"],
 "leopard": ["پلنگ", "پلنگ‌ها", "یوزپلنگ", "یوز", "چیتا", "پلنگ صورتی"],
 "deer": ["آهو", "آهوان", "آهوی", "گوزن", "گوزن‌ها", "آهو بره"],
 "pig": ["خوک", "خوک‌ها", "گراز", "گرازها"],
 "koala": ["کوآلا", "کوالا"],
 "squirrel": ["سنجاب", "سنجاب‌ها"],
 "hedgehog": ["جوجه تیغی", "جوجه‌تیغی", "خارپشت"],
 "bat": ["خفاش", "خفاش‌ها", "شب پره"],
 "rhino": ["کرگدن", "کرگدن‌ها"],
 "hippo": ["اسب آبی", "اسب‌آبی"],
 "gorilla": ["گوریل", "گوریل‌ها"],
 "unicorn": ["تک شاخ", "اسب تک شاخ", "یونیکورن"],
 "chicken": ["مرغ", "مرغ‌ها", "مرغان", "خروس", "خروس‌ها", "مرغ و خروس", "مرغ خانگی", "تخم مرغ", "مرغداری", "خروس خوان"],
 "chick": ["جوجه", "جوجه‌ها", "جوجه اردک"],
 "duck": ["اردک", "اردک‌ها", "غاز", "غازها"],
 "swan": ["قو", "قوها", "دریاچه قو"],
 "eagle": ["عقاب", "عقاب‌ها", "شاهین"],
 "owl": ["جغد", "جغدها", "بوف", "جغد دانا"],
 "parrot": ["طوطی", "طوطی‌ها", "مرغ سخنگو"],
 "peacock": ["طاووس", "طاووس‌ها", "طاوس"],
 "penguin": ["پنگوئن", "پنگوین", "پنگوئن‌ها"],
 "dove": ["کبوتر", "کبوترها", "کبوتران", "کبوتر صلح", "کبوتر سفید", "کبوتر پران"],
 "flamingo": ["فلامینگو", "فلامینگو‌ها"],
 "stork": ["لک لک", "لک‌لک", "لک‌لک‌ها"],
 "crow": ["کلاغ", "کلاغ‌ها", "زاغ", "کلاغ پر"],
 "hoopoe": ["هدهد", "هدهدها", "منطق الطیر", "هدهد سلیمان"],
 "nightingale": ["بلبل", "بلبل‌ها", "گل و بلبل", "بلبل زبان"],
 "phoenix": ["ققنوس", "سیمرغ", "عنقا", "ققنوس‌ها"],
 "seagull": ["مرغ دریایی", "مرغان دریایی", "مرغ ماهیخوار", "ماهیخوار"],
 "fish": ["ماهی", "ماهی‌ها", "ماهیان", "ماهیگیر", "ماهیگیری", "ماهی قرمز", "تور ماهیگیری"],
 "dolphin": ["دلفین", "دلفین‌ها"],
 "whale": ["نهنگ", "نهنگ‌ها", "نهنگ آبی"],
 "shark": ["کوسه", "کوسه‌ها", "کوسه ماهی"],
 "octopus": ["اختاپوس", "اختاپوس‌ها", "هشت پا", "هشتپا"],
 "crab": ["خرچنگ", "خرچنگ‌ها"],
 "starfish": ["ستاره دریایی", "ستاره های دریایی"],
 "jellyfish": ["عروس دریایی", "عروس های دریایی"],
 "snake": ["مار", "مارها", "ماران", "افعی", "مار کبری", "مار سمی"],
 "frog": ["قورباغه", "قورباغه‌ها", "وزغ"],
 "lizard": ["مارمولک", "مارمولک‌ها", "سوسمار", "آفتاب پرست", "آفتاب‌پرست"],
 "crocodile": ["تمساح", "تمساح‌ها", "کروکودیل"],
 "butterfly": ["پروانه", "پروانه‌ها", "پروانه‌ای", "شفیره"],
 "bee": ["زنبور", "زنبورها", "زنبور عسل", "کندو", "زنبوردار", "زنبورداری"],
 "ant": ["مورچه", "مورچه‌ها", "مورچگان", "لانه مورچه"],
 "spider": ["عنکبوت", "عنکبوت‌ها", "تار عنکبوت"],
 "ladybug": ["کفشدوزک", "کفش دوزک", "کفشدوزک‌ها"],
 "snail": ["حلزون", "حلزون‌ها"],
 "scorpion": ["عقرب", "عقرب‌ها", "نیش عقرب"],
 "fly": ["مگس", "مگس‌ها", "پشه", "پشه‌ها", "حشره", "حشرات"],
 "grasshopper": ["ملخ", "ملخ‌ها", "جیرجیرک", "جیرجیرک‌ها"],
 "dragonfly": ["سنجاقک", "سنجاقک‌ها"],
 "caterpillar": ["کرم ابریشم", "کرم‌ها", "کرم کتاب", "کرم ابریشمی"],
 "ostrich": ["شترمرغ", "شتر مرغ", "شترمرغ‌ها"],
 "kangaroo": ["کانگورو", "کانگوروها"],
 "seal": ["فوک", "فوک‌ها", "شیر دریایی", "سگ آبی"],
 "raccoon": ["راکون", "راکون‌ها"],
 "dragon": ["اژدها", "اژدهای", "اژدهایان"]
}

# icon -> semantic neighbours used when the best icon is already taken
RELATED = {
 "brain": [
  "thought",
  "bulb",
  "puzzle",
  "magnifier",
  "atom"
 ],
 "thought": [
  "brain",
  "bulb",
  "question",
  "cloud"
 ],
 "wallet": [
  "receipt",
  "card",
  "coins",
  "banknote"
 ],
 "coins": [
  "dollar",
  "gold_bar",
  "safe",
  "piggy",
  "bank"
 ],
 "piggy": [
  "safe",
  "coins",
  "wallet",
  "umbrella"
 ],
 "banknote": [
  "dollar",
  "coins",
  "wallet"
 ],
 "growth": [
  "chart_bar",
  "rocket",
  "stairs",
  "sprout",
  "mountain"
 ],
 "time": [
  "alarm",
  "stopwatch",
  "hourglass",
  "calendar"
 ],
 "hourglass": [
  "time",
  "stopwatch",
  "alarm",
  "calendar"
 ],
 "calendar": [
  "calendar_check",
  "sun",
  "moon",
  "time"
 ],
 "target": [
  "compass",
  "flag",
  "mountain",
  "medal"
 ],
 "person": [
  "man",
  "woman",
  "people",
  "thought"
 ],
 "people": [
  "person",
  "handshake",
  "dialog",
  "man",
  "woman"
 ],
 "heart": [
  "handshake",
  "smile",
  "gift",
  "people",
  "home"
 ],
 "home": [
  "building",
  "door",
  "heart",
  "coffee"
 ],
 "balloon": [
  "percent",
  "chart_bar",
  "warning",
  "cloud"
 ],
 "infinity": [
  "repeat",
  "anchor",
  "turtle",
  "link"
 ],
 "repeat": [
  "infinity",
  "calendar_check",
  "stairs",
  "gear"
 ],
 "bird": [
  "lock_open",
  "rocket",
  "airplane",
  "sunrise"
 ],
 "lock_open": [
  "bird",
  "door",
  "key",
  "sunrise"
 ],
 "crown": [
  "trophy",
  "medal",
  "podium",
  "diamond"
 ],
 "trophy": [
  "medal",
  "podium",
  "crown",
  "star"
 ],
 "bulb": [
  "spark",
  "thought",
  "key",
  "rocket"
 ],
 "book": [
  "grad_cap",
  "pencil",
  "newspaper",
  "bulb"
 ],
 "fire": [
  "lightning",
  "battery",
  "rocket",
  "runner"
 ],
 "robot": [
  "chip",
  "code",
  "cloud",
  "gear"
 ],
 "bitcoin": [
  "blockchain",
  "candles",
  "coins",
  "dollar"
 ],
 "candles": [
  "chart_bar",
  "waves",
  "gauge",
  "bitcoin"
 ],
 "road": [
  "signpost",
  "map",
  "car",
  "u_turn"
 ],
 "signpost": [
  "compass",
  "road",
  "map",
  "door"
 ],
 "question": [
  "magnifier",
  "thought",
  "exclamation",
  "puzzle"
 ],
 "warning": [
  "exclamation",
  "stop_sign",
  "cross",
  "umbrella"
 ],
 "gear": [
  "layers",
  "tools",
  "cube",
  "chip"
 ],
 "network": [
  "link",
  "globe",
  "wifi",
  "blockchain"
 ],
 "megaphone": [
  "speaker",
  "microphone",
  "bell",
  "send"
 ],
 "chat": [
  "dialog",
  "envelope",
  "send",
  "thumbs_up"
 ],
 "mask": [
  "eye",
  "fingerprint",
  "ear",
  "person"
 ],
 "ear": [
  "headphones",
  "microphone",
  "dialog"
 ],
 "eye": [
  "magnifier",
  "camera",
  "mask"
 ],
 "shield": [
  "lock",
  "umbrella",
  "safe",
  "anchor"
 ],
 "cat": ["dog", "tiger", "leopard", "mouse"],
 "dog": ["wolf", "cat", "fox", "horse"],
 "rabbit": ["mouse", "squirrel", "sheep", "chick"],
 "mouse": ["rabbit", "squirrel", "cat", "hedgehog"],
 "horse": ["donkey", "unicorn", "deer", "cow"],
 "donkey": ["horse", "goat", "cow", "sheep"],
 "goat": ["sheep", "deer", "cow", "donkey"],
 "bear": ["panda", "gorilla", "koala", "lion"],
 "panda": ["bear", "koala", "monkey"],
 "monkey": ["gorilla", "bear", "koala"],
 "elephant": ["rhino", "hippo", "giraffe", "camel"],
 "giraffe": ["deer", "camel", "elephant"],
 "camel": ["horse", "donkey", "elephant", "ostrich"],
 "tiger": ["lion", "leopard", "cat"],
 "leopard": ["tiger", "lion", "cat", "fox"],
 "deer": ["horse", "goat", "giraffe"],
 "pig": ["cow", "sheep", "hippo"],
 "koala": ["panda", "bear", "monkey"],
 "squirrel": ["mouse", "rabbit", "hedgehog"],
 "hedgehog": ["mouse", "squirrel", "turtle"],
 "bat": ["owl", "bird", "mouse"],
 "rhino": ["hippo", "elephant", "cow"],
 "hippo": ["rhino", "elephant", "pig"],
 "gorilla": ["monkey", "bear"],
 "unicorn": ["horse", "star", "spark"],
 "chicken": ["chick", "duck", "bird", "peacock"],
 "chick": ["chicken", "duck", "bird"],
 "duck": ["swan", "chicken", "chick", "fish"],
 "swan": ["duck", "dove", "flamingo"],
 "eagle": ["owl", "bird", "crow", "lion"],
 "owl": ["eagle", "bat", "crow", "bird"],
 "parrot": ["bird", "peacock", "nightingale"],
 "peacock": ["parrot", "flamingo", "chicken"],
 "penguin": ["bird", "seal", "whale"],
 "dove": ["bird", "swan", "nightingale", "seagull"],
 "flamingo": ["stork", "swan", "peacock"],
 "stork": ["flamingo", "swan", "bird"],
 "crow": ["owl", "eagle", "bird"],
 "hoopoe": ["bird", "nightingale", "parrot"],
 "nightingale": ["bird", "hoopoe", "music"],
 "phoenix": ["fire", "eagle", "bird", "spark"],
 "seagull": ["bird", "dove", "fish", "waves"],
 "fish": ["whale", "dolphin", "shark", "waves"],
 "dolphin": ["whale", "fish", "shark", "waves"],
 "whale": ["dolphin", "shark", "fish", "waves"],
 "shark": ["fish", "whale", "dolphin"],
 "octopus": ["crab", "jellyfish", "starfish", "fish"],
 "crab": ["octopus", "starfish", "scorpion"],
 "starfish": ["jellyfish", "crab", "star"],
 "jellyfish": ["octopus", "starfish", "fish"],
 "snake": ["lizard", "crocodile", "frog"],
 "frog": ["lizard", "turtle", "snake"],
 "lizard": ["snake", "crocodile", "frog", "turtle"],
 "crocodile": ["lizard", "snake", "turtle"],
 "butterfly": ["bee", "ladybug", "dragonfly", "spark"],
 "bee": ["butterfly", "ant", "ladybug"],
 "ant": ["bee", "spider", "ladybug"],
 "spider": ["scorpion", "ant", "fly"],
 "ladybug": ["butterfly", "bee", "ant"],
 "snail": ["turtle", "caterpillar"],
 "scorpion": ["spider", "crab", "snake"],
 "fly": ["bee", "dragonfly", "ant"],
 "grasshopper": ["ant", "fly", "frog"],
 "dragonfly": ["butterfly", "fly", "bee"],
 "caterpillar": ["butterfly", "snail", "ant"],
 "ostrich": ["bird", "chicken", "camel"],
 "kangaroo": ["koala", "rabbit", "mouse"],
 "seal": ["penguin", "dolphin", "whale"],
 "raccoon": ["fox", "bear", "cat"],
 "dragon": ["fire", "lion", "snake", "crocodile"],
 "lion": ["tiger", "leopard", "cat"],
 "wolf": ["dog", "fox"],
 "fox": ["wolf", "dog", "raccoon"],
 "sheep": ["goat", "cow"],
 "cow": ["sheep", "goat", "pig"],
 "turtle": ["snail", "frog"]
}


SUFFIXES = {"ها", "های", "هایی", "ی", "یی", "ش", "ت", "م", "مان", "تان", "شان", "ان", "ات", "ین",
            "ه", "هایش", "هایت", "هایم", "هایمان", "هایتان", "هایشان", "ای", "تر", "ترین", "را",
            "مان", "اش", "ام", "هات", "هام", "هاش", "هامون", "هاتون", "هاشون", "مون", "تون", "شون",
            "یم", "ید", "ست", "ئی"}


# neutral, positive icons for sentences that match no keyword
FILLER = ("spark", "compass", "stairs", "key", "bulb", "flag", "target", "anchor", "sprout", "star",
          "rocket", "medal", "shield", "mountain", "diamond", "crown", "lightning", "fire", "trophy", "infinity")


def _tokens(text):
    return re.findall(r"[\u0600-\u06FF\w]+", norm(text).lower())


def _score(text, terms_by_icon):
    toks = _tokens(text)
    joined = " " + " ".join(toks) + " "
    out = {}
    for kind, terms in terms_by_icon.items():
        s = 0.0
        for term in terms:
            if " " in term:
                if f" {term} " in joined:
                    s += 2.5
                continue
            bonus = 0.6 / _FREQ.get(term, 1)       # rarer (more specific) keywords weigh more
            for tk in toks:
                if tk == term:
                    s += 1.5 + bonus
                    break
                if len(term) > 3 and tk.startswith(term) and tk[len(term):] in SUFFIXES:
                    s += 1.2 + bonus
                    break
        if s:
            out[kind] = s
    return out


_NORM_KW = {k: [norm(t) for t in v] for k, v in KEYWORDS.items()}
_FREQ = {}
for _terms in _NORM_KW.values():
    for _t in set(_terms):
        _FREQ[_t] = _FREQ.get(_t, 0) + 1


def rank_icons(text, context=""):
    """Return [(kind, score)] best first, from sentence (x1) and its scene context (x0.3)."""
    scores = dict(_score(text, _NORM_KW))
    if context:
        for k, v in _score(context, _NORM_KW).items():
            scores[k] = scores.get(k, 0) + 0.3 * v
    for kind in list(scores):                       # an animal named in the text is the subject of the picture
        if kind in ANIMAL_KINDS:
            scores[kind] *= 1.5
    for kind, sc in list(scores.items()):          # semantic neighbours as fall-backs
        for i, alt in enumerate(RELATED.get(kind, ())):
            scores[alt] = max(scores.get(alt, 0), sc * (0.7 - 0.05 * i))
    return sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))


# animal icons only appear when the text is about animals (never as random filler)
ANIMAL_KINDS = frozenset(["ant", "bat", "bear", "bee", "bird", "butterfly", "camel", "cat", "caterpillar", "chick", "chicken", "cow", "crab", "crocodile", "crow", "deer", "dog", "dolphin", "donkey", "dove", "dragon", "dragonfly", "duck", "eagle", "elephant", "fish", "flamingo", "fly", "fox", "frog", "giraffe", "goat", "gorilla", "grasshopper", "hedgehog", "hippo", "hoopoe", "horse", "jellyfish", "kangaroo", "koala", "ladybug", "leopard", "lion", "lizard", "monkey", "mouse", "nightingale", "octopus", "ostrich", "owl", "panda", "parrot", "peacock", "penguin", "phoenix", "pig", "rabbit", "raccoon", "rhino", "scorpion", "seagull", "seal", "shark", "sheep", "snail", "snake", "spider", "squirrel", "starfish", "stork", "swan", "tiger", "turtle", "unicorn", "whale", "wolf"])


def icon_kind(text):
    ranked = rank_icons(text)
    if ranked:
        return ranked[0][0]
    plain = sorted(k for k in ICONS if k not in ANIMAL_KINDS)
    return plain[int(hashlib.sha256(norm(text).encode()).hexdigest()[:8], 16) % len(plain)]


def assign_unique_icon_kinds(items, reserved=(), recent=None):
    """One icon per item. Never repeats inside a video (until all icons are used);
    prefers icons not used in the last videos (`recent` = {kind: count})."""
    recent = recent or {}
    used, result = set(reserved), []
    for item in items:
        text, context = (item[0], item[1]) if isinstance(item, (tuple, list)) else (item, "")
        ranked = [(k, s - 0.45 * recent.get(k, 0)) for k, s in rank_icons(text, context)]
        ranked.sort(key=lambda kv: -kv[1])
        pick = next((k for k, _ in ranked if k not in used), None)
        if pick is None:                           # no meaning-based candidate left: stable filler
            if len(used) >= len(ICONS):
                used.clear()
            pool = ([k for k in FILLER if k in ICONS and k not in used]
                    or [k for k in sorted(ICONS) if k not in used and k not in ANIMAL_KINDS]
                    or [k for k in sorted(ICONS) if k not in used] or sorted(ICONS))
            pool.sort(key=lambda k: (recent.get(k, 0),
                                     hashlib.sha256((norm(text) + k).encode()).hexdigest()))
            pick = pool[0]
        result.append(pick)
        used.add(pick)
    return result




# ------------------------------------------------------------------ stage runtime (CSS + JS, deterministic seek)
STAGE_CSS = """
:root{--ink:#f5efe2;--gold:#d9b25a;--gold2:#f3d98b;--red:#d9482f;--bg:#0d0b08}
html,body{margin:0;width:__W__px;height:__H__px;overflow:hidden;background:var(--bg)}
body{font-family:__FONT__;__RENDER__color:var(--ink);position:relative;direction:rtl}
.bgglow{position:absolute;inset:0;background:radial-gradient(1000px 820px at 50% 58%,rgba(217,178,90,.085),rgba(0,0,0,0) 70%),
 radial-gradient(1500px 1500px at 50% 48%,rgba(0,0,0,0) 52%,rgba(0,0,0,.6) 100%)}
.grain{position:absolute;inset:0;opacity:.075;mix-blend-mode:screen;
 background-image:url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='240' height='240'><filter id='n'><feTurbulence type='fractalNoise' baseFrequency='.85' numOctaves='2' stitchTiles='stitch'/></filter><rect width='100%' height='100%' filter='url(%23n)'/></svg>")}
.el{position:absolute;left:0;top:0;width:0;height:0;visibility:hidden}
.c,.cb,.ct{position:absolute;left:0;display:flex;align-items:center;justify-content:center;white-space:nowrap}
.c{top:0;transform:translate(-50%,-50%)}.cb{top:0;transform:translate(-50%,-100%)}.ct{top:0;transform:translate(-50%,0)}
.pill{background:linear-gradient(180deg,#f4ebd8,#e5d7b8);color:#16120b;font-weight:800;border-radius:12px;padding:12px 40px 8px;font-size:50px;
 line-height:1.4;border-bottom:5px solid var(--gold);box-shadow:0 10px 36px rgba(0,0,0,.55),0 0 44px rgba(217,178,90,.16);display:flex;align-items:center}
.pill.sm{font-size:38px;padding:8px 28px 5px;border-bottom-width:4px}.pill.xs{font-size:34px;padding:6px 24px 3px;border-bottom-width:3px}
.pill.ol{background:rgba(16,12,8,.92);color:var(--ink);border:2px solid var(--gold);box-shadow:none}
.pill .no{background:#16120b;color:var(--gold2);border-radius:9px;padding:0 14px;margin-inline-start:20px;font-size:.62em;line-height:1.55;font-weight:700}
.tag{border:2px solid var(--gold);border-radius:12px;padding:6px 22px;font-size:34px;font-weight:700;background:var(--bg);color:var(--ink);line-height:1.4}
.txt{font-weight:700;font-size:44px;line-height:1.45;text-align:center}
.dim{opacity:.38}
.brand{position:absolute;left:0;width:__W__px;top:__BRANDY__px;display:flex;justify-content:center;align-items:center;gap:20px;
 font-size:30px;font-weight:600;color:rgba(243,217,139,.62);letter-spacing:.4px;direction:rtl}
.brand .sep{opacity:.5;font-weight:400}.brand .en{direction:ltr;font-weight:500;letter-spacing:1.4px}
.wd{white-space:nowrap}
.w{display:inline-block;opacity:0;will-change:transform,opacity,filter}
.w.hl{background:linear-gradient(180deg,#f6e19a,#d9b25a) no-repeat 100% 50%;background-size:0% 100%;border-radius:18px;padding:0 20px;color:var(--ink)}
.ring{border:3px solid var(--gold);border-radius:50%;box-sizing:border-box}
.w.cut{background:linear-gradient(var(--red),var(--red)) no-repeat 100% 50%;background-size:0% 6px;color:var(--ink)}
.pill.t1{background:rgba(16,12,8,.92);color:var(--ink);border:2px solid var(--gold);box-shadow:none}
.pill.t2{background:linear-gradient(180deg,#f6e19a,#d9b25a);color:#16120b;border-bottom-color:#8a6d1d}
.pill.t3{background:linear-gradient(180deg,#f4ebd8,#e5d7b8);border-bottom:5px solid var(--gold);border-left:14px solid var(--gold);border-right:14px solid var(--gold);border-radius:4px}
.box.b1{border:2px solid rgba(217,178,90,.85);border-radius:30px;background-image:none;box-shadow:inset 0 0 40px rgba(217,178,90,.08),0 0 30px rgba(217,178,90,.1)}
.box.b2{border:none;border-top:3px solid var(--gold);border-bottom:3px solid var(--gold);border-radius:0;
 background-image:linear-gradient(90deg,rgba(217,178,90,0),rgba(217,178,90,.12),rgba(217,178,90,0))}
.box.b3{border:2px dashed rgba(217,178,90,.8);border-radius:14px;background-image:none}
.hexo{background:var(--gold);clip-path:polygon(25% 3%,75% 3%,100% 50%,75% 97%,25% 97%,0 50%);display:flex;align-items:center;justify-content:center}
.hexi{background:#16120b;clip-path:polygon(25% 3%,75% 3%,100% 50%,75% 97%,25% 97%,0 50%);display:flex;align-items:center;justify-content:center}
.note{background:linear-gradient(180deg,#f4ebd8,#e6d9bb);color:#16120b;border-radius:8px;box-shadow:0 14px 36px rgba(0,0,0,.55)}
.ghostw{font-weight:900;font-size:170px;color:transparent;-webkit-text-stroke:2px rgba(217,178,90,.95);white-space:nowrap}
.big{font-weight:900;font-size:176px;line-height:1.1;letter-spacing:-2px;color:var(--gold2);text-shadow:0 0 60px rgba(217,178,90,.35)}
.val{font-weight:900;font-size:76px;line-height:1.2;color:var(--gold2);text-shadow:0 0 36px rgba(217,178,90,.28)}
.box{position:relative;box-sizing:border-box;border:1.5px solid rgba(217,178,90,.32);border-radius:6px;background-color:rgba(245,239,226,.035);
 background-image:linear-gradient(#d9b25a,#d9b25a),linear-gradient(#d9b25a,#d9b25a),linear-gradient(#d9b25a,#d9b25a),linear-gradient(#d9b25a,#d9b25a),
 linear-gradient(#d9b25a,#d9b25a),linear-gradient(#d9b25a,#d9b25a),linear-gradient(#d9b25a,#d9b25a),linear-gradient(#d9b25a,#d9b25a);
 background-repeat:no-repeat;background-position:0 0,0 0,100% 0,100% 0,0 100%,0 100%,100% 100%,100% 100%;
 background-size:38px 4px,4px 38px,38px 4px,4px 38px,38px 4px,4px 38px,38px 4px,4px 38px}
.bar{box-sizing:border-box;border:2px solid rgba(217,178,90,.9);background:rgba(245,239,226,.07)}
.quote{font-weight:800;font-size:66px;line-height:1.55;text-align:center;white-space:normal;width:800px}
.badge{border:3.5px solid var(--gold);border-radius:50%;display:flex;align-items:center;justify-content:center;box-sizing:border-box;
 background:radial-gradient(circle,rgba(217,178,90,.16),rgba(217,178,90,.03) 70%);box-shadow:0 0 60px rgba(217,178,90,.16)}
.badge.sq{border-radius:34px}
.ico{fill:none;stroke:var(--ink);stroke-width:5;stroke-linecap:round;stroke-linejoin:round;overflow:visible}
.ico .f{fill:rgba(217,178,90,.17)}.ico .d{stroke:var(--gold);stroke-width:3.4}.ico .s{fill:var(--gold2);stroke:none}
svg.full{position:absolute;left:0;top:0;width:__W__px;height:__H__px;overflow:visible}
.st{fill:none;stroke:var(--ink);stroke-width:4;stroke-linecap:round;stroke-linejoin:round}
.dr{stroke-dasharray:1;stroke-dashoffset:1}
.dot{fill:none;stroke:rgba(243,217,139,.8);stroke-width:4;stroke-linecap:round;stroke-dasharray:1 15}
.ground{position:absolute;left:40px;width:1000px;top:__G__px;height:96px;border-top:2.5px solid rgba(217,178,90,.9);
 background:linear-gradient(180deg,rgba(217,178,90,.13),rgba(217,178,90,0));
 -webkit-mask-image:linear-gradient(90deg,transparent,#000 12%,#000 88%,transparent);mask-image:linear-gradient(90deg,transparent,#000 12%,#000 88%,transparent)}
#wolf{position:absolute;left:0;top:__G__px;width:0;height:0}
#wolf .glow{position:absolute;left:-__GHW__px;top:-__GT__px;width:__GW__px;height:__GH__px;
 background:radial-gradient(ellipse at 50% 55%,rgba(243,217,139,.2),rgba(243,217,139,0) 68%)}
.zone{position:absolute;left:0;top:0;width:__W__px;height:__H__px;transform-origin:540px __ZOY__px;transform:scale(__ZS__)}
#wolf .m{position:absolute;left:0;top:0;width:0;height:0}
#wolf img{position:absolute;left:0;bottom:-6px;transform:translateX(-50%);visibility:hidden}
.stamp{color:var(--red);border:8px double var(--red);border-radius:18px;padding:4px 40px 0;font-size:92px;font-weight:900;letter-spacing:1px;
 transform:rotate(-11deg);opacity:.93;background:rgba(13,11,8,.35);text-shadow:0 0 1px var(--red)}
.eyebrow{font-weight:700;font-size:46px;color:var(--gold2);letter-spacing:.6px}
.sub{position:absolute;left:90px;right:90px;top:__SUBY__px;text-align:center;font-size:44px;font-weight:700;line-height:1.5;
 text-shadow:0 2px 14px #000,0 0 6px #000}
"""

STAGE_JS = """
const E=p=>1-Math.pow(1-p,3), B=p=>{const c1=1.70158,c3=c1+1;return 1+c3*Math.pow(p-1,3)+c1*Math.pow(p-1,2)};
const CL=(p)=>Math.max(0,Math.min(1,p));
const FAD='۰۱۲۳۴۵۶۷۸۹';
const fa=s=>String(s).replace(/\\d/g,d=>FAD[+d]);
const els=[...document.querySelectorAll('.el')];
const wolfEl=document.getElementById('wolf'), wm=wolfEl.querySelector('.m');
const poses=[...wolfEl.querySelectorAll('img')];
const subs=[...document.querySelectorAll('.sub')];
const zone=document.querySelector('.zone');
const DUR=__DUR__, EXIT=DUR-__EXIT__, GLIDE=.38, CAM=__CAM__;
const WOLF=__WOLF__;   // {x0,x1,pop0}
const SHAKES=__SHAKES__;
const SHAPES='.ico path,.ico circle,.ico rect,.ico line,.ico polyline,.ico ellipse,.ico polygon';
els.forEach(e=>{
  if(e.dataset.a==='words'){e._w=[...e.querySelectorAll('.w')];e._wt=JSON.parse(e.dataset.wt);}
  if(e.dataset.ink){e._sh=[...e.querySelectorAll(SHAPES)];e._sh.forEach(s=>{s.setAttribute('pathLength','1');s.style.strokeDasharray='1';});}
});
function fmt(v,e){let n=e.dataset.dec?(+v).toFixed(+e.dataset.dec):Math.round(v);
  let s=String(n); if(e.dataset.grp==='1'){s=(+n).toLocaleString('en-US',{minimumFractionDigits:+(e.dataset.dec||0),maximumFractionDigits:+(e.dataset.dec||0)}).replace(/,/g,'٬');}
  return (e.dataset.pre||'')+fa(s)+(e.dataset.suf||'');}
function seek(t){
  let sig='';
  const q0=CL((t-EXIT)/__EXIT__);
  for(const e of els){
    const t0=+e.dataset.t,d=+e.dataset.d||.45,a=e.dataset.a||'pop';
    const p=CL((t-t0)/d);
    let op=0,tf='';
    if(t>=t0){
      op=1;
      if(a==='fade') op=E(p);
      else if(a==='pop'){tf='scale('+(.55+.45*B(p)).toFixed(4)+')';op=Math.min(1,p*4);}
      else if(a==='stamp'){tf='scale('+(1.75-.75*B(p)).toFixed(4)+') rotate('+(-(1-E(p))*7).toFixed(2)+'deg)';op=Math.min(1,p*5);}
      else if(a==='flip'){tf='perspective(700px) rotateX('+(-(1-E(p))*85).toFixed(2)+'deg) translateY('+(-(1-E(p))*20).toFixed(1)+'px)';op=Math.min(1,p*3);}
      else if(a==='ripple'){tf='scale('+(.25+1.55*E(p)).toFixed(4)+')';op=p<1?(1-p)*.75:0;}
      else if(a==='ghost'){tf='rotate('+((t-t0)*1.4-7).toFixed(2)+'deg) scale('+(1+.018*(t-t0)).toFixed(4)+') translateX('+(Math.sin((t-t0)*.5)*14).toFixed(1)+'px)';op=E(p)*(+e.dataset.o||.07);}
      else if(a==='drift'){tf='translateX('+(Math.sin((t-t0)*.35+(+e.dataset.ph||0))*46).toFixed(1)+'px) rotate('+(e.dataset.rot||0)+'deg)';op=E(p)*(+e.dataset.o||.06);}
      else if(a==='rise'){tf='translateY('+((1-E(p))*54).toFixed(2)+'px)';op=E(p);}
      else if(a==='drop'){tf='translateY('+(-(1-E(p))*54).toFixed(2)+'px)';op=E(p);}
      else if(a==='slide'){tf='translateX('+((1-E(p))*(+e.dataset.dx||140)).toFixed(2)+'px)';op=E(p);}
      else if(a==='grow'){tf='scaleY('+Math.max(.001,E(p)).toFixed(4)+')';op=Math.min(1,p*6);}
      else if(a==='words'){
        e._w.forEach((w,i)=>{const q=CL((t-e._wt[i])/.5),eq=E(q);
          w.style.opacity=eq.toFixed(3);
          w.style.transform='translateY('+((1-eq)*44).toFixed(1)+'px) scale('+(.82+.18*B(q)).toFixed(3)+')';
          w.style.filter=q<1?'blur('+((1-eq)*9).toFixed(1)+'px)':'none';
          if(w.classList.contains('hl')){const h=E(CL((t-e._wt[i]-.12)/.38));
            w.style.backgroundSize=(h*100).toFixed(1)+'% 100%';w.style.color=h>.55?'#16120b':(e.dataset.dark==='1'?'#16120b':'#f5efe2');}
          else if(w.classList.contains('cut')){const h=E(CL((t-e._wt[i]-.45)/.35));
            w.style.backgroundSize=(h*100).toFixed(1)+'% 6px';w.style.opacity=(eq*(1-.5*h)).toFixed(3);}
          sig+=eq.toFixed(2);});
      }
      else if(a==='draw'){e.querySelectorAll('.dr').forEach(x=>{const dt=+x.dataset.dt||0,dd=+x.dataset.dd||d;
          x.style.strokeDashoffset=(1-E(CL((t-t0-dt)/dd))).toFixed(4);
          if(x.dataset.fill){x.style.fillOpacity=E(CL((t-t0-dt-dd*.6)/(dd*.5))).toFixed(3);} });}
      else if(a==='move'){const k=JSON.parse(e.dataset.k);let i=0;while(i<k.length-2&&t>k[i+1][0])i++;
          const A=k[i],Bk=k[i+1],q=CL((t-A[0])/Math.max(1e-6,Bk[0]-A[0]));
          const x=A[1]+(Bk[1]-A[1])*q,y=A[2]+(Bk[2]-A[2])*q,r=A[3]+(Bk[3]-A[3])*q;
          tf='translate('+x.toFixed(2)+'px,'+y.toFixed(2)+'px) rotate('+r.toFixed(2)+'deg)';op=Math.min(1,(t-t0)/.2);}
      if(e._sh){const k=E(CL((t-t0-.06)/.8));e._sh.forEach(s=>s.style.strokeDashoffset=(1-k).toFixed(3));sig+=k.toFixed(2);}
      if(e.dataset.fl&&p>=1&&a!=='move'){tf+=' translateY('+(Math.sin((t-t0)*2*Math.PI/2.8)*6).toFixed(2)+'px)';}
      if(e.dataset.x&&t>+e.dataset.x){op*=CL(1-(t-+e.dataset.x)/.16);}
      if(e.dataset.cnt){const c=e.querySelector('.cnt');if(c){const dur=+e.dataset.cnt,q=E(CL((t-t0-.05)/dur));
          const txt=fmt(+c.dataset.from+(+c.dataset.to-+c.dataset.from)*q,c);if(c.textContent!==txt)c.textContent=txt;
          const bq=CL((t-t0-.05-dur)/.35);if(bq>0&&bq<1)tf+=' scale('+(1+.07*Math.sin(Math.PI*bq)).toFixed(4)+')';}}
      if(q0>0){op*=1-q0;if(a!=='move'&&a!=='draw'&&a!=='grow'&&a!=='words')tf+=' translateY('+(-q0*26).toFixed(1)+'px) scale('+(1-.06*q0).toFixed(4)+')';}
    }
    e.style.visibility=op>0.002?'visible':'hidden';e.style.opacity=op.toFixed(3);e.style.transform=tf;
    sig+=op.toFixed(3)+tf+'|'+(e.dataset.cnt?e.textContent:'');
  }
  // camera push on the diagram area
  const zs=1+CAM*t/DUR;let jx=0,jy=0;
  SHAKES.forEach(ts=>{const sq=(t-ts)/.38;if(sq>0&&sq<1){jx+=Math.sin(sq*46)*10*(1-sq);jy+=Math.cos(sq*38)*7*(1-sq);}});
  zone.style.transform='translate('+jx.toFixed(2)+'px,'+jy.toFixed(2)+'px) scale('+zs.toFixed(5)+')';sig+=zs.toFixed(4)+jx.toFixed(1);
  // wolf: glide to its spot, breathe (12 fps), pop on every new pose
  const gp=E(CL(t/GLIDE)),x=WOLF.x0+(WOLF.x1-WOLF.x0)*gp,q=Math.floor(t*12)/12;
  const bob=Math.sin(q*2*Math.PI/2.4),sway=Math.sin(q*2*Math.PI/3.3);
  wolfEl.style.left=x.toFixed(1)+'px';
  wm.style.transform='rotate('+(0.7*sway).toFixed(2)+'deg) scale('+(1-.006*bob).toFixed(4)+','+(1+.012*bob).toFixed(4)+')';
  let wsig='';
  poses.forEach(im=>{const a=+im.dataset.t,b=+im.dataset.e,on=t>=a&&t<b;
    if(on){let s=1,r=0;const pp=CL((t-a)/.34);if(a>0||WOLF.pop0){s=.9+.1*B(pp);r=(1-E(pp))*(im.dataset.flip==='1'?-4:4);}
      im.style.visibility='visible';im.style.transform='translateX(-50%) '+(im.dataset.flip==='1'?'scaleX(-1) ':'')+'scale('+s.toFixed(4)+') rotate('+r.toFixed(2)+'deg)';
      im.style.transformOrigin='50% 100%';wsig+=im.dataset.t+s.toFixed(3);}
    else im.style.visibility='hidden';});
  subs.forEach(s=>{const a=+s.dataset.t,b=+s.dataset.e;const on=t>=a&&t<b&&t<EXIT;s.style.visibility=on?'visible':'hidden';sig+=on?'1':'0';});
  return sig+'#'+wolfEl.style.left+wm.style.transform+wsig;
}
function fitAll(){document.querySelectorAll('.fit').forEach(e=>{const m=+e.dataset.maxw;let fs=parseFloat(getComputedStyle(e).fontSize),n=0;
  while(e.scrollWidth>m&&fs>18&&n++<60){fs*=.95;e.style.fontSize=fs+'px';}});}
fitAll();
seek(0);
"""


# ------------------------------------------------------------------ two extra sound effects of the "case file" identity
def _paper(rnd, dur=0.30, vol=0.30):
    """A paper / file slide: soft, dark, band-limited noise with a tiny click at the start."""
    n = int(dur * SR)
    out, lp, hp = [0.0] * n, 0.0, 0.0
    a = 1 - math.exp(-2 * math.pi * 2400 / SR)
    for i in range(n):
        x = i / n
        lp += a * (rnd.uniform(-1, 1) - lp)
        hp += 0.02 * (lp - hp)
        out[i] = (lp - hp) * (math.sin(math.pi * x) ** 1.5) * vol * 2.6 * (1 - 0.5 * x)
    for i in range(min(int(0.006 * SR), n)):
        out[i] += rnd.uniform(-1, 1) * 0.25
    return out


def _stamp(rnd, vol=0.8):
    """A rubber stamp hitting a desk: short, dry thud + a little paper noise."""
    n = int(0.55 * SR)
    out, lp = [0.0] * n, 0.0
    for i in range(n):
        t = i / SR
        lp += 0.12 * (rnd.uniform(-1, 1) - lp)
        out[i] = (math.sin(2 * math.pi * 88 * t) * math.exp(-t * 16) * 1.0
                  + math.sin(2 * math.pi * 190 * t) * math.exp(-t * 28) * 0.45
                  + lp * math.exp(-t * 55) * 0.9) * vol
    return out


# ------------------------------------------------------------------ wolf poses
# 16 stickers (assets/wolf/wolf_01..16.png, in the order of the sheet) -> pose names the director can use.
POSE_ORDER = ["wave", "thumbs", "present", "think", "celebrate", "watch", "panic", "secret",
              "laugh", "idea", "smug", "shock", "coffee", "tip", "skeptic", "love"]
POSE_ALIAS = {"hello": "wave", "greet": "wave", "ok": "thumbs", "approve": "thumbs", "point": "present",
              "explain": "present", "bulb": "think", "joy": "celebrate", "win": "celebrate", "time": "watch",
              "clock": "watch", "fear": "panic", "worry": "panic", "shh": "secret", "whisper": "secret",
              "haha": "laugh", "confident": "smug", "wow": "shock", "surprise": "shock", "relax": "coffee",
              "advice": "tip", "doubt": "skeptic", "heart": "love", "thanks": "love"}
POSE_FALLBACK = {"love": ("thumbs", "laugh"), "skeptic": ("smug", "think"), "celebrate": ("laugh", "idea", "thumbs"),
                 "panic": ("shock",), "shock": ("panic",), "secret": ("tip", "smug"), "coffee": ("smug", "thumbs")}
LAYOUT_POSE = {"hook": "shock", "outro": "love", "compare": "present", "checklist": "smug", "bigstat": "shock",
               "graph": "present", "steps": "tip", "bars": "present", "quote": "idea", "crowd": "skeptic",
               "timeline": "watch", "loop": "think", "icon": "tip", "example": "tip", "ring": "shock", "iceberg": "think", "venn": "think", "pyramid": "present",
               "chat": "skeptic", "calendar": "celebrate", "spectrum": "tip"}
LAYOUT_WOLF_X = {"hook": 540, "outro": 540, "compare": 540, "checklist": 200, "bigstat": 200, "graph": 190,
                 "steps": 190, "bars": 190, "quote": 870, "crowd": 540, "timeline": 200, "loop": 190, "icon": 870, "example": 190, "ring": 190, "iceberg": 190, "venn": 190, "pyramid": 190, "chat": 190,
                 "calendar": 190, "spectrum": 190}


def find_wolf_files():
    """{pose name: Path}. Tolerant lookup: assets/wolf, wolf, mascot, assets ... any wolf_*.png (numbered)."""
    here = Path(__file__).resolve().parent
    found = {}
    for folder in (here / "assets" / "wolf", here / "wolf", here / "mascot", here / "assets", here / "poses", here):
        if not folder.is_dir():
            continue
        files = []
        for p in folder.iterdir():
            m = re.search(r"wolf\D*(\d+)", p.name.lower())
            if p.suffix.lower() == ".png" and m:
                files.append((int(m.group(1)), p))
        files.sort()
        for n, p in files:
            if 1 <= n <= len(POSE_ORDER):
                found.setdefault(POSE_ORDER[n - 1], p)
        if len(found) >= 4:
            break
    return found


def pose_name(name, layout):
    name = (name or "").strip().lower()
    name = POSE_ALIAS.get(name, name)
    return name if name in POSE_ORDER else LAYOUT_POSE.get(layout, "tip")


# ------------------------------------------------------------------ small html helpers
def esc(s):
    return html.escape(fix_persian(strip_marks(str(s or ""))), quote=False)


def clip(s, n):
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[:n].rstrip() + "…"


def pill(text, cls=""):
    return f"<div class='pill {cls} fit' data-maxw='900'>{esc(text)}</div>"


def tag(text):
    return f"<div class='tag'>{esc(text)}</div>"


def wicon(kind, size=120):
    body = ICONS.get(kind) or ICONS["spark"]
    return f"<svg class='ico' width='{size}' height='{size}' viewBox='0 0 120 120'>{body}</svg>"


STYLE = {"v": 0, "lv": 0}          # per-scene look (set by scene_page): frame / tab / badge / chip variant


def fbox(w, h, extra=""):
    cls = ("", " b1", " b2", " b3")[STYLE["v"] % 4]
    return f"<div class='box{cls}' style='width:{w}px;height:{h}px;{extra}'></div>"


def badge(kind, size=220, sq=False):
    """Icon badge. The shape changes from scene to scene: circle, rounded square, hexagon, double ring."""
    v = 1 if sq else STYLE["v"] % 4
    ic = wicon(kind, int(size * 0.56))
    if v == 2:
        inner = int(size * 0.94)
        return (f"<div class='hexo' style='width:{size}px;height:{size}px'><div class='hexi' style='width:{inner}px;"
                f"height:{inner}px'>{ic}</div></div>")
    if v == 3:
        return (f"<div class='badge' style='width:{size - 24}px;height:{size - 24}px;box-shadow:0 0 0 7px #0d0b08,0 0 0 10px #d9b25a,"
                f"0 0 60px rgba(217,178,90,.16)'>{ic}</div>")
    return f"<div class='badge{' sq' if v == 1 else ''}' style='width:{size}px;height:{size}px'>{ic}</div>"


def mark_svg(kind, size=54, col=None):
    if kind == "check":
        body = "<path d='M16 62 L44 90 L98 30' />"
    else:
        body = "<path d='M26 26 L94 94 M94 26 L26 94' />"
    col = col or ("#f3d98b" if kind == "check" else "#e0634a")
    return (f"<svg width='{size}' height='{size}' viewBox='0 0 120 120' style='fill:none;stroke:{col};stroke-width:13;"
            f"stroke-linecap:round;stroke-linejoin:round'>{body}</svg>")


_NUM_RE = re.compile(r"^([^\d۰-۹]*?)([\d۰-۹][\d۰-۹٬,]*(?:[.٫][\d۰-۹]+)?)(.*)$")
_TO_EN = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٬٫", "01234567890123456789,.")


def value_html(text, css="val", fit=True):
    """Numbers count up from 0 (data-cnt on the wrapper), everything else is static text.
    The number (with its sign) is an LTR island, so "+762,458" keeps the plus on the left of the digits."""
    text = fix_persian(strip_marks(str(text or "")))
    m = _NUM_RE.match(text)
    cls = f"{css} fit" if fit else css
    if m and len(m.group(2).replace(",", "").replace("٬", "")) <= 13:
        raw = m.group(2).translate(_TO_EN)
        dec = len(raw.split(".")[1]) if "." in raw else 0
        grp = 1 if ("," in raw or float(raw.replace(",", "")) >= 10000) else 0
        val = float(raw.replace(",", ""))
        pre, suf = m.group(1), m.group(3).strip()
        word_pre = pre.strip() if re.search(r"\w", pre) else ""
        sign = "" if word_pre else pre.strip()
        attrs = (f"data-from='0' data-to='{val}' data-dec='{dec}' data-grp='{grp}' "
                 f"data-pre='{html.escape(sign, quote=True)}' data-suf=''")
        inner = (f"{html.escape(word_pre) + ' ' if word_pre else ''}"
                 f"<span class='cnt' dir='ltr' style='unicode-bidi:isolate' {attrs}>{html.escape(sign + text)}</span>"
                 f"{' ' + html.escape(suf) if suf else ''}")
        return f"<div class='{cls}' data-maxw='900'><span>{inner}</span></div>", True
    return f"<div class='{cls}' data-maxw='900'>{esc(text)}</div>", False


def wrap_words(text, max_chars):
    lines, cur = [], ""
    for w in str(text).split():
        if cur and len(cur) + 1 + len(w) > max_chars:
            lines.append(cur)
            cur = w
        else:
            cur = (cur + " " + w).strip()
    if cur:
        lines.append(cur)
    return lines


def bez(p0, p1, p2, p3, t):
    u = 1 - t
    return tuple(u ** 3 * a + 3 * u * u * t * b + 3 * u * t * t * c + t ** 3 * d
                 for a, b, c, d in zip(p0, p1, p2, p3))


class Stage:
    """Collects the animated elements of one scene. Times are seconds from the scene start.
    zone items live in a scaled wrapper (diagrams); fixed items (title, keyword chips, crowd) are not scaled."""

    def __init__(self, beats, dur, narr=None):
        self.beats, self.dur = beats or [0.0], dur
        self.narr = narr or []            # [(normalized sentence, start s, speech end s)]
        self.zone, self.fixed, self.sfx, self.shakes = [], [], [], []

    @property
    def items(self):
        return self.zone

    def t(self, beat, delay=0.0):
        if isinstance(beat, float):       # a float is an absolute scene time (see tb / word_t)
            return round(max(beat, 0.0) + delay, 3)
        b = self.beats[min(max(int(beat), 0), len(self.beats) - 1)]
        return round(b + delay, 3)

    def word_t(self, label):
        """Time (s) at which the narrator says `label`: its position in the sentence is mapped onto the voiced parts of
        the real audio (pauses at commas are skipped), or None if the label is not in the narration."""
        toks = sorted({w for w in re.split(r"\s+", norm(str(label or ""))) if len(re.sub(r"[^\w]", "", w)) >= 3},
                      key=len, reverse=True)
        for tok in toks:
            tok = re.sub(r"[^\w]", "", tok)
            for text, t0, t1, iv in self.narr:
                m = re.search(r"(?<![\w])" + re.escape(tok), text)
                if not m:
                    continue
                letters = len(re.sub(r"[\W_]+", "", text)) or 1
                frac = len(re.sub(r"[\W_]+", "", text[:m.start()])) / letters
                if iv:
                    total = sum(b_ - a_ for a_, b_ in iv)
                    target, acc, tt = frac * total, 0.0, iv[-1][1]
                    for a_, b_ in iv:
                        if acc + (b_ - a_) >= target:
                            tt = a_ + (target - acc)
                            break
                        acc += b_ - a_
                else:
                    tt = t0 + frac * max(t1 - t0, 0.3)
                return max(tt - 0.12, 0.05)
        return None

    def tb(self, label, i, n):
        """Appearance time of item i of n: the moment its own word is spoken, else its sentence."""
        tw = self.word_t(label)
        return float(tw) if tw is not None else beat_of(i, n, len(self.beats))

    def add(self, inner, x, y, beat=0, delay=0.0, a="pop", d=0.45, anchor="c", sfx="pop", end=None, extra="", fixed=False,
            ink=False, fl=False):
        t0 = self.t(beat, delay)
        extra = extra + (" data-ink='1'" if ink else "") + (" data-fl='1'" if fl else "")
        cls = {"c": "c", "b": "cb", "t": "ct"}[anchor]
        endattr = f" data-x='{round(end, 3)}'" if end is not None else ""
        (self.fixed if fixed else self.zone).append(
            f"<div class='el' data-t='{t0}' data-d='{d}' data-a='{a}'{endattr} {extra} "
            f"style='left:{x}px;top:{y}px'><div class='{cls}'>{inner}</div></div>")
        if sfx:
            self.sfx.append((t0, sfx))
        return t0

    def ripple(self, x, y, beat, delay=0.0, size=190, fixed=True):
        """An expanding ring behind a stamped element (a soft 'impact' for key concepts)."""
        return self.add(f"<div class='ring' style='width:{size}px;height:{size}px'></div>", x, y, beat, delay, "ripple", 0.7,
                        sfx=None, fixed=fixed)

    def svg(self, inner, beat=0, delay=0.0, a="draw", d=1.0, sfx=None, extra=""):
        t0 = self.t(beat, delay)
        self.zone.append(f"<div class='el' data-t='{t0}' data-d='{d}' data-a='{a}' {extra}>"
                         f"<svg class='full' viewBox='0 0 {W} {H}'>{inner}</svg></div>")
        if sfx:
            self.sfx.append((t0, sfx))
        return t0

    def title(self, text, no=None):
        """The scene label: a paper 'file tab' with the page number; its look changes from scene to scene."""
        if text:
            tilt = (-1.4, 1.1, -0.8, 1.3)[int(re.sub(r"\D", "", str(no or "0").translate(_TO_EN)) or 0) % 4]
            num = f"<span class='no'>{esc(no)}</span>" if no else ""
            cls = ("", " t1", " t2", " t3")[STYLE["v"] % 4]
            self.add(f"<div class='pill{cls} fit' data-maxw='920' style='transform:rotate({tilt}deg)'>{num}<span>{esc(text)}</span></div>",
                     540, TITLE_Y, 0, 0.04, "flip", 0.55, fixed=True)

    def stamp(self, x, y, t, text=None):
        """The red 'REVEALED' rubber stamp: slams down, shakes the camera, hits with a thud."""
        self.add(f"<div class='stamp'>{esc(text or STAMP_TEXT)}</div>", x, y, float(t), 0.0, "stamp", 0.34, sfx=None, fixed=True)
        self.sfx.append((float(t), "stamp"))
        self.shakes.append(round(float(t), 3))


def words_el(S, text, hl_words, x, y, style, max_chars, base=0.1, fixed=False, dark=False, cut=False, start=None):
    """A text block whose words fly in one by one, exactly when the narrator says them (key words get a highlighter wipe;
    cut=True draws a red strike-through over every word instead)."""
    lines = wrap_words(fix_persian(strip_marks(text)), max_chars)[:5] or [""]
    hl = {norm(w) for w in (hl_words or []) if w}
    toks = [w for l in lines for w in l.split()]
    first = S.t(0, base) if start is None else float(start)
    times, cur = [], first
    for w in toks:
        tw = S.word_t(w)
        t = tw if tw is not None else cur + 0.16
        t = max(t, cur + 0.07) if times else max(t, first)
        times.append(round(min(t, max(S.dur - 1.0, first + 0.3)), 3))
        cur = t
    html_lines = []
    for l in lines:
        parts = []
        for w in l.split():
            is_hl = norm(w) in hl or any(len(h) >= 3 and norm(w).startswith(h) for h in hl)
            cls = "w cut" if cut else ("w hl" if is_hl else "w")
            parts.append(f"<span class='{cls}'>{html.escape(w)}</span>")
        html_lines.append(" ".join(parts))
    S.add(f"<div class='wd' style='{style}'>{'<br>'.join(html_lines)}</div>", x, y, times[0] if times else first, 0.0,
          "words", 0.4, sfx=None, fixed=fixed,
          extra=f"data-wt='{json.dumps(times)}'" + (" data-dark='1'" if dark else ""))
    for n_, t in enumerate(times):
        if n_ % 3 == 0:
            S.sfx.append((t, "pop"))
    return times


def add_keys(S, keys, wx):
    """Keyword chips: the important words of the narration pop up as picture + word, exactly when they are spoken.
    They live in the free band beside the wolf; each chip is replaced by the next one. The chip style rotates."""
    keys = [k for k in (keys or []) if k.get("word")][:3]
    if not keys:
        return
    side = 720 if wx < 400 else (360 if wx > 680 else None)
    times = []
    for i, k in enumerate(keys):
        t = S.word_t(k["word"])
        times.append(t if t is not None else S.t(min(i, len(S.beats) - 1), 0.3))
    order = sorted(range(len(keys)), key=lambda i: times[i])
    starts, prev = {}, None
    for i in order:
        t = times[i] if prev is None else max(times[i], prev + 0.8)
        starts[i] = round(t, 3)
        prev = t
    ranked = [starts[i] for i in order]
    for rank, i in enumerate(order):
        k = keys[i]
        x = side if side else (190 if rank % 2 == 0 else 890)
        end = ranked[rank + 1] if rank + 1 < len(ranked) else None
        style = (STYLE["v"] + rank) % 4
        word = esc(k["word"])
        if style == 0:                      # round badge + label below
            inner = (f"<div style='display:flex;flex-direction:column;align-items:center;gap:18px'>"
                     f"{badge(k['icon'], 190)}<div class='pill ol sm fit' data-maxw='360'>{word}</div></div>")
        elif style == 1:                    # tilted paper sticker with the icon
            inner = (f"<div class='pill fit' data-maxw='400' style='gap:16px;transform:rotate(-4deg);font-size:44px'>"
                     f"{wicon(k['icon'], 70)}<span>{word}</span></div>")
        elif style == 2:                    # big bare icon with a gold underline word
            inner = (f"<div style='display:flex;flex-direction:column;align-items:center;gap:14px'>{wicon(k['icon'], 190)}"
                     f"<div class='eyebrow fit' data-maxw='360' style='border-bottom:3px solid #d9b25a;padding:0 14px 4px'>{word}</div></div>")
        else:                               # rounded square + gold bar label
            inner = (f"<div style='display:flex;flex-direction:column;align-items:center;gap:0'>"
                     f"<div class='badge sq' style='width:176px;height:176px'>{wicon(k['icon'], 100)}</div>"
                     f"<div class='pill t2 sm fit' data-maxw='360' style='margin-top:-14px'>{word}</div></div>")
        if style != 1:
            S.ripple(x, KEY_Y - 30, starts[i])
        S.add(inner, x, KEY_Y, starts[i], 0.0, "stamp", 0.5, end=end, fixed=True, ink=True, fl=True)


def path_el(d, dt=0.0, dd=0.8, cls="st", fill=False):
    return (f"<path class='{cls} dr' pathLength='1' d='{d}' data-dt='{dt:.3f}' data-dd='{dd:.3f}'"
            f"{' data-fill=1' if fill else ''}/>")


def beat_of(i, n_items, n_beats):
    """Item i of n appears on this beat (spread evenly when there are fewer sentences than items)."""
    if n_beats >= n_items:
        return i
    return min(int(i * n_beats / max(n_items, 1)), n_beats - 1)


# ------------------------------------------------------------------ layouts
# Every layout: L_xxx(S, d, ctx) draws into the Stage and returns nothing. d = scene data (already normalized).
def L_hook(S, d, ctx):
    """Opening of the case file: serial tab, a surprise line that is different in every reel, then the hook word by word.
    The hook has three looks (plain / taped note / framed with a giant ghost glyph) chosen per video."""
    no = d.get("no", "")
    S.add(f"<div class='pill ol xs'>{esc(FILE_NAME)}<span class='no'>{esc(no)}</span></div>" if no
          else f"<div class='pill ol xs'>{esc(FILE_NAME)}</div>", 540, 250, 0, 0.0, "flip", 0.55, sfx=None, fixed=True)
    S.add(f"<div class='eyebrow'>{esc(d.get('teaser') or TEASERS[0])}</div>", 540, 450, 0, 0.35, "rise", 0.6, sfx=None, fixed=True)
    clean = fix_persian(strip_marks(d.get("text", "")))
    lines = wrap_words(clean, 15)[:4] or [""]
    hl = fix_persian(strip_marks(d.get("hl", "")))
    if not hl:
        words = [w for w in re.split(r"\s+", clean) if len(re.sub(r"[^\w]", "", w)) >= 4]
        hl = max(words, key=len) if words else ""
    fs = 118 if max(len(l) for l in lines) <= 12 else 104
    hv = d.get("_hv", 0) % 3
    cy = 790 - (len(lines) - 1) * 8
    if hv == 1:                                              # headline on a taped paper note (dark ink)
        h = 150 + 128 * len(lines)
        S.add(f"<div class='note' style='position:relative;width:900px;height:{h}px;transform:rotate(-1.6deg)'><div style='position:absolute;"
              f"left:50%;top:-24px;width:200px;height:46px;margin-left:-100px;background:rgba(217,178,90,.7);transform:rotate(2deg)'></div></div>",
              540, cy + 20, 0, 0.3, "drop", 0.55, fixed=True)
        words_el(S, clean, [hl], 540, cy + 20, f"font-weight:900;font-size:{fs - 10}px;line-height:1.42;text-align:center;color:#16120b",
                 15, base=0.5, fixed=True, dark=True)
    else:
        if hv == 2:                                          # framed, with a giant ghost glyph behind
            glyph = "؟" if "؟" in text_q(d) else ("!" if "!" in text_q(d) else "؟")
            S.add(f"<div class='ghostw' style='font-size:760px;line-height:1'>{glyph}</div>", 540, cy, 0, 0.1, "ghost", 1.2,
                  sfx=None, fixed=True, extra="data-o='0.10'")
            S.add(fbox(940, 150 + 128 * len(lines)), 540, cy + 10, 0, 0.3, "fade", 0.5, sfx=None, fixed=True)
        words_el(S, clean, [hl], 540, cy, f"font-weight:900;font-size:{fs}px;line-height:1.42;text-align:center",
                 15, base=0.5, fixed=True)
    S.add(f"<div class='pill ol sm'>{esc(TEASER)} &#8595;</div>", 540, 1120, len(S.beats) - 1 if len(S.beats) > 1 else 0,
          1.2 if len(S.beats) == 1 else 0.2, "flip", 0.5, fixed=True)


def text_q(d):
    return fix_persian(strip_marks(d.get("text", "")))


def L_outro(S, d, ctx):
    """Closing page of the file. First a clean beat with ONLY the red stamp (nothing else on screen), then the lesson of
    the day, a question for the comments and the calls to action."""
    t_lesson = max(S.beats[0] - 0.55, 1.2)
    S.add(f"<div class='stamp' style='font-size:128px;padding:10px 60px 4px'>{esc(STAMP_TEXT)}</div>", 540, 820, 0.35, 0.0, "stamp", 0.36,
          sfx=None, fixed=True, end=t_lesson - 0.05)
    S.sfx.append((0.35, "stamp"))
    S.shakes.append(0.35)
    lesson = d.get("lesson")
    if lesson:
        S.add(f"<div class='pill ol sm'>{esc(LESSON_LABEL)}</div>", 540, 400, float(t_lesson), 0.0, "flip", 0.5, sfx=None, fixed=True)
        clean = fix_persian(strip_marks(lesson))
        lines = wrap_words(clean, 24)[:3]
        h = 70 + 86 * len(lines)
        S.add(fbox(900, h), 540, 480 + h // 2, float(t_lesson), 0.12, "fade", 0.5, sfx=None, fixed=True)
        words_el(S, clean, [], 540, 480 + h // 2, "font-weight:800;font-size:54px;line-height:1.55;text-align:center", 24,
                 fixed=True, start=t_lesson + 0.3)
        ask_y = 480 + h + 80
    else:
        words_el(S, d.get("text") or SLOGAN, ["استمرار"], 540, 600, "font-weight:800;font-size:84px;line-height:1.5;text-align:center",
                 16, fixed=True, start=t_lesson)
        ask_y = 800
    if d.get("question"):
        S.add(f"<div class='eyebrow' style='font-size:42px'>{esc(d['question'])}</div>", 540, ask_y, float(t_lesson), 1.0, "rise", 0.55,
              sfx=None, fixed=True)
        ask_y += 70
    for i, (kind, label) in enumerate(CTA_ITEMS):
        S.add(f"<div class='pill ol' style='gap:18px;font-size:40px'>{wicon(kind, 50)}<span>{esc(label)}</span></div>",
              540, ask_y + 56 + i * 84, float(t_lesson), 1.5 + 0.35 * i, "flip", 0.5, sfx="pop", fixed=True)


def L_compare(S, d, ctx):
    """Two or three things side by side. Four different designs (dotted lines to the wolf / split screen / stacked cards /
    transformation arrow) are rotated so the comparisons of different reels never look alike."""
    S.title(d["title"], d.get("_no"))
    items = d["items"][:3]
    n = len(items)
    v = STYLE["lv"] % 4
    if n == 3 and v in (1, 3):
        v = 0 if v == 1 else 2
    ts = [S.tb(it["label"], i, n) for i, it in enumerate(items)]

    def val(it, x, y, b, dly=0.36):
        if it.get("value"):
            vh, counts = value_html(it["value"], "val")
            S.add(vh, x, y, b, dly, "rise", 0.55, sfx="pop", extra="data-cnt='1.0'" if counts else "")

    if v == 0:                                           # row of badges, dotted lines down to the wolf
        xs = {1: [540], 2: [320, 760], 3: [190, 540, 890]}[n]
        for i, it in enumerate(items):
            b, x = ts[i], xs[i]
            S.add(pill(it["label"], "sm"), x, 640, b, 0.0, "pop", 0.45)
            S.ripple(x, 840, b, 0.14, 230, fixed=False)
            S.add(badge(it["icon"], 230), x, 840, b, 0.14, "stamp", 0.55, ink=True, fl=True)
            val(it, x, 1040, b)
        S.svg("".join(f"<path class='dot' d='M540 1215 L{x} 972'/>" for x in xs), 0, 0.5, "fade", 0.8)
    elif v == 1:                                         # split screen with a divider and a 'versus' medallion
        xs = [790, 290]
        S.svg(path_el("M540 500 V1150", 0, 0.9), 0, 0.1, "draw", 1.0)
        for i, it in enumerate(items[:2]):
            b, x = ts[i], xs[i]
            S.add(pill(it["label"], "sm"), x, 590, b, 0.0, "flip", 0.45)
            S.add(badge(it["icon"], 250), x, 810, b, 0.14, "stamp", 0.55, ink=True, fl=True)
            val(it, x, 1020, b)
        S.add("<div class='badge' style='width:96px;height:96px;background:#0d0b08;font-weight:900;font-size:34px;color:#f3d98b'>VS</div>",
              540, 820, float(S.t(ts[1])), 0.0, "stamp", 0.4)
    elif v == 2:                                         # stacked horizontal cards
        h = 190 if n == 3 else 230
        top = 620 if n == 3 else 660
        for i, it in enumerate(items):
            y = top + i * (h + 36)
            vh, counts = value_html(it["value"], "val") if it.get("value") else ("", False)
            cls = ("", " b1", " b2", " b3")[STYLE["v"] % 4]
            card = (f"<div class='box{cls}' style='width:880px;height:{h}px;display:flex;"
                    f"align-items:center;justify-content:space-between;padding:0 46px;box-sizing:border-box'>"
                    f"<div style='display:flex;align-items:center;gap:26px'>{wicon(it['icon'], 96)}"
                    f"<div class='txt' style='font-size:48px;font-weight:800'>{esc(it['label'])}</div></div>{vh}</div>")
            S.add(card, 540, y, ts[i], 0.0, "slide", 0.5, extra=("data-dx='260' " + ("data-cnt='1.0'" if counts else "")), ink=True)
    else:                                                # transformation: A -> B
        xs = [800, 280]
        for i, it in enumerate(items[:2]):
            b, x = ts[i], xs[i]
            S.add(pill(it["label"], "sm"), x, 640, b, 0.0, "pop", 0.45)
            S.add(badge(it["icon"], 230), x, 830, b, 0.14, "stamp", 0.55, ink=True, fl=True)
            val(it, x, 1030, b)
        S.svg(path_el("M640 830 H430 M470 790 L430 830 L470 870", 0, 0.7), float(S.t(ts[1])), -0.3, "draw", 0.8)


def L_checklist(S, d, ctx):
    """Right / wrong lists. Four designs: boxed rows / two columns (right vs wrong) / paper notes / strike-through lines."""
    S.title(d["title"], d.get("_no"))
    rows = d["rows"][:5]
    n = len(rows)
    v = STYLE["lv"] % 4
    good = [r for r in rows if r.get("mark") != "cross"]
    bad = [r for r in rows if r.get("mark") == "cross"]
    if v == 1 and not (good and bad):
        v = 0
    ts = [S.tb(r["text"], i, n) for i, r in enumerate(rows)]
    if v == 0:
        h = 120 * n + 80
        top = 560
        t_box = max(min(S.t(t) for t in ts) - 0.45, 0.05)
        S.add(fbox(820, h), 560, top + h // 2, float(t_box), 0.0, "fade", 0.4, sfx=None)
        if d.get("heading"):
            S.add(pill(d["heading"], "xs ol"), 560, top, float(t_box), 0.12, "flip", 0.45)
        for i, r in enumerate(rows):
            b, y = ts[i], top + 100 + i * 120
            dim = " dim" if r.get("mark") == "none" else ""
            S.add(f"<div class='txt{dim}' style='width:560px;text-align:right;font-size:46px'>{esc(r['text'])}</div>", 640, y, b, 0.0, "rise", 0.4, sfx=None)
            mk = r.get("mark", "check")
            inner = (f"<div class='badge' style='width:70px;height:70px;border-width:3.5px'>"
                     f"{mark_svg(mk, 38) if mk in ('check', 'cross') else ''}</div>")
            S.add(inner, 250, y, b, 0.3, "pop", 0.4, sfx="ding" if mk == "check" else "pop")
    elif v == 1:                                         # two columns: right vs wrong
        if d.get("heading"):
            S.add(f"<div class='eyebrow' style='font-size:44px'>{esc(d['heading'])}</div>", 540, 520, 0, 0.2, "fade", 0.5, sfx=None)
        for rs, x, mk, head in ((good, 790, "check", "درست"), (bad, 290, "cross", "غلط")):
            idx = [rows.index(r) for r in rs]
            t_col = max(min(S.t(ts[i]) for i in idx) - 0.4, 0.05)
            h = 150 + 96 * len(rs)
            S.add(fbox(470, h), x, 600 + h // 2, float(t_col), 0.0, "fade", 0.4, sfx=None)
            S.add(f"<div class='pill ol sm' style='gap:12px'>{mark_svg(mk, 34)}<span>{head}</span></div>", x, 600, float(t_col), 0.1, "flip", 0.45, sfx=None)
            for k, r in enumerate(rs):
                S.add(f"<div class='txt' style='width:410px;font-size:40px;white-space:normal'>{esc(r['text'])}</div>", x, 700 + k * 96,
                      ts[rows.index(r)], 0.0, "rise", 0.4, sfx="ding" if mk == "check" else "pop")
    elif v == 2:                                         # paper notes with a mark in the corner
        step = 150 if n <= 4 else 132
        for i, r in enumerate(rows):
            mk = r.get("mark", "check")
            tilt = (-2.4, 1.8, -1.2, 2.2, -1.8)[i % 5]
            col = "#8a6d1d" if mk == "check" else "#b3321d"
            mark = mark_svg(mk, 54, col) if mk in ("check", "cross") else ""
            note = (f"<div class='note' style='width:780px;padding:20px 36px 16px;font-weight:800;font-size:44px;display:flex;align-items:center;"
                    f"justify-content:space-between;transform:rotate({tilt}deg)'><span>{esc(r['text'])}</span>{mark}</div>")
            S.add(note, 540 + (-30 if i % 2 else 30), 600 + i * step, ts[i], 0.0, "drop", 0.5, sfx="ding" if mk == "check" else "pop")
    else:                                                # strike-through list: gold highlight = right, red strike = wrong
        if d.get("heading"):
            S.add(f"<div class='eyebrow' style='font-size:44px'>{esc(d['heading'])}</div>", 540, 520, 0, 0.2, "fade", 0.5, sfx=None)
        for i, r in enumerate(rows):
            mk = r.get("mark", "check")
            words = r["text"].split()
            words_el(S, r["text"], words if mk == "check" else [], 540, 640 + i * 125,
                     "font-weight:800;font-size:56px;line-height:1.4;text-align:center", 22, cut=(mk == "cross"), start=S.t(ts[i]))
            if mk == "check":
                S.sfx.append((S.t(ts[i]) + 0.3, "ding"))


def L_bigstat(S, d, ctx):
    S.title(d["title"], d.get("_no"))
    if d.get("icon"):
        S.add(badge(d["icon"], 200), 540, 640, 0, 0.1, "stamp", 0.55, ink=True, fl=True)
    vh, counts = value_html(d["value"], "big")
    y = 860 if d.get("icon") else 800
    S.ripple(540, y, 0, 0.3, 360, fixed=False)
    S.add(vh, 540, y, 0, 0.3, "stamp", 0.6, sfx="ding", extra="data-cnt='1.4'" if counts else "")
    S.svg(path_el(f"M250 {y + 120} H830", 0.0, 0.7), 0, 0.9, "draw", 1.0)
    if d.get("caption"):
        S.add(pill(d["caption"], "ol sm"), 540, y + 210, 1 if len(S.beats) > 1 else 0, 0.1 if len(S.beats) > 1 else 1.2,
              "rise", 0.5)


def _curve(kind):
    return {"up": ((200, 1120), (560, 1100), (780, 930), (940, 600)),
            "flat": ((200, 1050), (420, 1030), (640, 1075), (940, 1040)),
            "down": ((200, 640), (480, 660), (720, 1000), (940, 1110)),
            "wave": ((200, 1010), (440, 560), (660, 1240), (940, 700))}[kind]


def L_graph(S, d, ctx):
    S.title(d["title"], d.get("_no"))
    kind = d.get("curve", "up")
    ctrl = _curve(kind)
    S.svg(path_el("M200 560 V1130 H960", 0.0, 0.7), 0, 0.1, "draw", 0.8)
    if d.get("y_label"):
        S.add(f"<div class='txt' style='font-size:34px;opacity:.8'>{esc(d['y_label'])}</div>", 200, 520, 0, 0.5, "fade", 0.4, sfx=None)
    if d.get("x_label"):
        S.add(f"<div class='txt' style='font-size:34px;opacity:.8'>{esc(d['x_label'])}</div>", 840, 1180, 0, 0.5, "fade", 0.4, sfx=None)
    t_start = S.t(0, 0.6)
    t_end = max(S.dur - 1.3, t_start + 1.6)
    dd = t_end - t_start
    dpath = "M{:.0f} {:.0f} C{:.0f} {:.0f} {:.0f} {:.0f} {:.0f} {:.0f}".format(*ctrl[0], *ctrl[1], *ctrl[2], *ctrl[3])
    S.svg(path_el(dpath, 0.0, dd, "st"), 0, 0.6, "draw", dd + 0.1)
    # the marker rides the pen tip: same ease-out curve as the stroke
    keys = []
    for i in range(41):
        u = i / 40
        prog = 1 - (1 - u) ** 3
        p = bez(*ctrl, prog)
        p2, p1 = bez(*ctrl, min(prog + 0.01, 1)), bez(*ctrl, max(prog - 0.01, 0))
        ang = math.degrees(math.atan2(p2[0] - p1[0], -(p2[1] - p1[1])))
        keys.append([round(t_start + dd * u, 3), round(p[0], 1), round(p[1], 1), round(ang, 1)])
    rocket = kind in ("up", "wave")
    marker = (wicon("rocket", 120) if rocket
              else "<div style='width:34px;height:34px;border-radius:50%;background:#f3d98b;box-shadow:0 0 30px #d9b25a'></div>")
    S.items.append(f"<div class='el' data-t='{t_start}' data-d='0.3' data-a='move' data-k='{json.dumps(keys)}'>"
                   f"<div class='c'>{marker}</div></div>")
    S.sfx.append((t_start, "whoosh"))
    if d.get("end_text"):
        ex, ey = ctrl[3]
        vh, counts = value_html(d["end_text"], "val")
        S.add(vh, min(ex - 30, 840), max(ey - 130, 500), 0, max(t_end - S.beats[0] - 0.3, 0.2), "pop", 0.5, sfx="ding",
              extra="data-cnt='1.0'" if counts else "")
    tags = d.get("tags", [])[:3]
    for i, tg in enumerate(tags):
        u = (i + 1) / (len(tags) + 1)
        px, py = bez(*ctrl, u)
        S.add(tag(tg), min(max(px + 10, 260), 820), py + (80 if kind != "down" else -80),
              beat_of(i + 1, len(tags) + 1, len(S.beats)), 0.1, "pop", 0.4)


def L_steps(S, d, ctx):
    S.title(d["title"], d.get("_no"))
    items = d["steps"][:5]
    n = len(items)
    sw = 800 // n
    x0 = 140
    base = 1150
    hstep = 460 // n
    for i, text in enumerate(items):
        b = S.tb(text, i, n)
        h = hstep * (i + 1) + 80
        x = x0 + i * sw + sw // 2
        S.add(f"<div class='bar' style='width:{sw - 10}px;height:{h}px;border-radius:22px 22px 0 0;display:flex;align-items:flex-end;"
              f"justify-content:center;font-size:84px;font-weight:900;color:rgba(217,178,90,.45)'>{fix_persian(str(i + 1))}</div>",
              x, base, b, 0.0, "grow", 0.5, anchor="b", sfx="pop")
        S.add(pill(text, "xs"), x, base - h - 46, b, 0.25, "rise", 0.4, sfx=None)
    fx = x0 + (n - 1) * sw + sw // 2
    S.add(wicon("flag", 110), fx, base - (hstep * n + 80) - 150, len(S.beats) - 1, 0.5, "stamp", 0.55, sfx="ding", ink=True)


def L_bars(S, d, ctx):
    S.title(d["title"], d.get("_no"))
    bars = d["bars"][:4]
    n = len(bars)
    vmax = max([b["value"] for b in bars] + [1e-9])
    bw = 190 if n <= 3 else 160
    gap = 70 if n <= 3 else 50
    total = n * bw + (n - 1) * gap
    base = 1090
    for i, br in enumerate(bars):
        b = S.tb(br["label"], i, n)
        x = 540 - total // 2 + bw // 2 + i * (bw + gap)
        h = max(70, int(480 * br["value"] / vmax)) if vmax > 0 else 70
        fill = "background:linear-gradient(180deg,#f6e19a,#d9b25a)" if br.get("hot") else ""
        S.add(f"<div class='bar' style='width:{bw}px;height:{h}px;border-radius:26px 26px 0 0;{fill}'></div>",
              x, base, b, 0.0, "grow", 0.7, anchor="b", sfx="pop")
        if br.get("text"):
            vh, counts = value_html(br["text"], "val")
            S.add(vh, x, base - h - 56, b, 0.5, "pop", 0.4, sfx=None, extra="data-cnt='0.8'" if counts else "")
        S.add(pill(br["label"], "xs"), x, base + 48, b, 0.1, "rise", 0.4, sfx=None)
    S.svg(path_el(f"M120 {base} H960", 0, 0.6), 0, 0.0, "draw", 0.7)


def L_quote(S, d, ctx):
    S.title(d["title"], d.get("_no"))
    if d.get("icon"):
        S.add(wicon(d["icon"], 150), 540, 560, 0, 0.1, "stamp", 0.55, ink=True, fl=True)
    clean = fix_persian(strip_marks(d["text"]))
    lines = wrap_words(clean, 20)[:4]
    hw = [k["word"] for k in d.get("keys", [])]
    h = 90 + 108 * len(lines)
    cy = 880
    S.add(fbox(880, h), 540, cy, 0, 0.1, "fade", 0.5, sfx=None)
    words_el(S, clean, hw, 540, cy, "font-weight:800;font-size:66px;line-height:1.55;text-align:center", 20, base=0.3)
    if d.get("sub"):
        S.add(pill(d["sub"], "ol sm"), 540, cy + h // 2 + 80, 1 if len(S.beats) > 1 else 0,
              0.1 if len(S.beats) > 1 else 1.0, "flip", 0.5)


def _person(scale=1.0, hero=False):
    s = scale
    return (f"<svg width='{int(130 * s)}' height='{int(210 * s)}' viewBox='0 0 130 210' style='fill:{'rgba(217,178,90,.95)' if hero else 'rgba(245,239,226,.14)'};"
            f"stroke:#f5efe2;stroke-width:5;stroke-linejoin:round'><circle cx='65' cy='34' r='28'/>"
            f"<path d='M12 205 V120 Q12 80 50 76 H80 Q118 80 118 120 V205 Z'/></svg>")


def L_crowd(S, d, ctx):
    S.title(d["title"], d.get("_no"))
    if d.get("text"):
        lines = wrap_words(fix_persian(strip_marks(d["text"])), 22)[:3]
        h = 80 + 90 * len(lines)
        S.add(fbox(860, h), 540, 760, 0, 0.1, "fade", 0.5, sfx=None)
        S.add(f"<div class='quote' style='font-size:58px'>{'<br>'.join(html.escape(l) for l in lines)}</div>",
              540, 760, 0, 0.25, "rise", 0.5, sfx="pop")
    people = d["people"][:4]
    slots = {1: [830], 2: [250, 830], 3: [140, 320, 880], 4: [130, 310, 790, 950]}[len(people)]
    for i, pr in enumerate(people):
        b = S.tb(pr.get("label") or pr.get("tag"), i, len(people))
        hero = bool(pr.get("hero"))
        sc = 1.15 if hero else 0.85
        x = slots[i]
        S.add(_person(sc, hero), x, GROUND, b, 0.0, "pop", 0.45, anchor="b", sfx="pop", fixed=True)
        if pr.get("tag"):
            S.add(tag(pr["tag"]), x, GROUND - int(210 * sc) - 46, b, 0.3, "pop", 0.4, sfx=None, fixed=True)
        if pr.get("label"):
            S.add(f"<div class='txt' style='font-size:32px;opacity:.85'>{esc(pr['label'])}</div>", x, GROUND + 52, b, 0.2, "fade", 0.4, sfx=None, fixed=True)


def L_timeline(S, d, ctx):
    S.title(d["title"], d.get("_no"))
    pts = d["points"][:5]
    n = len(pts)
    xs = [930 - i * (780 // max(n - 1, 1)) for i in range(n)] if n > 1 else [540]
    y = 860
    S.svg(path_el(f"M960 {y} H{xs[-1] - 40}", 0, max(S.dur * 0.6, 1.5), "st"), 0, 0.2, "draw", max(S.dur * 0.6, 1.5) + 0.2)
    for i, p in enumerate(pts):
        b = S.tb(p["label"], i, n)
        S.add("<div class='badge' style='width:46px;height:46px;border-width:4px;background:#000'></div>", xs[i], y, b, 0.0, "pop", 0.4)
        above = (i % 2 == 0)
        ly = y - 100 if above else y + 100
        S.add(pill(p["label"], "xs"), xs[i], ly, b, 0.15, "rise", 0.45, sfx=None)
        if p.get("sub"):
            S.add(f"<div class='txt' style='font-size:32px;opacity:.8'>{esc(p['sub'])}</div>", xs[i], ly + (-62 if above else 62), b, 0.3, "fade", 0.4, sfx=None)


def L_loop(S, d, ctx):
    S.title(d["title"], d.get("_no"))
    nodes = d["nodes"][:4]
    n = len(nodes)
    cx, cy, R = 540, 820, 275
    angs = [-90 + i * 360 / n for i in range(n)]
    S.add(badge(d["icon"], 190), cx, cy, 0, 0.1, "pop", 0.5)
    for i, text in enumerate(nodes):
        b = S.tb(text, i, n)
        a = math.radians(angs[i])
        S.add(pill(text, "xs"), round(cx + R * math.cos(a)), round(cy + R * math.sin(a)), b, 0.0, "pop", 0.45)
        a1, a2 = math.radians(angs[i] + 24), math.radians(angs[(i + 1) % n] - 24 + (360 if n == 1 else 0) + (360 if (angs[(i + 1) % n] - 24) < angs[i] + 24 else 0))
        x1, y1 = cx + R * math.cos(a1), cy + R * math.sin(a1)
        x2, y2 = cx + R * math.cos(a2), cy + R * math.sin(a2)
        arc = f"M{x1:.0f} {y1:.0f} A{R} {R} 0 0 1 {x2:.0f} {y2:.0f}"
        t_arc = 0.35
        S.svg(path_el(arc, 0, 0.6), b, t_arc, "draw", 0.7)
        ang_t = math.degrees(a2) + 90
        tri = f"<polygon points='0,-17 15,13 -15,13' fill='#d9b25a' transform='translate({x2:.0f} {y2:.0f}) rotate({ang_t:.0f})'/>"
        S.svg(tri, b, t_arc + 0.5, "fade", 0.2)


def L_icon(S, d, ctx):
    S.title(d["title"], d.get("_no"))
    S.ripple(540, 790, 0, 0.12, 340, fixed=False)
    S.add(badge(d["icon"], 340), 540, 790, 0, 0.12, "stamp", 0.65, sfx="pop", ink=True, fl=True)
    if d.get("label"):
        S.add(pill(d["label"], "ol"), 540, 1040, 0, 0.45, "rise", 0.5, sfx=None)
    if d.get("sub"):
        S.add(f"<div class='txt' style='font-size:42px;opacity:.85'>{esc(d['sub'])}</div>", 540, 1130, 1 if len(S.beats) > 1 else 0,
              0.1 if len(S.beats) > 1 else 1.0, "fade", 0.5, sfx=None)


def L_example(S, d, ctx):
    """A concrete example on a taped paper note (dark ink), with a small icon badge on its corner."""
    S.title(d["title"], d.get("_no"))
    clean = fix_persian(strip_marks(d["text"]))
    lines = wrap_words(clean, 22)[:4]
    h = 120 + 92 * len(lines)
    cy = 840
    S.add(f"<div class='note' style='position:relative;width:860px;height:{h}px;transform:rotate(-1.4deg)'>"
          f"<div style='position:absolute;left:50%;top:-24px;width:190px;height:46px;margin-left:-95px;background:rgba(217,178,90,.7);"
          f"transform:rotate(2.5deg)'></div></div>", 540, cy, 0, 0.1, "drop", 0.55)
    words_el(S, clean, [k["word"] for k in d.get("keys", [])], 540, cy, "font-weight:800;font-size:58px;line-height:1.62;text-align:center;color:#16120b",
             22, base=0.35, dark=True)
    S.add(pill(d.get("label") or "مثال", "ol sm"), 800, cy - h // 2 - 8, 0, 0.3, "flip", 0.5, sfx=None)
    if d.get("icon"):
        S.add(badge(d["icon"], 150), 160, cy + h // 2 - 20, 0, 0.5, "stamp", 0.55, ink=True, fl=True)


def _arc(cx, cy, r, f):
    f = max(0.002, min(f, 0.998))
    a = 2 * math.pi * f
    return f"M{cx} {cy - r} A{r} {r} 0 {1 if f > 0.5 else 0} 1 {cx + r * math.sin(a):.1f} {cy - r * math.cos(a):.1f}"


def L_ring(S, d, ctx):
    """A percentage as a progress ring that fills while the number counts up."""
    S.title(d["title"], d.get("_no"))
    cx, cy, R = 540, 800, 190
    S.svg(f"<circle cx='{cx}' cy='{cy}' r='{R}' fill='none' stroke='rgba(217,178,90,.18)' stroke-width='30'/>", 0, 0.1, "fade", 0.5)
    dd = max(min(S.dur - 1.8, 2.4), 1.0)
    S.svg(f"<path class='dr' pathLength='1' d='{_arc(cx, cy, R, d['pct'] / 100)}' style='stroke:#f3d98b;stroke-width:30;fill:none;"
          f"stroke-linecap:round' data-dt='0' data-dd='{dd:.2f}'/>", 0, 0.35, "draw", dd + 0.1)
    vh, counts = value_html(d["text"], "big", fit=False)
    S.add(f"<div style='transform:scale(.68)'>{vh}</div>", cx, cy, 0, 0.35, "pop", 0.5, sfx="ding", extra=f"data-cnt='{dd:.1f}'" if counts else "")
    if d.get("label"):
        S.add(pill(d["label"], "sm"), cx, cy + R + 100, 1 if len(S.beats) > 1 else 0, 0.1 if len(S.beats) > 1 else 0.9, "flip", 0.5)
    if d.get("caption"):
        S.add(f"<div class='eyebrow' style='font-size:40px'>{esc(d['caption'])}</div>", cx, cy + R + 190, len(S.beats) - 1, 0.3, "rise", 0.5, sfx=None)


def L_iceberg(S, d, ctx):
    """The visible tip versus the hidden mass under the water line."""
    S.title(d["title"], d.get("_no"))
    wl = 700
    wave = "M60 700 " + " ".join("q20 -14 40 0 t40 0" for _ in range(12))
    S.svg(f"<rect x='60' y='{wl}' width='960' height='500' fill='rgba(217,178,90,.055)'/>", 0, 0.05, "fade", 0.6)
    S.svg(path_el(wave, 0, 0.9, "st"), 0, 0.1, "draw", 1.0)
    tip = "M430 700 L520 560 L565 605 L615 520 L690 700 Z"
    base = "M330 700 L750 700 L815 845 L700 1040 L560 1135 L425 1020 L300 850 Z"
    t_top = S.tb(d["top"], 0, 2)
    t_bot = S.tb(d["bottom"], 1, 2)
    S.svg(f"<path class='st dr' pathLength='1' d='{tip}' style='fill:rgba(245,239,226,.14)' data-dt='0' data-dd='0.8' data-fill='1'/>", t_top, 0, "draw", 1.0)
    S.add(pill(d["top"], "sm"), 830, 560, t_top, 0.3, "flip", 0.5)
    S.svg(f"<path class='st dr' pathLength='1' d='{base}' style='fill:rgba(217,178,90,.12)' data-dt='0' data-dd='1.1' data-fill='1'/>", t_bot, 0, "draw", 1.3)
    S.add(pill(d["bottom"], "ol sm"), 540, 770, t_bot, 0.35, "flip", 0.5)
    for k, it in enumerate(d.get("items", [])[:3]):
        S.add(f"<div class='txt' style='font-size:38px;color:#f3d98b'>{esc(it)}</div>", 540, 860 + k * 74, S.tb(it, k + 1, 4), 0.0, "rise", 0.45, sfx="pop")


def L_venn(S, d, ctx):
    """Two overlapping circles: what each has, and what they share in the middle."""
    S.title(d["title"], d.get("_no"))
    r, cy = 195, 820
    ta, tb_, tc = S.tb(d["a"], 0, 3), S.tb(d["b"], 1, 3), S.tb(d["both"], 2, 3)
    S.svg(f"<circle class='st dr' pathLength='1' cx='410' cy='{cy}' r='{r}' style='fill:rgba(245,239,226,.08)' data-dt='0' data-dd='0.9' data-fill='1'/>", ta, 0, "draw", 1.0)
    S.svg(f"<circle class='st dr' pathLength='1' cx='670' cy='{cy}' r='{r}' style='fill:rgba(217,178,90,.12)' data-dt='0' data-dd='0.9' data-fill='1'/>", tb_, 0, "draw", 1.0)
    S.add(f"<div class='txt' style='font-size:42px;width:200px;white-space:normal;font-weight:800'>{esc(d['a'])}</div>", 330, cy, ta, 0.4, "rise", 0.45)
    S.add(f"<div class='txt' style='font-size:42px;width:200px;white-space:normal;font-weight:800'>{esc(d['b'])}</div>", 750, cy, tb_, 0.4, "rise", 0.45)
    S.ripple(540, cy, tc, 0.0, 150, fixed=False)
    S.add(f"<div class='pill t2 xs fit' data-maxw='190' style='white-space:normal;text-align:center'>{esc(d['both'])}</div>", 540, cy, tc, 0.0, "stamp", 0.5, sfx="ding")


def L_pyramid(S, d, ctx):
    """Levels stacked into a pyramid (top = most special)."""
    S.title(d["title"], d.get("_no"))
    lv = d["levels"][:5]
    n = len(lv)
    h = min(130, 640 // n)
    top, k = 520, 430 / (n * h)
    for i, text in enumerate(lv):
        y0, y1 = top + i * h, top + (i + 1) * h - 8
        w0, w1 = max((y0 - top) * k, 0), (y1 - top) * k
        poly = f"M{540 - w0:.0f} {y0} L{540 + w0:.0f} {y0} L{540 + w1:.0f} {y1} L{540 - w1:.0f} {y1} Z"
        b = S.tb(text, i, n)
        S.svg(f"<path class='st dr' pathLength='1' d='{poly}' style='fill:rgba(217,178,90,{0.07 + 0.05 * i:.2f})' data-dt='0' data-dd='0.6' data-fill='1'/>",
              b, 0, "draw", 0.8, sfx="pop")
        S.add(f"<div class='txt fit' data-maxw='{int(w1 * 2 - 40)}' style='font-size:38px;font-weight:800'>{esc(text)}</div>",
              540, (y0 + y1) // 2, b, 0.25, "rise", 0.4, sfx=None)


def L_chat(S, d, ctx):
    """A short chat: bubbles on two sides, each preceded by a typing indicator."""
    S.title(d["title"], d.get("_no"))
    msgs = d["messages"][:5]
    y = 560
    for i, m in enumerate(msgs):
        lines = wrap_words(fix_persian(strip_marks(m["text"])), 24)[:3]
        h = 56 + 54 * len(lines)
        mine = m.get("who") == "me"
        x = 410 if mine else 670
        t = S.tb(m["text"], i, len(msgs))
        yc = y + h // 2
        dots = (f"<div class='note' style='padding:6px 26px 0;border-radius:30px;font-size:46px;font-weight:900;letter-spacing:6px'>···</div>")
        S.add(dots, x, yc, float(max(S.t(t) - 0.5, 0.05)), 0.0, "pop", 0.3, sfx=None, end=S.t(t))
        style = ("background:rgba(217,178,90,.16);border:2px solid #d9b25a;color:#f5efe2;border-radius:30px 30px 6px 30px" if mine
                 else "background:linear-gradient(180deg,#f4ebd8,#e6d9bb);color:#16120b;border-radius:30px 30px 30px 6px")
        S.add(f"<div style='width:600px;padding:22px 34px;box-sizing:border-box;font-weight:700;font-size:40px;line-height:1.55;"
              f"white-space:normal;text-align:right;{style}'>{'<br>'.join(html.escape(l) for l in lines)}</div>", x, yc, t, 0.0, "rise", 0.4, sfx="pop")
        y += h + 26


def L_calendar(S, d, ctx):
    """A month grid that fills with gold day by day: the 'streak' of consistency (red X = a missed day)."""
    S.title(d["title"], d.get("_no"))
    total = min(d["total"], 35)
    done = min(d["done"], total)
    miss = set(d.get("miss", []))
    cols, cell, gap = 7, 104, 12
    rows = math.ceil(total / cols)
    x0 = 540 - (cols * (cell + gap) - gap) / 2
    y0 = 560
    base = "".join(f"<rect x='{x0 + (cols - 1 - c) * (cell + gap):.0f}' y='{y0 + r * (cell + gap)}' width='{cell}' height='{cell}' rx='14' fill='none' "
                   f"stroke='rgba(217,178,90,.35)' stroke-width='2'/>" for k in range(total) for r, c in [divmod(k, cols)])
    S.svg(base, 0, 0.1, "fade", 0.6)
    t_start = S.t(0, 0.6)
    t_end = max(S.dur - 1.6, t_start + 1.5)
    for k in range(total):
        r, c = divmod(k, cols)
        x = x0 + cell / 2 + (cols - 1 - c) * (cell + gap)
        y = y0 + cell / 2 + r * (cell + gap)
        t = t_start + (t_end - t_start) * k / max(total - 1, 1)
        if k < done and (k + 1) not in miss:
            inner = (f"<div style='width:{cell}px;height:{cell}px;border-radius:14px;background:linear-gradient(180deg,#f6e19a,#d9b25a);"
                     f"display:flex;align-items:center;justify-content:center;font-weight:900;font-size:44px;color:#16120b'>{fix_persian(str(k + 1))}</div>")
            S.add(inner, x, y, float(t), 0.0, "pop", 0.3, sfx="pop" if k % 4 == 0 else None)
        elif (k + 1) in miss:
            S.add(f"<div style='width:{cell}px;height:{cell}px;border-radius:14px;border:2px solid #e0634a;display:flex;align-items:center;"
                  f"justify-content:center'>{mark_svg('cross', 54)}</div>", x, y, float(t), 0.0, "stamp", 0.35, sfx=None)
    if d.get("caption"):
        S.add(pill(d["caption"], "sm"), 540, y0 + rows * (cell + gap) + 70, float(t_end), 0.0, "flip", 0.5, sfx="ding")


def L_spectrum(S, d, ctx):
    """A spectrum between two poles; a gold pin slides to where the truth (or you) sits."""
    S.title(d["title"], d.get("_no"))
    y, xl, xr = 860, 160, 920
    S.svg(path_el(f"M{xl} {y} H{xr}", 0, 0.9) + "".join(f"<path class='st' d='M{xl + (xr - xl) * q / 4:.0f} {y - 18} V{y + 18}'/>" for q in range(5)),
          0, 0.1, "draw", 1.0)
    S.add(pill(d["left"], "sm"), xl + 40, y + 100, S.tb(d["left"], 0, 2), 0.0, "flip", 0.45)
    S.add(pill(d["right"], "sm"), xr - 40, y + 100, S.tb(d["right"], 1, 2), 0.0, "flip", 0.45)
    x_end = xl + (xr - xl) * d["pos"]
    t0 = S.t(len(S.beats) // 2 if len(S.beats) > 1 else 0, 0.3)
    keys = []
    for i in range(21):
        u = i / 20
        e = 1 - (1 - u) ** 3
        keys.append([round(t0 + 1.4 * u, 3), round(540 + (x_end - 540) * e, 1), y - 62, 0])
    pin = ("<svg width='76' height='110' viewBox='0 0 76 110'><circle cx='38' cy='38' r='28' fill='#f3d98b' stroke='#16120b' stroke-width='5'/>"
           "<path d='M38 66 L38 104' stroke='#f3d98b' stroke-width='7' stroke-linecap='round'/></svg>")
    S.items.append(f"<div class='el' data-t='{t0}' data-d='0.3' data-a='move' data-k='{json.dumps(keys)}'><div class='c'>{pin}</div></div>")
    S.sfx.append((t0, "whoosh"))
    if d.get("label"):
        S.add(f"<div class='tag'>{esc(d['label'])}</div>", x_end, y - 190, float(t0 + 1.4), 0.0, "stamp", 0.45, sfx="ding")


LAYOUTS = {"hook": L_hook, "outro": L_outro, "compare": L_compare, "checklist": L_checklist, "bigstat": L_bigstat,
           "graph": L_graph, "steps": L_steps, "bars": L_bars, "quote": L_quote, "crowd": L_crowd,
           "timeline": L_timeline, "loop": L_loop, "icon": L_icon, "example": L_example, "ring": L_ring, "iceberg": L_iceberg, "venn": L_venn,
           "pyramid": L_pyramid, "chat": L_chat, "calendar": L_calendar, "spectrum": L_spectrum}


# ------------------------------------------------------------------ storyboard: validation + local fallback director
CURVES = ("up", "flat", "down", "wave")
MARKS_OK = ("check", "cross", "none")
STOP_START = {"و", "اما", "ولی", "پس", "که", "این", "آن", "یک", "برای", "چون", "اگر", "هر", "همه", "ما", "تو", "من",
              "آیا", "وقتی", "ولی", "یعنی", "حالا", "خب", "بعد"}
MIN_DUR = {"calendar": 5.0, "chat": 4.2, "ring": 3.6, "iceberg": 4.2, "spectrum": 3.8, "pyramid": 3.8, "venn": 3.4, "example": 3.4, "hook": 2.4, "outro": 4.2, "graph": 5.2, "timeline": 4.2, "loop": 4.2, "steps": 3.6, "bigstat": 3.2,
           "compare": 3.2, "checklist": 3.4, "bars": 3.4, "crowd": 3.2}


def _s(v, n=60):
    return clip(fix_persian(strip_marks(str(v))), n) if v not in (None, "") else ""


def _num(v):
    m = _NUM_RE.match(fix_persian(str(v or "")).translate(_TO_EN).replace("٬", ","))
    if not m:
        return None
    try:
        return float(m.group(2).replace(",", ""))
    except ValueError:
        return None


def _icon(v):
    v = str(v or "").strip().lower()
    return v if v in ICONS else None


def sentences(text):
    parts = re.split(r"(?<=[.!؟?…])\s+", " ".join(str(text).split()))
    return [p.strip() for p in parts if p.strip()]


def _norm_scene(sc):
    """One raw scene dict (from the AI director or from heuristic_story) -> validated scene or None."""
    if not isinstance(sc, dict):
        return None
    data = dict(sc.get("data") or {})
    for k, v in sc.items():                              # tolerate fields written beside "data"
        if k not in ("data", "say", "layout", "title", "pose") and k not in data:
            data[k] = v
    say = sc.get("say") or sc.get("narration") or sc.get("text") or []
    if isinstance(say, str):
        say = sentences(say)
    say = [fix_persian(str(x)).strip() for x in say if str(x).strip()]
    say = [x if re.search(r"[.!؟?…]$", x) else x.rstrip("،,؛;:") + "." for x in say]
    if not say:
        return None
    layout = str(sc.get("layout") or "icon").strip().lower()
    if layout not in LAYOUTS or layout in ("hook", "outro"):
        layout = "icon"
    title = _s(sc.get("title"), 34)
    d = {"title": title}

    if layout == "compare":
        items = [{"label": _s(i.get("label"), 24), "value": _s(i.get("value"), 22), "icon": _icon(i.get("icon"))}
                 for i in (data.get("items") or []) if isinstance(i, dict) and i.get("label")]
        if items:
            d["items"] = items[:3]
        else:
            layout = "icon"
    elif layout == "checklist":
        rows = []
        for r in data.get("rows") or []:
            if isinstance(r, str):
                r = {"text": r}
            if isinstance(r, dict) and r.get("text"):
                mk = str(r.get("mark", "check")).lower()
                rows.append({"text": _s(r["text"], 30), "mark": mk if mk in MARKS_OK else "check"})
        if len(rows) >= 2:
            d["rows"], d["heading"] = rows[:5], _s(data.get("heading"), 30)
        else:
            layout = "icon"
    elif layout == "bigstat":
        if data.get("value") not in (None, ""):
            d.update(value=_s(data["value"], 26), caption=_s(data.get("caption"), 34), icon=_icon(data.get("icon")))
        else:
            layout = "icon"
    elif layout == "graph":
        curve = str(data.get("curve", "up")).lower()
        d.update(curve=curve if curve in CURVES else "up", end_text=_s(data.get("end_text"), 20),
                 x_label=_s(data.get("x_label"), 16), y_label=_s(data.get("y_label"), 16),
                 tags=[_s(t, 18) for t in (data.get("tags") or []) if t][:3])
    elif layout == "steps":
        steps = [_s(x if isinstance(x, str) else (x or {}).get("text", ""), 22) for x in (data.get("steps") or [])]
        steps = [x for x in steps if x]
        if len(steps) >= 2:
            d["steps"] = steps[:5]
        else:
            layout = "icon"
    elif layout == "bars":
        bars = []
        for b in data.get("bars") or []:
            if not isinstance(b, dict) or not b.get("label"):
                continue
            val = b.get("value")
            val = _num(b.get("text")) if val in (None, "") else _num(val)
            if val is None:
                continue
            bars.append({"label": _s(b["label"], 18), "value": abs(val), "text": _s(b.get("text"), 14), "hot": bool(b.get("hot"))})
        if len(bars) >= 2:
            d["bars"] = bars[:4]
        else:
            layout = "icon"
    elif layout == "quote":
        d.update(text=_s(data.get("text") or say[0], 90), sub=_s(data.get("sub"), 30), icon=_icon(data.get("icon")))
    elif layout == "crowd":
        people = [{"tag": _s(p.get("tag"), 16), "label": _s(p.get("label"), 16), "hero": bool(p.get("hero"))}
                  for p in (data.get("people") or []) if isinstance(p, dict)]
        if people:
            d.update(people=people[:4], text=_s(data.get("text"), 70))
        else:
            layout = "icon"
    elif layout == "timeline":
        pts = [{"label": _s(p.get("label"), 16), "sub": _s(p.get("sub"), 18)}
               for p in (data.get("points") or []) if isinstance(p, dict) and p.get("label")]
        if len(pts) >= 2:
            d["points"] = pts[:5]
        else:
            layout = "icon"
    elif layout == "loop":
        nodes = [_s(x if isinstance(x, str) else (x or {}).get("text", ""), 16) for x in (data.get("nodes") or [])]
        nodes = [x for x in nodes if x]
        if len(nodes) >= 2:
            d.update(nodes=nodes[:4], icon=_icon(data.get("icon")))
        else:
            layout = "icon"
    elif layout == "ring":
        n_ = _num(data.get("value"))
        if n_ is not None and 0 <= n_ <= 100:
            d.update(pct=n_, text=fix_persian(f"{n_:g}") + "٪", label=_s(data.get("label"), 26), caption=_s(data.get("caption"), 40))
        else:
            layout = "icon"
    elif layout == "iceberg":
        if data.get("top") and data.get("bottom"):
            d.update(top=_s(data["top"], 20), bottom=_s(data["bottom"], 22),
                     items=[_s(x, 22) for x in (data.get("items") or []) if x][:3])
        else:
            layout = "icon"
    elif layout == "venn":
        if data.get("a") and data.get("b") and data.get("both"):
            d.update(a=_s(data["a"], 14), b=_s(data["b"], 14), both=_s(data["both"], 12))
        else:
            layout = "icon"
    elif layout == "pyramid":
        lv = [_s(x if isinstance(x, str) else (x or {}).get("text", ""), 18) for x in (data.get("levels") or [])]
        lv = [x for x in lv if x]
        if len(lv) >= 2:
            d["levels"] = lv[:5]
        else:
            layout = "icon"
    elif layout == "chat":
        ms = [{"who": "me" if str(m.get("who", "")).lower() in ("me", "من") else "other", "text": _s(m.get("text"), 70)}
              for m in (data.get("messages") or []) if isinstance(m, dict) and m.get("text")]
        if len(ms) >= 2:
            d["messages"] = ms[:5]
        else:
            layout = "icon"
    elif layout == "calendar":
        tot, dn = _num(data.get("total")), _num(data.get("done"))
        if tot and dn is not None and 7 <= tot <= 35:
            d.update(total=int(tot), done=int(dn), caption=_s(data.get("caption"), 30),
                     miss=[int(x) for x in (data.get("miss") or []) if str(x).isdigit()][:6])
        else:
            layout = "icon"
    elif layout == "spectrum":
        pos = _num(data.get("pos"))
        if data.get("left") and data.get("right") and pos is not None:
            d.update(left=_s(data["left"], 14), right=_s(data["right"], 14), pos=min(max(pos / 100 if pos > 1 else pos, 0.05), 0.95),
                     label=_s(data.get("label"), 18))
        else:
            layout = "icon"
    elif layout == "example":
        if data.get("text"):
            d.update(text=_s(data["text"], 110), label=_s(data.get("label"), 14) or "مثال", icon=_icon(data.get("icon")))
        else:
            layout = "icon"
    if layout == "icon":
        d.update(icon=_icon(data.get("icon")), label=_s(data.get("label") or d.get("title"), 26), sub=_s(data.get("sub"), 50))
        if d["label"] == d["title"]:
            d["label"] = ""
    joined = norm(" ".join(say))
    keys = []
    for k in (sc.get("keys") or data.get("keys") or []):
        k = {"word": k} if isinstance(k, str) else k
        if isinstance(k, dict) and k.get("word"):
            word = _s(k["word"], 22)
            first = next((t for t in re.split(r"\s+", norm(word)) if len(t) >= 3), norm(word))
            if first and first in joined and norm(word) not in {norm(x["word"]) for x in keys}:
                keys.append({"word": word, "icon": _icon(k.get("icon"))})
    keys = keys[:3] or auto_keys(say)
    d["keys"] = keys
    return {"layout": layout, "title": title or _title_of(" ".join(say)), "say": say,
            "pose": pose_name(sc.get("pose"), layout), "keys": keys,
            "poses": [pose_name(p, layout) for p in (sc.get("poses") or [])][:6], "d": d}


def normalize_story(raw):
    """Raw storyboard dict -> {'hook','tag','scenes':[hook, ..., outro]} with every scene validated.
    Schema (what bot.py asks the AI for):
      {"hook": "...", "tag": "...", "scenes": [{"layout": "...", "title": "...", "say": ["sentence", ...],
        "pose": "...", "data": {...layout fields...}}]}
    """
    raw = raw if isinstance(raw, dict) else {}
    hook = _s(raw.get("hook"), 110)
    scenes = [s for s in (_norm_scene(x) for x in raw.get("scenes") or []) if s]
    if not scenes:
        raise ValueError("storyboard has no usable scenes")
    if not hook:
        hook = clip(re.split(r"[.؟?!]", scenes[0]["say"][0])[0], 80)
    seed = int(hashlib.md5(hook.encode()).hexdigest(), 16)
    first = {"layout": "hook", "title": "", "say": [hook], "pose": pose_name(raw.get("hook_pose"), "hook"), "poses": [], "keys": [],
             "d": {"text": hook, "hl": _s(raw.get("hl"), 20), "teaser": _s(raw.get("teaser"), 34) or TEASERS[seed % len(TEASERS)]}}
    last = {"layout": "outro", "title": "", "say": [CTA_SPEECH] if CTA_SPEECH else ["."], "pose": "love", "poses": [], "keys": [],
            "d": {"text": SLOGAN, "lesson": _s(raw.get("lesson"), 90), "question": _s(raw.get("question"), 60) or ASK_DEFAULT}}
    return {"hook": hook, "tag": _s(raw.get("tag"), 20) or "آموزشی", "scenes": [first] + scenes + [last]}


def story_text(story):
    """All narration of a storyboard as plain text (used for caption, word counts)."""
    return "\n".join(" ".join(s["say"]) for s in story["scenes"][1:-1])


KEY_STOP = STOP_START | {"می", "هم", "را", "با", "در", "به", "از", "که", "این", "آن", "است", "شد", "بود", "دارد", "دارند",
                         "خیلی", "فقط", "هیچ", "چه", "چرا", "چون", "هر", "بعد", "پس", "وقتی", "اگر", "ولی", "اما", "یا", "تا",
                         "بی", "همین", "همان", "باید", "نیز", "ولی", "برای", "دفعه", "بار", "روی", "زیر", "مثل", "نه", "بله",
                         "حدود", "بجای", "بهجای", "بیشتر", "کمتر", "خودشان", "خودش", "دوباره", "یادت", "بقیه", "بعد"}
_FA_WORD = re.compile(r"[\u0600-\u06FF\u200c]{3,}")


def auto_keys(say, limit=3):
    """Key words of the narration (one per sentence): the word whose meaning matches an icon best."""
    out, seen = [], set()
    for sent in say:
        best = None
        for tok in _FA_WORD.findall(strip_marks(sent)):
            n_ = norm(tok)
            if n_ in KEY_STOP or n_ in seen:
                continue
            ranked = rank_icons(tok)
            if ranked and ranked[0][1] >= 1.5 and (best is None or ranked[0][1] > best[0]):
                best = (ranked[0][1], tok)
        if best:
            out.append({"word": best[1], "icon": None})
            seen.add(norm(best[1]))
        if len(out) >= limit:
            break
    return out


def _title_of(text):
    """2-3 word title: the strongest key words of the text, else its first content words."""
    pick = [t for t in _FA_WORD.findall(strip_marks(text)) if norm(t) not in KEY_STOP]
    words, seen = [], set()
    for k in auto_keys([text], 1) + [{"word": t} for t in pick]:
        n_ = norm(k["word"])
        if n_ not in seen and len(words) < 2:
            words.append(k["word"])
            seen.add(n_)
    return clip(" ".join(words), 26)


_UNITS = "درصد|٪|%|تومان|دلار|یورو|میلیون|میلیارد|هزار|ساعت|روز|ماه|سال|برابر|نفر|بار|دقیقه|متر|کیلو|کیلومتر|درجه|قلب|نورون|ثانیه|هفته"


def heuristic_scene(sents, idx=0, prev=None):
    """Local director for ONE scene (used when the AI plan for that scene is missing or invalid)."""
    plain = fix_persian(strip_marks(" ".join(sents)))
    title = _title_of(plain)
    keys = auto_keys(sents)
    layout, data = None, {}
    m = re.search(rf"(?<![\w])([\d۰-۹][\d۰-۹٬,.٫]*)\s*({_UNITS})?", plain)
    if m and (m.group(2) or len(re.sub(r"\D", "", m.group(1).translate(_TO_EN))) >= 2):
        layout = "bigstat"
        data = {"value": (m.group(1) + (" " + m.group(2) if m.group(2) else "")).strip(), "caption": title}
    elif "؟" in plain or "?" in plain:
        q = next((s for s in sents if "؟" in s or "?" in s), sents[0])
        layout, data = "quote", {"text": clip(" ".join(fix_persian(strip_marks(q)).split()[:9]), 60)}
    else:
        cycle = ("icon", "quote", "icon", "steps")
        pick = cycle[idx % len(cycle)]
        parts = [x.strip() for x in re.split(r"[،,]", sents[0]) if len(x.strip()) > 2]
        if pick == "steps" and len(parts) >= 3:
            layout, data = "steps", {"steps": [clip(" ".join(x.split()[:3]), 22) for x in parts[:4]]}
        elif pick == "quote":
            short = min(sents, key=lambda s: len(s))
            layout, data = "quote", {"text": clip(" ".join(fix_persian(strip_marks(short)).split()[:9]), 60)}
        else:
            layout, data = "icon", {"label": keys[0]["word"] if keys else title}
    if layout == prev and layout not in ("icon",):
        layout, data = "icon", {"label": keys[0]["word"] if keys else title}
    return {"layout": layout, "title": title, "say": sents, "keys": keys, "data": data}


def split_scenes(text, max_sent=3, max_words=38):
    """Author's text -> list of scenes, each a list of sentences. The text itself is never changed."""
    groups = []
    for para in [p for p in re.split(r"\n\s*\n|\n", text.strip()) if p.strip() and not p.strip().startswith("#")]:
        cur = []
        for s in sentences(para):
            if cur and (len(cur) >= max_sent or sum(len(x.split()) for x in cur) + len(s.split()) > max_words):
                groups.append(cur)
                cur = []
            cur.append(s)
        if cur:
            if groups and sum(len(x.split()) for x in cur) < 7 and sum(len(x.split()) for x in groups[-1]) + sum(len(x.split()) for x in cur) <= max_words:
                groups[-1] += cur            # a very short paragraph rides along with the previous scene
            else:
                groups.append(cur)
    return groups


def _digits_of(s):
    return set(re.findall(r"\d+", str(s).translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))))


TOOLKITS = (   # every reel is given one of these sets of scene tools, so reels differ from the first to the last scene
    ("bigstat", "example", "timeline", "loop", "chat", "pyramid", "quote", "icon"),
    ("ring", "iceberg", "steps", "crowd", "spectrum", "quote", "icon", "example"),
    ("calendar", "venn", "bars", "example", "bigstat", "checklist", "icon", "quote"),
    ("chat", "spectrum", "timeline", "ring", "quote", "compare", "example", "icon"),
    ("iceberg", "pyramid", "calendar", "crowd", "steps", "icon", "bigstat", "venn"),
    ("venn", "loop", "ring", "chat", "checklist", "graph", "quote", "icon"),
)
LAYOUT_CAP = {"graph": 1, "compare": 1, "checklist": 1, "bars": 1}     # at most this many scenes per reel (others: 2)


def pick_toolkit(seed_text):
    return list(TOOLKITS[int(hashlib.md5(seed_text.encode()).hexdigest(), 16) % len(TOOLKITS)])


def build_story(groups, plan=None, hook="", hl="", tag="", allowed=None):
    """groups (made by split_scenes) + the AI's visual plan -> storyboard. The narration always comes from `groups`,
    so no word can be lost; a scene whose AI plan is missing or invalid gets the local director instead.
    Returns (story, number of scenes that use the AI plan)."""
    plan = plan if isinstance(plan, dict) else {}
    planned = {}
    for k, sc in enumerate(plan.get("scenes") or []):
        if isinstance(sc, dict):
            i = sc.get("i")
            planned[int(i) if str(i).isdigit() else k + 1] = sc
    allowed = {str(n) for n in range(0, 11)}
    for g in groups:
        allowed |= _digits_of(" ".join(g))
    scenes, prev, used_ai, count = [], None, 0, {}
    allowed = set(allowed or LAYOUTS) | {"icon"}
    for k, g in enumerate(groups, start=1):
        raw, sc = None, planned.get(k)
        if sc:
            cand = {"layout": sc.get("layout"), "title": sc.get("title"), "say": g, "pose": sc.get("pose"),
                    "poses": sc.get("poses"), "keys": sc.get("keys"), "data": sc.get("data") or {}}
            check = {k: v for k, v in cand["data"].items() if k != "bars"} if isinstance(cand["data"], dict) else {}
            check["bar_texts"] = [b.get("text", "") for b in (cand["data"].get("bars") or []) if isinstance(b, dict)] \
                if isinstance(cand["data"], dict) else []
            ok_digits = _digits_of(json.dumps([cand["title"], check], ensure_ascii=False)) <= allowed
            n_ = _norm_scene(cand) if ok_digits else None
            ly = n_["layout"] if n_ else None
            if (n_ and ly == str(cand["layout"]).strip().lower() and not (ly == prev and ly != "icon") and ly in allowed
                    and count.get(ly, 0) < LAYOUT_CAP.get(ly, 2)):
                raw, used_ai = cand, used_ai + 1
        if raw is None:
            raw = heuristic_scene(g, k - 1, prev)
            if raw["layout"] not in allowed or count.get(raw["layout"], 0) >= LAYOUT_CAP.get(raw["layout"], 2):
                keys_ = raw.get("keys") or []
                raw = {"layout": "icon", "title": raw["title"], "say": g, "keys": keys_,
                       "data": {"label": keys_[0]["word"] if keys_ else raw["title"]}}
        prev = raw["layout"]
        count[prev] = count.get(prev, 0) + 1
        scenes.append(raw)
    lesson = _s((plan or {}).get("lesson"), 90)
    if not lesson and groups:                       # no AI lesson: the closing sentence of the text becomes the lesson
        last = fix_persian(strip_marks(groups[-1][-1])).strip(" .!؟?")
        clauses = [c.strip() for c in re.split(r"[،,؛]", last) if c.strip()]
        pick = clauses[-1] if clauses and len(clauses[-1].split()) >= 4 else last
        lesson = clip(" ".join(pick.split()[:12]), 90)
    question = _s((plan or {}).get("question"), 60) or ASK_DEFAULT
    return {"hook": hook, "hl": hl, "tag": tag or "آموزشی", "lesson": lesson, "question": question,
            "teaser": _s((plan or {}).get("teaser"), 34), "hook_pose": (plan or {}).get("hook_pose"), "scenes": scenes}, used_ai


def heuristic_story(text, hook=""):
    """Offline director for a whole text (all scenes local)."""
    groups = split_scenes(text)
    if not hook and groups:
        first = groups[0][0]
        hook = clip(re.split(r"[.؟?!]", first)[0], 80)
        if len(groups[0]) > 1:                  # the hook is spoken on its own: do not repeat it in scene 1
            groups[0] = groups[0][1:]
    return build_story(groups, None, hook)[0]


# ------------------------------------------------------------------ icons: meaning-based, unique inside a video
def _history_path():
    base = os.environ.get("REEL_HISTORY_DIR")
    return Path(base) / "wolf_icon_history.json" if base else None


def _load_recent():
    p = _history_path()
    try:
        runs = json.loads(p.read_text(encoding="utf-8")).get("runs", [])
    except Exception:
        runs = []
    recent = {}
    for run in runs[-4:]:
        for k in run:
            recent[k] = recent.get(k, 0) + 1
    return runs, recent


def assign_icons(story):
    """Fill every missing icon by the meaning of its own text (never repeated inside one video)."""
    runs, recent = _load_recent()
    slots, reserved = [], set()
    for sc in story["scenes"]:
        d, ly = sc["d"], sc["layout"]
        ctxt = " ".join(sc["say"])
        if ly == "compare":
            for it in d["items"]:
                (reserved.add(it["icon"]) if it.get("icon") else slots.append((it, it["label"] + " " + it.get("value", ""), ctxt)))
        elif ly in ("icon", "loop"):
            (reserved.add(d["icon"]) if d.get("icon") else slots.append((d, (d.get("label") or sc["title"] or ctxt), ctxt)))
        if ly not in ("hook", "outro", "crowd"):
            for k in sc.get("keys", []):
                (reserved.add(k["icon"]) if k.get("icon") else slots.append((k, k["word"], ctxt)))
    kinds = assign_unique_icon_kinds([(t, c) for _, t, c in slots], reserved=reserved, recent=recent)
    for (holder, _, _), kind in zip(slots, kinds):
        holder["icon"] = kind
    used = sorted(reserved | set(kinds))
    p = _history_path()
    if p:
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({"runs": (runs + [used])[-4:]}), encoding="utf-8")
        except OSError:
            pass


# ------------------------------------------------------------------ voice for the whole reel (ONE request)
async def prepare_voice(per_scene):
    """per_scene: list (scene index) of sentence lists. Fills _VOICE_PARTS[(scene, sentence)]."""
    _VOICE_PARTS.clear()
    items = []
    for idx, chunks in enumerate(per_scene):
        for j, ch in enumerate(chunks):
            sp = tts_safe_text(speakable(ch))
            if sp:
                items.append((idx, j, sp))
    if not items:
        return
    kinds, text = [], ""
    for n_, (idx, j, sp) in enumerate(items):
        text += sp
        nxt = items[n_ + 1] if n_ + 1 < len(items) else None
        if nxt is None:
            kinds.append(1.0)
        elif nxt[0] != idx:
            kinds.append(1.0)
            text += "\n\n"
        elif sp.rstrip()[-1:] in ".؟?!…":
            kinds.append(1.0)
            text += "\n"
        elif sp.rstrip()[-1:] in "،,؛;:":
            kinds.append(0.5)
            text += " "
        else:
            kinds.append(0.0)
            text += " "
    wav = await synth(text)
    parts = split_narration(wav, [sp for _, _, sp in items], kinds)
    for (idx, j, _), part in zip(items, parts):
        _VOICE_PARTS[(idx, j)] = part


# ------------------------------------------------------------------ scene page
def _png_size(path):
    with open(path, "rb") as f:
        head = f.read(24)
    return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")


def voiced_profile(path):
    """Voiced intervals (seconds from the start of the file) of a narration chunk: lets text appear on the real word timing."""
    try:
        s, rate = _wav_samples(Path(path).read_bytes())
        env = _envelope_db(s, rate, 0.01)
    except Exception:
        return None
    if not env:
        return None
    thr = max(env) - 34
    runs, i, n = [], 0, len(env)
    while i < n:
        if env[i] > thr:
            j = i
            while j < n and env[j] > thr:
                j += 1
            runs.append([i, j])
            i = j
        else:
            i += 1
    merged = []
    for a, b_ in runs:
        if merged and a - merged[-1][1] < 9:             # gaps shorter than 90 ms are not pauses
            merged[-1][1] = b_
        else:
            merged.append([a, b_])
    return [(a * 0.01, b_ * 0.01) for a, b_ in merged] or None


def add_fill(S, sc, meta, dur):
    """Keeps the screen alive: a huge ghost icon + two ghost words behind the diagram, and a page-progress strip on top."""
    ly = sc["layout"]
    if ly in ("hook", "outro"):
        return
    icon = next((k["icon"] for k in sc.get("keys", []) if k.get("icon")), None) or sc["d"].get("icon") or "spark"
    big = wicon(icon, 760).replace("<svg class='ico'", "<svg class='ico' style='stroke-width:1.5'", 1)
    S.zone.insert(0, f"<div class='el' data-t='0' data-d='1.4' data-a='ghost' data-o='0.085' style='left:540px;top:860px'>"
                     f"<div class='c'>{big}</div></div>")
    text = norm(" ".join(sc["say"]))
    seen, words = set(), []
    for w in sorted(_FA_WORD.findall(strip_marks(" ".join(sc["say"]))), key=len, reverse=True):
        if norm(w) not in KEY_STOP and norm(w) not in seen and 4 <= len(w) <= 11:
            seen.add(norm(w))
            words.append(w)
        if len(words) >= 2:
            break
    for k, w in enumerate(words):
        S.zone.insert(1, f"<div class='el' data-t='{0.2 + 0.4 * k}' data-d='1.2' data-a='drift' data-o='0.075' data-ph='{k * 2.1}' "
                         f"data-rot='{(-5, 4)[k % 2]}' style='left:{(280, 800)[k % 2]}px;top:{(560, 1120)[k % 2]}px'>"
                         f"<div class='c ghostw fit' data-maxw='700'>{html.escape(w)}</div></div>")
    idx, total = meta.get("idx"), meta.get("total")
    if idx and total:                                   # progress strip: one segment per content scene (right to left)
        w = (780 - (total - 1) * 10) / total
        base, cur = [], ""
        for k in range(1, total + 1):
            xr = 930 - (k - 1) * (w + 10)
            xl = xr - w
            seg = f"M{xr:.1f} 214 H{xl:.1f}"
            if k < idx:
                base.append(f"<path d='{seg}' stroke='#d9b25a' stroke-opacity='.85' stroke-width='5' stroke-linecap='round' fill='none'/>")
            else:
                base.append(f"<path d='{seg}' stroke='#d9b25a' stroke-opacity='.22' stroke-width='5' stroke-linecap='round' fill='none'/>")
            if k == idx:
                cur = (f"<path class='dr' pathLength='1' d='{seg}' stroke='#f3d98b' stroke-width='5' stroke-linecap='round' fill='none' "
                       f"data-dt='0' data-dd='{max(dur - 0.5, 1):.2f}'/>")
        S.fixed.append(f"<svg class='full' viewBox='0 0 {W} {H}'>{''.join(base)}</svg>")
        S.fixed.append(f"<div class='el' data-t='0.05' data-d='{max(dur - 0.3, 1):.2f}' data-a='draw'><svg class='full' viewBox='0 0 {W} {H}'>{cur}</svg></div>")


def auto_poses(sc, n_beats):
    """Wolf reacts to the sentence he hears: question -> think, exclamation / number -> shock, closing line -> thumbs."""
    out = []
    for k, s in enumerate(sc["say"][1:n_beats], start=1):
        s = strip_marks(s)
        if "؟" in s or "?" in s:
            out.append("think")
        elif "!" in s:
            out.append("shock")
        elif re.search(r"[\d۰-۹]", s):
            out.append("shock" if sc["pose"] != "shock" else "present")
        elif k == len(sc["say"]) - 1 and re.search(r"(^|\s)(پس|بنابراین|نتیجه|خلاصه)", s):
            out.append("thumbs")
        else:
            out.append(sc["pose"])
    return out


def scene_page(i, sc, beats, dur, prev, wolf_files, pose_dims, font_head, font_css, sub_texts, narr, meta=None):
    """HTML of one scene + its sound events. prev = (last pose, last wolf x) of the previous scene or None."""
    meta = meta or {}
    STYLE["v"], STYLE["lv"] = meta.get("v", 0), meta.get("lv", 0)
    S = Stage(beats, dur, narr)
    LAYOUTS[sc["layout"]](S, dict(sc["d"], title=sc.get("title", ""), keys=sc.get("keys", []), _no=meta.get("no", ""),
                                  no=meta.get("serial", ""), _hv=meta.get("hv", 0)), None)
    add_fill(S, sc, meta, dur)

    wx = LAYOUT_WOLF_X.get(sc["layout"], 540)
    if sc["layout"] not in ("hook", "outro", "crowd"):
        add_keys(S, sc.get("keys"), wx)
    flip = "1" if wx > 540 else "0"
    seq = [(sc["pose"], 0.0)]
    extra = list(sc.get("poses") or []) or auto_poses(sc, len(beats))
    for k, p in enumerate(extra):
        if k + 1 < len(beats) and p != seq[-1][0]:
            seq.append((p, beats[k + 1]))
    heights = sorted(ph for (_, ph) in pose_dims.values())
    med = heights[len(heights) // 2] or 265
    imgs = []
    for n_, (pose, t0) in enumerate(seq):
        pose = next((c for c in [pose, *POSE_FALLBACK.get(pose, ()), "wave", "present", "tip"] if c in wolf_files),
                    next(iter(wolf_files)))
        end = seq[n_ + 1][1] if n_ + 1 < len(seq) else dur + 5
        pw, ph = pose_dims[pose]
        hpx = WOLF_H * (ph / med if abs(ph / med - 1) <= 0.12 else 1.0)   # outliers (other resolution) get the standard size
        imgs.append(f"<img src='wolf/{pose}.png' data-t='{t0}' data-e='{end}' data-flip='{flip}' "
                    f"style='height:{round(hpx)}px;width:{round(hpx * pw / ph)}px'>")
    x0 = prev[1] if prev else wx
    pop0 = (prev is None) or (prev[0] != sc["pose"])
    subs = ""
    if SUBTITLES:
        for (txt, a, b) in sub_texts:
            subs += f"<div class='sub' data-t='{a:.3f}' data-e='{b:.3f}' style='visibility:hidden'>{esc(clean_display(txt))}</div>"
    gw, gh = int(WOLF_H * 1.7), int(WOLF_H * 1.35)
    css = (STAGE_CSS.replace("__W__", str(W)).replace("__H__", str(H)).replace("__FONT__", FONT)
           .replace("__RENDER__", FONT_RENDERING).replace("__G__", str(GROUND)).replace("__SUBY__", str(GROUND + 150))
           .replace("__GW__", str(gw)).replace("__GH__", str(gh)).replace("__GHW__", str(gw // 2))
           .replace("__GT__", str(int(gh * 0.8))).replace("__ZS__", str(ZONE_SCALE)).replace("__ZOY__", str(ZONE_ORIGIN_Y))
           .replace("__BRANDY__", str(GROUND + 78)))
    js = (STAGE_JS.replace("__DUR__", f"{dur:.3f}").replace("__EXIT__", str(EXIT_T)).replace("__CAM__", str(CAM))
          .replace("__WOLF__", json.dumps({"x0": x0, "x1": wx, "pop0": pop0}))
          .replace("__SHAKES__", json.dumps(S.shakes)))
    page = (f"<!doctype html><html lang='fa' dir='rtl'><head><meta charset='utf-8'>{font_head}<style>{font_css}{css}</style></head>"
            f"<body><div class='bgglow'></div><div class='grain'></div><div class='ground'></div><div class='brand'><span>{html.escape(BRAND_FA)}</span><span class='sep'>|</span><span class='en'>{html.escape(BRAND_EN)}</span></div><div class='zone'>{''.join(S.zone)}</div>{''.join(S.fixed)}"
            f"<div id='wolf'><div class='glow'></div><div class='m'>{''.join(imgs)}</div></div>{subs}"
            f"<script>{js}</script></body></html>")
    return page, S.sfx, (seq[-1][0], wx)


# ------------------------------------------------------------------ frames (Chromium) -> only unique frames are rendered
async def render_frames(pages, counts, frames_dir, workers=RENDER_WORKERS):
    from playwright.async_api import async_playwright
    frames_dir.mkdir(parents=True, exist_ok=True)
    gi, rendered = 0, 0
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        try:
            tabs = [await browser.new_page(viewport={"width": W, "height": H}) for _ in range(max(1, workers))]
            for si, (html_path, nf) in enumerate(zip(pages, counts)):
                await asyncio.gather(*[_load(t, html_path) for t in tabs])
                sigs = [await tabs[0].evaluate("t => seek(t)", j / FPS) for j in range(nf)]
                first = {}
                for j, sg in enumerate(sigs):
                    first.setdefault(sg, j)
                reps = sorted(first.values())
                tmp = {j: frames_dir / f"u{si:03d}_{j:05d}.jpg" for j in reps}

                async def work(tab, mine):
                    for j in mine:
                        await tab.evaluate("t => seek(t)", j / FPS)
                        await tab.screenshot(path=str(tmp[j]), type="jpeg", quality=92)
                await asyncio.gather(*[work(t, reps[k::len(tabs)]) for k, t in enumerate(tabs)])
                rendered += len(reps)
                for j, sg in enumerate(sigs):
                    dst = frames_dir / f"{gi + j:06d}.jpg"
                    src = tmp[first[sg]]
                    try:
                        os.link(src, dst)
                    except OSError:
                        shutil.copy(src, dst)
                for f in tmp.values():
                    f.unlink(missing_ok=True)
                gi += nf
                print(f"[render] scene {si + 1}/{len(pages)}: {nf} frames ({len(reps)} unique)", flush=True)
        finally:
            await browser.close()
    print(f"[render] {gi} frames, {rendered} rendered", flush=True)


async def _load(tab, html_path):
    await tab.goto(html_path.as_uri(), wait_until="load")
    await tab.evaluate("document.fonts.ready.then(() => true)")
    await tab.evaluate("Promise.all([...document.images].map(i => i.decode ? i.decode().catch(() => 0) : 0))")


# ------------------------------------------------------------------ final mix
def pick_music(seed_text):
    here = Path(__file__).resolve().parent
    files = sorted([*here.glob("music/*.mp3"), *here.glob("music/*.wav"), *here.glob("*.mp3"), *here.glob("*.wav")])
    if not files:
        return None
    rnd = random.Random(int(hashlib.md5(seed_text.encode()).hexdigest(), 16))
    return rnd.choice(files)


def assemble(frames_dir, voice_wav, sfx_wav, bed, bed_is_music, total, out):
    cmd = ["ffmpeg", "-y", "-framerate", str(FPS), "-i", str(frames_dir / "%06d.jpg"), "-i", str(voice_wav)]
    nxt, si, bi = 2, None, None
    if sfx_wav:
        cmd += ["-i", str(sfx_wav)]
        si, nxt = nxt, nxt + 1
    if bed:
        if bed_is_music:
            cmd += ["-stream_loop", "-1"]
        cmd += ["-i", str(bed)]
        bi, nxt = nxt, nxt + 1
    voice_chain = ("highpass=f=70,equalizer=f=3200:t=q:w=1.2:g=2,"
                   "acompressor=threshold=-18dB:ratio=3:attack=8:release=120:makeup=2")
    fc, mix_in = "[0:v]format=yuv420p[vout];", ["[v1]"]
    if bed or sfx_wav:
        fc += f"[1:a]{voice_chain},asplit=3[v1][v2][v3];"
    else:
        fc += f"[1:a]{voice_chain}[v1];"
    if bed:
        vol = MUSIC_VOLUME if bed_is_music else BED_VOLUME
        fc += (f"[{bi}:a]volume={vol},afade=t=in:d=1,afade=t=out:st={max(total - 1.5, 0):.3f}:d=1.5[b0];"
               f"[b0][v2]sidechaincompress=threshold=0.015:ratio=12:attack=20:release=450[bd];")
        mix_in.append("[bd]")
    if sfx_wav:
        fc += (f"[{si}:a]volume={SFX_VOLUME}[sf0];"
               f"[sf0][v3]sidechaincompress=threshold=0.01:ratio=20:attack=5:release=250[sf];")
        mix_in.append("[sf]")
    fc += (f"{''.join(mix_in)}amix=inputs={len(mix_in)}:duration=first:normalize=0,"
           f"loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000[aout]")
    cmd += ["-filter_complex", fc, "-map", "[vout]", "-map", "[aout]", "-t", f"{total:.3f}",
            "-c:v", "libx264", "-preset", PRESET_FINAL, "-crf", str(CRF_FINAL), "-profile:v", "high",
            "-pix_fmt", "yuv420p", "-r", str(FPS), "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
            "-movflags", "+faststart", str(out)]
    run(cmd)


# ------------------------------------------------------------------ build
def font_setup(d):
    """Offline fonts if ./fonts exists (Vazirmatn / Estedad files), else Google Fonts."""
    src = Path(__file__).resolve().parent / "fonts"
    files = [p for p in sorted(src.glob("*")) if p.suffix.lower() in {".ttf", ".otf", ".woff", ".woff2"}] if src.is_dir() else []
    if not files:
        return FONT_LINK, ""
    (d / "fonts").mkdir(exist_ok=True)
    css = ""
    weights = (("extrabold", 800), ("semibold", 600), ("medium", 500), ("bold", 700),
               ("black", 900), ("light", 300), ("regular", 400))
    for p in files:
        shutil.copy(p, d / "fonts" / p.name)
        low = p.name.lower()
        family = "Estedad" if "estedad" in low else "Vazirmatn"
        weight = next((w for k, w in weights if k in low), 400)
        fmt = {".ttf": "truetype", ".otf": "opentype", ".woff": "woff", ".woff2": "woff2"}[p.suffix.lower()]
        css += (f"@font-face{{font-family:'{family}';src:url('fonts/{p.name}') format('{fmt}');"
                f"font-weight:{weight};font-display:block}}")
    return "", css


def next_serial(seed):
    """Case-file number of this reel (kept in the history folder so the numbers keep counting up)."""
    base = os.environ.get("REEL_HISTORY_DIR")
    path = Path(base) / "case_no.txt" if base else None
    try:
        n = int(path.read_text(encoding="utf-8").strip()) if path and path.exists() else None
    except (OSError, ValueError):
        n = None
    if n is None:
        n = 1 if path else int(hashlib.md5(seed.encode()).hexdigest(), 16) % 90 + 10
    return fix_persian(f"{n:03d}"), path


async def build(story, d, dst):
    scenes = story["scenes"]
    n = len(scenes)
    wolf_files = find_wolf_files()
    if not wolf_files:
        sys.exit("Wolf images not found: put wolf_01.png ... wolf_16.png in assets/wolf/ next to make_reel.py.")
    (d / "wolf").mkdir()
    dims = {}
    for pose, src in wolf_files.items():
        shutil.copy(src, d / "wolf" / f"{pose}.png")
        dims[pose] = _png_size(src)
    assign_icons(story)
    font_head, font_css = font_setup(d)
    serial_no, counter_path = next_serial(story["hook"])
    seed = int(hashlib.md5(story["hook"].encode()).hexdigest(), 16)
    seen_layout = {}
    content_idx = {k: m for m, k in enumerate(range(1, n - 1), start=1)}

    # 1) voice: one request, cut back into sentences; every scene's length comes from its narration
    await prepare_voice([s["say"] for s in scenes])
    audio = []
    for i, sc in enumerate(scenes):
        audio.append(await build_scene_audio(
            i, sc["say"], d, min_total=MIN_DUR.get(sc["layout"], MIN_SCENE),
            final_pause=END_PAUSE if i == n - 1 else SCENE_PAUSE,
            lead=OPENING_LEAD if i == 0 else (1.6 if sc["layout"] == "outro" else 0.0)))
    durs = [a[2] for a in audio]
    starts = [sum(durs[:i]) for i in range(n)]
    total = sum(durs)

    # 2) pages: every sentence of a scene is a beat (elements appear when it starts)
    pages, counts, events, prev = [], [], [(0.05, "impact", 0.7)], None
    cum = 0.0
    for i, sc in enumerate(scenes):
        timing = audio[i][1]
        beats = [round(t0, 3) for (_, t0, _) in timing] or [0.0]
        subs = [(txt, t0, t1) for (txt, t0, t1) in timing]
        last_j = len(timing) - 1
        fin = END_PAUSE if i == n - 1 else SCENE_PAUSE
        narr = []
        for j, (txt, t0, t1) in enumerate(timing):
            prof = voiced_profile(d / f"a{i:02d}_{j:02d}.wav")
            iv = [(t0 + a_, t0 + b_) for a_, b_ in prof] if prof else None
            end = iv[-1][1] if iv else max(t1 - chunk_pause(txt, j == last_j, fin), t0 + 0.3)
            narr.append((norm(txt), iv[0][0] if iv else t0, end, iv))
        occ = seen_layout.get(sc["layout"], 0)
        seen_layout[sc["layout"]] = occ + 1
        meta = {"no": fix_persian(f"{content_idx[i]:02d}") if i in content_idx else "", "serial": serial_no,
                "v": (seed + i * 3) % 4, "lv": (seed >> 5) + occ * 3 + i, "hv": (seed >> 9) % 3, "idx": content_idx.get(i), "total": n - 2}
        page, sfx, prev = scene_page(i, sc, beats, durs[i], prev, wolf_files, dims, font_head, font_css, subs, narr, meta)
        f = d / f"scene_{i:02d}.html"
        f.write_text(page, encoding="utf-8")
        pages.append(f)
        f0, f1 = round(cum * FPS), round((cum + durs[i]) * FPS)
        counts.append(max(f1 - f0, 1))
        cum += durs[i]
        if i > 0:
            events.append((max(starts[i] - 0.30, 0.0), "paper", 0.8))
        last = -1.0
        for (t, kind) in sorted(sfx):
            if kind == "pop" and t - last < 0.09:
                continue
            if kind == "pop":
                last = t
            events.append((starts[i] + t, kind, {"pop": 0.8, "stamp": 1.0}.get(kind, 0.9)))

    # 3) frames
    frames = d / "frames"
    await render_frames(pages, counts, frames)

    # 4) sound + mux
    voice = d / "voice.wav"
    concat_wavs([a[0] for a in audio], voice, d)
    sfx_wav = bed = None
    bed_is_music = False
    if SFX:
        sfx_wav = d / "sfx.wav"
        make_sfx(events, total, sfx_wav)
    music = pick_music(story["hook"])
    if music:
        bed, bed_is_music = music, True
    elif BED:
        bed = d / "bed.wav"
        make_bed(total, bed)
    dst.parent.mkdir(parents=True, exist_ok=True)
    assemble(frames, voice, sfx_wav, bed, bed_is_music, total, dst)
    if counter_path:
        try:
            counter_path.parent.mkdir(parents=True, exist_ok=True)
            counter_path.write_text(str(int(re.sub(r"\D", "", serial_no.translate(_TO_EN)) or 0) + 1), encoding="utf-8")
        except OSError:
            pass
    print(f"Build completed successfully: {dst}")
    print(f"  length {total:.1f}s | {n} scenes | layouts: {' '.join(s['layout'] for s in scenes)}")


def main():
    if len(sys.argv) < 3:
        sys.exit("Usage: python make_reel.py job.json out/reel.mp4")
    src, dst = Path(sys.argv[1]), Path(sys.argv[2])
    story = normalize_story(json.loads(src.read_text(encoding="utf-8")))
    try:
        with tempfile.TemporaryDirectory() as t:
            asyncio.run(build(story, Path(t), dst))
    except TTSQuotaExhausted as exc:
        print(f"STOPPED (quota): {exc}", file=sys.stderr)
        sys.exit(EXIT_QUOTA)
    except TTSConfigError as exc:
        print(f"STOPPED (config): {exc}", file=sys.stderr)
        sys.exit(EXIT_CONFIG)


if __name__ == "__main__":
    main()
