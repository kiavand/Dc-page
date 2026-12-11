"""Telegram -> Wolf explainer Reels (v7, matches make_reel.py v7).

Usage:
  python bot.py poll   # receive text, edit it, direct a storyboard, queue the job
  python bot.py build  # render queued jobs and send them to Telegram

Required environment variables: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, GEMINI_API_KEY (voice + director)
Optional:
  GEMINI_TEXT_MODEL=gemini-flash-latest   model that edits the text and directs the storyboard
  QUOTA_PAUSE_MINUTES=60   how long building pauses after the Gemini voice quota ran out

Pipeline per message
  1. editor    -> spelling, punctuation, pronunciation marks (content is never shortened)
  2. director  -> storyboard JSON: hook + scenes (layout, short title, sentences, wolf pose, diagram data).
                  Gemini first, Pollinations as backup, a local rule-based director as the last resort.
  3. guard     -> the narration must still contain the author's whole text and no invented numbers
  4. make_reel.py -> black-stage explainer video with the wolf (voice = Gemini TTS, ONE request per reel)
  5. Telegram  -> the video + a ready-to-paste caption

Voice quota: when the Gemini free quota ends, make_reel.py stops and sends a Telegram notice; the job stays
queued, building pauses (QUOTA_PAUSE_MINUTES) and resumes by itself after the quota resets or billing is enabled.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from make_reel import (EXIT_CONFIG, EXIT_QUOTA, ICONS, LAYOUTS, POSE_ORDER, UA, clip, fix_persian,
                       heuristic_story, norm, normalize_story, sentences, story_text, strip_marks)

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
API = f"https://api.telegram.org/bot{TOKEN}"
GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_TEXT_MODEL = os.environ.get("GEMINI_TEXT_MODEL", "").strip() or "gemini-flash-latest"

STATE = Path("state/offset.txt")
PAUSE_FILE = Path("state/tts_pause_until.txt")   # building is paused until this time (unix seconds)
HISTORY = Path("state/history")        # icon history shared by all videos
WORK = Path("work")
FAILED = WORK / "failed"
OUT = Path("out")

MAX_TG_BYTES = 48 * 1024 * 1024
MAX_TRIES = 3                          # a broken job is moved to work/failed after this many runs
QUOTA_PAUSE_MINUTES = int(os.environ.get("QUOTA_PAUSE_MINUTES", "60") or 60)

BASE_TAGS = ["#ریلز", "#رشد_فردی", "#آموزش"]

TAG_MAP = [
    (("نتورک", "شبکه سازی", "ارتباطات"), ["#نتورک_مارکتینگ", "#ارتباط_موثر"]),
    (("پیگیری",), ["#پیگیری"]),
    (("تیمسازی", "تیم"), ["#تیم_سازی", "#کار_تیمی"]),
    (("رهبر", "لیدر", "مدیریت"), ["#رهبری", "#مدیریت"]),
    (("انگیزه", "موفقیت", "هدف", "شکست", "اشتباه"), ["#انگیزشی", "#موفقیت", "#انگیزه"]),
    (("داستان",), ["#داستان"]),
    (("کتاب", "مطالعه"), ["#کتاب", "#کتابخوانی"]),
    (("اعتماد",), ["#اعتماد", "#اعتماد_به_نفس"]),
    (("پول", "درآمد", "ثروت", "سرمایه", "پس انداز", "هزینه"), ["#ثروت", "#مدیریت_مالی", "#استقلال_مالی"]),
    (("کسب و کار", "کسبوکار", "فروش", "مشتری", "بازاریابی"), ["#کسب_و_کار", "#بازاریابی", "#فروش"]),
    (("عادت", "استمرار", "تداوم", "پشتکار"), ["#عادت", "#استمرار", "#پشتکار"]),
    (("تمرکز", "ذهن", "فکر", "ذهنیت"), ["#تمرکز", "#ذهن_قوی", "#ذهنیت_رشد"]),
    (("زمان", "وقت", "برنامه ریزی"), ["#مدیریت_زمان", "#برنامه_ریزی"]),
    (("هوش مصنوعی", "ربات", "تکنولوژی"), ["#هوش_مصنوعی", "#تکنولوژی"]),
    (("ارز دیجیتال", "بیت کوین", "کریپتو", "ترید"), ["#ارز_دیجیتال", "#کریپتو"]),
]

HELP = (
    "سلام! متن ریلز رو بفرست.\n\n"
    "متن ویرایش می‌شه، به صحنه‌های تصویری با دیاگرام و گرگ تقسیم می‌شه، "
    "ویدیو رندر می‌شه و ویدیو + کپشن برات ارسال می‌شه.\n"
    "نیازی به انتخاب دکمه یا تأیید دستی نیست.\n\n"
    "نکته‌ها:\n"
    "• اگه می‌خوای هوک رو خودت بنویسی، خط اول رو با # شروع کن: # هوک من\n"
    "• اگه یه عدد یا آمار مهمی توی متنه، خودش به شکل عدد بزرگ و شمارنده نشون داده می‌شه.\n"
    "• هر پاراگراف (با یک خط خالی) معمولاً یک صحنه می‌شه."
)

# =========================================================
# Prompts
# =========================================================

NARRATION_GUIDE = """راهنمای گویندگی حرفه‌ای (صدای Gemini با لحن دوستانه و فارسی ایران):
- جمله‌ها را کوتاه و قابل‌نفس‌گیری نگه دار؛ هر جمله ترجیحاً کمتر از ۱۸ کلمه.
- ویرگول را دقیقاً جایی بگذار که گوینده باید مکث کوتاه کند؛ نقطه برای مکث کامل.
- پرسش‌های بلاغی را با «؟» تمام کن.
- عددها را به همان شکل ورودی (رقم) بنویس؛ سیستم خودش آن‌ها را برای صدا به حروف تبدیل می‌کند.
- کلمات انگلیسی را همان‌طور که نویسنده نوشته نگه دار.
- اعراب‌گذاری هدفمند: فقط برای واژه‌هایی که بدون آن احتمال خوانش اشتباه دارند
  (کسره اضافه در ترکیب‌های مبهم، تشدید، همزه، واژه‌های هم‌نویسه). واژه‌های ساده را اعراب‌گذاری نکن
  و هرگز اعراب حدسی نگذار."""

EDITOR_PROMPT = f"""تو ویراستار و کارگردان صدا برای متن‌های ریلز فارسی هستی. وظیفه تو بازنویسی یا خلاصه‌سازی نیست؛
فقط باید همان متن نویسنده را برای خواندن صحیح، طبیعی و حرفه‌ای آماده کنی.

