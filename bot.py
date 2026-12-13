import asyncio
import base64
import csv
import html
import json
import logging
import math
import os
import re
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import urllib.request
import urllib.parse
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.enums import ParseMode
from aiogram.filters import CommandStart, Command
from aiogram.client.default import DefaultBotProperties
from aiogram.types import Message, InlineKeyboardButton, InlineKeyboardMarkup, CallbackQuery, BotCommand, WebAppInfo

BASE = Path(__file__).resolve().parent
CSV_PATH = BASE / "data" / "assortment.csv"
BOT_TOKEN = os.getenv("BOT_TOKEN", "").replace("\ufeff", "").strip().strip("\"").strip("'").strip()
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "openrouter/free")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.6-flash")
SUPABASE_URL = os.getenv("SUPABASE_URL", "").rstrip("/")
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "").strip()
WEBAPP_URL = os.getenv("WEBAPP_URL", "https://hookah-guest-bot1.onrender.com/webapp/index.html").strip()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", force=True)
logger = logging.getLogger("hookah_bot")

def start_health_server():
    try:
        port = int(os.getenv("PORT", "10000"))
    except ValueError:
        port = 10000

    class Handler(BaseHTTPRequestHandler):
        def _send(self, body, content_type, status=200):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_GET(self):
            path = urllib.parse.urlparse(self.path).path
            if path in {"/webapp", "/webapp/", "/"}:
                path = "/webapp/index.html"
            if path == "/webapp/index.html":
                try:
                    body = (BASE / "webapp" / "index.html").read_bytes()
                    self._send(body, "text/html; charset=utf-8")
                except OSError:
                    self._send(b"Mini App file is unavailable", "text/plain; charset=utf-8", 500)
                return
            if path == "/health":
                self._send(b'{"status":"ok","service":"hookah-guest-bot1"}', "application/json; charset=utf-8")
                return
            self._send(b'{"status":"ok","service":"hookah-guest-bot1"}', "application/json; charset=utf-8")

        def do_HEAD(self):
            self.do_GET()

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    thread = threading.Thread(target=server.serve_forever, name="render-health", daemon=True)
    thread.start()
    print(f"Health server listening on 0.0.0.0:{port}", flush=True)


with CSV_PATH.open("r", encoding="utf-8-sig", newline="") as f:
    ASSORTMENT = [r for r in csv.DictReader(f) if r.get("Бренд") and r.get("Название")]

sessions = {}
_whisper_model = None

BOWL_PHOTOS = {
    "классическая": "https://smokestationchicago.com/cdn/shop/products/egyptian-clay-hookah-bowl-sku-634-16552480931978.jpg?v=1593616062",
    "phunnel": "https://upload.wikimedia.org/wikipedia/commons/d/dc/Shisha_Phunnel_Kopf.jpg",
}
BOWL_PHOTO_CREDITS = {
    "классическая": "Фото: Smoke Station — классическая египетская чаша.",
    "phunnel": "Фото: HookahFloW / Wikimedia Commons, CC BY-SA 4.0.",
}

CURATED_PAIRINGS = [
    {"name":"Raspberry + Pinkman + Grapefruit","terms":["малина","pinkman","грейпфрут"],"ratio":["30%","30%","40%"],"source":"Hookah House"},
    {"name":"Strawberry Jam + Guava","terms":["клубничный джем","гуава"],"ratio":["70%","30%"],"source":"Fumari"},
    {"name":"Watermelon + Guava","terms":["арбуз","гуава"],"ratio":["50%","50%"],"source":"Fumari"},
    {"name":"Watermelon + Strawberry Jam","terms":["арбуз","клубничный джем"],"ratio":["60%","40%"],"source":"Fumari"},
    {"name":"Strawberry Jam + Banana Custard","terms":["клубничный джем","банан"],"ratio":["40%","60%"],"source":"Fumari"},
    {"name":"Strawberry Jam + Purple Grape + Watermelon","terms":["клубничный джем","виноград","арбуз"],"ratio":["40%","40%","20%"],"source":"Fumari"},
    {"name":"Watermelon + Guava + Mint","terms":["арбуз","гуава","мята"],"ratio":["30%","40%","30%"],"source":"Fumari"},
    {"name":"Strawberry Jam + Limoncello + White Peach","terms":["клубничный джем","лимончелло","белый персик"],"ratio":["20%","60%","20%"],"source":"Fumari"},
    {"name":"Watermelon + Mojito + Strawberry Jam","terms":["арбуз","мохито","клубничный джем"],"ratio":["20%","30%","50%"],"source":"Fumari"},
]

AI_SYSTEM = """
Ты — AI-мастер кальяна премиального заведения. Веди живой разговор, а не анкету.

Правила:
- Мат, грубая и неформальная речь — это нормальное обращение гостя, а не повод игнорировать запрос или отказываться отвечать. Извлекай смысл как из обычной фразы, мат используй только как усилитель эмоции ("охрененно крепкий" = очень крепкий), не включай нецензурные слова в свой "reply".
- Явное "не хочу", "не люблю", "без", аллергия = абсолютный запрет.
- Не возвращай запрещённое в desired_terms.
- Не выдумывай наличие, бренды, вкусы или рецепты: каталог проверяется кодом.
- Новое явное пожелание важнее старого.
- "воздух", "детский", "максимально лёгкий" = 1/10.
- "лёгкий" = 2–3/10; "средний" = 4–6/10; "крепкий" = 7–9/10; "очень крепкий", "убойный" = 10/10.
- Если названа крепость диапазоном (например, «5–6»), сохрани среднее значение (для 5–6 это 6) в strength_level и сам диапазон в strength.
- «чайное», «чайный», «чай» = вкусовая ось «чай».
- «тропическое», «тропический», «тропики» = вкусовая ось «тропики».
- "классика" = классическая чаша.
- "ягоды с тропиками" = две положительные оси одновременно.
- Различай чистые ягоды и фрукты от десертных сочетаний с йогуртом, сливками, выпечкой. Свежесть — самостоятельный акцент. Новогоднее настроение интерпретируй как сезонный цитрусово-ягодный профиль, если гость не указал другое. Не обещай точную крепость. При запросе нескольких вкусовых направлений предложи одно связное сочетание.
- Отвечай естественно, 1–3 предложения. Не задавай вопрос, если данных достаточно.

Верни ТОЛЬКО JSON:
{
 "reply": "естественная реплика гостю",
 "name": "",
 "desired_terms": [],
 "desired_categories": [],
 "excluded_terms": [],
 "allergies": [],
 "bowl": null,
 "strength": null,
 "strength_level": null,
 "sweetness": null,
 "freshness": null,
 "frequency": null,
 "mood": null,
 "style": null,
 "ready": false,
 "missing": [],
 "clarifying_question": ""
}
"""

def norm(s):
    return re.sub(r"\s+", " ", str(s or "").strip().lower())

def now_iso():
    return datetime.now(timezone.utc).isoformat()

def empty_profile():
    return {
        "desired_terms": [], "desired_categories": [], "excluded_terms": [],
        "allergies": [], "bowl": None, "strength": None, "strength_level": None,
        "sweetness": None, "freshness": None, "frequency": None, "mood": None
    }

def empty_memory(user_id, message):
    return {
        "user_id": user_id,
        "name": (message.from_user.first_name or "").strip(),
        "username": (message.from_user.username or "").strip(),
        "style": "дружелюбно",
        "likes": [], "dislikes": [], "allergies": [],
        "usual_strength": None, "usual_bowl": None,
        "favorite_flavors": [], "favorite_mixes": [], "last_hookahs": [],
        "visit_count": 0, "last_seen": now_iso()
    }

def merge_unique(old, new):
    out = list(old or [])
    for item in new or []:
        item = str(item).strip()
        if item and norm(item) not in {norm(x) for x in out}:
            out.append(item)
    return out

def as_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return norm(value) in {"true", "1", "yes", "да"}
    return False

def merge_profile(old, data):
    p = dict(old)
    for key in ("desired_terms", "desired_categories", "excluded_terms", "allergies"):
        p[key] = merge_unique(p.get(key), data.get(key))
    blocked = {norm(x) for x in p["excluded_terms"] + p["allergies"]}
    p["desired_terms"] = [x for x in p["desired_terms"] if norm(x) not in blocked]
    for key in ("bowl", "strength", "strength_level", "sweetness", "freshness", "frequency", "mood"):
        value = data.get(key)
        if value is not None and norm(value) not in {"null", "none"}:
            p[key] = value
    return p

