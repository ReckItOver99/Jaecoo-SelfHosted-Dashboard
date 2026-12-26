"""Adapt commands to what the backend allows on THIS vehicle.

Ported from chery-connect-ha/omoda9-ha `core/permessi.py` (MIT), which measured it on a
Jaecoo 7 PHEV (issue #1): the backend validates every command body field by field against
the vehicle's permission list (BFF /tsp/v1/app/vmc/queryVehicleAuthority). One denied field
rejects the whole request with A00084. The official app handles this two ways:

1. Rerouting. A function can exist under more than one category. On the Jaecoo 7 the
   dedicated seat endpoint (category 214) is denied, but the same seat fields are allowed
   inside airControl (204). So the seat command is sent as a climate command, which also
   turns the climate on or off with it.
2. Pruning. Before a macro (heat-all / cool-all) is sent, the fields the car doesn't allow
   are removed, so the rest still works.

Rule: unknown or unreadable list => send exactly as before. Never remove a function because
of missing data.
"""
from __future__ import annotations

PATH = "/tsp/v1/app/vmc/queryVehicleAuthority"

CATEGORY = {
    "airControl": 204, "heatingControl": 209, "coolingControl": 210, "seatControl": 214,
    "frontWindshieldControl": 215, "backDefrostingControl": 232, "steeringWheelControl": 208,
    "lockControl": 203, "powerLiftgateControl": 205, "windowControl": 206,
    "skylightControl": 207, "chargeStartStopControl": 220, "chargeAppointControl": 213,
    "findCar": 202, "vehicleLocation": 211,
}
CATEGORY_NAME = {
    204: "climate", 209: "heat-everything", 210: "cool-everything", 214: "seat heating/vent",
    215: "windscreen heating", 232: "rear defrost", 208: "steering wheel heat", 203: "locks",
    205: "boot", 206: "windows", 207: "sunroof", 220: "start/stop charging",
    213: "charging schedule", 202: "flash lights", 211: "locate",
}

# per-endpoint optional fields -> child permission id
PRUNABLE = {
    "heatingControl": {"steerWheelHeatSwitch": 2094, "frontWindshieldHeat": 2095,
                       "mSeatHeating": 2096, "pSeatHeating": 2097, "blSeatHeating": 2098,
                       "brSeatHeating": 2099, "backDefrosting": 20910},
    "coolingControl": {"mSeatAiry": 2104, "pSeatAiry": 2105, "blSeatAiry": 2106, "brSeatAiry": 2107},
    "airControl": {"airPurControlType": 2046, "frontDefrosting": 2045,
                   "mSeatHeating": 2047, "pSeatHeating": 2048, "mSeatAiry": 2049, "pSeatAiry": 20410,
                   "backDefrosting": 20411, "blSeatHeating": 20412, "brSeatHeating": 20413,
                   "blSeatAiry": 20414, "brSeatAiry": 20415, "frontWindshieldHeat": 20416},
}
BASE_ITEM = {"heatingControl": 2093, "coolingControl": 2103, "airControl": 2041}
# (dedicated endpoint, field) -> (dedicated child id, airControl child id)
REROUTE = {
    ("backDefrostingControl", "backDefrosting"): (2321, 20411),
    ("frontWindshieldControl", "frontWindshieldHeat"): (2151, 20416),
    ("seatControl", "mSeatHeating"): (2141, 2047), ("seatControl", "pSeatHeating"): (2142, 2048),
    ("seatControl", "mSeatAiry"): (2143, 2049), ("seatControl", "pSeatAiry"): (2144, 20410),
    ("seatControl", "blSeatHeating"): (2145, 20412), ("seatControl", "brSeatHeating"): (2146, 20413),
    ("seatControl", "blSeatAiry"): (2147, 20414), ("seatControl", "brSeatAiry"): (2148, 20415),
}
RECOMPOSE = {"coolingControl": "airControl"}
_STRUCTURAL = ("airControlType", "airType", "temperature")
_RENAME = {"duration": "times"}
CYCLE = {"chargeAppointControl": (2131, 2132, "cycleData")}  # custom days id, every-day id


def _int(x):
    try:
        return int(str(x).strip())
    except (TypeError, ValueError):
        return None


