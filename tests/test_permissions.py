"""Command adaptation against a Jaecoo-7-like permission profile (omoda9-ha issue #1):
seat category 214 and children 2141-2148 denied, cool-all macro 210/2103 denied,
custom charge cycle 2131 denied, airControl 204 and its seat children allowed."""
import tempfile

import pytest

from app import permissions as P

J7 = {204: 1, 2041: 1, 2047: 1, 2048: 1, 2049: 1, 20410: 1, 20411: 0, 20412: 1, 20414: 0, 20415: 0,
      214: 0, **{i: 0 for i in range(2141, 2149)},
      210: 0, 2103: 0, 2104: 1, 2105: 1, 2106: 0, 2107: 0,
      206: 0, 213: 1, 2131: 0, 2132: 1, 203: 1}
BASE = {"airType": "1", "temperature": "26.0", "times": "15"}


def test_seat_heat_rerouted_through_climate():
    ep, body, skipped, note = P.adapt("seatControl", {"mSeatHeating": "3", "times": "15"}, J7, BASE)
    assert ep == "airControl"
    assert body == {"airType": "1", "temperature": "26.0", "times": "15",
                    "airControlType": "1", "mSeatHeating": "3"}
    assert not skipped and "climate also turned on" in note


def test_seat_off_turns_climate_off():
    ep, body, _, note = P.adapt("seatControl", {"mSeatHeating": "0"}, J7, BASE)
    assert ep == "airControl" and body["airControlType"] == "0" and "off" in note


def test_cool_all_recomposed_and_pruned():
    body = {"airControlType": "1", "airType": "1", "temperature": "15.0", "duration": "15",
            "mSeatAiry": "3", "pSeatAiry": "3", "blSeatAiry": "3", "brSeatAiry": "3"}
    ep, out, skipped, note = P.adapt("coolingControl", body, J7, BASE)
    assert ep == "airControl" and note
    assert out["times"] == "15" and "duration" not in out
    assert out["mSeatAiry"] == "3" and out["pSeatAiry"] == "3"
    assert set(skipped) == {"blSeatAiry", "brSeatAiry"}  # 20414/20415 denied under airControl
    assert P.verdict(ep, J7) is None


def test_rear_defrost_field_pruned_from_climate():
    body = {"airControlType": "1", "airType": "1", "temperature": "21.0", "times": "15", "backDefrosting": "1"}
    _, out, skipped, _ = P.adapt("airControl", body, J7, BASE)
    assert "backDefrosting" not in out and skipped == ["backDefrosting"]


def test_windows_category_closed_gives_verdict():
    ep, body, skipped, note = P.adapt("windowControl", {"controlType": "1"}, J7, BASE)
    assert ep == "windowControl" and body == {"controlType": "1"} and note is None
    assert "windows" in P.verdict(ep, J7)


def test_custom_charge_days_denied_every_day_allowed():
    plan = lambda days: {"mainSwitch": 1, "chargeAppointPlans": [{"cycleData": days}]}
    assert P.cycle_denied("chargeAppointControl", plan([1, 3, 5]), J7)
    assert not P.cycle_denied("chargeAppointControl", plan([1, 2, 3, 4, 5, 6, 7]), J7)


def test_unknown_permissions_change_nothing():
    body = {"mSeatHeating": "3", "times": "15"}
    assert P.adapt("seatControl", body, {}, BASE) == ("seatControl", body, [], None)
    assert P.verdict("windowControl", {}) is None
    assert not P.cycle_denied("chargeAppointControl", {"chargeAppointPlans": [{"cycleData": [1]}]}, {})


def test_normalize():
    raw = {"data": {"permissionList": [{"id": "214", "state": "0"}, {"id": 204, "state": 1}, {"x": 1}]}}
    assert P.normalize(raw) == {214: 0, 204: 1}
    assert P.normalize({"code": "500"}) == {}


@pytest.fixture()
def car(monkeypatch):
    d = tempfile.mkdtemp()
    for k, v in {"JAECOO_DATA_DIR": d, "WEB_PASSWORD": "testpass123", "POLL_ENABLED": "0",
                 "MQTT_ENABLED": "0", "JAECOO_PIN": "0000"}.items():
        monkeypatch.setenv(k, v)
    from app import settings
    from app.car import CarService
    from app.db import DB
    s = settings.load()
    svc = CarService(s, DB(s.db_path))
    svc.vin = "TESTVIN"
    svc.vehicle["permissions"] = {str(k): v for k, v in J7.items()}
    svc.vehicle["climate_last"] = {"temperature": 26.0, "minutes": 15, "ts": 1}
    monkeypatch.setattr("app.car.COMMAND_SETTLE_S", 0)
    monkeypatch.setattr(svc, "_bind", lambda: None)
    monkeypatch.setattr("threading.Timer", lambda *a, **k: type("T", (), {"start": lambda self: None})())
    return svc


def test_command_sends_adapted_body(car):
    seen = {}

    def fake_send(key, emit=None, params=None):
        seen["key"], seen["spec"], seen["params"] = key, dict(car.m.CMD.CMD_MAP[key]), params
        return "accepted"

    car.m.CMD.send = fake_send
    out = car.command("sedile_guida_caldo")
    assert seen["key"] == "_adapted" and seen["spec"]["endpoint"] == "airControl"
    assert seen["params"]["mSeatHeating"] == "3" and seen["params"]["temperature"] == "26.0"
    assert "_adapted" not in car.m.CMD.CMD_MAP
    assert "climate also turned on" in out


