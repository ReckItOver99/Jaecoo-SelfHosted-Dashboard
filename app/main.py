"""FastAPI app: JSON API + static single-page UI."""
from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import settings as settings_mod
from . import stats
from .auth import COOKIE, CSRF_HEADER, CSRF_VALUE, Auth
from .car import CarError, CarService
from .db import DB

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

S = settings_mod.load()
AUTH = Auth(S.web_password, S.session_secret(), S.session_hours)
DBI = DB(S.db_path)
CAR = CarService(S, DBI)
WEB = settings_mod.ROOT / "web"

CSP = ("default-src 'self'; "
       "script-src 'self'; "
       "style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data:; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    CAR.start()
    DBI.add_event("system", "server start", True, "")
    yield
    CAR.stop()


app = FastAPI(title="Jaecoo Web", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=WEB), name="static")

OPEN_PATHS = {"/", "/api/login", "/favicon.ico"}


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/") and path not in OPEN_PATHS:
        if not AUTH.valid(request.cookies.get(COOKIE)):
            return JSONResponse({"detail": "not signed in"}, status_code=401)
    if path.startswith("/api/") and request.method not in ("GET", "HEAD"):
        if request.headers.get(CSRF_HEADER) != CSRF_VALUE:
            return JSONResponse({"detail": "missing CSRF header"}, status_code=403)
    resp = await call_next(request)
    resp.headers["Content-Security-Policy"] = CSP
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    elif path == "/" or path.startswith("/static/"):
        # revalidate every time, so an update never mixes a new page with an old script
        resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.exception_handler(CarError)
async def car_error(_req: Request, exc: CarError):
    return JSONResponse({"detail": str(exc), "reason": exc.reason}, status_code=exc.status)


def _ip(request: Request) -> str:
    return request.client.host if request.client else "?"


# ───────────────────────── pages ─────────────────────────
@app.get("/")
def index():
    return FileResponse(WEB / "index.html")


# ───────────────────────── web login ─────────────────────────
@app.post("/api/login")
def login(request: Request, body: dict = Body(...)):
    ip = _ip(request)
    if request.headers.get(CSRF_HEADER) != CSRF_VALUE:
        raise HTTPException(403, "missing CSRF header")
    if AUTH.locked_out(ip):
        raise HTTPException(429, "Too many attempts — wait a few minutes")
    if not AUTH.check_password(ip, str(body.get("password", ""))):
        DBI.add_event("system", "web login", False, f"from {ip}")
        raise HTTPException(401, "Wrong password")
    resp = JSONResponse({"ok": True})
    resp.set_cookie(COOKIE, AUTH.issue(), max_age=AUTH.max_age, httponly=True, samesite="strict",
                    secure=request.url.scheme == "https", path="/")
    return resp


@app.post("/api/logout")
def logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE, path="/")
    return resp


# ───────────────────────── car account ─────────────────────────
@app.post("/api/otp/request")
def otp_request():
    return {"message": CAR.request_otp()}


@app.post("/api/otp/confirm")
def otp_confirm(body: dict = Body(...)):
    return {"message": CAR.confirm_otp(str(body.get("code", "")))}


@app.post("/api/session/check")
def session_check():
    return {"ok": CAR.session_check(), "detail": CAR.status["session_detail"]}


@app.post("/api/session/signout")
def session_signout():
    CAR.sign_out()
    return {"ok": True}


# ───────────────────────── status & control ─────────────────────────
@app.get("/api/status")
def status():
    return CAR.snapshot()


@app.post("/api/read")
def read_now():
    res = CAR.read_now()
    return {"result": res, "message": CAR.status.get("last_read_msg"), "snapshot": CAR.snapshot()}


@app.post("/api/refresh-full")
def refresh_full():
    CAR.refresh_full_status()
    return {"message": "Started — climate will run for about a minute"}


@app.get("/api/raw")
def raw():
    return CAR.raw_view()


@app.post("/api/theft-alarm/read")
def theft_read():
    return {"on": CAR.read_theft_alarm()}


@app.get("/api/health")
def health(days: float = 30):
    return CAR.health(days)


@app.get("/api/trip")
def trip(start: int):
    return CAR.trip(start)


@app.post("/api/explore/{key}")
def explore(key: str):
    return CAR.explore(key)


@app.get("/api/inbox")
def inbox(force: bool = False):
    return CAR.inbox(force)


@app.post("/api/wake")
def wake():
    CAR.wake()
    return {"message": "Wake request started — this can take a minute"}


@app.get("/api/commands")
def commands():
    return CAR.command_catalog()


@app.post("/api/command/{key}")
def command(key: str, body: dict = Body(default={})):
    out = CAR.command(key, body.get("params") if isinstance(body, dict) else None)
    return {"message": out}


# ───────────────────────── history & stats ─────────────────────────
def _since(days: float) -> int:
    days = max(0.04, min(float(days), 3650))
    return int(time.time() - days * 86400)


@app.get("/api/history")
def history(days: float = 7):
    rows = DBI.samples(_since(days))
    return {
        "soc": stats.soc_series(rows),
        "range": [[r["ts"], r["range_ev"]] for r in rows if r["hv"] and r["range_ev"] is not None],
        "power": [[r["ts"], r["charge_power"]] for r in rows if r["charge_power"] is not None],
        "points": [[r["lat"], r["lon"]] for r in rows if r["lat"] and r["lon"]][-2000:],
    }


@app.get("/api/stats")
def get_stats(days: float = 30):
    rows = DBI.samples(_since(days))
    cap = S.battery_kwh
    return {
        "summary": stats.summary(rows, cap),
        "daily": stats.daily_distance(rows),
        "trips": stats.trips(rows, cap, CAR.fuel_factor)[::-1],
        "charges": stats.charges(rows, cap)[::-1],
        "parked": stats.parked_drain(rows, cap)[::-1],
        "distance_unit": S.distance_unit,
    }


@app.get("/api/events")
def events(limit: int = 100):
    return DBI.events(max(1, min(limit, 1000)))


@app.get("/api/export.csv")
def export_csv(days: float = 365):
    return StreamingResponse(DBI.export_samples_csv_rows(_since(days), CAR.fuel_is_percent), media_type="text/csv",
                             headers={"Content-Disposition": "attachment; filename=jaecoo-samples.csv"})
