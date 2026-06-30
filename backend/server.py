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
    # Ensure comments_count is present (None means: compute lazily client-side if missing)
    if "comments_count" not in e:
        e["comments_count"] = 0
    return e


async def attach_comment_counts(events: List[dict]) -> List[dict]:
    if not events:
        return events
    ids = [e["id"] for e in events]
    pipeline = [
        {"$match": {"event_id": {"$in": ids}}},
        {"$group": {"_id": "$event_id", "n": {"$sum": 1}}},
    ]
    counts: Dict[str, int] = {}
    async for row in db.comments.aggregate(pipeline):
        counts[row["_id"]] = row["n"]
    for ev in events:
        ev["comments_count"] = counts.get(ev["id"], 0)
    return events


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
    sort: Optional[str] = "asc",  # asc | desc | random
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
    if sort == "random":
        # Use aggregation $sample for random feed
        rows = await db.events.aggregate([
            {"$match": query},
            {"$sample": {"size": limit}},
            {"$project": {"_id": 0}},
        ]).to_list(limit)
    else:
        direction = -1 if sort == "desc" else 1
        rows = await db.events.find(query, {"_id": 0}).sort("year_start", direction).skip(skip).limit(limit).to_list(limit)
    premium = is_premium_user(u)
    events = [public_event(r, premium) for r in rows]
    return await attach_comment_counts(events)


