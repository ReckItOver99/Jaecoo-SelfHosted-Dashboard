import json

from app import analysis as AN

CAP = 18.3
H = 3600


def s(ts, soc, odo, hv=1, raw=None, **kw):
    return {"ts": ts, "soc": soc, "odometer": odo, "hv": hv, "raw": json.dumps(raw or {}), **kw}


def _trip(t0, soc0, odo0, n=11):
    return [s(t0 + i * 60, soc0 - i, odo0 + i * 2) for i in range(n)]


def test_parked_period_splits_awake_climate_from_asleep_loss():
    rows = (_trip(0, 80, 1000)                                            # ends 70%, 1020 km
            + [s(5 * H + i * 300, 70 - (i == 2), 1020, raw={"frontHVACState": 1}) for i in range(3)]
            + _trip(12 * H, 67, 1020))
    events = [{"ts": 5 * H - 60, "kind": "command", "name": "Climate ON", "ok": 1},
              {"ts": 8 * H, "kind": "car", "name": "woke up", "ok": None},
              {"ts": 9 * H, "kind": "command", "name": "Lock doors", "ok": 1}]
    out = AN.parked_periods(rows, events, CAP, raw_at=lambda ts: {"doorLock": "0"})
    assert len(out) == 1
    p = out[0]
    assert p["soc_lost"] == 3 and p["awake_soc"] == 1 and p["asleep_soc"] == 2
    assert p["awake"][0]["cause"].startswith("Remote climate on")
    assert p["wakes"] == 1 and p["commands"] == ["Lock doors"] and p["locked"] is True
    assert not p["ongoing"]
    asleep = [c for c in p["causes"] if c["kind"] == "asleep"][0]
    assert any("Lock doors" in w for w in asleep["why"])


def test_self_wake_without_command_is_explained_as_12v_top_up():
    rows = _trip(0, 80, 1000) + [s(6 * H, 70, 1020), s(6 * H + 300, 69, 1020)] + _trip(20 * H, 69, 1020)
    p = AN.parked_periods(rows, [], CAP)[0]
    assert "12 V" in p["awake"][0]["cause"]
    assert p["rating"] == "normal"


def test_ongoing_parked_period_up_to_latest_reading():
    rows = _trip(0, 80, 1000) + [s(30 * H, 68, 1020), s(30 * H + 120, 68, 1020)]
    p = AN.parked_periods(rows, [], CAP)[0]
    assert p["ongoing"] and p["soc_lost"] == 2 and p["rating"] == "elevated"


def test_charged_while_unobserved_is_skipped():
    rows = _trip(0, 60, 1000) + _trip(10 * H, 90, 1020)
    assert AN.parked_periods(rows, [], CAP) == []


def test_trip_detail_bands_aux_and_peaks():
    raw_drive = {"engineState": 0, "frontHVACState": 1}
    rows = []
    t, odo, soc = 0, 1000.0, 80.0
    for i in range(10):          # 10 min stopped with climate: 400 V x 5 A = 2 kW
        rows.append(s(t, soc, odo, raw=raw_drive, voltage=400, current=5, speed=0))
        t += 60
    for i in range(20):          # 20 min at 120 km/h: 400 V x 50 A = 20 kW
        rows.append(s(t, soc, odo, raw=raw_drive, voltage=400, current=50, speed=120))
        t += 60
        odo += 2.0
        soc -= 1.9   # ~6.9 kWh, consistent with the power readings
    g = AN.find_session(rows, 0)
    d = AN.trip_detail(g, CAP)
    names = {b["name"].split(" (")[0] for b in d["bands"]}
    assert {"Stopped", "Motorway"} <= names
    assert d["aux"]["how"].startswith("measured") and 1.0 < d["aux"]["kw"] < 3.0
    assert d["peaks"][0]["kw"] == 20.0 and d["peaks"][0]["speed"] == 120
    assert d["climate_minutes"] >= 25 and d["engine"]["minutes"] == 0
    assert abs(d["kwh"] - (80 - d["soc_end"]) / 100 * CAP) < 0.01   # scaled to the battery % used
    assert any("Climate and electronics" in x for x in d["insights"])


def test_trip_detail_negative_current_convention_is_flipped():
    rows = [s(i * 60, 80 - i, 1000 + i * 1.5, raw={"engineState": 0}, voltage=400, current=-30, speed=90)
            for i in range(10)]
    d = AN.trip_detail(rows, CAP)
    assert d["peaks"][0]["kw"] == 12.0