def supabase_request(method, path, body=None, params=""):
    if not SUPABASE_URL or not SUPABASE_KEY:
        return None

    payload = None if body is None else json.dumps(body, ensure_ascii=False).encode()
    headers = {
        "apikey": SUPABASE_KEY,
        "Authorization": "Bearer " + SUPABASE_KEY,
        "Content-Type": "application/json",
        "Prefer": "resolution=merge-duplicates,return=minimal",
    }

    for attempt in range(2):
        req = urllib.request.Request(
            SUPABASE_URL + path + params,
            data=payload,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                raw = r.read().decode()
                return json.loads(raw) if raw else True
        except urllib.error.HTTPError as e:
            if e.code in {408, 409, 429, 500, 502, 503, 504} and attempt == 0:
                logger.warning("Supabase %s %s transient HTTP %s; retrying once", method, path, e.code)
                continue
            logger.warning("Supabase %s %s failed: HTTP %s", method, path, e.code)
            return None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            if attempt == 0:
                logger.warning("Supabase %s %s network error; retrying once: %s", method, path, e)
                continue
            logger.warning("Supabase %s %s failed after retry: %s", method, path, e)
            return None
        except Exception as e:
            logger.warning("Supabase %s %s failed: %s", method, path, e)
            return None

    return None

NEW_VISIT_GAP_HOURS = 4

def is_new_visit(memory):
    last_seen = memory.get("last_seen")
    if not last_seen:
        return True
    try:
        last_dt = datetime.fromisoformat(str(last_seen).replace("Z", "+00:00"))
    except Exception:
        return True
    if last_dt.tzinfo is None:
        last_dt = last_dt.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - last_dt).total_seconds() > NEW_VISIT_GAP_HOURS * 3600


def load_memory(user_id, message):
    fallback = empty_memory(user_id, message)
    if not SUPABASE_URL or not SUPABASE_KEY:
        return fallback
    rows = supabase_request("GET", "/rest/v1/guest_memory",
                             params=f"?user_id=eq.{int(user_id)}&select=*")
    return rows[0] if isinstance(rows, list) and rows else fallback

def save_memory(memory):
    if not SUPABASE_URL or not SUPABASE_KEY:
        return
    supabase_request("POST", "/rest/v1/guest_memory", body=memory,
                     params="?on_conflict=user_id")

def update_memory(memory, data, profile, recommendations=None, increment_visit=False):
    if data.get("name"):
        memory["name"] = str(data["name"]).strip()
    if data.get("style"):
        memory["style"] = str(data["style"]).strip()
    memory["likes"] = merge_unique(memory.get("likes"),
                                    profile["desired_terms"] + profile["desired_categories"])
    memory["dislikes"] = merge_unique(memory.get("dislikes"), profile["excluded_terms"])
    memory["allergies"] = merge_unique(memory.get("allergies"), profile["allergies"])
    if profile.get("strength"):
        memory["usual_strength"] = profile["strength"]
    if profile.get("strength_level") is not None:
        memory["strength_level"] = int(profile["strength_level"])
    if profile.get("bowl"):
        memory["usual_bowl"] = profile["bowl"]
    if recommendations:
        recent = [r["Бренд"] + " — " + r["Название"] for r in recommendations[:3]]
        memory["last_hookahs"] = merge_unique(recent, memory.get("last_hookahs", []))[:12]
    memory["favorite_flavors"] = merge_unique(
        memory.get("favorite_flavors"), profile["desired_terms"]
    )
    if increment_visit:
        memory["visit_count"] = int(memory.get("visit_count") or 0) + 1
    memory["last_seen"] = now_iso()
    save_memory(memory)

def profile_from_memory(memory):
    return merge_profile(empty_profile(), {
        "desired_terms": memory.get("favorite_flavors", []) or memory.get("likes", []),
        "desired_categories": [],
        "excluded_terms": memory.get("dislikes", []),
        "allergies": memory.get("allergies", []),
        "bowl": memory.get("usual_bowl"), "strength": memory.get("usual_strength"),
        "strength_level": memory.get("strength_level"),
    })

def parse_ai_json(text):
    text=str(text or "").strip()
    fence=chr(96)*3
    text=re.sub(r"^"+re.escape(fence)+r"(?:json)?\s*","",text,flags=re.I)
    text=re.sub(r"\s*"+re.escape(fence)+r"$","",text)
    try: return json.loads(text)
    except json.JSONDecodeError:
        match=re.search(r"\{.*\}",text,flags=re.S)
        return json.loads(match.group(0)) if match else None

AI_REQUEST_TIMEOUT = 12

def gemini_text_request(system_prompt,user_prompt):
    if not GEMINI_API_KEY: return None
    payload={"system_instruction":{"parts":[{"text":system_prompt}]},"contents":[{"role":"user","parts":[{"text":user_prompt}]}],"generationConfig":{"temperature":0.2,"maxOutputTokens":280}}
    url="https://generativelanguage.googleapis.com/v1beta/models/"+GEMINI_MODEL+":generateContent?key="+urllib.parse.quote(GEMINI_API_KEY)
    req=urllib.request.Request(url,data=json.dumps(payload,ensure_ascii=False).encode(),headers={"Content-Type":"application/json"},method="POST")
    try:
        with urllib.request.urlopen(req,timeout=AI_REQUEST_TIMEOUT) as response: data=json.loads(response.read().decode())
        parts=data.get("candidates",[{}])[0].get("content",{}).get("parts",[])
        return parse_ai_json("".join(str(p.get("text","")) for p in parts if p.get("text")))
    except Exception as e:
        logger.warning("Gemini request failed: %s", e)
        return None

def openrouter_request(system_prompt,user_prompt):
    if not OPENROUTER_API_KEY: return None
    payload={"model":OPENROUTER_MODEL,"messages":[{"role":"system","content":system_prompt},{"role":"user","content":user_prompt}],"temperature":0.2,"max_tokens":280}
    req=urllib.request.Request("https://openrouter.ai/api/v1/chat/completions",data=json.dumps(payload,ensure_ascii=False).encode(),headers={"Content-Type":"application/json","Authorization":"Bearer "+OPENROUTER_API_KEY,"HTTP-Referer":"https://github.com/gostsmoke727-stack/hookah-guest-bot1","X-Title":"Hookah Guest Bot"},method="POST")
    try:
        with urllib.request.urlopen(req,timeout=AI_REQUEST_TIMEOUT) as response: data=json.loads(response.read().decode())
        return parse_ai_json(data["choices"][0]["message"]["content"])
    except Exception as e:
        logger.warning("OpenRouter request failed: %s", e)
        return None

async def ai_understand(session, user_text):
    prompt = (
        "ПАМЯТЬ ГОСТЯ:\n" + json.dumps(session["memory"], ensure_ascii=False) +
        "\nТЕКУЩИЙ ПРОФИЛЬ:\n" + json.dumps(session["profile"], ensure_ascii=False) +
        "\nИСТОРИЯ:\n" + json.dumps(session["history"][-10:], ensure_ascii=False) +
        "\nСООБЩЕНИЕ ГОСТЯ:\n" + user_text
    )
    # Запускаем Gemini и OpenRouter ПАРАЛЛЕЛЬНО, а не по очереди — раньше ожидание
    # могло доходить до 50 секунд (25с + 25с), если первый провайдер не отвечал.
    tasks = []
    if GEMINI_API_KEY:
        tasks.append(asyncio.create_task(asyncio.to_thread(gemini_text_request, AI_SYSTEM, prompt)))
    if OPENROUTER_API_KEY:
        tasks.append(asyncio.create_task(asyncio.to_thread(openrouter_request, AI_SYSTEM, prompt)))
    if not tasks:
        return None
    try:
        for coro in asyncio.as_completed(tasks, timeout=AI_REQUEST_TIMEOUT + 2):
            try:
                result = await coro
            except Exception:
                continue
            if result:
                for t in tasks:
                    if not t.done():
                        t.cancel()
                return result
    except asyncio.TimeoutError:
        logger.warning("ai_understand: both providers timed out, falling back to local parser")
    for t in tasks:
        if not t.done():
            t.cancel()
    return None

def canonical_term(term):
    t = norm(term)
    aliases = {
        "маракую":"маракуйя","маракуя":"маракуйя","пассифлору":"пассифлора",
        "трофимов":"trofimoff's","трофимоф":"trofimoff's","trofimoff":"trofimoff's",
        "ягодка":"ягоды","ягодки":"ягоды","ягодный":"ягоды","ягодное":"ягоды",
        "тропический":"тропики","тропическое":"тропики","тропики":"тропики",
        "чайный":"чай","чайное":"чай","чайные":"чай",
        "цитрусовый":"цитрус","цитрусовое":"цитрус",
        "свежий":"свежее","свежая":"свежее","свежее":"свежее",
        "сладкий":"сладкое","сладкая":"сладкое","сладкое":"сладкое",
        "кислый":"кислое","кислая":"кислое","кислое":"кислое",
        "классика":"классическая","классическую":"классическая","классической":"классическая",
    }
    return aliases.get(t, t)

def flavor_family(row):
    name = norm(row.get("Название"))
    desc = norm(row.get("Описание"))
    direction = norm(row.get("Направление"))
    if re.search(r"yog[hu]*rt|йогурт|custard|крем|сливоч|cookies|cookie|brownie|бисквит|печенье|cheesecake|чизкейк|мороженое|ice cream|пудинг", name + " " + desc) or "десерт" in direction:
        return "десерт"
    if norm(row.get("Категория")) == "свежий" or re.search(r"\b(?:mint|menthol|supernova)\b|мят|ментол|эвкалипт", name):
        return "свежее"
    if "ягод" in direction:
        return "ягоды"
    if "цитрус" in direction:
        return "цитрус"
    if "фрукт" in direction:
        return "фрукты"
    return direction

