"""Backend API regression tests for Evento (Chronicle) app."""
import os
import time
import uuid
import pytest
import requests

BASE_URL = os.environ.get("EXPO_PUBLIC_BACKEND_URL", "https://chrono-world-4.preview.emergentagent.com").rstrip("/")
ADMIN_EMAIL = "admin@chronicle.app"
ADMIN_PASSWORD = "Chronicle2026!"


@pytest.fixture(scope="session")
def api():
    s = requests.Session()
    s.headers.update({"Content-Type": "application/json"})
    return s


@pytest.fixture(scope="session")
def admin_token(api):
    r = api.post(f"{BASE_URL}/api/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
    assert r.status_code == 200, f"admin login failed: {r.status_code} {r.text}"
    data = r.json()
    assert data["user"]["role"] == "admin"
    assert data["user"]["subscription_status"] in ("active", "trialing")
    return data["token"]


@pytest.fixture(scope="session")
def free_user(api):
    email = f"TEST_free_{uuid.uuid4().hex[:8]}@example.com"
    r = api.post(f"{BASE_URL}/api/auth/register", json={"email": email, "password": "secret123", "name": "Free TEST"})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture(scope="session")
def premium_user(api):
    email = f"TEST_prem_{uuid.uuid4().hex[:8]}@example.com"
    r = api.post(f"{BASE_URL}/api/auth/register", json={"email": email, "password": "secret123", "name": "Prem TEST"})
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    r2 = api.post(f"{BASE_URL}/api/subscription/start-trial",
                  json={"plan": "monthly", "payment_method": "card"},
                  headers={"Authorization": f"Bearer {token}"})
    assert r2.status_code == 200, r2.text
    assert r2.json()["status"] == "trialing"
    return {"token": token, "user": r.json()["user"]}


# ---------- Public / meta ----------
class TestMeta:
    def test_eras(self, api):
        r = api.get(f"{BASE_URL}/api/eras")
        assert r.status_code == 200
        data = r.json()
        keys = {e["key"] for e in data}
        assert {"prehistoric", "primeval", "ancient", "medieval", "modern", "contemporary"} <= keys

    def test_countries_seeded(self, api):
        r = api.get(f"{BASE_URL}/api/countries")
        assert r.status_code == 200
        rows = r.json()
        assert len(rows) >= 60, f"Expected ~67 countries, got {len(rows)}"
        # Check multilang
        sample = rows[0]
        assert "code" in sample and "name" in sample
        assert "en" in sample["name"] and "ar" in sample["name"]
        # no mongodb _id
        assert "_id" not in sample

    def test_country_by_code(self, api):
        r = api.get(f"{BASE_URL}/api/countries/FR")
        assert r.status_code == 200
        assert r.json()["code"] == "FR"

    def test_country_not_found(self, api):
        r = api.get(f"{BASE_URL}/api/countries/ZZ")
        assert r.status_code == 404


# ---------- Auth ----------
class TestAuth:
    def test_admin_login(self, admin_token):
        assert admin_token

    def test_me(self, api, admin_token):
        r = api.get(f"{BASE_URL}/api/auth/me", headers={"Authorization": f"Bearer {admin_token}"})
        assert r.status_code == 200
        body = r.json()
        assert body["email"] == ADMIN_EMAIL
        assert body["role"] == "admin"

    def test_me_unauthed(self, api):
        r = api.get(f"{BASE_URL}/api/auth/me")
        assert r.status_code == 401

    def test_login_bad_password(self, api):
        r = api.post(f"{BASE_URL}/api/auth/login", json={"email": ADMIN_EMAIL, "password": "wrong"})
        assert r.status_code == 401

    def test_register_dup(self, api, free_user):
        r = api.post(f"{BASE_URL}/api/auth/register",
                     json={"email": free_user["user"]["email"], "password": "another", "name": "x"})
        assert r.status_code == 400


# ---------- Events ----------
class TestEvents:
    def test_list_events_anon(self, api):
        r = api.get(f"{BASE_URL}/api/events?limit=5")
        assert r.status_code == 200
        rows = r.json()
        assert len(rows) > 0
        for ev in rows:
            # anon = free → story redacted, locked True
            assert ev.get("locked") is True
            assert all(v == "" for v in ev["story"].values())
            assert "_id" not in ev

    def test_list_events_free_locked(self, api, free_user):
        r = api.get(f"{BASE_URL}/api/events?limit=5",
                    headers={"Authorization": f"Bearer {free_user['token']}"})
        assert r.status_code == 200
        for ev in r.json():
            assert ev["locked"] is True
            assert ev["story"]["en"] == ""

    def test_list_events_premium_full(self, api, premium_user):
        r = api.get(f"{BASE_URL}/api/events?limit=5",
                    headers={"Authorization": f"Bearer {premium_user['token']}"})
        assert r.status_code == 200
        rows = r.json()
        assert any(ev["story"]["en"] for ev in rows), "Premium should see at least one story populated"
        for ev in rows:
            assert ev["locked"] is False

    def test_filter_category(self, api):
        r = api.get(f"{BASE_URL}/api/events?category=sports&limit=20")
        assert r.status_code == 200
        for ev in r.json():
            assert ev["category"] == "sports"

    def test_filter_era(self, api):
        r = api.get(f"{BASE_URL}/api/events?era=ancient&limit=20")
        assert r.status_code == 200
        for ev in r.json():
            assert ev["era"] == "ancient"

    def test_filter_country(self, api):
        r = api.get(f"{BASE_URL}/api/events?country=FR&limit=20")
        assert r.status_code == 200
        for ev in r.json():
            assert "FR" in ev["country_codes"]

    def test_search_q(self, api):
        r = api.get(f"{BASE_URL}/api/events?q=rome")
        assert r.status_code == 200
        # at least events that match should exist (Rome conquest)
        assert isinstance(r.json(), list)

    def test_on_this_day(self, api):
        r = api.get(f"{BASE_URL}/api/events/on-this-day")
        assert r.status_code == 200
        assert isinstance(r.json(), list)

    def test_get_event_by_id_free_locked(self, api, free_user):
        first = api.get(f"{BASE_URL}/api/events?limit=1").json()[0]
        r = api.get(f"{BASE_URL}/api/events/{first['id']}",
                    headers={"Authorization": f"Bearer {free_user['token']}"})
        assert r.status_code == 200
        ev = r.json()
        assert ev["locked"] is True
        assert ev["story"]["en"] == ""

    def test_get_event_by_id_premium(self, api, premium_user):
        # Find a seeded event that actually has a story so we can verify unlock
        rows = api.get(f"{BASE_URL}/api/events?limit=20",
                       headers={"Authorization": f"Bearer {premium_user['token']}"}).json()
        target = next((e for e in rows if e["story"]["en"]), None)
        assert target is not None
        r = api.get(f"{BASE_URL}/api/events/{target['id']}",
                    headers={"Authorization": f"Bearer {premium_user['token']}"})
        assert r.status_code == 200
        ev = r.json()
        assert ev["locked"] is False
        assert ev["story"]["en"] != ""

    def test_event_not_found(self, api):
        r = api.get(f"{BASE_URL}/api/events/nonexistent-id")
        assert r.status_code == 404


# ---------- Search ----------
class TestSearch:
    def test_search_endpoint_rome(self, api):
        r = api.get(f"{BASE_URL}/api/search?q=rome")
        assert r.status_code == 200
        body = r.json()
        assert "events" in body and "countries" in body

    def test_search_ali(self, api):
        r = api.get(f"{BASE_URL}/api/search?q=ali")
        assert r.status_code == 200

    def test_search_short_query(self, api):
        r = api.get(f"{BASE_URL}/api/search?q=a")
        assert r.status_code == 200
        assert r.json() == {"events": [], "countries": []}


# ---------- Likes & Comments ----------
class TestLikesComments:
    def test_like_toggle(self, api, free_user):
        ev_id = api.get(f"{BASE_URL}/api/events?limit=1").json()[0]["id"]
        h = {"Authorization": f"Bearer {free_user['token']}"}
        r1 = api.post(f"{BASE_URL}/api/events/{ev_id}/like", headers=h)
        assert r1.status_code == 200
        assert r1.json()["liked"] is True
        r2 = api.get(f"{BASE_URL}/api/events/{ev_id}/liked", headers=h)
        assert r2.json()["liked"] is True
        # toggle off
        r3 = api.post(f"{BASE_URL}/api/events/{ev_id}/like", headers=h)
        assert r3.json()["liked"] is False

    def test_comment_free_blocked(self, api, free_user):
        ev_id = api.get(f"{BASE_URL}/api/events?limit=1").json()[0]["id"]
        h = {"Authorization": f"Bearer {free_user['token']}"}
        r = api.post(f"{BASE_URL}/api/events/{ev_id}/comments",
                     json={"text": "TEST nope"}, headers=h)
        assert r.status_code == 403

    def test_comment_premium_ok(self, api, premium_user):
        ev_id = api.get(f"{BASE_URL}/api/events?limit=1").json()[0]["id"]
        h = {"Authorization": f"Bearer {premium_user['token']}"}
        r = api.post(f"{BASE_URL}/api/events/{ev_id}/comments",
                     json={"text": "TEST premium comment"}, headers=h)
        assert r.status_code == 200, r.text
        assert r.json()["text"] == "TEST premium comment"
        # list
        r2 = api.get(f"{BASE_URL}/api/events/{ev_id}/comments")
        assert r2.status_code == 200
        assert any(c["text"] == "TEST premium comment" for c in r2.json())


# ---------- Subscription ----------
class TestSubscription:
    def test_start_trial_and_cancel(self, api):
        email = f"TEST_sub_{uuid.uuid4().hex[:8]}@example.com"
        r = api.post(f"{BASE_URL}/api/auth/register",
                     json={"email": email, "password": "secret123", "name": "Sub TEST"})
        token = r.json()["token"]
        h = {"Authorization": f"Bearer {token}"}
        rt = api.post(f"{BASE_URL}/api/subscription/start-trial",
                      json={"plan": "yearly", "payment_method": "card"}, headers=h)
        assert rt.status_code == 200
        assert rt.json()["status"] == "trialing"
        # verify on /me
        me = api.get(f"{BASE_URL}/api/auth/me", headers=h).json()
        assert me["subscription_status"] == "trialing"
        assert me["subscription_plan"] == "yearly"
        # cancel
        rc = api.post(f"{BASE_URL}/api/subscription/cancel", headers=h)
        assert rc.status_code == 200
        assert rc.json()["status"] == "cancelled"


# ---------- Admin CRUD ----------
class TestAdminCRUD:
    def test_non_admin_forbidden(self, api, free_user):
        h = {"Authorization": f"Bearer {free_user['token']}"}
        body = _event_body("TEST forbidden")
        r = api.post(f"{BASE_URL}/api/events", json=body, headers=h)
        assert r.status_code == 403

    def test_admin_create_update_delete(self, api, admin_token):
        h = {"Authorization": f"Bearer {admin_token}"}
        body = _event_body("TEST admin event")
        r = api.post(f"{BASE_URL}/api/events", json=body, headers=h)
        assert r.status_code == 200, r.text
        ev = r.json()
        assert ev["title"]["en"] == "TEST admin event"
        ev_id = ev["id"]
        # update
        body2 = {**body, "title": {**body["title"], "en": "TEST admin event UPDATED"}}
        ru = api.put(f"{BASE_URL}/api/events/{ev_id}", json=body2, headers=h)
        assert ru.status_code == 200
        # verify
        rg = api.get(f"{BASE_URL}/api/events/{ev_id}",
                     headers=h)
        assert rg.json()["title"]["en"] == "TEST admin event UPDATED"
        # delete
        rd = api.delete(f"{BASE_URL}/api/events/{ev_id}", headers=h)
        assert rd.status_code == 200
        # confirm gone
        rg2 = api.get(f"{BASE_URL}/api/events/{ev_id}")
        assert rg2.status_code == 404


def _event_body(title_en):
    return {
        "title": {"en": title_en, "ar": "", "fr": "", "es": "", "pt": ""},
        "summary": {"en": "TEST summary", "ar": "", "fr": "", "es": "", "pt": ""},
        "story": {"en": "TEST story body", "ar": "", "fr": "", "es": "", "pt": ""},
        "category": "history",
        "era": "modern",
        "country_codes": ["FR"],
        "year_start": 1789,
        "year_end": None,
        "month": 7,
        "day": 14,
        "date_label": "TEST date",
        "image_url": "",
        "is_premium": True,
    }
