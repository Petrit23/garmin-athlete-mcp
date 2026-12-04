import math
from datetime import date, timedelta

from garmin_athlete_mcp import metrics as m


def test_trimp_matches_banister_formula():
    # 60 min, HRr = (150-50)/(190-50) = 0.714
    hrr = 100 / 140
    expected = 60 * hrr * 0.64 * math.exp(1.92 * hrr)
    assert m.trimp(3600, 150, 50, 190) == round(expected, 1)
    assert m.trimp(3600, 150, 50, 190, sex="female") == round(60 * hrr * 0.86 * math.exp(1.67 * hrr), 1)


def test_trimp_handles_missing_hr():
    assert m.trimp(3600, None, 50, 190) is None
    assert m.trimp(3600, 150, 50, 40) is None


def test_load_series_converges_to_constant_load():
    start = date(2026, 1, 1)
    loads = {start + timedelta(days=i): 100.0 for i in range(-200, 30)}
    s = m.load_series(loads, start, start + timedelta(days=29))
    assert abs(s[-1].ctl - 100) < 2
    assert abs(s[-1].atl - 100) < 0.5
    assert abs(s[-1].tsb) < 2


def test_rest_week_makes_form_positive():
    start = date(2026, 1, 1)
    loads = {start + timedelta(days=i): 100.0 for i in range(-120, 0)}  # then 2 weeks off
    s = m.load_series(loads, start, start + timedelta(days=13))
    assert s[-1].tsb > 20
    assert s[-1].atl < s[-1].ctl


def test_acwr_spike():
    on = date(2026, 3, 1)
    loads = {on - timedelta(days=i): 50.0 for i in range(7, 28)}
    loads |= {on - timedelta(days=i): 150.0 for i in range(7)}
    ratio = m.acwr(loads, on)
    assert ratio > 1.5
    assert any("injury" in n for n in m.interpret_load(-10, 60, ratio))


def test_monotony_identical_days_is_undefined():
    on = date(2026, 3, 1)
    assert m.monotony_strain({on - timedelta(days=i): 50.0 for i in range(7)}, on)["monotony"] is None


def _readiness(hrv, rhr, sleep=82):
    hist_hrv = [60 + (i % 5 - 2) * 2 for i in range(30)]
    hist_rhr = [45 + (i % 3 - 1) for i in range(30)]
    return m.readiness(hrv_last_night=hrv, hrv_history=hist_hrv, hrv_status="BALANCED", resting_hr=rhr,
                       resting_hr_history=hist_rhr, sleep_score=sleep, sleep_hours=7.5, body_battery_high=85,
                       tsb=-5, ctl=60, acwr_value=1.0)


def test_readiness_normal_day():
    r = _readiness(60, 45)
    assert 70 <= r["score"] <= 85
    assert r["missing_signals"] == []


def test_readiness_drops_with_low_hrv_and_high_rhr():
    good, bad = _readiness(60, 45), _readiness(45, 51, sleep=55)
    assert bad["score"] < good["score"] - 25
    assert bad["verdict"].startswith(("recovery", "favour"))


def test_readiness_reports_missing_history():
    r = m.readiness(hrv_last_night=60, hrv_history=[60, 61], hrv_status=None, resting_hr=None, resting_hr_history=[],
                    sleep_score=None, sleep_hours=None, body_battery_high=None, tsb=None, ctl=None, acwr_value=None)
    assert len(r["missing_signals"]) == 3


def test_extract_number_paths():
    obj = {"sleepScores": {"overall": {"value": 81}}, "x": {"y": "str"}}
    assert m.extract_number(obj, "nope", "sleepScores.overall.value") == 81
    assert m.extract_number(obj, "x.y") is None