def profile_axes(profile):
    axes = []
    for raw in (profile.get("desired_terms") or []) + (profile.get("desired_categories") or []):
        t = canonical_term(raw)
        if re.search(r"^ягод", t):
            t = "ягоды"
        elif re.search(r"^фрукт", t):
            t = "фрукты"
        elif re.search(r"^цитрус", t):
            t = "цитрус"
        elif re.search(r"^десерт", t):
            t = "десерт"
        elif re.search(r"^троп", t):
            t = "тропики"
        elif re.search(r"^свеж", t):
            t = "свежее"
        if t and t not in axes:
            axes.append(t)
    return axes

def dessert_allowed(profile):
    return any(re.search(r"десерт|йогурт|yogurt|крем|сливоч|выпеч|печень|молоч|шоколад", t) for t in profile_axes(profile))

def term_matches(row, term):
    t = canonical_term(term)
    family = flavor_family(row)
    if re.search(r"^ягод", t):
        return family == "ягоды"
    if re.search(r"^фрукт", t):
        return family in {"фрукты", "цитрус"}
    if re.search(r"^цитрус", t):
        return family == "цитрус"
    if re.search(r"^десерт", t):
        return family == "десерт"
    if t in {"свежее", "холод", "свежесть"}:
        return family == "свежее"
    if t == "тропики" and family == "десерт":
        return False
    fields = [norm(row.get(k, "")) for k in
              ("Бренд", "Название", "Описание", "Направление", "Категория")]
    aliases = {
        "маракуйя": ["маракуй", "маракуя", "пассифлор", "passion fruit"],
        "trofimoff's": ["trofimoff", "трофимов", "трофимоф"],
        "pinkman": ["pinkman", "пинкман"],
        "клубничный джем": ["клубничный джем", "strawberry jam"],
        "гуава": ["гуава", "guava"],
        "виноград": ["виноград", "grape"],
        "банан": ["банан", "banana"],
        "лимончелло": ["лимончелло", "limoncello"],
        "белый персик": ["белый персик", "white peach", "персик"],
        "мохито": ["мохито", "mojito"],
        "ананас": ["ананас", "pineapple"],
        "мята": ["мят", "mint", "menthol", "ice"],
        "холод": ["холод", "ice", "ментол"],
        "ягоды": ["ягод", "клубник", "малин", "черник", "смород",
                  "ежев", "вишн", "черешн", "брусник", "крыжов"],
        "тропики": ["троп", "манго", "маракуй", "ананас", "кокос",
                    "папай", "личи", "гуав", "банан"],
        "цитрус": ["цитрус", "лимон", "лайм", "апельс", "грейп",
                   "мандар", "помело", "юдзу", "yuzu"],
        "свежее": ["свеж", "мята", "холод", "ice", "ментол"],
        "сладкое": ["слад", "десерт", "ванил", "крем", "сахар"],
        "кислое": ["кисл", "цитрус", "лимон", "лайм"],
        "чай": ["чай", "tea", "assam", "bergamot", "bergamonstr"],
    }
    needles = aliases.get(t, [t])
    return any(any(n in field for n in needles) for field in fields)

