"""The endpoints a browser uses to join a live class: students with a code, teachers when signed in."""
import socket
from collections import Counter
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from admin import auth, db
from core import config

from . import tokens

code_throttle = auth.Throttle(limit=10)  # wrong codes allowed per place, per five minutes


class JoinIn(BaseModel):
    code: str = Field(min_length=1, max_length=16)
    student_id: int


class ClassIn(BaseModel):
    class_id: int


class StartIn(ClassIn):
    open_floor: bool = False
    test_id: int = 0  # 0: no test, free practice


def livekit_reachable(url):
    """Is anything listening at the LiveKit address? Connecting to a LiveKit that is not running makes its native library panic and
    stop this whole server, so the tutor is only started once this is true."""
    parsed = urlparse(url)
    try:
        with socket.create_connection((parsed.hostname, parsed.port or (443 if parsed.scheme == "wss" else 80)), timeout=2):
            return True
    except OSError:
        return False


def livekit_url():
    try:
        return config.livekit()[0]
    except RuntimeError:
        raise HTTPException(503, "Live audio is not set up on this server yet.") from None


def display_names(rows):
    """First names; a surname initial only where two students would look the same."""
    firsts = Counter(r["first_name"].lower() for r in rows)
    return {r["id"]: (f"{r['first_name']} {r['last_name'][0]}." if firsts[r["first_name"].lower()] > 1 and r["last_name"] else r["first_name"]) for r in rows}


def find_class(conn, code, request):
    place = request.client.host if request.client else "unknown"
    wait = code_throttle.wait(place)
    if wait:
        raise HTTPException(429, "Too many wrong codes. Wait a few minutes.", headers={"Retry-After": str(wait)})
    row = conn.execute("select * from classes where join_code = ?", ("".join(code.split()).upper(),)).fetchone()
    if not row:
        code_throttle.fail(place)
        raise HTTPException(404, "That class code isn't right. Check it and try again.")
    return row


def make_router(manager):
    router = APIRouter(prefix="/api/live")
    staff = Depends(auth.require_role("admin", "teacher"))

    @router.get("/roster")
    def roster(code: str, request: Request):
        with db.connect() as conn:
            cls = find_class(conn, code, request)
            rows = conn.execute("select id, first_name, last_name from students where class_id = ? order by first_name, last_name", (cls["id"],)).fetchall()
        names = display_names(rows)
        return {"class": cls["name"], "students": [{"id": r["id"], "name": names[r["id"]]} for r in rows]}

    @router.post("/join")
    def join(body: JoinIn, request: Request):
        url = livekit_url()
        with db.connect() as conn:
            cls = find_class(conn, body.code, request)
            rows = conn.execute("select id, first_name, last_name from students where class_id = ?", (cls["id"],)).fetchall()
        names = display_names(rows)
        if body.student_id not in names:
            code_throttle.fail(request.client.host if request.client else "unknown")
            raise HTTPException(404, "That student isn't in this class.")
        identity = f"student:{body.student_id}"
        room = tokens.room_name(cls["id"])
        return {"token": tokens.mint("student", identity, room, name=names[body.student_id]), "url": url, "room": room,
                "identity": identity, "name": names[body.student_id]}

    def known_class(class_id):
        with db.connect() as conn:
            if not conn.execute("select 1 from classes where id = ?", (class_id,)).fetchone():
                raise HTTPException(404, "That class doesn't exist.")

    @router.get("/classes")
    def classes(user=staff):
        with db.connect() as conn:
            return [{"id": r["id"], "name": r["name"]} for r in conn.execute("select id, name from classes order by name")]

    @router.get("/tests")
    def class_tests(class_id: int, user=staff):
        """The tests a class has, for the teacher to pick one when starting the tutor."""
        with db.connect() as conn:
            rows = conn.execute("select id, title, kind from tests where class_id = ? order by id desc", (class_id,)).fetchall()
        return [dict(r) for r in rows]

    @router.post("/teacher")
    def teacher(body: ClassIn, user=staff):
        url = livekit_url()
        with db.connect() as conn:
            cls = conn.execute("select name, join_code from classes where id = ?", (body.class_id,)).fetchone()
        if not cls:
            raise HTTPException(404, "That class doesn't exist.")
        room = tokens.room_name(body.class_id)
        return {"url": url, "room": room, "class": cls["name"], "join_code": cls["join_code"], "teacher_token": tokens.mint("teacher", f"teacher:{user['username']}", room),
                "board_token": tokens.mint("board", f"board:{body.class_id}", room)}

    @router.post("/start")
    async def start(body: StartIn, user=staff):
        known_class(body.class_id)
        if body.test_id:
            with db.connect() as conn:
                if not conn.execute("select 1 from tests where id = ? and class_id = ?", (body.test_id, body.class_id)).fetchone():
                    raise HTTPException(404, "That test isn't one of this class's tests.")
        if not await run_in_threadpool(livekit_reachable, livekit_url()):
            raise HTTPException(503, "The LiveKit server is not running. Check LIVEKIT_URL in .env (see README.md), then press Start tutor again.")
        await manager.start(body.class_id, open_floor=body.open_floor, test_id=body.test_id)
        return {"running": manager.is_running(body.class_id)}

    @router.post("/stop")
    async def stop(body: ClassIn, user=staff):
        await manager.stop(body.class_id)
        return {"running": manager.is_running(body.class_id)}

    return router
