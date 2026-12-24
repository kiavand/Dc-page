"""Persian explainer-Reel builder v11 - "Mr. Continuity" case files: the wolf agent, dark-gold dossier look (needs reel_icons.py next to it).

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
GEMINI_STYLE = "Say in a warm, deep, mysterious storyteller voice, slowly and intimately, in Iranian Persian (Farsi)"


def _tts_prompt(style, text):
    """Gemini TTS reads everything it is given: the style is ONE short instruction ending with a colon (the documented
    'Say <style>: <text>' pattern), so only the transcript itself is spoken."""
    return f"{style.strip().rstrip(':.').strip()}:\n\n{text}"


TTS_LANG = os.environ.get("TTS_LANG", "fa-IR").strip()                 # language hint sent to Gemini (set empty to disable)
_LANG_STATE = {"on": bool(TTS_LANG)}


def _speech_config():
    cfg = {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": GEMINI_VOICE}}}
    if _LANG_STATE["on"]:
        cfg["languageCode"] = TTS_LANG
    return cfg


TTS_CACHE = os.environ.get("TTS_CACHE", "1") != "0"

SLOGAN = "با آقای استمرار، انگیزه بساز"
CTA_ITEMS = (("user_plus", "فالو کن"), ("bookmark", "ذخیره کن"), ("send", "برای دوستت بفرست"))
CTA_SPEECH = "اگه به دردت خورد، ذخیره کن و برای دوستت بفرست."
TEASER = "پرونده رو باز کن"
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
    prompt = _tts_prompt(style, text)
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
from reel_icons import ICONS, KEYWORDS, RELATED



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
.brand .sep{opacity:.5;font-weight:400}
.brand{transform-origin:50% 50%}
.brand .bt{background-image:linear-gradient(110deg,rgba(255,246,216,0) 38%,rgba(255,246,216,.98) 50%,rgba(255,246,216,0) 62%),linear-gradient(rgba(243,217,139,.62),rgba(243,217,139,.62));
 background-repeat:no-repeat;background-size:260% 100%,100% 100%;background-position:120% 0,0 0;-webkit-background-clip:text;background-clip:text;color:transparent}
.edge{position:absolute;inset:0;pointer-events:none}
.edge.e0{background:
 linear-gradient(#d9b25a,#d9b25a) 30px 30px/70px 3px no-repeat,linear-gradient(#d9b25a,#d9b25a) 30px 30px/3px 70px no-repeat,
 linear-gradient(#d9b25a,#d9b25a) calc(100% - 30px) 30px/70px 3px no-repeat,linear-gradient(#d9b25a,#d9b25a) calc(100% - 30px) 30px/3px 70px no-repeat,
 linear-gradient(#d9b25a,#d9b25a) 30px calc(100% - 30px)/70px 3px no-repeat,linear-gradient(#d9b25a,#d9b25a) 30px calc(100% - 30px)/3px 70px no-repeat,
 linear-gradient(#d9b25a,#d9b25a) calc(100% - 30px) calc(100% - 30px)/70px 3px no-repeat,linear-gradient(#d9b25a,#d9b25a) calc(100% - 30px) calc(100% - 30px)/3px 70px no-repeat;
 opacity:.6;background-position:30px 30px,30px 30px,calc(100% - 100px) 30px,calc(100% - 33px) 30px,30px calc(100% - 33px),30px calc(100% - 100px),calc(100% - 100px) calc(100% - 33px),calc(100% - 33px) calc(100% - 100px)}
.edge.e1{border:2px solid rgba(217,178,90,.35);margin:28px;border-radius:26px;box-shadow:inset 0 0 0 7px rgba(13,11,8,.0),inset 0 0 0 9px rgba(217,178,90,.16)}
.edge.e2{background:repeating-linear-gradient(180deg,rgba(217,178,90,.5) 0 26px,transparent 26px 56px) 22px 0/10px 100% no-repeat,
 repeating-linear-gradient(180deg,rgba(217,178,90,.5) 0 26px,transparent 26px 56px) calc(100% - 22px) 0/10px 100% no-repeat;opacity:.55}.brand .en{direction:ltr;font-weight:500;letter-spacing:1.4px}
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
const DUR=__DUR__, EXIT=DUR-__EXIT__, CAM=__CAM__;
const WOLF=__WOLF__;   // {x0,x1,pop0,glide,hops:[t..]}
const GLIDE=WOLF.glide||.38;
const BRAND=__BRAND__;  // times of the brand moments
const brandEl=document.querySelector('.brand'),brandT=[...document.querySelectorAll('.brand .bt')];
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
      else if(a==='spin2'){tf='rotate('+((t-t0)*26).toFixed(1)+'deg)';op=E(p)*.9;}
      else if(a==='bounce'){tf='translateY('+(-Math.abs(Math.cos(p*Math.PI*2.5))*(1-p)*70).toFixed(1)+'px) scale('+(.6+.4*E(p)).toFixed(3)+')';op=Math.min(1,p*5);}
      else if(a==='spin'){tf='perspective(700px) rotateY('+((1-E(p))*180).toFixed(1)+'deg) scale('+(.6+.4*E(p)).toFixed(3)+')';op=Math.min(1,p*4);}
      else if(a==='wipe'){const c=e.firstElementChild;if(c)c.style.clipPath='inset(0 '+((1-E(p))*100).toFixed(1)+'% 0 0)';op=1;}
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
  // brand moment: the brand line swells, shines and the wolf hops (the viewer's eye is drawn to the brand)
  let bs=1,bp=-1;BRAND.forEach(b=>{const q=(t-b)/1.5;if(q>0&&q<1){bs+=.34*Math.sin(Math.PI*Math.min(q*1.25,1));bp=q;}});
  brandEl.style.transform='scale('+bs.toFixed(4)+')';
  brandT.forEach(s=>{s.style.backgroundPosition=(bp>=0?(120-bp*190).toFixed(1):'120')+'% 0, 0 0';});sig+=bs.toFixed(3)+bp.toFixed(2);
  // camera push on the diagram area
  const zs=1+CAM*t/DUR;let jx=0,jy=0;
  SHAKES.forEach(ts=>{const sq=(t-ts)/.38;if(sq>0&&sq<1){jx+=Math.sin(sq*46)*10*(1-sq);jy+=Math.cos(sq*38)*7*(1-sq);}});
  zone.style.transform='translate('+jx.toFixed(2)+'px,'+jy.toFixed(2)+'px) scale('+zs.toFixed(5)+')';sig+=zs.toFixed(4)+jx.toFixed(1);
  // wolf: glide to its spot, breathe (12 fps), pop on every new pose
  const gp=E(CL(t/GLIDE)),x=WOLF.x0+(WOLF.x1-WOLF.x0)*gp,q=Math.floor(t*12)/12;
  const bob=Math.sin(q*2*Math.PI/2.4),sway=Math.sin(q*2*Math.PI/3.3);
  let hop=0;(WOLF.hops||[]).forEach(h=>{const q=(t-h)/.62;if(q>0&&q<1)hop+=Math.sin(Math.PI*q)*(q<.5?96:70)*(1-q*.3);});
  wolfEl.style.left=x.toFixed(1)+'px';wolfEl.style.top=(__G__-hop).toFixed(1)+'px';
  wm.style.transform='rotate('+(0.7*sway).toFixed(2)+'deg) scale('+(1-.006*bob).toFixed(4)+','+(1+.012*bob).toFixed(4)+')';
  let wsig='';
  poses.forEach(im=>{const a=+im.dataset.t,b=+im.dataset.e,on=t>=a&&t<b;
    if(on){let s=1,r=0;const pp=CL((t-a)/.34);if(a>0||WOLF.pop0){s=.9+.1*B(pp);r=(1-E(pp))*(im.dataset.flip==='1'?-4:4);}
      im.style.visibility='visible';im.style.transform='translateX(-50%) '+(im.dataset.flip==='1'?'scaleX(-1) ':'')+'scale('+s.toFixed(4)+') rotate('+r.toFixed(2)+'deg)';
      im.style.transformOrigin='50% 100%';wsig+=im.dataset.t+s.toFixed(3);}
    else im.style.visibility='hidden';});
  subs.forEach(s=>{const a=+s.dataset.t,b=+s.dataset.e;const on=t>=a&&t<b&&t<EXIT;s.style.visibility=on?'visible':'hidden';sig+=on?'1':'0';});
  return sig+'#'+wolfEl.style.left+wolfEl.style.top+wm.style.transform+wsig;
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
            num = ""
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
    """Opening: a topic emblem (high-quality icon in a rotating seal), a surprise line that differs in every reel, then the
    hook word by word. The hook has three looks (plain / taped note / framed with a giant ghost glyph) chosen per video."""
    ic = d.get("icon") or "spark"
    S.ripple(540, 330, 0, 0.15, 250)
    S.add("<svg width='300' height='300' viewBox='0 0 300 300'><circle cx='150' cy='150' r='138' fill='none' stroke='#d9b25a' stroke-width='3' "
          "stroke-dasharray='3 13' stroke-linecap='round'/></svg>", 540, 330, 0, 0.05, "spin2", 0.6, sfx=None, fixed=True)
    S.add(badge(ic, 230), 540, 330, 0, 0.12, "stamp", 0.6, ink=True, fl=True, fixed=True)
    for k, (dx, dy) in enumerate(((-150, -96), (158, -66), (-128, 104), (146, 112))):
        S.add("<svg width='34' height='34' viewBox='0 0 40 40'><path d='M20 2 L24 16 L38 20 L24 24 L20 38 L16 24 L2 20 L16 16Z' fill='#f3d98b'/></svg>",
              540 + dx, 330 + dy, 0, 0.45 + 0.18 * k, "pop", 0.4, sfx=None, fixed=True, fl=True)
    S.add(f"<div class='eyebrow'>{esc(d.get('teaser') or TEASERS[0])}</div>", 540, 570, 0, 0.45, "rise", 0.6, sfx=None, fixed=True)
    clean = fix_persian(strip_marks(d.get("text", "")))
    lines = wrap_words(clean, 15)[:4] or [""]
    hl = fix_persian(strip_marks(d.get("hl", "")))
    if not hl:
        words = [w for w in re.split(r"\s+", clean) if len(re.sub(r"[^\w]", "", w)) >= 4]
        hl = max(words, key=len) if words else ""
    fs = 112 if max(len(l) for l in lines) <= 12 else 100
    hv = d.get("_hv", 0) % 3
    cy = 850
    if hv == 1:                                              # headline on a taped paper note (dark ink)
        h = 150 + 120 * len(lines)
        S.add(f"<div class='note' style='position:relative;width:900px;height:{h}px;transform:rotate(-1.6deg)'><div style='position:absolute;"
              f"left:50%;top:-24px;width:200px;height:46px;margin-left:-100px;background:rgba(217,178,90,.7);transform:rotate(2deg)'></div></div>",
              540, cy, 0, 0.4, "drop", 0.55, fixed=True)
        words_el(S, clean, [hl], 540, cy, f"font-weight:900;font-size:{fs - 8}px;line-height:1.42;text-align:center;color:#16120b",
                 15, base=0.6, fixed=True, dark=True)
    else:
        if hv == 2:                                          # framed, with a giant ghost glyph behind
            glyph = "!" if "!" in clean else "؟"
            S.add(f"<div class='ghostw' style='font-size:760px;line-height:1'>{glyph}</div>", 540, cy, 0, 0.1, "ghost", 1.2,
                  sfx=None, fixed=True, extra="data-o='0.10'")
            S.add(fbox(940, 150 + 120 * len(lines)), 540, cy, 0, 0.4, "fade", 0.5, sfx=None, fixed=True)
        words_el(S, clean, [hl], 540, cy, f"font-weight:900;font-size:{fs}px;line-height:1.42;text-align:center",
                 15, base=0.6, fixed=True)
    S.add(f"<div class='pill ol sm'>{esc(TEASER)} &#8595;</div>", 540, 1130, len(S.beats) - 1 if len(S.beats) > 1 else 0,
          1.3 if len(S.beats) == 1 else 0.2, "flip", 0.5, fixed=True)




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
             "d": {"text": hook, "hl": _s(raw.get("hl"), 20), "icon": _icon(raw.get("hook_icon")), "teaser": _s(raw.get("teaser"), 34) or TEASERS[seed % len(TEASERS)]}}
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


def heuristic_scene(sents, idx=0, prev=None, allowed=None):
    """Local director for ONE scene (used when the AI plan for that scene is missing or invalid). It looks at the text for
    cues (percent, number + unit, question, lists, contrast, order words) and picks a fitting tool that the reel may use."""
    allowed = set(allowed or LAYOUTS)
    plain = fix_persian(strip_marks(" ".join(sents)))
    title = _title_of(plain)
    keys = auto_keys(sents)
    words = lambda s_, n_: clip(" ".join(s_.split()[:n_]).strip("،,.؟?!:؛ "), 22)
    cands = []
    pct = re.search(r"(?<![\w])([\d۰-۹]+(?:[.٫][\d۰-۹]+)?)\s*(?:درصد|٪|%)", plain)
    if pct and _num(pct.group(1)) is not None and 0 <= _num(pct.group(1)) <= 100:
        cands.append(("ring", {"value": _num(pct.group(1)), "label": title, "caption": "درصد"}))
    m = re.search(rf"(?<![\w])([\d۰-۹][\d۰-۹٬,.٫]*)\s*({_UNITS})?", plain)
    if m and (m.group(2) or len(re.sub(r"\D", "", m.group(1).translate(_TO_EN))) >= 2):
        cands.append(("bigstat", {"value": (m.group(1) + (" " + m.group(2) if m.group(2) else "")).strip(), "caption": title}))
    if "؟" in plain or "?" in plain:
        q = next((s for s in sents if "؟" in s or "?" in s), sents[0])
        cands.append(("quote", {"text": clip(" ".join(fix_persian(strip_marks(q)).split()[:9]), 60)}))
    parts = [x.strip() for x in re.split(r"[،,]", " ".join(sents)) if len(x.strip().split()) >= 1 and len(x.strip()) > 2]
    if len(parts) >= 3:
        cands.append(("pyramid", {"levels": [words(x, 3) for x in parts[:4]]}))
        cands.append(("steps", {"steps": [words(x, 3) for x in parts[:4]]}))
        cands.append(("loop", {"nodes": [words(x, 2) for x in parts[:4]]}))
    sides = re.split(r"\s(?:اما|ولی|در حالی که|برخلاف)\s", plain, maxsplit=1)
    if len(sides) == 2 and all(len(x.split()) >= 2 for x in sides):
        cands.append(("compare", {"items": [{"label": words(sides[0], 3), "value": ""}, {"label": words(sides[1], 3), "value": ""}]}))
        cands.append(("venn", {"a": words(sides[0], 2), "b": words(sides[1], 2), "both": keys[0]["word"] if keys else title}))
    if len(sents) >= 3:
        cands.append(("timeline", {"points": [{"label": words(s_, 2), "sub": ""} for s_ in sents[:4]]}))
    short = min(sents, key=len)
    cands.append(("example", {"text": clip(" ".join(fix_persian(strip_marks(short)).split()[:12]), 80), "label": "مثال"}))
    cands.append(("quote", {"text": clip(" ".join(fix_persian(strip_marks(short)).split()[:9]), 60)}))
    cands.append(("icon", {"label": keys[0]["word"] if keys else title}))
    ok = [(ly, dt) for ly, dt in cands if ly in allowed and ly != prev]
    # rotate the generic choices so a run of plain scenes does not repeat the same tool
    specific = [c for c in ok if c[0] not in ("example", "quote", "icon")]
    generic = [c for c in ok if c[0] in ("example", "quote", "icon")]
    layout, data = (specific[0] if specific else (generic[idx % len(generic)] if generic else ("icon", {"label": title})))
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
    ok_nums = {str(n) for n in range(0, 11)}
    for g in groups:
        ok_nums |= _digits_of(" ".join(g))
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
            ok_digits = _digits_of(json.dumps([cand["title"], check], ensure_ascii=False)) <= ok_nums
            n_ = _norm_scene(cand) if ok_digits else None
            ly = n_["layout"] if n_ else None
            cap = LAYOUT_CAP.get(ly, 2) if ly in allowed else 1          # the toolkit is a strong hint: outsiders only once
            if (n_ and ly == str(cand["layout"]).strip().lower() and not (ly == prev and ly != "icon")
                    and count.get(ly, 0) < cap):
                raw, used_ai = cand, used_ai + 1
        if raw is None:
            raw = heuristic_scene(g, k - 1, prev, allowed)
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
            "teaser": _s((plan or {}).get("teaser"), 34), "hook_pose": (plan or {}).get("hook_pose"), "hook_icon": (plan or {}).get("hook_icon"), "scenes": scenes}, used_ai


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
        elif ly == "hook":
            (reserved.add(d["icon"]) if d.get("icon") else slots.append((d, " ".join(sc["say"]), ctxt)))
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


def brand_moments(i, n, dur):
    """When the brand line swells and the wolf hops: mid-scene in roughly every third content scene, and in the closing page."""
    if i == n - 1:
        return [round(max(dur - 2.2, 2.4), 2)]
    if 1 <= i < n - 1 and i % 3 == 2:
        return [round(min(dur * 0.55, dur - 1.8), 2)]
    return []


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
    LAYOUTS[sc["layout"]](S, dict(sc["d"], title=sc.get("title", ""), keys=sc.get("keys", []), _hv=meta.get("hv", 0)), None)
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
    if prev is None:
        x0 = -260                                              # the very first scene: the wolf runs in from the left edge
    pop0 = (prev is None) or (prev[0] != sc["pose"])
    moments = meta.get("brand") or []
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
          .replace("__WOLF__", json.dumps({"x0": x0, "x1": wx, "pop0": pop0, "glide": 0.95 if prev is None else 0.38, "hops": ([0.5] if prev is None else []) + [round(m - 0.15, 3) for m in moments]}))
          .replace("__BRAND__", json.dumps(moments)).replace("__G__", str(GROUND))
          .replace("__SHAKES__", json.dumps(S.shakes)))
    page = (f"<!doctype html><html lang='fa' dir='rtl'><head><meta charset='utf-8'>{font_head}<style>{font_css}{css}</style></head>"
            f"<body><div class='bgglow'></div><div class='grain'></div><div class='ground'></div><div class='edge e{meta.get("hv", 0) % 3}'></div><div class='brand'><span class='bt'>{html.escape(BRAND_FA)}</span><span class='sep'>|</span><span class='bt en'>{html.escape(BRAND_EN)}</span></div><div class='zone'>{''.join(S.zone)}</div>{''.join(S.fixed)}"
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
        for bm in brand_moments(i, n, durs[i]):
            events.append((starts[i] + bm, "ding", 0.7))
        occ = seen_layout.get(sc["layout"], 0)
        seen_layout[sc["layout"]] = occ + 1
        meta = {"v": (seed + i * 3) % 4, "lv": (seed >> 5) + occ * 3 + i, "hv": (seed >> 9) % 3, "brand": brand_moments(i, n, durs[i]), "idx": content_idx.get(i), "total": n - 2}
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