@api.get("/events/on-this-day")
async def on_this_day(u: Optional[dict] = Depends(get_current_user)):
    now = datetime.now(timezone.utc)
    rows = await db.events.find({"month": now.month, "day": now.day}, {"_id": 0}).to_list(50)
    if not rows:
        # fallback: any event with matching month
        rows = await db.events.find({"month": now.month}, {"_id": 0}).limit(10).to_list(10)
    premium = is_premium_user(u)
    events = [public_event(r, premium) for r in rows]
    return await attach_comment_counts(events)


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
    # ===== Expansion to 195 countries =====
    ("AF", "Afghanistan", "أفغانستان", "Afghanistan", "Afganistán", "Afeganistão", "Asia"),
    ("AL", "Albania", "ألبانيا", "Albanie", "Albania", "Albânia", "Europe"),
    ("AD", "Andorra", "أندورا", "Andorre", "Andorra", "Andorra", "Europe"),
    ("AO", "Angola", "أنغولا", "Angola", "Angola", "Angola", "Africa"),
    ("AM", "Armenia", "أرمينيا", "Arménie", "Armenia", "Armênia", "Asia"),
    ("AZ", "Azerbaijan", "أذربيجان", "Azerbaïdjan", "Azerbaiyán", "Azerbaijão", "Asia"),
    ("BS", "Bahamas", "البهاما", "Bahamas", "Bahamas", "Bahamas", "Americas"),
    ("BH", "Bahrain", "البحرين", "Bahreïn", "Baréin", "Bahrein", "Asia"),
    ("BD", "Bangladesh", "بنغلاديش", "Bangladesh", "Bangladés", "Bangladesh", "Asia"),
    ("BB", "Barbados", "بربادوس", "Barbade", "Barbados", "Barbados", "Americas"),
    ("BY", "Belarus", "بيلاروسيا", "Biélorussie", "Bielorrusia", "Bielorrússia", "Europe"),
    ("BZ", "Belize", "بليز", "Belize", "Belice", "Belize", "Americas"),
    ("BJ", "Benin", "بنين", "Bénin", "Benín", "Benim", "Africa"),
    ("BT", "Bhutan", "بوتان", "Bhoutan", "Bután", "Butão", "Asia"),
    ("BO", "Bolivia", "بوليفيا", "Bolivie", "Bolivia", "Bolívia", "Americas"),
    ("BA", "Bosnia and Herzegovina", "البوسنة والهرسك", "Bosnie", "Bosnia", "Bósnia", "Europe"),
    ("BW", "Botswana", "بوتسوانا", "Botswana", "Botsuana", "Botsuana", "Africa"),
    ("BN", "Brunei", "بروناي", "Brunei", "Brunéi", "Brunei", "Asia"),
    ("BF", "Burkina Faso", "بوركينا فاسو", "Burkina Faso", "Burkina Faso", "Burkina Faso", "Africa"),
    ("BI", "Burundi", "بوروندي", "Burundi", "Burundi", "Burundi", "Africa"),
    ("KH", "Cambodia", "كمبوديا", "Cambodge", "Camboya", "Camboja", "Asia"),
    ("CM", "Cameroon", "الكاميرون", "Cameroun", "Camerún", "Camarões", "Africa"),
    ("CV", "Cape Verde", "الرأس الأخضر", "Cap-Vert", "Cabo Verde", "Cabo Verde", "Africa"),
    ("CF", "Central African Republic", "إفريقيا الوسطى", "Centrafrique", "Centroáfrica", "Centro-África", "Africa"),
    ("TD", "Chad", "تشاد", "Tchad", "Chad", "Chade", "Africa"),
    ("KM", "Comoros", "جزر القمر", "Comores", "Comoras", "Comores", "Africa"),
    ("CG", "Congo (Brazzaville)", "الكونغو", "Congo", "Congo", "Congo", "Africa"),
    ("CD", "DR Congo", "الكونغو الديمقراطية", "RD Congo", "RD Congo", "RD Congo", "Africa"),
    ("CR", "Costa Rica", "كوستاريكا", "Costa Rica", "Costa Rica", "Costa Rica", "Americas"),
    ("CI", "Côte d'Ivoire", "ساحل العاج", "Côte d'Ivoire", "Costa de Marfil", "Costa do Marfim", "Africa"),
    ("HR", "Croatia", "كرواتيا", "Croatie", "Croacia", "Croácia", "Europe"),
    ("CU", "Cuba", "كوبا", "Cuba", "Cuba", "Cuba", "Americas"),
    ("CY", "Cyprus", "قبرص", "Chypre", "Chipre", "Chipre", "Europe"),
    ("DJ", "Djibouti", "جيبوتي", "Djibouti", "Yibuti", "Djibuti", "Africa"),
    ("DM", "Dominica", "دومينيكا", "Dominique", "Dominica", "Dominica", "Americas"),
    ("DO", "Dominican Republic", "الدومينيكان", "République dominicaine", "Dominicana", "Dominicana", "Americas"),
    ("EC", "Ecuador", "الإكوادور", "Équateur", "Ecuador", "Equador", "Americas"),
    ("SV", "El Salvador", "السلفادور", "Salvador", "El Salvador", "El Salvador", "Americas"),
    ("GQ", "Equatorial Guinea", "غينيا الاستوائية", "Guinée équatoriale", "Guinea Ecuatorial", "Guiné Equatorial", "Africa"),
    ("ER", "Eritrea", "إريتريا", "Érythrée", "Eritrea", "Eritreia", "Africa"),
    ("EE", "Estonia", "إستونيا", "Estonie", "Estonia", "Estônia", "Europe"),
    ("SZ", "Eswatini", "إسواتيني", "Eswatini", "Esuatini", "Essuatíni", "Africa"),
    ("FJ", "Fiji", "فيجي", "Fidji", "Fiyi", "Fiji", "Oceania"),
    ("GA", "Gabon", "الغابون", "Gabon", "Gabón", "Gabão", "Africa"),
    ("GM", "Gambia", "غامبيا", "Gambie", "Gambia", "Gâmbia", "Africa"),
    ("GE", "Georgia", "جورجيا", "Géorgie", "Georgia", "Geórgia", "Asia"),
    ("GH", "Ghana", "غانا", "Ghana", "Ghana", "Gana", "Africa"),
    ("GD", "Grenada", "غرينادا", "Grenade", "Granada", "Granada", "Americas"),
    ("GT", "Guatemala", "غواتيمالا", "Guatemala", "Guatemala", "Guatemala", "Americas"),
    ("GN", "Guinea", "غينيا", "Guinée", "Guinea", "Guiné", "Africa"),
    ("GW", "Guinea-Bissau", "غينيا بيساو", "Guinée-Bissau", "Guinea-Bisáu", "Guiné-Bissau", "Africa"),
    ("GY", "Guyana", "غيانا", "Guyana", "Guyana", "Guiana", "Americas"),
    ("HT", "Haiti", "هايتي", "Haïti", "Haití", "Haiti", "Americas"),
    ("HN", "Honduras", "هندوراس", "Honduras", "Honduras", "Honduras", "Americas"),
    ("IS", "Iceland", "آيسلندا", "Islande", "Islandia", "Islândia", "Europe"),
    ("JM", "Jamaica", "جامايكا", "Jamaïque", "Jamaica", "Jamaica", "Americas"),
    ("KZ", "Kazakhstan", "كازاخستان", "Kazakhstan", "Kazajistán", "Cazaquistão", "Asia"),
    ("KI", "Kiribati", "كيريباتي", "Kiribati", "Kiribati", "Quiribati", "Oceania"),
    ("XK", "Kosovo", "كوسوفو", "Kosovo", "Kosovo", "Kosovo", "Europe"),
    ("KG", "Kyrgyzstan", "قيرغيزستان", "Kirghizistan", "Kirguistán", "Quirguistão", "Asia"),
    ("LA", "Laos", "لاوس", "Laos", "Laos", "Laos", "Asia"),
    ("LV", "Latvia", "لاتفيا", "Lettonie", "Letonia", "Letônia", "Europe"),
    ("LS", "Lesotho", "ليسوتو", "Lesotho", "Lesoto", "Lesoto", "Africa"),
    ("LR", "Liberia", "ليبيريا", "Libéria", "Liberia", "Libéria", "Africa"),
    ("LI", "Liechtenstein", "ليختنشتاين", "Liechtenstein", "Liechtenstein", "Listenstaine", "Europe"),
    ("LT", "Lithuania", "ليتوانيا", "Lituanie", "Lituania", "Lituânia", "Europe"),
    ("LU", "Luxembourg", "لوكسمبورغ", "Luxembourg", "Luxemburgo", "Luxemburgo", "Europe"),
    ("MG", "Madagascar", "مدغشقر", "Madagascar", "Madagascar", "Madagáscar", "Africa"),
    ("MW", "Malawi", "ملاوي", "Malawi", "Malaui", "Maláui", "Africa"),
    ("MY", "Malaysia", "ماليزيا", "Malaisie", "Malasia", "Malásia", "Asia"),
    ("MV", "Maldives", "المالديف", "Maldives", "Maldivas", "Maldivas", "Asia"),
    ("ML", "Mali", "مالي", "Mali", "Malí", "Mali", "Africa"),
    ("MT", "Malta", "مالطا", "Malte", "Malta", "Malta", "Europe"),
    ("MH", "Marshall Islands", "جزر مارشال", "Marshall", "Islas Marshall", "Marshall", "Oceania"),
    ("MR", "Mauritania", "موريتانيا", "Mauritanie", "Mauritania", "Mauritânia", "Africa"),
    ("MU", "Mauritius", "موريشيوس", "Maurice", "Mauricio", "Maurício", "Africa"),
    ("FM", "Micronesia", "ميكرونيزيا", "Micronésie", "Micronesia", "Micronésia", "Oceania"),
    ("MD", "Moldova", "مولدوفا", "Moldavie", "Moldavia", "Moldávia", "Europe"),
    ("MC", "Monaco", "موناكو", "Monaco", "Mónaco", "Mônaco", "Europe"),
    ("MN", "Mongolia", "منغوليا", "Mongolie", "Mongolia", "Mongólia", "Asia"),
    ("ME", "Montenegro", "الجبل الأسود", "Monténégro", "Montenegro", "Montenegro", "Europe"),
    ("MZ", "Mozambique", "موزمبيق", "Mozambique", "Mozambique", "Moçambique", "Africa"),
    ("MM", "Myanmar", "ميانمار", "Myanmar", "Birmania", "Mianmar", "Asia"),
    ("NA", "Namibia", "ناميبيا", "Namibie", "Namibia", "Namíbia", "Africa"),
    ("NR", "Nauru", "ناورو", "Nauru", "Nauru", "Nauru", "Oceania"),
    ("NP", "Nepal", "نيبال", "Népal", "Nepal", "Nepal", "Asia"),
    ("NI", "Nicaragua", "نيكاراغوا", "Nicaragua", "Nicaragua", "Nicarágua", "Americas"),
    ("NE", "Niger", "النيجر", "Niger", "Níger", "Níger", "Africa"),
    ("MK", "North Macedonia", "مقدونيا الشمالية", "Macédoine du Nord", "Macedonia del Norte", "Macedônia do Norte", "Europe"),
    ("OM", "Oman", "عُمان", "Oman", "Omán", "Omã", "Asia"),
    ("PW", "Palau", "بالاو", "Palaos", "Palaos", "Palau", "Oceania"),
    ("PA", "Panama", "بنما", "Panama", "Panamá", "Panamá", "Americas"),
    ("PG", "Papua New Guinea", "بابوا غينيا الجديدة", "Papouasie", "Papúa", "Papua-Nova Guiné", "Oceania"),
    ("PY", "Paraguay", "باراغواي", "Paraguay", "Paraguay", "Paraguai", "Americas"),
    ("PR", "Puerto Rico", "بورتوريكو", "Porto Rico", "Puerto Rico", "Porto Rico", "Americas"),
    ("RW", "Rwanda", "رواندا", "Rwanda", "Ruanda", "Ruanda", "Africa"),
    ("KN", "Saint Kitts and Nevis", "سانت كيتس", "Saint-Kitts", "San Cristóbal", "São Cristóvão", "Americas"),
    ("LC", "Saint Lucia", "سانت لوسيا", "Sainte-Lucie", "Santa Lucía", "Santa Lúcia", "Americas"),
    ("VC", "Saint Vincent", "سانت فينسنت", "Saint-Vincent", "San Vicente", "São Vicente", "Americas"),
    ("WS", "Samoa", "ساموا", "Samoa", "Samoa", "Samoa", "Oceania"),
    ("SM", "San Marino", "سان مارينو", "Saint-Marin", "San Marino", "San Marino", "Europe"),
    ("ST", "São Tomé and Príncipe", "ساو تومي", "São Tomé", "Santo Tomé", "São Tomé", "Africa"),
    ("SN", "Senegal", "السنغال", "Sénégal", "Senegal", "Senegal", "Africa"),
    ("SC", "Seychelles", "سيشل", "Seychelles", "Seychelles", "Seicheles", "Africa"),
    ("SL", "Sierra Leone", "سيراليون", "Sierra Leone", "Sierra Leona", "Serra Leoa", "Africa"),
    ("SG", "Singapore", "سنغافورة", "Singapour", "Singapur", "Singapura", "Asia"),
    ("SK", "Slovakia", "سلوفاكيا", "Slovaquie", "Eslovaquia", "Eslováquia", "Europe"),
    ("SI", "Slovenia", "سلوفينيا", "Slovénie", "Eslovenia", "Eslovênia", "Europe"),
    ("SB", "Solomon Islands", "جزر سليمان", "Salomon", "Salomón", "Salomão", "Oceania"),
    ("SO", "Somalia", "الصومال", "Somalie", "Somalia", "Somália", "Africa"),
    ("SS", "South Sudan", "جنوب السودان", "Soudan du Sud", "Sudán del Sur", "Sudão do Sul", "Africa"),
    ("LK", "Sri Lanka", "سريلانكا", "Sri Lanka", "Sri Lanka", "Sri Lanka", "Asia"),
    ("SR", "Suriname", "سورينام", "Suriname", "Surinam", "Suriname", "Americas"),
    ("TJ", "Tajikistan", "طاجيكستان", "Tadjikistan", "Tayikistán", "Tadjiquistão", "Asia"),
    ("TZ", "Tanzania", "تنزانيا", "Tanzanie", "Tanzania", "Tanzânia", "Africa"),
    ("TL", "Timor-Leste", "تيمور الشرقية", "Timor", "Timor", "Timor-Leste", "Asia"),
    ("TG", "Togo", "توغو", "Togo", "Togo", "Togo", "Africa"),
    ("TO", "Tonga", "تونغا", "Tonga", "Tonga", "Tonga", "Oceania"),
    ("TT", "Trinidad and Tobago", "ترينيداد", "Trinité", "Trinidad", "Trinidad", "Americas"),
    ("TM", "Turkmenistan", "تركمانستان", "Turkménistan", "Turkmenistán", "Turcomenistão", "Asia"),
    ("TV", "Tuvalu", "توفالو", "Tuvalu", "Tuvalu", "Tuvalu", "Oceania"),
    ("UG", "Uganda", "أوغندا", "Ouganda", "Uganda", "Uganda", "Africa"),
    ("UY", "Uruguay", "الأوروغواي", "Uruguay", "Uruguay", "Uruguai", "Americas"),
    ("UZ", "Uzbekistan", "أوزبكستان", "Ouzbékistan", "Uzbekistán", "Uzbequistão", "Asia"),
    ("VU", "Vanuatu", "فانواتو", "Vanuatu", "Vanuatu", "Vanuatu", "Oceania"),
    ("VA", "Vatican City", "الفاتيكان", "Vatican", "Vaticano", "Vaticano", "Europe"),
    ("VE", "Venezuela", "فنزويلا", "Venezuela", "Venezuela", "Venezuela", "Americas"),
    ("ZM", "Zambia", "زامبيا", "Zambie", "Zambia", "Zâmbia", "Africa"),
    ("ZW", "Zimbabwe", "زيمبابوي", "Zimbabwe", "Zimbabue", "Zimbábue", "Africa"),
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

    # ===========================================================
    # GEOLOGICAL PERIODS — Precambrian (Hadean / Archean / Proterozoic)
    # ===========================================================
    add("Hadean Eon — Earth's birth", "دهر الهَدِيَّان — ولادة الأرض",
        "Molten planet forms from solar nebula debris.",
        "كوكب منصهر يتشكل من حطام السديم الشمسي.",
        "From 4.6 to 4 billion years ago, the Hadean Eon saw Earth coalesce from dust and rock. Its surface was a sea of magma; the Moon was born from the Theia impact; no life was possible.",
        "من 4.6 إلى 4 مليارات سنة، تكونت الأرض في دهر الهديان من الغبار والصخور. كانت السطح بحراً من الحمم، وتشكل القمر من اصطدام ثيا، ولم تكن الحياة ممكنة.",
        "history", "prehistoric", [], -4_600_000_000, -4_000_000_000, None, None,
        "Hadean Eon — 4.6 to 4 Bya", "", True)

    add("Archean Eon — First Life", "الدهر السحيق — الحياة الأولى",
        "First single-celled microbes; Earth cools.",
        "أولى الميكروبات وحيدة الخلية؛ الأرض تبرد.",
        "From 4 to 2.5 billion years ago, Earth's crust solidified, oceans formed, and the earliest prokaryotic life appeared in deep-sea vents and shallow pools.",
        "بين 4 و2.5 مليار سنة، صلبت قشرة الأرض، وتكونت المحيطات، وظهرت أولى الكائنات بدائية النواة في الفوهات الحرارية وبرك المياه.",
        "history", "prehistoric", [], -4_000_000_000, -2_500_000_000, None, None,
        "Archean Eon — 4 to 2.5 Bya", "", True)

    add("Proterozoic Eon — Oxygen and complex cells", "دهر الطلائع — الأكسجين والخلايا المعقدة",
        "Cyanobacteria oxygenate the atmosphere.",
        "البكتيريا الزرقاء تُؤكسج الغلاف الجوي.",
        "From 2.5 billion to 538 million years ago, photosynthetic cyanobacteria triggered the Great Oxidation Event. Eukaryotic cells evolved and complex multicellular life began to appear.",
        "بين 2.5 مليار و538 مليون سنة، أحدثت البكتيريا الزرقاء التأكسد العظيم، وتطورت الخلايا حقيقية النواة، وبدأت الحياة متعددة الخلايا.",
        "history", "prehistoric", [], -2_500_000_000, -538_000_000, None, None,
        "Proterozoic Eon — 2.5 Bya to 538 Mya", "", True)

    # ===========================================================
    # Phanerozoic — Paleozoic Era
    # ===========================================================
    add("Cambrian Period — Cambrian Explosion", "العصر الكمبري — الانفجار الكمبري",
        "Most major animal phyla appear suddenly.",
        "ظهور معظم شعب الحيوان فجأة.",
        "From 538 to 485 mya, the Cambrian saw an unprecedented diversification: trilobites, brachiopods, the first chordates. Hard shells appeared and predator-prey relationships took shape.",
        "بين 538 و485 مليون سنة، شهد الكمبري تنوعاً غير مسبوق: ثلاثيات الفصوص، العضديات، أوائل الحبليات. ظهرت الأصداف الصلبة وعلاقات الافتراس.",
        "history", "prehistoric", [], -538_000_000, -485_000_000, None, None,
        "Cambrian Period — 538-485 Mya (Paleozoic)", "", True)

    add("Ordovician Period — Marine invertebrates dominate", "العصر الأوردوفيشي — سيادة اللافقاريات البحرية",
        "First land plants emerge.",
        "ظهور النباتات الأرضية الأولى.",
        "From 485 to 444 mya, marine invertebrates flourished. The first non-vascular land plants appeared. The Ordovician ended with a mass extinction, the second largest in Earth history.",
        "بين 485 و444 مليون سنة، ازدهرت اللافقاريات البحرية، وظهرت أولى النباتات الأرضية. وانتهى بانقراض جماعي ثانٍ أكبر في تاريخ الأرض.",
        "history", "prehistoric", [], -485_000_000, -444_000_000, None, None,
        "Ordovician Period — 485-444 Mya (Paleozoic)", "", True)

    add("Silurian Period — Jawed fish & vascular plants", "العصر السيلوري — الأسماك ذات الفكوك",
        "First jawed fish and vascular land plants.",
        "ظهور الأسماك الفكية والنباتات الوعائية.",
        "From 444 to 419 mya, jawed fish (Gnathostomata) emerged and vascular plants colonized continents, building the first terrestrial ecosystems.",
        "بين 444 و419 مليون سنة، ظهرت الأسماك ذات الفكوك، واستوطنت النباتات الوعائية القارات، وبدأت الأنظمة البيئية البرية الأولى.",
        "history", "prehistoric", [], -444_000_000, -419_000_000, None, None,
        "Silurian Period — 444-419 Mya (Paleozoic)", "", True)

    add("Devonian Period — Age of Fishes", "العصر الديفوني — عصر الأسماك",
        "Fish dominate; first amphibians and insects.",
        "سيادة الأسماك وظهور البرمائيات والحشرات.",
        "From 419 to 359 mya, the Devonian was the 'Age of Fishes'. The first amphibians crawled onto land, and forests appeared. A late mass extinction wiped out 70% of species.",
        "بين 419 و359 مليون سنة، ساد الديفوني الأسماك. زحفت أولى البرمائيات إلى اليابسة، وظهرت الغابات. أنهى الفترة انقراض جماعي قضى على 70% من الأنواع.",
        "history", "prehistoric", [], -419_000_000, -359_000_000, None, None,
        "Devonian Period — 419-359 Mya (Paleozoic)", "", True)

    add("Carboniferous Period — Coal forests", "العصر الفحمي — غابات الفحم",
        "Giant forests and first reptiles.",
        "غابات عملاقة وأولى الزواحف.",
        "From 359 to 299 mya, vast equatorial swamp forests of giant ferns and clubmosses laid down today's coal deposits. The first reptiles evolved, escaping water-dependence.",
        "بين 359 و299 مليون سنة، نمت غابات استوائية ضخمة من السراخس والحزازيات، تكونت منها مكامن الفحم. وتطورت أولى الزواحف بعيداً عن الماء.",
        "history", "prehistoric", [], -359_000_000, -299_000_000, None, None,
        "Carboniferous Period — 359-299 Mya (Paleozoic)", "", True)

    add("Permian Period — End of Paleozoic", "العصر البرمي — نهاية حقبة الحياة القديمة",
        "Greatest mass extinction in Earth history.",
        "أعظم انقراض جماعي في تاريخ الأرض.",
        "From 299 to 252 mya, Pangaea formed. The Permian ended in the catastrophic Permian-Triassic extinction ('the Great Dying'), eliminating 96% of marine species and 70% of land vertebrates.",
        "بين 299 و252 مليون سنة، تكونت بانجيا. وانتهى البرمي بانقراض البرمي-الترياسي الكارثي الذي قضى على 96% من الأنواع البحرية و70% من الفقاريات البرية.",
        "history", "prehistoric", [], -299_000_000, -252_000_000, None, None,
        "Permian Period — 299-252 Mya (Paleozoic)", "", True)

    # ----- Mesozoic Era -----
    add("Triassic Period — First mammals & dinosaurs", "العصر الترياسي — أولى الثدييات والديناصورات",
        "First true mammals and dinosaurs appear.",
        "ظهور أولى الثدييات والديناصورات.",
        "From 252 to 201 mya, the Triassic recovered from the Great Dying. Pangaea began to break up. The first true mammals and dinosaurs appeared on land.",
        "بين 252 و201 مليون سنة، تعافى الترياسي من الانقراض العظيم. وبدأت بانجيا في التفكك، وظهرت أولى الثدييات والديناصورات.",
        "history", "prehistoric", [], -252_000_000, -201_000_000, None, None,
        "Triassic Period — 252-201 Mya (Mesozoic)", "", True)

    add("Jurassic Period — Golden age of dinosaurs", "العصر الجوراسي — العصر الذهبي للديناصورات",
        "Dinosaurs dominate; first birds.",
        "الديناصورات تسود وأولى الطيور.",
        "From 201 to 145 mya, dinosaurs dominated the Jurassic landscape. Brachiosaurus, Allosaurus, and Stegosaurus thrived. Archaeopteryx — the first bird — took to the skies.",
        "بين 201 و145 مليون سنة، سادت الديناصورات الجوراسي. ازدهرت البراكيوصور والألوصور والستيغوصور. وحلق أركيوبتركس — أول طائر — في السماء.",
        "history", "prehistoric", [], -201_000_000, -145_000_000, None, None,
        "Jurassic Period — 201-145 Mya (Mesozoic)", "", True)

    add("Cretaceous Period — Flowering plants & K-Pg", "العصر الطباشيري — النباتات الزهرية والكارثة",
        "Flowering plants spread; dinosaur extinction.",
        "انتشار النباتات الزهرية وانقراض الديناصورات.",
        "From 145 to 66 mya, flowering plants (angiosperms) revolutionized ecosystems. T. rex and Triceratops appeared. The Cretaceous ended with the Chicxulub impact and the K-Pg extinction.",
        "بين 145 و66 مليون سنة، أحدثت النباتات الزهرية ثورة. وظهر التيرانوصور والترايسيراتوبس. وانتهى الطباشيري باصطدام تشيكشولوب وانقراض K-Pg.",
        "history", "prehistoric", ["MX"], -145_000_000, -66_000_000, None, None,
        "Cretaceous Period — 145-66 Mya (Mesozoic)", "", True)

    # ----- Cenozoic Era -----
    add("Paleogene Period — Age of Mammals", "العصر الباليوجيني — عصر الثدييات",
        "Mammals diversify into vacated niches.",
        "تنوع الثدييات في الأماكن البيئية الشاغرة.",
        "From 66 to 23 mya, after the dinosaur extinction, mammals diversified explosively. Whales returned to the sea, primates emerged, and grasses spread.",
        "بين 66 و23 مليون سنة، بعد انقراض الديناصورات، تنوعت الثدييات بشكل انفجاري. عادت الحيتان إلى البحر، وظهرت الرئيسيات، وانتشرت الأعشاب.",
        "history", "prehistoric", [], -66_000_000, -23_000_000, None, None,
        "Paleogene Period — 66-23 Mya (Cenozoic)", "", True)

    add("Neogene Period — Apes and modern continents", "العصر النيوجيني — القردة العليا والقارات الحديثة",
        "Great apes emerge; continents near modern shape.",
        "ظهور القردة العليا واقتراب القارات من شكلها الحديث.",
        "From 23 to 2.6 mya, great apes emerged in Africa, climate cooled, and continents reached near-modern positions. The first hominins appeared in the late Neogene.",
        "بين 23 و2.6 مليون سنة، ظهرت القردة العليا في أفريقيا، وبرد المناخ، ووصلت القارات إلى مواقعها الحديثة. وظهر أوائل أشباه البشر في أواخره.",
        "history", "prehistoric", [], -23_000_000, -2_600_000, None, None,
        "Neogene Period — 23-2.6 Mya (Cenozoic)", "", True)

    add("Quaternary Period — Ice ages and humans", "العصر الرباعي — العصور الجليدية والإنسان",
        "Ice ages; rise of Homo sapiens.",
        "العصور الجليدية وصعود الإنسان العاقل.",
        "From 2.6 mya to today, the Quaternary saw cycles of glaciation. Homo sapiens emerged ~300 kya, built civilizations in the warmer Holocene, and now define a proposed Anthropocene.",
        "من 2.6 مليون سنة حتى اليوم، شهد الرباعي دورات جليدية. ظهر الإنسان العاقل قبل ~300 ألف سنة، وبنى الحضارة في الهولوسين الدافئ، وأصبح يُعرف عصرنا بـ'الأنثروبوسين'.",
        "history", "prehistoric", [], -2_600_000, None, None, None,
        "Quaternary Period — 2.6 Mya to today (Cenozoic)", "", True)

    # ===========================================================
    # PROPHETS — Quranic order with kinship & era
    # ===========================================================
    add("Prophet Sheth (Seth)", "النبي شيث عليه السلام",
        "Son and successor of Adam.",
        "ابن آدم ووصيّه في النبوة.",
        "Sheth was the third son of Adam, born after the death of Abel. Lived ~912 years. Regarded as his father's heir in prophecy and the ancestor of the righteous line leading to Noah.",
        "شيث ثالث أبناء آدم وُلد بعد موت هابيل. عاش نحو 912 سنة، وأخذ النبوة عن أبيه، وهو جدّ السلالة الصالحة حتى نوح.",
        "figure", "ancient", [], -9000, -8000, None, None, "Pre-flood era", "", True)

    add("Prophet Idris (Enoch)", "النبي إدريس عليه السلام",
        "Fourth or fifth descendant of Adam through Sheth.",
        "من ذرية شيث (الحفيد الرابع أو الخامس لآدم).",
        "Idris (Enoch) lived 865 years before being raised by God. He is credited in tradition with writing, sewing clothes, and reading the stars. Quran 19:56-57 honors him as a man of truth.",
        "عاش إدريس 865 سنة قبل رفعه. يُنسب إليه في التراث: الكتابة والخياطة وعلم النجوم. كرّمه القرآن في مريم 56-57 بأنه صدّيق.",
        "figure", "ancient", [], -8500, -7500, None, None, "Before Noah", "", True)

    add("Prophet Hud", "النبي هود عليه السلام",
        "Sent to the people of 'Aad in Al-Ahqaf.",
        "أُرسل إلى قوم عاد في الأحقاف.",
        "Hud, from the lineage of Sam ibn Nuh, lived ~464 years and was sent to the giant tribe of 'Aad in Al-Ahqaf (southern Arabia). They rejected him and were destroyed by a furious wind.",
        "هود من ذرية سام بن نوح، عاش نحو 464 سنة، وأُرسل إلى قبيلة عاد العملاقة في الأحقاف جنوب الجزيرة. كذّبوه فأهلكتهم ريح صرصر.",
        "figure", "ancient", ["YE", "SA"], -2500, -2000, None, None, "After Noah (Al-Ahqaf)", "", True)

    add("Prophet Saleh", "النبي صالح عليه السلام",
        "Sent to Thamud at Al-Hijr.",
        "أُرسل إلى ثمود في الحجر.",
        "Saleh, from the lineage of Sam ibn Nuh, was sent to the people of Thamud at Al-Hijr (Mada'in Saleh). His she-camel sign was hamstrung; Thamud were destroyed by the Saiha (thunderous blast).",
        "صالح من ذرية سام بن نوح، أُرسل إلى ثمود في الحجر (مدائن صالح). عقروا ناقته فأهلكتهم الصيحة.",
        "figure", "ancient", ["SA"], -2200, -2000, None, None, "After 'Aad (Al-Hijr)", "", True)

    add("Prophet Lut (Lot)", "النبي لوط عليه السلام",
        "Nephew of Abraham; sent to Sodom and Gomorrah.",
        "ابن أخي إبراهيم وأُرسل إلى سدوم وعمورة.",
        "Lut was the son of Abraham's brother Haran. He migrated with Abraham, then was sent to Sodom and Gomorrah. The cities were overturned for their immorality; Lut and his family were saved.",
        "لوط ابن أخي إبراهيم (هاران)، هاجر معه، ثم أُرسل إلى سدوم وعمورة. قُلبت قراهم بسبب الفاحشة، ونجا لوط وأهله.",
        "figure", "ancient", ["JO", "PS"], -1900, -1700, None, None, "Same era as Abraham", "", True)

    add("Prophet Ismail (Ishmael)", "النبي إسماعيل عليه السلام",
        "First-born of Abraham; ancestor of the Arabs.",
        "ابن إبراهيم البكر وجد العرب.",
        "Ismail (137 years), son of Abraham and Hagar, was settled by his father in Mecca where they together rebuilt the Kaaba. From his lineage descended the Arabs and Prophet Muhammad ﷺ.",
        "إسماعيل (137 سنة) ابن إبراهيم وهاجر، أسكنه أبوه مكة، وبنيا الكعبة معاً. ومن نسله جاء العرب والنبي محمد ﷺ.",
        "figure", "ancient", ["SA"], -1900, -1763, None, None, "c. 1900-1763 BC (Mecca)", "", True)

    add("Prophet Ishaq (Isaac)", "النبي إسحاق عليه السلام",
        "Second son of Abraham, born of Sarah.",
        "ابن إبراهيم الثاني من سارة.",
        "Ishaq (180 years), the long-promised son of Abraham and Sarah, was the contemporary of his half-brother Ismail. He fathered Yaqub (Israel), from whom descended the Israelite prophets.",
        "إسحاق (180 سنة) ابن إبراهيم وسارة المُبشَّر به، عاصر أخاه إسماعيل، وأنجب يعقوب (إسرائيل) ومنه أنبياء بني إسرائيل.",
        "figure", "ancient", ["PS", "IL"], -1800, -1620, None, None, "c. 1800-1620 BC", "", True)

    add("Prophet Yaqub (Jacob / Israel)", "النبي يعقوب (إسرائيل) عليه السلام",
        "Son of Ishaq; father of the twelve tribes.",
        "ابن إسحاق وأبو الأسباط الاثني عشر.",
        "Yaqub (147 years), grandson of Abraham, was renamed Israel. He fathered twelve sons — the patriarchs of the twelve tribes of Israel — and reunited with Yusuf in Egypt before his death.",
        "يعقوب (147 سنة) حفيد إبراهيم، لُقّب بـ'إسرائيل'. أنجب 12 ابناً (الأسباط)، والتقى بيوسف في مصر قبل وفاته.",
        "figure", "ancient", ["PS", "EG"], -1750, -1600, None, None, "c. 1750-1600 BC", "", True)

    add("Prophet Yusuf (Joseph)", "النبي يوسف عليه السلام",
        "Son of Yaqub; Vizier of Egypt.",
        "ابن يعقوب وعزيز مصر.",
        "Yusuf (110 years), favored son of Yaqub, was sold into Egyptian slavery, imprisoned, then raised to chief minister. His story (Sura Yusuf) is called 'the most beautiful of stories'.",
        "يوسف (110 سنوات) أحبّ أبناء يعقوب، بيع في مصر، وسُجن، ثم رُفع وزيراً. وقصته في سورة يوسف 'أحسن القصص'.",
        "figure", "ancient", ["EG", "PS"], -1700, -1590, None, None, "c. 1700-1590 BC (Hyksos Egypt)", "", True)

    add("Prophet Shuayb (Jethro)", "النبي شعيب عليه السلام",
        "Sent to the people of Madyan.",
        "أُرسل إلى أهل مدين.",
        "Shuayb, of the descendants of Abraham, was sent to the people of Madyan who cheated in trade. They rejected him and were destroyed by an earthquake and Saiha. He is sometimes identified with Moses' father-in-law Jethro.",
        "شعيب من ذرية إبراهيم، أُرسل إلى أهل مدين الذين طففوا الميزان. كذّبوه فأخذتهم الرجفة. وأحياناً يُعرَّف بحمي موسى.",
        "figure", "ancient", ["SA", "JO"], -1400, -1300, None, None, "Between Yusuf and Musa", "", True)

    add("Prophet Harun (Aaron)", "النبي هارون عليه السلام",
        "Elder brother and aide of Moses.",
        "الأخ الأكبر لموسى ومعينه.",
        "Harun (122 years), elder brother of Musa, was his eloquent spokesman before Pharaoh. He led Israel during Musa's 40 days on Sinai and died in the wilderness before his brother.",
        "هارون (122 سنة) أخو موسى الأكبر، نطق عنه أمام فرعون. تولى بني إسرائيل خلال غيبة موسى الأربعين على الطور، وتوفي في التيه قبله.",
        "figure", "ancient", ["EG", "SA"], -1320, -1198, None, None, "c. 1320-1198 BC", "", True)

    add("Yusha ibn Nun (Joshua)", "يوشع بن نون عليه السلام",
        "Servant of Moses; conqueror of Canaan.",
        "فتى موسى وفاتح أرض كنعان.",
        "Yusha (110 years) led the Israelites after Musa, crossed the Jordan, conquered Jericho and the Promised Land. Famous in tradition for the sun standing still during his battle.",
        "يوشع (110 سنوات) قاد بني إسرائيل بعد موسى، وعبر الأردن، وفتح أريحا وأرض الميعاد. اشتُهر بحبس الشمس له يوم القتال.",
        "figure", "ancient", ["PS", "JO"], -1300, -1190, None, None, "12th-13th c. BC (Jerusalem)", "", True)

    add("Prophet Ayyub (Job)", "النبي أيوب عليه السلام",
        "Symbol of patience through immense trial.",
        "رمز الصبر على البلاء.",
        "Ayyub (93 years), descendant of Isaac through Esau, lost his wealth, children, and health, yet remained steadfast. God restored him manyfold. His name became a proverb for patience.",
        "أيوب (93 سنة) من سلالة العيص بن إسحاق، فقد ماله وأبناءه وصحته فصبر، فأعاد الله إليه أضعاف ما فقد، فضُرب به المثل في الصبر.",
        "figure", "ancient", ["JO"], -1300, -1207, None, None, "Era of Israel's wandering", "", True)

    add("Dhul-Kifl", "ذو الكفل عليه السلام",
        "Said to be son of Ayyub; renowned for patience.",
        "قيل ابن أيوب واشتُهر بالصبر.",
        "Dhul-Kifl (whose name may be Bishr) is mentioned twice in the Quran among the patient prophets. Tradition identifies him as Ayyub's son who took up his father's mantle of patience.",
        "ذو الكفل (وقيل اسمه بشر) ذُكر مرتين في القرآن في الصابرين. ينسبه التراث إلى ابن أيوب الذي ورث صبر أبيه.",
        "figure", "ancient", ["JO", "IQ"], -1200, -1100, None, None, "After Ayyub", "", True)

    add("Prophet Dawud (David)", "النبي داود عليه السلام",
        "Prophet-king of Israel; slayer of Goliath.",
        "نبي وملك بني إسرائيل وقاتل جالوت.",
        "Dawud (70 years), of the tribe of Yahudha, killed Goliath as a youth and was anointed king. God gave him the Zabur (Psalms) and made iron pliable in his hand. His son Sulayman succeeded him.",
        "داود (70 سنة) من سبط يهوذا، قتل جالوت شاباً، وآتاه الله الملك وأنزل عليه الزبور وأَلانَ له الحديد. وخلفه ابنه سليمان.",
        "figure", "ancient", ["PS", "IL"], -1040, -970, None, None, "c. 1000 BC (Jerusalem)", "", True)

    add("Prophet Sulayman (Solomon)", "النبي سليمان عليه السلام",
        "Son of Dawud; ruler of jinn, wind, and beasts.",
        "ابن داود ومسخّر الجن والريح والوحش.",
        "Sulayman (53 years) inherited prophecy and kingdom from Dawud. God granted him command of jinn and wind, and a language with birds and ants. He built the Temple in Jerusalem and ruled with wisdom.",
        "سليمان (53 سنة) ورث النبوة والملك عن داود. سخر الله له الجن والريح، وعلمه منطق الطير والنمل، وبنى الهيكل في القدس وحكم بحكمة.",
        "figure", "ancient", ["PS", "IL", "YE"], -990, -931, None, None, "c. 960 BC (Jerusalem)", "", True)

    add("Prophet Ilyas (Elijah)", "النبي إلياس عليه السلام",
        "Sent to the people of Baalbek.",
        "أُرسل إلى أهل بعلبك.",
        "Ilyas, of the lineage of Harun, was sent to the people of Baalbek in Lebanon who worshipped the idol Baal. The Quran records his call to Tawhid and his rejection by his people.",
        "إلياس من سبط هارون، أُرسل إلى أهل بعلبك في لبنان الذين عبدوا بعلاً. ذكر القرآن دعوته للتوحيد ورفض قومه.",
        "figure", "ancient", ["LB"], -870, -820, None, None, "9th c. BC", "", True)

    add("Prophet Alyasa (Elisha)", "النبي اليسع عليه السلام",
        "Cousin and disciple of Ilyas.",
        "ابن عم إلياس وتلميذه.",
        "Alyasa succeeded Ilyas as prophet to the Israelites. The Quran mentions him alongside Ilyas, Yunus and Lut as guided ones (6:86).",
        "خلف اليسع إلياسَ نبياً لبني إسرائيل. ذكره القرآن مع إلياس ويونس ولوط من المهديين (الأنعام 86).",
        "figure", "ancient", ["LB", "SY"], -830, -790, None, None, "c. 830 BC", "", True)

    add("Prophet Yunus (Jonah)", "النبي يونس عليه السلام",
        "Sent to Nineveh; swallowed by the whale.",
        "أُرسل إلى نينوى وابتلعه الحوت.",
        "Yunus was sent to Nineveh (Iraq). When his people rejected him, he left in anger; swallowed by a great fish, he repented in its belly. Returning, he found his people had believed — the only nation whose entire faith was accepted.",
        "أُرسل يونس إلى نينوى بالعراق. لما كذّبوه غاضباً ركب السفينة فابتلعه الحوت، فدعا في بطنه. عاد فآمن قومه، وهم الأمة الوحيدة التي قُبل إيمانها كاملاً.",
        "figure", "ancient", ["IQ"], -800, -750, None, None, "c. 780 BC (Nineveh)", "", True)

    add("Prophet Zakariya (Zechariah)", "النبي زكريا عليه السلام",
        "Guardian of Mary; father of John.",
        "كافل مريم ووالد يحيى.",
        "Zakariya (~120-150 years), guardian of Maryam, was granted a son, Yahya, in his old age. The Quran records his secret prayer in the mihrab and the miracle of his speech-fast for three days.",
        "زكريا (~120-150 سنة) كافل مريم، رُزق يحيى في كبره. ذكر القرآن دعاءه في المحراب وآية إمساكه عن الكلام ثلاثة أيام.",
        "figure", "ancient", ["PS", "IL"], -100, 30, None, None, "1st c. BC - 1st c. CE", "", True)

    add("Prophet Yahya (John the Baptist)", "النبي يحيى عليه السلام",
        "Son of Zakariya; cousin of Jesus.",
        "ابن زكريا وابن خالة عيسى.",
        "Yahya, born miraculously to Zakariya, was a contemporary of Jesus, his maternal relative. He preached repentance, baptized Jesus, and was martyred. The Quran honors him as 'lord, chaste, and a prophet'.",
        "وُلد يحيى لزكريا معجزاً، وعاصر عيسى ابن خالته. دعا للتوبة وعمّد عيسى، واستُشهد. وصفه القرآن بسيداً وحصوراً ونبياً.",
        "figure", "ancient", ["PS", "IL"], -5, 30, None, None, "Lifetime of Jesus", "", True)

    # ===========================================================
    # GREEK FIGURES — military, philosophers, scientists, writers
    # ===========================================================
    add("Philip II of Macedon", "فيليب الثاني المقدوني",
        "Father of Alexander; unifier of Greece.",
        "والد الإسكندر وموحّد اليونان.",
        "Philip II (382-336 BC) transformed Macedon's army with the sarissa pike phalanx, unified the Greek city-states under the League of Corinth, and prepared the invasion of Persia his son Alexander would lead.",
        "فيليب الثاني (382-336 ق.م) طوّر جيش مقدونيا بكتيبة الساريسا الفلانكسية، ووحّد المدن اليونانية تحت رابطة كورنث، ومهّد لغزو فارس الذي قاده الإسكندر.",
        "figure", "ancient", ["GR"], -382, -336, None, None, "382-336 BC", "", True)

    add("Pericles", "بيريكليس",
        "Statesman of Athens' Golden Age.",
        "زعيم أثينا في عصرها الذهبي.",
        "Pericles (495-429 BC) led Athens at its democratic and cultural peak, commissioned the Parthenon, and led the city in the early years of the Peloponnesian War. His funeral oration is a masterpiece.",
        "بيريكليس (495-429 ق.م) قاد أثينا في ذروة ديمقراطيتها وثقافتها، وبنى البارثينون، وقاد المدينة في بداية حرب البيلوبونيز. خطبته الجنائزية تحفة.",
        "figure", "ancient", ["GR"], -495, -429, None, None, "495-429 BC", "", True)

    add("Leonidas I", "ليونيداس الأول",
        "King who led the 300 at Thermopylae.",
        "ملك إسبرطة الذي قاد الـ300 في الثرموبيلي.",
        "Leonidas I (540-480 BC) led 300 Spartans (with ~7000 allies) against Xerxes' vast Persian army at Thermopylae. He held the pass long enough for Greek forces to regroup, dying with his men.",
        "ليونيداس (540-480 ق.م) قاد 300 إسبرطي (و~7000 من الحلفاء) ضد جيش زيركسيس الفارسي في الثرموبيلي. ثبت بهم حتى انتظمت صفوف اليونان، ومات معهم.",
        "figure", "ancient", ["GR"], -540, -480, None, None, "540-480 BC", "", True)

    add("Themistocles", "ثيميستوكليس",
        "Architect of Greek naval victory at Salamis.",
        "مهندس النصر اليوناني في سالاميس.",
        "Themistocles (524-459 BC) built the Athenian trireme fleet, masterminded the decisive naval victory at Salamis in 480 BC, and fortified Athens with the Long Walls.",
        "ثيميستوكليس (524-459 ق.م) بنى أسطول أثينا، وقاد العقل المدبر للنصر البحري الحاسم في سالاميس 480 ق.م، وحصّن أثينا بالأسوار الطويلة.",
        "figure", "ancient", ["GR"], -524, -459, None, None, "524-459 BC", "", True)

    add("Lysander of Sparta", "ليساندر",
        "Spartan admiral who ended the Peloponnesian War.",
        "أميرال إسبرطة الذي أنهى حرب البيلوبونيز.",
        "Lysander (d. 395 BC) destroyed the Athenian fleet at Aegospotami in 405 BC, forcing Athens to surrender. He installed the Thirty Tyrants and made Sparta the dominant Greek power.",
        "ليساندر (ت. 395 ق.م) دمّر الأسطول الأثيني في إيغوسبوتامي 405 ق.م، فاستسلمت أثينا. فرض الطغاة الثلاثين، وجعل إسبرطة القوة المهيمنة.",
        "figure", "ancient", ["GR"], -450, -395, None, None, "d. 395 BC", "", True)

    add("Epaminondas of Thebes", "إيبامينونداس",
        "Theban general who crushed Spartan hegemony.",
        "قائد طيبة الذي حطم هيمنة إسبرطة.",
        "Epaminondas (418-362 BC) shattered Sparta's military reputation at Leuctra in 371 BC with his oblique-order tactic, then liberated Messenia, ending Spartan dominance forever.",
        "إيبامينونداس (418-362 ق.م) حطّم سمعة إسبرطة العسكرية في لوكترا 371 ق.م بتكتيك التشكيل المائل، وحرّر ميسيني وأنهى هيمنتها للأبد.",
        "figure", "ancient", ["GR"], -418, -362, None, None, "418-362 BC", "", True)

    add("Pyrrhus of Epirus", "بيروس الإبيري",
        "King of Epirus; namesake of 'Pyrrhic victory'.",
        "ملك إبيروس صاحب 'النصر البيروسي'.",
        "Pyrrhus (319-272 BC) invaded Italy and twice defeated the Romans at great cost — 'Another such victory and I am undone' — coining the term 'Pyrrhic victory'.",
        "بيروس (319-272 ق.م) غزا إيطاليا وهزم الرومان مرتين بكلفة هائلة — 'نصر آخر مثل هذا وأهلك' — فدخل تعبير 'النصر البيروسي'.",
        "figure", "ancient", ["GR", "IT"], -319, -272, None, None, "319-272 BC", "", True)

    add("Seleucus I Nicator", "سلوقس الأول",
        "Founder of the Seleucid Empire.",
        "مؤسس الإمبراطورية السلوقية.",
        "Seleucus I (358-281 BC), Alexander's general, founded the Seleucid Empire spanning Babylon to the Indus. He built Antioch and Seleucia as cultural capitals.",
        "سلوقس (358-281 ق.م) أحد قادة الإسكندر، أسس الدولة السلوقية من بابل إلى السند، وبنى أنطاكية وسلوقية عاصمتين ثقافيتين.",
        "figure", "ancient", ["IQ", "SY", "TR"], -358, -281, None, None, "358-281 BC", "", True)

    add("Ptolemy I Soter", "بطليموس الأول",
        "Founder of Ptolemaic Egypt.",
        "مؤسس البطالمة في مصر.",
        "Ptolemy I (367-282 BC), Alexander's general, founded the Ptolemaic dynasty in Egypt. He began the Library and Lighthouse of Alexandria, blending Greek and Egyptian culture.",
        "بطليموس الأول (367-282 ق.م) أحد قادة الإسكندر، أسس الأسرة البطلمية في مصر، وبدأ بناء مكتبة ومنارة الإسكندرية ومزج اليونانية بالمصرية.",
        "figure", "ancient", ["EG", "GR"], -367, -282, None, None, "367-282 BC", "", True)

    add("Thales of Miletus", "طاليس الملطي",
        "First philosopher of the Western tradition.",
        "أول فيلسوف في التراث الغربي.",
        "Thales (624-546 BC) sought natural rather than mythological explanations, proposed water as the fundamental substance, and famously predicted the solar eclipse of 585 BC.",
        "طاليس (624-546 ق.م) سعى لتفسير الكون بالطبيعة لا الأساطير، رأى الماء أصل الوجود، وتنبأ بكسوف الشمس عام 585 ق.م.",
        "figure", "ancient", ["GR", "TR"], -624, -546, None, None, "624-546 BC", "", True)

    add("Parmenides of Elea", "بارمنيدس",
        "Father of metaphysics; 'Being is, non-being is not.'",
        "أبو الميتافيزيقا.",
        "Parmenides (515-450 BC) founded the Eleatic school. His poem 'On Nature' argued that change and plurality are illusions, deeply influencing Plato and Western metaphysics.",
        "بارمنيدس (515-450 ق.م) أسس المدرسة الإيلية. قصيدته 'في الطبيعة' رأت الحركة والتعدد وهماً، وأثرت في أفلاطون والميتافيزيقا الغربية.",
        "figure", "ancient", ["GR", "IT"], -515, -450, None, None, "515-450 BC", "", True)

    add("Democritus", "ديموقريطس",
        "Father of atomism.",
        "أبو نظرية الذرة.",
        "Democritus (460-370 BC) proposed that matter consists of indivisible 'atoms' in a void — a theory that, anticipating modern physics, was a foundation of materialism.",
        "ديموقريطس (460-370 ق.م) قال إن المادة تتكون من ذرات لا تنقسم في فراغ، نظرية سبقت الفيزياء الحديثة وأسست المادية.",
        "figure", "ancient", ["GR"], -460, -370, None, None, "460-370 BC", "", True)

    add("Zeno of Citium", "زينون الرواقي",
        "Founder of Stoicism.",
        "مؤسس الرواقية.",
        "Zeno of Citium (334-262 BC) founded the Stoic school in Athens (the 'Stoa'), teaching virtue through living in agreement with reason and nature — influencing Roman emperors and modern thought.",
        "زينون (334-262 ق.م) أسس الرواقية في أثينا (الستوا)، دعا إلى الفضيلة بالعيش وفق العقل والطبيعة، وأثّر في أباطرة روما والفكر الحديث.",
        "figure", "ancient", ["GR"], -334, -262, None, None, "334-262 BC", "", True)

    add("Anaxagoras", "أنكساغوراس",
        "Brought philosophy to Athens.",
        "نقل الفلسفة إلى أثينا.",
        "Anaxagoras (500-428 BC) of Ionia introduced philosophy to Athens, taught that 'Nous' (Mind) ordered the cosmos, and correctly explained eclipses by celestial bodies' positions.",
        "أنكساغوراس (500-428 ق.م) الأيوني أدخل الفلسفة إلى أثينا، وقال إن 'النوس' (العقل) ينظم الكون، وفسر الخسوف علمياً.",
        "figure", "ancient", ["GR", "TR"], -500, -428, None, None, "500-428 BC", "", True)

    add("Empedocles", "إمبيدوقليس",
        "Theory of four elements; love and strife.",
        "نظرية العناصر الأربعة وقوى الحب والنزاع.",
        "Empedocles (494-434 BC) of Sicily proposed the four classical elements (earth, water, air, fire), and cosmic forces of Love (uniting) and Strife (separating) — a doctrine that dominated for 2,000 years.",
        "إمبيدوقليس (494-434 ق.م) الصقلي افترض العناصر الأربعة (تراب، ماء، هواء، نار) وقوتي الحب والنزاع — مذهب ساد ألفي سنة.",
        "figure", "ancient", ["IT", "GR"], -494, -434, None, None, "494-434 BC", "", True)

    add("Protagoras", "بروتاغوراس",
        "Greatest sophist; 'Man is the measure of all things'.",
        "أعظم السوفسطائيين.",
        "Protagoras (490-420 BC) was the most influential of the Sophists. His relativism ('Man is the measure of all things') and skepticism about gods presaged modern epistemology.",
        "بروتاغوراس (490-420 ق.م) أبرز السوفسطائيين. نسبيته 'الإنسان مقياس كل شيء' وشكوكه في الآلهة سبقت المعرفة الحديثة.",
        "figure", "ancient", ["GR"], -490, -420, None, None, "490-420 BC", "", True)

    add("Zeno of Elea", "زينون الإيلي",
        "Paradoxes against motion.",
        "مفارقات ضد الحركة.",
        "Zeno of Elea (495-430 BC), pupil of Parmenides, devised paradoxes like Achilles and the Tortoise to defend his master — Aristotle credited him with the invention of dialectic.",
        "زينون الإيلي (495-430 ق.م) تلميذ بارمنيدس، وضع مفارقات كأخيل والسلحفاة دفاعاً عن أستاذه، وعدّه أرسطو مخترع الجدل.",
        "figure", "ancient", ["GR", "IT"], -495, -430, None, None, "495-430 BC", "", True)

    add("Homer", "هوميروس",
        "Author of the Iliad and Odyssey.",
        "صاحب الإلياذة والأوديسة.",
        "Homer (~8th century BC) is the legendary author of the Iliad (the Trojan War) and the Odyssey (Odysseus' return) — foundational works of Western literature.",
        "هوميروس (نحو القرن 8 ق.م) صاحب الإلياذة (حرب طروادة) والأوديسة (عودة أوديسيوس)، أساس الأدب الغربي.",
        "figure", "ancient", ["GR"], -800, -700, None, None, "c. 8th c. BC", "", True)

    add("Herodotus", "هيرودوت",
        "'Father of History'.",
        "'أبو التاريخ'.",
        "Herodotus (484-425 BC) of Halicarnassus composed The Histories, the first systematic prose account of human affairs — chronicling the Greco-Persian Wars and the world he traveled.",
        "هيرودوت (484-425 ق.م) ألّف 'التاريخ'، أول رواية نثرية منهجية للشؤون البشرية، أرّخت للحروب اليونانية الفارسية والعالم الذي زاره.",
        "figure", "ancient", ["GR", "TR"], -484, -425, None, None, "484-425 BC", "", True)

    add("Thucydides", "ثوكيديدس",
        "Father of scientific history; 'Thucydides Trap'.",
        "أبو التاريخ العلمي.",
        "Thucydides (460-400 BC) wrote 'The History of the Peloponnesian War' with rigorous evidence and human-centred causation — founding political realism and the 'Thucydides Trap'.",
        "ثوكيديدس (460-400 ق.م) كتب 'تاريخ حرب البيلوبونيز' بمنهج صارم وتفسير بشري للأسباب، فأسس الواقعية السياسية و'فخ ثوكيديدس'.",
        "figure", "ancient", ["GR"], -460, -400, None, None, "460-400 BC", "", True)

    add("Hippocrates", "أبقراط",
        "Father of medicine.",
        "أبو الطب.",
        "Hippocrates (460-370 BC) of Cos separated medicine from superstition, founded clinical observation, and gave physicians the Hippocratic Oath that still binds doctors today.",
        "أبقراط (460-370 ق.م) فصل الطب عن الخرافة، وأرسى الملاحظة السريرية، وأقسم قسم الطبيب الذي ما زال يُلزم الأطباء.",
        "figure", "ancient", ["GR"], -460, -370, None, None, "460-370 BC", "", True)

    add("Euclid", "إقليدس",
        "Father of geometry; author of the Elements.",
        "أبو الهندسة وصاحب 'الأصول'.",
        "Euclid (~300 BC) of Alexandria wrote 'The Elements', the most influential mathematics textbook in history. He systematized geometry from axioms and proofs, used for over 2,000 years.",
        "إقليدس (نحو 300 ق.م) ألّف 'الأصول'، أكثر كتب الرياضيات تأثيراً، أسس الهندسة من بديهيات وبراهين، واستُخدم 2000 سنة.",
        "figure", "ancient", ["EG", "GR"], -325, -265, None, None, "c. 325-265 BC", "", True)

    add("Archimedes", "أرخميدس",
        "Greatest mathematician of antiquity.",
        "أعظم رياضيي العصور القديمة.",
        "Archimedes (287-212 BC) of Syracuse discovered the principle of buoyancy ('Eureka!'), approximated pi, invented the Archimedes screw, and designed war machines to defend his city.",
        "أرخميدس (287-212 ق.م) السرقوصي اكتشف قانون الطفو ('وجدتها!')، وحسب باي، وابتكر برغي أرخميدس، وصمم آلات حرب للدفاع عن مدينته.",
        "figure", "ancient", ["IT", "GR"], -287, -212, None, None, "287-212 BC", "", True)

    add("Eratosthenes", "إراتوستينس",
        "Measured the Earth's circumference.",
        "حسب محيط الأرض.",
        "Eratosthenes (276-194 BC), chief librarian of Alexandria, calculated Earth's circumference within 2% accuracy by measuring shadow angles in Aswan and Alexandria. He also coined 'geography'.",
        "إراتوستينس (276-194 ق.م) أمين مكتبة الإسكندرية حسب محيط الأرض بدقة 2% بقياس الظل في أسوان والإسكندرية، وصاغ مصطلح 'الجغرافيا'.",
        "figure", "ancient", ["EG", "GR"], -276, -194, None, None, "276-194 BC", "", True)

    add("Aristarchus of Samos", "أريستارخوس الساموسي",
        "Proposed heliocentrism 1,800 years before Copernicus.",
        "افترض مركزية الشمس قبل كوبرنيكوس بـ1800 سنة.",
        "Aristarchus (310-230 BC) was the first known to propose that the Sun, not the Earth, is at the center of the universe — and to measure the relative sizes of the Sun, Earth, and Moon.",
        "أريستارخوس (310-230 ق.م) أول من وضع نموذجاً تكون فيه الشمس مركز الكون، وأول من قاس الأحجام النسبية للشمس والأرض والقمر.",
        "figure", "ancient", ["GR"], -310, -230, None, None, "310-230 BC", "", True)

    add("Claudius Ptolemy", "بطليموس القلوذي",
        "Author of the Almagest; geocentric model.",
        "صاحب 'المجسطي' ونموذج مركزية الأرض.",
        "Claudius Ptolemy (100-170 CE), Greek scholar in Roman Egypt, wrote the Almagest defining the geocentric model used for 1,400 years, plus the Geography that mapped the known world.",
        "بطليموس القلوذي (100-170م) عالم يوناني في مصر الرومانية، ألف 'المجسطي' الذي حدد نموذج مركزية الأرض لـ1400 سنة، و'الجغرافيا' لرسم العالم.",
        "figure", "ancient", ["EG", "GR"], 100, 170, None, None, "100-170 CE", "", True)

    add("Galen", "جالينوس",
        "Most influential physician after Hippocrates.",
        "أعظم أطباء العالم القديم بعد أبقراط.",
        "Galen (129-216 CE), Greek physician in the Roman Empire, dominated medical thought in Europe and the Islamic world for over 1,000 years. He pioneered anatomy through animal dissection.",
        "جالينوس (129-216م) طبيب يوناني في الإمبراطورية الرومانية، هيمن على الطب في أوروبا والعالم الإسلامي 1000 سنة، وأسس التشريح بتشريح الحيوان.",
        "figure", "ancient", ["TR", "GR"], 129, 216, None, None, "129-216 CE", "", True)

    add("Aeschylus", "إسخيلوس",
        "Father of tragedy.",
        "أبو التراجيديا.",
        "Aeschylus (525-456 BC) added a second actor to drama, enabling true dialogue. His Oresteia trilogy is a cornerstone of Western theatre. He fought at Marathon and Salamis.",
        "إسخيلوس (525-456 ق.م) أضاف الممثل الثاني، فأتاح الحوار الدرامي. ثلاثيته 'الأوريستيا' أساس المسرح الغربي. قاتل في ماراثون وسالاميس.",
        "figure", "ancient", ["GR"], -525, -456, None, None, "525-456 BC", "", True)

    add("Sophocles", "سوفوكليس",
        "Master tragedian; author of Oedipus Rex.",
        "سيد التراجيديا صاحب 'أوديب ملكاً'.",
        "Sophocles (497-406 BC) wrote 'Oedipus Rex' and 'Antigone', introducing a third actor and richly psychological characters. He won 24 dramatic competitions in Athens.",
        "سوفوكليس (497-406 ق.م) كتب 'أوديب ملكاً' و'أنتيجوني'، وأدخل الممثل الثالث، وفاز بـ24 مسابقة درامية في أثينا.",
        "figure", "ancient", ["GR"], -497, -406, None, None, "497-406 BC", "", True)

    add("Euripides", "يوربيدس",
        "Most modern of the ancient tragedians.",
        "أحدث التراجيديين القدماء.",
        "Euripides (480-406 BC) wrote Medea, Electra, and The Trojan Women, bringing realistic human psychology to the stage. He is the most-staged ancient playwright.",
        "يوربيدس (480-406 ق.م) كتب ميديا وإليكترا ونساء طروادة، فجلب علم النفس الإنساني الواقعي إلى المسرح، وهو أكثر المسرحيين القدماء تمثيلاً.",
        "figure", "ancient", ["GR"], -480, -406, None, None, "480-406 BC", "", True)

    add("Aristophanes", "أريستوفان",
        "Father of comedy.",
        "أبو الكوميديا.",
        "Aristophanes (446-386 BC) is the greatest comic playwright of antiquity. His plays — The Clouds, The Frogs, Lysistrata — satirized Athenian politics, philosophy, and society.",
        "أريستوفان (446-386 ق.م) أعظم كوميديي العصور القديمة. سخرت مسرحياته 'السحب' و'الضفادع' و'ليسستراتا' من السياسة والفلسفة والمجتمع الأثيني.",
        "figure", "ancient", ["GR"], -446, -386, None, None, "446-386 BC", "", True)

    add("Hesiod", "هيسيود",
        "Author of Theogony and Works and Days.",
        "صاحب 'ثيوجونيا' و'الأعمال والأيام'.",
        "Hesiod (~8th c. BC) recorded Greek mythology in Theogony (the genealogy of the gods) and rural life in Works and Days — second only to Homer in early Greek literature.",
        "هيسيود (نحو ق 8 ق.م) دوّن الميثولوجيا في 'ثيوجونيا' (نسب الآلهة) والحياة الريفية في 'الأعمال والأيام'، ثاني هوميروس في الأدب اليوناني المبكر.",
        "figure", "ancient", ["GR"], -750, -650, None, None, "c. 8th c. BC", "", True)

    add("Solon", "سولون",
        "Athenian lawgiver and sage.",
        "مشرّع أثينا وأحد حكماء السبعة.",
        "Solon (638-558 BC) reformed Athenian law: he cancelled debt-slavery, restructured social classes, and laid the groundwork for democracy. One of the Seven Sages of Greece.",
        "سولون (638-558 ق.م) أصلح قانون أثينا: ألغى عبودية الدين، وأعاد تنظيم الطبقات، ومهّد للديمقراطية. أحد حكماء اليونان السبعة.",
        "figure", "ancient", ["GR"], -638, -558, None, None, "638-558 BC", "", True)

    add("Cleisthenes", "كليسثينس",
        "Father of Athenian democracy.",
        "أبو الديمقراطية الأثينية.",
        "Cleisthenes (565-492 BC) reorganized Athens' citizens into 10 tribes by region, instituted the Council of 500 and ostracism — founding the world's first democracy.",
        "كليسثينس (565-492 ق.م) أعاد تنظيم مواطني أثينا في 10 قبائل جغرافية، وأسس مجلس الـ500 ونظام النفي السياسي، فأنشأ أول ديمقراطية.",
        "figure", "ancient", ["GR"], -565, -492, None, None, "565-492 BC", "", True)

    add("Demosthenes", "ديموستينس",
        "Greatest orator of classical Greece.",
        "أعظم خطباء اليونان الكلاسيكية.",
        "Demosthenes (384-322 BC) delivered the 'Philippics' against Macedonian expansion, defining political oratory. Despite a stammer, he became the model orator of antiquity.",
        "ديموستينس (384-322 ق.م) ألقى 'الفيلبيات' ضد توسع مقدونيا، ووضع معايير الخطابة السياسية. تغلب على عيب الكلام ليصبح نموذج البلاغة في العصور القديمة.",
        "figure", "ancient", ["GR"], -384, -322, None, None, "384-322 BC", "", True)

    add("Hipparchus", "هيبارخوس",
        "Founder of trigonometry; discovered precession.",
        "مؤسس علم المثلثات ومكتشف ترنح المحور.",
        "Hipparchus (190-120 BC) of Nicaea founded trigonometry, discovered the precession of the equinoxes, and compiled the first comprehensive star catalogue.",
        "هيبارخوس (190-120 ق.م) من نيقية أسس علم المثلثات، واكتشف مبادرة الاعتدالين، وجمع أول كتالوج نجوم شامل.",
        "figure", "ancient", ["TR", "GR"], -190, -120, None, None, "190-120 BC", "", True)

    add("Sappho of Lesbos", "صافو",
        "Greatest lyric poet of antiquity.",
        "أعظم شواعر الغناء في العصور القديمة.",
        "Sappho (630-570 BC) of Lesbos wrote intimate lyric poetry on love and emotion. Plato called her 'the tenth Muse'. Her Sapphic stanza remains a meter form.",
        "صافو (630-570 ق.م) من ليسبوس كتبت شعراً غنائياً عن الحب والعاطفة. وصفها أفلاطون بـ'الموسى العاشرة'، وما زال 'الوزن الصافي' متداولاً.",
        "figure", "ancient", ["GR"], -630, -570, None, None, "630-570 BC", "", True)

    # ===========================================================
    # ANCIENT COMMANDERS — wider classical world
    # ===========================================================
    add("Tariq ibn Ziyad", "طارق بن زياد",
        "Berber commander; conqueror of Iberia.",
        "قائد أمازيغي فاتح الأندلس.",
        "Tariq ibn Ziyad (670-720 CE) crossed the strait that bears his name in 711 CE and crushed the Visigoths at the Battle of Guadalete, opening Iberia to Islamic rule for 781 years.",
        "طارق بن زياد (670-720م) عبر المضيق الذي يحمل اسمه عام 711م، وسحق القوط الغربيين في معركة وادي لكة، ففتح الأندلس 781 سنة.",
        "figure", "medieval", ["MA", "ES"], 670, 720, None, None, "670-720 CE", "", True)

    add("Uqba ibn Nafi", "عقبة بن نافع",
        "Conqueror of North Africa; founder of Kairouan.",
        "فاتح شمال أفريقيا ومؤسس القيروان.",
        "Uqba ibn Nafi (622-683 CE) led the Muslim conquest across the Maghreb, founded the city of Kairouan in 670 CE, and famously rode his horse into the Atlantic.",
        "عقبة بن نافع (622-683م) قاد الفتح الإسلامي في المغرب، وأسس القيروان عام 670م، واشتُهر بمسيره فرسه في المحيط الأطلسي.",
        "figure", "medieval", ["TN", "DZ", "MA"], 622, 683, None, None, "622-683 CE", "", True)

    add("Hulagu Khan", "هولاكو خان",
        "Mongol destroyer of Baghdad.",
        "هادم بغداد المغولي.",
        "Hulagu Khan (1217-1265), grandson of Genghis Khan, sacked Baghdad in 1258, ending the Abbasid Caliphate. His invasion was halted by the Mamluks at Ain Jalut in 1260.",
        "هولاكو خان (1217-1265) حفيد جنكيز خان، نهب بغداد عام 1258 وأنهى الخلافة العباسية. وأوقفه المماليك في عين جالوت 1260م.",
        "figure", "medieval", ["IQ"], 1217, 1265, 2, 8, "1258 (Sack of Baghdad)", "", True)

    add("Sayf al-Din Qutuz", "سيف الدين قطز",
        "Mamluk sultan who halted the Mongols.",
        "سلطان المماليك الذي أوقف المغول.",
        "Qutuz (d. 1260), Mamluk Sultan of Egypt, led the Muslim coalition that crushed the Mongols at Ain Jalut on 3 September 1260 — the first major Mongol defeat in open battle.",
        "قطز (ت. 1260) سلطان المماليك في مصر، قاد التحالف الإسلامي الذي سحق المغول في عين جالوت 3 سبتمبر 1260، أول هزيمة كبرى للمغول في معركة مفتوحة.",
        "figure", "medieval", ["EG", "PS"], 1200, 1260, 9, 3, "3 September 1260 (Ain Jalut)", "", True)

    add("Richard the Lionheart", "ريتشارد قلب الأسد",
        "King of England; Third Crusade leader.",
        "ملك إنجلترا وقائد الحملة الصليبية الثالثة.",
        "Richard I (1157-1199), King of England, led the Third Crusade against Saladin. He won several battles but failed to retake Jerusalem, signing the Treaty of Ramla in 1192.",
        "ريتشارد الأول (1157-1199) ملك إنجلترا، قاد الحملة الصليبية الثالثة ضد صلاح الدين. انتصر في معارك لكن فشل في استرداد القدس، ووقع صلح الرملة 1192م.",
        "figure", "medieval", ["GB"], 1157, 1199, 9, 8, "8 September 1157 (born)", "", True)

    add("Louis IX of France", "الملك لويس التاسع",
        "Saint-King; led Seventh and Eighth Crusades.",
        "الملك القديس قائد الحملتين السابعة والثامنة.",
        "Louis IX (1214-1270), King of France, led the failed Seventh Crusade — captured in Mansoura, Egypt — and died of dysentery besieging Tunis in the Eighth. Canonized in 1297.",
        "لويس التاسع (1214-1270) ملك فرنسا قاد الحملة السابعة الفاشلة، أُسر في المنصورة بمصر، ومات بالزحار وهو يحاصر تونس في الثامنة. قُدّس عام 1297م.",
        "figure", "medieval", ["FR", "EG", "TN"], 1214, 1270, 8, 25, "25 August 1270 (passed)", "", True)

    add("Ivan IV 'the Terrible'", "إيفان الرهيب",
        "First Tsar of Russia.",
        "أول قياصرة روسيا.",
        "Ivan IV (1530-1584), of the Rurik dynasty, was the first to be crowned 'Tsar of All Russia' in 1547. He centralized power, conquered Kazan and Astrakhan, and unleashed brutal oprichnina terror.",
        "إيفان الرابع (1530-1584) من سلالة روريك، أول من توّج 'قيصراً لعموم روسيا' عام 1547م. مركز السلطة، وفتح قازان وأستراخان، وأطلق إرهاب الأوبريشنينا.",
        "figure", "modern", ["RU"], 1530, 1584, 8, 25, "25 August 1530 (born)", "", True)

    add("Louis XIV — the Sun King", "لويس الرابع عشر — ملك الشمس",
        "Longest-reigning monarch in European history.",
        "أطول الملوك حكماً في أوروبا.",
        "Louis XIV (1638-1715) reigned for 72 years, built Versailles, said 'L'État, c'est moi', and made France the dominant European power through the Nine Years' and Spanish Succession Wars.",
        "لويس الرابع عشر (1638-1715) حكم 72 سنة، وبنى فرساي، وقال 'الدولة هي أنا'، وجعل فرنسا القوة الأوروبية المهيمنة في حروبه الكبرى.",
        "figure", "modern", ["FR"], 1638, 1715, 9, 5, "5 September 1638 (born)", "", True)

    add("George Washington", "جورج واشنطن",
        "Founding father; first US president.",
        "الأب المؤسس وأول رئيس للولايات المتحدة.",
        "George Washington (1732-1799) commanded the Continental Army to victory at Yorktown in 1781, presided over the Constitutional Convention, and served as the first US president (1789-1797).",
        "جورج واشنطن (1732-1799) قاد الجيش القاري للنصر في يوركتاون 1781، ترأس المؤتمر الدستوري، وكان أول رئيس للولايات المتحدة 1789-1797.",
        "figure", "modern", ["US"], 1732, 1799, 2, 22, "22 February 1732 (born)", "", True)

    add("Duke of Marlborough", "دوق مارلبورو",
        "Greatest British general before Wellington.",
        "أعظم قادة بريطانيا قبل ولينغتون.",
        "John Churchill, 1st Duke of Marlborough (1650-1722), won the spectacular victory at Blenheim in 1704, halting French expansion. Ancestor of Winston Churchill.",
        "جون تشرشل دوق مارلبورو الأول (1650-1722) حقق نصر بلينهايم الباهر 1704م، فأوقف توسع فرنسا. وهو جد ونستون تشرشل.",
        "figure", "modern", ["GB"], 1650, 1722, 5, 26, "26 May 1650 (born)", "", True)

    # ===========================================================
    # MODERN WAR COMMANDERS
    # ===========================================================
    add("Napoleon Bonaparte", "نابليون بونابرت",
        "Emperor of France; military genius.",
        "إمبراطور فرنسا والعبقري العسكري.",
        "Napoleon (1769-1821) rose from Corsican obscurity to crown himself Emperor in 1804. Master of maneuver, he dominated Europe until his defeat at Waterloo in 1815 by Wellington.",
        "نابليون (1769-1821) صعد من كورسيكا المغمورة ليتوّج إمبراطوراً عام 1804. سيد المناورة، هيمن على أوروبا حتى هزيمته في واترلو 1815 أمام ولينغتون.",
        "figure", "modern", ["FR"], 1769, 1821, 8, 15, "15 August 1769 (born)", "", True)

    add("Duke of Wellington", "دوق ولينغتون",
        "Conqueror of Napoleon at Waterloo.",
        "غازي نابليون في واترلو.",
        "Arthur Wellesley, 1st Duke of Wellington (1769-1852), defeated Napoleon definitively at Waterloo on 18 June 1815, then served twice as British Prime Minister.",
        "آرثر ويلزلي دوق ولينغتون الأول (1769-1852) هزم نابليون نهائياً في واترلو 18 يونيو 1815، وتولى رئاسة وزراء بريطانيا مرتين.",
        "figure", "modern", ["GB"], 1769, 1852, 5, 1, "1 May 1769 (born)", "", True)

    add("Carl von Clausewitz", "كارل فون كلاوزفيتز",
        "Prussian theorist of war.",
        "المنظر العسكري البروسي.",
        "Clausewitz (1780-1831), Prussian general who fought Napoleon, authored 'On War' — the most influential military treatise in the Western canon, defining war as 'politics by other means'.",
        "كلاوزفيتز (1780-1831) جنرال بروسي قاتل نابليون، ألّف 'عن الحرب' أهم رسالة عسكرية غربية، وعرّف الحرب بأنها 'السياسة بوسائل أخرى'.",
        "figure", "modern", ["DE"], 1780, 1831, 6, 1, "1 June 1780 (born)", "", True)

    add("Kaiser Wilhelm II", "القيصر فيلهلم الثاني",
        "Last German Emperor; cousin of his enemies.",
        "آخر قياصرة ألمانيا وابن عم خصومه.",
        "Wilhelm II (1859-1941) was the last German Emperor — and first cousin of his WWI opponents George V of Britain and Nicholas II of Russia. His belligerent diplomacy helped trigger the Great War.",
        "فيلهلم الثاني (1859-1941) آخر قياصرة ألمانيا وابن عم خصميه في الحرب العالمية الأولى جورج الخامس البريطاني ونيقولا الثاني الروسي.",
        "figure", "contemporary", ["DE"], 1859, 1941, 1, 27, "27 January 1859 (born)", "", True)

    add("Tsar Nicholas II", "القيصر نيقولا الثاني",
        "Last Tsar of Russia.",
        "آخر قياصرة روسيا.",
        "Nicholas II (1868-1918), last Romanov Tsar, led Russia into WWI. The Bolshevik Revolution overthrew him in 1917; he and his family were executed in Yekaterinburg on 17 July 1918.",
        "نيقولا الثاني (1868-1918) آخر قياصرة آل رومانوف، قاد روسيا إلى الحرب العالمية الأولى. أطاحت به ثورة البلاشفة عام 1917، وأُعدم مع أسرته في يكاترينبورغ 17 يوليو 1918.",
        "figure", "contemporary", ["RU"], 1868, 1918, 7, 17, "17 July 1918 (executed)", "", True)

    add("Mustafa Kemal Atatürk", "مصطفى كمال أتاتورك",
        "Founder of modern Turkey.",
        "مؤسس تركيا الحديثة.",
        "Atatürk (1881-1938) commanded the Ottoman defense of Gallipoli in 1915, then led the Turkish War of Independence (1919-1923), abolishing the caliphate and founding the secular Republic of Turkey.",
        "أتاتورك (1881-1938) قاد الدفاع العثماني عن جاليبولي 1915، ثم حرب الاستقلال التركية 1919-1923، فألغى الخلافة وأسس جمهورية تركيا العلمانية.",
        "figure", "contemporary", ["TR"], 1881, 1938, 5, 19, "19 May 1881 (born)", "", True)

    add("Adolf Hitler", "أدولف هتلر",
        "Nazi dictator who started WWII and the Holocaust.",
        "ديكتاتور النازية مفجر الحرب العالمية الثانية والهولوكوست.",
        "Hitler (1889-1945), Führer of Nazi Germany, invaded Poland in 1939 to start WWII. His regime murdered 6 million Jews in the Holocaust. He committed suicide in the Berlin bunker on 30 April 1945.",
        "هتلر (1889-1945) فوهرر ألمانيا النازية، غزا بولندا 1939 فاندلعت الحرب العالمية الثانية. قتل نظامه 6 ملايين يهودي في الهولوكوست. انتحر في قبو برلين 30 أبريل 1945.",
        "figure", "contemporary", ["DE"], 1889, 1945, 4, 30, "30 April 1945 (suicide)", "", True)

    add("Winston Churchill", "ونستون تشرشل",
        "British PM who led the Allied victory.",
        "رئيس وزراء بريطانيا قائد النصر الحليف.",
        "Churchill (1874-1965), British Prime Minister 1940-1945, rallied Britain through the Blitz with his oratory, forged the Grand Alliance with FDR and Stalin, and won the Nobel in Literature in 1953.",
        "تشرشل (1874-1965) رئيس وزراء بريطانيا 1940-1945، ألهب بخطبه الصمود في البليتز، وصاغ التحالف الكبير مع روزفلت وستالين، ونال نوبل للأدب 1953.",
        "figure", "contemporary", ["GB"], 1874, 1965, 11, 30, "30 November 1874 (born)", "", True)

    add("Joseph Stalin", "جوزيف ستالين",
        "Soviet dictator; victor of WWII Eastern Front.",
        "ديكتاتور السوفيت ومنتصر الجبهة الشرقية.",
        "Stalin (1878-1953), General Secretary of the CPSU from 1922, industrialized the USSR at horrific human cost, defeated Nazi Germany on the Eastern Front, and shaped the Cold War world order.",
        "ستالين (1878-1953) أمين عام الحزب الشيوعي السوفيتي منذ 1922، صنّع الاتحاد السوفيتي بكلفة بشرية مروعة، وهزم ألمانيا النازية على الجبهة الشرقية، وشكّل النظام العالمي للحرب الباردة.",
        "figure", "contemporary", ["RU"], 1878, 1953, 12, 18, "18 December 1878 (born)", "", True)

    add("Erwin Rommel — the Desert Fox", "إرفين روميل — ثعلب الصحراء",
        "German general respected by his enemies.",
        "جنرال ألماني نال احترام أعدائه.",
        "Rommel (1891-1944) commanded the Afrika Korps with brilliance, earning the nickname 'Desert Fox'. Implicated in the 20 July Plot against Hitler, he was forced to take cyanide in October 1944.",
        "روميل (1891-1944) قاد فيلق أفريقيا ببراعة، فلُقّب 'ثعلب الصحراء'. اتُّهم بمحاولة اغتيال هتلر يوم 20 يوليو، فأُجبر على تجرع السيانيد في أكتوبر 1944.",
        "figure", "contemporary", ["DE", "LY"], 1891, 1944, 10, 14, "14 October 1944 (forced suicide)", "", True)

    add("Bernard Montgomery", "برنارد مونتغمري",
        "Defeated Rommel at El Alamein.",
        "هازم روميل في العلمين.",
        "Field Marshal Montgomery (1887-1976) defeated Rommel at the Second Battle of El Alamein in November 1942 — Churchill called it 'the end of the beginning'. He led ground forces on D-Day.",
        "المشير مونتغمري (1887-1976) هزم روميل في معركة العلمين الثانية نوفمبر 1942، وقال عنها تشرشل 'نهاية البداية'. وقاد القوات البرية يوم D-Day.",
        "figure", "contemporary", ["GB", "EG"], 1887, 1976, 11, 4, "4 November 1942 (El Alamein win)", "", True)

    add("Dwight D. Eisenhower", "دوايت أيزنهاور",
        "Supreme Allied Commander; US president.",
        "القائد الأعلى للحلفاء ورئيس أمريكا.",
        "Eisenhower (1890-1969) was Supreme Allied Commander in Europe, masterminding the D-Day landings on 6 June 1944. He became the 34th US president (1953-1961) and warned of the 'military-industrial complex'.",
        "أيزنهاور (1890-1969) القائد الأعلى للحلفاء في أوروبا، عقل إنزال نورماندي 6 يونيو 1944. صار الرئيس الـ34 لأمريكا 1953-1961، وحذّر من 'المجمع العسكري الصناعي'.",
        "figure", "contemporary", ["US"], 1890, 1969, 6, 6, "6 June 1944 (D-Day)", "", True)

    add("Ho Chi Minh", "هو تشي منه",
        "Founder of independent Vietnam.",
        "مؤسس فيتنام المستقلة.",
        "Ho Chi Minh (1890-1969) led the Việt Minh against France, then North Vietnam against the United States. He proclaimed Vietnamese independence in Hanoi on 2 September 1945.",
        "هو تشي منه (1890-1969) قاد الفيت مينه ضد فرنسا، ثم فيتنام الشمالية ضد أمريكا. وأعلن استقلال فيتنام في هانوي 2 سبتمبر 1945.",
        "figure", "contemporary", ["VN", "FR", "US"], 1890, 1969, 5, 19, "19 May 1890 (born)", "", True)

    add("Võ Nguyên Giáp", "الجنرال جياب",
        "Vietnamese general who defeated France and USA.",
        "الجنرال الفيتنامي الذي هزم فرنسا وأمريكا.",
        "General Giáp (1911-2013) was the military mind behind Vietnam's victories: Điện Biên Phủ (1954) against France, the Tet Offensive and ultimate victory against the USA in 1975.",
        "الجنرال جياب (1911-2013) عقل الانتصارات الفيتنامية: ديان بيان فو 1954 ضد فرنسا، وهجوم تيت والنصر النهائي ضد أمريكا 1975.",
        "figure", "contemporary", ["VN"], 1911, 2013, 8, 25, "25 August 1911 (born)", "", True)

    add("Larbi Ben M'hidi", "العربي بن مهيدي",
        "Algerian revolutionary leader.",
        "قائد الثورة الجزائرية.",
        "Ben M'hidi (1923-1957), one of the 22 founders of the Algerian FLN, masterminded the Battle of Algiers. Captured and tortured by French forces, he was killed in custody on 3 March 1957.",
        "بن مهيدي (1923-1957) من مؤسسي جبهة التحرير الجزائرية الـ22 ومهندس معركة الجزائر. اعتقلته فرنسا وعذبته، واغتيل أثناء الاحتجاز 3 مارس 1957.",
        "figure", "contemporary", ["DZ", "FR"], 1923, 1957, 3, 3, "3 March 1957 (martyred)", "", True)

    add("Che Guevara", "تشي جيفارا",
        "Argentine revolutionary; global symbol.",
        "ثوري أرجنتيني ورمز عالمي.",
        "Ernesto 'Che' Guevara (1928-1967), Argentine-Cuban revolutionary, helped Fidel Castro overthrow Batista in 1959, then attempted guerrilla revolutions in Congo and Bolivia where he was killed in 1967.",
        "إرنستو 'تشي' جيفارا (1928-1967) ثوري أرجنتيني-كوبي، ساعد فيدل كاسترو في إسقاط باتيستا 1959، ثم حاول إشعال ثورات حرب عصابات في الكونغو وبوليفيا حيث قُتل 1967.",
        "figure", "contemporary", ["AR", "MX"], 1928, 1967, 10, 9, "9 October 1967 (killed)", "", True)

    add("Gamal Abdel Nasser", "جمال عبد الناصر",
        "Egyptian president; pan-Arab leader.",
        "الرئيس المصري وزعيم القومية العربية.",
        "Nasser (1918-1970) led the Free Officers' coup in 1952, nationalized the Suez Canal in 1956, and championed pan-Arab nationalism. His sudden death in 1970 ended an era.",
        "عبد الناصر (1918-1970) قاد ثورة الضباط الأحرار 1952، وأمم قناة السويس 1956، ورفع راية القومية العربية. أنهت وفاته المفاجئة 1970 حقبة كاملة.",
        "figure", "contemporary", ["EG"], 1918, 1970, 1, 15, "15 January 1918 (born)", "", True)

    add("Saad El Shazly", "سعد الدين الشاذلي",
        "Chief of Staff in the 1973 October War.",
        "رئيس أركان حرب أكتوبر 1973.",
        "Saad El Shazly (1922-2011), Egyptian Chief of Staff, masterminded 'Operation Badr' that broke the Israeli Bar-Lev Line on 6 October 1973, the most successful Arab military operation in modern history.",
        "سعد الدين الشاذلي (1922-2011) رئيس أركان حرب مصر، صاحب 'خطة بدر' التي اخترقت خط بارليف الإسرائيلي يوم 6 أكتوبر 1973، أنجح عملية عسكرية عربية حديثة.",
        "figure", "contemporary", ["EG"], 1922, 2011, 10, 6, "6 October 1973 (Crossing)", "", True)

    add("Saddam Hussein", "صدام حسين",
        "President of Iraq; Gulf Wars.",
        "رئيس العراق وحرب الخليج.",
        "Saddam Hussein (1937-2006) led Iraq into the 8-year Iran-Iraq War (1980-1988), invaded Kuwait in 1990 triggering Desert Storm, and was deposed in the 2003 US invasion. Executed 30 December 2006.",
        "صدام حسين (1937-2006) قاد العراق في حرب 8 سنوات ضد إيران 1980-1988، وغزا الكويت 1990 فاندلعت عاصفة الصحراء، وأُسقط بالغزو الأمريكي 2003. أُعدم 30 ديسمبر 2006.",
        "figure", "contemporary", ["IQ"], 1937, 2006, 12, 30, "30 December 2006 (executed)", "", True)

    # Additional medieval / modern philosophy figures
    add("Al-Kindi — Philosopher of the Arabs", "الكندي — فيلسوف العرب",
        "First Arab philosopher; bridge from Greek to Islamic thought.",
        "أول الفلاسفة العرب، الجسر من اليوناني إلى الإسلامي.",
        "Yaʿqub ibn Ishaq al-Kindi (801-873 CE), at the Abbasid House of Wisdom, oversaw translation of Aristotle, wrote over 290 works on philosophy, optics, music, and medicine.",
        "الكندي (801-873م) في بيت الحكمة العباسي، أشرف على ترجمة أرسطو، وألّف أكثر من 290 رسالة في الفلسفة والبصريات والموسيقى والطب.",
        "figure", "medieval", ["IQ"], 801, 873, None, None, "801-873 CE", "", True)

    add("Thomas Aquinas", "توما الأكويني",
        "Catholic theologian who fused Aristotle and Christianity.",
        "اللاهوتي الكاثوليكي الذي دمج أرسطو بالمسيحية.",
        "Aquinas (1225-1274), influenced by Averroes and Aristotle, wrote the Summa Theologica — synthesizing Greek philosophy with Christian doctrine. Canonized in 1323.",
        "الأكويني (1225-1274) متأثراً بابن رشد وأرسطو، كتب 'الخلاصة اللاهوتية'، فدمج الفلسفة اليونانية باللاهوت المسيحي. قُدّس عام 1323م.",
        "figure", "medieval", ["IT"], 1225, 1274, 1, 28, "28 January 1225 (born)", "", True)

    add("René Descartes", "رينيه ديكارت",
        "Father of modern philosophy.",
        "أبو الفلسفة الحديثة.",
        "Descartes (1596-1650) founded modern rationalism with 'Cogito, ergo sum' (I think, therefore I am). His Cartesian coordinates revolutionized geometry and algebra.",
        "ديكارت (1596-1650) أسس العقلانية الحديثة بـ 'أنا أفكر، إذن أنا موجود'. وأحدث نظامه الإحداثي ثورة في الهندسة والجبر.",
        "figure", "modern", ["FR"], 1596, 1650, 3, 31, "31 March 1596 (born)", "", True)

    add("John Locke", "جون لوك",
        "Father of empiricism and liberalism.",
        "أبو التجريبية والليبرالية.",
        "Locke (1632-1704) argued the mind is a 'tabula rasa' filled by experience. His Two Treatises grounded liberal democracy and influenced the US Declaration of Independence.",
        "لوك (1632-1704) رأى أن العقل 'صفحة بيضاء' تملؤها التجربة. وأرسى كتابه 'الرسالتان' الديمقراطية الليبرالية وأثّر في إعلان الاستقلال الأمريكي.",
        "figure", "modern", ["GB"], 1632, 1704, 8, 29, "29 August 1632 (born)", "", True)

    add("Immanuel Kant", "إيمانويل كانط",
        "Critical philosophy; Categorical Imperative.",
        "الفلسفة النقدية والواجب الأخلاقي.",
        "Kant (1724-1804) wrote the Critique of Pure Reason, synthesizing rationalism and empiricism. His Categorical Imperative defined modern moral philosophy.",
        "كانط (1724-1804) ألّف 'نقد العقل الخالص' فجمع العقلانية والتجريبية. ومبدأ الواجب الأخلاقي عنده عرّف الفلسفة الأخلاقية الحديثة.",
        "figure", "modern", ["DE"], 1724, 1804, 4, 22, "22 April 1724 (born)", "", True)

    add("Georg Wilhelm Friedrich Hegel", "هيغل",
        "Founder of absolute idealism; dialectics.",
        "مؤسس المثالية المطلقة والجدل.",
        "Hegel (1770-1831) developed the dialectical method (thesis-antithesis-synthesis) and a vision of history as the unfolding of Spirit. Marx famously inverted his idealism into materialism.",
        "هيغل (1770-1831) طوّر الجدلية (أطروحة-نقيض-تركيب)، ورأى التاريخ تجلياً للروح. وقلب ماركس مثاليته إلى مادية.",
        "figure", "modern", ["DE"], 1770, 1831, 8, 27, "27 August 1770 (born)", "", True)

    add("Karl Marx", "كارل ماركس",
        "Founder of Marxism.",
        "مؤسس الماركسية.",
        "Marx (1818-1883), with Engels, wrote The Communist Manifesto (1848) and Das Kapital. His critique of capitalism and theory of class struggle reshaped the 20th century.",
        "ماركس (1818-1883) كتب مع إنجلز 'البيان الشيوعي' (1848) و'رأس المال'. نقده للرأسمالية ونظرية الصراع الطبقي أعادا تشكيل القرن العشرين.",
        "figure", "modern", ["DE"], 1818, 1883, 5, 5, "5 May 1818 (born)", "", True)

    add("Friedrich Nietzsche", "فريدريك نيتشه",
        "Philosopher of the Übermensch.",
        "فيلسوف الإنسان الأعلى.",
        "Nietzsche (1844-1900) declared 'God is dead', critiqued traditional morality, and developed concepts of the Übermensch, eternal recurrence, and will to power.",
        "نيتشه (1844-1900) أعلن 'مات الإله'، ونقد الأخلاق التقليدية، وطوّر مفاهيم 'الإنسان الأعلى' والعود الأبدي وإرادة القوة.",
        "figure", "contemporary", ["DE"], 1844, 1900, 10, 15, "15 October 1844 (born)", "", True)

    add("Jean-Paul Sartre", "جان بول سارتر",
        "Pioneer of 20th-century existentialism.",
        "رائد الوجودية في القرن العشرين.",
        "Sartre (1905-1980) wrote Being and Nothingness, declaring 'existence precedes essence' and 'man is condemned to be free'. He declined the 1964 Nobel Prize in Literature.",
        "سارتر (1905-1980) ألف 'الوجود والعدم'، وأعلن 'الوجود يسبق الماهية' و'الإنسان محكوم عليه بالحرية'. ورفض نوبل للأدب 1964.",
        "figure", "contemporary", ["FR"], 1905, 1980, 6, 21, "21 June 1905 (born)", "", True)

    add("Michel Foucault", "ميشيل فوكو",
        "Philosopher of power and knowledge.",
        "فيلسوف السلطة والمعرفة.",
        "Foucault (1926-1984) studied how power structures shape knowledge in institutions (prisons, asylums, clinics). His Discipline and Punish redefined modern critical theory.",
        "فوكو (1926-1984) درس كيف تشكّل السلطة المعرفة في المؤسسات (السجون، المصحات، المستشفيات). و'المراقبة والمعاقبة' أعاد تعريف النظرية النقدية.",
        "figure", "contemporary", ["FR"], 1926, 1984, 6, 25, "25 June 1984 (passed)", "", True)

    # ===========================================================
    # ROMAN EMPERORS & FIGURES (additional)
    # ===========================================================
    add("Augustus Caesar", "أغسطس قيصر",
        "Founder of the Roman Empire; first emperor.",
        "مؤسس الإمبراطورية الرومانية وأول أباطرتها.",
        "Augustus (63 BC - 14 AD), born Octavian, founded the Roman Empire after defeating Mark Antony and Cleopatra. He inaugurated the 200-year Pax Romana and rebuilt Rome 'from brick to marble'.",
        "أغسطس (63 ق.م - 14م)، مولده أوكتافيان، أسس الإمبراطورية الرومانية بعد هزيمة أنطوني وكليوباترا. دشن السلام الروماني لمدتين قرنين وأعاد بناء روما 'من طوب إلى رخام'.",
        "figure", "ancient", ["IT"], -63, 14, 9, 23, "23 September 63 BC", "", True)

    add("Mark Antony", "مارك أنطوني",
        "Roman general; consort of Cleopatra.",
        "قائد روماني وقرين كليوباترا.",
        "Mark Antony (83-30 BC), Caesar's lieutenant, formed the Second Triumvirate with Octavian and Lepidus, ruled the East, and allied with Cleopatra. Defeated at Actium 31 BC, both committed suicide.",
        "مارك أنطوني (83-30 ق.م) ساعد قيصر، شكّل الحكم الثلاثي الثاني مع أوكتافيان ولبيدوس، حكم الشرق، وتحالف مع كليوباترا. هُزم في أكتيوم 31 ق.م وانتحر معها.",
        "figure", "ancient", ["IT", "EG"], -83, -30, 8, 1, "1 August 30 BC (suicide)", "", True)

    add("Scipio Africanus", "سكيبيو الإفريقي",
        "Roman general who defeated Hannibal at Zama.",
        "القائد الذي هزم حنبعل في زاما.",
        "Scipio Africanus (236-183 BC) crushed Hannibal at the Battle of Zama in 202 BC, ending the Second Punic War. He pioneered combined-arms tactics that defined Roman warfare for centuries.",
        "سكيبيو الإفريقي (236-183 ق.م) سحق حنبعل في معركة زاما 202 ق.م وأنهى الحرب البونية الثانية. وأبدع تكتيكات الأسلحة المشتركة التي حددت الحرب الرومانية لقرون.",
        "figure", "ancient", ["IT", "TN"], -236, -183, None, None, "236-183 BC", "", True)

    add("Pompey the Great", "بومبيوس الكبير",
        "Roman general; rival of Caesar.",
        "قائد روماني ومنافس قيصر.",
        "Pompey (106-48 BC) eliminated Mediterranean piracy in three months, conquered the East, formed the First Triumvirate with Caesar and Crassus, then was defeated and assassinated in Egypt.",
        "بومبيوس (106-48 ق.م) قضى على القراصنة في المتوسط في ثلاثة أشهر، فتح الشرق، وشكّل الحكم الثلاثي الأول مع قيصر وكراسوس، ثم هُزم واغتيل في مصر.",
        "figure", "ancient", ["IT", "EG"], -106, -48, 9, 28, "28 September 48 BC", "", True)

    add("Marcus Aurelius", "ماركوس أوريليوس",
        "Philosopher-emperor; author of Meditations.",
        "الإمبراطور الفيلسوف صاحب 'التأملات'.",
        "Marcus Aurelius (121-180 AD), last of the Five Good Emperors, defended Rome's northern frontier in the Marcomannic Wars. His Stoic journal 'Meditations' is among history's greatest philosophical texts.",
        "ماركوس أوريليوس (121-180م) آخر الأباطرة الخمسة الصالحين، دافع عن حدود روما الشمالية في الحروب الماركومانية. ودفتره الرواقي 'التأملات' من أعظم النصوص الفلسفية.",
        "figure", "ancient", ["IT"], 121, 180, 4, 26, "26 April 121 AD (born)", "", True)

    add("Trajan", "تراجان",
        "Emperor under whom Rome reached its largest extent.",
        "الإمبراطور الذي بلغت في عهده روما أقصى اتساعها.",
        "Trajan (53-117 AD), conqueror of Dacia and Mesopotamia, expanded Rome to its greatest geographic extent. The Senate awarded him 'Optimus Princeps' (best ruler).",
        "تراجان (53-117م) فاتح داقية وبلاد الرافدين، وسّع روما إلى أقصى اتساعها الجغرافي. ومنحه مجلس الشيوخ لقب 'أفضل الحكام'.",
        "figure", "ancient", ["IT", "RO"], 53, 117, 9, 18, "18 September 53 AD (born)", "", True)

    add("Constantine the Great", "قسطنطين العظيم",
        "First Christian Roman Emperor.",
        "أول إمبراطور روماني مسيحي.",
        "Constantine (272-337 AD) issued the Edict of Milan in 313, legalizing Christianity, founded Constantinople in 330, and convened the Council of Nicaea in 325.",
        "قسطنطين (272-337م) أصدر مرسوم ميلانو 313م فشرعن المسيحية، وأسس القسطنطينية 330م، وعقد مجمع نيقية 325م.",
        "figure", "ancient", ["IT", "TR"], 272, 337, 2, 27, "27 February 272 AD (born)", "", True)

    add("Cicero", "شيشرون",
        "Greatest Roman orator and republican philosopher.",
        "أعظم خطباء الرومان ومدافع الجمهورية.",
        "Cicero (106-43 BC) defended the Roman Republic against Catiline and Mark Antony. His prose set the standard for Latin literature and political philosophy for two millennia.",
        "شيشرون (106-43 ق.م) دافع عن الجمهورية الرومانية ضد كاتيلين وأنطوني. ونثره وضع معيار الأدب اللاتيني والفلسفة السياسية لألفين.",
        "figure", "ancient", ["IT"], -106, -43, 12, 7, "7 December 43 BC (passed)", "", True)

    add("Virgil", "فيرجيل",
        "Roman poet; author of the Aeneid.",
        "شاعر روماني وصاحب 'الإنيادة'.",
        "Virgil (70-19 BC) composed the Aeneid, the Roman national epic, tracing Aeneas from Troy to founding the Roman race. Dante chose him as guide through Hell and Purgatory.",
        "فيرجيل (70-19 ق.م) ألف 'الإنيادة'، الملحمة الرومانية القومية، إذ تتبع إنياس من طروادة إلى تأسيس الجنس الروماني. اختاره دانتي مرشده في الجحيم والمطهر.",
        "figure", "ancient", ["IT"], -70, -19, 10, 15, "15 October 70 BC (born)", "", True)

    add("Seneca the Younger", "سنيكا",
        "Stoic philosopher; tutor of Nero.",
        "فيلسوف رواقي ومعلم نيرون.",
        "Seneca (4 BC - 65 AD) advised Nero, wrote influential Stoic letters and tragedies. Implicated in a plot, he was ordered by Nero to take his own life — which he did with stoic calm.",
        "سنيكا (4 ق.م - 65م) أرشد نيرون وكتب رسائل رواقية ومسرحيات تراجيدية. اتُّهم بمؤامرة فأمره نيرون بالانتحار، ففعل بهدوء رواقي.",
        "figure", "ancient", ["IT", "ES"], -4, 65, None, None, "65 AD (forced suicide)", "", True)

    add("Plutarch", "بلوتارخ",
        "Author of Parallel Lives of Greeks and Romans.",
        "صاحب 'السير المتوازية'.",
        "Plutarch (46-119 AD), Greek essayist in Roman service, wrote Parallel Lives — pairing biographies of Greek and Roman statesmen. His work shaped Shakespeare's Roman plays.",
        "بلوتارخ (46-119م) أديب يوناني في خدمة روما، كتب 'السير المتوازية' بين رجالات اليونان والرومان. أثّر عمله في مسرحيات شكسبير الرومانية.",
        "figure", "ancient", ["GR", "IT"], 46, 119, None, None, "46-119 AD", "", True)

    add("Tacitus", "تاكيتوس",
        "Greatest historian of the Roman Empire.",
        "أعظم مؤرخي الإمبراطورية الرومانية.",
        "Tacitus (56-120 AD) wrote the Annals and Histories, giving us our most penetrating account of the early Caesars. His pithy style and political insight are unmatched.",
        "تاكيتوس (56-120م) كتب 'الحوليات' و'التواريخ'، فأعطانا أعمق رواية للقياصرة الأوائل. وأسلوبه المكثف وبصيرته السياسية لا تُجارى.",
        "figure", "ancient", ["IT"], 56, 120, None, None, "56-120 AD", "", True)

    # ===========================================================
    # VIKINGS & NORDIC (additional)
    # ===========================================================
    add("Ragnar Lothbrok", "راغنار لوثبروك",
        "Legendary Viking king; raider of Paris.",
        "ملك الفايكنغ الأسطوري وغازي باريس.",
        "Ragnar (9th c. AD), legendary Norse king, led the first great Viking raids on the Anglo-Saxon kingdoms and France, sacking Paris in 845 AD and inspiring the Viking Age.",
        "راغنار (ق 9م) ملك نوردي أسطوري، قاد أولى غارات الفايكنغ الكبرى على إنجلترا وفرنسا، ونهب باريس 845م، فأشعل عصر الفايكنغ.",
        "figure", "medieval", ["DK", "FR"], 800, 865, None, None, "9th c. AD", "", True)

    add("Rollo of Normandy", "رولّو نورماندي",
        "Viking who founded Normandy.",
        "الفايكنغي مؤسس نورماندي.",
        "Rollo (846-930 AD), Norse warlord, signed the Treaty of Saint-Clair-sur-Epte with Charles the Simple in 911, founding the Duchy of Normandy. He is the great-great-great-grandfather of William the Conqueror.",
        "رولّو (846-930م) قائد نوردي، وقّع معاهدة سان كلير سور إبت مع شارل البسيط 911م مؤسساً دوقية نورماندي. وهو جد ويليام الفاتح من الجد الرابع.",
        "figure", "medieval", ["FR", "NO"], 846, 930, None, None, "846-930 AD", "", True)

    add("Erik the Red", "إريك الأحمر",
        "Norse explorer who settled Greenland.",
        "مستكشف نوردي مستوطن جرينلاند.",
        "Erik the Red (950-1003 AD), exiled from Iceland for manslaughter, discovered and named Greenland in 982 AD, founding the first European settlement there.",
        "إريك الأحمر (950-1003م) نُفي من آيسلندا لقتله رجلاً، فاكتشف جرينلاند 982م وسماها، وأسس أول مستوطنة أوروبية فيها.",
        "figure", "medieval", ["IS"], 950, 1003, None, None, "950-1003 AD", "", True)

    add("Leif Erikson", "ليف إريكسون",
        "First European in North America.",
        "أول أوروبي يصل أمريكا الشمالية.",
        "Leif Erikson (970-1020 AD), son of Erik the Red, sailed from Greenland to Vinland (North America) around 1000 AD — 500 years before Columbus, founding the L'Anse aux Meadows settlement.",
        "ليف إريكسون (970-1020م) ابن إريك الأحمر، أبحر من جرينلاند إلى فينلاند (أمريكا الشمالية) نحو 1000م قبل كولومبوس بـ500 سنة، وأسس مستوطنة لانس أو ميدوز.",
        "figure", "medieval", ["IS", "CA"], 970, 1020, None, None, "970-1020 AD", "", True)

    add("Harald Hardrada", "هارالد هاردرادا",
        "Last great Viking king.",
        "آخر ملوك الفايكنغ العظام.",
        "Harald Hardrada (1015-1066), king of Norway, served in the Byzantine Varangian Guard, invaded England in 1066 and was killed at Stamford Bridge — traditionally marking the end of the Viking Age.",
        "هارالد هاردرادا (1015-1066) ملك النرويج، خدم في الحرس الفارانجي البيزنطي، وغزا إنجلترا 1066م وقُتل في ستامفورد بريدج، الذي يُعدّ نهاية عصر الفايكنغ.",
        "figure", "medieval", ["NO", "GB"], 1015, 1066, 9, 25, "25 September 1066 (killed)", "", True)

    add("Cnut the Great", "كانوت العظيم",
        "King of England, Denmark, Norway.",
        "ملك إنجلترا والدنمارك والنرويج.",
        "Cnut the Great (995-1035) ruled the North Sea Empire encompassing England, Denmark, Norway and parts of Sweden — a unique unified Norse realm.",
        "كانوت العظيم (995-1035) حكم 'إمبراطورية بحر الشمال' الجامعة لإنجلترا والدنمارك والنرويج وأجزاء من السويد، مملكة نوردية موحدة فريدة.",
        "figure", "medieval", ["DK", "GB", "NO"], 995, 1035, 11, 12, "12 November 1035 (passed)", "", True)

    add("Sweyn Forkbeard", "سفين ذو اللحية المشقوقة",
        "First Viking King of England.",
        "أول ملك فايكنغ لإنجلترا.",
        "Sweyn Forkbeard (960-1014), King of Denmark and Norway, conquered England in 1013 — becoming its first Viking king, just five weeks before his sudden death.",
        "سفين ذو اللحية المشقوقة (960-1014) ملك الدنمارك والنرويج، فتح إنجلترا 1013م فصار أول ملك فايكنغ لها، لخمسة أسابيع قبل وفاته المفاجئة.",
        "figure", "medieval", ["DK", "GB"], 960, 1014, 2, 3, "3 February 1014 (passed)", "", True)

    add("Lagertha the Shield-maiden", "لاجيرثا محاربة الدرع",
        "Legendary Viking warrior-woman.",
        "محاربة الفايكنغ الأسطورية.",
        "Lagertha (9th c. AD), per Saxo Grammaticus, was a renowned shield-maiden who fought alongside men, saved Ragnar Lothbrok in battle, and ruled her own Norwegian domain.",
        "لاجيرثا (ق 9م) بحسب ساكسو غراماتيكوس، محاربة درع شهيرة قاتلت إلى جانب الرجال، وأنقذت راغنار لوثبروك، وحكمت إقليمها النرويجي.",
        "figure", "medieval", ["NO"], 800, 870, None, None, "9th c. AD", "", True)

    add("Snorri Sturluson", "سنوري ستورلوسون",
        "Icelandic historian; author of Prose Edda.",
        "مؤرخ آيسلندي صاحب 'إدا النثرية'.",
        "Snorri Sturluson (1179-1241), Icelandic chieftain and law-speaker, wrote the Prose Edda — our primary source for Norse mythology — and Heimskringla, the chronicle of Norway's kings.",
        "سنوري ستورلوسون (1179-1241) زعيم آيسلندي وناطق قانون، ألف 'إدا النثرية' مصدرنا الأهم للميثولوجيا النوردية، و'هيمسكرينغلا' سجل ملوك النرويج.",
        "figure", "medieval", ["IS"], 1179, 1241, 9, 23, "23 September 1241 (killed)", "", True)

    add("Aud the Deep-Minded", "آود العميقة",
        "Founding settler of Iceland.",
        "من مؤسسي الاستيطان في آيسلندا.",
        "Aud the Deep-Minded (834-900 AD), daughter of a Norse chieftain, led her family by sea to settle Iceland — a rare leadership role for a woman of her era, and one of Iceland's founders.",
        "آود العميقة (834-900م) ابنة زعيم نوردي، قادت عائلتها بحراً لاستيطان آيسلندا، دور قيادي نادر لامرأة في عصرها، ومن مؤسسي آيسلندا.",
        "figure", "medieval", ["IS", "NO"], 834, 900, None, None, "834-900 AD", "", True)

    # ===========================================================
    # AMAZIGH (BERBER) FIGURES
    # ===========================================================
    add("King Masinissa", "الملك ماسينيسا",
        "Greatest king of Numidia; ally of Rome.",
        "أعظم ملوك نوميديا وحليف روما.",
        "Masinissa (238-148 BC), Amazigh king of Numidia, allied with Rome to defeat Carthage at Zama. He unified Numidia and ruled for 54 years, leaving a sophisticated state.",
        "ماسينيسا (238-148 ق.م) ملك نوميديا الأمازيغي، تحالف مع روما لهزيمة قرطاج في زاما. وحّد نوميديا وحكم 54 سنة تاركاً دولة متطورة.",
        "figure", "ancient", ["DZ", "TN"], -238, -148, None, None, "238-148 BC", "", True)

    add("Jugurtha", "يوغرطة",
        "Numidian king who defied Rome.",
        "ملك نوميدي تحدى روما.",
        "Jugurtha (160-104 BC), grandson of Masinissa, fought the Romans for seven years in the Jugurthine War, exposing Roman corruption before being betrayed and starved to death in a Roman prison.",
        "يوغرطة (160-104 ق.م) حفيد ماسينيسا، قاتل الرومان سبع سنوات في حرب يوغرطة، وفضح فساد روما قبل أن يُخان ويُترك ليموت جوعاً في سجن روماني.",
        "figure", "ancient", ["DZ", "TN"], -160, -104, None, None, "160-104 BC", "", True)

    add("Juba II", "يوبا الثاني",
        "Scholar-king of Mauretania.",
        "ملك موريتانيا العالم.",
        "Juba II (52 BC - 23 AD), educated in Rome and married to Cleopatra Selene II (daughter of Cleopatra), ruled Mauretania as a scholar-king, authoring works on geography and history.",
        "يوبا الثاني (52 ق.م - 23م) تعلم في روما وتزوج كليوباترا سيليني الثانية ابنة كليوباترا، حكم موريتانيا ملكاً عالماً وألف في الجغرافيا والتاريخ.",
        "figure", "ancient", ["MA", "DZ"], -52, 23, None, None, "52 BC - 23 AD", "", True)

    add("Kahina (Dihya)", "الكاهنة ديهيا",
        "Berber warrior-queen who fought the Arab conquest.",
        "الملكة المحاربة التي تصدت للفتح العربي.",
        "Dihya 'al-Kahina' (d. 704 AD), queen of the Aurès Mountains, led Berber resistance against the Umayyad Arab conquest of North Africa. She defeated several armies before her final stand and death in battle.",
        "ديهيا 'الكاهنة' (ت 704م) ملكة جبال الأوراس، قادت المقاومة الأمازيغية ضد الفتح العربي الأموي لشمال أفريقيا. هزمت جيوشاً قبل ثباتها الأخير ومقتلها في المعركة.",
        "figure", "medieval", ["DZ", "TN"], 640, 704, None, None, "d. 704 AD", "", True)

    add("Kusaila", "كسيلة",
        "Berber chieftain who defied Uqba ibn Nafi.",
        "زعيم أمازيغي تحدى عقبة بن نافع.",
        "Kusaila (d. 686 AD), chief of the Awraba tribe, defeated and killed Uqba ibn Nafi at the Battle of Vescera in 683 AD, briefly halting Arab expansion in North Africa.",
        "كسيلة (ت 686م) زعيم قبيلة أوربة، هزم وقتل عقبة بن نافع في معركة تهودة 683م، فأوقف مؤقتاً التوسع العربي في شمال أفريقيا.",
        "figure", "medieval", ["DZ", "TN"], 620, 686, None, None, "d. 686 AD", "", True)

    add("Yusuf ibn Tashfin", "يوسف بن تاشفين",
        "Founder of the Almoravid empire.",
        "مؤسس الإمبراطورية المرابطية.",
        "Yusuf ibn Tashfin (1009-1106), Berber Almoravid sultan, founded Marrakesh in 1062, unified the Maghreb, crossed into al-Andalus and crushed Castile at Sagrajas in 1086.",
        "يوسف بن تاشفين (1009-1106) سلطان المرابطين الأمازيغي، أسس مراكش 1062م، ووحّد المغرب، وعبر إلى الأندلس وسحق قشتالة في الزلاقة 1086م.",
        "figure", "medieval", ["MA", "ES"], 1009, 1106, 9, 4, "4 September 1106 (passed)", "", True)

    add("Abd El-Krim El Khattabi", "عبد الكريم الخطابي",
        "Leader of the Rif War against Spain/France.",
        "قائد حرب الريف ضد إسبانيا وفرنسا.",
        "Abd El-Krim El Khattabi (1882-1963), Riffian Berber leader, proclaimed the Republic of the Rif and crushed Spanish armies at Annual in 1921 — an inspiration to anti-colonial movements worldwide.",
        "عبد الكريم الخطابي (1882-1963) زعيم ريفي أمازيغي، أعلن جمهورية الريف وسحق الإسبان في أنوال 1921م، ملهماً حركات التحرر حول العالم.",
        "figure", "contemporary", ["MA", "ES"], 1882, 1963, 2, 6, "6 February 1963 (passed)", "", True)

    add("Lalla Fatma N'Soumer", "للا فاطمة نسومر",
        "Berber resistance leader against the French.",
        "قائدة المقاومة الأمازيغية ضد الفرنسيين.",
        "Lalla Fatma N'Soumer (1830-1863), Kabyle Berber heroine, led the resistance of the Kabylia mountains against the French conquest from 1854. Captured in 1857, she died in detention.",
        "للا فاطمة نسومر (1830-1863) بطلة أمازيغية قبائلية، قادت مقاومة جبال القبائل ضد الفتح الفرنسي من 1854م. أُسرت 1857م وتوفيت في الاحتجاز.",
        "figure", "contemporary", ["DZ", "FR"], 1830, 1863, None, None, "1830-1863", "", True)

    add("Massinissa Cuisine Berber heritage", "ماسينيسا التراث الأمازيغي",
        "Amazigh civilizational continuity from antiquity to today.",
        "استمرارية الحضارة الأمازيغية من الأقدمين إلى اليوم.",
        "The Amazigh (Berber) peoples — from the Numidian kings of antiquity through Tariq ibn Ziyad, Ibn Khaldun, Ibn Battuta, Abd El-Krim, to modern figures like Mouloud Mammeri and Zinedine Zidane — have shaped North African and global history for over 3,000 years.",
        "الأمازيغ — من ملوك نوميديا قديماً مروراً بطارق بن زياد وابن خلدون وابن بطوطة وعبد الكريم، إلى مولود معمري وزين الدين زيدان — صاغوا تاريخ شمال أفريقيا والعالم على مدى 3000 سنة.",
        "history", "contemporary", ["MA", "DZ", "TN", "LY"], -3000, 2025, None, None, "3,000+ years", "", True)

    # ===========================================================
    # MORE KEY GLOBAL FIGURES (Asia, philosophy, women)
    # ===========================================================
    add("Ashoka's Pillars", "أعمدة أشوكا",
        "Ashoka's pillars and rock edicts spread Buddhism.",
        "أعمدة أشوكا ونقوشه نشرت البوذية.",
        "After the Kalinga War, Emperor Ashoka renounced violence and erected pillars and rock edicts across his empire — the first written record of governance through compassion in human history.",
        "بعد حرب كالينغا، نبذ الإمبراطور أشوكا العنف ونصب الأعمدة والنقوش في إمبراطوريته، أول سجل مكتوب لحكم بالرحمة في تاريخ البشرية.",
        "history", "ancient", ["IN"], -262, -232, None, None, "262-232 BC", "", True)

    add("Tang Dynasty's Golden Age", "العصر الذهبي لأسرة تانغ",
        "China's most cosmopolitan era.",
        "أكثر عصور الصين تعدداً ثقافياً.",
        "The Tang Dynasty (618-907 AD) was China's golden age — Chang'an was the world's largest city, the Silk Road flourished, and the empress Wu Zetian became China's only female monarch.",
        "بلغت أسرة تانغ (618-907م) أوج الصين الذهبي — كانت تشانغآن أكبر مدن العالم، وازدهر طريق الحرير، وصارت وو زيتيان الإمبراطورة الوحيدة للصين.",
        "history", "medieval", ["CN"], 618, 907, None, None, "618-907 AD", "", True)

    add("Empress Wu Zetian", "الإمبراطورة وو زيتيان",
        "China's only female emperor.",
        "الإمبراطورة الوحيدة للصين.",
        "Wu Zetian (624-705 AD) was the only woman in Chinese history to rule in her own right as emperor. She reformed civil service, patronized Buddhism, and expanded the Tang Empire.",
        "وو زيتيان (624-705م) المرأة الوحيدة في تاريخ الصين حكمت بصفتها إمبراطورة. أصلحت الخدمة المدنية ورعت البوذية ووسّعت إمبراطورية تانغ.",
        "figure", "medieval", ["CN"], 624, 705, 12, 16, "16 December 705 AD (passed)", "", True)

    add("Genghis Khan's Mongol Empire", "إمبراطورية جنكيز خان",
        "Largest contiguous land empire in history.",
        "أكبر إمبراطورية متصلة الأراضي في التاريخ.",
        "Under Genghis Khan (1162-1227) and his successors, the Mongol Empire reached from Korea to Hungary — 24 million km² — facilitating the largest exchange of goods, technology, and disease in human history.",
        "تحت جنكيز خان (1162-1227) وخلفائه، امتدت الإمبراطورية المغولية من كوريا إلى المجر — 24 مليون كم² — وأتاحت أكبر تبادل بضائع وتقنيات وأمراض في تاريخ البشرية.",
        "history", "medieval", ["CN", "RU"], 1206, 1368, None, None, "1206-1368 AD", "", True)

    add("Hatshepsut", "حتشبسوت",
        "Female pharaoh of Egypt's 18th dynasty.",
        "الفرعون الأنثى للأسرة الثامنة عشرة.",
        "Hatshepsut (1507-1458 BC) was one of the most successful pharaohs — reigning 22 years, expanding trade, and erecting the magnificent mortuary temple at Deir el-Bahari.",
        "حتشبسوت (1507-1458 ق.م) من أنجح الفراعنة، حكمت 22 سنة ووسّعت التجارة وأقامت معبدها الجنائزي العظيم في الدير البحري.",
        "figure", "ancient", ["EG"], -1507, -1458, None, None, "1507-1458 BC", "", True)

    add("Joan of Arc canonized", "تطويب جان دارك قديسة",
        "The Maid of Orléans made a saint in 1920.",
        "عذراء أورليان قديسة عام 1920.",
        "Joan of Arc (1412-1431), burned at the stake at age 19, was canonized by Pope Benedict XV on 16 May 1920 — nearly 500 years after her martyrdom — and is co-patroness of France.",
        "جان دارك (1412-1431) أُحرقت وهي في التاسعة عشرة، فطوّبها البابا بنديكت الخامس عشر قديسة في 16 مايو 1920 بعد 500 سنة من استشهادها، وهي شفيعة فرنسا المشاركة.",
        "religion", "contemporary", ["FR"], 1920, None, 5, 16, "16 May 1920", "", True)

    add("Sappho's poetry", "شعر صافو",
        "Lyric poetry of love and longing.",
        "شعر صافو في الحب والحنين.",
        "Sappho (630-570 BC) of Lesbos was hailed by Plato as 'the tenth Muse'. Of nine books of lyric poetry, only fragments survive — yet they shape Western love poetry to this day.",
        "صافو (630-570 ق.م) من ليسبوس، أسماها أفلاطون 'الموسى العاشرة'. من تسعة كتب من شعرها الغنائي، نجت شذرات فقط، تشكل شعر الحب الغربي حتى اليوم.",
        "figure", "ancient", ["GR"], -630, -570, None, None, "630-570 BC", "", True)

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
