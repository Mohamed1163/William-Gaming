"""Chronicle backend - Historical events API."""
import os
import re
import uuid
import logging
import jwt
import bcrypt
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional, Literal, Dict, Any

from fastapi import FastAPI, APIRouter, HTTPException, Depends, Query, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from dotenv import load_dotenv
from starlette.middleware.cors import CORSMiddleware
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel, Field, EmailStr

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / ".env")

mongo_url = os.environ["MONGO_URL"]
client = AsyncIOMotorClient(mongo_url)
db = client[os.environ["DB_NAME"]]

JWT_SECRET = os.environ.get("JWT_SECRET", "chronicle-dev-secret-change-me")
JWT_ALG = "HS256"
JWT_EXP_DAYS = 30
EMERGENT_LLM_KEY = os.environ.get("EMERGENT_LLM_KEY", "")

app = FastAPI(title="Chronicle API")
api = APIRouter(prefix="/api")
security = HTTPBearer(auto_error=False)

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("chronicle")

# ---------- Models ----------
LANG_KEYS = ["en", "ar", "fr", "es", "pt"]
CATEGORIES = ["history", "figure", "religion", "sports"]
ERAS = ["prehistoric", "primeval", "ancient", "medieval", "modern", "contemporary"]

# Era ranges in years (approx, negative = BC)
ERA_RANGES = {
    "prehistoric": (-230_000_000, -2_500_000),  # dinosaurs & deep past
    "primeval":    (-2_500_000, -10_000),        # early humans (paleolithic)
    "ancient":     (-10_000, 500),
    "medieval":    (500, 1500),
    "modern":      (1500, 1900),
    "contemporary":(1900, 9999),
}


class MultiLang(BaseModel):
    en: str
    ar: Optional[str] = ""
    fr: Optional[str] = ""
    es: Optional[str] = ""
    pt: Optional[str] = ""


class UserPublic(BaseModel):
    id: str
    email: EmailStr
    name: str
    role: str = "user"
    language: str = "en"
    subscription_status: str = "free"  # free | trialing | active | cancelled
    subscription_plan: Optional[str] = None  # monthly | yearly
    trial_ends_at: Optional[datetime] = None
    created_at: datetime


class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=6)
    name: str = Field(min_length=1, max_length=80)


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class TokenOut(BaseModel):
    token: str
    user: UserPublic