def normalize(payload) -> dict[int, int]:
    """Raw BFF response -> {id: state}. Anything unexpected -> {} (= unknown)."""
    try:
        data = payload.get("data") if isinstance(payload, dict) else None
        items = data.get("permissionList") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return {}
        out = {}
        for it in items:
            if isinstance(it, dict):
                i, s = _int(it.get("id")), _int(it.get("state"))
                if i is not None and s is not None:
                    out[i] = s
        return out
    except Exception:  # noqa: BLE001
        return {}


def allowed(perms: dict, item: int | None) -> bool:
    """True if allowed OR unknown (permissive by design)."""
    if not perms or item is None:
        return True
    return perms.get(item, 1) != 0


def category_closed(endpoint: str, perms: dict) -> bool:
    return not allowed(perms, CATEGORY.get(endpoint))


def base_denied(endpoint: str, perms: dict) -> bool:
    return not allowed(perms, BASE_ITEM.get(endpoint))


def denied_categories(perms: dict) -> list[str]:
    return [CATEGORY_NAME[c] for c in CATEGORY_NAME if perms and perms.get(c) == 0]


def prune(endpoint: str, body: dict, perms: dict) -> tuple[dict, list]:
    table = PRUNABLE.get(endpoint)
    if not perms or not table:
        return body, []
    skipped = [k for k in body if k in table and not allowed(perms, table[k])]
    return ({k: v for k, v in body.items() if k not in skipped}, skipped) if skipped else (body, [])


def recompose(endpoint: str, body: dict, perms: dict):
    dest = RECOMPOSE.get(endpoint)
    if not perms or not dest:
        return endpoint, body, None
    if not (category_closed(endpoint, perms) or base_denied(endpoint, perms)):
        return endpoint, body, None
    if category_closed(dest, perms) or base_denied(dest, perms):
        return endpoint, body, None
    extras = PRUNABLE.get(dest, {})
    new: dict = {}
    for k, v in body.items():
        if k in _STRUCTURAL:
            new[k] = v
        elif k in _RENAME:
            new[_RENAME[k]] = v
        elif k in extras:
            new[k] = v
        else:
            return endpoint, body, None  # a field we can't translate: don't guess
    return dest, new, "this car doesn't allow the macro, so it was sent as one climate request"


def reroute(endpoint: str, body: dict, perms: dict, base_air: dict):
    if not perms:
        return endpoint, body, None
    for field in list(body):
        rule = REROUTE.get((endpoint, field))
        if not rule:
            continue
        dedicated, alt = rule
        if allowed(perms, dedicated) and not category_closed(endpoint, perms):
            return endpoint, body, None
        if not allowed(perms, alt) or category_closed("airControl", perms):
            return endpoint, body, None
        on = str(body.get(field, "0")).strip() not in ("0", "", "false", "False")
        new = dict(base_air)
        new["airControlType"] = "1" if on else "0"
        new[field] = body[field]
        return "airControl", new, ("sent through the climate control (the way the official app does it "
                                   "on this car), so the climate also turned " + ("on" if on else "off"))
    return endpoint, body, None


def adapt(endpoint: str, body: dict, perms: dict, base_air: dict):
    """-> (endpoint, body, skipped_fields, note)."""
    if not perms:
        return endpoint, body, [], None
    endpoint, body, note = recompose(endpoint, body, perms)
    if note is None:
        endpoint, body, note = reroute(endpoint, body, perms, base_air)
    body, skipped = prune(endpoint, body, perms)
    return endpoint, body, skipped, note


def verdict(endpoint: str | None, perms: dict) -> str | None:
    """Explanation when the command is going to be refused whatever we do."""
    if not perms or not endpoint:
        return None
    if category_closed(endpoint, perms):
        name = CATEGORY_NAME.get(CATEGORY.get(endpoint), endpoint)
        return f"Jaecoo's permission list for this car/account has '{name}' switched off"
    if base_denied(endpoint, perms):
        return "Jaecoo's permission list for this car doesn't allow the core of this request"
    return None


def cycle_denied(endpoint: str, body: dict, perms: dict) -> bool:
    rule = CYCLE.get(endpoint)
    if not perms or not rule:
        return False
    custom_id, week_id, field = rule
    days = None
    for plan in body.get("chargeAppointPlans") or []:
        if isinstance(plan, dict) and isinstance(plan.get(field), list):
            days = plan[field]
    if not days:
        return False
    return not allowed(perms, week_id if len(days) == 7 else custom_id)