def strength_to_level(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return max(1, min(10, int(value)))
    t = norm(value)
    range_match = re.search(r"(?<!\d)(10|[1-9])\s*[-–—]\s*(10|[1-9])(?!\d)", t)
    if range_match:
        a, b = int(range_match.group(1)), int(range_match.group(2))
        level = math.floor((a + b) / 2 + 0.5)
        return max(1, min(10, level))
    m = re.search(r"(?<!\d)(10|[1-9])(?!\d)", t)
    if m:
        return int(m.group(1))
    if any(x in t for x in ("воздух", "детский", "максимально лег")):
        return 1
    if "очень креп" in t or "убойн" in t or "максимально креп" in t:
        return 10
    if "креп" in t:
        return 8
    if "сред" in t:
        return 5
    if "лег" in t or "мяг" in t:
        return 3
    return None

def row_strength_level(row):
    return strength_to_level(row.get("Крепость", ""))

def recent_names(memory):
    return {norm(x) for x in (memory.get("last_hookahs") or [])}

def score_candidates(profile, memory):
    desired_terms = profile_axes(profile)
    desired_categories = []
    excluded = merge_unique(profile["excluded_terms"], profile["allergies"])
    strength = norm(profile.get("strength"))
    soft_likes = memory.get("favorite_flavors", []) + memory.get("likes", [])
    scored = []

    for row in ASSORTMENT:
        if not dessert_allowed(profile) and flavor_family(row) == "десерт":
            continue
        if any(term_matches(row, x) for x in excluded):
            continue
        score = 0
        matches = 0
        category = norm(row.get("Категория", ""))
        direction = norm(row.get("Направление", ""))
        row_strength = norm(row.get("Крепость", ""))

        for wanted in desired_categories:
            if norm(wanted) and (norm(wanted) in category or norm(wanted) in direction):
                score += 8
                matches += 1
        for wanted in desired_terms:
            if term_matches(row, wanted):
                score += 10
                matches += 1
        for wanted in soft_likes:
            if term_matches(row, wanted):
                score += 2
        target_level = profile.get("strength_level") or strength_to_level(strength)
        if target_level:
            delta = abs(row_strength_level(row) - int(target_level))
            score += 10 if delta == 0 else 7 if delta == 1 else 4 if delta == 2 else 1 if delta <= 3 else -4
        if norm(row["Бренд"] + " — " + row["Название"]) in recent_names(memory):
            score -= 18

        sweetness = norm(profile.get("sweetness"))
        if "не" in sweetness and "слад" in sweetness and "слад" in category:
            score -= 5
        freshness = norm(profile.get("freshness"))
        if ("без" in freshness or "не" in freshness) and term_matches(row, "свежее"):
            score -= 8

        if (desired_terms or desired_categories) and matches == 0:
            continue
        scored.append((score, matches, row))

    scored.sort(key=lambda x: (-x[0], -x[1], norm(x[2]["Название"])))
    return [row for _, _, row in scored]


def find_curated_pairing(profile, rows):
    blocked = merge_unique(profile.get("excluded_terms"), profile.get("allergies"))
    desired = profile.get("desired_terms", []) + profile.get("desired_categories", [])
    candidates = []
    for pairing in CURATED_PAIRINGS:
        resolved = []
        used = set()
        ok = True
        for term in pairing["terms"]:
            found = [r for r in rows if term_matches(r, term) and not any(term_matches(r, b) for b in blocked)]
            found = [r for r in found if (r["Бренд"], r["Название"]) not in used]
            if not found:
                ok = False
                break
            found.sort(key=lambda r: (norm(r.get("Крепость","")) != "средние", norm(r["Бренд"]), norm(r["Название"])))
            row = found[0]
            used.add((row["Бренд"], row["Название"]))
            resolved.append(row)
        if not ok:
            continue
        if norm(profile.get("freshness")).startswith(("без", "не")) and any(term_matches(r, "мята") for r in resolved):
            continue
        # Если гость задал несколько положительных осей, рецепт обязан закрывать каждую.
        # Например: "ягоды + тропики" нельзя сводить только к ягодам.
        axis_hits = [
            any(term_matches(r, wanted) for r in resolved)
            for wanted in desired
        ]
        if desired and not all(axis_hits):
            continue
        score = sum(5 for hit in axis_hits if hit)
        candidates.append((score, pairing, resolved))
    if not candidates:
        return None
    candidates.sort(key=lambda x: -x[0])
    return candidates[0][1], candidates[0][2]


def recipe_strength_score(resolved, ratios):
    weights = {"легкие": 3, "легкая": 3, "средние": 5, "средняя": 5, "крепкие": 8, "крепкий": 8, "крепкая": 8}
    total = 0.0
    for row, ratio in zip(resolved, ratios):
        try:
            pct = float(str(ratio).replace("%", "").replace(",", "."))
        except ValueError:
            pct = 0
        total += weights.get(norm(row.get("Крепость", "")), 5) * pct / 100
    return max(1, min(10, round(total)))

def find_substitute(row, target_level=None):
    direction = norm(row.get("Направление", ""))
    category = norm(row.get("Категория", ""))
    target = target_level or row_strength_level(row) or 5
    pool = []
    for candidate in ASSORTMENT:
        if candidate["Бренд"] == row["Бренд"] and candidate["Название"] == row["Название"]:
            continue
        same_family = norm(candidate.get("Направление", "")) == direction or norm(candidate.get("Категория", "")) == category
        if not same_family:
            continue
        pool.append((abs((row_strength_level(candidate) or 5) - target), candidate))
    pool.sort(key=lambda x: (x[0], norm(x[1]["Название"])))
    return pool[0][1] if pool else None

def resolve_pairing_for_rows(rows):
    names = {(norm(r["Бренд"]), norm(r["Название"])) for r in rows}
    for pairing in CURATED_PAIRINGS:
        resolved = []
        ok = True
        for term in pairing["terms"]:
            found = [r for r in ASSORTMENT if term_matches(r, term) and (norm(r["Бренд"]), norm(r["Название"])) in names]
            if not found:
                ok = False
                break
            resolved.append(found[0])
        if ok:
            return pairing, resolved
    return None

def ratio_numbers(ratios):
    out=[]
    for ratio in ratios:
        m=re.search(r"(\d+(?:[.,]\d+)?)", str(ratio))
        out.append(float(m.group(1).replace(",", ".")) if m else 0.0)
    total=sum(out)
    return [(x/total*100 if total else 0) for x in out]

def bowl_kind(profile=None):
    value = norm((profile or {}).get("bowl"))
    if any(x in value for x in ("класс", "егип", "турец", "традиц")):
        return "классическая"
    return "phunnel"

def normalized_bowl(profile):
    t=norm(profile.get("bowl") or "")
    if any(x in t for x in ("класс","егип","турец","традиц")): return "Классическая"
    if "vortex" in t or "ворте" in t: return "Vortex"
    if "phunnel" in t or "фанн" in t: return "Phunnel"
    return "Phunnel"

def bowl_technique(rows,profile=None):
    max_level=max([row_strength_level(r) or 5 for r in rows] or [5])
    bowl=normalized_bowl(profile or {})
    if bowl=="Классическая": pack,grams="рыхлая/полуплотная; не перекрывать отверстия","15–20 г"
    elif max_level>=8: pack,grams="полуплотная/плотная под конкретный табак","18–22 г"
    else: pack,grams="рыхлая/полуплотная","15–20 г"
    return f"<b>🥣 Чаша:</b> {bowl}, {grams}; {pack}. Отступ около 2–3 мм."

def bowl_photo_query(profile):
    return {"Классическая":"traditional Egyptian hookah bowl shisha","Vortex":"vortex hookah bowl shisha","Phunnel":"phunnel hookah bowl shisha"}.get(normalized_bowl(profile),"phunnel hookah bowl shisha")

def detailed_pairing_text(profile, rows):
    result=resolve_pairing_for_rows(rows)
    if not result:
        if len(rows)==1:
            row=rows[0]
            lvl=row_strength_level(row) or 5
            return (
                "<b>🧾 Подробный состав</b>\\n\\n"
                f"<b>{html.escape(row['Бренд'])} — {html.escape(row['Название'])}</b>\\n"
                "100% одного вкуса.\\n\\n"
                f"<b>Крепость:</b> {strength_label(lvl)}.\\n"
                f"{bowl_technique([row])}\\n"
                "<b>👐 Забивка:</b> разрыхлить, распределить равномерно, не утрамбовывать без необходимости.\\n"
                "<b>🔥 Жар:</b> старт умеренный; горчит — уменьшить жар, вкус плоский — постепенно добавить.\\n\\n"
                "<i>Подтверждённой рецептуры микса нет — пропорции не выдумываю.</i>"
            )
        return "<b>🧾 Подробный состав</b>\\n\\nДля этого сочетания нет подтверждённого рецепта с пропорциями. Я не буду выдавать авторский расчёт за опубликованный рецепт."

    pairing,resolved=result
    ratios=pairing["ratio"]
    percentages=ratio_numbers(ratios)
    level=recipe_strength_score(resolved,ratios)
    lines=[
        "<b>🧾 Подробный состав</b>","",
        f"<b>{html.escape(pairing['name'])}</b>",
        f"Источник: {html.escape(pairing['source'])}","",
        "<b>📐 Рецепт</b>"
    ]
    for row,pct in zip(resolved,percentages):
        g15=pct*15/100; g20=pct*20/100; g25=pct*25/100
        lines.append(
            f"• <b>{pct:.0f}%</b> — {html.escape(row['Бренд'])} — {html.escape(row['Название'])} "
            f"({g15:.1f} г / {g20:.1f} г / {g25:.1f} г для чаши 15/20/25 г)"
        )
    lines += [
        "",
        f"<b>💪 Крепость микса:</b> {level}/10 — {strength_label(level).split('—',1)[-1].strip()}.",
        "Это расчётная шкала по компонентам и долям, а не лабораторное измерение никотина.",
        "",
        bowl_technique(resolved, profile),
        "<b>👐 Забивка:</b> разрыхлить каждый компонент, смешать и равномерно распределить; отверстия не закрывать.",
        "<b>🔥 Старт:</b> умеренный жар. Резкость/гарь — убавить; плоский вкус — постепенно добавить.",
        "",
        "<b>🪶 Сделать легче:</b> уменьшить долю самого крепкого компонента и заменить её близким по вкусовой роли. Для 1–3/10 не пытаться решить вопрос только жаром.",
        "",
        "<b>💪 Сделать крепче:</b> постепенно увеличить долю крепкого компонента или заменить часть мягкой основы. Для 8–10/10 учитывать реальную крепость табака.",
        "",
        "<b>🔁 Если компонента нет:</b>"
    ]
    for row in resolved:
        sub=find_substitute(row)
        if sub:
            lines.append(f"• {html.escape(row['Название'])} → {html.escape(sub['Бренд'])} — {html.escape(sub['Название'])}.")
    lines += [
        "",
        "<b>Важно:</b> ощущение крепости зависит также от бренда, листа, температуры, чаши и длительности сессии."
    ]
    return "\\n".join(lines)

def favorite_mix_from_rows(rows, source=""):
    return {
        "name": " + ".join(r["Бренд"] + " — " + r["Название"] for r in rows),
        "components": [{"brand": r["Бренд"], "name": r["Название"], "strength": r.get("Крепость", ""), "direction": r.get("Направление", ""), "category": r.get("Категория", "")} for r in rows],
        "source": source, "saved_at": now_iso()
    }

def build_pairing_text(profile, rows):
    result = find_curated_pairing(profile, rows)
    if not result:
        return ""
    pairing, resolved = result
    parts = []
    for i, row in enumerate(resolved):
        ratio = pairing["ratio"][i] if i < len(pairing["ratio"]) else ""
        parts.append(f"{ratio} {html.escape(row['Бренд'])} — {html.escape(row['Название'])}".strip())
    return ("<b>🎯 Готовое сочетание</b>\n" + " + ".join(parts) +
            f"\n<i>Основа: опубликованный микс {html.escape(pairing['source'])}; "
            "показываю его только когда все компоненты найдены в текущем ассортименте.</i>")

def mix_ratios(rows, profile):
    if not rows:
        return []
    if len(rows) == 1:
        return [100]
    fresh = [i for i, row in enumerate(rows) if flavor_family(row) == "свежее"]
    target = strength_to_level(profile.get("strength_level") or profile.get("strength")) or 5
    best = None
    import itertools
    for prefix in itertools.product(range(5, 96, 5), repeat=len(rows)-1):
        ratios = list(prefix) + [100-sum(prefix)]
        if ratios[-1] < 5 or any(ratios[i] > 10 for i in fresh):
            continue
        main = [ratios[i] for i in range(len(rows)) if i not in fresh]
        if any(x < 20 for x in main):
            continue
        level = sum((row_strength_level(row) or 5)*pct for row,pct in zip(rows,ratios))/100
        balance = sum(abs(x - sum(main)/len(main)) for x in main) if main else 0
        score = abs(level-target)*3 + balance*0.012 + sum(abs(ratios[i]-5)*0.03 for i in fresh)
        if best is None or score < best[0]:
            best = (score, ratios)
    return best[1] if best else []

def make_recommendations(rows, limit=3, exclude_names=None, diversity_offset=0, profile=None):
    profile = profile or {}
    blocked = {norm(x) for x in (exclude_names or [])}
    pool = [r for r in rows if norm(r["Бренд"] + " — " + r["Название"]) not in blocked]
    if not pool:
        return []
    axes = profile_axes(profile)
    if "цитрус" in axes and "фрукты" in axes:
        axes.remove("фрукты")
    if profile.get("_mix"):
        axes = [a for a in axes if a not in {"сладкое", "кислое"}]
        if "свежее" in axes and len(axes) > 1:
            axes = [a for a in axes if a != "свежее"] + ["свежее"]
        if len(axes) > limit:
            return []
        if not axes:
            return pool[:2]
        if len(axes) == 1:
            candidates = [r for r in pool if term_matches(r, axes[0])]
            return candidates[:2] if axes[0] != "свежее" else candidates[:1]
        import itertools
        groups = [[r for r in pool if term_matches(r, axis)][:10] for axis in axes]
        if any(not g for g in groups):
            return []
        target = strength_to_level(profile.get("strength_level") or profile.get("strength")) or 5
        ranks = {id(row): i for i,row in enumerate(pool)}
        best = None
        for combo in itertools.product(*groups):
            if len({(r["Бренд"],r["Название"]) for r in combo}) != len(combo):
                continue
            ratios = mix_ratios(combo, profile)
            if not ratios:
                continue
            level = sum((row_strength_level(row) or 5)*pct for row,pct in zip(combo,ratios))/100
            score = abs(level-target)*4 + sum(ranks[id(r)] for r in combo)*0.035
            if best is None or score < best[0]:
                best = (score, combo)
        return list(best[1]) if best else []
    if axes:
        pool = [r for r in pool if any(term_matches(r, a) for a in axes)]
    return pool[:limit]

def card(row, index):
    return (
        f"<b>{index}. {html.escape(row['Бренд'])} — {html.escape(row['Название'])}</b>\n"
        f"Категория: {html.escape(row.get('Категория',''))}\n"
        f"Направление: {html.escape(row.get('Направление',''))}\n"
        f"Крепость табака: {html.escape(row.get('Крепость',''))}"
    )

def strength_label(level):
    level = strength_to_level(level)
    if level is None:
        return "не задана"
    if level == 1:
        return "1/10 — воздух / детский"
    if level == 2:
        return "2/10 — очень лёгкая"
    if level == 3:
        return "3/10 — лёгкая"
    if level <= 6:
        return f"{level}/10 — средняя"
    if level <= 9:
        return f"{level}/10 — крепкая"
    return "10/10 — очень крепкая"

def build_result(profile, rows, memory, pairing_text=""):
    bowl = profile.get("bowl") or memory.get("usual_bowl") or "Классическая чаша"
    level = profile.get("strength_level") or memory.get("strength_level")
    strength = strength_label(level or profile.get("strength") or memory.get("usual_strength") or 5)
    if profile.get("_mix") and len(rows) > 1:
        recipe = recipe_for_selection(rows, profile)
        if recipe:
            lines = ["<b>Авторская композиция</b>", ""]
            for row, ratio in zip(recipe["rows"], recipe["ratios"]):
                lines.append(f"• <b>{ratio}</b> — {html.escape(row['Бренд'])} — {html.escape(row['Название'])}")
            actual = weighted_strength(recipe["rows"], recipe["ratios"])
            lines += ["", f"Цель: {html.escape(str(strength))}", f"Оценка по категориям каталога: {actual}/10 (не измерение никотина).", f"Чаша: {html.escape(str(bowl))}", "Авторское сочетание, не проверенная на практике рецептура."]
            return "\n".join(lines)
    lines = ["<b>🔥 Подбор</b>", ""]
    for i, row in enumerate(rows, 1):
        lines.append(f"<b>{i}. {html.escape(row['Бренд'])} — {html.escape(row['Название'])}</b> · {html.escape(row.get('Направление',''))} · {html.escape(row.get('Крепость',''))}")
    lines += ["", f"🥣 {html.escape(str(bowl))}", f"💪 {html.escape(str(strength))}"]
    blocked = merge_unique(profile["excluded_terms"], profile["allergies"])
    if blocked:
        lines.append("🚫 Не предлагаю: " + html.escape(", ".join(blocked[-6:])))
    if pairing_text:
        lines += ["", pairing_text]
    return "\n".join(lines)



def detect_feedback(text, session):
    t = norm(text)
    positive = any(x in t for x in (
        "мне понрав", "понравилось", "понравился", "понравилась",
        "зашло", "зашел", "зашла", "кайф", "огонь", "топ",
        "бомба", "классный вариант", "классный", "оставь этот",
        "беру этот", "беру", "оставляем", "оставь", "мне зашло",
    ))
    negative = any(x in t for x in (
        "не понрав", "не зашло", "не зашел", "не зашла",
        "не моё", "не мое", "мимо", "не хочу такой", "не хочу это",
        "не нравится", "не понравился", "не понравилась",
    ))
    if not positive and not negative:
        return None
    rows = session.get("last_recs") or session.get("last_mix_rows") or []
    selected = rows
    ordinal = re.search(r"(?:вариант|номер|№)\s*([1-3])", t)
    if ordinal:
        idx = int(ordinal.group(1)) - 1
        selected = rows[idx:idx+1] if 0 <= idx < len(rows) else rows
    if negative:
        specific = re.sub(
            r"^(?:мне\s+)?не\s+(?:понравилось|понравился|понравилась|зашло|нравится)\s*",
            "", t
        ).strip()
        if specific and specific not in {"это", "такое", "этот вариант", "эта чаша"}:
            return {"kind":"negative_specific", "text":specific, "rows":selected}
        if selected:
            return {"kind":"negative", "rows":selected}
    if positive and selected:
        return {"kind":"positive", "rows":selected}
    return {"kind":"positive" if positive else "negative", "rows":selected}

def local_profile_from_text(text):
    t = norm(text)
    p = empty_profile()
    p["desired_terms"] = []
    if re.search(r"ягод\w*|клубник\w*|малин\w*|черник\w*|смородин\w*|брусник\w*", t):
        p["desired_terms"].append("ягоды")
    if re.search(r"тропик\w*|тропичес\w*|манго\w*|личи\w*|гуав\w*", t):
        p["desired_terms"].append("тропики")
    if re.search(r"фрукт\w*", t):
        p["desired_terms"].append("фрукты")
    if re.search(r"новогод\w*|новый год|рождеств\w*", t):
        p["desired_terms"].append("цитрус")
        p["mood"] = "новогоднее"
    if re.search(r"чай\w*|чайный|чайное|ассам|бергамот", t):
        p["desired_terms"].append("чай")
    if re.search(r"цитрус\w*|лимон\w*|лайм\w*|апельсин\w*|грейпфрут\w*|мандарин\w*|помело", t):
        p["desired_terms"].append("цитрус")
    if re.search(r"слад\w*", t) and not re.search(r"не\s+(?:слишком\s+)?слад", t):
        p["desired_terms"].append("сладкое")
    if re.search(r"десерт\w*|йогурт\w*|крем\w*", t) and not re.search(r"(?:без|не хочу|не люблю)\s+(?:десерт|йогурт|крем)", t):
        p["desired_terms"].append("десерт")
    if re.search(r"кисл\w*", t):
        p["desired_terms"].append("кислое")
    if re.search(r"свеж\w*|холод\w*|мят\w*|лед\w*|лёд\w*", t):
        p["desired_terms"].append("свежее")

    for match in re.finditer(r"(?:не хочу|не люблю|без|не надо|аллергия на)\s+([^.!?\n]+)", t):
        for token in re.split(r"[,;]+|\s+и\s+", match.group(1)):
            token = token.strip()
            if not token or token in {"табак", "вкус", "вкусы", "кальян"}:
                continue
            if "хочу" in token:
                break
            if len(token) > 2:
                p["excluded_terms"].append(canonical_term(token))

    if "класс" in t:
        p["bowl"] = "Классическая чаша"
    level = strength_to_level(t)
    if level is not None:
        p["strength_level"] = level
        p["strength"] = "Легкие" if level <= 3 else ("Средние" if level <= 6 else "Крепкие")
    if "не притор" in t or "не слишком слад" in t:
        p["sweetness"] = "не слишком сладкое"
    if re.search(r"небольш\w*|легк\w*|лёгк\w*|чуть|нот\w*", t) and "свежее" in p["desired_terms"]:
        p["freshness"] = "лёгкая"
    if "без мяты" in t or "не люблю мят" in t or "без холод" in t or "без свежести" in t:
        p["freshness"] = "без свежести/холода"
        p["excluded_terms"].append("свежее")
        p["desired_terms"] = [x for x in p["desired_terms"] if x != "свежее"]
    return p


def recipe_for_selection(rows, profile):
    if not rows:
        return None
    if profile.get("_mix") and len(rows) > 1:
        ratios = mix_ratios(rows, profile)
        if ratios:
            return {"name": " + ".join(r["Название"] for r in rows), "rows": rows, "ratios": [f"{x}%" for x in ratios], "verified": False, "source": "Авторская композиция по каталогу"}
    curated = resolve_pairing_for_rows(rows)
    if curated:
        pairing, resolved = curated
        return {"name": pairing["name"], "rows": resolved, "ratios": pairing["ratio"], "verified": True, "source": pairing["source"]}
    if len(rows) == 1:
        return {"name": rows[0]["Бренд"] + " — " + rows[0]["Название"], "rows": rows, "ratios": ["100%"], "verified": False, "source": "соло"}
    return None

def weighted_strength(rows, ratios):
    vals = []
    for row, ratio in zip(rows, ratios):
        level = row_strength_level(row)
        if level is not None:
            vals.append((level, int(str(ratio).replace("%", ""))))
    if not vals:
        return None
    total = sum(p for _, p in vals)
    return round(sum(level * p for level, p in vals) / total, 1)

def detailed_recipe_text(rows, profile):
    recipe = recipe_for_selection(rows, profile)
    if not recipe:
        return "Не удалось определить состав."
    lines = [f"<b>🧾 Готовое сочетание — {html.escape(recipe['name'])}</b>", ""]
    if recipe["verified"]:
        lines.append(f"✅ <b>Проверенный рецепт:</b> {html.escape(recipe['source'])}")
    else:
        lines.append("🧪 <b>Авторский расчёт:</b> пропорции не выдаются за опубликованный рецепт.")
    lines += ["", "<b>⚖️ Что забивать</b>"]
    for row, ratio in zip(recipe["rows"], recipe["ratios"]):
        m = re.search(r"(\d+(?:[.,]\d+)?)", str(ratio))
        pct = float(m.group(1).replace(",", ".")) if m else 0.0
        grams = round(20 * pct / 100, 1)
        lines.append(f"• <b>{ratio}</b> — {html.escape(row['Бренд'])} — {html.escape(row['Название'])} → <b>{grams:g} г</b> на чашу 20 г")
    mix_strength = weighted_strength(recipe["rows"], recipe["ratios"])
    lines += ["", f"<b>💪 Крепость:</b> {mix_strength}/10" if mix_strength is not None else "<b>💪 Крепость:</b> не удалось рассчитать", bowl_technique(recipe["rows"], profile), "<b>🔥 Жар:</b> старт умеренный; если жёстко/горчит — снижай, если плоско — добавляй постепенно.", "", "<b>🔽 Легче:</b> уменьши долю самого крепкого компонента и замени её более лёгким аналогом.", "<b>🔼 Крепче:</b> увеличь долю крепкого компонента или замени часть основы на более крепкий табак.", "", "<b>🔁 Замены:</b>"]
    for row in recipe["rows"]:
        sub = find_substitute(row, row_strength_level(row))
        if sub:
            lines.append(f"• {html.escape(row['Название'])} → {html.escape(sub['Бренд'])} — {html.escape(sub['Название'])}")
    lines += ["", "<b>📚 Теория</b>", "Крепость — расчётная шкала по компонентам и долям, а не точное измерение никотина.", "Чаша, плотность забивки, влажность табака и жар влияют на раскрытие вкуса и субъективную крепость.", "Если рецепт опубликован, пропорции сохранены без самовольной замены. Если компонент запрещён гостем или отсутствует, рецепт считается неподходящим."]
    return "\n".join(lines)

def remember_current_mix(session):
    rows = session.get("last_mix_rows") or []
    recipe = recipe_for_selection(rows, session.get("profile") or empty_profile())
    if not recipe:
        return None
    mix = {
        "name": recipe["name"],
        "rows": [{"brand": r["Бренд"], "name": r["Название"], "ratio": ratio} for r, ratio in zip(recipe["rows"], recipe["ratios"])],
        "verified": recipe["verified"],
        "source": recipe["source"],
        "saved_at": now_iso(),
    }
    mixes = list(session["memory"].get("favorite_mixes") or [])
    session["memory"]["favorite_mixes"] = [mix] + mixes[:9]
    save_memory(session["memory"])
    return mix

def miniapp_url(rows, profile=None):
    profile = profile or {}
    variants = []
    for r in (rows or [])[:3]:
        substitute = find_substitute(r)
        if isinstance(substitute, dict):
            substitutes = [{
                "from": f'{r.get("Бренд", "")} — {r.get("Название", "")}',
                "to": f'{substitute.get("Бренд", "")} — {substitute.get("Название", "")}',
            }]
        elif isinstance(substitute, (list, tuple)) and len(substitute) >= 2 and isinstance(substitute[0], str):
            substitutes = [{"from": substitute[0], "to": substitute[1]}]
        else:
            substitutes = []

        variants.append({
            "brand": r.get("Бренд", ""),
            "name": r.get("Название", ""),
            "category": r.get("Категория", ""),
            "strength": r.get("Крепость", ""),
            "direction": r.get("Направление", ""),
            "description": r.get("Описание", ""),
            "substitutes": substitutes,
        })

    payload = {
        "variants": variants,
        "profile": {
            "bowl": profile.get("bowl") or profile.get("usual_bowl") or "",
            "excluded": profile.get("excluded_terms", []),
        },
    }

    recipe = recipe_for_selection(rows or [], profile)
    if recipe and len(recipe["rows"]) > 1:
        pairing_data = {"name": recipe["name"], "source": recipe["source"], "ratio": recipe["ratios"]}
        resolved = recipe["rows"]
        payload["pairing"] = {
            "name": pairing_data["name"],
            "source": pairing_data["source"],
            "ratios": pairing_data["ratio"],
            "components": [
                {
                    "brand": r.get("Бренд", ""),
                    "name": r.get("Название", ""),
                    "strength": r.get("Крепость", ""),
                    "direction": r.get("Направление", ""),
                    "category": r.get("Категория", ""),
                }
                for r in resolved
            ],
        }

    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    encoded = urllib.parse.quote(raw, safe="")
    url = WEBAPP_URL.rstrip("/") + "?data=" + encoded
    if len(url) > 1800:
        logger.warning("Mini App URL длиной %s символов — риск обрезки в некоторых клиентах", len(url))
    return url

def miniapp_keyboard(rows, profile=None):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📱 Подробнее", web_app=WebAppInfo(url=miniapp_url(rows, profile)))],
        [InlineKeyboardButton(text="🔄 Ещё вариант", callback_data="again")],
    ])

