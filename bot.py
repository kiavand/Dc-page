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
                       build_story, heuristic_story, pick_toolkit, norm, normalize_story, sentences, split_scenes, story_text, strip_marks)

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

ICON_NAMES = ("handshake tools wrench hammer microscope dna telescope brain wallet coins banknote chart_bar chart_down growth rocket target trophy medal crown key lock shield "
              "bulb book grad_cap clock time hourglass calendar stopwatch people handshake chat megaphone phone laptop "
              "heart fire lightning mountain stairs road compass flag door puzzle scales gear tools home shop cart "
              "piggy bank card price_tag percent gold_bar diamond sprout tree sun moon sleep coffee dumbbell runner "
              "warning stop_sign question exclamation check cross infinity repeat thumbs_up smile sad eye ear mask")

DIRECTOR_PROMPT = f"""تو کارگردان تصویریِ ویدیوهای آموزشی کوتاه فارسی (ریلز) هستی.
سبک ویدیو: «پرونده‌های استمرار»؛ صحنه‌ی تیره‌ی طلایی، دیاگرام‌های خطی ساده، یک برچسب پرونده‌ی کوتاه بالای هر صحنه،
و گرگِ مأمور با کت‌وشلوار مشکی که پایین صحنه ایستاده و واکنش نشان می‌دهد. اجزای دیاگرام و «کلمات کلیدی» دقیقاً هم‌زمان با
گفته شدنِ کلمه‌شان ظاهر می‌شوند.

ورودی: هوک احتمالی و فهرست شماره‌دار صحنه‌ها (هر صحنه چند جمله‌ی نهایی است). متن‌ها را تغییر نده و دوباره ننویس.
وظیفه: برای هر صحنه فقط طرح تصویری بده. خروجی فقط یک JSON معتبر باشد.

قوانین:
۱. "hook": جمله‌ی کوتاه و جذاب (۴ تا ۱۰ کلمه) فقط از محتوای همین متن (اگر هوک داده شده بود همان را بنویس).
   "hl": یک کلمه‌ی کلیدی از هوک.
۲. برای هر صحنه یک شیء با "i" (شماره‌ی صحنه)، "layout"، "title" (۲ تا ۴ کلمه‌ی کوتاه و گویا، نه بریده‌ی جمله)،
   "pose"، "keys" و "data".
۳. "keys": ۱ تا ۳ کلمه‌ی کلیدی مهم صحنه، دقیقاً با همان املای متن صحنه (یک کلمه یا دو کلمه)، به ترتیب گفته شدن؛
   هر کدام با "icon" مناسب (اختیاری). این کلمات به‌صورت تصویر + برچسب ظاهر می‌شوند، پس اسم‌ها و مفاهیم تصویری‌پذیر
   انتخاب کن (اختاپوس، قلب، خون، مغز، پول، زمان ...) نه فعل و قید.
۴. تنوع: ابزارهای مجاز همین ویدیو فقط اینهاست: @@TOOLKIT@@
   فقط از همین‌ها استفاده کن. دو صحنه پشت‌سرهم layout یکسان نداشته باشند (به‌جز icon)، هر ابزار حداکثر دو بار، و ابزارهای
   graph، compare، checklist و bars حداکثر یک بار در کل ویدیو. هدف این است که هر ویدیو از ابتدا تا انتها با ویدیوهای دیگر فرق کند.
   دیاگرام را از روی معنای صحنه انتخاب کن (مقایسه یا دو وجه ← compare، درست و غلط ← checklist، مثال واقعی ← example، فهرست مرحله‌ای ← steps،
   عدد مهم ← bigstat، رشد/افت/روند ← graph، مقایسه مقدار ← bars، جمله‌ی کلیدی/قانون ← quote،
   واکنش مردم ← crowd، زمان‌بندی ← timeline، چرخه ← loop، مفهوم کلی ← icon).
۵. برچسب‌ها کوتاه (حداکثر ۳ کلمه). عدد و آمار فقط اگر در متن همان صحنه هست؛ هرگز عدد جدید نساز.
   متن داخل quote باید یک جمله‌ی کوتاه و ضربه‌ای (حداکثر ۹ کلمه) باشد، نه کپی کل صحنه.
۶. "pose" حالت گرگ است، یکی از: {" ".join(POSE_ORDER)}
   (wave سلام، thumbs تأیید، present توضیح دادن، think فکر، celebrate جشن، watch ساعت/زمان، panic نگرانی،
   secret رازگویی، laugh خنده، idea ایده، smug اعتمادبه‌نفس، shock شوک، coffee استراحت، tip نکته، skeptic تردید، love قدردانی).
   با احساس صحنه هماهنگ باشد و پشت‌سرهم تکراری نباشد. برای صحنه‌های چندجمله‌ای می‌توانی "poses" (حالت جمله‌های بعدی) بدهی.
۷. "lesson": درس امروز، یک جمله‌ی کوتاه و ماندگار (حداکثر ۱۲ کلمه) که نتیجه‌ی کل متن است؛
   "question": یک سؤال کوتاه (حداکثر ۹ کلمه) که بیننده را به نوشتن کامنت دعوت کند و به همین موضوع مربوط باشد.
   "teaser": یک جمله‌ی تعجب‌برانگیز بسیار کوتاه (۲ تا ۵ کلمه) که بالای هوک نشان داده می‌شود، مثل «باورت نمی‌شه!» یا «این یکی دیوانه‌کننده‌ست!»؛
   برای هر ویدیو متفاوت و متناسب با موضوع. "hook_pose": حالت گرگ هنگام هوک (shock، idea، think، panic، laugh، smug).
۸. "icon" اختیاری از: {ICON_NAMES}  (اگر مطمئن نیستی ننویس).

layoutها و data (فقط فیلدهای لازم):
- compare: {{"items":[{{"label":"باهوش‌ترین","value":"۱۶۰","icon":"brain"}}, ... ۲ یا ۳ مورد]}}
- checklist: {{"heading":"چی اشتباه پیش رفت؟","rows":[{{"text":"ثروتمند","mark":"cross"}},{{"text":"پرتلاش","mark":"check"}}]}}
- bigstat: {{"value":"۵۰۰ میلیون","caption":"نورون","icon":"brain"}}  (عدد اصلی صحنه با واحد)
- graph: {{"curve":"up|flat|down|wave","end_text":"+۷۶۲","x_label":"زمان","y_label":"نتیجه","tags":["..."]}}
- steps: {{"steps":["شروع","ادامه","نتیجه"]}}  (۲ تا ۵ مرحله)
- bars: {{"bars":[{{"label":"هر روز","value":37,"text":"۳۷ برابر","hot":true}},{{"label":"هیچ‌وقت","value":1,"text":"۱ برابر"}}]}}
- quote: {{"text":"اول عمل کن، بعد بفهم","sub":"از قبل معلوم نیست","icon":"bulb"}}
- crowd: {{"text":"همه مطمئن بودن","people":[{{"tag":"عمرا!","label":"بقیه"}},{{"tag":"","label":"تو","hero":true}}]}}
- timeline: {{"points":[{{"label":"روز ۱","sub":"سخته"}},{{"label":"ماه ۱","sub":"عادت"}}]}}
- loop: {{"nodes":["نشانه","عمل","پاداش"],"icon":"repeat"}}
- icon: {{"icon":"compass","label":"مسیر درست","sub":"آهسته ولی پیوسته"}}
- ring: {{"value":17,"label":"رطوبت عسل","caption":"درصد آب"}}  (درصد ۰ تا ۱۰۰ که در متن آمده)
- iceberg: {{"top":"آنچه می‌بینی","bottom":"آنچه پنهان است","items":["...","..."]}}  (دیده‌شده در برابر پنهان)
- venn: {{"a":"...","b":"...","both":"وجه مشترک"}}  (دو مجموعه و اشتراکشان)
- pyramid: {{"levels":["بالا (خاص‌ترین)","...","پایه"]}}  (۲ تا ۵ سطح)
- chat: {{"messages":[{{"who":"other","text":"..."}},{{"who":"me","text":"..."}}]}}  (گفت‌وگوی کوتاه، ۲ تا ۵ پیام)
- calendar: {{"total":28,"done":21,"miss":[9],"caption":"۲۱ روز پشت‌سرهم"}}  (زنجیره‌ی روزها؛ اعداد باید از متن باشند)
- spectrum: {{"left":"تنبلی","right":"نظم","pos":75,"label":"تو اینجایی"}}  (طیف بین دو قطب؛ pos از ۰ تا ۱۰۰)
- example: {{"label":"مثال","text":"ده دقیقه خواندن در روز، چند کتاب در سال","icon":"book"}}  (یک مثال ملموس کوتاه، حداکثر ۱۲ کلمه)

قالب خروجی (فقط JSON، بدون توضیح و بدون ```):
{{"hook":"...","hl":"...","teaser":"...","hook_pose":"shock","hook_icon":"brain","tag":"آموزشی","lesson":"...","question":"...","scenes":[
 {{"i":1,"layout":"compare","title":"...","pose":"present","keys":[{{"word":"...","icon":"brain"}}],"data":{{...}}}},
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
        answer = json.loads(result.stdout)
        if answer.get("ok"):
            return True
        why = f"{answer.get('error_code')}: {answer.get('description')}"
    except Exception as exc:          # never print exc itself: the command contains the bot token
        why = type(exc).__name__
        if "result" in locals():
            why += f" | curl exit {result.returncode}: {result.stderr[:200]}"
    why = why.replace(TOKEN, "***") if TOKEN else why
    size = Path(path).stat().st_size / 1024 / 1024
    print("Telegram upload failed:", why)
    say(f"علت خطای ارسال: {why}\nحجم فایل: {size:.1f} MB")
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

LLM_ERR = {"msg": ""}          # last AI failure, shown to the owner when the smart director cannot be used


def _gemini_text(system, user, temperature, want_json):
    if not GEMINI_KEY:
        LLM_ERR["msg"] = "GEMINI_API_KEY تنظیم نشده"
        return None
    models = [m for m in dict.fromkeys([GEMINI_TEXT_MODEL, "gemini-flash-latest", "gemini-2.5-flash", "gemini-2.0-flash"]) if m]
    for model in models:
        for thinking_off in (True, False):
            gen = {"temperature": temperature, "maxOutputTokens": 16384}
            if want_json:
                gen["responseMimeType"] = "application/json"
            if thinking_off:
                gen["thinkingConfig"] = {"thinkingBudget": 0}
            payload = json.dumps({
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": user}]}],
                "generationConfig": gen,
            }).encode()
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            try:
                req = urllib.request.Request(url, data=payload, headers={
                    "Content-Type": "application/json", "x-goog-api-key": GEMINI_KEY, "User-Agent": UA})
                with urllib.request.urlopen(req, timeout=150) as response:
                    data = json.loads(response.read().decode("utf-8"))
                cand = data["candidates"][0]
                text = "".join(p.get("text", "") for p in cand["content"]["parts"]).strip()
                if cand.get("finishReason") == "MAX_TOKENS":
                    print(f"Gemini text cut off ({model}); will try to salvage the JSON.")
                if text:
                    return text
                LLM_ERR["msg"] = f"پاسخ خالی از {model}"
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", "replace")
                print(f"Gemini text failed ({model}): HTTP {exc.code}", body[:200])
                LLM_ERR["msg"] = f"خطای {exc.code} از {model}" + (" (سهمیه‌ی متن تمام شده)" if exc.code == 429 else "")
                if exc.code == 400 and thinking_off and "thinking" in body.lower():
                    continue                         # this model has no thinkingConfig: retry without it
                if exc.code == 429:
                    return None
            except Exception as exc:
                print(f"Gemini text failed ({model}):", type(exc).__name__)
                LLM_ERR["msg"] = f"{type(exc).__name__} در اتصال به {model}"
            break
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
    """JSON from the AI. If it is damaged or cut off, salvage every complete scene object that can still be read."""
    if not raw:
        return None
    raw = raw.replace("```json", "").replace("```", "").strip()
    start = raw.find("{")
    if start < 0:
        return None
    try:
        return json.loads(raw[start:raw.rfind("}") + 1])
    except ValueError:
        pass
    out = {}
    for key in ("hook", "hl", "teaser", "hook_pose", "hook_icon", "tag", "lesson", "question"):
        m = re.search(rf'"{key}"\s*:\s*"((?:[^"\\]|\\.)*)"', raw)
        if m:
            out[key] = m.group(1)
    scenes, dec = [], json.JSONDecoder()
    m = re.search(r'"scenes"\s*:\s*\[', raw)
    pos = m.end() if m else -1
    while pos > 0:
        nxt = raw.find("{", pos)
        if nxt < 0:
            break
        try:
            obj, pos = dec.raw_decode(raw, nxt)
        except ValueError:
            break
        if isinstance(obj, dict):
            scenes.append(obj)
    if scenes:
        out["scenes"] = scenes
        print(f"Salvaged {len(scenes)} scenes from a damaged AI answer.")
        return out
    return None


def scene_prompt(groups, hook):
    lines = [f"هوک: {hook}" if hook else "هوک: (ندارد؛ خودت بساز)", "", "صحنه‌ها:"]
    for k, g in enumerate(groups, start=1):
        lines.append(f"{k}. " + " ".join(g))
    return "\n".join(lines)


def direct(text, author_hook=""):
    """Text -> (storyboard dict, AI scenes used, total scenes).
    The scenes and their sentences are cut by code (nothing can be lost); the AI only designs the picture of each
    scene. A scene without a valid AI plan gets the local director."""
    groups = split_scenes(text)
    if not groups:
        raise ValueError("no scenes")
    plan = None
    LLM_ERR["msg"] = ""
    toolkit = pick_toolkit(text)
    print("Toolkit of this reel:", " ".join(toolkit))
    prompt = DIRECTOR_PROMPT.replace("@@TOOLKIT@@", " ، ".join(toolkit))
    for temp in (0.35, 0.15):
        plan = parse_json(llm(prompt, scene_prompt(groups, author_hook), temp, want_json=True))
        if plan and plan.get("scenes"):
            break
        print("Director returned nothing usable.")
        plan = None
    hook = author_hook or strip_marks(str((plan or {}).get("hook") or "")).strip()
    hl = str((plan or {}).get("hl") or "")
    if not hook:                                   # no hook anywhere: first sentence, spoken once
        first = groups[0][0]
        hook = clip(re.split(r"[.؟?!]", first)[0], 80)
        if len(groups[0]) > 1:
            groups[0] = groups[0][1:]
    story, used = build_story(groups, plan, hook, hl, str((plan or {}).get("tag") or ""), allowed=toolkit)
    print(f"Director: {used}/{len(groups)} scenes use the AI plan.")
    if used == 0 and not LLM_ERR["msg"]:
        LLM_ERR["msg"] = "پاسخ هوش مصنوعی قابل استفاده نبود"
    return story, used, len(groups)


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

    used = total = 0
    try:
        story, used, total = direct(edited, author_hook)
    except Exception as exc:
        print("Director error:", type(exc).__name__, str(exc)[:200])
        story = heuristic_story(edited, author_hook)

    try:
        normalize_story(story)
    except Exception:
        say("نتونستم متن رو به صحنه تبدیل کنم. لطفاً متن رو دوباره (کمی ساده‌تر) بفرست.", **reply_to)
        return 0

    if total and used < total:
        why = f"\nعلت: {LLM_ERR['msg']}" if LLM_ERR["msg"] and used == 0 else ""
        say(f"ℹ️ طراحی هوشمند برای {total - used} صحنه از {total} صحنه در دسترس نبود؛ برای اون‌ها چیدمان ساده استفاده شد.{why}")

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
                [sys.executable, "make_wolf.py", str(job), str(out)],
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
