"""Vehicle service: session/OTP, telemetry reads, commands, MQTT push listener, poller.

Built on the vendored protocol core (see core_bridge). Design rules:
  * The poller only does READ-ONLY cloud reads (/asr/manager/realtime etc). It never sends
    a command or a wake, so it doesn't drain the 12V battery.
  * Commands are serialized (the car runs one at a time) and every attempt is logged.
  * Only samples taken with high voltage ON are treated as real (see stats.py).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import ssl
import threading
import time
from typing import Any

import requests

from . import analysis as AN
from . import core_bridge
from . import permissions as P
from . import stats as ST
from .db import DB, dumps
from .settings import Settings

log = logging.getLogger("jaecoo.car")

# shared app constant used to derive the MQTT password (not a user secret; from the app)
CAR_SEED = "fa89db3abe8045919d70c6ed3cc65bc5"
CMD_CONFIRM_META = ("result", "resultTime", "seq", "reason", "hasAsy")
COMMAND_SETTLE_S = 5

DOORS = {"frontLeftDoor": "Front left", "frontRightDoor": "Front right", "backLeftDoor": "Rear left",
         "backRightDoor": "Rear right", "trunkDoor": "Boot", "hood": "Bonnet"}
WINDOWS = {"frontLeftWindowState": "Front left", "frontRightWindowState": "Front right",
           "backLeftWindowState": "Rear left", "backRightWindowState": "Rear right",
           "sunroofState": "Sunroof", "sunshadeState": "Sunshade"}
CLIMATE = {"frontHVACState": "Climate", "frontWindshieldHeat": "Windscreen defrost",
           "fWinHeatingState": "Windscreen demist",
           "rWinHeatingState": "Rear defrost", "steerWheelHeating": "Steering wheel heat",
           "dSeatHeatingState": "Driver seat heat", "pSeatHeatingState": "Passenger seat heat",
           "dSeatVentilateState": "Driver seat vent", "pSeatVentilateState": "Passenger seat vent",
           "lSeatHeatingState2": "Rear left seat heat", "rSeatHeatingState2": "Rear right seat heat",
           "lSeatVentilateState2": "Rear left seat vent", "rSeatVentilateState2": "Rear right seat vent",
           "airPurification": "Air purifier"}
TYRES = {"fl": ("lFrontTyreKpa", "lFrontTyreTemp"), "fr": ("rFrontTyreKpa", "rFrontTyreTemp"),
         "rl": ("lRearTyreKpa", "lRearTyreTemp"), "rr": ("rRearTyreKpa", "rRearTyreTemp")}
CHARGE_STATE = {"0": "Not charging", "1": "Charging", "2": "Charge complete"}
SCHEDULE_STATE = {"0": "Off", "1": "Set, waiting", "2": "Running now"}
FAST_GUN = {"0": "Not connected", "1": "Connected", "2": "Rapid charging"}
# warning flags in the realtime frame (polarity per upstream: non-zero = warning; not yet
# confirmed on a real car, so the UI labels them as such)
WARNINGS = {"lFrontTyreCall": "Front left tyre pressure", "rFrontTyreCall": "Front right tyre pressure",
            "lRearTyreCall": "Rear left tyre pressure", "rRearTyreCall": "Rear right tyre pressure",
            "socLowCall": "Battery low", "oilCall": "Fuel low", "electricityCall": "Charge needed"}
THEFT_POLL_S = 1800
PERMS_MAX_AGE_S = 86400
# Extra commands not in the vendored catalog (from omoda9-ha, measured on a real capture):
# windscreen DEMIST = climate air blown on the windscreen (airControl frontDefrosting), a
# different function from the heated-glass frontWindshieldControl. It runs the climate too,
# and is switched off with the normal climate-off request.
EXTRA_COMMANDS = [
    ("demist_on", {"endpoint": "airControl",
                   "body": {"airControlType": "1", "airType": "1", "frontDefrosting": "1",
                            "temperature": "21.0", "times": "15"},
                   "name": "Windscreen demist (climate air)", "icon": "mdi:car-defrost-front",
                   "group": "Climate"}),
    ("demist_off", {"endpoint": "airControl",
                    "body": {"airControlType": "0", "airType": "1", "temperature": "21.0", "times": "15"},
                    "name": "Windscreen demist OFF", "icon": "mdi:car-defrost-front", "group": "Climate"}),
    # sunroof tilt / vent (controlType 2, same convention as window ventilate); reported working
    # on a Jaecoo 7, otherwise untested
    ("tetto_ventila", {"endpoint": "skylightControl", "body": {"controlType": "2", "skylightType": "1"},
                       "name": "Tilt sunroof (vent)", "icon": "mdi:car-select", "group": "Windows and roof"}),
]
# "car busy" (A00082): the command was NOT run, so it's safe to resend. The rear defroster has
# been measured taking 35-37 s to finish, so keep trying for a bit longer than that (~48 s).
BUSY_RETRIES = 6
BUSY_WAIT_S = 8
CMD_LOCK_WAIT_S = 90    # must outlast a full round of busy retries
# A failed login isn't proof the session is dead: the core reports a network blip during the token
# renewal the same way as a refusal. Only call it expired after several in a row, and keep trying.
LOGIN_FAILS_MAX = 3
LOGIN_RETRY_S = 60
EXPIRED_RETRY_S = 1800
CLIMATE_CONFIRM_S = 120  # a confirmation this soon after a climate start is taken as its answer
DURATION_MAX_MIN = 60
# The car's own reason codes in a command confirmation, from Jaecoo's allErrorCodes dictionary
# (as decoded by the EVbro project). Codes not listed are shown as numbers.
CAR_REASONS = {
    **dict.fromkeys(("2", "4", "6", "17", "31", "73", "95"), "the car is switched on"),
    **dict.fromkeys(("3", "131"), "the car is moving"),
    **dict.fromkeys(("11", "60"), "the car isn't locked"),
    **dict.fromkeys(("13", "143"), "the gear isn't in P"),
    **dict.fromkeys(("15", "111"), "a door is open"),
    **dict.fromkeys(("71", "112"), "the boot is open"),
    **dict.fromkeys(("70", "113"), "the bonnet is open"),
    **dict.fromkeys(("83", "87", "141"), "the car didn't respond in time"),
    **dict.fromkeys(("133", "136"), "the 12 V battery is low"),
    **dict.fromkeys(("108", "135", "150"), "the main battery is low"),
    "12": "a key is inside the car", "74": "a window is open", "96": "the car is updating",
    "109": "the charging cable isn't connected", "152": "the charging cable is connected",
}
# MQTT serviceType -> what the push is
SERVICE_TYPES = {"5A02": "state change", "110D": "command confirmation", "1301": "position"}
INBOX_PATH = "/message/v1/message/inbox/inboxs/C/pagingToC"
UNREAD_PATH = "/message/v1/message/inbox/inboxs/C/getUnread?messageTypeCode=vehicleMessage"
INBOX_CACHE_S = 300
# the field a command exists for: if the car's permissions prune it away, the command would
# silently become something else (e.g. plain climate on), so treat it as unavailable instead
PURPOSE_FIELD = {"demist_on": "frontDefrosting"}
# values that are a "no data" placeholder, never shown in the raw view as real
RAW_HIDE = ("vin",)
# raw field names that look like a warning / fault / alarm flag
FAULT_RE = re.compile(r"(fault|error|err[A-Z_]|warn|alarm|call$|Call$|abnormal|malfunc|fail|lamp|dtc|diag|"
                      r"trouble|tellt)", re.I)
FAULT_PAT = r"(fault|error|warn|alarm|call$|abnormal|malfunc|fail|lamp|dtc|diag|trouble|tellt)"
# continuous values: logged as samples, not as state changes
CONTINUOUS_RE = re.compile(r"^(lat|lon|latitude|longitude|altitude|direction|time|seq|vin)$|speed|odometer|"
                           r"energy|range|surplus|voltage|current|power|kpa|temp|mileage|fuel|avg|average|"
                           r"consum|remain|percent|signal|rssi|gps|collecttime|updatetime|resulttime", re.I)
WAKE_GAP_S = 600    # a push message after this much silence = the car woke up
# Read-only calls found in the official app (via omoda-jaecoo-ha's sandbox). None of them act on
# the car or need the PIN. kind: tsp = signed tspconsole POST {vin}; bff_post / bff_get = app API.
EXPLORE = {
    "realtime": ("tsp", "/asr/manager/realtime", "Live telemetry: every field the car reports"),
    "location": ("tsp", "/asc/vehicleControl/queryVehicleLocation", "GPS location"),
    "travel": ("tsp", "/asd/travelManage/travelQuery", "Travel / trip data"),
    "theft": ("tsp", "/act/theftAlarm/querySwitch", "Theft alarm switch"),
    "charge_schedule": ("tsp", "/asd/chargeAppointManage/chargeAppointQuery",
                        "Charging schedule (not confirmed to exist on every car)"),
    "charge_depth": ("tsp", "/asd/chargeDepthManage/chargeDepthQuery",
                     "Charge depth / target (unconfirmed; raw 0–10000)"),
    "inbox": ("bff_post", INBOX_PATH, "Car message inbox (read-only; doesn't mark anything read)"),
    "inbox_unread": ("bff_get", UNREAD_PATH, "Unread car messages count"),
    "vehicles": ("bff_post", "/tsp/v1/app/vmc/queryList", "Vehicles on this account"),
    "attributes": ("bff_post", "/tsp/v1/app/vmc/queryAttributes", "Vehicle specification"),
    "permissions": ("bff_post", P.PATH, "What Jaecoo allows this car/account to do remotely"),
    "error_codes": ("bff_get", "/tsp/dictConfig/c/allErrorCodes", "Jaecoo's error-code dictionary"),
    "app_env": ("bff_get", "/tsp/v1/app/env/defaultEnv", "App environment (secrets hidden)"),
}
# anything that could be a credential or identifies the owner is hidden from explorer output
REDACT_RE = re.compile(r"(secret|token|passw|^pin$|pincode|apikey|api_key|privatekey|private_key|cert|"
                       r"sign$|signature|^vin$|vin$|tuserid|userid|^uid$|email|mail$|phone|mobile|idcard|"
                       r"licen[cs]e|plate|clientid|appkey|accesskey)", re.I)
ERR_CODES_MAX_AGE_S = 7 * 86400


def _redact(obj, vin: str = ""):
    if isinstance(obj, dict):
        return {k: ("(hidden)" if REDACT_RE.search(str(k)) else _redact(v, vin)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_redact(v, vin) for v in obj]
    if isinstance(obj, str) and vin and vin in obj:
        return obj.replace(vin, "(VIN)")
    return obj


def _humanize(k: str) -> str:
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", k).replace("_", " ").strip().lower()
    return s[:1].upper() + s[1:]


def _walk_codes(obj, out: dict) -> None:
    """Harvest {code: text} pairs from the allErrorCodes dictionary (structure undocumented)."""
    if isinstance(obj, dict):
        code = msg = None
        for k, v in obj.items():
            lk = str(k).lower()
            if lk in ("code", "errorcode", "errcode", "errorno", "key") and isinstance(v, (str, int)):
                code = str(v)
            if lk in ("msg", "message", "desc", "description", "enname", "value", "text", "content",
                      "remark") and isinstance(v, str) and v:
                msg = msg or v
        if code and msg:
            out[code] = msg
        for v in obj.values():
            _walk_codes(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _walk_codes(v, out)


def _pick(d: dict, *keys):
    for k in keys:
        v = d.get(k)
        if v not in (None, ""):
            return v
    return None


def _ts(v) -> int | None:
    """Epoch s/ms or 'YYYY-MM-DD HH:MM:SS' -> epoch seconds."""
    if v is None:
        return None
    try:
        f = float(v)
        return int(f / 1000) if f > 1e11 else int(f)
    except (TypeError, ValueError):
        pass
    try:
        from datetime import datetime
        return int(datetime.fromisoformat(str(v).replace("T", " ").replace("Z", "")).timestamp())
    except ValueError:
        return None


def parse_durations(raw) -> list[int]:
    """`maxAirDuration` -> allowed climate minutes. Despite the name it's a SET ("5,10,15"), not a
    maximum. Empty = unknown (then nothing is restricted)."""
    if not isinstance(raw, (str, int, float)) or isinstance(raw, bool):
        return []
    try:
        vals = {int(float(x)) for x in str(raw).split(",") if x.strip()}
    except (ValueError, OverflowError):
        return []
    return sorted(v for v in vals if 0 < v <= DURATION_MAX_MIN)


def choose_duration(wanted: int, allowed: list[int]) -> int:
    """The longest allowed duration not above `wanted` (or the shortest there is)."""
    if not allowed or wanted in allowed:
        return wanted
    return max((d for d in allowed if d <= wanted), default=min(allowed))


def describe_reason(reason) -> str:
    """[{'code': '11', 'modelId': '0'}] -> "the car isn't locked (code 0:11)"."""
    if not isinstance(reason, list) or not all(isinstance(r, dict) for r in reason):
        return str(reason)
    words = list(dict.fromkeys(CAR_REASONS[c] for c in (str(r.get("code")) for r in reason) if c in CAR_REASONS))
    codes = ", ".join(f"{r.get('modelId', '?')}:{r.get('code', '?')}" for r in reason)
    tail = f"code{'s' if len(reason) != 1 else ''} {codes}"
    return f"{'; '.join(words)} ({tail})" if words else tail


def _find_list(obj, depth: int = 0) -> list:
    """First list of dicts in the response (the paging structure isn't documented)."""
    if depth > 4:
        return []
    if isinstance(obj, list) and obj and all(isinstance(x, dict) for x in obj):
        return obj
    if isinstance(obj, dict):
        for k in ("records", "list", "rows", "items", "content", "data", "result", "body"):
            if k in obj:
                r = _find_list(obj[k], depth + 1)
                if r:
                    return r
        for v in obj.values():
            r = _find_list(v, depth + 1)
            if r:
                return r
    return []


def parse_inbox(j) -> list[dict]:
    out = []
    for m in _find_list(j):
        title = _pick(m, "title", "messageTitle", "msgTitle", "subject", "name")
        text = _pick(m, "content", "messageContent", "msgContent", "body", "text", "description")
        if isinstance(text, (dict, list)):
            text = json.dumps(text, ensure_ascii=False)[:300]
        read = _pick(m, "readStatus", "isRead", "read", "status")
        out.append({
            "ts": _ts(_pick(m, "sendTime", "pushTime", "createTime", "gmtCreate", "createdAt", "time")),
            "title": str(title) if title is not None else None,
            "text": str(text) if text is not None else None,
            "type": _pick(m, "messageTypeName", "typeName", "messageTypeCode", "type", "category"),
            "read": None if read is None else str(read) in ("1", "true", "True", "read"),
        })
    return out


class CarError(Exception):
    def __init__(self, msg: str, status: int = 400, reason: str | None = None):
        super().__init__(msg)
        self.status = status
        self.reason = reason


def _num(d: dict, *keys, invalid: tuple = ()) -> float | None:
    for k in keys:
        v = d.get(k)
        if v is None or str(v).strip() in ("", "None", "null"):
            continue
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        return None if f in invalid else f
    return None


def _describe(params: dict | None) -> str:
    """Short, non-sensitive summary of what was sent, for the activity log."""
    if not params:
        return ""
    bits = []
    if "temperature" in params:
        bits.append(f"{float(params['temperature']):g}°C")
    if "times" in params:
        bits.append(f"{params['times']} min")
    for k, v in params.items():
        if k.endswith(("Heating", "Airy")) or k in ("frontDefrosting", "backDefrosting", "frontWindshieldHeat"):
            bits.append(f"{k}={v}")
    return f" [sent: {', '.join(bits)}]" if bits else ""


def _code(v) -> str | None:
    """'1.0' / 1 / '1' -> '1' (the cloud sends enums as float strings)."""
    try:
        return str(int(float(v)))
    except (TypeError, ValueError):
        return None


def _on(v) -> bool | None:
    if v is None or str(v).strip() in ("", "None"):
        return None
    try:
        return float(v) != 0
    except (TypeError, ValueError):
        return None


class CarService:
    def __init__(self, settings: Settings, db: DB):
        self.s = settings
        self.db = db
        self.vehicle: dict = self._load_vehicle()
        self.vin: str = settings.vin or self.vehicle.get("vin", "")
        self.m = core_bridge.load(settings, self.vin)
        for k, v in EXTRA_COMMANDS:
            if k not in self.m.CMD.CMD_MAP:
                self.m.CMD.COMMANDS.append((k, v))
                self.m.CMD.CMD_MAP[k] = v

        self._lock = threading.RLock()
        self._cmd_lock = threading.Lock()
        self._last_cmd_ts = 0.0
        self._stop = threading.Event()
        self._poke = threading.Event()
        self._poll_thread: threading.Thread | None = None
        self._mqtt = None
        self._last_sig = None
        self._mqtt_was_active = False
        self._theft_ts = 0.0
        self._login_fails = 0
        self._climate_on_ts = 0.0   # when we last asked the car to start the climate
        self.theft_alarm: bool | None = None
        self._field_last: dict[str, str] = db.field_last_values()
        self._explore_lock = threading.Lock()
        self._last_explore = 0.0
        self._err_map: dict[str, str] | None = None
        self._inbox: dict | None = None
        self._inbox_ts = 0.0

        self.fields: dict[str, str] = {}
        self.realtime: dict = {}
        self.position: dict | None = None
        self.status: dict[str, Any] = {
            "session": None, "session_detail": "", "online": None, "mqtt_connected": False,
            "last_read": None, "last_read_msg": "", "last_mqtt": None, "frame_ts": None,
            "cmd_status": None, "busy": None, "otp_sent": False,
        }

    # ───────────────────────── persistence ─────────────────────────
    def _load_vehicle(self) -> dict:
        try:
            return json.loads(self.s.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_vehicle(self) -> None:
        tmp = self.s.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.vehicle, indent=2), encoding="utf-8")
        os.replace(tmp, self.s.state_path)

    def _bind(self) -> None:
        core_bridge.bind(self.s, self.vin)

    # ───────────────────────── session / OTP ─────────────────────────
    def has_token(self) -> bool:
        try:
            return bool(self.m.W._access_token())
        except Exception:  # noqa: BLE001
            return False

    def session_check(self) -> bool:
        if not self.has_token():
            self.status.update(session="none", session_detail="Not signed in")
            return False
        self._bind()
        try:
            ut, tuid = self.m.W._bff_login()
        except Exception as e:  # noqa: BLE001
            self.status.update(session="error", session_detail=f"Network error: {type(e).__name__}")
            return False
        if ut:
            self._login_fails = 0
            self.status.update(session="ok", session_detail="Session active")
            if tuid and str(tuid) != self.vehicle.get("tuserid"):
                self.vehicle["tuserid"] = str(tuid)
                self._save_vehicle()
            return True
        self._login_failed()
        return False

    def _login_failed(self) -> None:
        """The backend gave us no session. One failure can be a network blip while the token was
        being renewed, so retry a few times before telling the user to sign in again."""
        self._login_fails += 1
        if self._login_fails >= LOGIN_FAILS_MAX:
            self.status.update(session="expired", session_detail="Session expired — sign in again with a new code")
        else:
            self.status.update(session="error", session_detail="Sign-in check failed — retrying automatically")

    def _after_sign_in(self) -> None:
        """What a working session needs: the vehicle's details, then the push channel."""
        if not self.vin or not self.vehicle.get("name") or "climate_durations" not in self.vehicle:
            try:
                self.discover()
            except Exception as e:  # noqa: BLE001
                log.warning("discover failed: %s", e)
        self.start_mqtt()

    def request_otp(self) -> str:
        if not self.s.email:
            raise CarError("JAECOO_EMAIL is not set in .env")
        self._bind()
        res = self.m.LOGIN.invia(self.s.email)
        ok, reason = (res if isinstance(res, tuple) else (bool(res), ""))
        self.db.add_event("auth", "request_otp", ok, reason or "")
        if not ok:
            raise CarError(f"Couldn't send the code: {reason or 'unknown error'}", 502)
        self.status["otp_sent"] = True
        return f"Code sent to {self.s.email}"

    def confirm_otp(self, code: str) -> str:
        code = (code or "").strip()
        if not code.isdigit() or not (4 <= len(code) <= 8):
            raise CarError("Enter the numeric code from the email")
        self._bind()
        status, j, tok = self.m.MINT.call(self.s.email, code, verbose=False)
        if not tok:
            msg = (j.get("msg") or j.get("error_description") or j.get("error")) if isinstance(j, dict) else None
            self.db.add_event("auth", "confirm_otp", False, f"HTTP {status} {msg or ''}")
            raise CarError(f"Code rejected ({msg or status})")
        tmp = self.s.token_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(j, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.s.token_path)
        self.status["otp_sent"] = False
        self._login_fails = 0
        self.db.add_event("auth", "confirm_otp", True, "token minted")
        self.session_check()
        self.discover()
        self.start_mqtt()
        self._poke.set()
        return "Signed in"

    def sign_out(self) -> None:
        self.stop_mqtt()
        try:
            self.s.token_path.unlink()
        except FileNotFoundError:
            pass
        self.status.update(session="none", session_detail="Signed out")
        self.db.add_event("auth", "sign_out", True, "")

    # ───────────────────────── vehicle discovery ─────────────────────────
    def _bff_post(self, path: str, body: dict) -> dict:
        access = self.m.W._access_token()
        H = self.m.A.headers_post(path, extra={
            "Authorization": f"Bearer {access}",
            "Content-Type": "application/json; charset=UTF-8",
            "Accept": "application/json, text/plain, */*"})
        r = requests.post(self.m.A.BFF + path, data=json.dumps(body), headers=H, timeout=25)
        j = r.json()
        return j if isinstance(j, dict) else {}

    def discover(self) -> dict:
        self.m.W._bff_login()
        j = self._bff_post("/tsp/v1/app/vmc/queryList", {})
        data = j.get("data")
        cands: list = []
        if isinstance(data, list):
            cands = data
        elif isinstance(data, dict):
            for k in ("controlCarList", "authorizedControlCarList", "carList", "vehicles"):
                if isinstance(data.get(k), list):
                    cands += data[k]
        cands = [c for c in cands if isinstance(c, dict) and c.get("vin")]
        if not cands:
            raise CarError("No vehicles found on this account", 404)
        item = next((c for c in cands if str(c["vin"]) == self.vin), cands[0])
        self.vin = str(item["vin"])
        full = str(item.get("fullName") or "").strip()
        self.vehicle.update({
            "vin": self.vin,
            "name": str(item.get("nickname") or "").strip() or full.title() or "Jaecoo",
            "model": full.title() or None,
            "power_type": item.get("powerType"),
            "climate_min": item.get("minTemperature"),
            "climate_max": item.get("maxTemperature"),
            "climate_step": item.get("temperatureStepLength"),
            "climate_durations": parse_durations(item.get("maxAirDuration")),
            "all_vins": [str(c["vin"]) for c in cands],
        })
        self._save_vehicle()
        self._bind()
        self.read_permissions()
        return self.vehicle

    # ───────────────────────── telemetry reads ─────────────────────────
    def read_now(self) -> dict:
        if not self.vin:
            raise CarError("No vehicle yet — sign in first", 409)
        self._bind()
        msgs: list[str] = []
        res = self.m.PROBE.probe_once(msgs.append, force=True, on_data=self._on_realtime)
        self.status["last_read"] = int(time.time())
        self.status["last_read_msg"] = msgs[-1] if msgs else ""
        if isinstance(res, dict):
            if res.get("reason") == "no_usertoken":
                self._login_failed()
            elif res.get("ok"):
                self._login_fails = 0
                self.status.update(session="ok", session_detail="Session active")
                self.status["online"] = bool(res.get("online"))
        return res if isinstance(res, dict) else {}

    def _on_realtime(self, data: dict) -> None:
        if not isinstance(data, dict):
            return
        with self._lock:
            self.realtime = dict(data)
            for k, v in data.items():
                if v is not None and str(v).strip() not in ("", "None"):
                    self.fields[k] = str(v)
            lat, lon = _num(data, "lat", "latitude"), _num(data, "lon", "longitude")
            if lat and lon:
                self.position = {"lat": lat, "lon": lon, "ts": int(time.time())}
        self._track(data, "read")
        self._record_sample(data)

    def _track(self, data: dict, source: str) -> None:
        """Log every change of a state/warning field (doors, lock, climate, flags...)."""
        changes = []
        with self._lock:
            for k, v in data.items():
                if v is None or isinstance(v, (dict, list)) or k in CMD_CONFIRM_META:
                    continue
                if CONTINUOUS_RE.search(k) and not FAULT_RE.search(k):
                    continue
                val = str(v).strip()
                if val in ("", "None", "null"):
                    continue
                c = _code(val)
                val = c if c is not None and float(val) == int(c) else val
                prev = self._field_last.get(k)
                if prev != val:
                    changes.append((k, val, prev))
                    self._field_last[k] = val
        try:
            self.db.log_fields(int(time.time()), changes, source)
        except Exception as e:  # noqa: BLE001
            log.warning("field log failed: %s", e)

    def _record_sample(self, d: dict) -> None:
        frame_ts = None
        for k in ("resultTime", "collectTime", "updateTime", "time"):
            v = _num(d, k)
            if v:
                frame_ts = int(v / 1000) if v > 1e11 else int(v)
                break
        self.status["frame_ts"] = frame_ts
        hv = bool(_on(d.get("hVoltageState")) or _on(d.get("engineState"))
                  or _code(d.get("chargeState")) == "1")
        soc = _num(d, "dumpEnergy")
        if soc is not None and soc <= 0:
            soc = None  # 0 = "HV off" placeholder, not a real reading
        sample = {
            "ts": int(time.time()), "frame_ts": frame_ts, "hv": int(hv), "soc": soc,
            "odometer": _num(d, "odometer"),
            # with HV off, 0 is a "no data" placeholder, not an empty battery
            "range_ev": _num(d, "pureElectricRange", "dynamicPureElectricRange",
                             invalid=() if hv and soc else (0.0,)),
            "range_fuel": _num(d, "mileageSurplus"),
            "fuel_l": _num(d, "oilSurplus"),   # as sent: % or litres, see fuel_is_percent
            "ev_odometer": _num(d, "electricRange", invalid=(0.0,)),
            "voltage": _num(d, "totalVoltage", invalid=(0.0,)),
            "current": _num(d, "totalCurrent", invalid=(-1000.0,)),
            "charge_power": _num(d, "chargingPower"),
            "charge_state": _code(d.get("chargeState")),
            "plugged": None if _on(d.get("chargeGunState")) is None else int(_on(d.get("chargeGunState"))),
            "speed": _num(d, "vehicleSpeed", "speed"),
            "avg_kwh_100": _num(d, "avgHkPowerKwh50km", "avgHkPower", invalid=(-100.0,)),
            "lat": _num(d, "lat", "latitude"), "lon": _num(d, "lon", "longitude"),
            "raw": dumps(d),
        }
        sig = (frame_ts, sample["hv"], soc, sample["odometer"], sample["plugged"], sample["charge_state"])
        if not hv and sig == self._last_sig:
            return  # same stale parked snapshot as last time
        self._last_sig = sig
        self.db.add_sample(sample)

    @property
    def fuel_is_percent(self) -> bool:
        """`oilSurplus` is a percentage on the Jaecoo 7 (and other cars of the platform) but litres
        on the Omoda 9. FUEL_UNIT in .env overrides the guess."""
        if self.s.fuel_unit in ("percent", "litres"):
            return self.s.fuel_unit == "percent"
        return "omoda 9" not in str(self.vehicle.get("model") or "").lower()

    @property
    def fuel_factor(self) -> float:
        """Litres per unit of the car's fuel reading."""
        return self.s.fuel_tank_l / 100 if self.fuel_is_percent else 1.0

    def is_active(self) -> bool:
        f = self.fields
        return bool(_on(f.get("hVoltageState")) or _on(f.get("engineState"))
                    or _on(f.get("chargeGunState")) or (_num(f, "vehicleSpeed") or 0) > 0)

    # ───────────────────────── commands ─────────────────────────
    def command_catalog(self) -> list[dict]:
        return [{"key": k, "name": v["name"], "group": v["group"]} for k, v in self.m.CMD.COMMANDS]

    def _validate_params(self, key: str, params: dict | None) -> dict | None:
        params = params or {}
        allowed = self.vehicle.get("climate_durations") or []
        if key in ("demist_on", "demist_off") and not params:
            p = {"temperature": self._climate_temp()}
            return p | {"times": str(choose_duration(15, allowed))} if allowed else p
        if key == "clima_on":
            lo, hi = self._climate_range()
            try:
                t = float(params.get("temperature", 21))
                mins = int(params.get("minutes", choose_duration(15, allowed)))
            except (TypeError, ValueError):
                raise CarError("Bad temperature/duration")
            if not (lo <= t <= hi) or not (1 <= mins <= 30):
                raise CarError(f"Temperature must be {lo:g}–{hi:g}°C and duration 1–30 min")
            if allowed and mins not in allowed:
                raise CarError(f"This car only accepts a climate duration of {', '.join(map(str, allowed))} min")
            return {"temperature": f"{round(t * 2) / 2:.1f}", "times": str(mins)}
        if key == "ricarica_prog_on":
            try:
                hh, mm = str(params.get("start", "00:30")).split(":")
                start = int(hh) * 60 + int(mm)
                dur = int(params.get("minutes", 360))
                days = sorted({int(x) for x in params.get("days", [1, 2, 3, 4, 5, 6, 7])})
            except (TypeError, ValueError):
                raise CarError("Bad schedule")
            if not (0 <= start < 1440) or not (15 <= dur <= 1440) or not days or not set(days) <= set(range(1, 8)):
                raise CarError("Schedule out of range")
            return {"mainSwitch": 1, "chargeAppointPlans": [
                {"cycleData": days, "startTime": start, "switchStatus": 1, "timeConsuming": dur}]}
        if params:
            raise CarError("This command takes no parameters")
        return None

    def command(self, key: str, params: dict | None = None) -> str:
        CMD = self.m.CMD
        if key not in CMD.CMD_MAP:
            raise CarError("Unknown command", 404)
        if not self.vin:
            raise CarError("No vehicle yet — sign in first", 409)
        p = self._validate_params(key, params)
        name = CMD.CMD_MAP[key]["name"]
        spec = CMD.CMD_MAP[key]
        send_key, send_params, note, why = key, p, None, None
        adapted = None
        perms = self.perms
        if spec.get("endpoint") and perms:
            full = dict(spec["body"]) | (p or {})
            if P.cycle_denied(spec["endpoint"], full, perms):
                raise CarError("This car only accepts a charging schedule that runs every day. "
                               "Tick all seven days.")
            base_air = {"airType": "1", "temperature": self._climate_temp(), "times": "15"}
            ep, body, skipped, note = P.adapt(spec["endpoint"], full, perms, base_air)
            if PURPOSE_FIELD.get(key) in skipped:
                raise CarError(f"{name} isn't allowed on this car (Jaecoo's permission list has it off).", 409)
            if skipped:
                note = ((note + "; ") if note else "") + "skipped parts this car doesn't allow: " + ", ".join(skipped)
            why = P.verdict(ep, perms)
            if ep != spec["endpoint"] and ep == "airControl":
                body = self._fit_air(body)
            if ep != spec["endpoint"] or body != full:
                # one-off catalog entry so the core sends to the adapted endpoint/body
                adapted = {"endpoint": ep, "body": {}, "name": name}
                send_key, send_params = "_adapted", body
        sent = _describe(send_params)
        sent_body = send_params if adapted else dict(spec.get("body") or {}) | (p or {})
        starts_climate = str(sent_body.get("airControlType")) == "1"
        if not self._cmd_lock.acquire(timeout=CMD_LOCK_WAIT_S):
            raise CarError("Another command is still running", 409)
        try:
            wait = COMMAND_SETTLE_S - (time.time() - self._last_cmd_ts)
            if wait > 0:
                time.sleep(wait)
            self._bind()
            steps: list[str] = []
            try:
                if adapted:
                    CMD.CMD_MAP["_adapted"] = adapted
                # set first: the car's answer can arrive before the send returns
                self._climate_on_ts = time.time() if starts_climate else 0.0
                out = self._send_retrying(send_key, steps, send_params)
                if note:
                    out = f"{out} ({note})"
                self.db.add_event("command", name, True, f"{out}{sent}")
                if key == "clima_on" and p:
                    self.vehicle["climate_last"] = {"temperature": float(p["temperature"]),
                                                    "minutes": int(p["times"]), "ts": int(time.time())}
                    self._save_vehicle()
                self.status["cmd_status"] = out
            except CMD.CommandError as e:
                msg = str(e)
                if e.reason == "reauth":
                    msg = ("Couldn't sign in to Jaecoo, so nothing was sent. Try again in a minute; "
                           "if it keeps failing, sign in again on the Account tab")
                if e.code == "A00084" and why:
                    msg = f"{msg}. {why}, so it can't be sent remotely."
                elif e.code == "A00084" and not perms:
                    msg = f"{msg}. (The car's permission list couldn't be read, so it wasn't adapted.)"
                self.db.add_event("command", name, False, f"{msg}{sent}")
                self.status["cmd_status"] = msg
                if e.reason == "reauth":
                    self._login_failed()
                    self._poke.set()    # let the poller re-check soon
                raise CarError(msg, 502, e.reason) from e
            except Exception as e:  # noqa: BLE001
                self.db.add_event("command", name, False, f"{type(e).__name__}: {e}")
                raise CarError(f"Command failed: {type(e).__name__}", 502) from e
            finally:
                self._last_cmd_ts = time.time()
                CMD.CMD_MAP.pop("_adapted", None)
        finally:
            self._cmd_lock.release()
        # the car takes a few seconds to apply it; re-read state afterwards
        if key.startswith("alarm_theft"):
            self._theft_ts = 0.0
        threading.Timer(20, self._poke.set).start()
        return out

    def _send_retrying(self, key: str, steps: list, params) -> str:
        """CMD.send, resending up to BUSY_RETRIES times while the car answers 'busy' (A00082:
        it's still processing another command, and this one was not executed)."""
        CMD = self.m.CMD
        for attempt in range(BUSY_RETRIES + 1):
            try:
                if self._climate_on_ts:
                    self._climate_on_ts = time.time()
                out = CMD.send(key, emit=steps.append, params=params)
                return out + (f" (after {attempt} busy retr{'y' if attempt == 1 else 'ies'})" if attempt else "")
            except CMD.CommandError as e:
                if not getattr(e, "retryable", False) or attempt == BUSY_RETRIES:
                    raise
                log.info("car busy, retrying %s in %ss", key, BUSY_WAIT_S)
                time.sleep(BUSY_WAIT_S)
        raise AssertionError("unreachable")

    def refresh_full_status(self) -> None:
        """Briefly turns climate on to bring HV up, reads real SOC/odometer, turns it off.
        ACTS on the car (~1 minute of climate). Runs in the background."""
        if self.status.get("busy"):
            raise CarError("Already refreshing", 409)

        def run():
            self.status["busy"] = "Reading…"
            turned_on = False
            try:
                self.read_now()
                if self.is_active():
                    return
                self.status["busy"] = "Turning climate on briefly to wake the battery…"
                self.command("clima_on")
                turned_on = True
                for _ in range(6):
                    time.sleep(25)
                    self.read_now()
                    if self.is_active():
                        break
            except Exception as e:  # noqa: BLE001
                self.db.add_event("system", "full refresh", False, str(e))
            finally:
                if turned_on:
                    try:
                        self.command("clima_off")
                    except Exception:  # noqa: BLE001
                        pass
                self.status["busy"] = None

        threading.Thread(target=run, name="full-refresh", daemon=True).start()

    # ───────────────────────── MQTT push channel ─────────────────────────
    def _ensure_certs(self) -> bool:
        need = ("ca.pem", "client.pem", "client.key")
        d = self.s.certs_dir
        if all((d / n).is_file() for n in need):
            return True
        certs = self.m.CERTS.decrypt_region(self.s.mqtt_host)
        if not certs:
            log.warning("no bundled MQTT certs for %s", self.s.mqtt_host)
            return False
        for n, data in certs.items():
            (d / n).write_bytes(data)
            try:
                os.chmod(d / n, 0o600)
            except OSError:
                pass
        return True

    def start_mqtt(self) -> None:
        if not self.s.mqtt_enabled or self._mqtt is not None:
            return
        tuid = self.vehicle.get("tuserid")
        if not tuid or not self._ensure_certs():
            return
        import paho.mqtt.client as mqtt

        cid = f"app_{self.s.channel_id}_{tuid}"
        topic = f"app/{self.s.channel_id}/{tuid}/account/msgCenter/msg"
        try:
            c = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2, client_id=cid,
                            protocol=mqtt.MQTTv311, clean_session=False)
        except AttributeError:  # paho < 2
            c = mqtt.Client(client_id=cid, protocol=mqtt.MQTTv311, clean_session=False)
        # broker password = md5(tuserid + app seed): protocol interop, not security hashing
        c.username_pw_set(tuid, hashlib.md5((tuid + CAR_SEED).encode(), usedforsecurity=False).hexdigest())
        d = self.s.certs_dir
        c.tls_set(ca_certs=str(d / "ca.pem"), certfile=str(d / "client.pem"), keyfile=str(d / "client.key"),
                  cert_reqs=ssl.CERT_REQUIRED, tls_version=ssl.PROTOCOL_TLS_CLIENT)
        # vendor broker cert CN doesn't match its hostname; the chain is still pinned to ca.pem
        c.tls_insecure_set(True)

        def on_connect(cl, _u, _f, rc, *_a):
            ok = (rc == 0) or (getattr(rc, "value", 1) == 0)
            self.status["mqtt_connected"] = ok
            if ok:
                cl.subscribe(topic, qos=1)

        def on_disconnect(*_a):
            self.status["mqtt_connected"] = False

        c.on_connect = on_connect
        c.on_disconnect = on_disconnect
        c.on_message = self._on_mqtt
        c.reconnect_delay_set(min_delay=2, max_delay=120)
        try:
            c.connect_async(self.s.mqtt_host, self.s.mqtt_port, keepalive=60)
            c.loop_start()
            self._mqtt = c
        except Exception as e:  # noqa: BLE001
            log.warning("MQTT connect failed: %s", e)

    def stop_mqtt(self) -> None:
        if self._mqtt is not None:
            try:
                self._mqtt.disconnect()
                self._mqtt.loop_stop()
            except Exception:  # noqa: BLE001
                pass
            self._mqtt = None
            self.status["mqtt_connected"] = False

    def _on_mqtt(self, _c, _u, msg) -> None:
        try:
            obj = json.loads(msg.payload.decode("utf-8"))
        except Exception:  # noqa: BLE001
            return
        content = obj.get("content", obj) if isinstance(obj, dict) else {}
        data = content.get("data", {}) if isinstance(content, dict) else {}
        if not isinstance(data, dict):
            return
        svc = str(content.get("serviceType", ""))
        prev_msg = self.status.get("last_mqtt")
        now = int(time.time())
        if prev_msg is None or now - prev_msg > WAKE_GAP_S:
            what = SERVICE_TYPES.get(svc.upper())
            self.db.add_event("car", "woke up", None,
                              f"push message from the car: {what} ({svc})" if what
                              else f"push message from the car (service {svc or '?'})")
        self.status["last_mqtt"] = now
        self._track({k: v for k, v in data.items() if k != "time"}, "push")
        with self._lock:
            if svc == "1301" and "lat" in data and "lon" in data:
                lat, lon = _num(data, "lat"), _num(data, "lon")
                if lat and lon:
                    self.position = {"lat": lat, "lon": lon, "ts": int(time.time())}
            for k, v in data.items():
                if k != "time" and k not in CMD_CONFIRM_META:
                    self.fields[k] = str(v)
        if "result" in data or "seq" in data:
            reason = data.get("reason")
            res = str(data.get("result", ""))
            climate_only = isinstance(reason, list) and bool(reason) and all(
                isinstance(r, dict) and str(r.get("modelId")) == "0" for r in reason)
            ok: bool | None = True
            if reason and not climate_only:
                ok, txt = False, f"Car reported a problem: {describe_reason(reason)}"
            elif climate_only and time.time() - self._climate_on_ts < CLIMATE_CONFIRM_S:
                # The climate module flags a code on nearly every OFF, so alone it isn't a fault.
                # After a START it can mean the climate never came on: don't call that confirmed.
                ok, txt = None, f"The climate may not have started: {describe_reason(reason)}"
            elif res == "5":
                txt = "Car is executing the command…"
            else:
                txt = "Car confirmed the command"
            self.status["cmd_status"] = txt[:255]
            self.db.add_event("car", "confirmation", ok, txt)
        # car just became active (plugged in / driving) -> read immediately, then fast-poll
        active = self.is_active()
        if active and not self._mqtt_was_active:
            self._poke.set()
        self._mqtt_was_active = active

    # ───────────────────────── poller ─────────────────────────
    def start(self) -> None:
        if self.has_token():
            if self.session_check():
                self._after_sign_in()
        else:
            self.status.update(session="none", session_detail="Not signed in")
        if self.s.poll_enabled:
            self._poll_thread = threading.Thread(target=self._poll_loop, name="poller", daemon=True)
            self._poll_thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._poke.set()
        self.stop_mqtt()

    def _poll_loop(self) -> None:
        while not self._stop.is_set():
            interval = self.s.poll_parked_s
            try:
                if self.status["session"] == "ok" and self.vin:
                    self.read_now()
                    if time.time() - self._theft_ts > THEFT_POLL_S:
                        self.read_theft_alarm()
                    if time.time() - (self.vehicle.get("permissions_ts") or 0) > PERMS_MAX_AGE_S:
                        if "climate_durations" not in self.vehicle:
                            self._after_sign_in()
                        self.read_permissions()
                    interval = self.s.poll_active_s if self.is_active() else self.s.poll_parked_s
                    if self.status["session"] != "ok":
                        interval = LOGIN_RETRY_S
                elif self.status["session"] == "ok":
                    self._after_sign_in()   # signed in, but the vehicle isn't known yet
                elif self.has_token():
                    if self.session_check():
                        self._after_sign_in()
                        interval = 1        # back online: read straight away
                    else:
                        interval = EXPIRED_RETRY_S if self.status["session"] == "expired" else LOGIN_RETRY_S
                else:
                    interval = 600  # signed out: nothing to do until the user signs in
            except Exception as e:  # noqa: BLE001
                log.warning("poll failed: %s", e)
            self._poke.wait(interval)
            self._poke.clear()

    @property
    def perms(self) -> dict[int, int]:
        raw = self.vehicle.get("permissions") or {}
        return {int(k): int(v) for k, v in raw.items()}

    def read_permissions(self) -> dict[int, int]:
        """Read-only: which functions Jaecoo allows for this car/account. Never acts on the car."""
        self.vehicle["permissions_ts"] = int(time.time())
        tuid = self.vehicle.get("tuserid")
        if not (self.vin and tuid):
            return self.perms
        try:
            self.m.W._bff_login()
            j = self._bff_post(P.PATH, {"vin": self.vin, "tUserId": str(tuid),
                                        "channelId": self.s.channel_id})
        except Exception as e:  # noqa: BLE001
            log.warning("permission list read failed: %s", e)
            return self.perms
        perms = P.normalize(j)
        if perms:
            before = self.vehicle.get("permissions")
            self.vehicle["permissions"] = {str(k): v for k, v in sorted(perms.items())}
            denied = P.denied_categories(perms)
            if before != self.vehicle["permissions"]:
                self.db.add_event("system", "car permissions", True,
                                  f"{len(perms)} entries; not allowed on this car: "
                                  + (", ".join(denied) if denied else "none"))
        else:
            log.info("permission list empty/unreadable: %s", str(j)[:200])
        self._save_vehicle()
        return self.perms

    def unavailable(self) -> dict[str, str]:
        """Commands Jaecoo's permission list says this car/account can't do -> reason.
        Empty when the list is unknown (never hide a function for lack of data)."""
        perms = self.perms
        if not perms:
            return {}
        out = {}
        base_air = {"airType": "1", "temperature": "21.0", "times": "15"}
        for key, spec in self.m.CMD.COMMANDS:
            if not spec.get("endpoint"):
                continue
            ep, _body, skipped, _note = P.adapt(spec["endpoint"], dict(spec["body"]), perms, base_air)
            why = P.verdict(ep, perms)
            if why:
                out[key] = why
            elif PURPOSE_FIELD.get(key) in skipped:
                out[key] = "Jaecoo's permission list has this switched off for this car"
        if "demist_on" in out:
            out["demist_off"] = out["demist_on"]
        return out

    def _climate_temp(self) -> str:
        t = (self.vehicle.get("climate_last") or {}).get("temperature") or 21.0
        return f"{float(t):.1f}"

    def _climate_range(self) -> tuple[float, float]:
        return float(self.vehicle.get("climate_min") or 16), float(self.vehicle.get("climate_max") or 30)

    def _fit_air(self, body: dict) -> dict:
        """A macro resent as a plain climate request keeps the macro's extreme temperature (15/31),
        which is outside what the climate accepts. Bring it, and the duration, into range."""
        out = dict(body)
        if "temperature" in out:
            lo, hi = self._climate_range()
            out["temperature"] = f"{min(max(float(out['temperature']), lo), hi):.1f}"
        if str(out.get("times", "")).isdigit():
            out["times"] = str(choose_duration(int(out["times"]), self.vehicle.get("climate_durations") or []))
        return out

    def read_theft_alarm(self) -> bool | None:
        """Read-only query of the theft alarm switch (no taskId, doesn't wake the car)."""
        self._theft_ts = time.time()
        if not self.vin:
            return None
        self._bind()
        try:
            v = self.m.CMD.query_theft_switch()
        except Exception as e:  # noqa: BLE001
            log.warning("theft alarm query failed: %s", e)
            return self.theft_alarm
        if v is not None:
            self.theft_alarm = bool(v)
        return self.theft_alarm

    def raw_view(self) -> dict:
        """Every field the car/cloud has sent, for discovering what this car reports."""
        with self._lock:
            fields = {k: v for k, v in self.fields.items() if k.lower() not in RAW_HIDE}
        last = self.db.last_valid_raw()
        awake = {}
        if last and last.get("raw"):
            try:
                awake = {k: v for k, v in json.loads(last["raw"]).items() if k.lower() not in RAW_HIDE}
            except ValueError:
                awake = {}
        return {"current": dict(sorted(fields.items())),
                "awake": dict(sorted(awake.items())), "awake_ts": last["ts"] if last else None}

    # ───────────────────────── health / faults ─────────────────────────
    def error_map(self) -> dict[str, str]:
        """Jaecoo's own error-code dictionary, cached in the data dir for a week."""
        if self._err_map is not None:
            return self._err_map
        path = self.s.data_dir / "error_codes.json"
        try:
            if time.time() - path.stat().st_mtime < ERR_CODES_MAX_AGE_S:
                self._err_map = json.loads(path.read_text(encoding="utf-8"))
                return self._err_map
        except (OSError, ValueError):
            pass
        if self.status.get("session") != "ok":
            return {}   # not signed in: don't call out, try again later
        m: dict[str, str] = {}
        try:
            _st, j = self._bff_get("/tsp/dictConfig/c/allErrorCodes")
            _walk_codes(j, m)
        except Exception as e:  # noqa: BLE001
            log.info("error-code dictionary unavailable: %s", e)
        if m:
            path.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
        self._err_map = m
        return m

    def decode(self, code: str | None) -> str | None:
        if not code:
            return None
        local = self.m.CODES.meaning(code, default=None)
        if local:
            return local
        try:
            return self.error_map().get(str(code))
        except Exception:  # noqa: BLE001
            return None

    def health(self, days: float = 30) -> dict:
        """Fault/warning flags, temperatures, state-change history, failed commands and an
        explained view of battery lost while parked. Read-only: uses what's already logged."""
        with self._lock:
            f = dict(self.fields)
        flags = [{"field": k, "label": WARNINGS.get(k) or _humanize(k), "value": v, "active": bool(_on(v))}
                 for k, v in sorted(f.items()) if FAULT_RE.search(k)]
        temps = [{"field": k, "label": _humanize(k), "value": _num(f, k)}
                 for k in sorted(f) if "temp" in k.lower() and "tyre" not in k.lower()]
        errors = []
        for e in self.db.failed_commands(50):
            m = re.search(r"\b([A-Z]\d{5})\b", e.get("detail") or "")
            code = m.group(1) if m else None
            errors.append(e | {"code": code, "meaning": self.decode(code) if code else None})
        changes = [c for c in self.db.field_changes(300) if c["prev"] is not None]
        for c in changes:
            c["label"] = WARNINGS.get(c["field"]) or _humanize(c["field"])
            c["fault"] = bool(FAULT_RE.search(c["field"]))
        now = int(time.time())
        since = now - int(max(1.0, min(days, 365)) * 86400)
        rows = self.db.samples(since)
        parked = AN.parked_periods(rows, self.db.events_between(since, now + 1), self.s.battery_kwh,
                                   raw_at=self.db.raw_at,
                                   raws=lambda a, b: self.db.samples(a, b, with_raw=True))
        return {
            "flags": flags, "warnings": [x["label"] for x in flags if x["active"] and x["field"] in WARNINGS],
            "temps": temps, "changes": changes, "errors": errors, "parked": parked[::-1],
            "wakes_7d": self.db.count_events("car", "woke up", now - 7 * 86400),
            "connection": {"online": _on(f.get("onlineStatus")), "last_read": self.status.get("last_read"),
                           "last_push": self.status.get("last_mqtt"),
                           "mqtt": self.status.get("mqtt_connected")},
            "explore": [{"key": k, "path": p, "label": lbl, "kind": kind} for k, (kind, p, lbl) in EXPLORE.items()],
            "days": days,
        }

    def trip(self, start: int) -> dict:
        rows = self.db.samples(start - 1, start + 2 * 86400, with_raw=True)
        g = AN.find_session(rows, start)
        if not g or ST.classify(g) != "trip":
            raise CarError("Trip not found", 404)
        return AN.trip_detail(g, self.s.battery_kwh, self.fuel_factor)

    # ───────────────────────── API explorer (read-only) ─────────────────────────
    def _bff_get(self, path: str) -> tuple[int, Any]:
        access = self.m.W._access_token()
        H = self.m.A.headers_post(path, extra={"Authorization": f"Bearer {access}",
                                               "Accept": "application/json, text/plain, */*"})
        r = requests.get(self.m.A.BFF + path, headers=H, timeout=25)
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, {"raw": r.text[:500]}

    def explore(self, key: str) -> dict:
        """Run one of the known READ-ONLY API calls and return its response (credentials and
        identifiers hidden). Never sends a command."""
        if key not in EXPLORE:
            raise CarError("Unknown API call", 404)
        if not self.vin and key not in ("vehicles", "error_codes", "app_env", "inbox", "inbox_unread"):
            raise CarError("No vehicle yet — sign in first", 409)
        kind, path, label = EXPLORE[key]
        if not self._explore_lock.acquire(timeout=30):
            raise CarError("Another API call is still running", 409)
        try:
            wait = 2 - (time.time() - self._last_explore)
            if wait > 0:
                time.sleep(wait)
            self._bind()
            t0 = time.time()
            if kind == "tsp":
                ut, _tu = self.m.W._bff_login()
                if not ut:
                    raise CarError("Session expired — sign in again", 401)
                status, j = self.m.W._signed_post(ut, path, {"vin": self.vin})
            elif kind == "bff_post":
                self.m.W._bff_login()
                body = ({} if key == "vehicles" else {"pageNo": 1, "pageSize": 20} if key == "inbox"
                        else {"vin": self.vin})
                if key == "permissions":
                    body |= {"tUserId": str(self.vehicle.get("tuserid") or ""), "channelId": self.s.channel_id}
                status = 200
                j = self._bff_post(path, body)
            else:
                status, j = self._bff_get(path)
        except CarError:
            raise
        except Exception as e:  # noqa: BLE001
            raise CarError(f"Call failed: {type(e).__name__}", 502) from e
        finally:
            self._last_explore = time.time()
            self._explore_lock.release()
        code = j.get("code") if isinstance(j, dict) else None
        if key == "realtime" and isinstance(j, dict):
            payload = self.m.W._payload(j)
            if payload:
                self._on_realtime(payload)
        self.db.add_event("system", f"API: {label}", None, f"HTTP {status} {code or ''}".strip())
        return {"key": key, "label": label, "path": path, "status": status, "code": code,
                "meaning": self.decode(code) if code and str(code) not in ("0", "000000", "200") else None,
                "ms": round((time.time() - t0) * 1000), "response": _redact(j, self.vin)}

    def inbox(self, force: bool = False) -> dict:
        """The official app's message centre (tyre / theft / software-update / dealer notices).
        READ-ONLY: only the paging and unread-count calls are used; the call that marks
        messages as read (updateStatusToRead) is deliberately never made."""
        if not force and self._inbox is not None and time.time() - self._inbox_ts < INBOX_CACHE_S:
            return self._inbox
        if self.status.get("session") != "ok":
            return {"ok": False, "detail": "Not signed in to the car account", "messages": [], "unread": None}
        out: dict = {"ok": True, "detail": "", "messages": [], "unread": None}
        with self._explore_lock:
            try:
                self.m.W._bff_login()
                j = self._bff_post(INBOX_PATH, {"pageNo": 1, "pageSize": 30})
                out["messages"] = _redact(parse_inbox(j), self.vin)
                code = j.get("code")
                if not out["messages"] and code not in (None, 0, "0", 200, "200", "000000"):
                    out.update(ok=False, detail=f"Jaecoo answered {code}: {j.get('msg') or j.get('message') or ''}".strip())
            except Exception as e:  # noqa: BLE001
                out.update(ok=False, detail=f"Inbox unavailable ({type(e).__name__})")
            try:
                _st, u = self._bff_get(UNREAD_PATH)
                d = u.get("data") if isinstance(u, dict) else None
                n = d if isinstance(d, (int, str)) else (
                    next((d[k] for k in ("count", "unread", "unreadCount", "total", "num") if isinstance(d, dict) and k in d), None))
                out["unread"] = int(n) if n is not None and str(n).isdigit() else None
            except Exception:  # noqa: BLE001
                pass
            finally:
                self._last_explore = time.time()
        self._inbox, self._inbox_ts = out, time.time()
        return out

    def wake(self) -> None:
        """Ask Jaecoo to wake the car by SMS to its modem (/asc/vehicleControl/smsAwaken).
        ACTS on the car: rate-limited by Jaecoo and uses a little 12 V battery. Background."""
        if self.status.get("busy"):
            raise CarError("Busy — try again in a minute", 409)
        if not self.vin:
            raise CarError("No vehicle yet — sign in first", 409)

        def run():
            msgs: list[str] = []
            self.status["busy"] = "Waking the car…"
            try:
                self._bind()
                res = self.m.W.do_wake(msgs.append, is_awake=lambda: time.time() - (
                    self.status.get("last_mqtt") or 0) < 60, send_sms=True)
                ok = bool(isinstance(res, dict) and res.get("online"))
                self.db.add_event("command", "Wake car (SMS)", ok, msgs[-1] if msgs else "")
                if ok:
                    self._poke.set()
            except Exception as e:  # noqa: BLE001
                self.db.add_event("command", "Wake car (SMS)", False, f"{type(e).__name__}: {e}")
            finally:
                self.status["busy"] = None

        threading.Thread(target=run, name="wake", daemon=True).start()

    # ───────────────────────── API view ─────────────────────────
    def snapshot(self) -> dict:
        with self._lock:
            f = dict(self.fields)
            pos = dict(self.position) if self.position else None
        last_valid = self.db.last_valid_sample()
        if pos is None:
            lp = self.db.last_position()
            if lp:
                pos = {"lat": lp["lat"], "lon": lp["lon"], "ts": lp["ts"]}
        live = self.is_active()
        soc_live = _num(f, "dumpEnergy")
        soc = soc_live if (live and soc_live and soc_live > 0) else (last_valid or {}).get("soc")
        odo_live = _num(f, "odometer")
        odo = odo_live if live and odo_live else (last_valid or {}).get("odometer") or odo_live
        lock = f.get("doorLock")
        cs = f.get("chargeState")
        hv = bool(_on(f.get("hVoltageState")) or _on(f.get("engineState")) or _code(cs) == "1")
        range_ev = _num(f, "pureElectricRange", "dynamicPureElectricRange")
        if not range_ev and not (hv and soc_live):   # parked: 0 = "no data", keep the last real one
            range_ev = (last_valid or {}).get("range_ev") or None
        range_fuel = _num(f, "mileageSurplus")
        # `cruiseRange` is NOT the total: it's the petrol range again, in miles
        if range_ev is not None and range_fuel is not None:
            range_total = range_ev + range_fuel
        else:   # battery-electric cars have no petrol range
            range_total = range_ev if str(self.vehicle.get("power_type")) == "0" else None
        fuel = _num(f, "oilSurplus")
        return {
            "unavailable": self.unavailable(),
            "vehicle": {k: self.vehicle.get(k) for k in ("name", "model", "power_type", "climate_min",
                                                          "climate_max", "climate_step", "climate_durations")}
                       | {"vin": self.vin},
            "status": dict(self.status),
            "live": live,
            "battery": {
                "soc": soc, "soc_ts": (last_valid or {}).get("ts") if not live else int(time.time()),
                "range_ev": range_ev,
                "range_fuel": range_fuel,
                "fuel_pct": fuel if self.fuel_is_percent else None,
                "fuel_l": None if fuel is None else round(fuel * self.fuel_factor, 1),
                "voltage": _num(f, "totalVoltage", invalid=(0.0,)),
                "current": _num(f, "totalCurrent", invalid=(-1000.0,)),
                "charge_power": _num(f, "chargingPower"),
                "charge_state": CHARGE_STATE.get(_code(cs), cs),
                "plugged": _on(f.get("chargeGunState")),
                "remain_min": _num(f, "remainChargeTime"),
                "avg_kwh_100": _num(f, "avgHkPowerKwh50km", "avgHkPower", invalid=(-100.0,)),
                "avg_fuel_l100": _num(f, "averageFuel", invalid=(0.0, -100.0)),
                "range_total": range_total,
                "schedule": SCHEDULE_STATE.get(_code(f.get("appointmentChargeState"))),
                "fast_gun": FAST_GUN.get(_code(f.get("fastChargingGunStatus"))),
                "capacity_kwh": self.s.battery_kwh,
            },
            "online": _on(f.get("onlineStatus")),
            "theft_alarm": self.theft_alarm,
            "warnings": [label for k, label in WARNINGS.items() if _on(f.get(k))],
            "odometer": odo,
            "speed": _num(f, "vehicleSpeed"),
            "locked": None if lock is None else str(lock) in ("0", "0.0"),
            "doors": {v: _on(f.get(k)) for k, v in DOORS.items()},
            "windows": {v: _on(f.get(k)) for k, v in WINDOWS.items()},
            "climate": {v: _on(f.get(k)) for k, v in CLIMATE.items()}
                       | {"target": _num(f, "frontSetTempLeft"), "inside": _num(f, "inCarTemperature"),
                          "sent": self.vehicle.get("climate_last")},
            "tyres": {k: {"bar": None if _num(f, p) is None else round(_num(f, p) / 100, 2),
                          "temp": _num(f, t)} for k, (p, t) in TYRES.items()},
            "position": pos,
            "distance_unit": self.s.distance_unit,
        }