def commands_text():
    return (
        "<b>Просто пиши обычным языком.</b>\\n\\n"
        "🔥 Подбор — по вкусу, крепости и чаше.\\n"
        "📱 Подробнее — в мини-приложении.\\n"
        "🧠 Память — бот сохраняет предпочтения.\\n"
        "Голосовые тоже работают.\\n\\n"
        "<code>запомни</code>, <code>мой профиль</code>, <code>сбросить</code> — по запросу."
    )

def menu_keyboard(show_mix=False):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔥 Подобрать", callback_data="new")]
    ])

def keyboard(rows=None, show_mix=False):
    if rows:
        return miniapp_keyboard(rows, None)
    return menu_keyboard()

def profile_text(memory):
    return (
        f"<b>🧠 Профиль {html.escape(memory.get('name') or 'гостя')}</b>\n\n"
        f"Любит: {html.escape(', '.join(memory.get('likes', [])[:8]) or 'пока не знаю')}\n"
        f"Не любит: {html.escape(', '.join(memory.get('dislikes', [])[:8]) or 'пока не знаю')}\n"
        f"Крепость: {html.escape(str(memory.get('usual_strength') or 'не знаю'))} / {html.escape(str(memory.get('strength_level') or '—'))}/10\n"
        f"Чаша: {html.escape(str(memory.get('usual_bowl') or 'не знаю'))}\n"
        f"Последнее: {html.escape(', '.join(memory.get('last_hookahs', [])[:3]) or 'пока нет')}"
    )