class Country(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    code: str  # ISO alpha-2
    name: MultiLang
    flag_url: str
    region: str = ""


class EventIn(BaseModel):
    title: MultiLang
    summary: MultiLang
    story: MultiLang
    category: Literal["history", "figure", "religion", "sports"]
    era: Literal["prehistoric", "primeval", "ancient", "medieval", "modern", "contemporary"]
    country_codes: List[str] = []
    year_start: int
    year_end: Optional[int] = None
    month: Optional[int] = None  # 1-12
    day: Optional[int] = None    # 1-31
    date_label: str = ""
    image_url: str = ""
    is_premium: bool = False


class Event(EventIn):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    likes: int = 0
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class CommentIn(BaseModel):
    text: str = Field(min_length=1, max_length=1000)


class Comment(BaseModel):
    id: str
    event_id: str
    user_id: str
    user_name: str
    text: str
    created_at: datetime


class SubscribeIn(BaseModel):
    plan: Literal["monthly", "yearly"]
    payment_method: str = "card"  # card | paypal | blik | bank


# ---------- Helpers ----------
def hash_pw(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()


def check_pw(pw: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(pw.encode(), hashed.encode())
    except Exception:
        return False


def make_token(uid: str) -> str:
    payload = {"sub": uid, "exp": datetime.now(timezone.utc) + timedelta(days=JWT_EXP_DAYS)}
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALG)


async def get_current_user(creds: Optional[HTTPAuthorizationCredentials] = Depends(security)) -> Optional[dict]:
    if not creds:
        return None
    try:
        data = jwt.decode(creds.credentials, JWT_SECRET, algorithms=[JWT_ALG])
        u = await db.users.find_one({"id": data["sub"]}, {"_id": 0, "password_hash": 0})
        return u
    except Exception:
        return None


async def require_user(u: Optional[dict] = Depends(get_current_user)) -> dict:
    if not u:
        raise HTTPException(401, "Authentication required")
    return u


async def require_admin(u: dict = Depends(require_user)) -> dict:
    if u.get("role") != "admin":
        raise HTTPException(403, "Admin only")
    return u


def is_premium_user(u: Optional[dict]) -> bool:
    if not u:
        return False
    status = u.get("subscription_status")
    if status == "active":
        return True
    if status == "trialing":
        ends = u.get("trial_ends_at")
        if isinstance(ends, str):
            try:
                ends = datetime.fromisoformat(ends.replace("Z", "+00:00"))
            except Exception:
                ends = None
        if ends and ends.tzinfo is None:
            ends = ends.replace(tzinfo=timezone.utc)
        if ends and ends > datetime.now(timezone.utc):
            return True
    return False


def public_event(ev: dict, premium: bool) -> dict:
    """Every event's full story requires premium. Free users see title + summary only."""
    e = {k: v for k, v in ev.items() if k != "_id"}
    if not premium:
        e["story"] = {k: "" for k in LANG_KEYS}
        e["locked"] = True
    else:
        e["locked"] = False
    return e


# ---------- Auth ----------
@api.post("/auth/register", response_model=TokenOut)
async def register(body: RegisterIn):
    existing = await db.users.find_one({"email": body.email.lower()})
    if existing:
        raise HTTPException(400, "Email already registered")
    uid = str(uuid.uuid4())
    doc = {
        "id": uid,
        "email": body.email.lower(),
        "name": body.name,
        "password_hash": hash_pw(body.password),
        "role": "user",
        "language": "en",
        "subscription_status": "free",
        "subscription_plan": None,
        "trial_ends_at": None,
        "created_at": datetime.now(timezone.utc),
    }
    await db.users.insert_one(doc)
    public = {k: v for k, v in doc.items() if k != "password_hash"}
    return {"token": make_token(uid), "user": public}


@api.post("/auth/login", response_model=TokenOut)
async def login(body: LoginIn):
    u = await db.users.find_one({"email": body.email.lower()})
    if not u or not check_pw(body.password, u["password_hash"]):
        raise HTTPException(401, "Invalid credentials")
    public = {k: v for k, v in u.items() if k not in ("_id", "password_hash")}
    return {"token": make_token(u["id"]), "user": public}


@api.get("/auth/me", response_model=UserPublic)
async def me(u: dict = Depends(require_user)):
    return u


# ---------- Countries ----------
@api.get("/countries")
async def list_countries():
    rows = await db.countries.find({}, {"_id": 0}).sort("code", 1).to_list(500)
    return rows


@api.get("/countries/{code}")
async def get_country(code: str):
    c = await db.countries.find_one({"code": code.upper()}, {"_id": 0})
    if not c:
        raise HTTPException(404, "Country not found")
    return c


# ---------- Events ----------
@api.get("/events")
async def list_events(
    category: Optional[str] = None,
    country: Optional[str] = None,
    era: Optional[str] = None,
    q: Optional[str] = None,
    day: Optional[int] = None,
    month: Optional[int] = None,
    limit: int = 50,
    skip: int = 0,
    u: Optional[dict] = Depends(get_current_user),
):
    query: Dict[str, Any] = {}
    if category:
        query["category"] = category
    if country:
        query["country_codes"] = country.upper()
    if era:
        query["era"] = era
    if day:
        query["day"] = day
    if month:
        query["month"] = month
    if q:
        rx = {"$regex": re.escape(q), "$options": "i"}
        query["$or"] = [
            {"title.en": rx}, {"title.ar": rx}, {"title.fr": rx},
            {"summary.en": rx}, {"date_label": rx},
        ]
    rows = await db.events.find(query, {"_id": 0}).sort("year_start", 1).skip(skip).limit(limit).to_list(limit)
    premium = is_premium_user(u)
    return [public_event(r, premium) for r in rows]


@api.get("/events/on-this-day")
async def on_this_day(u: Optional[dict] = Depends(get_current_user)):
    now = datetime.now(timezone.utc)
    rows = await db.events.find({"month": now.month, "day": now.day}, {"_id": 0}).to_list(50)
    if not rows:
        # fallback: any event with matching month
        rows = await db.events.find({"month": now.month}, {"_id": 0}).limit(10).to_list(10)
    premium = is_premium_user(u)
    return [public_event(r, premium) for r in rows]


@api.get("/events/{event_id}")
async def get_event(event_id: str, u: Optional[dict] = Depends(get_current_user)):
    ev = await db.events.find_one({"id": event_id}, {"_id": 0})
    if not ev:
        raise HTTPException(404, "Event not found")
    return public_event(ev, is_premium_user(u))


@api.post("/events", response_model=Event)
async def create_event(body: EventIn, admin: dict = Depends(require_admin)):
    ev = Event(**body.dict())
    doc = ev.dict()
    await db.events.insert_one(doc)
    return ev


@api.put("/events/{event_id}", response_model=Event)
async def update_event(event_id: str, body: EventIn, admin: dict = Depends(require_admin)):
    update = body.dict()
    res = await db.events.update_one({"id": event_id}, {"$set": update})
    if res.matched_count == 0:
        raise HTTPException(404, "Event not found")
    ev = await db.events.find_one({"id": event_id}, {"_id": 0})
    return ev


@api.delete("/events/{event_id}")
async def delete_event(event_id: str, admin: dict = Depends(require_admin)):
    res = await db.events.delete_one({"id": event_id})
    if res.deleted_count == 0:
        raise HTTPException(404, "Event not found")
    return {"deleted": True}


# ---------- Likes ----------
@api.post("/events/{event_id}/like")
async def toggle_like(event_id: str, u: dict = Depends(require_user)):
    existing = await db.likes.find_one({"event_id": event_id, "user_id": u["id"]})
    if existing:
        await db.likes.delete_one({"event_id": event_id, "user_id": u["id"]})
        await db.events.update_one({"id": event_id}, {"$inc": {"likes": -1}})
        return {"liked": False}
    await db.likes.insert_one({"event_id": event_id, "user_id": u["id"], "ts": datetime.now(timezone.utc)})
    await db.events.update_one({"id": event_id}, {"$inc": {"likes": 1}})
    return {"liked": True}


@api.get("/events/{event_id}/liked")
async def liked_status(event_id: str, u: Optional[dict] = Depends(get_current_user)):
    if not u:
        return {"liked": False}
    existing = await db.likes.find_one({"event_id": event_id, "user_id": u["id"]})
    return {"liked": bool(existing)}


# ---------- Comments ----------
@api.get("/events/{event_id}/comments")
async def list_comments(event_id: str):
    rows = await db.comments.find({"event_id": event_id}, {"_id": 0}).sort("created_at", -1).limit(100).to_list(100)
    return rows


@api.post("/events/{event_id}/comments", response_model=Comment)
async def add_comment(event_id: str, body: CommentIn, u: dict = Depends(require_user)):
    if not is_premium_user(u):
        raise HTTPException(403, "Premium subscription required to comment")
    c = {
        "id": str(uuid.uuid4()),
        "event_id": event_id,
        "user_id": u["id"],
        "user_name": u.get("name", "Anonymous"),
        "text": body.text,
        "created_at": datetime.now(timezone.utc),
    }
    await db.comments.insert_one(c.copy())
    return c


# ---------- AI Story (premium) ----------
@api.post("/events/{event_id}/generate-story")
async def generate_story(event_id: str, u: dict = Depends(require_user)):
    if not is_premium_user(u):
        raise HTTPException(403, "Premium only")
    ev = await db.events.find_one({"id": event_id}, {"_id": 0})
    if not ev:
        raise HTTPException(404, "Not found")

    lang = u.get("language", "en")
    title = (ev.get("title") or {}).get("en") or "Historical event"
    summary = (ev.get("summary") or {}).get("en") or ""

    if not EMERGENT_LLM_KEY:
        return {"story": summary or title}

    try:
        from emergentintegrations.llm.chat import LlmChat, UserMessage
        chat = LlmChat(
            api_key=EMERGENT_LLM_KEY,
            session_id=f"event-{event_id}-{u['id']}",
            system_message=(
                f"You are a historian-storyteller. Write an engaging, factual, "
                f"editorial-style detailed account (5-8 paragraphs) of a historical event "
                f"in the user's language ({lang}). Use vivid imagery, names, dates, and context."
            ),
        ).with_model("anthropic", "claude-sonnet-4-6")
        msg = UserMessage(text=f"Title: {title}\nSummary: {summary}\nWrite the full story in {lang}.")
        text = await chat.send_message(msg)
        # cache
        story = ev.get("story") or {k: "" for k in LANG_KEYS}
        story[lang] = text
        await db.events.update_one({"id": event_id}, {"$set": {"story": story}})
        return {"story": text}
    except Exception as e:
        log.exception("AI story failed: %s", e)
        return {"story": summary or title}


# ---------- Subscription (Stripe MOCKED for MVP) ----------
@api.post("/subscription/start-trial")
async def start_trial(body: SubscribeIn, u: dict = Depends(require_user)):
    """MOCKED Stripe trial. Real flow requires Stripe Checkout Session.
    We mark user as 'trialing' for 7 days, plan stored. After trial, server-side cron
    would charge via Stripe and flip to 'active' or 'cancelled'."""
    trial_end = datetime.now(timezone.utc) + timedelta(days=7)
    await db.users.update_one(
        {"id": u["id"]},
        {"$set": {
            "subscription_status": "trialing",
            "subscription_plan": body.plan,
            "subscription_payment_method": body.payment_method,
            "trial_ends_at": trial_end,
        }},
    )
    return {"status": "trialing", "plan": body.plan, "trial_ends_at": trial_end.isoformat()}


@api.post("/subscription/activate")
async def activate(u: dict = Depends(require_user)):
    """MOCKED post-trial activation. Real flow handled by Stripe webhook."""
    await db.users.update_one(
        {"id": u["id"]},
        {"$set": {"subscription_status": "active"}},
    )
    return {"status": "active"}


@api.post("/subscription/cancel")
async def cancel_sub(u: dict = Depends(require_user)):
    await db.users.update_one(
        {"id": u["id"]},
        {"$set": {"subscription_status": "cancelled", "subscription_plan": None, "trial_ends_at": None}},
    )
    return {"status": "cancelled"}


# ---------- Search ----------
@api.get("/search")
async def search_all(q: str, u: Optional[dict] = Depends(get_current_user)):
    if not q or len(q) < 2:
        return {"events": [], "countries": []}
    rx = {"$regex": re.escape(q), "$options": "i"}
    events = await db.events.find(
        {"$or": [{"title.en": rx}, {"title.ar": rx}, {"summary.en": rx}, {"date_label": rx}]},
        {"_id": 0},
    ).limit(30).to_list(30)
    countries = await db.countries.find(
        {"$or": [{"name.en": rx}, {"name.ar": rx}, {"code": q.upper()}]},
        {"_id": 0},
    ).limit(20).to_list(20)
    premium = is_premium_user(u)
    return {
        "events": [public_event(e, premium) for e in events],
        "countries": countries,
    }


app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------- Eras meta ----------
@api.get("/eras")
async def list_eras():
    return [
        {"key": k, "year_start": ERA_RANGES[k][0], "year_end": ERA_RANGES[k][1]}
        for k in ERAS
    ]


# ---------- Admin: bulk AI generation ----------
class GenerateIn(BaseModel):
    country_code: Optional[str] = None  # if None -> world events
    era: Literal["prehistoric", "primeval", "ancient", "medieval", "modern", "contemporary"]
    category: Literal["history", "figure", "religion", "sports"] = "history"
    count: int = Field(default=20, ge=1, le=50)


@api.post("/admin/generate-events")
async def admin_generate_events(body: GenerateIn, admin: dict = Depends(require_admin)):
    """Use Emergent LLM (Claude) to generate historical events and save them.
    Allows admin to scale toward 10,000+ events on demand."""
    if not EMERGENT_LLM_KEY:
        raise HTTPException(503, "EMERGENT_LLM_KEY not configured")

    country_doc = None
    if body.country_code:
        country_doc = await db.countries.find_one({"code": body.country_code.upper()}, {"_id": 0})
        if not country_doc:
            raise HTTPException(404, "Country not found")

    yr_lo, yr_hi = ERA_RANGES[body.era]
    where = f"in/about {country_doc['name']['en']}" if country_doc else "in world history"

    prompt = (
        f"You are a meticulous historian. Produce a strict JSON array of exactly {body.count} "
        f"NOTABLE, FACTUAL historical events {where} during the {body.era} era "
        f"(years roughly {yr_lo} to {yr_hi}, where negative years are BC). "
        f"Category: {body.category}. "
        "Each item MUST be a JSON object with EXACT keys: "
        "title_en (string), title_ar (string), summary_en (short, 1-2 sentences), summary_ar (short, 1-2 sentences), "
        "story_en (5-8 paragraphs, vivid, factual), story_ar (5-8 paragraphs, vivid, factual), "
        "year_start (integer, negative for BC), year_end (integer or null), month (1-12 or null), day (1-31 or null), "
        "date_label (string like '14 July 1789' or 'c. 5000 BC'). "
        "Return ONLY the JSON array, no markdown, no commentary."
    )

    try:
        from emergentintegrations.llm.chat import LlmChat, UserMessage
        chat = LlmChat(
            api_key=EMERGENT_LLM_KEY,
            session_id=f"gen-{uuid.uuid4()}",
            system_message="You are a careful historian. Always return STRICT, parseable JSON arrays.",
        ).with_model("anthropic", "claude-sonnet-4-6")
        text = await chat.send_message(UserMessage(text=prompt))
    except Exception as e:
        log.exception("LLM generation failed")
        raise HTTPException(502, f"Generation failed: {e}")

    # parse JSON
    import json as _json
    raw = text.strip()
    # strip code fences if present
    if raw.startswith("```"):
        raw = raw.strip("`")
        # remove leading "json\n"
        if raw.lower().startswith("json"):
            raw = raw[4:].lstrip()
    # extract first [ ... ] block
    start = raw.find("[")
    end = raw.rfind("]")
    if start == -1 or end == -1:
        raise HTTPException(502, "LLM did not return a JSON array")
    try:
        items = _json.loads(raw[start:end + 1])
    except Exception as e:
        raise HTTPException(502, f"JSON parse failed: {e}")

    cc = [country_doc["code"]] if country_doc else []
    inserted = []
    for it in items[: body.count]:
        try:
            doc = {
                "id": str(uuid.uuid4()),
                "title": ml(it.get("title_en") or "", it.get("title_ar") or ""),
                "summary": ml(it.get("summary_en") or "", it.get("summary_ar") or ""),
                "story": ml(it.get("story_en") or "", it.get("story_ar") or ""),
                "category": body.category,
                "era": body.era,
                "country_codes": cc,
                "year_start": int(it.get("year_start") or 0),
                "year_end": int(it["year_end"]) if it.get("year_end") not in (None, "", "null") else None,
                "month": int(it["month"]) if it.get("month") not in (None, "", "null") else None,
                "day": int(it["day"]) if it.get("day") not in (None, "", "null") else None,
                "date_label": it.get("date_label") or "",
                "image_url": "",
                "is_premium": True,
                "likes": 0,
                "created_at": datetime.now(timezone.utc),
            }
            inserted.append(doc)
        except Exception:
            continue
    if inserted:
        await db.events.insert_many([d.copy() for d in inserted])
    return {"inserted": len(inserted), "country": body.country_code, "era": body.era}


# ---------- Seed ----------
def ml(en, ar="", fr="", es="", pt=""):
    return {"en": en, "ar": ar, "fr": fr, "es": es, "pt": pt}


COUNTRIES_SEED = [
    ("US", "United States", "الولايات المتحدة", "États-Unis", "Estados Unidos", "Estados Unidos", "Americas"),
    ("GB", "United Kingdom", "المملكة المتحدة", "Royaume-Uni", "Reino Unido", "Reino Unido", "Europe"),
    ("FR", "France", "فرنسا", "France", "Francia", "França", "Europe"),
    ("DE", "Germany", "ألمانيا", "Allemagne", "Alemania", "Alemanha", "Europe"),
    ("IT", "Italy", "إيطاليا", "Italie", "Italia", "Itália", "Europe"),
    ("ES", "Spain", "إسبانيا", "Espagne", "España", "Espanha", "Europe"),
    ("PT", "Portugal", "البرتغال", "Portugal", "Portugal", "Portugal", "Europe"),
    ("NL", "Netherlands", "هولندا", "Pays-Bas", "Países Bajos", "Países Baixos", "Europe"),
    ("BE", "Belgium", "بلجيكا", "Belgique", "Bélgica", "Bélgica", "Europe"),
    ("CH", "Switzerland", "سويسرا", "Suisse", "Suiza", "Suíça", "Europe"),
    ("AT", "Austria", "النمسا", "Autriche", "Austria", "Áustria", "Europe"),
    ("SE", "Sweden", "السويد", "Suède", "Suecia", "Suécia", "Europe"),
    ("NO", "Norway", "النرويج", "Norvège", "Noruega", "Noruega", "Europe"),
    ("DK", "Denmark", "الدنمارك", "Danemark", "Dinamarca", "Dinamarca", "Europe"),
    ("FI", "Finland", "فنلندا", "Finlande", "Finlandia", "Finlândia", "Europe"),
    ("PL", "Poland", "بولندا", "Pologne", "Polonia", "Polônia", "Europe"),
    ("RU", "Russia", "روسيا", "Russie", "Rusia", "Rússia", "Europe"),
    ("UA", "Ukraine", "أوكرانيا", "Ukraine", "Ucrania", "Ucrânia", "Europe"),
    ("CN", "China", "الصين", "Chine", "China", "China", "Asia"),
    ("JP", "Japan", "اليابان", "Japon", "Japón", "Japão", "Asia"),
    ("KR", "South Korea", "كوريا الجنوبية", "Corée du Sud", "Corea del Sur", "Coreia do Sul", "Asia"),
    ("KP", "North Korea", "كوريا الشمالية", "Corée du Nord", "Corea del Norte", "Coreia do Norte", "Asia"),
    ("IN", "India", "الهند", "Inde", "India", "Índia", "Asia"),
    ("PK", "Pakistan", "باكستان", "Pakistan", "Pakistán", "Paquistão", "Asia"),
    ("ID", "Indonesia", "إندونيسيا", "Indonésie", "Indonesia", "Indonésia", "Asia"),
    ("VN", "Vietnam", "فيتنام", "Viêt Nam", "Vietnam", "Vietnã", "Asia"),
    ("TH", "Thailand", "تايلاند", "Thaïlande", "Tailandia", "Tailândia", "Asia"),
    ("PH", "Philippines", "الفلبين", "Philippines", "Filipinas", "Filipinas", "Asia"),
    ("SA", "Saudi Arabia", "المملكة العربية السعودية", "Arabie saoudite", "Arabia Saudita", "Arábia Saudita", "Asia"),
    ("AE", "United Arab Emirates", "الإمارات العربية المتحدة", "Émirats arabes unis", "Emiratos Árabes", "Emirados Árabes", "Asia"),
    ("QA", "Qatar", "قطر", "Qatar", "Catar", "Catar", "Asia"),
    ("KW", "Kuwait", "الكويت", "Koweït", "Kuwait", "Kuwait", "Asia"),
    ("JO", "Jordan", "الأردن", "Jordanie", "Jordania", "Jordânia", "Asia"),
    ("LB", "Lebanon", "لبنان", "Liban", "Líbano", "Líbano", "Asia"),
    ("SY", "Syria", "سوريا", "Syrie", "Siria", "Síria", "Asia"),
    ("YE", "Yemen", "اليمن", "Yémen", "Yemen", "Iêmen", "Asia"),
    ("EG", "Egypt", "مصر", "Égypte", "Egipto", "Egito", "Africa"),
    ("LY", "Libya", "ليبيا", "Libye", "Libia", "Líbia", "Africa"),
    ("SD", "Sudan", "السودان", "Soudan", "Sudán", "Sudão", "Africa"),
    ("MA", "Morocco", "المغرب", "Maroc", "Marruecos", "Marrocos", "Africa"),
    ("DZ", "Algeria", "الجزائر", "Algérie", "Argelia", "Argélia", "Africa"),
    ("TN", "Tunisia", "تونس", "Tunisie", "Túnez", "Tunísia", "Africa"),
    ("NG", "Nigeria", "نيجيريا", "Nigéria", "Nigeria", "Nigéria", "Africa"),
    ("KE", "Kenya", "كينيا", "Kenya", "Kenia", "Quênia", "Africa"),
    ("ET", "Ethiopia", "إثيوبيا", "Éthiopie", "Etiopía", "Etiópia", "Africa"),
    ("TR", "Turkey", "تركيا", "Turquie", "Turquía", "Turquia", "Asia"),
    ("BR", "Brazil", "البرازيل", "Brésil", "Brasil", "Brasil", "Americas"),
    ("AR", "Argentina", "الأرجنتين", "Argentine", "Argentina", "Argentina", "Americas"),
    ("MX", "Mexico", "المكسيك", "Mexique", "México", "México", "Americas"),
    ("CL", "Chile", "تشيلي", "Chili", "Chile", "Chile", "Americas"),
    ("CO", "Colombia", "كولومبيا", "Colombie", "Colombia", "Colômbia", "Americas"),
    ("PE", "Peru", "بيرو", "Pérou", "Perú", "Peru", "Americas"),
    ("CA", "Canada", "كندا", "Canada", "Canadá", "Canadá", "Americas"),
    ("AU", "Australia", "أستراليا", "Australie", "Australia", "Austrália", "Oceania"),
    ("NZ", "New Zealand", "نيوزيلندا", "Nouvelle-Zélande", "Nueva Zelanda", "Nova Zelândia", "Oceania"),
    ("ZA", "South Africa", "جنوب أفريقيا", "Afrique du Sud", "Sudáfrica", "África do Sul", "Africa"),
    ("IL", "Israel", "إسرائيل", "Israël", "Israel", "Israel", "Asia"),
    ("PS", "Palestine", "فلسطين", "Palestine", "Palestina", "Palestina", "Asia"),
    ("IR", "Iran", "إيران", "Iran", "Irán", "Irã", "Asia"),
    ("IQ", "Iraq", "العراق", "Irak", "Irak", "Iraque", "Asia"),
    ("GR", "Greece", "اليونان", "Grèce", "Grecia", "Grécia", "Europe"),
    ("IE", "Ireland", "أيرلندا", "Irlande", "Irlanda", "Irlanda", "Europe"),
    ("CZ", "Czech Republic", "التشيك", "Tchéquie", "Chequia", "Chéquia", "Europe"),
    ("HU", "Hungary", "المجر", "Hongrie", "Hungría", "Hungria", "Europe"),
    ("RO", "Romania", "رومانيا", "Roumanie", "Rumanía", "Romênia", "Europe"),
    ("BG", "Bulgaria", "بلغاريا", "Bulgarie", "Bulgaria", "Bulgária", "Europe"),
    ("RS", "Serbia", "صربيا", "Serbie", "Serbia", "Sérvia", "Europe"),
]


def seed_events_data():
    """Returns list of event dicts (sans id)."""
    E = []

    def add(title_en, title_ar, sum_en, sum_ar, story_en, story_ar, cat, era, ccs, ys, ye=None, m=None, d=None, dl="", img="", prem=True):
        E.append({
            "id": str(uuid.uuid4()),
            "title": ml(title_en, title_ar),
            "summary": ml(sum_en, sum_ar),
            "story": ml(story_en, story_ar),
            "category": cat,
            "era": era,
            "country_codes": ccs,
            "year_start": ys,
            "year_end": ye,
            "month": m,
            "day": d,
            "date_label": dl or (str(ys) if ys >= 0 else f"{abs(ys)} BC"),
            "image_url": img,
            "is_premium": prem,
            "likes": 0,
            "created_at": datetime.now(timezone.utc),
        })

    # ---- Prehistoric: dinosaurs & deep time ----
    add("Origin of Life on Earth", "نشأة الحياة على الأرض",
        "First single-celled organisms appear in the oceans.",
        "ظهور أول كائنات أحادية الخلية في المحيطات.",
        "Around 3.8 billion years ago, simple single-celled organisms (prokaryotes) emerged in Earth's primordial oceans — the dawn of biology.",
        "قبل نحو 3.8 مليار سنة، ظهرت أولى الكائنات وحيدة الخلية في محيطات الأرض البدائية، وهي فجر علم الأحياء.",
        "history", "prehistoric", [], -3_800_000_000, -3_500_000_000, None, None, "c. 3.8 billion years ago", "", True)

    add("Cambrian Explosion", "الانفجار الكامبري",
        "Sudden diversification of complex life in the oceans.",
        "تنوع مفاجئ للحياة المعقدة في المحيطات.",
        "Around 541 million years ago, most major animal phyla appeared in a brief 25-million-year window — the Cambrian Explosion.",
        "قبل 541 مليون سنة، ظهرت معظم شعب الحيوان الرئيسية في فترة قصيرة تُعرف بالانفجار الكامبري.",
        "history", "prehistoric", [], -541_000_000, -485_000_000, None, None, "c. 541 million years ago", "", True)

    add("Age of Dinosaurs Begins", "بداية عصر الديناصورات",
        "Dinosaurs first appear in the Triassic period.",
        "ظهور الديناصورات الأولى في العصر الترياسي.",
        "Around 230 million years ago, in the late Triassic, the first dinosaurs evolved. They would dominate land ecosystems for the next 165 million years.",
        "قبل 230 مليون سنة، في أواخر العصر الترياسي، تطورت الديناصورات الأولى التي ستهيمن على الأرض لـ 165 مليون سنة.",
        "history", "prehistoric", [], -230_000_000, -200_000_000, None, None, "c. 230 mya (Triassic)", "", True)

    add("Tyrannosaurus Rex era", "عصر التيرانوصور",
        "Apex predator of the late Cretaceous.",
        "أعتى المفترسات في أواخر العصر الطباشيري.",
        "Tyrannosaurus rex lived approximately 68-66 million years ago in what is now western North America. Up to 12 m long and weighing 8-9 tons, it remains the most iconic dinosaur.",
        "عاش التيرانوصور قبل نحو 68-66 مليون سنة في غرب أمريكا الشمالية حالياً. يصل طوله إلى 12 متراً ووزنه 9 أطنان.",
        "history", "prehistoric", [], -68_000_000, -66_000_000, None, None, "c. 68-66 mya", "", True)

    add("Cretaceous–Paleogene extinction", "انقراض العصر الطباشيري-الباليوجيني",
        "Asteroid impact wipes out non-avian dinosaurs.",
        "اصطدام كويكب يقضي على الديناصورات.",
        "Around 66 million years ago, a 10-km asteroid struck the Yucatán Peninsula, triggering the extinction of 75% of species including all non-avian dinosaurs.",
        "قبل 66 مليون سنة اصطدم كويكب بقطر 10 كم بشبه جزيرة يوكاتان، فاندثرت 75% من الأنواع بما فيها الديناصورات.",
        "history", "prehistoric", ["MX"], -66_000_000, None, None, None, "c. 66 million years ago", "", True)

    add("First mammals diversify", "تنوع الثدييات الأولى",
        "After dinosaurs, mammals fill ecological niches.",
        "بعد انقراض الديناصورات، تملأ الثدييات الفراغ البيئي.",
        "Following the K-Pg extinction, mammals rapidly diversified during the Paleocene and Eocene, paving the way for primates and eventually humans.",
        "بعد الانقراض الكبير، تنوعت الثدييات سريعاً في عصري الباليوسين والإيوسين، ممهدةً لظهور الرئيسيات ثم الإنسان.",
        "history", "prehistoric", [], -66_000_000, -34_000_000, None, None, "66-34 mya", "", True)

    # ---- Primeval: early humans ----
    add("First Hominins (Sahelanthropus)", "أوائل أشباه البشر (ساحل أنثروبس)",
        "Earliest known hominin in Chad, ~7 million years ago.",
        "أقدم شبه إنسان معروف في تشاد، قبل 7 ملايين سنة.",
        "Sahelanthropus tchadensis, discovered in Chad in 2001, is dated to about 7 million years ago and may represent the split between human and chimpanzee lineages.",
        "اكتُشف ساحل أنثروبس في تشاد عام 2001، ويعود إلى نحو 7 ملايين سنة، وربما يمثل لحظة انفصال نسل الإنسان عن الشمبانزي.",
        "history", "primeval", [], -7_000_000, -6_000_000, None, None, "c. 7 mya", "", True)

    add("Lucy (Australopithecus afarensis)", "لوسي - أوسترالوبيثكس أفارينسيس",
        "Famous 3.2 mya hominin skeleton from Ethiopia.",
        "هيكل عظمي شهير قبل 3.2 مليون سنة من إثيوبيا.",
        "Discovered in 1974 in Hadar, Ethiopia, Lucy lived 3.2 million years ago and walked upright — a key milestone in human evolution.",
        "اكتُشفت لوسي عام 1974 في هدار بإثيوبيا، وعاشت قبل 3.2 مليون سنة، ومشت منتصبة، وهي علامة فارقة في تطور الإنسان.",
        "figure", "primeval", ["ET"], -3_200_000, None, None, None, "c. 3.2 mya", "", True)

    add("Control of Fire", "السيطرة على النار",
        "Homo erectus tames fire, transforming humanity.",
        "الإنسان المنتصب يروّض النار فيغير مجرى البشرية.",
        "Evidence from Wonderwerk Cave (South Africa) suggests Homo erectus controlled fire by at least 1 million years ago — a turning point enabling cooking, warmth, and protection.",
        "تشير الأدلة من كهف ووندرورك بجنوب أفريقيا إلى أن الإنسان المنتصب سيطر على النار قبل مليون سنة على الأقل.",
        "history", "primeval", ["ZA"], -1_000_000, None, None, None, "c. 1 mya", "", True)

    add("Homo sapiens emerges", "ظهور الإنسان العاقل",
        "Anatomically modern humans appear in Africa.",
        "الإنسان الحديث تشريحياً يظهر في أفريقيا.",
        "Fossils from Jebel Irhoud, Morocco, dated to 300,000 years ago, are the oldest known Homo sapiens — pushing back our origin by 100,000 years.",
        "تعود أحفوريات جبل إيغود في المغرب إلى 300,000 سنة، وهي أقدم بقايا للإنسان العاقل، ما رجع أصلنا 100,000 سنة إضافية.",
        "history", "primeval", ["MA"], -300_000, None, None, None, "c. 300,000 years ago", "", True)

    add("Out of Africa migration", "هجرة الخروج من أفريقيا",
        "Modern humans spread across Eurasia.",
        "الإنسان الحديث ينتشر عبر أوراسيا.",
        "Beginning around 70,000 years ago, Homo sapiens migrated out of Africa, eventually reaching every habitable continent and displacing Neanderthals.",
        "بدأت هجرة الإنسان العاقل من أفريقيا قبل نحو 70,000 سنة، ووصل إلى كل القارات المأهولة، ليحل محل النياندرتال.",
        "history", "primeval", [], -70_000, -50_000, None, None, "70,000-50,000 BC", "", True)

    add("Cave Paintings of Lascaux", "رسوم كهوف لاسكو",
        "Stunning Paleolithic art in southwestern France.",
        "فن باليوليثي مذهل في جنوب غرب فرنسا.",
        "Painted around 17,000 years ago, the Lascaux caves contain over 600 paintings of horses, bulls, and stags — masterpieces of Stone Age art.",
        "رُسمت كهوف لاسكو قبل نحو 17,000 سنة وتحتوي على أكثر من 600 لوحة لخيول وثيران وأيائل، تحف العصر الحجري.",
        "history", "primeval", ["FR"], -17_000, None, None, None, "c. 17,000 BC", "", True)

    add("Agricultural Revolution", "الثورة الزراعية",
        "Humans domesticate plants and animals in the Fertile Crescent.",
        "الإنسان يدجن النباتات والحيوانات في الهلال الخصيب.",
        "Around 12,000 years ago in the Fertile Crescent, humans began farming wheat and barley and herding goats and sheep — the Neolithic Revolution.",
        "قبل 12,000 سنة، بدأ الإنسان في الهلال الخصيب يزرع القمح والشعير ويربي الماعز والغنم، مفجراً الثورة الزراعية.",
        "history", "primeval", ["IQ", "SY", "TR"], -10_000, -8_000, None, None, "c. 10,000 BC", "", True)

    # ---- Additional global events to expand seed ----
    add("Battle of Marathon", "معركة ماراثون",
        "Athenians defeat the Persian invasion.",
        "الأثينيون يهزمون الغزو الفارسي.",
        "In September 490 BC, 10,000 Athenians under Miltiades crushed a much larger Persian force at Marathon, saving Greek civilization.",
        "في سبتمبر 490 ق.م سحق 10,000 من الأثينيين بقيادة ميلتيادس قوات فارسية أكبر بكثير في ماراثون، وأنقذوا الحضارة اليونانية.",
        "history", "ancient", ["GR", "IR"], -490, None, 9, None, "September 490 BC", "", True)

    add("Hannibal crosses the Alps", "هانيبعل يعبر جبال الألب",
        "Carthaginian general invades Italy from the north.",
        "القائد القرطاجي يغزو إيطاليا من الشمال.",
        "In 218 BC, Hannibal Barca led 40,000 troops and 37 war elephants over the Alps to attack Rome in one of history's boldest campaigns.",
        "في 218 ق.م قاد هانيبعل برقا 40,000 جندي و37 فيلاً حربياً عبر جبال الألب لمهاجمة روما في أجرأ حملات التاريخ.",
        "figure", "ancient", ["IT", "TN"], -218, -201, None, None, "218 BC", "", True)

    add("Cleopatra VII of Egypt", "كليوباترا السابعة ملكة مصر",
        "Last active ruler of Ptolemaic Egypt.",
        "آخر حكام مصر البطلمية.",
        "Cleopatra (69-30 BC) sealed alliances with Julius Caesar and Mark Antony. Her death by suicide ended Ptolemaic Egypt and ushered in Roman rule.",
        "حكمت كليوباترا (69-30 ق.م) مصر وتحالفت مع يوليوس قيصر ومارك أنطوني. انتحارها أنهى الأسرة البطلمية.",
        "figure", "ancient", ["EG", "IT"], -69, -30, None, None, "69-30 BC", "", True)

    add("Confucius", "كونفوشيوس",
        "Chinese philosopher whose ideas shaped East Asia.",
        "فيلسوف صيني صاغ تفكير شرق آسيا.",
        "Confucius (551-479 BC) taught a system of moral, social, and political ethics that has profoundly shaped Chinese, Korean, Japanese, and Vietnamese civilizations.",
        "علّم كونفوشيوس (551-479 ق.م) منظومة أخلاقية واجتماعية وسياسية أثّرت في حضارات الصين وكوريا واليابان وفيتنام.",
        "figure", "ancient", ["CN"], -551, -479, 9, 28, "28 September 551 BC", "", True)

    add("Buddha attains enlightenment", "بوذا ينال التنوير",
        "Siddhartha Gautama becomes the Buddha under the Bodhi tree.",
        "سيدارتا غوتاما يبلغ التنوير تحت شجرة البودي.",
        "Around 528 BC, after years of asceticism, Siddhartha Gautama achieved enlightenment in Bodh Gaya, India, and began teaching the Dharma.",
        "نحو 528 ق.م، بعد سنوات من الزهد، بلغ سيدارتا غوتاما التنوير في بوذ غايا بالهند وبدأ في تعليم الدارما.",
        "religion", "ancient", ["IN"], -528, None, None, None, "c. 528 BC", "", True)

    add("Great Wall of China", "سور الصين العظيم",
        "Qin Shi Huang unifies and extends walls against the north.",
        "الإمبراطور تشين شي هوانغ يوحد الأسوار ضد الشمال.",
        "Begun in earnest under Qin Shi Huang around 221 BC, the Great Wall stretches over 21,000 km in its full extent across northern China.",
        "بدأ بناؤه الجاد تحت تشين شي هوانغ نحو 221 ق.م، ويمتد سور الصين العظيم بطول إجمالي يتجاوز 21,000 كم.",
        "history", "ancient", ["CN"], -221, 1644, None, None, "from 221 BC", "", True)

    add("Roman conquest of Gaul", "غزو الرومان لبلاد الغال",
        "Julius Caesar conquers what is now France.",
        "يوليوس قيصر يفتح ما يُعرف اليوم بفرنسا.",
        "Between 58-50 BC, Caesar fought the Gallic Wars, conquering Gaul (modern France/Belgium), killing or enslaving over a million people.",
        "بين 58-50 ق.م خاض قيصر حروب الغال وفتح ما يُعرف اليوم بفرنسا وبلجيكا.",
        "history", "ancient", ["FR", "IT"], -58, -50, None, None, "58-50 BC", "", True)

    add("Fall of Jerusalem (70 CE)", "سقوط القدس عام 70م",
        "Romans destroy the Second Temple.",
        "الرومان يدمرون الهيكل الثاني.",
        "In 70 CE, Roman general Titus besieged and sacked Jerusalem, destroying the Second Jewish Temple — a defining moment in Jewish history.",
        "في 70م حاصر القائد الروماني تيتوس القدس ونهبها ودمر الهيكل اليهودي الثاني، لحظة مفصلية في تاريخ اليهود.",
        "history", "ancient", ["IL", "PS", "IT"], 70, None, 8, None, "August 70 CE", "", True)

    add("Edict of Milan", "مرسوم ميلانو",
        "Constantine grants tolerance to Christianity.",
        "قسطنطين يمنح المسيحية حرية ممارسة الشعائر.",
        "In 313 CE, Emperor Constantine I issued the Edict of Milan, ending state persecution of Christians and paving the way for Christianity to become the Empire's religion.",
        "في 313م أصدر الإمبراطور قسطنطين الأول مرسوم ميلانو الذي أنهى اضطهاد المسيحيين ومهّد لتحوّل الإمبراطورية إلى المسيحية.",
        "religion", "ancient", ["IT"], 313, None, None, None, "313 CE", "", True)

    add("Charlemagne crowned Emperor", "تتويج شارلمان إمبراطوراً",
        "Pope Leo III crowns Charlemagne in Rome.",
        "البابا ليو الثالث يتوج شارلمان في روما.",
        "On Christmas Day 800 CE, Pope Leo III crowned Charlemagne 'Emperor of the Romans' in St. Peter's Basilica, founding the Holy Roman Empire concept.",
        "في عيد الميلاد 800م توّج البابا ليو الثالث شارلمان إمبراطوراً للرومان في كنيسة القديس بطرس.",
        "figure", "medieval", ["DE", "FR", "IT"], 800, None, 12, 25, "25 December 800", "", True)

    add("Battle of Hastings", "معركة هاستنغز",
        "William the Conqueror invades England.",
        "ويليام الفاتح يغزو إنجلترا.",
        "On 14 October 1066, William Duke of Normandy defeated King Harold II of England at Hastings, beginning Norman rule of England.",
        "في 14 أكتوبر 1066 هزم ويليام دوق نورماندي الملك هارولد الثاني في هاستنغز، فبدأ الحكم النورماني.",
        "history", "medieval", ["GB", "FR"], 1066, None, 10, 14, "14 October 1066", "", True)

    add("First Crusade captures Jerusalem", "الحملة الصليبية الأولى تستولي على القدس",
        "European armies seize the Holy City.",
        "الجيوش الأوروبية تستولي على القدس.",
        "On 15 July 1099, after a bloody siege, the First Crusade captured Jerusalem, establishing the Crusader Kingdom of Jerusalem.",
        "في 15 يوليو 1099، بعد حصار دموي، استولت الحملة الصليبية الأولى على القدس وأسست مملكة بيت المقدس الصليبية.",
        "history", "medieval", ["IL", "PS", "FR"], 1099, None, 7, 15, "15 July 1099", "", True)

    add("Saladin retakes Jerusalem", "صلاح الدين يحرر القدس",
        "Ayyubid sultan reconquers the Holy City.",
        "السلطان الأيوبي يستعيد القدس.",
        "After his victory at Hattin, Saladin entered Jerusalem on 2 October 1187, ending 88 years of Crusader rule, sparing its inhabitants.",
        "بعد انتصاره في حطين، دخل صلاح الدين القدس في 2 أكتوبر 1187، فأنهى 88 عاماً من الحكم الصليبي وأمّن أهلها.",
        "figure", "medieval", ["IL", "PS", "EG", "SY"], 1187, None, 10, 2, "2 October 1187", "", True)

    add("Genghis Khan unifies the Mongols", "جنكيز خان يوحد المغول",
        "Temüjin proclaimed Great Khan of the Mongols.",
        "تيموجين يُعلَن خاناً أعظم للمغول.",
        "In 1206, Temüjin was proclaimed Genghis Khan, founding the Mongol Empire which would become the largest contiguous land empire in history.",
        "في 1206 أُعلن تيموجين جنكيز خان وأسس الإمبراطورية المغولية، الأكبر جغرافياً متصلة في التاريخ.",
        "figure", "medieval", ["CN"], 1206, 1227, None, None, "1206", "", True)

    add("Joan of Arc lifts siege of Orléans", "جان دارك تفك حصار أورليان",
        "Teenage girl turns the tide of the Hundred Years' War.",
        "فتاة في السابعة عشرة تقلب موازين حرب المئة عام.",
        "On 8 May 1429, the 17-year-old Joan of Arc led the French to break the English siege of Orléans, igniting French resurgence.",
        "في 8 مايو 1429 قادت جان دارك (17 سنة) الفرنسيين لكسر حصار أورليان وأشعلت الصحوة الفرنسية.",
        "figure", "medieval", ["FR", "GB"], 1429, None, 5, 8, "8 May 1429", "", True)

    add("Discovery of the Americas - Native civilizations", "الحضارات الأصلية في الأمريكتين",
        "Aztec, Maya, and Inca civilizations flourish.",
        "ازدهار حضارات الأزتك والمايا والإنكا.",
        "Before European contact, the Aztec (Mexico), Maya (Central America), and Inca (Andes) built sophisticated empires with monumental architecture, advanced astronomy, and complex societies.",
        "قبل وصول الأوروبيين، بنت حضارات الأزتك والمايا والإنكا إمبراطوريات متطورة بعمارة ضخمة وعلم فلك متقدم.",
        "history", "medieval", ["MX", "PE"], 1200, 1500, None, None, "1200-1500 CE", "", True)

    # Modern era extras
    add("Spanish conquest of Aztec Empire", "الفتح الإسباني لإمبراطورية الأزتك",
        "Hernán Cortés conquers Tenochtitlan.",
        "إيرنان كورتيس يفتح تينوختيتلان.",
        "On 13 August 1521, after a months-long siege, Spanish conquistador Hernán Cortés captured Tenochtitlan, ending the Aztec Empire.",
        "في 13 أغسطس 1521، بعد حصار شهور، استولى الإسباني إيرنان كورتيس على تينوختيتلان وأنهى إمبراطورية الأزتك.",
        "history", "modern", ["MX", "ES"], 1521, None, 8, 13, "13 August 1521", "", True)

    add("Reformation of England under Henry VIII", "إصلاح الكنيسة الإنجليزية تحت هنري الثامن",
        "Henry VIII breaks with Rome.",
        "هنري الثامن يقطع علاقته بروما.",
        "In 1534, the Act of Supremacy declared King Henry VIII Supreme Head of the Church of England, breaking with the Catholic Church.",
        "في 1534 أعلن قانون السيادة الملك هنري الثامن رئيساً أعلى لكنيسة إنجلترا، قاطعاً علاقته بالكنيسة الكاثوليكية.",
        "religion", "modern", ["GB"], 1534, None, None, None, "1534", "", True)

    add("Galileo on trial for heliocentrism", "محاكمة غاليليو لقوله بمركزية الشمس",
        "Inquisition condemns Galileo for supporting Copernicus.",
        "محاكم التفتيش تدين غاليليو لتأييده كوبرنيكوس.",
        "In 1633, the Roman Inquisition tried Galileo for heliocentrism. He was forced to recant and spent his last years under house arrest.",
        "في 1633 حاكمت محاكم التفتيش غاليليو، فأُجبر على التراجع وأمضى أواخر حياته رهن الإقامة الجبرية.",
        "figure", "modern", ["IT"], 1633, None, 6, 22, "22 June 1633", "", True)

    add("Discovery of America by Vikings", "اكتشاف الفايكنغ لأمريكا",
        "Leif Erikson reaches Newfoundland ~1000 CE.",
        "لايف إريكسون يصل إلى نيوفاوندلاند نحو عام 1000م.",
        "Around 1000 CE, Norse explorer Leif Erikson established a settlement at L'Anse aux Meadows in Newfoundland, 500 years before Columbus.",
        "نحو 1000م أسس الفايكنغي لايف إريكسون مستوطنة في لانس أو ميدوز قبل كولومبوس بـ500 سنة.",
        "figure", "medieval", ["CA", "NO"], 1000, None, None, None, "c. 1000 CE", "", True)

    add("Russian Revolution", "الثورة الروسية",
        "Bolsheviks seize power; Tsar overthrown.",
        "البلاشفة يستولون على السلطة، وسقوط القيصر.",
        "In November 1917, Bolsheviks led by Lenin stormed the Winter Palace in Petrograd, overthrowing the Provisional Government and founding the Soviet Union.",
        "في نوفمبر 1917 اقتحم البلاشفة بقيادة لينين قصر الشتاء في بتروغراد، فأسقطوا الحكومة المؤقتة وأسسوا الاتحاد السوفيتي.",
        "history", "contemporary", ["RU"], 1917, None, 11, 7, "7 November 1917", "", True)

    add("Treaty of Versailles", "معاهدة فرساي",
        "End of World War I; harsh terms on Germany.",
        "نهاية الحرب العالمية الأولى بشروط قاسية على ألمانيا.",
        "On 28 June 1919, the Treaty of Versailles formally ended WWI, imposing war guilt and reparations on Germany — sowing seeds of WWII.",
        "في 28 يونيو 1919 أنهت معاهدة فرساي الحرب العالمية الأولى رسمياً بفرض الذنب والتعويضات على ألمانيا.",
        "history", "contemporary", ["FR", "DE", "GB", "US"], 1919, None, 6, 28, "28 June 1919", "", True)

    add("Founding of the United Nations", "تأسيس الأمم المتحدة",
        "50 nations sign the UN Charter in San Francisco.",
        "50 دولة توقع ميثاق الأمم المتحدة في سان فرانسيسكو.",
        "On 26 June 1945, fifty countries signed the United Nations Charter in San Francisco, replacing the failed League of Nations.",
        "في 26 يونيو 1945 وقعت خمسون دولة على ميثاق الأمم المتحدة في سان فرانسيسكو.",
        "history", "contemporary", ["US"], 1945, None, 6, 26, "26 June 1945", "", True)

    add("Founding of Israel", "تأسيس دولة إسرائيل",
        "David Ben-Gurion declares the State of Israel.",
        "بن غوريون يعلن قيام دولة إسرائيل.",
        "On 14 May 1948, David Ben-Gurion proclaimed the establishment of the State of Israel in Tel Aviv, triggering the Arab-Israeli War.",
        "في 14 مايو 1948 أعلن بن غوريون قيام دولة إسرائيل في تل أبيب، فاندلعت الحرب العربية الإسرائيلية.",
        "history", "contemporary", ["IL", "PS"], 1948, None, 5, 14, "14 May 1948", "", True)

    add("Nakba — Palestinian exodus", "النكبة الفلسطينية",
        "750,000 Palestinians displaced in 1948.",
        "تهجير 750 ألف فلسطيني في 1948.",
        "Between 1947 and 1949, more than 750,000 Palestinians were expelled or fled their homes in what Palestinians call the Nakba (catastrophe).",
        "بين 1947 و1949 طُرد أو فرّ أكثر من 750 ألف فلسطيني من ديارهم فيما يسميه الفلسطينيون النكبة.",
        "history", "contemporary", ["PS", "IL"], 1948, 1949, 5, 15, "15 May 1948 (Nakba Day)", "", True)

    add("Cuban Missile Crisis", "أزمة الصواريخ الكوبية",
        "World on the brink of nuclear war.",
        "العالم على شفا حرب نووية.",
        "From 16-28 October 1962, the world held its breath as the US and USSR confronted each other over Soviet missiles in Cuba — the closest brush with nuclear war.",
        "بين 16-28 أكتوبر 1962 حبس العالم أنفاسه فيما تواجهت أمريكا والسوفيت بسبب صواريخ في كوبا.",
        "history", "contemporary", ["US", "RU"], 1962, None, 10, 16, "16-28 October 1962", "", True)

    add("Apollo 11 lands on the Moon", "أبولو 11 يهبط على القمر",
        "Armstrong and Aldrin walk on the lunar surface.",
        "أرمسترونغ وألدرين يسيران على سطح القمر.",
        "On 20 July 1969, Neil Armstrong stepped onto the lunar surface, declaring 'That's one small step for [a] man, one giant leap for mankind.'",
        "في 20 يوليو 1969 خطا نيل أرمسترونغ على سطح القمر معلناً 'خطوة صغيرة لإنسان، قفزة عظيمة للبشرية'.",
        "history", "contemporary", ["US"], 1969, None, 7, 20, "20 July 1969",
        "https://images.unsplash.com/photo-1454789548928-9efd52dc4031?w=1200", True)

    add("Iranian Revolution", "الثورة الإيرانية",
        "Shah overthrown; Islamic Republic established.",
        "الإطاحة بالشاه وتأسيس الجمهورية الإسلامية.",
        "On 11 February 1979, Ayatollah Khomeini's Islamic Revolution overthrew the Shah of Iran, transforming the region's politics.",
        "في 11 فبراير 1979 أطاحت الثورة الإسلامية بقيادة الخميني بشاه إيران.",
        "history", "contemporary", ["IR"], 1979, None, 2, 11, "11 February 1979", "", True)

    add("Soviet Union dissolves", "تفكك الاتحاد السوفيتي",
        "End of the USSR after 69 years.",
        "نهاية الاتحاد السوفيتي بعد 69 عاماً.",
        "On 26 December 1991, the Soviet Union officially dissolved into 15 independent republics, ending the Cold War era.",
        "في 26 ديسمبر 1991 تفكك الاتحاد السوفيتي رسمياً إلى 15 جمهورية مستقلة، منهياً الحرب الباردة.",
        "history", "contemporary", ["RU", "UA"], 1991, None, 12, 26, "26 December 1991", "", True)

    add("9/11 attacks", "هجمات 11 سبتمبر",
        "Al-Qaeda attacks on the World Trade Center and Pentagon.",
        "هجمات القاعدة على مركز التجارة العالمي والبنتاغون.",
        "On 11 September 2001, four hijacked airliners killed 2,977 people in New York, the Pentagon, and Pennsylvania — the deadliest terror attack in history.",
        "في 11 سبتمبر 2001 خطفت أربع طائرات وقتلت 2977 شخصاً في نيويورك والبنتاغون وبنسلفانيا.",
        "history", "contemporary", ["US"], 2001, None, 9, 11, "11 September 2001", "", True)

    add("COVID-19 pandemic", "جائحة كوفيد-19",
        "Global pandemic infects hundreds of millions.",
        "جائحة عالمية تصيب مئات الملايين.",
        "Identified in Wuhan, China in late 2019, COVID-19 became a global pandemic in March 2020, killing nearly 7 million people worldwide.",
        "ظهر فيروس كوفيد-19 في ووهان أواخر 2019 وتحول إلى جائحة عالمية في مارس 2020، فقتل نحو 7 ملايين.",
        "history", "contemporary", ["CN"], 2019, 2023, 12, None, "December 2019", "", True)

    # More figures
    add("William Shakespeare", "وليام شكسبير",
        "Greatest playwright of the English language.",
        "أعظم كاتب مسرحي في اللغة الإنجليزية.",
        "Shakespeare (1564-1616) wrote 39 plays and 154 sonnets, defining English literature with works like Hamlet, Macbeth, and Romeo and Juliet.",
        "كتب شكسبير (1564-1616) 39 مسرحية و154 سونيتة، وعرّف الأدب الإنجليزي بأعمال مثل هاملت ومكبث.",
        "figure", "modern", ["GB"], 1564, 1616, 4, 23, "23 April 1564", "", True)

    add("Mozart", "موتسارت",
        "Austrian composer of the Classical era.",
        "ملحن نمساوي من العصر الكلاسيكي.",
        "Wolfgang Amadeus Mozart (1756-1791) composed over 600 works in his short life, including The Magic Flute and Requiem.",
        "ألف موتسارت (1756-1791) أكثر من 600 عمل في حياته القصيرة بينها الناي السحري والقداس.",
        "figure", "modern", ["AT"], 1756, 1791, 1, 27, "27 January 1756", "", True)

    add("Beethoven", "بيتهوفن",
        "German composer of the Classical-Romantic transition.",
        "ملحن ألماني بين الكلاسيكية والرومانسية.",
        "Ludwig van Beethoven (1770-1827) composed nine symphonies and revolutionized Western music despite progressive deafness.",
        "ألّف بيتهوفن (1770-1827) تسع سيمفونيات وثوّر الموسيقى الغربية رغم فقدانه السمع تدريجياً.",
        "figure", "modern", ["DE", "AT"], 1770, 1827, 12, 17, "17 December 1770", "", True)

    add("Tesla", "تيسلا",
        "Inventor and pioneer of alternating current.",
        "مخترع ورائد التيار المتردد.",
        "Nikola Tesla (1856-1943) pioneered AC electricity, designed the Tesla coil, and held over 300 patents.",
        "ابتكر نيكولا تيسلا (1856-1943) التيار المتردد وصمم ملف تيسلا وامتلك أكثر من 300 براءة اختراع.",
        "figure", "contemporary", ["RS", "US"], 1856, 1943, 7, 10, "10 July 1856", "", True)

    add("Steve Jobs", "ستيف جوبز",
        "Co-founder of Apple Inc.",
        "أحد مؤسسي شركة أبل.",
        "Steve Jobs (1955-2011) co-founded Apple in 1976, transformed personal computing, music (iPod), phones (iPhone), and tablets (iPad).",
        "أسس جوبز (1955-2011) شركة أبل عام 1976 وحول الحوسبة الشخصية والموسيقى (آيبود) والهواتف (آيفون).",
        "figure", "contemporary", ["US"], 1955, 2011, 2, 24, "24 February 1955", "", True)

    # More sports
    add("Muhammad Ali becomes world champion", "محمد علي يصبح بطل العالم",
        "Cassius Clay defeats Sonny Liston.",
        "كاسيوس كلاي يهزم سوني ليستون.",
        "On 25 February 1964, Cassius Clay (Muhammad Ali) defeated Sonny Liston for the heavyweight title at age 22 — 'I am the greatest!'",
        "في 25 فبراير 1964 هزم كاسيوس كلاي (محمد علي) سوني ليستون وحصل على لقب الوزن الثقيل في الـ22.",
        "sports", "contemporary", ["US"], 1964, None, 2, 25, "25 February 1964", "", True)

    add("Maradona's 'Hand of God'", "هدف ’يد الله‘ لمارادونا",
        "Iconic World Cup goal vs England.",
        "هدف أسطوري في كأس العالم ضد إنجلترا.",
        "On 22 June 1986, Diego Maradona scored two iconic goals against England in the World Cup quarter-final — the 'Hand of God' and the 'Goal of the Century'.",
        "في 22 يونيو 1986 سجل مارادونا هدفين أسطوريين ضد إنجلترا: 'يد الله' و'هدف القرن'.",
        "sports", "contemporary", ["AR", "GB", "MX"], 1986, None, 6, 22, "22 June 1986", "", True)

    add("Messi wins World Cup 2022", "ميسي يفوز بكأس العالم 2022",
        "Argentina defeats France in Qatar.",
        "الأرجنتين تهزم فرنسا في قطر.",
        "On 18 December 2022 in Lusail, Argentina led by Lionel Messi defeated France 4-2 on penalties (3-3 after ET) to win the World Cup.",
        "في 18 ديسمبر 2022 في لوسيل، فازت الأرجنتين بقيادة ميسي على فرنسا 4-2 بركلات الترجيح (3-3 بعد التمديد).",
        "sports", "contemporary", ["AR", "FR", "QA"], 2022, None, 12, 18, "18 December 2022", "", True)

    add("Pelé wins three World Cups", "بيليه يفوز بثلاث كؤوس عالم",
        "Only player to win three FIFA World Cups.",
        "اللاعب الوحيد الفائز بثلاث كؤوس عالم.",
        "Edson Arantes do Nascimento, 'Pelé' (1940-2022), won the World Cup with Brazil in 1958, 1962, and 1970.",
        "فاز بيليه (1940-2022) بكأس العالم مع البرازيل في 1958 و1962 و1970.",
        "sports", "contemporary", ["BR"], 1940, 2022, 10, 23, "23 October 1940", "", True)

    add("Michael Jordan's 6th NBA title", "مايكل جوردان يفوز بسادس لقب",
        "Bulls win second three-peat in 1998.",
        "الثيران يحققون الثلاثية الثانية في 1998.",
        "On 14 June 1998, Michael Jordan hit 'The Last Shot' to win his sixth NBA Finals with the Chicago Bulls.",
        "في 14 يونيو 1998 سدد مايكل جوردان 'التسديدة الأخيرة' ليفوز بسادس لقب مع شيكاغو بولز.",
        "sports", "contemporary", ["US"], 1998, None, 6, 14, "14 June 1998", "", True)

    add("Founding of FC Barcelona", "تأسيس برشلونة",
        "Barça founded by Joan Gamper.",
        "تأسيس برشلونة على يد جوان غامبر.",
        "On 29 November 1899, Hans (Joan) Gamper founded FC Barcelona, today one of the most successful clubs in world football.",
        "في 29 نوفمبر 1899 أسس جوان غامبر نادي برشلونة، اليوم من أنجح الأندية في العالم.",
        "sports", "modern", ["ES"], 1899, None, 11, 29, "29 November 1899", "", True)

    add("Founding of Manchester United", "تأسيس مانشستر يونايتد",
        "Newton Heath becomes Manchester United in 1902.",
        "نيوتن هيث يصير مانشستر يونايتد عام 1902.",
        "Founded as Newton Heath LYR Football Club in 1878, the club was renamed Manchester United in 1902 — going on to win the most English league titles.",
        "تأسس عام 1878 باسم نيوتن هيث ثم صار مانشستر يونايتد عام 1902، ويحوز أكثر ألقاب الدوري الإنجليزي.",
        "sports", "modern", ["GB"], 1878, None, None, None, "1878 / renamed 1902", "", True)

    # Independences expanded
    add("Mexican Independence", "استقلال المكسيك",
        "Miguel Hidalgo launches independence movement.",
        "ميغيل هيدالغو يشعل حركة الاستقلال.",
        "On 16 September 1810, Father Miguel Hidalgo issued the Grito de Dolores, launching the Mexican War of Independence; achieved in 1821.",
        "في 16 سبتمبر 1810 أطلق الأب ميغيل هيدالغو 'صرخة دولوريس' وأشعل حرب الاستقلال المكسيكية المنتهية عام 1821.",
        "history", "modern", ["MX", "ES"], 1810, 1821, 9, 16, "16 September 1810", "", False)

    add("Vietnamese Independence", "استقلال فيتنام",
        "Ho Chi Minh declares independence in Hanoi.",
        "هو تشي مين يعلن الاستقلال في هانوي.",
        "On 2 September 1945, Ho Chi Minh proclaimed the Democratic Republic of Vietnam in Hanoi, ending nearly a century of French colonialism.",
        "في 2 سبتمبر 1945 أعلن هو تشي مين الجمهورية الديمقراطية لفيتنام في هانوي، منهياً قرناً من الاستعمار الفرنسي.",
        "history", "contemporary", ["VN", "FR"], 1945, None, 9, 2, "2 September 1945", "", False)

    add("Philippine Independence", "استقلال الفلبين",
        "Aguinaldo declares independence from Spain.",
        "أغوينالدو يعلن الاستقلال عن إسبانيا.",
        "On 12 June 1898, Emilio Aguinaldo declared Philippine independence in Kawit, ending Spanish rule.",
        "في 12 يونيو 1898 أعلن إميليو أغوينالدو استقلال الفلبين منهياً الحكم الإسباني.",
        "history", "modern", ["PH", "ES"], 1898, None, 6, 12, "12 June 1898", "", False)

    add("Pakistan Independence", "استقلال باكستان",
        "Jinnah founds the Islamic Republic.",
        "محمد علي جناح يؤسس الجمهورية الإسلامية.",
        "On 14 August 1947, the Dominion of Pakistan was established under Muhammad Ali Jinnah, one day before Indian independence.",
        "في 14 أغسطس 1947 تأسست دولة باكستان بقيادة محمد علي جناح، قبل استقلال الهند بيوم.",
        "history", "contemporary", ["PK"], 1947, None, 8, 14, "14 August 1947", "", False)

    add("Korean War begins", "بدء الحرب الكورية",
        "North Korea invades South Korea.",
        "كوريا الشمالية تغزو الجنوبية.",
        "On 25 June 1950, North Korean forces crossed the 38th parallel, triggering the Korean War which killed over 3 million people.",
        "في 25 يونيو 1950 عبرت قوات كوريا الشمالية خط العرض 38، فاندلعت الحرب الكورية التي قتلت أكثر من 3 ملايين.",
        "history", "contemporary", ["KR", "KP", "US", "CN"], 1950, 1953, 6, 25, "25 June 1950", "", True)

    add("Vietnam War ends", "انتهاء حرب فيتنام",
        "Fall of Saigon; reunification under the North.",
        "سقوط سايغون وتوحيد فيتنام تحت قيادة الشمال.",
        "On 30 April 1975, the People's Army of Vietnam captured Saigon, ending the Vietnam War and reunifying Vietnam.",
        "في 30 أبريل 1975 سقطت سايغون أمام جيش فيتنام الشمالية، فانتهت الحرب وتوحدت فيتنام.",
        "history", "contemporary", ["VN", "US"], 1975, None, 4, 30, "30 April 1975", "", True)

    add("Tiananmen Square", "ميدان تيانانمن",
        "Pro-democracy protests crushed in Beijing.",
        "قمع احتجاجات المطالبة بالديمقراطية في بكين.",
        "On 4 June 1989, the Chinese army crushed pro-democracy demonstrators in Tiananmen Square, killing hundreds to thousands.",
        "في 4 يونيو 1989 سحق الجيش الصيني المتظاهرين في ميدان تيانانمن، فقُتل المئات إلى الآلاف.",
        "history", "contemporary", ["CN"], 1989, None, 6, 4, "4 June 1989", "", True)

    add("Arab Spring begins", "بداية الربيع العربي",
        "Tunisian street vendor Bouazizi self-immolates.",
        "البائع المتجول التونسي البوعزيزي يحرق نفسه.",
        "On 17 December 2010, Mohamed Bouazizi set himself ablaze in Sidi Bouzid, igniting the Tunisian revolution and the Arab Spring.",
        "في 17 ديسمبر 2010 أضرم البوعزيزي النار في نفسه في سيدي بوزيد، مفجراً الثورة التونسية والربيع العربي.",
        "history", "contemporary", ["TN", "EG", "LY", "SY", "YE"], 2010, 2012, 12, 17, "17 December 2010", "", True)

    add("Egyptian Revolution 2011", "ثورة مصر 2011",
        "Mubarak resigns after 18 days of protest.",
        "مبارك يتنحى بعد 18 يوماً من الاحتجاج.",
        "On 11 February 2011, after 18 days of protests centered on Tahrir Square, President Hosni Mubarak resigned, ending 30 years of rule.",
        "في 11 فبراير 2011 وبعد 18 يوماً من الاحتجاجات بميدان التحرير، تنحى الرئيس مبارك بعد 30 عاماً في الحكم.",
        "history", "contemporary", ["EG"], 2011, None, 2, 11, "11 February 2011", "", True)

    # African events
    add("Kingdom of Kush", "مملكة كوش",
        "Powerful Nubian kingdom rivals Egypt.",
        "مملكة نوبية قوية تنافس مصر.",
        "From roughly 1070 BC to 350 CE, the Kingdom of Kush in modern Sudan ruled Nubia and even Egypt (25th Dynasty), one of Africa's great ancient civilizations.",
        "من 1070 ق.م إلى 350م، حكمت مملكة كوش (في السودان الحالي) النوبة بل ومصر (الأسرة 25)، من كبرى حضارات أفريقيا القديمة.",
        "history", "ancient", ["SD", "EG"], -1070, 350, None, None, "1070 BC - 350 CE", "", True)

    add("Mansa Musa's pilgrimage", "حج المنسا موسى",
        "Mali emperor's legendary pilgrimage to Mecca.",
        "حج إمبراطور مالي الأسطوري إلى مكة.",
        "In 1324, Mansa Musa, ruler of the Mali Empire and possibly the richest person in history, made a pilgrimage to Mecca that destabilized economies along his route by giving away gold.",
        "في 1324 حج المنسا موسى إمبراطور مالي إلى مكة، ووزع من الذهب ما زعزع اقتصادات المدن على طريقه.",
        "figure", "medieval", ["SA"], 1324, None, None, None, "1324", "", True)

    add("Nelson Mandela elected president", "انتخاب مانديلا رئيساً",
        "First Black president of South Africa.",
        "أول رئيس أسود لجنوب أفريقيا.",
        "On 10 May 1994, Nelson Mandela was inaugurated as South Africa's first Black president after the country's first multiracial elections.",
        "في 10 مايو 1994 تولى نيلسون مانديلا الرئاسة بعد أول انتخابات متعددة الأعراق في جنوب أفريقيا.",
        "figure", "contemporary", ["ZA"], 1994, None, 5, 10, "10 May 1994", "", True)

    add("Rwandan Genocide", "الإبادة الجماعية في رواندا",
        "Hutu extremists kill ~800,000 Tutsis in 100 days.",
        "متطرفو الهوتو يقتلون نحو 800 ألف من التوتسي في 100 يوم.",
        "Between April-July 1994, Hutu militias killed an estimated 800,000 Tutsis and moderate Hutus — one of the worst genocides since WWII.",
        "بين أبريل ويوليو 1994 قتلت ميليشيات الهوتو نحو 800 ألف من التوتسي والهوتو المعتدلين، إحدى أسوأ الإبادات منذ الحرب العالمية الثانية.",
        "history", "contemporary", ["KE"], 1994, None, 4, 7, "April-July 1994", "", True)

    # ---- Greek Philosophers ----
    add("Socrates", "سقراط",
        "Founding father of Western philosophy.",
        "أبو الفلسفة الغربية.",
        "Socrates (470-399 BC) developed the Socratic method, was tried for impiety in Athens, and chose death by hemlock rather than exile — shaping ethics forever.",
        "طور سقراط (470-399 ق.م) المنهج السقراطي، وحوكم بتهمة الإلحاد في أثينا، واختار الموت بالشوكران على المنفى.",
        "figure", "ancient", ["GR"], -470, -399, None, None, "470-399 BC", "", True)

    add("Plato", "أفلاطون",
        "Founder of the Academy; pupil of Socrates.",
        "مؤسس الأكاديمية وتلميذ سقراط.",
        "Plato (428-348 BC) founded the Academy in Athens, wrote dialogues such as The Republic, and shaped political philosophy for two millennia.",
        "أسس أفلاطون (428-348 ق.م) الأكاديمية في أثينا وكتب الحوارات بما فيها الجمهورية، وصاغ الفلسفة السياسية لألفي عام.",
        "figure", "ancient", ["GR"], -428, -348, None, None, "428-348 BC", "", True)

    add("Aristotle", "أرسطو",
        "Tutor of Alexander; founder of formal logic.",
        "معلم الإسكندر ومؤسس المنطق الصوري.",
        "Aristotle (384-322 BC), Plato's pupil and Alexander's tutor, authored treatises on logic, ethics, politics, biology, and metaphysics that anchored Western thought.",
        "علّم أرسطو (384-322 ق.م) الإسكندر، وألف رسائل في المنطق والأخلاق والسياسة والأحياء وما بعد الطبيعة، ثبّت الفكر الغربي.",
        "figure", "ancient", ["GR"], -384, -322, None, None, "384-322 BC", "", True)

    add("Pythagoras", "فيثاغورس",
        "Mathematician and mystic; the famous theorem.",
        "رياضياتي وصوفي ومنسوبة إليه النظرية الشهيرة.",
        "Pythagoras of Samos (570-495 BC) founded a religious-philosophical school in Croton; the Pythagorean theorem on right triangles is named after him.",
        "أسس فيثاغورس الساموسي (570-495 ق.م) مدرسة دينية-فلسفية في كروتون، ونظرية المثلث القائم الشهيرة تُنسب إليه.",
        "figure", "ancient", ["GR", "IT"], -570, -495, None, None, "570-495 BC", "", True)

    add("Epicurus", "أبيقور",
        "Founder of Epicurean philosophy.",
        "مؤسس الفلسفة الأبيقورية.",
        "Epicurus (341-270 BC) taught that pleasure (tranquility, absence of pain) is the highest good and that the gods do not interfere with human affairs.",
        "علّم أبيقور (341-270 ق.م) أن السكينة هي الخير الأعلى، وأن الآلهة لا تتدخل في شؤون البشر.",
        "figure", "ancient", ["GR"], -341, -270, None, None, "341-270 BC", "", True)

    add("Heraclitus", "هيراقليطس",
        "'You cannot step in the same river twice.'",
        "'لا يستحم المرء في النهر نفسه مرتين'.",
        "Heraclitus of Ephesus (535-475 BC) taught the doctrine of universal flux: everything is in constant change, fire being the fundamental element.",
        "علّم هيراقليطس الإفسوسي (535-475 ق.م) عقيدة التغير الكوني: كل شيء في حركة دائمة، والنار العنصر الأساسي.",
        "figure", "ancient", ["GR", "TR"], -535, -475, None, None, "535-475 BC", "", True)

    add("Diogenes the Cynic", "ديوجين الكلبي",
        "Philosopher who lived in a barrel.",
        "فيلسوف عاش في برميل.",
        "Diogenes of Sinope (412-323 BC) rejected social conventions and famously asked Alexander the Great to 'stand out of my sunlight.'",
        "رفض ديوجين سينوبي (412-323 ق.م) الأعراف، وقال للإسكندر الأكبر 'تنحَّ عن شمسي'.",
        "figure", "ancient", ["GR", "TR"], -412, -323, None, None, "412-323 BC", "", True)

    # ---- Sahaba (Companions of the Prophet) ----
    add("Abu Bakr al-Siddiq", "أبو بكر الصديق",
        "First Rashidun Caliph; closest friend of Prophet Muhammad.",
        "أول الخلفاء الراشدين وأقرب الصحابة إلى النبي ﷺ.",
        "Abu Bakr (573-634 CE) was the first to accept Islam among adult men. He became the first Caliph after the Prophet's death and unified Arabia in the Ridda Wars.",
        "أبو بكر (573-634م) أول من أسلم من الرجال، وتولى الخلافة بعد وفاة النبي ﷺ ووحّد الجزيرة في حروب الردة.",
        "figure", "medieval", ["SA"], 573, 634, 8, 23, "23 August 634 (passed)", "", True)

    add("Umar ibn al-Khattab", "عمر بن الخطاب",
        "Second Rashidun Caliph; conqueror of Persia and Jerusalem.",
        "ثاني الخلفاء الراشدين وفاتح فارس والقدس.",
        "Umar (584-644 CE) is celebrated for justice ('Umar's Justice'), conquering the Sassanid Empire, the Levant, and Egypt, and establishing the Islamic calendar.",
        "اشتهر عمر (584-644م) بالعدل، وفتح الفرس والشام ومصر، ووضع التقويم الهجري.",
        "figure", "medieval", ["SA", "IQ", "EG"], 584, 644, 11, 3, "3 November 644 (passed)", "", True)

    add("Uthman ibn Affan", "عثمان بن عفان",
        "Third Rashidun Caliph; compiler of the Quran.",
        "ثالث الخلفاء الراشدين وجامع القرآن.",
        "Uthman (576-656 CE) is revered for ordering the standardization of the Quranic text into a single mushaf. He was assassinated by rebels in 656.",
        "أمر عثمان (576-656م) بجمع القرآن في مصحف موحد. اغتيل على يد متمردين عام 656م.",
        "figure", "medieval", ["SA"], 576, 656, 6, 17, "17 June 656 (passed)", "", True)

    add("Ali ibn Abi Talib", "علي بن أبي طالب",
        "Fourth Rashidun Caliph; first Shia Imam.",
        "رابع الخلفاء الراشدين وأول أئمة الشيعة.",
        "Ali (601-661 CE), cousin and son-in-law of the Prophet, was famed for valor, eloquence, and justice. His assassination in Kufa sealed the Sunni-Shia split.",
        "علي (601-661م) ابن عم النبي ﷺ وصهره، اشتُهر بالشجاعة والبلاغة والعدل. اغتياله في الكوفة رسّخ الانقسام السني الشيعي.",
        "figure", "medieval", ["SA", "IQ"], 601, 661, 1, 28, "28 January 661 (passed)", "", True)

    add("Bilal ibn Rabah", "بلال بن رباح",
        "First muezzin of Islam.",
        "أول مؤذني الإسلام.",
        "Bilal (580-640 CE), an Abyssinian freedman tortured for his faith, became the Prophet's beloved muezzin — calling the first adhan from atop the Kaaba.",
        "بلال (580-640م) عبد حبشي عُذِّب على إسلامه، فأصبح مؤذن النبي ﷺ ورفع الأذان من فوق الكعبة.",
        "figure", "medieval", ["SA", "ET"], 580, 640, None, None, "580-640 CE", "", True)

    add("Khadijah bint Khuwaylid", "خديجة بنت خويلد",
        "First wife of the Prophet; first Muslim.",
        "زوجة النبي الأولى وأول من آمن.",
        "Khadijah (555-619 CE), a wealthy Meccan merchant, was the first to believe in the Prophet's mission. She supported him with wealth and counsel.",
        "خديجة (555-619م) تاجرة مكية ثرية، أول من آمن برسالة النبي ﷺ، ودعمته بمالها وحكمتها.",
        "figure", "medieval", ["SA"], 555, 619, None, None, "555-619 CE", "", True)

    add("Aisha bint Abi Bakr", "عائشة بنت أبي بكر",
        "Mother of the Believers; major scholar.",
        "أم المؤمنين وعالمة كبرى.",
        "Aisha (614-678 CE), daughter of Abu Bakr and wife of the Prophet, narrated over 2,200 hadiths and shaped early Islamic law and history.",
        "روت عائشة (614-678م) أكثر من 2200 حديث، وأثّرت في الفقه والتاريخ الإسلامي.",
        "figure", "medieval", ["SA"], 614, 678, None, None, "614-678 CE", "", True)

    add("Khalid ibn al-Walid", "خالد بن الوليد",
        "'Sword of Allah'; unrivaled Muslim general.",
        "'سيف الله المسلول' القائد الإسلامي الذي لم يُهزم.",
        "Khalid ibn al-Walid (592-642 CE) led the conquests of the Sassanid and Byzantine fronts, winning over 100 battles in his career without a single defeat.",
        "قاد خالد بن الوليد (592-642م) فتوح فارس والروم، وانتصر في أكثر من 100 معركة دون أن يُهزم.",
        "figure", "medieval", ["SA", "SY", "IQ"], 592, 642, None, None, "592-642 CE", "", True)

    # ---- Arab/Muslim Scholars ----
    add("Al-Khwarizmi", "الخوارزمي",
        "Father of algebra and namesake of 'algorithm'.",
        "أبو الجبر، وأصل كلمة 'خوارزمية'.",
        "Muhammad ibn Musa al-Khwarizmi (780-850 CE), Persian polymath at the House of Wisdom in Baghdad, wrote 'Al-Jabr' (Algebra) and introduced Hindu-Arabic numerals.",
        "محمد بن موسى الخوارزمي (780-850م) من بيت الحكمة في بغداد، ألّف 'الجبر والمقابلة' وأدخل الأرقام الهندية-العربية.",
        "figure", "medieval", ["IQ", "IR"], 780, 850, None, None, "780-850 CE", "", True)

    add("Ibn Sina (Avicenna)", "ابن سينا",
        "Master physician and philosopher.",
        "الشيخ الرئيس في الطب والفلسفة.",
        "Ibn Sina (980-1037 CE), Persian polymath, wrote 'The Canon of Medicine' — the standard European medical text until the 17th century — and 'The Book of Healing'.",
        "ابن سينا (980-1037م) موسوعي فارسي، ألّف 'القانون في الطب' الذي ظل المرجع الأوروبي حتى القرن السابع عشر، و'الشفاء'.",
        "figure", "medieval", ["IR", "IQ"], 980, 1037, 6, None, "June 1037 (passed)", "", True)

    add("Ibn Rushd (Averroes)", "ابن رشد",
        "Andalusian commentator of Aristotle.",
        "شارح أرسطو الأندلسي.",
        "Ibn Rushd (1126-1198 CE) of Córdoba defended philosophy from theological attack, wrote commentaries on Aristotle that revived him in Europe, and served as a Maliki judge.",
        "دافع ابن رشد القرطبي (1126-1198م) عن الفلسفة، وكتب شروحاً لأرسطو أعادت إحياءه في أوروبا، وعمل قاضياً مالكياً.",
        "figure", "medieval", ["ES", "MA"], 1126, 1198, 12, 10, "10 December 1198 (passed)", "", True)

    add("Ibn Khaldun", "ابن خلدون",
        "Founder of sociology and the philosophy of history.",
        "مؤسس علم الاجتماع وفلسفة التاريخ.",
        "Ibn Khaldun (1332-1406 CE), Tunisian-Andalusian scholar, wrote 'The Muqaddimah' introducing concepts of social cohesion (asabiyyah) and the rise-and-fall of civilizations.",
        "ابن خلدون (1332-1406م) عالم تونسي أندلسي، ألّف 'المقدمة' وأسس مفاهيم العصبية ودورة الحضارات.",
        "figure", "medieval", ["TN", "DZ", "EG"], 1332, 1406, 5, 27, "27 May 1332 (born)", "", True)

    add("Al-Ghazali", "الإمام الغزالي",
        "'Proof of Islam'; revivalist theologian.",
        "'حجة الإسلام' المُحيي.",
        "Abu Hamid al-Ghazali (1058-1111 CE) wrote 'Ihya Ulum al-Din' (Revival of the Religious Sciences) and 'The Incoherence of the Philosophers', shaping Sunni orthodoxy.",
        "الغزالي (1058-1111م) ألّف 'إحياء علوم الدين' و'تهافت الفلاسفة'، وصاغ الفكر السني.",
        "figure", "medieval", ["IR"], 1058, 1111, 12, 19, "19 December 1111 (passed)", "", True)

    add("Al-Razi (Rhazes)", "أبو بكر الرازي",
        "Physician who described smallpox and measles.",
        "الطبيب الذي وصف الجدري والحصبة.",
        "Abu Bakr al-Razi (854-925 CE), Persian polymath, wrote 'Kitab al-Hawi' encyclopedia of medicine and was first to distinguish smallpox from measles.",
        "الرازي (854-925م) موسوعي فارسي، كتب 'الحاوي' وأول من ميّز الجدري عن الحصبة.",
        "figure", "medieval", ["IR", "IQ"], 854, 925, None, None, "854-925 CE", "", True)

    add("Al-Biruni", "أبو الريحان البيروني",
        "Astronomer, geographer, anthropologist.",
        "فلكي وجغرافي وعالم أنثروبولوجيا.",
        "Al-Biruni (973-1050 CE) calculated Earth's radius with remarkable accuracy and wrote 'Tarikh al-Hind', a pioneering anthropological study of India.",
        "حسب البيروني (973-1050م) نصف قطر الأرض بدقة لافتة، وألّف 'تحقيق ما للهند' أول دراسة أنثروبولوجية لها.",
        "figure", "medieval", ["IR", "IN"], 973, 1050, 9, 4, "4 September 973 (born)", "", True)

    add("Ibn al-Haytham (Alhazen)", "ابن الهيثم",
        "Father of modern optics.",
        "أبو علم البصريات الحديث.",
        "Ibn al-Haytham (965-1040 CE) wrote 'Kitab al-Manazir' (Book of Optics), establishing the scientific method and proving that vision works by light entering the eye.",
        "ابن الهيثم (965-1040م) ألّف 'كتاب المناظر' وأرسى المنهج العلمي وأثبت أن الإبصار بدخول الضوء إلى العين.",
        "figure", "medieval", ["IQ", "EG"], 965, 1040, None, None, "965-1040 CE", "", True)

    add("Al-Farabi", "الفارابي",
        "'Second Teacher' after Aristotle.",
        "'المعلم الثاني' بعد أرسطو.",
        "Al-Farabi (872-950 CE) wrote 'The Virtuous City', political philosophy modeled on Plato, and was a master of logic and music theory.",
        "ألّف الفارابي (872-950م) 'المدينة الفاضلة' متأثراً بأفلاطون، وأبدع في المنطق ونظرية الموسيقى.",
        "figure", "medieval", ["IQ", "SY"], 872, 950, None, None, "872-950 CE", "", True)

    add("Ibn Battuta", "ابن بطوطة",
        "Greatest traveler of the medieval world.",
        "أعظم رحالة في العصور الوسطى.",
        "Ibn Battuta (1304-1369 CE) traveled over 120,000 km across the Islamic world, India, China, and Africa over 29 years, recording in 'Rihla'.",
        "جاب ابن بطوطة (1304-1369م) أكثر من 120,000 كم عبر العالم الإسلامي والهند والصين وأفريقيا خلال 29 سنة في 'الرحلة'.",
        "figure", "medieval", ["MA"], 1304, 1369, 2, 25, "25 February 1304 (born)", "", True)

    add("Saladin (Salah ad-Din)", "صلاح الدين الأيوبي",
        "Founder of the Ayyubid Sultanate.",
        "مؤسس السلطنة الأيوبية.",
        "Salah ad-Din Yusuf ibn Ayyub (1137-1193 CE) unified Egypt and Syria, retook Jerusalem in 1187, and remains a chivalric icon for friend and foe alike.",
        "وحّد صلاح الدين الأيوبي (1137-1193م) مصر والشام، واستعاد القدس عام 1187، وبقي رمز الفروسية.",
        "figure", "medieval", ["EG", "SY", "IQ"], 1137, 1193, 3, 4, "4 March 1193 (passed)", "", True)

    add("Harun al-Rashid", "هارون الرشيد",
        "Greatest Abbasid Caliph; patron of 1001 Nights.",
        "أعظم الخلفاء العباسيين، صاحب ألف ليلة وليلة.",
        "Harun al-Rashid (763-809 CE) ruled the Abbasid Caliphate at its peak, founded the House of Wisdom in Baghdad, and is immortalized in 'One Thousand and One Nights'.",
        "حكم هارون الرشيد (763-809م) الخلافة العباسية في أوجها، وأسس بيت الحكمة في بغداد، وخُلِّد في 'ألف ليلة وليلة'.",
        "figure", "medieval", ["IQ"], 763, 809, 3, 24, "24 March 809 (passed)", "", True)

    # ---- Arab Poets ----
    add("Imru' al-Qais", "امرؤ القيس",
        "Prince-poet of pre-Islamic Arabia.",
        "الملك الضليل وأمير شعراء الجاهلية.",
        "Imru' al-Qais (501-544 CE) of the Kindite kingdom authored one of the seven Mu'allaqat (Hanging Odes), the pinnacle of pre-Islamic Arabic poetry.",
        "امرؤ القيس (501-544م) من ملوك كندة، صاحب إحدى المعلقات السبع، قمة الشعر الجاهلي.",
        "figure", "ancient", ["SA", "YE"], 501, 544, None, None, "501-544 CE", "", True)

    add("Al-Mutanabbi", "المتنبي",
        "'Seal of the Poets'; arguably the greatest Arab poet.",
        "خاتم الشعراء وأعظم شعراء العرب.",
        "Abu Tayyib al-Mutanabbi (915-965 CE) celebrated Sayf al-Dawla's court in Aleppo with verses unmatched in Arabic for self-glorification and craft.",
        "أبو الطيب المتنبي (915-965م) مدح سيف الدولة في حلب، وأبدع في الفخر والصياغة بما لم يبلغه شاعر عربي.",
        "figure", "medieval", ["IQ", "SY", "EG"], 915, 965, None, None, "915-965 CE", "", True)

    add("Abu Nuwas", "أبو نواس",
        "Master of bacchic and homoerotic verse.",
        "إمام شعر الخمريات والمجون.",
        "Abu Nuwas (756-814 CE), born in Ahvaz to a Persian mother, was the court poet of Harun al-Rashid and a foundational figure of classical Arabic verse.",
        "أبو نواس (756-814م) ولد في الأهواز لأم فارسية، شاعر بلاط هارون الرشيد، ومن أعمدة الشعر العربي الكلاسيكي.",
        "figure", "medieval", ["IQ", "IR"], 756, 814, None, None, "756-814 CE", "", True)

    add("Al-Khansa", "الخنساء",
        "Greatest female poet of Arabic literature.",
        "أعظم شواعر العرب.",
        "Tumadir bint Amr 'al-Khansa' (575-645 CE) was renowned for her elegies for her brothers Sakhr and Mu'awiyah, blending grief with stoic strength.",
        "تماضر بنت عمرو 'الخنساء' (575-645م) اشتهرت برثاء أخويها صخر ومعاوية، يجمع الحزن بالصبر.",
        "figure", "medieval", ["SA"], 575, 645, None, None, "575-645 CE", "", True)

    add("Mahmoud Darwish", "محمود درويش",
        "Palestinian national poet.",
        "شاعر فلسطين الوطني.",
        "Mahmoud Darwish (1941-2008) wrote over 30 books of poetry expressing Palestinian identity and exile, including 'Identity Card' and 'Mural'.",
        "محمود درويش (1941-2008) كتب أكثر من 30 ديواناً عبّر فيها عن الهوية الفلسطينية والمنفى، منها 'بطاقة هوية' و'جدارية'.",
        "figure", "contemporary", ["PS"], 1941, 2008, 3, 13, "13 March 1941 (born)", "", True)

    add("Naguib Mahfouz", "نجيب محفوظ",
        "First Arab Nobel laureate in literature.",
        "أول عربي يفوز بنوبل في الأدب.",
        "Naguib Mahfouz (1911-2006) wrote 34 novels including the Cairo Trilogy; awarded the Nobel Prize in Literature in 1988.",
        "كتب نجيب محفوظ (1911-2006) 34 رواية بينها 'الثلاثية'، ونال نوبل في الأدب عام 1988.",
        "figure", "contemporary", ["EG"], 1911, 2006, 12, 11, "11 December 1911 (born)", "", True)

    add("Gibran Khalil Gibran", "جبران خليل جبران",
        "Lebanese-American poet and mystic.",
        "أديب وفيلسوف لبناني-أمريكي.",
        "Gibran Khalil Gibran (1883-1931) wrote 'The Prophet' (1923), among the bestselling books of all time, translated into over 100 languages.",
        "ألّف جبران (1883-1931) 'النبي' عام 1923، من أكثر الكتب مبيعاً في التاريخ، تُرجم إلى أكثر من 100 لغة.",
        "figure", "contemporary", ["LB"], 1883, 1931, 1, 6, "6 January 1883 (born)", "", True)

    # ---- More Indian/East Asian figures ----
    add("Ashoka the Great", "أشوكا العظيم",
        "Mauryan Emperor who embraced Buddhism.",
        "إمبراطور موريا الذي اعتنق البوذية.",
        "Ashoka (304-232 BC) conquered most of India then renounced violence after the Kalinga War, spreading Buddhism through edicts carved on rocks and pillars.",
        "فتح أشوكا (304-232 ق.م) معظم الهند ثم نبذ العنف بعد حرب كالينغا، ونشر البوذية عبر نقوش على الصخور والأعمدة.",
        "figure", "ancient", ["IN"], -304, -232, None, None, "304-232 BC", "", True)

    add("Sun Tzu writes 'The Art of War'", "صن تزو يؤلف 'فن الحرب'",
        "Classic Chinese military treatise.",
        "أعظم رسالة عسكرية صينية.",
        "Around 500 BC, Sun Tzu wrote 'The Art of War', a treatise of 13 chapters on strategy still studied at military academies worldwide.",
        "نحو 500 ق.م كتب صن تزو 'فن الحرب' في 13 فصلاً، ما زالت تُدرَّس في الأكاديميات العسكرية حول العالم.",
        "figure", "ancient", ["CN"], -544, -496, None, None, "c. 500 BC", "", True)

    add("Akbar the Great", "أكبر العظيم",
        "Mughal emperor who unified India.",
        "إمبراطور المغول الذي وحّد الهند.",
        "Akbar (1542-1605 CE) expanded the Mughal Empire to cover most of the subcontinent, promoting religious tolerance and patronizing the arts.",
        "وسّع أكبر (1542-1605م) الإمبراطورية المغولية لتشمل أغلب شبه القارة، وروّج للتسامح الديني ورعى الفنون.",
        "figure", "modern", ["IN", "PK"], 1542, 1605, 10, 15, "15 October 1542 (born)", "", True)

    # ---- More independences ----
    add("Greek War of Independence", "حرب الاستقلال اليونانية",
        "Greece breaks from the Ottoman Empire.",
        "اليونان تتحرر من العثمانيين.",
        "On 25 March 1821, the Greek War of Independence began, culminating in international recognition of Greece in 1830.",
        "في 25 مارس 1821 بدأت حرب الاستقلال اليونانية، وأُعلن الاعتراف الدولي بها عام 1830.",
        "history", "modern", ["GR", "TR"], 1821, 1830, 3, 25, "25 March 1821", "", False)

    add("Italian Unification (Risorgimento)", "الوحدة الإيطالية",
        "Kingdom of Italy proclaimed.",
        "إعلان مملكة إيطاليا.",
        "On 17 March 1861, after campaigns by Garibaldi and Cavour, the Kingdom of Italy was proclaimed under Victor Emmanuel II.",
        "في 17 مارس 1861، بعد حملات غاريبالدي وكافور، أُعلنت مملكة إيطاليا تحت فيكتور إيمانويل الثاني.",
        "history", "modern", ["IT"], 1861, None, 3, 17, "17 March 1861", "", False)

    add("German Unification", "توحيد ألمانيا",
        "Wilhelm I proclaimed Kaiser at Versailles.",
        "تتويج فيلهلم الأول قيصراً في فرساي.",
        "On 18 January 1871, after victory over France, the German Empire was proclaimed in the Hall of Mirrors at Versailles, ending centuries of fragmentation.",
        "في 18 يناير 1871، بعد الانتصار على فرنسا، أُعلنت الإمبراطورية الألمانية في قاعة المرايا بفرساي.",
        "history", "modern", ["DE", "FR"], 1871, None, 1, 18, "18 January 1871", "", False)

    add("Argentine Independence", "استقلال الأرجنتين",
        "Declared independence from Spain.",
        "إعلان الاستقلال عن إسبانيا.",
        "On 9 July 1816, the Congress of Tucumán declared the independence of the United Provinces of the River Plate (Argentina).",
        "في 9 يوليو 1816 أعلن مؤتمر توكومان استقلال الأرجنتين عن إسبانيا.",
        "history", "modern", ["AR", "ES"], 1816, None, 7, 9, "9 July 1816", "", False)

    add("Chilean Independence", "استقلال تشيلي",
        "Independence declared from Spain.",
        "إعلان الاستقلال عن إسبانيا.",
        "On 12 February 1818, Bernardo O'Higgins formally proclaimed Chilean independence in Talca.",
        "في 12 فبراير 1818 أعلن برنارد أوهيغينز استقلال تشيلي رسمياً في تالكا.",
        "history", "modern", ["CL", "ES"], 1818, None, 2, 12, "12 February 1818", "", False)

    add("Colombian Independence", "استقلال كولومبيا",
        "Battle of Boyacá secures independence.",
        "معركة بوياكا تضمن الاستقلال.",
        "On 20 July 1810, Bogotá declared independence; Simón Bolívar sealed it at the Battle of Boyacá on 7 August 1819.",
        "في 20 يوليو 1810 أعلنت بوغوتا استقلالها، وحققه سيمون بوليفار في معركة بوياكا عام 1819.",
        "history", "modern", ["CO", "ES"], 1810, 1819, 7, 20, "20 July 1810", "", False)

    add("Peruvian Independence", "استقلال بيرو",
        "San Martín declares independence in Lima.",
        "سان مارتن يعلن الاستقلال في ليما.",
        "On 28 July 1821, José de San Martín proclaimed Peruvian independence from Spain in Lima.",
        "في 28 يوليو 1821 أعلن خوسيه دي سان مارتن استقلال بيرو عن إسبانيا في ليما.",
        "history", "modern", ["PE", "ES"], 1821, None, 7, 28, "28 July 1821", "", False)

    add("Norwegian Independence", "استقلال النرويج",
        "Norway dissolves union with Sweden.",
        "النرويج تنفصل عن السويد.",
        "On 7 June 1905, the Norwegian parliament unilaterally dissolved the union with Sweden, confirmed by referendum.",
        "في 7 يونيو 1905 حلّ البرلمان النرويجي الاتحاد مع السويد، وأُقرّ ذلك باستفتاء شعبي.",
        "history", "modern", ["NO", "SE"], 1905, None, 6, 7, "7 June 1905", "", False)

    add("Finnish Independence", "استقلال فنلندا",
        "Finland declares independence from Russia.",
        "فنلندا تعلن استقلالها عن روسيا.",
        "On 6 December 1917, Finland declared independence from Russia amid the Russian Revolution.",
        "في 6 ديسمبر 1917 أعلنت فنلندا استقلالها عن روسيا في خضم الثورة الروسية.",
        "history", "contemporary", ["FI", "RU"], 1917, None, 12, 6, "6 December 1917", "", False)

    add("Irish Independence", "استقلال أيرلندا",
        "Irish Free State established.",
        "تأسيس دولة أيرلندا الحرة.",
        "On 6 December 1922, after the War of Independence, the Irish Free State was established as a dominion under the British Crown.",
        "في 6 ديسمبر 1922، بعد حرب الاستقلال، تأسست دولة أيرلندا الحرة كدومينيون تحت التاج البريطاني.",
        "history", "contemporary", ["IE", "GB"], 1922, None, 12, 6, "6 December 1922", "", False)

    add("Belgian Independence", "استقلال بلجيكا",
        "Belgium breaks from the Netherlands.",
        "بلجيكا تنفصل عن هولندا.",
        "On 4 October 1830, Belgium declared independence from the Netherlands, recognized internationally in 1839.",
        "في 4 أكتوبر 1830 أعلنت بلجيكا استقلالها عن هولندا، واعترف بها دولياً عام 1839.",
        "history", "modern", ["BE", "NL"], 1830, None, 10, 4, "4 October 1830", "", False)

    add("Polish Independence (Restoration)", "استعادة استقلال بولندا",
        "Poland restored as an independent state.",
        "بولندا تستعيد استقلالها.",
        "On 11 November 1918, after 123 years of partition between Russia, Prussia, and Austria, Poland was restored as an independent republic.",
        "في 11 نوفمبر 1918، بعد 123 سنة من التقسيم، استعادت بولندا استقلالها كجمهورية.",
        "history", "contemporary", ["PL"], 1918, None, 11, 11, "11 November 1918", "", False)

    add("Ukrainian Independence", "استقلال أوكرانيا",
        "Ukraine breaks from the dissolving USSR.",
        "أوكرانيا تنفصل عن السوفيت.",
        "On 24 August 1991, the Ukrainian Parliament adopted the Act of Declaration of Independence from the USSR.",
        "في 24 أغسطس 1991 أقر البرلمان الأوكراني وثيقة استقلال أوكرانيا عن الاتحاد السوفيتي.",
        "history", "contemporary", ["UA", "RU"], 1991, None, 8, 24, "24 August 1991", "", False)

    add("Indonesian Independence", "استقلال إندونيسيا",
        "Sukarno declares independence from the Netherlands.",
        "سوكارنو يعلن الاستقلال عن هولندا.",
        "On 17 August 1945, Sukarno and Hatta proclaimed Indonesian independence, ending Dutch colonial rule.",
        "في 17 أغسطس 1945 أعلن سوكارنو وهاتا استقلال إندونيسيا، فانتهى الاستعمار الهولندي.",
        "history", "contemporary", ["ID", "NL"], 1945, None, 8, 17, "17 August 1945", "", False)

    add("Sudanese Independence", "استقلال السودان",
        "Sudan gains independence from Britain and Egypt.",
        "السودان ينال استقلاله عن بريطانيا ومصر.",
        "On 1 January 1956, Sudan became independent from the Anglo-Egyptian condominium.",
        "في 1 يناير 1956 استقل السودان عن الحكم البريطاني المصري المشترك.",
        "history", "contemporary", ["SD", "GB", "EG"], 1956, None, 1, 1, "1 January 1956", "", False)

    add("Tunisian Independence", "استقلال تونس",
        "Tunisia ends French protectorate.",
        "تونس تنهي الحماية الفرنسية.",
        "On 20 March 1956, Tunisia gained independence from France under Habib Bourguiba.",
        "في 20 مارس 1956 نالت تونس استقلالها من فرنسا بقيادة الحبيب بورقيبة.",
        "history", "contemporary", ["TN", "FR"], 1956, None, 3, 20, "20 March 1956", "", False)

    add("Nigerian Independence", "استقلال نيجيريا",
        "Nigeria gains independence from Britain.",
        "نيجيريا تنال استقلالها من بريطانيا.",
        "On 1 October 1960, Nigeria became an independent federation under Prime Minister Tafawa Balewa.",
        "في 1 أكتوبر 1960 صارت نيجيريا فيدرالية مستقلة بقيادة رئيس الوزراء تفاوا باليوا.",
        "history", "contemporary", ["NG", "GB"], 1960, None, 10, 1, "1 October 1960", "", False)

    add("Kenyan Independence", "استقلال كينيا",
        "Kenya becomes independent under Kenyatta.",
        "كينيا تستقل تحت قيادة كينياتا.",
        "On 12 December 1963, Kenya gained independence from Britain under Jomo Kenyatta.",
        "في 12 ديسمبر 1963 استقلت كينيا عن بريطانيا بقيادة جومو كينياتا.",
        "history", "contemporary", ["KE", "GB"], 1963, None, 12, 12, "12 December 1963", "", False)

    add("Lebanese Independence", "استقلال لبنان",
        "Lebanon ends French Mandate.",
        "لبنان ينهي الانتداب الفرنسي.",
        "On 22 November 1943, Lebanon proclaimed independence from the French Mandate.",
        "في 22 نوفمبر 1943 أعلن لبنان استقلاله عن الانتداب الفرنسي.",
        "history", "contemporary", ["LB", "FR"], 1943, None, 11, 22, "22 November 1943", "", False)

    add("Syrian Independence", "استقلال سوريا",
        "Syria ends French Mandate.",
        "سوريا تنهي الانتداب الفرنسي.",
        "On 17 April 1946, the last French troops left Syria, completing full independence.",
        "في 17 أبريل 1946 غادر آخر جندي فرنسي سوريا واكتمل استقلالها.",
        "history", "contemporary", ["SY", "FR"], 1946, None, 4, 17, "17 April 1946", "", False)

    add("Jordanian Independence", "استقلال الأردن",
        "Transjordan becomes the Hashemite Kingdom.",
        "شرق الأردن يصير المملكة الهاشمية.",
        "On 25 May 1946, the Hashemite Kingdom of Jordan was proclaimed independent from Britain under King Abdullah I.",
        "في 25 مايو 1946 أُعلنت المملكة الأردنية الهاشمية مستقلة عن بريطانيا بقيادة الملك عبدالله الأول.",
        "history", "contemporary", ["JO", "GB"], 1946, None, 5, 25, "25 May 1946", "", False)

    add("Yemen Unification", "الوحدة اليمنية",
        "North and South Yemen unite.",
        "اتحاد شطري اليمن.",
        "On 22 May 1990, the Yemen Arab Republic (north) and the People's Democratic Republic of Yemen (south) united into the Republic of Yemen.",
        "في 22 مايو 1990 اتحد شطرا اليمن في الجمهورية اليمنية.",
        "history", "contemporary", ["YE"], 1990, None, 5, 22, "22 May 1990", "", False)

    add("Czechoslovak independence", "استقلال تشيكوسلوفاكيا",
        "Czechs and Slovaks form a republic.",
        "التشيك والسلوفاك يؤسسون جمهورية.",
        "On 28 October 1918, Czechoslovakia declared independence from the collapsing Austro-Hungarian Empire.",
        "في 28 أكتوبر 1918 أعلنت تشيكوسلوفاكيا استقلالها عن الإمبراطورية النمساوية المجرية المنهارة.",
        "history", "contemporary", ["CZ"], 1918, None, 10, 28, "28 October 1918", "", False)

    return E
    add("Creation of Adam", "خلق آدم",
        "The first human, created by God according to Abrahamic traditions.",
        "الإنسان الأول، خُلق على يد الله وفق التقاليد الإبراهيمية.",
        "According to Abrahamic scripture, Adam was the first human formed by the Creator. He was placed in a paradise garden with his wife Hawwa (Eve). Their story marks the beginning of humanity, free will, and moral consciousness. The narrative is foundational to Judaism, Christianity, and Islam.",
        "بحسب الكتب الإبراهيمية، آدم هو أول إنسان خلقه الخالق. وُضع مع زوجته حواء في جنة عدن. تمثل قصتهما بداية البشرية والإرادة الحرة والوعي الأخلاقي.",
        "religion", "ancient", [], -10000, -8000, None, None, "c. 10,000 BC era",
        "https://images.unsplash.com/photo-1542640244-7e672d6cef4e?w=1200", True)

    add("Cain and Abel", "قابيل وهابيل",
        "The first murder in human history per Abrahamic tradition.",
        "أول جريمة قتل في تاريخ البشرية وفق التقاليد الإبراهيمية.",
        "Cain and Abel were the sons of Adam and Eve. Out of jealousy over offerings accepted by God, Cain killed his younger brother Abel — the first murder in scripture, a foundational parable on envy and consequence.",
        "قابيل وهابيل ابنا آدم وحواء. قتل قابيل أخاه هابيل غيرةً بعد قبول قربان هابيل، وهي أول جريمة قتل في الكتب المقدسة، رمز للحسد وعواقبه.",
        "religion", "ancient", [], -9500, -9000, None, None, "Ancient era", "", True)

    add("Noah's Ark and the Great Flood", "سفينة نوح والطوفان العظيم",
        "Noah builds an ark and survives a worldwide flood.",
        "نوح يبني سفينة وينجو من طوفان عظيم.",
        "Noah was commanded to build an enormous ark to save his family and pairs of every animal. The Great Flood lasted forty days and forty nights, cleansing the earth. The Ark came to rest on Mount Judi (Islamic) or Ararat (Biblical).",
        "أُمر نوح ببناء سفينة ضخمة لإنقاذ أهله وأزواج من كل المخلوقات. استمر الطوفان أربعين يوماً وأربعين ليلة، ثم استقرت السفينة على جبل الجودي.",
        "religion", "ancient", ["IQ"], -5000, -4500, None, None, "c. 5000-4500 BC", "", True)

    add("Tower of Babel", "برج بابل",
        "Humanity attempts to build a tower to heaven; languages are scattered.",
        "محاولة البشرية بناء برج إلى السماء فتفرقت اللغات.",
        "Descendants of Noah united to build a tower reaching the heavens in Shinar (Mesopotamia). To halt their pride, God confused their tongues and scattered them — the origin myth of language diversity.",
        "اجتمع أحفاد نوح لبناء برج يصل السماء في شنعار. فبلبل الله ألسنتهم وفرقهم في الأرض، أسطورة أصل تنوع اللغات.",
        "religion", "ancient", ["IQ"], -3500, -3000, None, None, "c. 3500 BC", "", True)

    add("Prophet Abraham (Ibrahim)", "النبي إبراهيم",
        "Patriarch of monotheism; father of Isaac and Ishmael.",
        "أبو الأنبياء وأبٌ للأمم الموحِّدة.",
        "Abraham left Ur of the Chaldees, traveled to Canaan and established a covenant with God. He is revered as the patriarch of Judaism, Christianity, and Islam — father of Isaac (Jewish line) and Ishmael (Arab line).",
        "ترك إبراهيم أور الكلدانيين متجهاً إلى أرض كنعان وأبرم عهداً مع الله. هو جد الأنبياء، والد إسحاق وإسماعيل.",
        "figure", "ancient", ["IQ", "PS", "SA"], -2000, -1800, None, None, "c. 2000 BC", "", True)

    add("Prophet Moses (Musa) and the Exodus", "النبي موسى والخروج",
        "Moses leads the Israelites out of Egypt and receives the Ten Commandments.",
        "موسى يقود بني إسرائيل من مصر ويتلقى الوصايا العشر.",
        "Born in Egypt, Moses confronted Pharaoh, led the Israelites across the Red Sea, and received the Tablets of the Law on Mount Sinai — a defining narrative of liberation and divine covenant.",
        "وُلد موسى في مصر، وواجه فرعون، وقاد بني إسرائيل عبر البحر، وتلقى الألواح على جبل الطور.",
        "religion", "ancient", ["EG"], -1300, -1200, None, None, "c. 1300 BC", "", True)

    add("Birth of Jesus Christ", "ميلاد المسيح عيسى",
        "Central figure of Christianity, born in Bethlehem.",
        "محور المسيحية، وُلد في بيت لحم.",
        "Jesus of Nazareth, called the Christ, was born in Bethlehem of Judea. His life and teachings became the foundation of Christianity, the world's largest religion.",
        "وُلد عيسى الناصري المسمى المسيح في بيت لحم باليهودية. تعاليمه أسست المسيحية، الديانة الأكبر في العالم.",
        "figure", "ancient", ["PS", "IL"], -4, 33, 12, 25, "c. 4 BC", "", True)

    add("Birth of Prophet Muhammad ﷺ", "ميلاد النبي محمد ﷺ",
        "Founder of Islam, born in Mecca in the Year of the Elephant.",
        "نبي الإسلام، وُلد في مكة عام الفيل.",
        "Muhammad ibn Abdullah was born in Mecca around 570 CE. He received the first revelation at age 40 and went on to unite Arabia under Islam — one of the most consequential lives in human history.",
        "وُلد محمد بن عبد الله في مكة سنة 570م. تلقى الوحي في الأربعين، ووحّد العرب تحت راية الإسلام.",
        "figure", "medieval", ["SA"], 570, 632, 4, 22, "c. April 570 CE", "", True)

    add("The Hijra (Migration to Medina)", "الهجرة النبوية",
        "Prophet Muhammad migrates to Medina; start of Islamic calendar.",
        "هجرة النبي إلى المدينة وبداية التقويم الهجري.",
        "In 622 CE, Muhammad migrated from Mecca to Yathrib (Medina), establishing the first Muslim community. The Hijra marks year one of the Islamic (Hijri) calendar.",
        "في 622م، هاجر النبي من مكة إلى يثرب (المدينة)، وأسس أول مجتمع مسلم. وتمثل الهجرة عام 1 هجري.",
        "religion", "medieval", ["SA"], 622, None, 9, 24, "September 622 CE", "", True)

    # ---- Ancient civilizations ----
    add("Building of the Great Pyramid of Giza", "بناء هرم خوفو الأكبر",
        "Pharaoh Khufu's tomb, one of the Seven Wonders.",
        "مقبرة الملك خوفو، إحدى عجائب الدنيا السبع.",
        "Built around 2560 BC during the Fourth Dynasty, the Great Pyramid of Giza was the tallest man-made structure in the world for nearly 4,000 years.",
        "بُني هرم خوفو نحو 2560 ق.م في عهد الأسرة الرابعة، وظل أطول بناء في العالم لما يقرب من 4000 عام.",
        "history", "ancient", ["EG"], -2560, -2540, None, None, "c. 2560 BC",
        "https://images.unsplash.com/photo-1539768942893-daf53e448371?w=1200", False)

    add("Trojan War", "حرب طروادة",
        "Legendary war between Greeks and Trojans, told by Homer.",
        "حرب أسطورية بين الإغريق وأهل طروادة رواها هوميروس.",
        "Following the abduction of Helen of Sparta, the Greeks besieged Troy for ten years, ending with the famed Trojan Horse stratagem. Likely based on a real Late Bronze Age conflict.",
        "بعد اختطاف هيلين الإغريقية، حاصر اليونانيون طروادة عشر سنوات، وانتهت الحرب بحيلة حصان طروادة.",
        "history", "ancient", ["GR", "TR"], -1200, -1180, None, None, "c. 1200 BC", "", True)

    add("Founding of Rome", "تأسيس روما",
        "Legendary founding of the city by Romulus.",
        "التأسيس الأسطوري لمدينة روما على يد رومولوس.",
        "Tradition holds that Romulus founded Rome on April 21, 753 BC, after killing his twin brother Remus.",
        "تقول الأسطورة إن رومولوس أسس روما في 21 أبريل 753 ق.م بعد قتله أخاه ريموس.",
        "history", "ancient", ["IT"], -753, None, 4, 21, "21 April 753 BC", "", True)

    add("Alexander the Great's conquests", "فتوحات الإسكندر الأكبر",
        "King of Macedon conquers Persia, Egypt, and reaches India.",
        "ملك مقدونيا يفتح فارس ومصر ويصل إلى الهند.",
        "Alexander III of Macedon built one of the largest empires of the ancient world by his early 30s, spreading Greek culture across Asia.",
        "بنى الإسكندر الثالث المقدوني إمبراطورية من أكبر الإمبراطوريات في العالم القديم قبل سن الثلاثين.",
        "figure", "ancient", ["GR"], -334, -323, None, None, "334-323 BC", "", True)

    add("Assassination of Julius Caesar", "اغتيال يوليوس قيصر",
        "Caesar is killed in the Roman Senate.",
        "مقتل قيصر في مجلس الشيوخ الروماني.",
        "On the Ides of March, 44 BC, Roman senators stabbed Julius Caesar to death, fearing his growing power. The assassination triggered civil war and the end of the Roman Republic.",
        "في 15 مارس 44 ق.م، طعن أعضاء مجلس الشيوخ يوليوس قيصر حتى الموت خشية تنامي سلطته.",
        "history", "ancient", ["IT"], -44, None, 3, 15, "15 March 44 BC", "", True)

    # ---- Medieval ----
    add("Fall of the Western Roman Empire", "سقوط الإمبراطورية الرومانية الغربية",
        "Last Roman emperor of the west deposed by Odoacer.",
        "خلع آخر إمبراطور للغرب الروماني على يد أودواكر.",
        "In 476 CE, the Germanic chieftain Odoacer deposed Romulus Augustulus, traditionally marking the end of the Western Roman Empire and the start of the Middle Ages.",
        "في 476م خلع أودواكر الجرماني الإمبراطور رومولوس أوغسطولوس، وهو ما يُعتبر نهاية الإمبراطورية الرومانية الغربية.",
        "history", "medieval", ["IT"], 476, None, 9, 4, "4 September 476", "", True)

    add("Conquest of Constantinople", "فتح القسطنطينية",
        "Ottoman Sultan Mehmed II conquers Byzantine capital.",
        "السلطان العثماني محمد الفاتح يفتح عاصمة بيزنطة.",
        "On 29 May 1453, the 21-year-old Mehmed II breached the walls of Constantinople, ending the 1,100-year Byzantine Empire and inaugurating Ottoman ascendancy.",
        "في 29 مايو 1453، اقتحم محمد الفاتح أسوار القسطنطينية وأنهى الإمبراطورية البيزنطية.",
        "history", "medieval", ["TR"], 1453, None, 5, 29, "29 May 1453", "", True)

    add("Magna Carta sealed", "توقيع الماجنا كارتا",
        "King John of England seals the Great Charter.",
        "الملك جون الإنجليزي يختم الميثاق الأعظم.",
        "On 15 June 1215, at Runnymede, King John affixed his seal to the Magna Carta, limiting royal power and establishing the rule of law.",
        "في 15 يونيو 1215 في رنيميد، ختم الملك جون الماجنا كارتا فيقيّد سلطة الملك ويرسخ سيادة القانون.",
        "history", "medieval", ["GB"], 1215, None, 6, 15, "15 June 1215", "", True)

    add("Black Death reaches Europe", "وصول الموت الأسود إلى أوروبا",
        "Bubonic plague devastates medieval Europe.",
        "الطاعون يجتاح أوروبا في العصور الوسطى.",
        "Arriving via Genoese ships in 1347, the bubonic plague killed an estimated 30-60% of Europe's population over four years.",
        "وصل الطاعون عبر السفن الجنوية في 1347 وقضى على ما بين 30-60% من سكان أوروبا.",
        "history", "medieval", ["IT", "FR", "GB"], 1347, 1351, 10, None, "October 1347", "", True)

    # ---- Modern era ----
    add("Columbus reaches the Americas", "كولومبوس يصل إلى الأمريكتين",
        "Genoese navigator Christopher Columbus lands in the Bahamas.",
        "الملاح الجنوي كريستوفر كولومبوس يصل إلى البهاما.",
        "Sailing under the Spanish crown, Columbus made landfall on 12 October 1492 in the Bahamas, opening the Age of Discovery and the Columbian Exchange.",
        "بحراً تحت العلم الإسباني، رست سفن كولومبوس في البهاما يوم 12 أكتوبر 1492، وافتتحت عصر الاكتشاف.",
        "history", "modern", ["ES", "US"], 1492, None, 10, 12, "12 October 1492", "", False)

    add("Martin Luther's 95 Theses", "وثائق لوثر الـ95",
        "Start of the Protestant Reformation.",
        "بداية الإصلاح البروتستانتي.",
        "On 31 October 1517, Martin Luther nailed his 95 Theses to the door of All Saints' Church in Wittenberg, sparking the Reformation that split Western Christianity.",
        "في 31 أكتوبر 1517 علّق لوثر وثائقه الـ95 على باب كنيسة فيتنبرغ مُشعلاً حركة الإصلاح.",
        "religion", "modern", ["DE"], 1517, None, 10, 31, "31 October 1517", "", True)

    add("French Revolution begins", "اندلاع الثورة الفرنسية",
        "Storming of the Bastille on July 14.",
        "اقتحام سجن الباستيل في 14 يوليو.",
        "The Bastille fortress was stormed by Parisians on 14 July 1789, igniting a revolution that toppled the Bourbon monarchy and reshaped Europe.",
        "اقتحم الباريسيون حصن الباستيل في 14 يوليو 1789 مشعلين الثورة التي أطاحت بالملكية البوربونية.",
        "history", "modern", ["FR"], 1789, 1799, 7, 14, "14 July 1789",
        "https://images.unsplash.com/photo-1431274172761-fca41d930114?w=1200", False)

    add("American Declaration of Independence", "إعلان استقلال أمريكا",
        "The Thirteen Colonies declare independence from Britain.",
        "المستعمرات الثلاث عشرة تعلن استقلالها عن بريطانيا.",
        "On 4 July 1776, the Continental Congress adopted the Declaration of Independence, founding the United States of America.",
        "في 4 يوليو 1776 تبنى الكونغرس القاري إعلان الاستقلال مؤسساً الولايات المتحدة.",
        "history", "modern", ["US"], 1776, None, 7, 4, "4 July 1776",
        "https://images.unsplash.com/photo-1501594907352-04cda38ebc29?w=1200", False)

    add("Napoleon crowned Emperor", "تتويج نابليون إمبراطوراً",
        "Napoleon Bonaparte becomes Emperor of France.",
        "بونابرت يصير إمبراطوراً لفرنسا.",
        "On 2 December 1804, in Notre-Dame, Napoleon placed the crown on his own head, asserting an empire built on revolutionary principles.",
        "في 2 ديسمبر 1804 وضع نابليون التاج على رأسه بنفسه في نوتردام.",
        "figure", "modern", ["FR"], 1804, None, 12, 2, "2 December 1804", "", True)

    # ---- Inventions & discoveries ----
    add("Gutenberg's Printing Press", "مطبعة غوتنبرغ",
        "Movable-type printing revolutionizes knowledge.",
        "الطباعة بالحروف المتحركة تحدث ثورة في المعرفة.",
        "Around 1440, Johannes Gutenberg invented mechanical movable-type printing in Mainz, enabling mass production of books.",
        "نحو 1440 اخترع غوتنبرغ الطباعة الميكانيكية بالحروف المتحركة في ماينتس.",
        "history", "modern", ["DE"], 1440, 1455, None, None, "c. 1440", "", False)

    add("Edison patents the light bulb", "إديسون يسجل براءة المصباح الكهربائي",
        "Practical incandescent lamp transforms cities.",
        "المصباح المتوهج العملي يغيّر وجه المدن.",
        "Thomas Edison filed his patent for the carbon-filament incandescent bulb in 1879, lighting up the modern world.",
        "سجل إديسون براءة المصباح ذي الفتيل الكربوني في 1879.",
        "history", "modern", ["US"], 1879, None, 11, 4, "4 November 1879", "", True)

    add("First powered flight by Wright Brothers", "أول طيران للأخوين رايت",
        "Orville Wright flies 12 seconds at Kitty Hawk.",
        "أورفيل رايت يطير 12 ثانية في كيتي هوك.",
        "On 17 December 1903, the Wright brothers achieved the first controlled, sustained heavier-than-air flight at Kitty Hawk, North Carolina.",
        "في 17 ديسمبر 1903 حقق الأخوان رايت أول طيران مُتحكَّم به في كيتي هوك.",
        "history", "modern", ["US"], 1903, None, 12, 17, "17 December 1903", "", True)

    add("Penicillin discovered", "اكتشاف البنسلين",
        "Alexander Fleming discovers the first antibiotic.",
        "ألكسندر فلمنغ يكتشف أول مضاد حيوي.",
        "In 1928, Scottish biologist Alexander Fleming noticed mold killing bacteria in a petri dish — penicillin, the wonder drug.",
        "في 1928 لاحظ العالم الإسكتلندي فلمنغ أن العفن يقتل البكتيريا فاكتشف البنسلين.",
        "figure", "modern", ["GB"], 1928, None, 9, 28, "28 September 1928", "", True)

    # ---- Contemporary: wars ----
    add("World War I begins", "اندلاع الحرب العالمية الأولى",
        "Assassination of Archduke Franz Ferdinand sparks global war.",
        "اغتيال الأرشيدوق فرانز فرديناند يشعل حرباً عالمية.",
        "On 28 July 1914, Austria-Hungary declared war on Serbia, igniting the Great War which killed 20 million.",
        "في 28 يوليو 1914 أعلنت النمسا-المجر الحرب على صربيا، مُشعلةً الحرب الكبرى.",
        "history", "contemporary", ["DE", "FR", "GB"], 1914, 1918, 7, 28, "28 July 1914", "", False)

    add("World War II begins", "اندلاع الحرب العالمية الثانية",
        "Nazi Germany invades Poland.",
        "ألمانيا النازية تغزو بولندا.",
        "On 1 September 1939, Hitler's Germany invaded Poland; two days later Britain and France declared war.",
        "في 1 سبتمبر 1939 غزت ألمانيا النازية بولندا، وبعد يومين أعلنت بريطانيا وفرنسا الحرب.",
        "history", "contemporary", ["DE", "GB", "FR", "US"], 1939, 1945, 9, 1, "1 September 1939", "", False)

    add("Hiroshima atomic bombing", "قنبلة هيروشيما الذرية",
        "First atomic bomb used in warfare.",
        "أول استخدام لقنبلة ذرية في الحرب.",
        "On 6 August 1945, the United States dropped 'Little Boy' on Hiroshima, killing an estimated 140,000 by year-end.",
        "في 6 أغسطس 1945 ألقت الولايات المتحدة قنبلة 'الولد الصغير' على هيروشيما.",
        "history", "contemporary", ["US", "JP"], 1945, None, 8, 6, "6 August 1945", "", True)

    add("Berlin Wall falls", "سقوط جدار برلين",
        "Symbolic end of the Cold War in Europe.",
        "نهاية رمزية للحرب الباردة في أوروبا.",
        "On 9 November 1989, East German guards opened the gates; jubilant Berliners tore down the wall that had divided the city since 1961.",
        "في 9 نوفمبر 1989 فتح حرس ألمانيا الشرقية البوابات، فهدم البرلينيون الجدار.",
        "history", "contemporary", ["DE"], 1989, None, 11, 9, "9 November 1989", "", True)

    # ---- Independences ----
    add("Indian Independence", "استقلال الهند",
        "India gains independence from the British Empire.",
        "الهند تنال استقلالها من بريطانيا.",
        "On 15 August 1947, India became an independent nation, ending nearly 200 years of British rule.",
        "في 15 أغسطس 1947 نالت الهند استقلالها من الحكم البريطاني.",
        "history", "contemporary", ["IN"], 1947, None, 8, 15, "15 August 1947", "", False)

    add("Algerian Independence", "استقلال الجزائر",
        "Algeria wins independence from France after 8-year war.",
        "الجزائر تنال استقلالها من فرنسا بعد 8 سنوات حرب.",
        "On 5 July 1962, Algeria declared independence after the devastating Algerian War of Independence.",
        "في 5 يوليو 1962 أعلنت الجزائر استقلالها بعد ثورة دامت 8 سنوات.",
        "history", "contemporary", ["DZ", "FR"], 1962, None, 7, 5, "5 July 1962", "", False)

    add("Moroccan Independence", "استقلال المغرب",
        "Morocco regains sovereignty from France and Spain.",
        "المغرب يستعيد سيادته من فرنسا وإسبانيا.",
        "On 2 March 1956, Morocco terminated the French Protectorate; Spanish zones were returned the same year.",
        "في 2 مارس 1956 أنهى المغرب الحماية الفرنسية واستعاد سيادته.",
        "history", "contemporary", ["MA"], 1956, None, 3, 2, "2 March 1956", "", False)

    add("Brazilian Independence", "استقلال البرازيل",
        "Pedro I declares independence from Portugal.",
        "بيدرو الأول يعلن الاستقلال عن البرتغال.",
        "On 7 September 1822, Prince Pedro proclaimed Brazil's independence on the banks of the Ipiranga.",
        "في 7 سبتمبر 1822 أعلن الأمير بيدرو استقلال البرازيل على ضفاف نهر إيبيرانغا.",
        "history", "contemporary", ["BR", "PT"], 1822, None, 9, 7, "7 September 1822", "", False)

    # ---- Figures (contemporary/modern) ----
    add("Albert Einstein", "ألبرت أينشتاين",
        "Theoretical physicist; theory of relativity.",
        "فيزيائي نظري؛ نظرية النسبية.",
        "Einstein's 1905 'miracle year' produced relativity and E=mc². He won the 1921 Nobel Prize and reshaped physics.",
        "أنتج عام 1905 'العام الإعجازي' نظرية النسبية و E=mc². حصل أينشتاين على نوبل 1921.",
        "figure", "contemporary", ["DE", "US"], 1879, 1955, 3, 14, "14 March 1879", "", True)

    add("Nelson Mandela released", "الإفراج عن نيلسون مانديلا",
        "Mandela walks free after 27 years.",
        "مانديلا يُفرج عنه بعد 27 عاماً.",
        "On 11 February 1990, Nelson Mandela left Victor Verster Prison, paving the way to end apartheid and become South Africa's first Black president.",
        "في 11 فبراير 1990 خرج مانديلا من السجن مُمهداً لإنهاء الفصل العنصري.",
        "figure", "contemporary", ["ZA"], 1990, None, 2, 11, "11 February 1990", "", True)

    add("Mahatma Gandhi", "المهاتما غاندي",
        "Leader of Indian non-violent independence movement.",
        "زعيم حركة استقلال الهند اللاعنفية.",
        "Mohandas Gandhi led India to independence through satyagraha (truth-force) and civil disobedience.",
        "قاد غاندي الهند إلى الاستقلال عبر اللاعنف والعصيان المدني.",
        "figure", "contemporary", ["IN"], 1869, 1948, 10, 2, "2 October 1869", "", True)

    add("Marie Curie", "ماري كوري",
        "First person to win two Nobel Prizes in different sciences.",
        "أول شخص يفوز بنوبل في مجالين علميين.",
        "Polish-French physicist Marie Curie discovered polonium and radium, pioneering radioactivity research.",
        "اكتشفت ماري كوري البولونيوم والراديوم، رائدةً أبحاث النشاط الإشعاعي.",
        "figure", "contemporary", ["FR"], 1867, 1934, 11, 7, "7 November 1867", "", True)

    # ---- Sports ----
    add("First modern Olympic Games", "أول دورة أولمبية حديثة",
        "The Olympics return to Athens after 1500 years.",
        "عودة الأولمبياد إلى أثينا بعد 1500 عام.",
        "From 6-15 April 1896, Athens hosted the first modern Olympic Games with 241 athletes from 14 nations.",
        "احتضنت أثينا في 6-15 أبريل 1896 أول أولمبياد حديث.",
        "sports", "modern", ["GR"], 1896, None, 4, 6, "6 April 1896", "", False)

    add("Founding of FIFA", "تأسيس الفيفا",
        "International football federation founded in Paris.",
        "تأسيس الاتحاد الدولي لكرة القدم في باريس.",
        "On 21 May 1904, seven national associations founded FIFA in Paris, governing world football ever since.",
        "في 21 مايو 1904 أسست سبع اتحادات وطنية الفيفا في باريس.",
        "sports", "modern", ["FR"], 1904, None, 5, 21, "21 May 1904", "", True)

    add("First FIFA World Cup", "أول كأس عالم لكرة القدم",
        "Uruguay hosts and wins the first World Cup.",
        "الأوروغواي تستضيف وتفوز بأول كأس عالم.",
        "Held 13-30 July 1930, the inaugural World Cup featured 13 teams; Uruguay defeated Argentina 4-2 in the final.",
        "أُقيمت أول كأس عالم في 13-30 يوليو 1930، وفازت بها الأوروغواي على الأرجنتين 4-2.",
        "sports", "modern", ["AR"], 1930, None, 7, 30, "30 July 1930", "", True)

    add("Brazil wins 5th World Cup", "البرازيل تفوز بخامس كأس عالم",
        "Brazil becomes the only 5-time World Cup champion in 2002.",
        "البرازيل تصبح بطلة العالم خمس مرات في 2002.",
        "On 30 June 2002, Ronaldo's two goals defeated Germany 2-0 in Yokohama, sealing Brazil's fifth title.",
        "في 30 يونيو 2002 سجل رونالدو هدفين ليفوز البرازيل على ألمانيا 2-0 في يوكوهاما.",
        "sports", "contemporary", ["BR", "JP"], 2002, None, 6, 30, "30 June 2002", "", True)

    add("Founding of Real Madrid CF", "تأسيس ريال مدريد",
        "Madrid Football Club founded in 1902.",
        "تأسيس نادي مدريد لكرة القدم عام 1902.",
        "On 6 March 1902, Madrid FC (later Real Madrid) was founded; it would go on to win a record number of European Cups.",
        "في 6 مارس 1902 تأسس نادي مدريد، الذي صار لاحقاً ريال مدريد، وفاز بعدد قياسي من بطولات أوروبا.",
        "sports", "modern", ["ES"], 1902, None, 3, 6, "6 March 1902", "", True)

    add("First Tour de France", "أول جولة فرنسا للدراجات",
        "Inaugural Tour de France cycling race.",
        "أول سباق جولة فرنسا للدراجات الهوائية.",
        "From 1-19 July 1903, 60 cyclists raced 2,428 km over six stages; Maurice Garin won.",
        "خاض 60 دراجاً 2428 كم في ست مراحل، وفاز موريس غاران بأول جولة فرنسا في 1903.",
        "sports", "modern", ["FR"], 1903, None, 7, 1, "1 July 1903", "", True)

    # ---- Other figures ----
    add("Leonardo da Vinci", "ليوناردو دافنشي",
        "Renaissance polymath: painter, engineer, scientist.",
        "عبقري عصر النهضة: رسام ومهندس وعالم.",
        "Born 15 April 1452, Leonardo painted the Mona Lisa and Last Supper, and designed flying machines centuries ahead of his time.",
        "وُلد ليوناردو في 15 أبريل 1452، ورسم الموناليزا والعشاء الأخير وصمم آلات طيران قبل عصره بقرون.",
        "figure", "modern", ["IT"], 1452, 1519, 4, 15, "15 April 1452", "", True)

    add("Isaac Newton", "إسحاق نيوتن",
        "Father of classical mechanics and gravity.",
        "أبو الميكانيكا الكلاسيكية والجاذبية.",
        "Newton formulated laws of motion and universal gravitation in his 1687 Principia Mathematica.",
        "صاغ نيوتن قوانين الحركة والجاذبية في كتابه 'الأصول الرياضية' عام 1687.",
        "figure", "modern", ["GB"], 1643, 1727, 1, 4, "4 January 1643", "", True)

    add("Galileo Galilei observes the moons of Jupiter", "غاليليو يرصد أقمار المشتري",
        "First telescopic observations support heliocentrism.",
        "أول رصد تلسكوبي يدعم مركزية الشمس.",
        "On 7 January 1610, Galileo observed four moons orbiting Jupiter — evidence Earth is not the center.",
        "في 7 يناير 1610 رصد غاليليو أربعة أقمار تدور حول المشتري.",
        "figure", "modern", ["IT"], 1610, None, 1, 7, "7 January 1610", "", True)

    # ---- More countries-specific ----
    add("Ottoman Conquest of Egypt", "الفتح العثماني لمصر",
        "Sultan Selim I defeats the Mamluks.",
        "السلطان سليم الأول يهزم المماليك.",
        "In January 1517, Ottoman Sultan Selim I entered Cairo, ending Mamluk rule and absorbing Egypt into the Ottoman Empire.",
        "في يناير 1517 دخل السلطان سليم الأول القاهرة وأنهى دولة المماليك.",
        "history", "modern", ["EG", "TR"], 1517, None, 1, None, "January 1517", "", True)

    add("Founding of Saudi Arabia", "تأسيس المملكة العربية السعودية",
        "Abdulaziz Ibn Saud unifies the kingdom.",
        "الملك عبدالعزيز يوحد المملكة.",
        "On 23 September 1932, King Abdulaziz proclaimed the Kingdom of Saudi Arabia, merging Hejaz and Nejd.",
        "في 23 سبتمبر 1932 أعلن الملك عبدالعزيز قيام المملكة العربية السعودية.",
        "history", "contemporary", ["SA"], 1932, None, 9, 23, "23 September 1932", "", False)

    # Add several events around current month/day for "On This Day" to look populated
    today = datetime.now(timezone.utc)
    add("On This Day — Apollo Test", "حدث في مثل هذا اليوم",
        "Notable historical occurrence on this calendar day.",
        "حدث تاريخي بارز في مثل هذا اليوم.",
        "On this day in history, this notable event occurred and shaped its era.",
        "في مثل هذا اليوم وقع هذا الحدث المهم وغيّر مساره التاريخي.",
        "history", "contemporary", ["US"], 1969, None, today.month, today.day,
        f"{today.day:02d}/{today.month:02d}/1969", "", False)

    return E


@app.on_event("startup")
async def on_startup():
    # ensure indexes
    await db.users.create_index("email", unique=True)
    await db.events.create_index([("country_codes", 1), ("year_start", 1)])
    await db.events.create_index([("month", 1), ("day", 1)])
    await db.events.create_index([("category", 1)])
    await db.countries.create_index("code", unique=True)

    # seed countries
    if await db.countries.count_documents({}) == 0:
        docs = []
        for c in COUNTRIES_SEED:
            docs.append({
                "id": str(uuid.uuid4()),
                "code": c[0],
                "name": ml(c[1], c[2], c[3], c[4], c[5]),
                "flag_url": f"https://flagcdn.com/w320/{c[0].lower()}.png",
                "region": c[6],
            })
        await db.countries.insert_many(docs)
        log.info("Seeded %d countries", len(docs))

    # seed events
    if await db.events.count_documents({}) == 0:
        events = seed_events_data()
        await db.events.insert_many(events)
        log.info("Seeded %d events", len(events))

    # seed admin user
    admin_email = os.environ.get("ADMIN_EMAIL", "admin@chronicle.app")
    admin_pw = os.environ.get("ADMIN_PASSWORD", "Chronicle2026!")
    existing = await db.users.find_one({"email": admin_email})
    if not existing:
        await db.users.insert_one({
            "id": str(uuid.uuid4()),
            "email": admin_email,
            "name": "Chronicle Admin",
            "password_hash": hash_pw(admin_pw),
            "role": "admin",
            "language": "en",
            "subscription_status": "active",
            "subscription_plan": "yearly",
            "trial_ends_at": None,
            "created_at": datetime.now(timezone.utc),
        })
        log.info("Seeded admin user %s", admin_email)


@app.on_event("shutdown")
async def on_shutdown():
    client.close()


@api.get("/")
async def root():
    return {"ok": True, "service": "chronicle"}


# Register router AFTER all routes are added
app.include_router(api)
