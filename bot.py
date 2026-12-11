"""Automatic Telegram-to-Reels driver (v8 - Expressive Wolf & Dynamic Accent Edition).

Usage:
  python bot.py poll   # receive text, structure into visual scenes, queue job
  python bot.py build  # render queued jobs and send them to Telegram
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

from make_reel import EXIT_CONFIG, EXIT_QUOTA, UA, fix_persian, norm, strip_marks

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
API = f"https://api.telegram.org/bot{TOKEN}"

STATE = Path("state/offset.txt")
PAUSE_FILE = Path("state/tts_pause_until.txt")
HISTORY = Path("state/history")
WORK = Path("work")
FAILED = WORK / "failed"
OUT = Path("out")

MAX_TG_BYTES = 48 * 1024 * 1024
MAX_TRIES = 3
QUOTA_PAUSE_MINUTES = int(os.environ.get("QUOTA_PAUSE_MINUTES", "60") or 60)

VALID_VISUALS = {"compare", "checklist", "choice", "curve", "steps", "launch", "stat", "verdict"}
VALID_WOLVES = {
    "happy", "sad", "cry", "upset", "question",
    "understand", "fear", "run", "choice", "suit", "none"
}
VALID_DIRS = {"up", "down", "left", "right", "up_left", "up_right", "none"}

BASE_TAGS = ["#ریلز", "#آقای_استمرار", "#رشد_فردی"]

TAG_MAP = [
    (("نتورک", "شبکه سازی", "ارتباطات"), ["#نتورک_مارکتینگ", "#ارتباط_موثر"]),
    (("تیمسازی", "تیم"), ["#تیم_سازی", "#کار_تیمی"]),
    (("رهبر", "لیدر", "مدیریت"), ["#رهبری", "#مدیریت"]),
    (("انگیزه", "موفقیت", "هدف", "شکست", "اشتباه"), ["#موفقیت", "#انگیزشی"]),
    (("پول", "درآمد", "ثروت", "سرمایه", "پس انداز", "هزینه"), ["#ثروت", "#مدیریت_مالی", "#هوش_مالی"]),
    (("کسب و کار", "کسبوکار", "فروش", "مشتری", "بازاریابی"), ["#کسب_و_کار", "#بازاریابی", "#فروش"]),
    (("عادت", "استمرار", "تداوم", "پشتکار"), ["#استمرار", "#عادت", "#پشتکار"]),
    (("تمرکز", "ذهن", "فکر", "ذهنیت"), ["#ذهنیت_رشد", "#تمرکز"]),
    (("زمان", "وقت", "برنامه ریزی"), ["#برنامه_ریزی", "#مدیریت_زمان"]),
]

HELP = (
    "سلام! متن ریلز رو بفرست.\n\n"
    "ربات متن رو به صحنه‌های متنوع تبدیل می‌کنه؛ با تیترهای کپسولی، رنگ‌های جذاب، "
    "نمادهای تیک صحیح و ضربدر غلط، و شخصیت گرگ آقای استمرار با ری‌اکشن‌ها و اشاره‌های متنوع.\n\n"
    "• متن ساده بفرست تا خودش صحنه‌بندی کنه.\n"
    "• یا با قالب دقیق بنویس:\n"
    "  # هوک ویدیو | برچسب\n"
    "  [choice | question | up_right] انتخاب درست :: متن صحنه"
)

DIRECTOR_PROMPT = """تو کارگردان هنری و سناریونویس ریلزهای آموزشی و انگیزشی پیج «آقای استمرار» هستی.
سبک ویدیو: پس‌زمینه مشکی مینیمال با دانه‌بندی و رنگ‌های تأکیدی جذاب و پویا، خط نقطه‌چین در پایین کادر، تیتر کپسولی در بالا، المان‌های گرافیکی و نمادهای تیک صحیح (✓) و ضربدر غلط (✕) در وسط، و شخصیت یک گرگ مینیمال با کلاه کپ در پایین کادر.

وظیفه تو: متن نویسنده را بدون حذف یا خلاصه کردن حتی یک جمله، نکته یا عدد، به صحنه‌های کوتاه (هر صحنه ۱ تا ۲ جمله کوتاه) تقسیم کن و برای هر صحنه گرافیک، حالت/ری‌اکشن گرگ و جهت اشاره گرگ را مشخص کن.

قالب خروجی اجباری:
خط اول:
# هوک کوتاه و کنجکاوی‌برانگیز | موضوع
سپس برای هر صحنه یک خط دقیقاً با این ساختار:
[VISUAL | WOLF | DIR] تیتر کپسولی کوتاه :: متن کامل گفتار گوینده

