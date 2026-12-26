"""Derived statistics from logged telemetry samples. Pure functions (unit-tested).

Only samples taken with high voltage ON (hv=1) carry real SOC/odometer — with HV off the
cloud returns a stale snapshot (old odometer, SOC 0). So everything here works on the
"valid" samples and reasons about the gaps between them:

  session  = run of valid samples with no gap longer than SESSION_GAP_S
  trip     = a session in which the odometer advanced
  charge   = a session with the plug in / charging, or SOC rising with no distance
  parked   = the gap between two sessions with no distance covered -> battery drain
"""
from __future__ import annotations

from datetime import datetime

SESSION_GAP_S = 15 * 60
MIN_TRIP_KM = 0.5
MAX_UNSEEN_KM = 3.0


def valid(samples: list[dict]) -> list[dict]:
    out = [s for s in samples if s.get("hv") and s.get("soc") is not None and s.get("odometer") is not None]
    out.sort(key=lambda s: s["ts"])
    return out


def sessions(samples: list[dict]) -> list[list[dict]]:
    groups: list[list[dict]] = []
    for s in valid(samples):
        if groups and s["ts"] - groups[-1][-1]["ts"] <= SESSION_GAP_S:
            groups[-1].append(s)
        else:
            groups.append([s])
    return groups


def _is_charging(s: dict) -> bool:
    return str(s.get("charge_state") or "") in ("1", "1.0") or (s.get("charge_power") or 0) > 0.2


def classify(group: list[dict]) -> str:
    a, b = group[0], group[-1]
    km = (b["odometer"] or 0) - (a["odometer"] or 0)
    if km >= MIN_TRIP_KM:
        return "trip"
    if any(_is_charging(s) for s in group) or (b["soc"] - a["soc"]) >= 1:
        return "charge"
    return "idle"


def _round(v, n=1):
    return None if v is None else round(v, n)


def ev_split(a: dict, b: dict) -> tuple[float | None, float | None]:
    """(electric km, petrol km) between two samples, from the car's electric-only odometer.
    (None, None) if it's missing or doesn't fit the distance driven."""
    ea, eb = a.get("ev_odometer"), b.get("ev_odometer")
    if ea is None or eb is None:
        return None, None
    km, ev = b["odometer"] - a["odometer"], eb - ea
    if ev < 0 or ev > km + 1.5:     # both count whole km, so allow for rounding
        return None, None
    ev = min(ev, km)
    return _round(ev), _round(km - ev)


def trips(samples: list[dict], battery_kwh: float, fuel_factor: float = 1.0) -> list[dict]:
    """fuel_factor: litres per unit of the car's fuel reading (tank / 100 when it's a %)."""
    out = []
    for g in sessions(samples):
        if classify(g) != "trip":
            continue
        a, b = g[0], g[-1]
        km = b["odometer"] - a["odometer"]
        soc_used = a["soc"] - b["soc"]
        kwh = soc_used / 100.0 * battery_kwh if soc_used > 0 else 0.0
        fuel = None
        if a.get("fuel_l") is not None and b.get("fuel_l") is not None:
            fuel = max(0.0, a["fuel_l"] - b["fuel_l"]) * fuel_factor
        km_ev, km_fuel = ev_split(a, b)
        speeds = [s["speed"] for s in g if s.get("speed") is not None]
        out.append({
            "start": a["ts"], "end": b["ts"], "minutes": round((b["ts"] - a["ts"]) / 60),
            "km": _round(km), "km_ev": km_ev, "km_fuel": km_fuel, "soc_start": a["soc"], "soc_end": b["soc"],
            "kwh": _round(kwh, 2),
            "kwh_per_100km": _round(kwh / km * 100, 1) if km > 0 and kwh > 0 else None,
            "fuel_l": _round(fuel, 1),
            "max_speed": max(speeds) if speeds else None,
            "odo_start": a["odometer"], "odo_end": b["odometer"],
        })
    return out


def charges(samples: list[dict], battery_kwh: float) -> list[dict]:
    out = []
    for g in sessions(samples):
        if classify(g) != "charge":
            continue
        a, b = g[0], g[-1]
        added = b["soc"] - a["soc"]
        powers = [s["charge_power"] for s in g if s.get("charge_power") is not None]
        out.append({
            "start": a["ts"], "end": b["ts"], "minutes": round((b["ts"] - a["ts"]) / 60),
            "soc_start": a["soc"], "soc_end": b["soc"], "soc_added": _round(added),
            "kwh_added": _round(max(0.0, added) / 100.0 * battery_kwh, 2),
            "max_kw": _round(max(powers), 1) if powers else None,
            "lat": b.get("lat"), "lon": b.get("lon"),
        })
    return out