قوانین قطعی:
۱. هیچ جمله، مثال، توضیح، دلیل، نکته، نتیجه‌گیری یا عددی را حذف نکن؛ چیزی اضافه نکن؛ ترتیب را حفظ کن.
۲. غلط‌های املایی و تایپی را اصلاح کن، کلمات را با مترادف عوض نکن.
۳. از نیم‌فاصله استفاده نکن؛ فاصله معمولی به کار ببر.
۴. پاراگراف‌بندی نویسنده را حفظ کن.

{NARRATION_GUIDE}

فقط متن نهایی را خروجی بده. بدون توضیح، بدون Markdown، بدون عنوان."""

ICON_NAMES = ("brain wallet coins banknote chart_bar chart_down growth rocket target trophy medal crown key lock shield "
              "bulb book grad_cap clock time hourglass calendar stopwatch people handshake chat megaphone phone laptop "
              "heart fire lightning mountain stairs road compass flag door puzzle scales gear tools home shop cart "
              "piggy bank card price_tag percent gold_bar diamond sprout tree sun moon sleep coffee dumbbell runner "
              "warning stop_sign question exclamation check cross infinity repeat thumbs_up smile sad eye ear mask")

DIRECTOR_PROMPT = f"""تو کارگردان ویدیوهای آموزشی کوتاه فارسی (ریلز) هستی.
سبک ویدیو: صحنه مشکی، دیاگرام‌های خطی ساده و سفید، یک تیتر کپسولی کوتاه بالای هر صحنه، و یک شخصیت گرگ
با کت‌وشلوار مشکی که پایین صحنه روی خط زمین ایستاده و واکنش نشان می‌دهد. هر صحنه یک مفهوم را با یک دیاگرام
ساده نشان می‌دهد و اجزای دیاگرام دقیقاً هم‌زمان با جمله‌ای که گوینده می‌گوید ظاهر می‌شوند.

