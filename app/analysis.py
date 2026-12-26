"""Where did the battery go? Logical estimates for a trip, and for time spent parked.

These are ESTIMATES, not measurements, and every figure says how it was worked out:
  * battery % arrives in whole numbers, so any single % change is +-1%;
  * pack voltage/current (-> power) is one snapshot per poll, and only while the car is awake;
  * the car never says WHICH consumer used the energy, so the split comes from what else was
    happening at the time: speed, engine, climate, commands sent, wake-ups.
Pure functions (unit-tested): the caller passes rows/events and two small raw-data lookups.
"""
from __future__ import annotations

import json
from typing import Callable

from . import stats as ST

BANDS = (("Stopped", 0, 3), ("Town (under 50 km/h)", 3, 50), ("Rural (50-90 km/h)", 50, 90),
         ("Motorway (over 90 km/h)", 90, 10_000))
CLIMATE_KW = 2.0     # assumed average draw of the climate when nothing was measured (kW)
BASE_KW = 0.3        # assumed electronics/12 V draw with the car on and the climate off (kW)
MIN_PARK_H = 1.0
NORMAL_PCT_DAY = 1.0
HIGH_PCT_DAY = 3.0
HEAT_WORDS = ("climate on", "heat", "cool", "defrost", "demist", "seat", "steering")


def _raw(s: dict) -> dict:
    r = s.get("_r")
    if r is None:
        try:
            r = json.loads(s.get("raw") or "{}")
        except (TypeError, ValueError):
            r = {}
        s["_r"] = r if isinstance(r, dict) else {}
    return s["_r"]


def _on(v) -> bool | None:
    if v is None or str(v).strip() in ("", "None"):
        return None
    try:
        return float(v) != 0
    except (TypeError, ValueError):
        return None


def _r(v, n=1):
    return None if v is None else round(v, n)


def _p(x: float) -> str:
    """1.0 -> '1', 1.84 -> '1.8'."""
    return f"{x:.1f}".rstrip("0").rstrip(".")


def _band(kmh: float) -> str:
    for name, lo, hi in BANDS:
        if lo <= kmh < hi:
            return name
    return BANDS[-1][0]


# ───────────────────────────── trips ─────────────────────────────
def find_session(rows: list[dict], start: int) -> list[dict] | None:
    for g in ST.sessions(rows):
        if g[0]["ts"] == start:
            return g
    return None


