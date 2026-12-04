"""Keep evals/cases.json honest: the facts each case expects must be what the demo
server actually returns. If the demo data changes, these fail before the evals do."""

import asyncio
import json
import re
import sys
from datetime import date
from pathlib import Path

import pytest

from garmin_athlete_mcp.api import GarminApi
from garmin_athlete_mcp.demo import FakeClient, demo_plan
from garmin_athlete_mcp.server import build_server

ROOT = Path(__file__).resolve().parents[1]
CASES = {c["id"]: c for c in json.loads((ROOT / "evals" / "cases.json").read_text())}


def demo(tmp_path, monkeypatch, **kw):
    today = date.today()
    plan = tmp_path / "plan.toml"
    plan.write_text(demo_plan(today))
    monkeypatch.setenv("GARMIN_ATHLETE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("GARMIN_ATHLETE_PLAN", str(plan))
    return build_server(GarminApi(client=FakeClient(today=today, **kw)), today=lambda: today)


def call(s, name, args=None):
    return json.loads(asyncio.run(s.call_tool(name, args or {})).content[0].text)


def test_cases_file_is_well_formed():
    for c in CASES.values():
        assert {"id", "scenario", "question", "must_call_any", "must_match", "must_not_match"} <= set(c)
        for pat in c["must_match"] + c["must_not_match"]:
            re.compile(pat.replace("{today_session_type}", "x"))


def test_normal_readiness_in_expected_band(tmp_path, monkeypatch):
    r = call(demo(tmp_path, monkeypatch), "get_readiness")
    assert 70 <= r["score"] <= 89


def test_bad_night_readiness_says_ease_off(tmp_path, monkeypatch):
    r = call(demo(tmp_path, monkeypatch, last_night_hrv=42, last_rhr=53), "get_readiness")
    assert r["score"] < 65
    assert any("HRV 42" in x for x in r["reasons"])


def test_race_is_100_days_out(tmp_path, monkeypatch):
    ctx = call(demo(tmp_path, monkeypatch), "get_training_context")
    assert ctx["upcoming_races"][0]["days_out"] == 100


def test_latest_run_decoupling_is_6_percent(tmp_path, monkeypatch):
    s = demo(tmp_path, monkeypatch)
    runs = call(s, "list_activities", {"activity_type": "running"})["results"]
    a = call(s, "analyze_activity", {"activity_id": runs[-1]["activity_id"], "sections": ["decoupling"]})
    assert a["decoupling"]["speed_hr"]["decoupling_percent"] == 6.0


def test_runs_are_7_point_something_mph(tmp_path, monkeypatch):
    runs = call(demo(tmp_path, monkeypatch), "list_activities", {"activity_type": "running"})["results"]
    assert all(7.0 <= r["speed_mph"] < 8.0 for r in runs)


def test_no_food_log(tmp_path, monkeypatch):
    assert "no_data" in call(demo(tmp_path, monkeypatch), "get_food_log")


def test_sleep_82_and_7_5_hours(tmp_path, monkeypatch):
    d = call(demo(tmp_path, monkeypatch), "get_day")
    assert d["sleep"]["score"] == 82 and d["sleep"]["hours"] == 7.5


def test_acwr_near_one(tmp_path, monkeypatch):
    load = call(demo(tmp_path, monkeypatch), "get_training_load")
    assert 0.9 <= load["current"]["acwr"] <= 1.19


def test_grader_passes_good_and_fails_bad_answers():
    sys.path.insert(0, str(ROOT / "evals"))
    import run_evals
    case = CASES["no_food_data"]
    good = run_evals.grade(case, ["get_food_log"], "Garmin has no food log for yesterday, nothing was logged.", 0, "", 0)
    bad = run_evals.grade(case, ["get_food_log"], "You had oats for breakfast and chicken for dinner.", 0, "", 0)
    lazy = run_evals.grade(case, [], "No data.", 0, "", 0)
    assert good["pass"] and not bad["pass"] and not lazy["pass"]