مقادیر مجاز VISUAL:
- compare : مقایسه دو مفهوم کنار هم
- checklist : لیست چند مورد با تیک صحیح و ضربدر غلط
- choice : انتخاب بین دو گزینه یا مسیر (همراه با تیک و ضربدر)
- verdict : تأیید یک کار درست (تیک) یا رد یک کار غلط (ضربدر)
- curve : نمودار رشد یا تغییر در طول زمان
- steps : حرکت قدم‌به‌قدم روی پله‌ها و مسیر
- launch : شروع سریع، نسخه ۱ و ۲ و حرکت رو به جلو
- stat : نمایش عدد، درصد یا قانون مهم

مقادیر مجاز WOLF:
- happy : خوشحال و پرانرژی
- sad : غمگین
- cry : گریه کردن (برای شکست سنگین یا حسرت)
- upset : ناراحت، دلخور یا کلافه
- question : سوالی و کنجکاو
- understand : فهمیدن و روشن شدن موضوع (جرقه ایده)
- fear : ترس و نگرانی
- run : دویدن و سرعت عمل
- choice : حالت دوراهی و انتخاب
- suit : کت‌وشلوار رسمی و مطمئن (برای نتیجه و جمع‌بندی)
- none : بدون گرگ (در حدود ۱۵ تا ۲۰ درصد صحنه‌ها برای تمرکز کامل روی نمودار یا مسیر)

مقادیر مجاز DIR (جهت اشاره گرگ):
- up : اشاره به بالا (تیتر یا عدد بالا)
- down : اشاره به پایین (متن یا خط نقطه‌چین)
- left : اشاره به چپ
- right : اشاره به راست
- up_left : اشاره به بالا-چپ
- up_right : اشاره به بالا-راست
- none : بدون اشاره خاص

