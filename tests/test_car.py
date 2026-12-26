"""Readings, sign-in recovery and confirmations, on made-up frames in the format a Jaecoo 7 PHEV sends."""
import json
import sqlite3
import time

import pytest

from app import stats
from app.car import LOGIN_FAILS_MAX, CarError, choose_duration, parse_durations
from tests.test_permissions import car  # noqa: F401  (fixture)

FRAME = {"hVoltageState": "1", "dumpEnergy": "80", "odometer": "20000", "pureElectricRange": "80",
         "mileageSurplus": "700", "cruiseRange": "435", "oilSurplus": "75", "electricRange": "8000"}


def push(car, **data):
    msg = type("M", (), {"payload": json.dumps({"content": {"serviceType": "110D", "data": data}}).encode()})()
    car._on_mqtt(None, None, msg)
    return next(e for e in car.db.events(20) if e["name"] == "confirmation")


def test_total_range_is_electric_plus_petrol(car):
    car._on_realtime(FRAME)
    b = car.snapshot()["battery"]
    assert (b["range_ev"], b["range_fuel"], b["range_total"]) == (80, 700, 780)


def test_parked_zero_range_keeps_last_real_one(car):
    car._on_realtime(FRAME)
    car._on_realtime(FRAME | {"hVoltageState": "0", "dumpEnergy": "0", "pureElectricRange": "0"})
    b = car.snapshot()["battery"]
    assert b["range_ev"] == 80 and b["range_total"] == 780
    assert car.db.last_sample()["range_ev"] is None


def test_plugged_in_but_hv_off_zero_range_is_still_a_placeholder(car):
    car._on_realtime(FRAME)
    car._on_realtime(FRAME | {"hVoltageState": "0", "chargeGunState": "1", "pureElectricRange": "0"})
    assert car.snapshot()["battery"]["range_ev"] == 80


def test_real_zero_range_while_driving_is_shown(car):
    car._on_realtime(FRAME | {"dumpEnergy": "12", "pureElectricRange": "0"})
    assert car.snapshot()["battery"]["range_ev"] == 0


def test_fuel_is_a_percentage_except_on_omoda_9(car):
    car._on_realtime(FRAME)
    b = car.snapshot()["battery"]
    assert b["fuel_pct"] == 75 and b["fuel_l"] == 45
    car.vehicle["model"] = "Omoda 9"
    b = car.snapshot()["battery"]
    assert b["fuel_pct"] is None and b["fuel_l"] == 75


def test_one_failed_login_does_not_stop_polling(car, monkeypatch):
    monkeypatch.setattr(car, "has_token", lambda: True)
    monkeypatch.setattr(car.m.W, "_bff_login", lambda *a, **k: (None, None))
    for _ in range(LOGIN_FAILS_MAX - 1):
        assert not car.session_check()
        assert car.status["session"] == "error" and not car._poke.is_set()
    car.session_check()
    assert car.status["session"] == "expired"
    monkeypatch.setattr(car.m.W, "_bff_login", lambda *a, **k: ("ut", "1"))
    assert car.session_check() and car.status["session"] == "ok" and car._login_fails == 0


@pytest.mark.parametrize("state", ["error", "expired"])
def test_poller_recovers_by_itself(car, monkeypatch, state):
    car.status["session"] = state
    monkeypatch.setattr(car, "has_token", lambda: True)
    monkeypatch.setattr(car.m.W, "_bff_login", lambda *a, **k: ("ut", "1"))
    seen = []
    monkeypatch.setattr(car, "_after_sign_in", lambda: seen.append("signed in"))
    monkeypatch.setattr(car, "read_now", lambda: (seen.append("read"), car._stop.set()))
    monkeypatch.setattr(car, "read_theft_alarm", lambda: None)
    monkeypatch.setattr(car, "read_permissions", lambda: None)
    monkeypatch.setattr(car._poke, "wait", lambda t: seen.append(t))
    car._poll_loop()
    assert seen[:3] == ["signed in", 1, "read"]


