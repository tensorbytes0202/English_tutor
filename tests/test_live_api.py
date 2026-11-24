import re
import sqlite3

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from admin import auth, db
from admin.api import router as admin_router
from conftest import PASSWORD
from live import api as live_api

CODE = re.compile(r"^[A-HJ-NP-Z2-9]{6}$")  # no 0, O, 1, I: easy to read off a board


class FakeManager:
    def __init__(self):
        self.running, self.calls = {}, []

    async def start(self, class_id, **options):
        self.calls.append(("start", class_id, options))
        self.running[class_id] = True

    async def stop(self, class_id):
        self.calls.append(("stop", class_id))
        self.running.pop(class_id, None)

    def is_running(self, class_id):
        return class_id in self.running


@pytest.fixture(autouse=True)
def clean_slate():
    live_api.code_throttle.failures.clear()


@pytest.fixture(autouse=True)
def livekit_env(monkeypatch):
    monkeypatch.setenv("LIVEKIT_URL", "ws://127.0.0.1:7880")
    monkeypatch.setenv("LIVEKIT_API_KEY", "devkey")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "s" * 40)


REAL_REACHABLE = live_api.livekit_reachable


@pytest.fixture(autouse=True)
def livekit_is_up(monkeypatch):
    monkeypatch.setattr(live_api, "livekit_reachable", lambda url: True)


@pytest.fixture
def world(database):
    app = FastAPI()
    auth.install(app)
    app.include_router(admin_router)
    manager = FakeManager()
    app.include_router(live_api.make_router(manager))
    admin = TestClient(app)
    auth.create_user("asha", PASSWORD, "admin")
    admin.post("/api/auth/login", json={"username": "asha", "password": PASSWORD})
    class_id = admin.post("/api/admin/classes", json={"name": "Class 6B", "grade": 6}).json()["id"]
    ids = [admin.post(f"/api/admin/classes/{class_id}/students", json={"first_name": n, "last_name": ln}).json()["id"]
           for n, ln in (("Diya", "Sharma"), ("Diya", "Patel"), ("Kabir", ""))]
    code = [c for c in admin.get("/api/admin/classes").json() if c["id"] == class_id][0]["join_code"]
    return {"admin": admin, "public": TestClient(app), "class_id": class_id, "ids": ids, "code": code, "manager": manager, "app": app}


# ---- join codes ----

def test_every_class_gets_a_short_readable_unique_code(database):
    app = FastAPI()
    auth.install(app)
    app.include_router(admin_router)
    c = TestClient(app)
    auth.create_user("asha", PASSWORD, "admin")
    c.post("/api/auth/login", json={"username": "asha", "password": PASSWORD})
    for i in range(30):
        c.post("/api/admin/classes", json={"name": f"Class {i}", "grade": 3})
    codes = [x["join_code"] for x in c.get("/api/admin/classes").json()]
    assert len(set(codes)) == 30 and all(CODE.match(x) for x in codes)


