"""Web API and UI host. Run:  uvicorn app.main:app --host 0.0.0.0 --port 8099"""
import asyncio
import base64
import csv
import io
import logging
import os
import secrets
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import List, Optional

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from starlette.background import BackgroundTask
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import logic as L
from .db import db, export_to, init_db, restore_from

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("meds")
STATIC = os.path.join(os.path.dirname(__file__), "static")


def addon_mode():
    """True when running as a Home Assistant app (the Supervisor provides this token)."""
    return bool(os.environ.get("SUPERVISOR_TOKEN"))


def notifier_pass(send):
    """One reminder pass. Runs in a worker thread and opens its own database connection."""
    with db() as c:
        sent = L.run_notifier(c, send)
    if sent:
        log.info("sent notifications: %s", sent)
    if addon_mode():
        from . import ha
        ha.push_states()


async def notifier_loop():
    from . import ha
    send = ha.deliver if addon_mode() else L.send_webhook
    while True:
        try:
            await asyncio.to_thread(notifier_pass, send)
        except Exception:
            log.exception("notifier pass failed")
        await asyncio.sleep(60)


@asynccontextmanager
async def lifespan(app):
    init_db()
    tasks = [asyncio.create_task(notifier_loop())]
    if addon_mode():
        from . import ha
        tasks.append(asyncio.create_task(ha.listen()))
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(title="Med Tracker", lifespan=lifespan)


# ------------------------------------------------------------------ auth
# Add-on mode (SUPERVISOR_TOKEN is set): no port is published, so only two callers can reach the app.
#   - Home Assistant ingress (172.30.32.2) for the web UI and /api/*, already behind your HA login.
#   - Home Assistant itself or another add-on on the internal network (172.30.32.0/23) for /api/ha/*.
# Standalone mode: /api/ha/* uses an API key header and the UI uses one shared password (HTTP Basic).
import ipaddress

INGRESS_IP = "172.30.32.2"
INTERNAL_NET = ipaddress.ip_network("172.30.32.0/23")


def addon_allowed(path: str, ip: str) -> bool:
    if path == "/healthz":
        return True
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if path.startswith("/api/ha/"):
        return addr in INTERNAL_NET or addr.is_loopback
    return ip == INGRESS_IP or addr.is_loopback


@app.middleware("http")
async def auth(request: Request, call_next):
    path = request.url.path
    if addon_mode():
        ip = request.client.host if request.client else ""
        if not addon_allowed(path, ip):
            return PlainTextResponse("Open this from Home Assistant", status_code=403)
        return await call_next(request)
    if path == "/healthz":
        return await call_next(request)
    key = os.environ.get("API_KEY")
    pw = os.environ.get("APP_PASSWORD")
    if path.startswith("/api/ha/"):
        if key and not secrets.compare_digest(request.headers.get("x-api-key", ""), key):
            return JSONResponse({"detail": "bad api key"}, status_code=401)
    elif pw:
        ok = False
        h = request.headers.get("authorization", "")
        if h.lower().startswith("basic "):
            try:
                given = base64.b64decode(h[6:]).decode().split(":", 1)[-1]
                ok = secrets.compare_digest(given, pw)
            except Exception:
                ok = False
        if not ok:
            return PlainTextResponse("Password required", status_code=401,
                                     headers={"WWW-Authenticate": 'Basic realm="Med Tracker"'})
    return await call_next(request)


@app.exception_handler(L.Conflict)
async def conflict_handler(request, exc):
    return JSONResponse({"detail": exc.message, "code": exc.code}, status_code=409)


@app.exception_handler(L.NotFound)
async def notfound_handler(request, exc):
    return JSONResponse({"detail": str(exc)}, status_code=404)


# ------------------------------------------------------------------ models

class SlotIn(BaseModel):
    id: Optional[int] = None
    time: Optional[str] = None
    qty: float = 1
    days: List[int] = Field(default_factory=lambda: list(range(7)))
    group_id: Optional[int] = None


class RuleIn(BaseModel):
    anchor_med_id: int
    min_minutes: int


class MedIn(BaseModel):
    name: Optional[str] = None
    generic_name: Optional[str] = None
    strength: Optional[str] = None
    form: Optional[str] = None
    purpose: Optional[str] = None
    kind: Optional[str] = None
    notes: Optional[str] = None
    is_temporary: Optional[bool] = None
    as_needed: Optional[bool] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    low_days: Optional[int] = None
    refill_qty: Optional[float] = None
    track_stock: Optional[bool] = None
    initial_stock: Optional[float] = None
    slots: Optional[List[SlotIn]] = None
    rules: Optional[List[RuleIn]] = None


class GroupIn(BaseModel):
    name: str
    time: Optional[str] = None


class TempIn(BaseModel):
    name: str
    qty: float = 1
    times_per_day: int = 1
    days: Optional[int] = None
    total_pills: Optional[float] = None
    times: Optional[List[str]] = None
    strength: str = ""
    purpose: str = ""
    generic_name: str = ""
    group_id: Optional[int] = None