def parked_drain(samples: list[dict], battery_kwh: float, min_hours: float = 1.0) -> list[dict]:
    """Battery lost while parked: last reading of one session -> first reading of the next,
    when the car didn't move in between. Gaps where SOC went up (charged unobserved) are skipped."""
    out = []
    gs = sessions(samples)
    for prev, nxt in zip(gs, gs[1:]):
        a, b = prev[-1], nxt[0]
        hours = (b["ts"] - a["ts"]) / 3600
        if hours < min_hours:
            continue
        drop = a["soc"] - b["soc"]
        moved = (b["odometer"] or 0) - (a["odometer"] or 0)
        if moved >= MIN_TRIP_KM:
            # The first reading after waking often lands a few km into the next drive.
            # Allow a short distance and take off the battery it used, using the
            # next trip's own consumption rate (%/km). Longer gaps = unknown driving.
            if moved > MAX_UNSEEN_KM or classify(nxt) != "trip":
                continue
            z = nxt[-1]
            trip_km = z["odometer"] - b["odometer"]
            if trip_km <= 0:
                continue
            drop -= moved * max(0.0, (b["soc"] - z["soc"]) / trip_km)
        if drop < 0:
            continue
        out.append({
            "start": a["ts"], "end": b["ts"], "hours": _round(hours),
            "soc_start": a["soc"], "soc_end": b["soc"], "soc_lost": _round(drop),
            "kwh_lost": _round(drop / 100.0 * battery_kwh, 2),
            "pct_per_day": _round(drop / hours * 24, 2),
        })
    return out


def daily_distance(samples: list[dict]) -> list[dict]:
    """km per calendar day (local time), from the max odometer seen each day."""
    by_day: dict[str, tuple[float, float]] = {}
    for s in valid(samples):
        d = datetime.fromtimestamp(s["ts"]).strftime("%Y-%m-%d")
        lo, hi = by_day.get(d, (s["odometer"], s["odometer"]))
        by_day[d] = (min(lo, s["odometer"]), max(hi, s["odometer"]))
    out = []
    prev_hi = None
    for d in sorted(by_day):
        lo, hi = by_day[d]
        base = prev_hi if prev_hi is not None else lo
        out.append({"date": d, "km": _round(max(0.0, hi - base)), "odometer": hi})
        prev_hi = hi
    return out


def summary(samples: list[dict], battery_kwh: float) -> dict:
    t = trips(samples, battery_kwh)
    c = charges(samples, battery_kwh)
    p = parked_drain(samples, battery_kwh)
    v = valid(samples)
    km_total = (v[-1]["odometer"] - v[0]["odometer"]) if len(v) > 1 else 0.0
    trip_km = sum(x["km"] or 0 for x in t)
    trip_kwh = sum(x["kwh"] or 0 for x in t)
    split = [x for x in t if x["km_ev"] is not None]
    p_hours = sum(x["hours"] or 0 for x in p)
    p_lost = sum(x["soc_lost"] or 0 for x in p)
    return {
        "samples": len(samples), "valid_samples": len(v),
        "km_total": _round(max(0.0, km_total)),
        "trips": len(t), "trip_km": _round(trip_km), "trip_kwh": _round(trip_kwh, 2),
        "kwh_per_100km": _round(trip_kwh / trip_km * 100, 1) if trip_km > 0 and trip_kwh > 0 else None,
        "km_ev": _round(sum(x["km_ev"] for x in split)) if split else None,
        "km_fuel": _round(sum(x["km_fuel"] for x in split)) if split else None,
        "charges": len(c), "kwh_charged": _round(sum(x["kwh_added"] or 0 for x in c), 2),
        "parked_hours": _round(p_hours), "parked_soc_lost": _round(p_lost),
        "parked_pct_per_day": _round(p_lost / p_hours * 24, 2) if p_hours > 0 else None,
        "battery_kwh": battery_kwh,
    }


def soc_series(samples: list[dict]) -> list[list]:
    return [[s["ts"], s["soc"]] for s in valid(samples)]