def test_an_old_database_without_codes_is_upgraded_and_filled(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript("create table classes (id integer primary key, name text not null unique, grade integer not null, teacher text not null default '');"
                      "insert into classes (name, grade) values ('Class 1A', 1), ('Class 2A', 2);")
    old.commit()
    old.close()
    monkeypatch.setattr(db, "DB_PATH", path)
    db.init()
    db.init()  # running it again must not fail
    with db.connect() as conn:
        codes = [r["join_code"] for r in conn.execute("select join_code from classes")]
    assert len(set(codes)) == 2 and all(CODE.match(c) for c in codes)


# ---- students joining ----

def test_the_roster_for_a_code_shows_first_names_and_tells_same_names_apart(world):
    data = world["public"].get("/api/live/roster", params={"code": world["code"]}).json()
    assert data["class"] == "Class 6B"
    assert sorted(s["name"] for s in data["students"]) == ["Diya P.", "Diya S.", "Kabir"]  # a surname initial only where two share a first name


def test_the_code_is_not_case_sensitive_and_spaces_are_ignored(world):
    spaced = f" {world['code'].lower()} "
    assert world["public"].get("/api/live/roster", params={"code": spaced}).status_code == 200


def test_a_wrong_code_is_refused_without_saying_which_codes_exist(world):
    r = world["public"].get("/api/live/roster", params={"code": "ZZZZZZ"})
    assert r.status_code == 404 and "code" in r.json()["detail"].lower()


def test_guessing_codes_is_slowed_down(world):
    auth.reset_throttles()
    live_api.code_throttle.failures.clear()
    statuses = [world["public"].get("/api/live/roster", params={"code": f"ZZZZ{i:02d}"}).status_code for i in range(15)]
    assert statuses[:10] == [404] * 10 and 429 in statuses[10:]


def test_a_student_who_joins_gets_a_microphone_only_token_for_their_own_class(world):
    r = world["public"].post("/api/live/join", json={"code": world["code"], "student_id": world["ids"][0]})
    assert r.status_code == 200
    body = r.json()
    claims = jwt.decode(body["token"], "s" * 40, algorithms=["HS256"], options={"verify_aud": False})
    assert claims["sub"] == f"student:{world['ids'][0]}" and claims["video"]["room"] == f"class-{world['class_id']}"
    assert claims["video"]["canPublishSources"] == ["microphone"] and not claims["video"].get("canSubscribe", True)
    assert body["url"] == "ws://127.0.0.1:7880" and body["name"] == "Diya S."


def test_a_student_from_another_class_cannot_use_this_code(world):
    admin = world["admin"]
    other = admin.post("/api/admin/classes", json={"name": "Class 7A", "grade": 7}).json()["id"]
    stranger = admin.post(f"/api/admin/classes/{other}/students", json={"first_name": "Aarav"}).json()["id"]
    r = world["public"].post("/api/live/join", json={"code": world["code"], "student_id": stranger})
    assert r.status_code == 404


# ---- teachers ----

def test_a_signed_in_teacher_gets_tokens_for_themselves_and_the_board(world):
    r = world["admin"].post("/api/live/teacher", json={"class_id": world["class_id"]})
    body = r.json()
    teacher = jwt.decode(body["teacher_token"], "s" * 40, algorithms=["HS256"], options={"verify_aud": False})
    board = jwt.decode(body["board_token"], "s" * 40, algorithms=["HS256"], options={"verify_aud": False})
    assert teacher["sub"] == "teacher:asha" and board["sub"] == f"board:{world['class_id']}" and teacher["video"]["room"] == board["video"]["room"]


def test_nobody_else_can_get_teacher_tokens_or_start_a_class(world):
    for path in ("/api/live/teacher", "/api/live/start", "/api/live/stop"):
        assert world["public"].post(path, json={"class_id": world["class_id"]}).status_code == 401
    assert world["manager"].calls == []


def test_the_teacher_can_start_and_stop_the_tutor_for_a_class(world):
    assert world["admin"].post("/api/live/start", json={"class_id": world["class_id"], "open_floor": True}).json() == {"running": True}
    assert world["manager"].calls[0] == ("start", world["class_id"], {"open_floor": True, "test_id": 0})
    assert world["admin"].post("/api/live/stop", json={"class_id": world["class_id"]}).json() == {"running": False}


def test_a_class_that_does_not_exist_is_404(world):
    assert world["admin"].post("/api/live/teacher", json={"class_id": 999}).status_code == 404
    assert world["admin"].post("/api/live/start", json={"class_id": 999}).status_code == 404


def test_without_livekit_settings_the_endpoints_say_so(world, monkeypatch):
    monkeypatch.delenv("LIVEKIT_URL")
    assert world["public"].post("/api/live/join", json={"code": world["code"], "student_id": world["ids"][0]}).status_code == 503


def test_the_teacher_response_tells_the_board_the_class_name_and_the_code_to_show(world):
    body = world["admin"].post("/api/live/teacher", json={"class_id": world["class_id"]}).json()
    assert body["class"] == "Class 6B" and body["join_code"] == world["code"]


def test_the_tutor_is_not_started_while_livekit_is_not_running(world, monkeypatch):
    monkeypatch.setattr(live_api, "livekit_reachable", lambda url: False)  # connecting then would crash the whole server
    r = world["admin"].post("/api/live/start", json={"class_id": world["class_id"]})
    assert r.status_code == 503 and "LiveKit" in r.json()["detail"] and world["manager"].calls == []


def test_an_address_with_nothing_listening_is_reported_as_unreachable():
    assert REAL_REACHABLE("ws://127.0.0.1:1") is False
