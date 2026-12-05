from datetime import timedelta

from garmin_athlete_mcp.demo import TODAY, FakeClient

from garmin_athlete_mcp.service import trim

PLAN = """
[athlete]
sex = "male"
pace_units = "mph"

[[races]]
name = "Barcelona Marathon"
date = 2027-03-14
distance = "marathon"
priority = "A"

[[races]]
name = "Old race"
date = 2026-01-01

[[sessions]]
date = 2026-12-04
type = "tempo"
description = "3 x 2 miles at 8.5 mph"

[[sessions]]
date = 2026-11-30
type = "easy"
description = "Monday easy 5 miles"

[[sessions]]
date = 2026-12-06
type = "long"
description = "18 miles at 7.5 mph"
"""


def test_day_overview(make_service):
    svc, _ = make_service()
    d = svc.day(TODAY)
    assert d["sleep"]["score"] == 82
    assert d["sleep"]["hours"] == 7.5
    assert d["hrv"]["status"] == "BALANCED"
    assert d["wellness"]["resting_hr"] == 45
    assert d["activities"][0]["type"] == "running"
    assert d["activities"][0]["speed_mph"] is not None


def test_heart_rate_profile_uses_garmin_running_zones(make_service):
    svc, _ = make_service()
    p = svc.heart_rate_profile()
    assert p["zone_floors"] == [112, 131, 146, 160, 174]
    assert p["max_hr"] == 190
    assert 43 <= p["resting_hr"] <= 47


def test_plan_overrides(make_service):
    svc, _ = make_service(plan_text='[athlete]\nmax_hr = 200\nzone_floors = [100, 120, 140, 160, 180]\n')
    p = svc.heart_rate_profile()
    assert p["max_hr"] == 200 and p["zone_floors"] == [100, 120, 140, 160, 180]
    assert p["zone_source"] == "plan zone_floors"


def test_plan_max_hr_keeps_garmin_zones(make_service):
    svc, _ = make_service(plan_text='[athlete]\nmax_hr = 193\n')
    p = svc.heart_rate_profile()
    assert p["max_hr"] == 193 and p["zone_floors"] == [112, 131, 146, 160, 174]


def test_training_load(make_service):
    svc, _ = make_service()
    tl = svc.training_load(TODAY - timedelta(days=27), TODAY)
    cur = tl["current"]
    assert cur["fitness_ctl"] > 0 and cur["fatigue_atl"] > 0
    assert 0.8 <= cur["acwr"] <= 1.3  # same routine every week
    assert len(tl["series"]) == 28
    assert tl["weekly_volume"][-1]["distance_km_by_type"]["running"] > 0


def test_long_ranges_return_weekly_points(make_service):
    svc, _ = make_service()
    tl = svc.training_load(TODAY - timedelta(days=83), TODAY)
    assert len(tl["series"]) <= 14
    # Weekly points sum the week, so a Sunday rest day can't masquerade as a zero-load week.
    assert all("week_load" in p and "load" not in p for p in tl["series"])
    assert all(p["week_load"] > 0 for p in tl["series"][1:-1])  # same routine every week
    assert tl["series_granularity"].startswith("weekly")


def test_short_ranges_keep_daily_load(make_service):
    svc, _ = make_service()
    tl = svc.training_load(TODAY - timedelta(days=13), TODAY)
    assert all("load" in p for p in tl["series"]) and tl["series_granularity"].startswith("daily")


def test_readiness_normal_vs_bad_night(make_service):
    good, _ = make_service(FakeClient(last_night_hrv=60, last_rhr=45))
    bad, _ = make_service(FakeClient(last_night_hrv=42, last_rhr=53))
    g, b = good.readiness(TODAY), bad.readiness(TODAY)
    assert g["score"] > b["score"] + 20
    assert b["verdict"].startswith(("recovery", "favour"))
    assert any("HRV 42" in r for r in b["reasons"])


def test_trend(make_service):
    svc, _ = make_service()
    t = svc.trend("resting_hr", TODAY - timedelta(days=29), TODAY)
    assert t["summary"]["count"] == 30
    assert "change_7d_avg" in t["summary"]
    assert svc.trend("sleep_hours", TODAY - timedelta(days=6), TODAY)["points"][0]["value"] == 7.5
    assert svc.trend("vo2max", TODAY - timedelta(days=6), TODAY)["summary"]["count"] == 7


def test_trend_rejects_unknown_metric(make_service):
    svc, _ = make_service()
    try:
        svc.trend("mood", TODAY, TODAY)
    except ValueError as exc:
        assert "unknown metric" in str(exc)
    else:
        raise AssertionError


def test_analyze_activity_caches_fit(make_service):
    svc, fake = make_service()
    a = svc.analyze_activity(1050)
    assert a["overview"]["sport"] == "running"
    assert a["time_in_zones"]["source"].startswith("Garmin running zones")
    assert a["best_efforts"]["distance_efforts"]
    assert (svc.fit_dir / "1050.fit").exists()
    sub = svc.analyze_activity(1050, sections=["laps"])
    assert set(sub) == {"activity_id", "laps"}


def test_best_efforts_history(make_service):
    svc, _ = make_service()
    h = svc.best_efforts_history(TODAY - timedelta(days=13), TODAY, max_activities=3)
    assert h["activities_analysed"] == 3
    assert {b["distance"] for b in h["bests"]} >= {"1k", "5k", "10k"}


def test_training_context_with_plan(make_service):
    svc, _ = make_service(plan_text=PLAN)
    ctx = svc.training_context(TODAY)
    assert [r["name"] for r in ctx["upcoming_races"]] == ["Barcelona Marathon"]
    assert ctx["upcoming_races"][0]["days_out"] == 100
    assert ctx["today"][0]["type"] == "tempo"
    assert ctx["next_7_days"][0]["type"] == "long"
    monday = next(s for s in ctx["last_7_days_planned_vs_done"] if s["date"] == "2026-11-30")
    assert monday["completed"] is False  # Mondays are rest days in the fake data
    assert ctx["athlete"]["pace_units"] == "mph"


def test_training_context_without_plan(make_service):
    svc, _ = make_service()
    ctx = svc.training_context(TODAY)
    assert ctx["plan_file"].startswith("none")
    assert ctx["upcoming_races"] == []
    assert ctx["readiness"]["score"] > 0


def test_trim_drops_sample_arrays():
    data = {"restingHeartRate": 45, "heartRateValues": [[i, 60] for i in range(500)], "small": [1, 2, 3]}
    t = trim(data)
    assert t["restingHeartRate"] == 45 and t["small"] == [1, 2, 3]
    assert "500 samples omitted" in t["heartRateValues"]
    assert trim(data, include_samples=True) is data