def _get_whisper_model():
    global _whisper_model
    if _whisper_model is None:
        from faster_whisper import WhisperModel
        model_name = os.getenv("WHISPER_MODEL", "base") or "base"
        _whisper_model = WhisperModel(model_name, device="cpu", compute_type="int8")
    return _whisper_model

def _transcribe_local(path):
    model = _get_whisper_model()
    segments, _ = model.transcribe(path, language="ru", beam_size=1, best_of=1, temperature=0, condition_on_previous_text=False, vad_filter=True, without_timestamps=True)
    return " ".join(s.text.strip() for s in segments if s.text.strip()).strip()

async def transcribe_voice(bot, message):
    tg_file = await bot.get_file(message.voice.file_id)
    with tempfile.NamedTemporaryFile(suffix=".ogg", delete=False) as tmp:
        path = tmp.name
    try:
        await bot.download(tg_file, destination=path)
        return await asyncio.to_thread(_transcribe_local, path)
    except Exception as e:
        logger.exception("Voice transcription failed: %s", e)
        return ""
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


async def restore_session_for_user(message):
    session = sessions.get(message.from_user.id)
    if session:
        return session
    memory = load_memory(message.from_user.id, message)
    rows = []
    for saved in memory.get("last_hookahs", []) or []:
        if " — " in str(saved):
            brand, name = str(saved).split(" — ", 1)
            found = next((r for r in ASSORTMENT if norm(r.get("Бренд")) == norm(brand) and norm(r.get("Название")) == norm(name)), None)
            if found:
                rows.append(found)
    session = {
        "profile": profile_from_memory(memory), "history": [], "memory": memory,
        "turns": 0, "shown": [], "last_recs": rows[:3], "last_mix_rows": rows[:3]
    }
    sessions[message.from_user.id] = session
    return session

async def safe_details(message, session):
    rows = session.get("last_mix_rows") or session.get("last_recs") or []
    if not rows:
        await message.answer("Не нашёл последний подбор. Сделай новый подбор — после этого подробный состав будет доступен.", reply_markup=menu_keyboard())
        return
    try:
        result = detailed_recipe_text(rows, session.get("profile") or empty_profile())
    except Exception:
        result = "Не удалось раскрыть состав этого подбора. Сделай новый подбор — я пересоберу его корректно."
    await message.answer(result, reply_markup=menu_keyboard())