def test_cool_all_rerouted_is_brought_into_climate_range(car):
    seen = {}
    car.vehicle.update(climate_min="16", climate_max="30", climate_durations=[5, 10])
    car.m.CMD.send = lambda key, emit=None, params=None: seen.update(params) or "ok"
    car.command("climate_cool_on")
    assert seen["temperature"] == "16.0" and seen["times"] == "10" and seen["mSeatAiry"] == "3"


def test_climate_durations_are_a_set():
    assert parse_durations("5,10,15") == [5, 10, 15] and parse_durations(10) == [10]
    assert parse_durations(None) == [] and parse_durations("x") == [] and parse_durations("0,5,900") == [5]
    assert choose_duration(15, [5, 10]) == 10 and choose_duration(15, [20, 30]) == 20
    assert choose_duration(15, []) == 15


def test_climate_duration_checked_against_the_car(car):
    sent = []
    car.m.CMD.send = lambda key, emit=None, params=None: sent.append(params) or "ok"
    car.vehicle["climate_durations"] = [5, 10]
    with pytest.raises(CarError, match="5, 10 min"):
        car.command("clima_on", {"temperature": 21, "minutes": 30})
    assert not sent
    car.command("clima_on")     # the full refresh sends no duration
    assert sent[0]["times"] == "10"


def test_climate_code_after_a_start_is_not_confirmed(car):
    car.m.CMD.send = lambda key, emit=None, params=None: "accepted"
    reason = [{"code": "11", "modelId": "0"}]
    car.command("clima_on", {"temperature": 21, "minutes": 15})
    ev = push(car, result="1", reason=reason)
    assert ev["ok"] is None and "may not have started: the car isn't locked (code 0:11)" in ev["detail"]
    car.command("clima_off")
    ev = push(car, result="1", reason=[{"code": "95", "modelId": "0"}])
    assert ev["ok"] == 1 and ev["detail"] == "Car confirmed the command"


def test_other_module_codes_are_failures(car):
    ev = push(car, result="1", reason=[{"code": "9", "modelId": "0"}, {"code": "1", "modelId": "4"}])
    assert ev["ok"] == 0 and "codes 0:9, 4:1" in ev["detail"]


def test_old_database_gets_electric_odometer_from_raw(tmp_path):
    from app.db import DB
    p = tmp_path / "old.db"
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE samples (id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, frame_ts INTEGER, hv INTEGER NOT NULL, "
              "soc REAL, odometer REAL, range_ev REAL, range_fuel REAL, fuel_l REAL, voltage REAL, current REAL, "
              "charge_power REAL, charge_state TEXT, plugged INTEGER, speed REAL, avg_kwh_100 REAL, lat REAL, lon REAL, raw TEXT)")
    for i, raw in enumerate(['{"electricRange":"8000"}', '{"electricRange":"0"}', "{}", "broken", None]):
        c.execute("INSERT INTO samples (ts, hv, raw) VALUES (?, 1, ?)", (i, raw))
    c.commit()
    c.close()
    assert [r["ev_odometer"] for r in DB(p).samples(0, 10)] == [8000, None, None, None, None]
    assert len(DB(p).samples(0, 10)) == 5   # opening again changes nothing


def test_trip_split_and_fuel_litres():
    a = {"ts": 0, "hv": 1, "soc": 80, "odometer": 1000, "ev_odometer": 400, "fuel_l": 90}
    b = {"ts": 600, "hv": 1, "soc": 70, "odometer": 1030, "ev_odometer": 420, "fuel_l": 85}
    t = stats.trips([a, b], 18.3, 0.6)[0]
    assert t["km_ev"] == 20 and t["km_fuel"] == 10 and t["fuel_l"] == 3
    assert stats.summary([a, b], 18.3)["km_ev"] == 20
    # a remaining range (falls while driving) or an impossible jump is not a split
    assert stats.ev_split(a, b | {"ev_odometer": 380}) == (None, None)
    assert stats.ev_split(a, b | {"ev_odometer": 500}) == (None, None)
    assert stats.ev_split(a, {**b, "ev_odometer": None}) == (None, None)