class TakeIn(BaseModel):
    override: bool = False
    taken_at: Optional[str] = None
    at_due: bool = False            # log it at the scheduled time (never a future time)
    at_time: Optional[str] = None   # "HH:MM" today, from the "Taken at..." dialog


class QtyIn(BaseModel):
    qty: float


class CountIn(BaseModel):
    count: float


class ActionIn(BaseModel):
    action: str


class GroupMembersIn(BaseModel):
    slot_ids: List[int] = Field(default_factory=list)


class GroupNameIn(BaseModel):
    group: str


def _when(t):
    from datetime import datetime
    return datetime.fromisoformat(t) if t else None


def _take_time(t: "TakeIn"):
    """The moment to log, from a full timestamp or an HH:MM clock time (today)."""
    if t.at_time:
        return L.time_today(t.at_time)
    return _when(t.taken_at)


# ------------------------------------------------------------------ routes

@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/api/today")
def api_today():
    with db() as c:
        L.sweep(c)
        v = L.today_view(c)
        v["low"] = [{"id": m["id"], "name": m["name"], "days_left": m["days_left"],
                     "run_out_date": m["run_out_date"], "urgent": m["urgent"]}
                    for m in L.list_meds(c) if m["low"]]
        return v


@app.get("/api/meds")
def api_meds(status: str = "active"):
    with db() as c:
        L.sweep(c)
        return L.list_meds(c, status)


@app.post("/api/meds")
def api_med_create(m: MedIn):
    with db() as c:
        mid = L.save_med(c, m.model_dump(exclude_unset=True))
        return L.med_view(c, L.need(c, "meds", mid))


@app.put("/api/meds/{mid}")
def api_med_update(mid: int, m: MedIn):
    with db() as c:
        L.save_med(c, m.model_dump(exclude_unset=True), mid)
        return L.med_view(c, L.need(c, "meds", mid))


@app.delete("/api/meds/{mid}")
def api_med_delete(mid: int, hard: bool = False):
    with db() as c:
        L.need(c, "meds", mid)
        if hard:
            c.execute("DELETE FROM meds WHERE id=?", (mid,))
        else:
            c.execute("UPDATE meds SET status='archived' WHERE id=?", (mid,))
        return {"ok": True}


@app.post("/api/meds/{mid}/restore")
def api_med_restore(mid: int):
    with db() as c:
        L.need(c, "meds", mid)
        c.execute("UPDATE meds SET status='active', completed_at=NULL WHERE id=?", (mid,))
        return {"ok": True}