def test_command_unadapted_when_allowed(car):
    seen = {}
    car.m.CMD.send = lambda key, emit=None, params=None: seen.update(key=key, params=params) or "ok"
    car.command("clima_on", {"temperature": 26, "minutes": 10})
    assert seen == {"key": "clima_on", "params": {"temperature": "26.0", "times": "10"}}
    assert car.vehicle["climate_last"]["temperature"] == 26.0


def test_custom_schedule_rejected_before_sending(car):
    from app.car import CarError
    car.m.CMD.send = lambda *a, **k: pytest.fail("must not send")
    with pytest.raises(CarError, match="every day"):
        car.command("ricarica_prog_on", {"start": "00:30", "minutes": 360, "days": [1, 3, 5]})


def test_unavailable_marks_only_what_cannot_be_adapted(car):
    car.vehicle["permissions"].update({"215": 0, "2151": 0, "20416": 0, "2045": 1})
    na = car.unavailable()
    assert "defrost_parabrezza" in na          # heated glass: dedicated and climate route both off
    assert "finestrini_apri" in na             # windows category off
    assert "sedile_guida_caldo" not in na      # rerouted through the climate
    assert "demist_on" not in na and "clima_on" not in na and "blocca" not in na


def test_demist_unavailable_when_its_field_is_denied(car):
    from app.car import CarError
    car.vehicle["permissions"]["2045"] = 0
    assert "demist_on" in car.unavailable() and "demist_off" in car.unavailable()
    car.m.CMD.send = lambda *a, **k: pytest.fail("must not send a bare climate-on")
    with pytest.raises(CarError, match="isn't allowed"):
        car.command("demist_on")


def test_demist_sends_climate_air_at_last_temperature(car):
    seen = {}
    car.m.CMD.send = lambda key, emit=None, params=None: seen.update(key=key, params=params) or "ok"
    car.command("demist_on")
    assert seen["key"] == "demist_on" and seen["params"] == {"temperature": "26.0"}


def test_no_permission_list_hides_nothing(car):
    car.vehicle["permissions"] = {}
    assert car.unavailable() == {}


def test_busy_is_retried(car, monkeypatch):
    CMD = car.m.CMD
    calls = []
    monkeypatch.setattr("app.car.BUSY_WAIT_S", 0)

    def fake_send(key, emit=None, params=None):
        calls.append(key)
        if len(calls) < 3:
            raise CMD.CommandError("busy", code="A00082")
        return "accepted"

    monkeypatch.setattr(CMD, "send", fake_send)
    out = car.command("clima_off")
    assert len(calls) == 3 and "after 2 busy retries" in out


def test_busy_gives_up_and_other_errors_not_retried(car, monkeypatch):
    from app.car import CarError
    CMD = car.m.CMD
    calls = []
    monkeypatch.setattr("app.car.BUSY_WAIT_S", 0)

    def busy(key, emit=None, params=None):
        calls.append(key)
        raise CMD.CommandError("busy", code="A00082")

    monkeypatch.setattr(CMD, "send", busy)
    with pytest.raises(CarError):
        car.command("clima_off")
    from app.car import BUSY_RETRIES
    assert len(calls) == BUSY_RETRIES + 1
    calls.clear()

    def denied(key, emit=None, params=None):
        calls.append(key)
        raise CMD.CommandError("nope", code="A00084")

    monkeypatch.setattr(CMD, "send", denied)
    with pytest.raises(CarError):
        car.command("clima_off")
    assert len(calls) == 1


def test_sunroof_tilt_in_catalog(car):
    keys = [c["key"] for c in car.command_catalog()]
    assert "tetto_ventila" in keys and "locate_car" in keys
    assert car.m.CMD.CMD_MAP["tetto_ventila"]["body"] == {"controlType": "2", "skylightType": "1"}


def test_parse_inbox_shapes():
    from app.car import parse_inbox
    j = {"code": "000000", "data": {"total": 2, "records": [
        {"messageTitle": "Tyre pressure low", "messageContent": "Front left 180 kPa",
         "sendTime": 1731500000000, "messageTypeCode": "vehicleMessage", "readStatus": 0},
        {"title": "Update", "content": "New software", "createTime": "2026-11-01 08:00:00", "isRead": 1}]}}
    m = parse_inbox(j)
    assert m[0] == {"ts": 1731500000, "title": "Tyre pressure low", "text": "Front left 180 kPa",
                    "type": "vehicleMessage", "read": False}
    assert m[1]["title"] == "Update" and m[1]["read"] is True and m[1]["ts"] > 1.7e9
    assert parse_inbox({"code": "A00000", "data": None}) == []
    assert parse_inbox({"data": [{"title": "x"}]})[0]["title"] == "x"


def test_inbox_needs_session(car):
    car.status["session"] = "none"
    r = car.inbox()
    assert r["ok"] is False and r["messages"] == []


def test_wake_event_labels_service(car):
    import json as _j
    msg = type("M", (), {"payload": _j.dumps({"content": {"serviceType": "5A02", "data": {"doorLock": "0"}}}).encode()})()
    car._on_mqtt(None, None, msg)
    ev = [e for e in car.db.events(10) if e["name"] == "woke up"]
    assert ev and "state change (5A02)" in ev[0]["detail"]