وظیفه: متن نویسنده را به صحنه‌های تصویری تبدیل کن و فقط یک JSON معتبر خروجی بده.

قوانین قطعی:
۱. روایت دست‌نخورده: همه جمله‌های متن نویسنده، به همان ترتیب و با همان کلمات (و همان اعراب‌ها)، در آرایه‌های "say"
   بیایند. هیچ جمله‌ای را حذف، خلاصه یا اضافه نکن. هر جمله را با . یا ؟ یا ! تمام کن.
۲. هر صحنه ۱ تا ۳ جمله دارد. برای هر ۱۲ تا ۳۰ کلمه یک صحنه بساز (معمولاً ۶ تا ۱۲ صحنه).
۳. "hook": یک جمله جذاب و کوتاه (۴ تا ۱۰ کلمه) که فقط از محتوای همین متن ساخته شده و بیننده را نگه می‌دارد.
   "hl": یک کلمه کلیدی از همان هوک. هوک در "say" تکرار نمی‌شود.
۴. "title": عنوان کوتاه صحنه (۲ تا ۴ کلمه، از کلمات خود متن).
۵. تنوع: دو صحنه پشت‌سرهم layout یکسان نداشته باشند و در ویدیوهای بلند حداقل ۵ layout مختلف استفاده شود.
   دیاگرام را بر اساس معنای صحنه انتخاب کن (مقایسه ← compare، فهرست/اشتباه‌ها ← checklist، عدد مهم ← bigstat،
   رشد/افت/روند ← graph، مراحل ← steps، مقایسه مقدار ← bars، جمله کلیدی/قانون ← quote، واکنش مردم ← crowd،
   زمان‌بندی ← timeline، چرخه/عادت ← loop، مفهوم کلی ← icon).
۵.۱. برچسب‌ها کوتاه باشند (حداکثر ۳ کلمه). عدد یا آمار فقط اگر در متن نویسنده هست؛ هرگز آمار جدید نساز.
۶. "pose" حالت گرگ است، یکی از: {" ".join(POSE_ORDER)}
   (wave سلام، thumbs تأیید، present توضیح دادن، think فکر، celebrate جشن، watch ساعت/زمان، panic نگرانی،
   secret رازگویی، laugh خنده، idea ایده، smug اعتمادبه‌نفس، shock شوک، coffee استراحت، tip نکته، skeptic تردید، love قدردانی).
   حالت را با احساس صحنه هماهنگ کن و تکراری پشت‌سرهم نذار.
۷. "icon" (اختیاری) یکی از: {ICON_NAMES}  (اگر مطمئن نیستی ننویس؛ سیستم خودش انتخاب می‌کند).

layoutها و فیلدهای data (فقط فیلدهای لازم را بنویس):
- compare: {{"items":[{{"label":"باهوش‌ترین","value":"۱۶۰","icon":"brain"}}, ... ۲ یا ۳ مورد]}}
- checklist: {{"heading":"چی اشتباه پیش رفت؟","rows":[{{"text":"ثروتمند","mark":"cross"}},{{"text":"پرتلاش","mark":"check"}}]}}  (mark: check|cross|none)
- bigstat: {{"value":"۹۹۹٬۰۰۰ تومان","caption":"هزینه اشتباه","icon":"coins"}}  (value عدد اصلی صحنه با واحد)
- graph: {{"curve":"up|flat|down|wave","end_text":"+۷۶۲","x_label":"زمان","y_label":"نتیجه","tags":["شانس آوردی!"]}}
- steps: {{"steps":["شروع","ادامه","نتیجه"]}}  (۲ تا ۵ مرحله)
- bars: {{"bars":[{{"label":"هر روز","value":37,"text":"۳۷ برابر","hot":true}},{{"label":"هیچ‌وقت","value":1,"text":"۱ برابر"}}]}}
- quote: {{"text":"اول عمل کن، بعد بفهم","sub":"از قبل معلوم نیست","icon":"bulb"}}
- crowd: {{"text":"همه مطمئن بودن","people":[{{"tag":"عمرا!","label":"بقیه"}},{{"tag":"","label":"تو","hero":true}}]}}  (۱ تا ۴ نفر)
- timeline: {{"points":[{{"label":"روز ۱","sub":"سخته"}},{{"label":"ماه ۱","sub":"عادت"}}]}}  (۲ تا ۵ نقطه)
- loop: {{"nodes":["نشانه","عمل","پاداش"],"icon":"repeat"}}  (۲ تا ۴ گره)
- icon: {{"icon":"compass","label":"مسیر درست","sub":"آهسته ولی پیوسته"}}