قوانین قطعی:
1. تمام محتوا، مثال‌ها، جمله‌ها و عددهای نویسنده را کامل حفظ کن.
2. تیتر کپسولی حداکثر ۴ کلمه باشد.
3. از نیم‌فاصله استفاده نکن (سیستم خودش تنظیم می‌کند).
4. فقط خطوط قالب بالا را خروجی بده؛ هیچ توضیح اضافه ننویس.
"""

CAPTION_PROMPT = """برای یک ریلز فارسی پیج «آقای استمرار (Mr.Continuity)» کپشن حرفه‌ای بنویس.
ساختار:
۱) خط اول: هوک کنجکاوی‌برانگیز (حداکثر ۱۲ کلمه).
۲) دو تا سه جمله کوتاه و ارزشمند درباره پیام اصلی ویدیو.
۳) یک سؤال یا دعوت به اقدام کوتاه برای کامنت و ذخیره.
۴) یک خط خالی و ۷ تا ۸ هشتگ فارسی مرتبط با زیرخط.
حداکثر دو ایموجی، بدون اعراب، خروجی فقط خود کپشن.
"""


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
    PAUSE_FILE.parent.mkdir(parents=True, exist_ok=True)
    PAUSE_FILE.write_text(str(time.time() + QUOTA_PAUSE_MINUTES * 60), encoding="utf-8")


def llm(system, user, temperature=0.35, attempts=2):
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
                with urllib.request.urlopen(req, timeout=75) as response:
                    data = json.loads(response.read().decode("utf-8"))
                result = (data["choices"][0]["message"]["content"] or "").strip()
                if result:
                    return result
            except Exception as exc:
                print("AI service failed:", url.split("/")[2], type(exc).__name__)
        if attempt + 1 < attempts:
            time.sleep(3 * (attempt + 1))
    return None


def sentences_of(text):
    parts = re.split(r"(?<=[.!؟?…])\s+", " ".join(text.split()))
    return [p.strip() for p in parts if p.strip()]


def ensure_end(line):
    line = line.rstrip()
    return line if not line or re.search(r"[.!؟?…؛:،,]$", line) else line + "."


def infer_wolf_and_dir(body):
    t = norm(body)
    if any(k in t for k in ("گریه", "اشک", "حسرت")):
        return "cry", "down"
    if any(k in t for k in ("غم", "ناامید", "از دست")):
        return "sad", "down"
    if any(k in t for k in ("ناراحت", "عصبانی", "کلافه", "غلط", "اشتباه")):
        return "upset", "up"
    if "؟" in body or any(k in t for k in ("چرا", "چطور", "مگه", "آیا", "سوال")):
        return "question", "up"
    if any(k in t for k in ("فهمید", "متوجه", "راز", "نکته", "ایده")):
        return "understand", "up_right"
    if any(k in t for k in ("ترس", "میترس", "نگران", "ریسک")):
        return "fear", "left"
    if any(k in t for k in ("سریع", "سرعت", "حرکت", "شروع", "اقدام")):
        return "run", "right"
    if any(k in t for k in ("انتخاب", "تصمیم", "گزینه", "دوراهی")):
        return "choice", "up_left"
    if any(k in t for k in ("خوشحال", "موفق", "عالی", "پیروز", "نتیجه")):
        return "happy", "up"
    return "suit", "none"


def polish_script(script):
    out = []
    for raw in script.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            out.append(fix_persian(line))
            continue

        vis, wlf, pdir = "stat", "happy", "up"
        m = re.match(r"^\[([^\]]+)\]\s*(.*)$", line)
        if m:
            parts = [p.strip().lower() for p in m.group(1).split("|")]
            if parts and parts[0] in VALID_VISUALS:
                vis = parts[0]
            if len(parts) > 1 and parts[1] in VALID_WOLVES:
                wlf = parts[1]
            if len(parts) > 2 and parts[2] in VALID_DIRS:
                pdir = parts[2]
            line = m.group(2).strip()

        if "::" in line:
            title, body = [x.strip() for x in line.split("::", 1)]
        else:
            words_list = fix_persian(line).split()
            title = " ".join(words_list[:3])
            body = line

        if not m:
            wlf, pdir = infer_wolf_and_dir(body)

        out.append(f"[{vis} | {wlf} | {pdir}] {fix_persian(title)} :: {ensure_end(fix_persian(body))}")
    return "\n".join(out) + "\n"


def auto_format(text):
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if not lines:
        return ""
    if any(l.startswith("#") for l in lines):
        return polish_script("\n".join(lines))

    paragraphs = [" ".join(p.split()) for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]
    first = sentences_of(paragraphs[0]) or [paragraphs[0]]
    hook = first[0]

    raw_scenes = []
    if len(paragraphs) > 1:
        rest = " ".join(first[1:]).strip()
        raw_scenes = ([rest] if rest else []) + paragraphs[1:]
    else:
        pool, cur = first[1:] or first, []
        for s in pool:
            if cur and (len(cur) >= 2 or len(" ".join(cur + [s])) > 130):
                raw_scenes.append(" ".join(cur))
                cur = []
            cur.append(s)
        if cur:
            raw_scenes.append(" ".join(cur))
    if not raw_scenes:
        raw_scenes = [" ".join(paragraphs)]

    vis_cycle = ["compare", "choice", "checklist", "steps", "verdict", "launch", "curve", "stat"]
    formatted = [f"# {hook.rstrip('.،')} | آموزشی"]
    for idx, sc in enumerate(raw_scenes):
        if "::" in sc:
            formatted.append(sc)
        else:
            vis = vis_cycle[idx % len(vis_cycle)]
            wlf, pdir = infer_wolf_and_dir(sc)
            if idx % 5 == 4:
                wlf = "none"
            title = " ".join(sc.split()[:3]).rstrip(".،؟!")
            formatted.append(f"[{vis} | {wlf} | {pdir}] {title} :: {sc}")
    return polish_script("\n".join(formatted))


def clean_script(output):
    if not output:
        return None
    output = output.replace("```", "").replace("**", "").strip()
    lines = output.splitlines()
    for index, line in enumerate(lines):
        if line.strip().startswith("#"):
            return "\n".join(x.rstrip() for x in lines[index:] if x.strip())
    return None


def valid_script(script):
    lines = [l.strip() for l in script.splitlines() if l.strip()]
    if len(lines) < 2 or not lines[0].startswith("#"):
        return False
    letters = [c for c in script if c.isalpha()]
    if not letters:
        return False
    persian = sum("\u0600" <= c <= "\u06ff" for c in letters)
    return persian / len(letters) > 0.55 and len(strip_marks(script).split()) >= 12


def digits(script):
    table = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    return set(re.findall(r"[0-9]+", script.translate(table)))


def words(text):
    return len(re.findall(r"\S+", text))


def hook_and_scenes(script):
    hook, tag, scenes = "", "", []
    for line in script.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("#") and not hook:
            body = line.lstrip("#").strip()
            hook, _, tag = [x.strip() for x in body.partition("|")]
        else:
            scenes.append(line)
    return hook, tag, scenes


def improve(text):
    draft = clean_script(llm(DIRECTOR_PROMPT, "متن نویسنده:\n" + text, 0.30))
    if not draft or not valid_script(draft) or not digits(draft).issubset(digits(text)):
        return None
    source_words = words(text)
    if source_words >= 25 and words(draft) < source_words * 0.85:
        return None
    return polish_script(draft)


def script_parts(job_text):
    hook, _, lines = hook_and_scenes(job_text)
    scenes = []
    for l in lines:
        l = re.sub(r"^\[[^\]]+\]\s*", "", l)
        scenes.append(l.split("::", 1)[1].strip() if "::" in l else l)
    return strip_marks(hook), [strip_marks(item) for item in scenes]


def fallback_caption(job_text):
    hook, _ = script_parts(job_text)
    normalized = norm(job_text)
    tags = []
    for keys, hashtags in TAG_MAP:
        if any(norm(key) in normalized for key in keys):
            tags.extend(t for t in hashtags if t not in tags)
    tags = (tags + BASE_TAGS)[:8]
    return (f"{hook}\n\n"
            "📌 ذخیره کن تا یادت نره و برای دوستت هم بفرست.\n"
            "💬 نظرت چیه؟ تو کامنت بنویس 👇\n\n" + " ".join(tags))


def make_caption(job_text):
    hook, scenes = script_parts(job_text)
    output = llm(CAPTION_PROMPT, hook + "\n" + "\n".join(scenes), 0.6)
    if output:
        output = strip_marks(output.replace("```", "").replace("**", "").strip())
        letters = [c for c in output if c.isalpha()]
        persian = sum("\u0600" <= c <= "\u06ff" for c in letters)
        if letters and persian / len(letters) > 0.6 and 80 <= len(output) <= 2000 and "#" in output:
            return output
    return fallback_caption(job_text)


def read_offset():
    try:
        return int(STATE.read_text(encoding="utf-8").strip())
    except Exception:
        return 0


def save_job(update_id, script):
    WORK.mkdir(parents=True, exist_ok=True)
    path = WORK / f"job_{update_id}.txt"
    if not path.exists():
        path.write_text(script, encoding="utf-8")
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

    say("🐺 متنت دریافت شد؛ دارم صحنه‌ها، رنگ‌ها و ری‌اکشن‌های گرگ آقای استمرار رو می‌سازم...", **reply_to)
    if is_paused():
        say("⏸ تولید صدا فعلاً متوقفه (سهمیه‌ی Gemini تموم شده). متنت تو صف می‌مونه.")

    try:
        edited = improve(text)
    except Exception as exc:
        print("Text editing error:", type(exc).__name__)
        edited = None

    script = edited if edited else auto_format(text)
    if not script.strip():
        say("نتونستم متن رو آماده کنم. لطفاً متن رو دوباره بفرست.", **reply_to)
        return 0

    save_job(update_id, script)
    print(f"JOB_CREATED: job_{update_id}.txt")
    return 1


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
        if message.get("from", {}).get("is_bot") or not message.get("text"):
            continue
        jobs += on_text(message, update["update_id"])

    if new_offset != offset:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(str(new_offset), encoding="utf-8")

    set_output("jobs", jobs)
    set_output("changed", "true" if new_offset != offset else "false")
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


def send_results(job, video):
    video = shrink_if_needed(video)
    ok = curl_send("sendVideo", "video", video,
                   ["-F", "supports_streaming=true", "-F", "width=1080", "-F", "height=1920"])
    if not ok:
        say("⚠️ ویدیو ساخته شد ولی ارسالش به تلگرام ناموفق بود.\n" + run_url())
        return False
    say("کپشن پیشنهادی (برای کپی):")
    say(make_caption(job.read_text(encoding="utf-8")))
    return True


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
    n = bump_tries(job)
    if n >= MAX_TRIES:
        shutil.move(str(job), str(FAILED / job.name))
        tries_path(job).unlink(missing_ok=True)
        say(f"⛔ ساخت {job.name} بعد از {MAX_TRIES} تلاش ناموفق بود.\n" + run_url())
        return True
    return False


def build():
    WORK.mkdir(parents=True, exist_ok=True)
    FAILED.mkdir(parents=True, exist_ok=True)
    HISTORY.mkdir(parents=True, exist_ok=True)

    jobs = sorted(WORK.glob("job_*.txt"))
    if not jobs:
        print("NO_PENDING_JOBS")
        return

    if is_paused():
        minutes = max(int((paused_until() - time.time()) / 60), 1)
        print(f"TTS_PAUSED: about {minutes} min left.")
        return

    env = {**os.environ, "REEL_HISTORY_DIR": str(HISTORY)}
    for job in jobs:
        out = OUT / job.stem / "reel.mp4"
        out.parent.mkdir(parents=True, exist_ok=True)
        try:
            result = subprocess.run(
                [sys.executable, "make_reel.py", str(job), str(out)],
                capture_output=True, text=True, timeout=2400, env=env)
            log = (result.stdout or "") + "\n" + (result.stderr or "")
            print(log[-4000:])

            if result.returncode in (EXIT_QUOTA, EXIT_CONFIG):
                pause_building()
                print("TTS_STOPPED: building paused.")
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


if __name__ == "__main__":
    commands = {"poll": poll, "build": build}
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    commands.get(command, lambda: sys.exit("usage: python bot.py poll|build"))()