async def handle_turn(bot, message, user_text):
    session = sessions.setdefault(message.from_user.id, {
        "profile": profile_from_memory(load_memory(message.from_user.id, message)),
        "history": [],
        "memory": load_memory(message.from_user.id, message),
        "turns": 0, "shown": [], "last_recs": [], "last_mix_rows": [], "counted": False
    })
    session["turns"] += 1

    feedback = detect_feedback(user_text, session)
    if feedback:
        rows = feedback.get("rows") or []
        if feedback["kind"] == "positive":
            labels = [r["Бренд"] + " — " + r["Название"] for r in rows[:3]]
            session["memory"]["likes"] = merge_unique(session["memory"].get("likes"), labels)
            session["memory"]["favorite_flavors"] = merge_unique(session["memory"].get("favorite_flavors"), labels)
            save_memory(session["memory"])
            if rows:
                chosen = rows[0]
                await message.answer(
                    "Запомнил 👍 " + html.escape(chosen["Бренд"] + " — " + chosen["Название"]) +
                    ". В следующий раз буду учитывать это как понравившийся вариант.",
                    reply_markup=miniapp_keyboard(rows[:3], session["profile"]),
                )
            else:
                await message.answer("Запомнил 👍 Буду учитывать, что тебе это понравилось.")
            session["history"] += [{"role":"user","text":user_text},{"role":"assistant","text":"positive feedback"}]
            return
        if feedback["kind"] == "negative_specific":
            term = canonical_term(feedback.get("text",""))
            session["profile"]["excluded_terms"] = merge_unique(session["profile"].get("excluded_terms"), [term])
            session["memory"]["dislikes"] = merge_unique(session["memory"].get("dislikes"), [term])
            save_memory(session["memory"])
            await message.answer("Понял. Убираю из следующих подборов: " + html.escape(term) + ".")
            session["history"] += [{"role":"user","text":user_text},{"role":"assistant","text":"negative specific feedback"}]
            return
        if feedback["kind"] == "negative":
            labels = [r["Бренд"] + " — " + r["Название"] for r in rows[:3]]
            session["memory"]["dislikes"] = merge_unique(session["memory"].get("dislikes"), labels)
            save_memory(session["memory"])
            await message.answer("Понял. Этот вариант больше не буду предлагать. Скажи, что именно не зашло — вкус, крепость или чаша.")
            session["history"] += [{"role":"user","text":user_text},{"role":"assistant","text":"negative feedback"}]
            return

    local = local_profile_from_text(user_text)
    ai = await ai_understand(session, user_text)
    fresh = dict(ai or {})
    for key in ("desired_terms", "desired_categories", "excluded_terms", "allergies"):
        fresh[key] = merge_unique(fresh.get(key), local.get(key))
    for key in ("strength", "strength_level", "freshness", "mood"):
        if local.get(key) is not None:
            fresh[key] = local[key]
    previous = dict(session["profile"])
    if local.get("desired_terms"):
        previous["desired_terms"] = []
        previous["desired_categories"] = []
    session["profile"] = merge_profile(previous, fresh)
    session["profile"]["_mix"] = bool(len(profile_axes(session["profile"])) > 1 or any(x in norm(user_text) for x in ("микс", "сочетание", "рецепт", "пропорци")))

    prefs = session["profile"]

    blocked = prefs["excluded_terms"] + prefs["allergies"]
    has_positive = bool(
        prefs["desired_terms"] or prefs["desired_categories"] or
        prefs.get("strength") or prefs.get("strength_level") or prefs.get("bowl")
    )

    # Сообщение только о запрете/нежелании: фиксируем и продолжаем короткий диалог.
    if blocked and not has_positive:
        reply = "Запомнил. Не буду предлагать: " + ", ".join(blocked[-5:]) + "."
        await message.answer(html.escape(reply))
        update_memory(
            session["memory"], ai or {}, prefs,
            recommendations=None, increment_visit=False
        )
        session["history"] += [
            {"role": "user", "text": user_text},
            {"role": "assistant", "text": reply}
        ]
        return

    if not has_positive:
        question = str((ai or {}).get("clarifying_question") or "").strip()
        if not question:
            question = "Что любишь больше: ягоды, фрукты, цитрус или что-то необычное?"
        await message.answer(html.escape(question[:180]))
        update_memory(
            session["memory"], ai or {}, prefs,
            recommendations=None, increment_visit=False
        )
        session["history"] += [
            {"role": "user", "text": user_text},
            {"role": "assistant", "text": question[:180]}
        ]
        return

    rows = score_candidates(prefs, session["memory"])
    recs = make_recommendations(rows, exclude_names=session.get("shown", []) + list(recent_names(session["memory"])), diversity_offset=session["turns"] * 3, profile=prefs)
    if not recs:
        recs = make_recommendations(rows, profile=prefs)

    if not recs:
        update_memory(
            session["memory"], ai or {}, prefs,
            recommendations=None, increment_visit=False
        )
        await message.answer(
            "Не нашёл вариант, который одновременно подходит и не нарушает твои запреты. "
            "Скажи, чем можно заменить один из запросов.",
            reply_markup=keyboard()
        )
        return

    update_memory(
        session["memory"], ai or {}, prefs,
        recommendations=recs,
        increment_visit=is_new_visit(session["memory"])
    )

    session["shown"] = merge_unique(
        session.get("shown", []),
        [r["Бренд"] + " — " + r["Название"] for r in recs]
    )
    session["last_mix_rows"] = recs
    session["last_recs"] = recs
    session["history"] += [
        {"role": "user", "text": user_text},
        {"role": "assistant", "text": "recommendations"}
    ]

    reply = ""
    wants_mix = any(x in norm(user_text) for x in ("микс", "сочетание", "рецепт", "пропорци"))
    pairing = find_curated_pairing(prefs, ASSORTMENT) if wants_mix else None

    if prefs.get("_mix"):
        session["last_mix_rows"] = recs
        await message.answer(build_result(prefs, recs, session["memory"]), reply_markup=miniapp_keyboard(recs, prefs))
        return

    session["last_mix_rows"] = recs
    show_mix = False
    result_text = (html.escape(reply[:260]) + "\n\n" if reply else "") + build_result(prefs, recs, session["memory"])
    await message.answer(result_text, reply_markup=miniapp_keyboard(recs, prefs))



async def show_menu(message):
    await message.answer(
        "<b>📋 Команды бота</b>\\n\\n"
        "<b>🔥 Подобрать</b> — новый подбор.\\n"
        "<b>🔄 Ещё вариант</b> — другой вариант без повторения недавних.\\n"
        "<b>💾 Запомни</b> — сохранить последнее понравившееся сочетание.\\n"
        "<b>🧾 Подробный состав</b> — рецепт, пропорции, расчётная крепость, чаша, забивка, жар и замены.\\n"
        "<b>🧠 Мой профиль</b> — что бот запомнил.\\n"
        "<b>🧹 Сбросить память</b> — очистить предпочтения.\\n\\n"
        "Можно писать обычным языком или отправлять голосовые."
    )

async def remember_last_mix(message):
    session = sessions.get(message.from_user.id)
    if not session or not session.get("last_recs"):
        await message.answer("Сначала сделай подбор и выбери понравившийся вариант.", reply_markup=keyboard())
        return
    recs = session.get("last_mix_rows") or session["last_recs"]
    pairing = resolve_pairing_for_rows(recs)
    mix = favorite_mix_from_rows(recs, pairing[0]["source"] if pairing else "подбор бота")
    memory = session["memory"]
    favorites = list(memory.get("favorite_mixes") or [])
    key = {norm(x["brand"]+" — "+x["name"]) for x in mix["components"]}
    favorites = [x for x in favorites if {norm(y.get("brand","")+" — "+y.get("name","")) for y in x.get("components",[])} != key]
    memory["favorite_mixes"] = (favorites + [mix])[-20:]
    save_memory(memory)
    await message.answer("💾 <b>Запомнил.</b>\\n\\n" + html.escape(mix["name"]), reply_markup=keyboard())

async def show_details(message):
    session = sessions.get(message.from_user.id)
    if not session or not session.get("last_recs"):
        await message.answer("Сначала сделай подбор — тогда я смогу раскрыть конкретный состав.", reply_markup=keyboard())
        return
    rows = session.get("last_mix_rows") or session["last_recs"]
    if not session.get("last_mix_rows"):
        candidate = find_curated_pairing(session["profile"], ASSORTMENT)
        if candidate:
            rows = candidate[1]
    await message.answer(detailed_pairing_text(session["profile"], rows), reply_markup=keyboard())

async def show_favorites(message):
    memory = load_memory(message.from_user.id, message)
    mixes = memory.get("favorite_mixes") or []
    if not mixes:
        await message.answer("💾 Сохранённых сочетаний пока нет.", reply_markup=keyboard())
        return
    lines = ["<b>💾 Сохранённые сочетания</b>", ""]
    for i, mix in enumerate(reversed(mixes[-10:]), 1):
        lines.append(f"<b>{i}.</b> {html.escape(mix.get('name',''))}")
    await message.answer("\n".join(lines), reply_markup=keyboard())

async def send_bowl_photo(bot, message, profile):
    kind = normalized_bowl(profile)
    key = "классическая" if kind == "Классическая" else "phunnel"
    photo_url = BOWL_PHOTOS[key]
    caption = ("🥣 <b>Классическая египетская чаша</b>\n" if key == "классическая" else "🥣 <b>Phunnel</b>\n") + BOWL_PHOTO_CREDITS[key]
    try:
        await bot.send_photo(message.chat.id, photo_url, caption=caption)
    except Exception:
        pass