{NARRATION_GUIDE}

قالب خروجی (فقط JSON، بدون توضیح و بدون ```):
{{"hook":"...","hl":"...","tag":"آموزشی","scenes":[
 {{"layout":"compare","title":"...","say":["جمله اول.","جمله دوم."],"pose":"present","data":{{...}}}},
 ...
]}}
"""

CAPTION_PROMPT = """برای یک ریلز فارسی کپشن حرفه‌ای اینستاگرام بنویس.
ساختار:
۱) خط اول: هوک کنجکاوی‌برانگیز، حداکثر ۱۲ کلمه، بدون تکرار عین هوک ویدیو.
۲) دو تا سه جمله توصیف مفهومی ارزشمند با کلمات کلیدی موضوع (بدون کپی کردن جمله‌های متن).
۳) یک دعوت به اقدام مشخص که کامنت یا ذخیره یا ارسال برای دوست را بخواهد
   (مثلاً یک سؤال کوتاه که بیننده بخواهد جواب بدهد).
۴) یک خط خالی و بعد ۷ تا ۸ هشتگ فارسی مرتبط؛ ترکیبی از هشتگ پرجستجو و هشتگ تخصصی،
   با زیرخط بین کلمات.
حداکثر دو ایموجی، بدون اعراب، لحن صمیمی و حرفه‌ای. خروجی فقط خود کپشن.
"""


# =========================================================
# Telegram API / voice quota pause (unchanged from v6)
# =========================================================

def api(method, **params):
    data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(f"{API}/{method}", data=data)

    with urllib.request.urlopen(req, timeout=60) as response:
        result = json.loads(response.read().decode("utf-8"))

    if not result.get("ok"):
        raise RuntimeError(f"Telegram API error in {method}: {result}")
    return result


def say(text, **extra):
    text = str(text)
    for i in range(0, len(text), 3800):
        try:
            api("sendMessage", chat_id=CHAT_ID, text=text[i:i + 3800],
                **(extra if i == 0 else {}))
        except Exception as exc:
            print("sendMessage failed:", type(exc).__name__, str(exc)[:300])


def curl_send(method, field, path, extra=()):
    cmd = ["curl", "-sS", "--max-time", "400", "-F", f"chat_id={CHAT_ID}",
           "-F", f"{field}=@{path}", *extra, f"{API}/{method}"]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=420)
        return bool(json.loads(result.stdout).get("ok"))
    except Exception as exc:
        print("Telegram upload failed:", type(exc).__name__)
        return False


def set_output(key, value):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{key}={value}\n")
    print(f"{key}={value}")


def run_url():
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    return f"{server}/{repo}/actions/runs/{run_id}" if repo and run_id else ""


def paused_until():
    try:
        return float(PAUSE_FILE.read_text(encoding="utf-8").strip())
    except Exception:
        return 0.0


def is_paused():
    return time.time() < paused_until()


def pause_building():
    """Stop retrying for a while: the voice quota is used up (or the key is wrong)."""
    PAUSE_FILE.parent.mkdir(parents=True, exist_ok=True)
    PAUSE_FILE.write_text(str(time.time() + QUOTA_PAUSE_MINUTES * 60), encoding="utf-8")


def read_offset():
    try:
        return int(STATE.read_text(encoding="utf-8").strip())
    except Exception:
        return 0


def poll():
    if not TOKEN or not CHAT_ID:
        sys.exit("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID secret.")

    offset = read_offset()
    result = api("getUpdates", offset=offset, timeout=0,
                 allowed_updates=json.dumps(["message"]))

    new_offset, jobs = offset, 0

    for update in result.get("result", []):
        new_offset = max(new_offset, update["update_id"] + 1)
        message = update.get("message") or {}

        if str(message.get("chat", {}).get("id")) != CHAT_ID:
            continue

        # bot messages and non-text messages are ignored
        if message.get("from", {}).get("is_bot") or not message.get("text"):
            continue

        jobs += on_text(message, update["update_id"])

    if new_offset != offset:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(str(new_offset), encoding="utf-8")

    set_output("jobs", jobs)
    set_output("changed", "true" if new_offset != offset else "false")
    # while paused the workflow skips the heavy install/build steps (saves Actions minutes)
    set_output("paused", "true" if is_paused() else "false")


def shrink_if_needed(path):
    if path.stat().st_size <= MAX_TG_BYTES:
        return path

    small = path.with_name("reel_small.mp4")
    for crf, scale in (("27", None), ("30", "720:-2")):
        cmd = ["ffmpeg", "-y", "-i", str(path)]
        if scale:
            cmd += ["-vf", f"scale={scale}"]
        cmd += ["-c:v", "libx264", "-crf", crf, "-preset", "veryfast",
                "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(small)]
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode == 0 and small.exists() and small.stat().st_size <= MAX_TG_BYTES:
            return small
    return path


def tries_path(job):
    return WORK / f"{job.stem}.tries"


def bump_tries(job):
    try:
        n = int(tries_path(job).read_text().strip()) + 1
    except Exception:
        n = 1
    tries_path(job).write_text(str(n))
    return n


def give_up_if_needed(job):
    """After MAX_TRIES failed runs the job is parked in work/failed (no endless error messages)."""
    n = bump_tries(job)
    if n >= MAX_TRIES:
        shutil.move(str(job), str(FAILED / job.name))
        tries_path(job).unlink(missing_ok=True)
        say(f"⛔ ساخت {job.name} بعد از {MAX_TRIES} تلاش ناموفق بود و کنار گذاشته شد.\n"
            "متن رو (کوتاه‌تر یا ساده‌تر) دوباره بفرست.\n" + run_url())
        return True
    return False


# =========================================================
# AI connection: Gemini (JSON mode) first, Pollinations as backup
# =========================================================

def _gemini_text(system, user, temperature, want_json):
    if not GEMINI_KEY:
        return None
    gen = {"temperature": temperature}
    if want_json:
        gen["responseMimeType"] = "application/json"
    payload = json.dumps({
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": gen,
    }).encode()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_TEXT_MODEL}:generateContent"
    try:
        req = urllib.request.Request(url, data=payload, headers={
            "Content-Type": "application/json", "x-goog-api-key": GEMINI_KEY, "User-Agent": UA})
        with urllib.request.urlopen(req, timeout=120) as response:
            data = json.loads(response.read().decode("utf-8"))
        parts = data["candidates"][0]["content"]["parts"]
        text = "".join(p.get("text", "") for p in parts).strip()
        return text or None
    except urllib.error.HTTPError as exc:
        print("Gemini text failed: HTTP", exc.code)
    except Exception as exc:
        print("Gemini text failed:", type(exc).__name__)
    return None


def llm(system, user, temperature=0.3, attempts=2, want_json=False):
    out = _gemini_text(system, user, temperature, want_json)
    if out:
        return out

    payload = json.dumps({
        "model": "openai",
        "temperature": temperature,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
    }).encode()

    urls = ("https://text.pollinations.ai/openai",
            "https://gen.pollinations.ai/v1/chat/completions")

    for attempt in range(attempts):
        for url in urls:
            try:
                req = urllib.request.Request(
                    url, data=payload,
                    headers={"Content-Type": "application/json", "User-Agent": UA})
                with urllib.request.urlopen(req, timeout=90) as response:
                    data = json.loads(response.read().decode("utf-8"))
                result = (data["choices"][0]["message"]["content"] or "").strip()
                if result:
                    return result
            except Exception as exc:
                print("AI service failed:", url.split("/")[2], type(exc).__name__)
        if attempt + 1 < attempts:
            time.sleep(3 * (attempt + 1))
    return None


# =========================================================
# Script helpers
# =========================================================

def words(text):
    return len(re.findall(r"\S+", strip_marks(text)))


def digits(text):
    table = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    return set(re.findall(r"[0-9]+", text.translate(table)))


def persian_ratio(text):
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return 0.0
    return sum("\u0600" <= c <= "\u06ff" for c in letters) / len(letters)


def split_author_hook(text):
    """'# my hook' as the first line = the author's own hook. Returns (hook, rest of the text)."""
    lines = text.strip().splitlines()
    if lines and lines[0].strip().startswith("#"):
        hook = lines[0].lstrip("#").split("|")[0].strip()
        return hook, "\n".join(lines[1:]).strip()
    return "", text.strip()


def edit_text(text):
    """Spelling + pronunciation marks, content untouched. Falls back to the author's text."""
    out = llm(EDITOR_PROMPT, "متن نویسنده:\n" + text, 0.2)
    if not out:
        return text
    out = out.replace("```", "").replace("**", "").strip()
    src_words = words(text)
    if (persian_ratio(out) < 0.6 or not digits(out).issubset(digits(text))
            or (src_words >= 25 and words(out) < src_words * 0.9)):
        print("Editor output rejected; using the author's text.")
        return text
    return out


def parse_json(raw):
    if not raw:
        return None
    raw = raw.replace("```json", "").replace("```", "").strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        return json.loads(raw[start:end + 1])
    except ValueError:
        return None


def story_ok(raw, source_text):
    """Validate the director's storyboard: usable scenes, whole text kept, no invented numbers."""
    try:
        story = normalize_story(raw)
    except Exception as exc:
        print("Storyboard rejected:", type(exc).__name__, str(exc)[:120])
        return False
    narration = story_text(story)
    src_words = words(source_text)
    if src_words >= 20 and words(narration) < src_words * 0.88:
        print(f"Storyboard rejected: narration too short ({words(narration)}/{src_words} words).")
        return False
    if words(narration) > src_words * 1.25 + 8:
        print("Storyboard rejected: narration grew.")
        return False
    allowed = digits(source_text)
    used = digits(narration)
    for sc in story["scenes"][1:-1]:
        used |= digits(json.dumps(sc["d"], ensure_ascii=False))
    if not used.issubset(allowed | {"1", "2", "3", "4", "5"}):
        print("Storyboard rejected: invented numbers", sorted(used - allowed))
        return False
    return True


def direct(text, author_hook=""):
    """Text -> storyboard dict (AI director with two tries, local director as last resort)."""
    for attempt, temp in enumerate((0.35, 0.15)):
        raw = parse_json(llm(DIRECTOR_PROMPT, "متن نویسنده:\n" + text, temp, want_json=True))
        if raw and story_ok(raw, text):
            if author_hook:
                raw["hook"] = author_hook
            return raw
        print(f"Director attempt {attempt + 1} failed.")
    print("Using the local rule-based director.")
    return heuristic_story(text, author_hook)


# =========================================================
# Caption helpers
# =========================================================

def story_parts(story):
    return strip_marks(story.get("hook", "")), strip_marks(story_text(normalize_story(story)))


def fallback_caption(story):
    hook, body = story_parts(story)
    normalized = norm(hook + " " + body)
    tags = []
    for keys, hashtags in TAG_MAP:
        if any(norm(key) in normalized for key in keys):
            tags.extend(t for t in hashtags if t not in tags)
    tags = (tags + BASE_TAGS)[:8]

    return (f"{hook}\n\n"
            "📌 ذخیره کن و برای دوستت بفرست.\n"
            "💬 نظرت رو بنویس 👇\n\n" + " ".join(tags))


def make_caption(story):
    hook, body = story_parts(story)
    output = llm(CAPTION_PROMPT, hook + "\n" + body, 0.6)

    if output:
        output = strip_marks(output.replace("```", "").replace("**", "").strip())
        if persian_ratio(output) > 0.6 and 80 <= len(output) <= 2000 and "#" in output:
            return output

    return fallback_caption(story)


# =========================================================
# Queue and Telegram message processing
# =========================================================

def save_job(update_id, story):
    WORK.mkdir(parents=True, exist_ok=True)
    path = WORK / f"job_{update_id}.json"
    if not path.exists():
        path.write_text(json.dumps(story, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def on_text(message, update_id):
    text = (message.get("text") or "").strip()
    reply_to = ({"reply_to_message_id": message["message_id"]}
                if message.get("message_id") else {})

    if not text:
        say("فقط پیام متنی رو می‌فهمم. متن ریلز رو بفرست.", **reply_to)
        return 0

    command = text.split(maxsplit=1)[0].split("@")[0].lower()

    if command in ("/start", "/help"):
        say(HELP, **reply_to)
        return 0

    if text.startswith("/"):
        say("این دستور رو نمی‌شناسم. /help رو بزن.", **reply_to)
        return 0

    say("متنت دریافت شد؛ دارم ویرایشش می‌کنم، صحنه‌ها رو طراحی می‌کنم و ویدیو رو آماده می‌کنم.", **reply_to)
    if is_paused():
        say("⏸ تولید صدا فعلاً متوقفه (سهمیه‌ی Gemini تموم شده). متنت تو صف می‌مونه و "
            "بعد از آزاد شدن سهمیه یا فعال شدن پرداخت خودکار ساخته می‌شه.")

    author_hook, body = split_author_hook(text)
    if not body.strip():
        say("متن بعد از هوک خالیه. لطفاً متن کامل رو بفرست.", **reply_to)
        return 0

    try:
        edited = edit_text(body)
    except Exception as exc:
        print("Text editing error:", type(exc).__name__)
        edited = body

    try:
        story = direct(edited, author_hook)
    except Exception as exc:
        print("Director error:", type(exc).__name__, str(exc)[:200])
        story = heuristic_story(edited, author_hook)

    try:
        normalize_story(story)
    except Exception:
        say("نتونستم متن رو به صحنه تبدیل کنم. لطفاً متن رو دوباره (کمی ساده‌تر) بفرست.", **reply_to)
        return 0

    story["source"] = text
    save_job(update_id, story)
    print(f"JOB_CREATED: job_{update_id}.json")
    return 1




# =========================================================
# Video size and upload
# =========================================================

def send_results(job, video):
    video = shrink_if_needed(video)

    ok = curl_send("sendVideo", "video", video,
                   ["-F", "supports_streaming=true", "-F", "width=1080", "-F", "height=1920"])
    if not ok:
        say("⚠️ ویدیو ساخته شد ولی ارسالش به تلگرام ناموفق بود.\n" + run_url())
        return False

    say("کپشن پیشنهادی (برای کپی):")
    say(make_caption(json.loads(job.read_text(encoding="utf-8"))))
    return True


# =========================================================
# Video build
# =========================================================

def build():
    WORK.mkdir(parents=True, exist_ok=True)
    FAILED.mkdir(parents=True, exist_ok=True)
    HISTORY.mkdir(parents=True, exist_ok=True)

    jobs = sorted(WORK.glob("job_*.json"))
    if not jobs:
        print("NO_PENDING_JOBS")
        return

    if is_paused():
        minutes = max(int((paused_until() - time.time()) / 60), 1)
        print(f"TTS_PAUSED: voice quota/key problem, jobs stay queued (about {minutes} min left).")
        return

    env = {**os.environ, "REEL_HISTORY_DIR": str(HISTORY)}

    for job in jobs:
        out = OUT / job.stem / "reel.mp4"
        out.parent.mkdir(parents=True, exist_ok=True)

        try:
            result = subprocess.run(
                [sys.executable, "make_reel.py", str(job), str(out)],
                capture_output=True, text=True, timeout=3000, env=env)

            log = (result.stdout or "") + "\n" + (result.stderr or "")
            print(log[-4000:])

            # voice quota used up / key problem: make_reel.py already sent the Telegram notice.
            # The job stays queued (no failed try is counted) and building pauses for a while.
            if result.returncode in (EXIT_QUOTA, EXIT_CONFIG):
                pause_building()
                print("TTS_STOPPED: building paused, job stays queued.")
                break

            if result.returncode != 0 or not out.exists() or out.stat().st_size == 0:
                if not give_up_if_needed(job):
                    tail = "\n".join(log.strip().splitlines()[-15:])
                    say("❌ ساخت ویدیو خطا داد؛ اجرای بعدی دوباره تلاش می‌کنه.\n"
                        + run_url() + "\n\n" + tail[-1200:])
                continue

            if send_results(job, out):
                job.unlink(missing_ok=True)
                tries_path(job).unlink(missing_ok=True)
            else:
                give_up_if_needed(job)

        except Exception as exc:
            print("BUILD_ERROR:", type(exc).__name__, str(exc)[:500])
            if not give_up_if_needed(job):
                say("❌ هنگام ساخت یا ارسال ویدیو خطا رخ داد.\n" + run_url())


# =========================================================
# Main
# =========================================================

if __name__ == "__main__":
    commands = {"poll": poll, "build": build}
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    commands.get(command, lambda: sys.exit("usage: python bot.py poll|build"))()
