from garmin_athlete_mcp.demo import make_fit

from garmin_athlete_mcp import fitanalysis as fa


def test_decodes_records_laps_and_session():
    f = fa.load_fit(make_fit())
    assert len(f.records) == 3601
    assert len(f.laps) >= 12
    assert f.sport == "running"
    assert f.errors == []


def test_overview_paces_in_all_units():
    o = fa.overview(fa.load_fit(make_fit(fast_segment=None)))
    assert o["elapsed"] == "1:00:00"
    assert o["speed_mph"] == 7.46  # 3.333 m/s
    assert o["pace_per_km"] == "5:00"
    assert o["pace_per_mile"] == "8:03"


def test_even_mile_splits():
    splits = fa.distance_splits(fa.load_fit(make_fit(fast_segment=None)), "mile")
    full = [s for s in splits if not s["partial"]]
    assert len(full) == 7  # 12 km = 7.46 miles
    assert all(s["pace_per_mile"] == "8:03" for s in full)
    assert splits[-1]["partial"] is True


def test_time_in_zones_sums_to_moving_time():
    z = fa.time_in_zones(fa.load_fit(make_fit()), [112, 131, 146, 160, 174])
    secs = {row["zone"]: row["seconds"] for row in z["zones"]}
    assert sum(secs.values()) == 3600
    assert secs["Z2"] > 0 and secs["Z3"] > 0 and secs["Z4"] == 0  # HR 140 -> 150


def test_decoupling_on_steady_run():
    d = fa.decoupling(fa.load_fit(make_fit(fast_segment=None, hr_start=140, hr_end=150)))
    pct = d["speed_hr"]["decoupling_percent"]
    assert 2.0 <= pct <= 3.5  # same pace, HR ~144 -> ~148
    assert d["speed_hr"]["read"] == "good aerobic durability"


def test_decoupling_flags_big_drift():
    d = fa.decoupling(fa.load_fit(make_fit(fast_segment=None, hr_start=135, hr_end=165)))
    assert d["speed_hr"]["decoupling_percent"] > 5


def test_decoupling_needs_enough_data():
    assert fa.decoupling(fa.load_fit(make_fit(minutes=15)))["available"] is False


def test_best_efforts_find_the_fast_segment():
    best = {e["distance"]: e for e in fa.best_efforts(fa.load_fit(make_fit()))["distance_efforts"]}
    assert best["1k"]["seconds"] == 250  # 1000 m at 4.0 m/s
    assert best["400m"]["seconds"] == 100
    assert "half marathon" not in best  # run is only ~12 km


def test_best_power():
    p = {e["window"]: e["avg_power_w"] for e in fa.best_efforts(fa.load_fit(make_fit(power=True)))["power_efforts"]}
    assert p["1 min"] == 310
    assert p["20 min"] < p["5 min"] < p["1 min"]


def test_zone_fallback_from_max_hr():
    assert fa.zones_from_max_hr(200) == [100, 120, 140, 160, 180]