@app.get("/api/meds/{mid}/photo")
def api_photo(mid: int):
    with db() as c:
        p = L.get_photo(c, mid)
    # The page adds the photo's tag to the address, so a changed photo is always fetched again.
    return Response(p["image"], media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=604800", "X-Content-Type-Options": "nosniff"})


@app.put("/api/meds/{mid}/photo")
async def api_photo_set(mid: int, request: Request):
    """Save the pill photo (raw JPEG bytes in the request body)."""
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > L.PHOTO_MAX:
            break

    def save():
        with db() as c:
            return L.set_photo(c, mid, bytes(data))
    return await asyncio.to_thread(save)


@app.delete("/api/meds/{mid}/photo")
def api_photo_delete(mid: int):
    with db() as c:
        L.delete_photo(c, mid)
        return {"ok": True}


@app.post("/api/temp")
def api_temp(t: TempIn):
    with db() as c:
        mid = L.quick_add_temp(c, **t.model_dump())
        return L.med_view(c, L.need(c, "meds", mid))


@app.post("/api/meds/{mid}/refill")
def api_refill(mid: int, q: QtyIn):
    with db() as c:
        L.refill(c, mid, q.qty)
        return L.med_view(c, L.need(c, "meds", mid))


@app.post("/api/meds/{mid}/count")
def api_count(mid: int, q: CountIn):
    with db() as c:
        L.set_count(c, mid, q.count)
        return L.med_view(c, L.need(c, "meds", mid))


@app.post("/api/meds/{mid}/take-extra")
def api_extra(mid: int, q: Optional[QtyIn] = None):
    with db() as c:
        return {"dose_id": L.take_extra(c, mid, q.qty if q else None)}


@app.post("/api/slots/{sid}/take")
def api_take(sid: int, t: TakeIn = TakeIn()):
    with db() as c:
        when = _take_time(t)
        if t.at_due and when is None:
            it = next((i for i in L.today_items(c) if i["slot_id"] == sid), None)
            when = L._when_for(it, True) if it else None
        return {"dose_id": L.take_slot(c, sid, when, t.override)}


@app.post("/api/slots/{sid}/skip")
def api_skip(sid: int):
    with db() as c:
        return {"dose_id": L.skip_slot(c, sid)}


@app.post("/api/groups/{gid}/take")
def api_group_take(gid: int, t: TakeIn = TakeIn()):
    with db() as c:
        return L.take_bucket(c, gid, _take_time(t), t.override, at_due=t.at_due)


@app.post("/api/doses/{did}/undo")
def api_undo(did: int):
    with db() as c:
        L.undo_dose(c, did)
        return {"ok": True}


@app.get("/api/groups")
def api_groups():
    with db() as c:
        return L.rows(c, "SELECT * FROM groups ORDER BY sort, time, name")


@app.post("/api/groups")
def api_group_create(g: GroupIn):
    with db() as c:
        cur = c.execute("INSERT INTO groups(name,time) VALUES(?,?)", (g.name, g.time))
        return L.need(c, "groups", cur.lastrowid)


@app.put("/api/groups/{gid}")
def api_group_update(gid: int, g: GroupIn):
    with db() as c:
        L.need(c, "groups", gid)
        c.execute("UPDATE groups SET name=?, time=? WHERE id=?", (g.name, g.time, gid))
        return L.need(c, "groups", gid)


@app.put("/api/groups/{gid}/members")
def api_group_members(gid: int, m: GroupMembersIn):
    with db() as c:
        return L.set_group_members(c, gid, m.slot_ids)


@app.delete("/api/groups/{gid}")
def api_group_delete(gid: int):
    with db() as c:
        L.need(c, "groups", gid)
        c.execute("DELETE FROM groups WHERE id=?", (gid,))
        return {"ok": True}


@app.get("/api/history")
def api_history(days: int = 14):
    since = (L.today() - timedelta(days=days)).isoformat()
    with db() as c:
        return L.rows(c, """SELECT d.id, d.taken_at, d.due_date, d.qty, d.status, d.override, m.name, m.strength
                            FROM doses d JOIN meds m ON m.id=d.med_id
                            WHERE d.due_date>=? ORDER BY d.taken_at DESC""", since)


@app.get("/api/backup/download")
def api_backup_download():
    """The whole database as one file, to move to a new install or keep as a backup."""
    import tempfile
    fd, tmp = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    export_to(tmp)
    name = f"med-tracker-backup-{L.today().isoformat()}.db"
    return FileResponse(tmp, media_type="application/octet-stream", filename=name,
                        background=BackgroundTask(os.remove, tmp))


@app.post("/api/backup/restore")
async def api_backup_restore(request: Request):
    """Replace everything with an uploaded backup file (raw bytes in the request body)."""
    import tempfile
    body = await request.body()
    if not body or len(body) > 100 * 1024 * 1024:
        return JSONResponse({"detail": "That file is empty or too large to be a backup."}, status_code=400)
    fd, tmp = tempfile.mkstemp(suffix=".db")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(body)
        try:
            counts = await asyncio.to_thread(restore_from, tmp)
        except ValueError as e:
            return JSONResponse({"detail": str(e)}, status_code=400)
    finally:
        os.remove(tmp)
    return {"ok": True, **counts}


@app.get("/api/export/meds.csv")
def api_export():
    with db() as c:
        meds = L.list_meds(c, "active") + L.list_meds(c, "completed")
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["name", "generic_name", "strength", "purpose", "kind", "schedule", "stock",
                "days_left", "run_out_date", "temporary", "status"])
    for m in meds:
        sched = "; ".join(f"{s['qty']:g} @ {s['effective_time'] or 'relative'}"
                          f"{' (' + s['group_name'] + ')' if s['group_name'] else ''}" for s in m["slots"])
        w.writerow([m["name"], m["generic_name"], m["strength"], m["purpose"], m["kind"], sched,
                    m["stock"], m["days_left"], m["run_out_date"], m["is_temporary"], m["status"]])
    return PlainTextResponse(buf.getvalue(), media_type="text/csv")


# ---- Home Assistant facing (API key) ----

@app.get("/api/ha/summary")
def ha_summary():
    with db() as c:
        return L.ha_summary(c)


@app.post("/api/ha/take-group")
def ha_take_group(g: GroupNameIn):
    with db() as c:
        return L.take_group_by_name(c, g.group)


@app.post("/api/ha/refill")
def ha_refill(name: str, qty: float):
    with db() as c:
        m = L.one(c, "SELECT * FROM meds WHERE lower(name)=lower(?) AND status='active'", name)
        if not m:
            raise L.NotFound(f"No active med named '{name}'")
        L.refill(c, m["id"], qty)
        return {"ok": True, "stock": L.stock(c, m["id"])}


@app.post("/api/ha/action")
def ha_action(a: ActionIn):
    # Always answer 200 with a message, so a button press can show "Already logged" instead of an error.
    try:
        with db() as c:
            return L.handle_action(c, a.action)
    except L.Conflict as e:
        return {"ok": False, "message": e.message}
    except L.NotFound as e:
        return {"ok": False, "message": str(e)}


@app.get("/manifest.json")
def manifest():
    return FileResponse(os.path.join(STATIC, "manifest.json"), media_type="application/manifest+json")


@app.get("/")
def index():
    # "no-cache" means "check for a newer copy before using the saved one", so updates show up on phones.
    return FileResponse(os.path.join(STATIC, "index.html"), headers={"Cache-Control": "no-cache"})


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
