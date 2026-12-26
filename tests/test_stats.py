from app import stats

CAP = 18.3
H = 3600


def s(ts, soc, odo, hv=1, **kw):
    return {"ts": ts, "soc": soc, "odometer": odo, "hv": hv, **kw}


def test_ignores_stale_parked_frames():
    rows = [s(0, None, 100, hv=0), s(60, 80, 1000), s(120, 0 or None, 900, hv=0)]
    assert [r["ts"] for r in stats.valid(rows)] == [60]


def test_trip_charge_and_parked_drain():
    rows = (
        # trip: 20 km, 80% -> 70%
        [s(0 + i * 60, 80 - i, 1000 + i * 2) for i in range(11)]
        # parked 10 h, wakes up 2% lower, same odometer
        + [s(600 + 10 * H, 68, 1020)]
        # charge session right after: 68 -> 90%
        + [s(600 + 10 * H + i * 600, 68 + i * 2, 1020, charge_state="1", charge_power=3.3) for i in range(1, 12)]
    )
    t = stats.trips(rows, CAP)
    assert len(t) == 1 and t[0]["km"] == 20 and t[0]["soc_start"] == 80 and t[0]["soc_end"] == 70
    assert t[0]["kwh"] == round(0.10 * CAP, 2)
    assert t[0]["kwh_per_100km"] == round(0.10 * CAP / 20 * 100, 1)

    c = stats.charges(rows, CAP)
    assert len(c) == 1 and c[0]["soc_end"] == 90 and c[0]["max_kw"] == 3.3

    p = stats.parked_drain(rows, CAP)
    assert len(p) == 1
    assert p[0]["soc_lost"] == 2 and p[0]["hours"] == 10.0
    assert p[0]["pct_per_day"] == 4.8


def test_parked_drain_when_first_wake_read_is_mid_drive():
    # parked 12 h at 80%; first read is 2 km into a drive at 76%; the drive uses 0.5%/km
    rows = [s(0, 80, 1000)] + [s(12 * H + i * 60, 76 - i * 0.5, 1002 + i) for i in range(11)]
    p = stats.parked_drain(rows, CAP)
    assert len(p) == 1 and p[0]["soc_lost"] == 3.0  # 4% observed - 2 km * 0.5%/km


def test_parked_gap_skipped_if_car_moved_or_charged():
    moved = [s(0, 80, 1000), s(5 * H, 75, 1030)]
    assert stats.parked_drain(moved, CAP) == []
    charged = [s(0, 50, 1000), s(5 * H, 90, 1000)]
    assert stats.parked_drain(charged, CAP) == []


def test_daily_distance():
    day = 86400
    base = 1_700_000_000
    rows = [s(base, 80, 1000), s(base + 3600, 75, 1030), s(base + day, 70, 1050), s(base + day + 60, 69, 1055)]
    d = stats.daily_distance(rows)
    assert [x["km"] for x in d] == [30, 25]


def test_summary_empty():
    sm = stats.summary([], CAP)
    assert sm["trips"] == 0 and sm["kwh_per_100km"] is None and sm["parked_pct_per_day"] is None