async def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is not set")

    if os.getenv("RENDER_HEALTH_ALREADY_RUNNING") != "1":
        start_health_server()
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()

    try:
        me = await bot.get_me()
        logger.info("Telegram bot authenticated: @%s (id=%s)", me.username, me.id)
    except Exception:
        logger.exception("Telegram authentication failed; check BOT_TOKEN and network access")
        raise

    await bot.set_my_commands([
        {"command": "start", "description": "Начать подбор"},
        {"command": "menu", "description": "Меню команд"},
        {"command": "remember", "description": "Запомнить сочетание"},
        {"command": "details", "description": "Подробный состав"},
        {"command": "profile", "description": "Мой профиль"},
        {"command": "again", "description": "Ещё вариант"},
        {"command": "reset", "description": "Сбросить память"},
    ])

    @dp.message(CommandStart())
    async def start(message: Message):
        memory = load_memory(message.from_user.id, message)
        sessions[message.from_user.id] = {
            "profile": profile_from_memory(memory),
            "history": [],
            "memory": memory,
            "turns": 0,
            "shown": [],
            "last_mix_rows": [],
            "counted": False,
        }
        name = html.escape(message.from_user.first_name or "гость")
        await message.answer(
            f"<b>Привет, {name} 👋</b>\n\n"
            "Я запомню твой вкус и со временем буду подбирать точнее.\n"
            "Скажи просто, чего хочется сегодня.",
            reply_markup=menu_keyboard(),
        )

    @dp.callback_query(F.data == "new")
    async def new_callback(call: CallbackQuery):
        memory = load_memory(call.from_user.id, call.message)
        sessions[call.from_user.id] = {
            "profile": profile_from_memory(memory),
            "history": [],
            "memory": memory,
            "turns": 0,
            "shown": [],
            "last_mix_rows": [],
            "counted": False,
        }
        await call.answer()
        await call.message.answer("Расскажи, что хочешь покурить — вкус, крепость, чашу.", reply_markup=menu_keyboard())

    @dp.callback_query(F.data.startswith("pick:"))
    async def pick_callback(call: CallbackQuery):
        session = sessions.get(call.from_user.id)
        if not session or not session.get("last_recs"):
            await call.answer("Сначала сделай подбор", show_alert=True); return
        try:
            index = int(call.data.split(":",1)[1])
        except (ValueError, IndexError):
            await call.answer("Не понял выбор", show_alert=True); return
        rows = session["last_recs"]
        if index < 0 or index >= len(rows):
            await call.answer("Такого варианта нет", show_alert=True); return
        selected = [rows[index]]
        session["last_mix_rows"] = selected
        await call.answer("Выбрано 👍")
        await send_bowl_photo(call.bot, call.message, session["profile"])
        await call.message.answer(detailed_recipe_text(selected, session["profile"]), reply_markup=miniapp_keyboard(selected, session["profile"]))

    @dp.callback_query(F.data == "mix")
    async def mix_callback(call: CallbackQuery):
        await call.answer()
        session = sessions.get(call.from_user.id)
        if not session or not session.get("last_recs"):
            await call.message.answer("Сначала сделай подбор.", reply_markup=menu_keyboard()); return
        pairing = find_curated_pairing(session["profile"], session["last_recs"])
        if not pairing:
            await call.message.answer("Для текущих условий нет проверенного сочетания в ассортименте. Пропорции выдумывать не буду.", reply_markup=miniapp_keyboard(session["last_recs"], session["profile"]))
            return
        session["last_mix_rows"] = pairing[1]
        await send_bowl_photo(call.bot, call.message, session["profile"])
        await call.message.answer(build_pairing_text(session["profile"], pairing[1]) + "\n\nНажми «📋 Подробный состав» — там граммы, забивка, жар, замены и теория.", reply_markup=miniapp_keyboard(pairing[1], session["profile"]))

    @dp.callback_query(F.data == "profile")
    async def profile_callback(call: CallbackQuery):
        memory = load_memory(call.from_user.id, call.message)
        await call.answer()
        await call.message.answer(profile_text(memory), reply_markup=menu_keyboard())

    @dp.callback_query(F.data == "details")
    async def details_callback(call: CallbackQuery):
        await call.answer()
        session = await restore_session_for_user(call.message)
        rows = session.get("last_mix_rows") or session.get("last_recs") or []
        if not rows:
            await call.message.answer("Сначала сделай новый подбор — тогда раскрою подробный состав.", reply_markup=menu_keyboard())
            return
        await call.message.answer(
            "Подробности теперь открываются в мини-приложении.",
            reply_markup=miniapp_keyboard(rows, session["profile"])
        )

    @dp.callback_query(F.data == "remember")
    async def remember_callback(call: CallbackQuery):
        session = sessions.get(call.from_user.id)
        if not session or not session.get("last_mix_rows"):
            await call.answer("Сначала сделай подбор", show_alert=True)
            return
        mix = remember_current_mix(session)
        await call.answer("Запомнил 👍")
        await call.message.answer(
            "<b>🧠 Запомнил</b>\n"
            + html.escape(mix["name"])
            + "\n"
            + "\n".join(
                f"• {x['ratio']} {html.escape(x['brand'])} — {html.escape(x['name'])}"
                for x in mix["rows"]
            ),
            reply_markup=menu_keyboard(),
        )

    @dp.callback_query(F.data == "forget")
    async def forget_callback(call: CallbackQuery):
        memory = empty_memory(call.from_user.id, call.message)
        save_memory(memory)
        sessions[call.from_user.id] = {
            "profile": empty_profile(),
            "history": [],
            "memory": memory,
            "turns": 0,
            "shown": [],
            "last_mix_rows": [],
            "counted": False,
        }
        await call.answer("Память сброшена")
        await call.message.answer("Готово. Начинаем с чистого листа.", reply_markup=menu_keyboard())

    @dp.callback_query(F.data == "again")
    async def again_callback(call: CallbackQuery):
        session = sessions.get(call.from_user.id)
        if not session:
            memory = load_memory(call.from_user.id, call.message)
            session = {
                "profile": profile_from_memory(memory),
                "history": [],
                "memory": memory,
                "turns": 0,
                "shown": [],
                "last_mix_rows": [],
                "counted": False,
            }
            sessions[call.from_user.id] = session

        session["turns"] += 1
        rows = score_candidates(session["profile"], session["memory"])
        recs = make_recommendations(
            rows,
            exclude_names=session.get("shown", []) + list(recent_names(session["memory"])),
            diversity_offset=session["turns"] * 5,
            profile=session["profile"],
        )
        if not recs:
            recs = make_recommendations(
                rows,
                exclude_names=session.get("shown", []),
                diversity_offset=session["turns"] * 5,
                profile=session["profile"],
            )
        if not recs:
            recs = make_recommendations(rows, diversity_offset=session["turns"] * 5, profile=session["profile"])

        if recs:
            session["last_mix_rows"] = recs
            session["last_recs"] = recs
            session["shown"] = merge_unique(
                session.get("shown", []),
                [r["Бренд"] + " — " + r["Название"] for r in recs],
            )
            await call.answer()
            await call.message.answer(
                build_result(session["profile"], recs, session["memory"]),
                reply_markup=miniapp_keyboard(recs, session["profile"]),
            )
        else:
            await call.answer("Нужны ещё пожелания", show_alert=True)

    @dp.callback_query(F.data == "menu")
    async def menu_callback(call: CallbackQuery):
        await call.answer()
        await call.message.answer(commands_text(), reply_markup=menu_keyboard())

    @dp.message(F.voice)
    async def voice(message: Message):
        text = await transcribe_voice(bot, message)
        if text:
            await handle_turn(bot, message, text)
        else:
            await message.answer("Не разобрал голосовое. Попробуй ещё раз или напиши текстом.")

    @dp.message(F.text)
    async def text_message(message: Message):
        text = (message.text or "").strip()
        nt = norm(text).lstrip("/")

        if nt in {"меню", "menu", "команды", "команды бота"}:
            await message.answer(commands_text(), reply_markup=menu_keyboard())
            return

        if nt in {"запомни", "запомнить", "remember"}:
            session = sessions.get(message.from_user.id)
            if not session or not session.get("last_mix_rows"):
                await message.answer("Сначала сделай подбор, а потом напиши «запомни».")
                return
            mix = remember_current_mix(session)
            await message.answer(
                "<b>🧠 Запомнил</b>\n"
                + html.escape(mix["name"])
                + "\n"
                + "\n".join(
                    f"• {x['ratio']} {html.escape(x['brand'])} — {html.escape(x['name'])}"
                    for x in mix["rows"]
                ),
                reply_markup=menu_keyboard(),
            )
            return

        if nt in {"подробный состав", "подробно", "состав", "рецепт", "details"}:
            session = await restore_session_for_user(message)
            rows = session.get("last_mix_rows") or session.get("last_recs") or []
            if not rows:
                await message.answer("Сначала сделай новый подбор — тогда раскрою подробный состав.")
                return
            await message.answer(
                "Открыл подробности в мини-приложении.",
                reply_markup=miniapp_keyboard(rows, session["profile"])
            )
            return

        if nt in {"мой профиль", "профиль", "profile"}:
            memory = load_memory(message.from_user.id, message)
            await message.answer(profile_text(memory), reply_markup=menu_keyboard())
            return

        if nt in {"ещё вариант", "еще вариант", "again"}:
            await message.answer("Нажми «🔄 Ещё вариант» под последним подбором.", reply_markup=menu_keyboard())
            return

        if nt in {"сбросить", "reset", "забыть"}:
            memory = empty_memory(message.from_user.id, message)
            save_memory(memory)
            sessions[message.from_user.id] = {
                "profile": empty_profile(),
                "history": [],
                "memory": memory,
                "turns": 0,
                "shown": [],
                "last_mix_rows": [],
                "counted": False,
            }
            await message.answer("Готово. Начинаем с чистого листа.", reply_markup=menu_keyboard())
            return

        if text:
            await handle_turn(bot, message, text)

    logger.info("Starting Telegram long polling")
    try:
        await dp.start_polling(bot)
    except Exception:
        logger.exception("Telegram polling stopped with an error")
        raise


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        logger.exception("Bot process exited unexpectedly")
        raise