def trip_detail(group: list[dict], cap: float, fuel_factor: float = 1.0) -> dict:
    """Breakdown of one trip. `group` = the trip's valid samples, WITH raw.
    fuel_factor: litres per unit of the car's fuel reading."""
    pts = []
    for s in group:
        r = _raw(s)
        v, i = s.get("voltage"), s.get("current")
        pts.append({"ts": s["ts"], "soc": s["soc"], "odo": s.get("odometer"), "speed": s.get("speed"),
                    "kw": v * i / 1000 if v is not None and i is not None else None,
                    "engine": bool(_on(r.get("engineState"))), "climate": bool(_on(r.get("frontHVACState"))),
                    "lat": s.get("lat"), "lon": s.get("lon")})

    soc_used = group[0]["soc"] - group[-1]["soc"]
    # The current's sign convention isn't documented: EV-only driving at speed must be discharge,
    # so orient it from those readings, else from whether the battery % fell.
    ev_kw = sorted(p["kw"] for p in pts if p["kw"] is not None and not p["engine"] and (p["speed"] or 0) > 5)
    all_kw = [p["kw"] for p in pts if p["kw"] is not None]
    sign = 1
    if ev_kw:
        sign = 1 if ev_kw[len(ev_kw) // 2] >= 0 else -1
    elif all_kw and soc_used != 0:
        sign = 1 if (sum(all_kw) >= 0) == (soc_used > 0) else -1
    for p in pts:
        if p["kw"] is not None:
            p["kw"] = sign * p["kw"]

    segs = []
    for p, q in zip(pts, pts[1:]):
        dt = q["ts"] - p["ts"]
        if dt <= 0:
            continue
        km = max(0.0, q["odo"] - p["odo"]) if p["odo"] is not None and q["odo"] is not None else 0.0
        kws = [x for x in (p["kw"], q["kw"]) if x is not None]
        segs.append({"dt": dt, "km": km, "kmh": km / dt * 3600, "kw": sum(kws) / len(kws) if kws else None,
                     "dsoc": p["soc"] - q["soc"], "engine": p["engine"] or q["engine"],
                     "climate": p["climate"] or q["climate"]})
    total_s = sum(x["dt"] for x in segs) or 1
    soc_kwh = soc_used / 100 * cap
    powered_s = sum(x["dt"] for x in segs if x["kw"] is not None)

    if segs and powered_s >= 0.5 * total_s:
        for x in segs:   # gaps in power: carry the trip's average power
            x["e"] = (x["kw"] if x["kw"] is not None else 0) * x["dt"] / 3600
        p_total = sum(x["e"] for x in segs)
        if soc_used >= 2 and p_total > 0:
            scale, method = soc_kwh / p_total, ("pack power readings, scaled to match the battery % "
                                                 "actually used")
        else:
            scale, method = 1.0, "pack power readings (voltage x current at each poll)"
    else:
        for x in segs:
            x["e"] = x["dsoc"] / 100 * cap
        scale, method = 1.0, "battery % changes between polls (coarse: 1% steps)"
    for x in segs:
        x["e"] *= scale
    total_kwh = sum(x["e"] for x in segs)

    def bucket(pred):
        sel = [x for x in segs if pred(x)]
        km = sum(x["km"] for x in sel)
        kwh = sum(x["e"] for x in sel)
        return {"km": _r(km), "minutes": round(sum(x["dt"] for x in sel) / 60), "kwh": _r(kwh, 2),
                "kwh_per_100km": _r(kwh / km * 100) if km >= 0.5 and kwh > 0 else None,
                "share": _r(kwh / total_kwh * 100, 0) if total_kwh > 0 else None}

    bands = [{"name": n, **bucket(lambda x, n=n: _band(x["kmh"]) == n)} for n, _lo, _hi in BANDS]
    bands = [b for b in bands if b["minutes"] or b["km"]]
    ev = bucket(lambda x: not x["engine"])
    eng = bucket(lambda x: x["engine"])
    clim_min = round(sum(x["dt"] for x in segs if x["climate"]) / 60)
    regen = -sum(x["e"] for x in segs if x["e"] < 0)

    stopped = [x for x in segs if x["kmh"] < 3 and not x["engine"] and x["kw"] is not None]
    stopped_s = sum(x["dt"] for x in stopped)
    hours = total_s / 3600
    if stopped_s >= 120:
        aux_kw = max(0.0, sum(x["kw"] * x["dt"] for x in stopped) / stopped_s * scale)
        aux_how = f"measured: average draw while stopped ({round(stopped_s / 60)} min)"
    else:
        aux_kw = CLIMATE_KW if clim_min * 60 > total_s / 2 else BASE_KW
        aux_how = ("assumed: no stops long enough to measure, so a typical "
                   + ("climate-on" if aux_kw == CLIMATE_KW else "climate-off") + " draw")
    aux_kwh = min(max(total_kwh, 0.0), aux_kw * hours)

    peaks = sorted((p for p in pts if p["kw"] is not None), key=lambda p: -p["kw"])[:3]
    km = (group[-1]["odometer"] or 0) - (group[0]["odometer"] or 0)
    fuel = None
    if group[0].get("fuel_l") is not None and group[-1].get("fuel_l") is not None:
        fuel = max(0.0, group[0]["fuel_l"] - group[-1]["fuel_l"]) * fuel_factor
    km_ev, km_fuel = ST.ev_split(group[0], group[-1])

    tips = []
    moving = [b for b in bands if b["kwh_per_100km"] and not b["name"].startswith("Stopped")]
    if len(moving) >= 2:
        hi, lo = max(moving, key=lambda b: b["kwh_per_100km"]), min(moving, key=lambda b: b["kwh_per_100km"])
        tips.append(f"{hi['name'].split(' (')[0]} driving used {hi['kwh_per_100km']} kWh/100 km, against "
                    f"{lo['kwh_per_100km']} in {lo['name'].split(' (')[0].lower()} driving. Speed is usually "
                    "the biggest factor: air drag rises steeply above about 90 km/h.")
    if total_kwh > 0 and aux_kwh > 0:
        tips.append(f"Climate and electronics took about {aux_kwh:.2f} kWh ({aux_kwh / total_kwh * 100:.0f}% of "
                    f"the trip) at roughly {aux_kw:.1f} kW ({aux_how}). The rest, about "
                    f"{max(0.0, total_kwh - aux_kwh):.2f} kWh, moved the car.")
    if clim_min:
        tips.append(f"The climate was on for {clim_min} of {round(total_s / 60)} minutes. Heating a cold cabin "
                    "is the largest non-driving load; pre-heating while plugged in saves battery.")
    if eng["minutes"]:
        tips.append(f"The engine ran for {eng['minutes']} min ({eng['km']} km). While it runs, the battery can "
                    "hold steady or even gain, so battery % understates the energy used"
                    + (f"; {fuel:.1f} L of fuel went too." if fuel else "."))
    if regen > 0.05:
        tips.append(f"Braking and coasting put back about {regen:.2f} kWh (regeneration).")
    if peaks and peaks[0]["kw"] > 0:
        pk = peaks[0]
        tips.append(f"Highest draw: {pk['kw']:.0f} kW at {pk['speed'] or 0:.0f} km/h. Short peaks come from "
                    "accelerating or climbing; a high draw that stays up comes from speed.")
    if soc_used <= 1:
        tips.append("The battery % moved by 1% or less, so the totals are rough (readings are whole numbers).")

    return {
        "start": group[0]["ts"], "end": group[-1]["ts"], "minutes": round(total_s / 60),
        "km": _r(km), "km_ev": km_ev, "km_fuel": km_fuel, "soc_start": group[0]["soc"], "soc_end": group[-1]["soc"],
        "kwh": _r(total_kwh, 2), "kwh_per_100km": _r(total_kwh / km * 100) if km > 0 and total_kwh > 0 else None,
        "fuel_l": _r(fuel), "method": method,
        "bands": bands, "ev": ev, "engine": eng, "climate_minutes": clim_min, "regen_kwh": _r(regen, 2),
        "aux": {"kw": _r(aux_kw, 2), "kwh": _r(aux_kwh, 2), "how": aux_how},
        "drive_kwh": _r(max(0.0, total_kwh - aux_kwh), 2),
        "peaks": [{"ts": p["ts"], "kw": _r(p["kw"]), "speed": p["speed"], "soc": p["soc"]} for p in peaks],
        "points": [[p["ts"], p["soc"], p["speed"], _r(p["kw"]), int(p["engine"]), int(p["climate"])] for p in pts],
        "insights": tips,
    }


# ───────────────────────────── parked ─────────────────────────────
def _heat_cmd(name: str) -> bool:
    n = (name or "").lower()
    return not n.endswith(" off") and any(w in n for w in HEAT_WORDS)


def parked_periods(rows: list[dict], events: list[dict], cap: float,
                   raw_at: Callable[[int], dict] | None = None,
                   raws: Callable[[int, int], list[dict]] | None = None) -> list[dict]:
    """Every stretch between two drives/charges, with the battery lost and its likely causes.

    rows: samples (raw not needed); events: activity-log rows in the same window;
    raw_at(ts) -> the car's raw frame at/just before ts; raws(a, b) -> samples with raw in [a, b].
    Short wake-ups in between (climate, 12 V top-ups) are reported as awake episodes."""
    raw_at = raw_at or (lambda _ts: {})
    raws = raws or (lambda _a, _b: [])
    gs = ST.sessions(rows)
    if not gs:
        return []
    kinds = [ST.classify(g) for g in gs]
    marks = [i for i, k in enumerate(kinds) if k != "idle"]
    if not marks or marks[0] != 0:
        marks.insert(0, 0)
    ongoing_end = len(gs) - 1 if kinds[-1] == "idle" and marks[-1] != len(gs) - 1 else None
    if ongoing_end is not None:
        marks.append(ongoing_end)

    out = []
    for i, j in zip(marks, marks[1:]):
        a, b = gs[i][-1], (gs[j][-1] if j == ongoing_end else gs[j][0])
        hours = (b["ts"] - a["ts"]) / 3600
        if hours < MIN_PARK_H:
            continue
        drop = a["soc"] - b["soc"]
        moved = (b["odometer"] or 0) - (a["odometer"] or 0)
        if moved >= ST.MIN_TRIP_KM:
            if moved > ST.MAX_UNSEEN_KM or kinds[j] != "trip":
                continue
            z = gs[j][-1]
            trip_km = z["odometer"] - b["odometer"]
            if trip_km <= 0:
                continue
            drop -= moved * max(0.0, (b["soc"] - z["soc"]) / trip_km)
        if drop < 0:
            continue   # it gained charge unobserved: nothing to explain
        out.append(_explain(a, b, drop, hours, gs[i + 1:j + (1 if j == ongoing_end else 0)],
                            events, cap, raw_at, raws, ongoing=(j == ongoing_end)))
    return out


def _explain(a, b, drop, hours, idle, events, cap, raw_at, raws, ongoing) -> dict:
    ev = [e for e in events if a["ts"] < e["ts"] <= b["ts"]]
    awake = []
    for g in idle:
        s, e = g[0]["ts"], g[-1]["ts"]
        lost = max(0.0, g[0]["soc"] - g[-1]["soc"])
        cmds = [x["name"] for x in ev if x["kind"] == "command" and x.get("ok") == 1
                and s - 600 <= x["ts"] <= e + 60 and _heat_cmd(x["name"])]
        frames = [_raw(x) for x in raws(s, e)]
        mins = max(1, round((e - s) / 60))
        if cmds:
            cause = "Remote " + ", ".join(dict.fromkeys(c.lower() for c in cmds)) + " (sent from this dashboard)"
        elif any(_on(f.get("frontHVACState")) for f in frames):
            cause = "Climate ran: started in the car, by a climate timer, or from the official app"
        elif any(_on(f.get("engineState")) for f in frames):
            cause = "Engine ran while parked (battery protection or a warm-up)"
        else:
            cause = ("The car woke by itself, most likely to top up its 12 V battery from the main battery "
                     "(normal for a plug-in hybrid), or for a software/telematics task")
        awake.append({"start": s, "end": e, "minutes": mins, "soc_lost": _r(lost), "cause": cause})
    # whatever the awake readings already covered was lost while the car was awake
    awake_lost = min(drop, sum(x["soc_lost"] for x in awake))
    asleep_lost = max(0.0, drop - awake_lost)
    asleep_h = max(0.01, hours - sum(x["minutes"] for x in awake) / 60)
    asleep_rate = asleep_lost / asleep_h * 24

    other_cmds = [x["name"] for x in ev if x["kind"] == "command"
                  and not any(w["start"] - 600 <= x["ts"] <= w["end"] + 60 for w in awake)]
    wakes = sum(1 for x in ev if x["kind"] == "car" and x["name"] == "woke up")
    state = raw_at(b["ts"] - 1)
    if "doorLock" not in state:
        state = raw_at(a["ts"]) or state
    lock = state.get("doorLock")
    windows_open = [k for k in ("frontLeftWindowState", "frontRightWindowState", "backLeftWindowState",
                                "backRightWindowState", "sunroofState") if _on(state.get(k))]

    causes = []
    for w in awake:
        if w["soc_lost"]:
            causes.append({"label": w["cause"], "soc": w["soc_lost"], "kind": "awake"})
    if asleep_lost > 0:
        why = []
        if asleep_lost <= 1 and all(float(x).is_integer() for x in (a["soc"], b["soc"])):
            why.append("Battery % is reported in whole numbers, so 1% can be rounding rather than real loss.")
        why.append("Standby: the telematics unit (remote access) and the alarm keep running on the 12 V "
                   "battery, which the car tops up from the main battery now and then. Top-ups shorter "
                   "than the poll interval aren't seen.")
        if wakes:
            why.append(f"The car's push channel woke {wakes} time{'s' if wakes != 1 else ''} while parked; "
                       "each wake-up keeps the modem and computers on for a few minutes.")
        if other_cmds:
            why.append(f"{len(other_cmds)} remote command{'s' if len(other_cmds) != 1 else ''} sent while parked "
                       f"({', '.join(dict.fromkeys(other_cmds))}); each one wakes the car.")
        why.append("Cold: in low temperatures the battery's charge estimate drops and partly comes back when "
                   "it warms up, without energy really being used.")
        causes.append({"label": "While asleep", "soc": _r(asleep_lost), "kind": "asleep", "why": why})

    if asleep_rate <= NORMAL_PCT_DAY:
        rating, verdict = "normal", "normal standby loss"
    elif asleep_rate <= HIGH_PCT_DAY:
        rating, verdict = "elevated", "a bit higher than typical standby (under 1%/day)"
    else:
        rating, verdict = "high", ("high for standby. Check for a door, boot or light left on, an accessory "
                                    "plugged in, or frequent remote commands/app checks")
    summary = f"Lost {_p(drop)}% (about {drop / 100 * cap:.2f} kWh) over {hours:.0f} h."
    if awake:
        summary += (f" {len(awake)} wake-up{'s' if len(awake) != 1 else ''} with the high-voltage system on "
                    f"account for {_p(awake_lost)}%.")
    summary += f" {_p(asleep_lost)}% went while asleep ({asleep_rate:.1f}%/day): {verdict}."
    whole = all(float(x).is_integer() for x in (a["soc"], b["soc"]))

    return {
        "start": a["ts"], "end": b["ts"], "ongoing": ongoing, "hours": _r(hours),
        "soc_start": a["soc"], "soc_end": b["soc"], "soc_lost": _r(drop),
        "kwh_lost": _r(drop / 100 * cap, 2), "pct_per_day": _r(drop / hours * 24, 2),
        "awake": awake, "awake_soc": _r(awake_lost), "asleep_soc": _r(asleep_lost),
        "asleep_pct_per_day": _r(asleep_rate, 2), "rating": rating,
        "wakes": wakes, "commands": list(dict.fromkeys(other_cmds)),
        "locked": None if lock is None else str(lock) in ("0", "0.0"),
        "windows_open": windows_open,
        "lat": a.get("lat") if a.get("lat") is not None else b.get("lat"),
        "lon": a.get("lon") if a.get("lon") is not None else b.get("lon"),
        "causes": causes, "summary": summary,
        "precision": ("Readings are whole percentages, so each figure is +-1%." if whole
                      else "Battery % readings have one decimal place; the split is still an estimate."),
    }
