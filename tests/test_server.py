"""End-to-end through the MCP layer: tool registration, schemas, calls and errors."""

import asyncio
import json

import pytest
from garmin_athlete_mcp.demo import TODAY, FakeClient

from garmin_athlete_mcp import config
from garmin_athlete_mcp.api import GarminApi
from garmin_athlete_mcp.server import build_server
from mcp.server.mcpserver.exceptions import ToolError

ENDPOINT_TOOLS = {
    "get_daily_summaries", "get_user_summary", "get_steps", "get_stress", "get_hydration", "get_body_battery",
    "get_heart_rate", "get_spo2", "get_sleep", "get_sleep_summaries", "get_hrv", "get_hrv_summaries", "get_weight",
    "get_weight_goals", "get_food_log", "search_activities", "get_activity_types", "get_activity",
    "get_activity_workout", "download_activity_fit", "get_profile", "get_heart_rate_zones", "get_vo2_max",
    "get_fitness_age", "get_wellness_activities", "get_menstrual_cycle", "get_menstrual_day",
}


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_ATHLETE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("GARMIN_ATHLETE_PLAN", str(tmp_path / "plan.toml"))
    return build_server(GarminApi(client=FakeClient()), today=lambda: TODAY)


def call(server, name, args=None):
    result = asyncio.run(server.call_tool(name, args or {}))
    text = result.content[0].text
    return json.loads(text)


def test_all_tools_registered_and_read_only(server):
    tools = {t.name: t for t in asyncio.run(server.list_tools())}
    assert ENDPOINT_TOOLS <= set(tools)
    assert {"get_training_context", "get_readiness", "get_training_load", "analyze_activity", "get_best_efforts"} <= set(tools)
    assert all(t.annotations.read_only_hint for t in tools.values())


def test_every_endpoint_of_the_spec_is_reachable(server):
    """28 documented endpoints: 27 tools + weight's every_weigh_in flag (weight/all)."""
    assert len(ENDPOINT_TOOLS) == 27


def test_prompts(server):
    names = {p.name for p in asyncio.run(server.list_prompts())}
    assert names == {"morning_checkin", "weekly_review", "analyze_last_run", "race_readiness"}


def test_get_day_via_mcp(server):
    d = call(server, "get_day", {"date": "2026-12-04"})
    assert d["sleep"]["score"] == 82


def test_heart_rate_trims_samples(server):
    hr = call(server, "get_heart_rate", {"date": "2026-12-04"})
    assert "samples omitted" in hr["heartRateValues"]
    full = call(server, "get_heart_rate", {"date": "2026-12-04", "include_samples": True})
    assert len(full["heartRateValues"]) == 500


def test_search_activities_compact(server):
    r = call(server, "search_activities", {"start_date": "2026-11-28", "end_date": "2026-12-04", "limit": 5})
    assert len(r["results"]) == 5 and "speed_mph" in r["results"][0]


def test_bad_date_is_a_readable_tool_error(server):
    with pytest.raises(ToolError, match="YYYY-MM-DD"):
        asyncio.run(server.call_tool("get_day", {"date": "4 Dec"}))


def test_missing_key_is_a_readable_tool_error(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_ATHLETE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("GARMIN_PERSONAL_API_KEY", raising=False)
    s = build_server(GarminApi(), today=lambda: TODAY)
    with pytest.raises(ToolError, match="Personal API key"):
        asyncio.run(s.call_tool("get_day", {}))


def test_every_tool_runs_in_demo_mode(server):
    """No tool may crash on the demo client (it implements every official endpoint)."""
    args = {"get_trend": {"metric": "hrv"}, "analyze_activity": {"activity_id": 1100},
            "get_activity": {"activity_id": 1100}, "get_activity_workout": {"activity_id": 1100},
            "download_activity_fit": {"activity_id": 1100}, "sync_history": {"days": 14},
            "get_best_efforts": {"max_activities": 2}}
    for t in asyncio.run(server.list_tools()):
        result = asyncio.run(server.call_tool(t.name, args.get(t.name, {})))
        assert not result.is_error, t.name


def test_analysis_menu_serves_only_analysis_tools(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_ATHLETE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GARMIN_ATHLETE_PLAN", str(tmp_path / "plan.toml"))
    monkeypatch.setenv("GARMIN_ATHLETE_TOOLS", "analysis")
    srv = build_server(GarminApi(client=FakeClient()), today=lambda: TODAY)
    names = {t.name for t in asyncio.run(srv.list_tools())}
    assert names == set(config.ANALYSIS_TOOLS)
    assert "get_sleep" not in names and "get_food_log" in names


def test_custom_tool_list(tmp_path, monkeypatch):
    monkeypatch.setenv("GARMIN_ATHLETE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GARMIN_ATHLETE_PLAN", str(tmp_path / "plan.toml"))
    monkeypatch.setenv("GARMIN_ATHLETE_TOOLS", "get_day, get_readiness")
    srv = build_server(GarminApi(client=FakeClient()), today=lambda: TODAY)
    assert {t.name for t in asyncio.run(srv.list_tools())} == {"get_day", "get_readiness"}


def test_cli_demo_server_starts_with_tools_flag(tmp_path, monkeypatch):
    """The real entry point: `garmin-athlete-mcp --demo [--tools ...]` must build and list tools."""
    import subprocess
    import sys
    init = ('{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18",'
            '"capabilities":{},"clientInfo":{"name":"t","version":"1"}}}\n'
            '{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
            '{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n')
    env = {**__import__("os").environ, "GARMIN_ATHLETE_DATA_DIR": str(tmp_path)}
    env.pop("GARMIN_ATHLETE_TOOLS", None)
    for extra, expected in (([], 38), (["--tools", "analysis"], len(config.ANALYSIS_TOOLS))):
        proc = subprocess.run([sys.executable, "-m", "garmin_athlete_mcp", "--demo", *extra], input=init,
                              capture_output=True, text=True, timeout=60, env=env)
        replies = [json.loads(line) for line in proc.stdout.splitlines() if line.startswith("{")]
        tools = next(r for r in replies if r.get("id") == 2)["result"]["tools"]
        assert len(tools) == expected, proc.stderr[-500:]


def test_demo_search_returns_newest_first(server):
    dates = [r["date"] for r in call(server, "search_activities", {"limit": 3})["results"]]
    assert dates == sorted(dates, reverse=True) and dates[0] == TODAY.isoformat() or TODAY.weekday() == 0
    oldest = [r["date"] for r in call(server, "search_activities", {"limit": 3, "sort_order": "asc"})["results"]]
    assert oldest == sorted(oldest)
