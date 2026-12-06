"""MCP server: every Garmin Personal API endpoint, plus training analysis on top."""

from __future__ import annotations

import functools
from datetime import date, timedelta
from typing import Annotated, Any, Callable, Literal

from garmin_personal_api.errors import HttpError
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import Field

from . import config
from .api import GarminApi, GarminAuthError, as_date
from .archive import Archive
from .plan import EXAMPLE as PLAN_EXAMPLE
from .service import Service, compact_activity, trim

INSTRUCTIONS = """\
Garmin data for one athlete, read-only, from Garmin's official Personal API, plus
analysis Garmin's API doesn't provide.

Start with:
- get_training_context: plan, upcoming races, readiness and load in one call.
- get_day: one day's sleep, HRV, resting HR, stress, Body Battery and activities.
- get_readiness / get_training_load / get_trend for recovery, fatigue and trends.
- analyze_activity: laps, splits, time in zones, cardiac drift and best efforts from the FIT file.
The raw endpoint tools (get_sleep, get_hrv_summaries, search_activities, ...) return Garmin's JSON.

Units from Garmin: distance m, duration s, weight g. Analysis tools also give paces as
min/km, min/mile and mph. If the athlete's plan sets pace_units, present paces that way.
Computed scores (readiness, ATL/CTL/TSB, ACWR) are transparent estimates, not Garmin's
algorithms and not medical advice. Say when data is missing rather than guessing.
"""

READ = ToolAnnotations(readOnlyHint=True, openWorldHint=True)

DateArg = Annotated[str | None, Field(description="YYYY-MM-DD; defaults to today")]
StartArg = Annotated[str | None, Field(description="YYYY-MM-DD; defaults to 7 days before end")]
EndArg = Annotated[str | None, Field(description="YYYY-MM-DD; defaults to today")]
Samples = Annotated[bool, Field(description="Include all-day sample arrays (large). Default false.")]


def build_server(api: GarminApi | None = None, today: Callable[[], date] = date.today) -> MCPServer:
    api = api or GarminApi()
    archive = Archive(config.archive_path(), api, today=today)
    svc = Service(api, archive, config.plan_path(), config.fit_dir(), today=today)
    mcp = MCPServer("garmin-athlete", instructions=INSTRUCTIONS, version=_version())

    allowed = config.tool_filter()

    def tool(fn):
        """Register a read-only tool and turn expected failures into readable tool errors."""
        if allowed is not None and fn.__name__ not in allowed:
            return fn  # not on this menu (GARMIN_ATHLETE_TOOLS)
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except GarminAuthError as exc:
                raise ToolError(str(exc)) from exc
            except HttpError as exc:
                hint = " Try a shorter date range." if exc.status_code == 400 else ""
                raise ToolError(f"Garmin returned HTTP {exc.status_code}.{hint} {str(exc.response_text)[:200]}") from exc
            except ValueError as exc:
                raise ToolError(str(exc)) from exc
        return mcp.tool(annotations=READ)(wrapper)

    def d_(value: str | None) -> date:
        return as_date(value, today())

    def rng(start: str | None, end: str | None, default_days: int = 7) -> tuple[date, date]:
        e = d_(end)
        s = as_date(start, e - timedelta(days=default_days - 1))
        if s > e:
            raise ValueError("start must be on or before end")
        return s, e

    def none_if_empty(value: Any, what: str) -> Any:
        return value if value not in (None, [], {}) else {"no_data": f"Garmin has no {what} for that request (not synced yet, not worn, or not supported by the device)."}

    # =================================================================================
    # Analysis tools (the reason this server exists)
    # =================================================================================
    @tool
    def get_training_context(date: DateArg = None) -> dict:
        """The big picture for a day: the athlete's plan file (profile, upcoming races with days out,
        today's and the next 7 days' planned sessions, last 7 days planned vs done), readiness and
        current training load. Call this first for questions like 'should I train hard today?'."""
        return svc.training_context(d_(date))

    @tool
    def get_day(date: DateArg = None) -> dict:
        """Start here for any single-day question ("how did I sleep?", "what was my HRV?"): sleep
        score, hours and stages, last night's HRV and status, resting HR, stress, Body Battery, steps
        and that day's activities, in one call. Only reach for get_sleep, get_hrv or get_heart_rate
        when you need detail this doesn't include."""
        return svc.day(d_(date))

    @tool
    def get_readiness(date: DateArg = None) -> dict:
        """0-100 readiness with reasons: last night's HRV and resting HR against the athlete's own
        baseline, sleep score, Body Battery and training fatigue. Transparent estimate, not Garmin's
        Training Readiness."""
        return svc.readiness(d_(date))

    @tool
    def get_training_load(start: StartArg = None, end: EndArg = None) -> dict:
        """Training load computed from activities: per-day TRIMP, fatigue (ATL, 7d), fitness (CTL, 42d),
        form (TSB), acute:chronic ratio, monotony/strain, weekly volume and a plain-English read.
        Defaults to the last 28 days. Ranges over a month return weekly points."""
        s, e = rng(start, end, 28)
        return svc.training_load(s, e)

    @tool
    def get_trend(
        metric: Annotated[Literal["hrv", "hrv_weekly", "resting_hr", "stress", "body_battery_high", "steps",
                                  "sleep_score", "sleep_hours", "vo2max"], Field(description="Metric to trend")],
        start: StartArg = None,
        end: EndArg = None,
    ) -> dict:
        """Daily values of one metric over a range (default last 30 days) with summary stats and the
        change between the first and last 7-day averages. Served from the local archive. Prefer this
        over the raw *_summaries tools for "how has X changed" questions."""
        s, e = rng(start, end, 30)
        return svc.trend(metric, s, e)

    @tool
    def analyze_activity(
        activity_id: Annotated[int, Field(description="Garmin activity ID (from search_activities or get_day)")],
        split_unit: Annotated[Literal["km", "mile"], Field(description="Even split distance")] = "km",
        sections: Annotated[list[Literal["overview", "laps", "splits", "zones", "decoupling", "best_efforts"]] | None,
                            Field(description="Subset to compute; default all")] = None,
    ) -> dict:
        """Deep analysis from the activity's original FIT file: watch laps, even km/mile splits,
        time in each heart-rate zone, aerobic decoupling (cardiac drift, first vs second half) and
        best efforts (fastest 400 m to marathon, best 1/5/20/60-min power). Paces in min/km, min/mile and mph."""
        return svc.analyze_activity(activity_id, split_unit, sections)

    @tool
    def get_best_efforts(
        start: Annotated[str | None, Field(description="YYYY-MM-DD; default 90 days before end")] = None,
        end: EndArg = None,
        activity_type: Annotated[str, Field(description="Garmin activity type key")] = "running",
        max_activities: Annotated[int, Field(ge=1, le=200, description="Most recent N activities to scan")] = 40,
    ) -> dict:
        """Personal bests over a period (400 m, 1k, mile, 5k, 10k, half, marathon) found inside any
        activity, not just races. Downloads and caches FIT files, so the first run can take a while."""
        s, e = rng(start, end, 90)
        return svc.best_efforts_history(s, e, activity_type, max_activities)

    @tool
    def list_activities(start: StartArg = None, end: EndArg = None,
                        activity_type: Annotated[str | None, Field(description="e.g. running, cycling, strength_training")] = None) -> dict:
        """Compact list of activities in a range (default 7 days): date, type, distance, time, HR,
        paces (incl. mph), training effect. Use search_activities for advanced filters."""
        s, e = rng(start, end, 7)
        return {"results": [compact_activity(a) for a in archive.activities(s, e, activity_type)]}

    @tool
    def sync_history(days: Annotated[int, Field(ge=1, le=1095, description="How many days back to archive")] = 90) -> dict:
        """Download history into the local archive (HRV, sleep, daily summaries, VO2 max, activities)
        so trends and baselines work. Past days are fetched once; recent days are refreshed."""
        e = today()
        s = e - timedelta(days=days - 1)
        for kind in ("hrv", "sleep", "summary", "vo2max"):
            archive.ensure_daily(kind, s, e)
        archive.ensure_activities(s, e)
        return {"synced": {"from": s.isoformat(), "to": e.isoformat()}, "archive": archive.stats()}

    @tool
    def archive_status() -> dict:
        """What the local archive holds (date ranges per data type) and where the plan file is."""
        plan = svc.plan
        return {"archive": archive.stats(), "archive_path": str(config.archive_path()),
                "plan_file": plan.source or f"not found at {config.plan_path()}",
                "races_in_plan": len(plan.races), "sessions_in_plan": len(plan.sessions)}

    @tool
    def get_plan_template() -> dict:
        """Example plan file (TOML) with athlete profile, races and sessions, and where to save it."""
        return {"save_to": str(config.plan_path()), "example": PLAN_EXAMPLE}

    # =================================================================================
    # Raw endpoint tools: every Personal API endpoint
    # =================================================================================
    @tool
    def get_daily_summaries(start: StartArg = None, end: EndArg = None) -> Any:
        """Garmin daily summaries (v2) across a range: movement, calories, heart rate, intensity minutes,
        stress, Body Battery, hydration, respiration, pulse ox. Up to 1 year per call; longer is split."""
        s, e = rng(start, end)
        return none_if_empty(api.ranged("daily_summaries", s, e, lambda c, a, b: c.get_daily_summaries(a, b)), "daily summaries")

    @tool
    def get_user_summary(date: DateArg = None) -> Any:
        """Garmin's classic single-day user summary: steps, calories, distance, floors, intensity
        minutes, resting/min/max HR, stress breakdown, Body Battery (wake/high/low), SpO2,
        respiration, hydration. Overlaps get_day; prefer get_day unless you need floors, calories,
        intensity minutes or hydration."""
        return none_if_empty(api.user_summary(d_(date)), "user summary")

    @tool
    def get_steps(start: StartArg = None, end: EndArg = None) -> Any:
        """Daily steps, distance and step goal (28 days per request; longer ranges are split)."""
        s, e = rng(start, end)
        return none_if_empty(api.ranged("steps", s, e, lambda c, a, b: c.get_daily_steps(a, b)), "steps")

    @tool
    def get_stress(start: StartArg = None, end: EndArg = None) -> Any:
        """Daily stress: average/max level and time in rest/low/medium/high (28 days per request)."""
        s, e = rng(start, end)
        return none_if_empty(api.ranged("stress", s, e, lambda c, a, b: c.get_daily_stress(a, b)), "stress data")

    @tool
    def get_hydration(start: StartArg = None, end: EndArg = None) -> Any:
        """Daily hydration intake, goal and sweat loss (31 days per request)."""
        s, e = rng(start, end)
        return none_if_empty(api.ranged("hydration", s, e, lambda c, a, b: c.get_daily_hydration(a, b)), "hydration data")

    @tool
    def get_body_battery(start: StartArg = None, end: EndArg = None,
                         chunks: Annotated[int | None, Field(description="Split each day into N chunks for intraday lows/highs")] = None,
                         include_samples: Samples = False) -> Any:
        """Daily Body Battery charged/drained, and the events (sleep, activities, stress) behind it."""
        s, e = rng(start, end)
        data = api.ranged("body_battery", s, e, lambda c, a, b: c.get_daily_body_battery(a, b, chunks=chunks))
        return none_if_empty(trim(data, include_samples), "Body Battery data")

    @tool
    def get_heart_rate(date: DateArg = None, include_samples: Samples = False) -> Any:
        """One day's heart-rate detail: resting, min, max, 7-day resting average, abnormal-HR
        alerts. For resting HR alone, get_day is enough."""
        return none_if_empty(trim(api.call(lambda c: c.get_daily_heart_rate(d_(date))), include_samples), "heart rate")

    @tool
    def get_spo2(date: DateArg = None, include_samples: Samples = False) -> Any:
        """One day's pulse ox: average, lowest, sleep average, hourly averages, altitude acclimation."""
        return none_if_empty(trim(api.call(lambda c: c.get_daily_spo2(d_(date))), include_samples), "pulse ox data")

    @tool
    def get_sleep(date: DateArg = None, include_samples: Samples = False) -> Any:
        """Full detail for one night, beyond get_day: sleep sub-scores, exact timings, overnight HR,
        HRV, SpO2, respiration and Garmin's sleep feedback. For score, hours and stages alone, get_day
        is enough. The date is the morning you woke up."""
        return none_if_empty(trim(api.call(lambda c: c.get_daily_sleep(d_(date))), include_samples), "sleep")

    @tool
    def get_sleep_summaries(start: StartArg = None, end: EndArg = None) -> Any:
        """Raw nightly sleep records across a range (31 nights per request; longer ranges are
        split). For a sleep-score or sleep-hours trend with stats, get_trend is usually better."""
        s, e = rng(start, end)
        return none_if_empty(api.ranged("sleep_summaries", s, e, lambda c, a, b: c.get_daily_sleep_summaries(a, b)), "sleep")

    @tool
    def get_hrv(date: DateArg = None, include_samples: Samples = False) -> Any:
        """Full HRV detail for one night: last-night average, 5-minute high, weekly average, baseline
        band, status and readings. For last night's average and status alone, use get_day; across a
        range, use get_trend (metric hrv) or get_hrv_summaries."""
        return none_if_empty(trim(api.call(lambda c: c.get_daily_hrv(d_(date))), include_samples), "HRV")

    @tool
    def get_hrv_summaries(start: StartArg = None, end: EndArg = None) -> Any:
        """Raw nightly HRV summaries across a range: last-night average, weekly average, baseline
        and status. For a trend with stats, get_trend (metric hrv) is usually better."""
        s, e = rng(start, end)
        return none_if_empty(api.ranged("hrv_summaries", s, e, lambda c, a, b: c.get_daily_hrv_summaries(a, b)), "HRV")

    @tool
    def get_weight(start: StartArg = None, end: EndArg = None,
                   every_weigh_in: Annotated[bool, Field(description="Return every individual weigh-in instead of daily summaries")] = False) -> Any:
        """Weight and body composition (grams): daily latest weights and range average, or every weigh-in."""
        s, e = rng(start, end, 30)
        if every_weigh_in:
            return none_if_empty(api.weight_all(s, e), "weigh-ins")
        return none_if_empty(api.ranged("weight_range", s, e, lambda c, a, b: c.get_weight_measurements(a, b)), "weigh-ins")

    @tool
    def get_weight_goals(start: StartArg = None, end: EndArg = None) -> Any:
        """Weight goals in effect over a range and their target bands."""
        s, e = rng(start, end, 30)
        return none_if_empty(api.ranged("weight_goals", s, e, lambda c, a, b: c.get_effective_weight_goals(a, b)), "weight goals")

    @tool
    def get_food_log(date: DateArg = None) -> Any:
        """Garmin Connect nutrition log for a day (foods, meals, nutrients, goals). Needs Connect+ logging."""
        return none_if_empty(api.call(lambda c: c.get_daily_food_logs(d_(date))), "food log")

    @tool
    def search_activities(
        start: Annotated[int, Field(ge=0, description="Zero-based offset")] = 0,
        limit: Annotated[int, Field(ge=1, le=100)] = 20,
        start_date: Annotated[str | None, Field(description="Earliest local start date YYYY-MM-DD")] = None,
        end_date: Annotated[str | None, Field(description="Latest local start date YYYY-MM-DD")] = None,
        activity_type: Annotated[str | None, Field(description="Parent type key, e.g. running (see get_activity_types)")] = None,
        activity_sub_type: Annotated[str | None, Field(description="Subtype key, e.g. treadmill_running")] = None,
        excluded_sub_types: Annotated[list[str] | None, Field(description="Subtype keys to exclude")] = None,
        event_type: Annotated[str | None, Field(description="race, training, recreation, fitness, specialEvent, uncategorized")] = None,
        search: Annotated[str | None, Field(description="Text in name/description")] = None,
        favorite: Annotated[Literal[-1, 0, 1], Field(description="1 favourites, 0 non-favourites, -1 any")] = -1,
        sort_by: Annotated[str | None, Field(description="e.g. startLocal, distance, duration")] = None,
        sort_order: Annotated[Literal["asc", "desc"], Field()] = "desc",
        min_distance_m: float | None = None, max_distance_m: float | None = None,
        min_duration_s: float | None = None, max_duration_s: float | None = None,
        min_elevation_m: float | None = None, max_elevation_m: float | None = None,
        min_avg_power_w: float | None = None,
        exclude_children: bool = True,
        compact: Annotated[bool, Field(description="Compact rows with paces incl. mph (default) or Garmin's full JSON")] = True,
    ) -> Any:
        """Search activities with every filter Garmin supports. Returns compact rows by default."""
        rows = api.search_activities(
            start=start, limit=limit, startDate=start_date, endDate=end_date, activityType=activity_type,
            activitySubType=activity_sub_type, excludedActivitySubType=excluded_sub_types, eventType=event_type,
            search=search, favorite=favorite, sortBy=sort_by, sortOrder=sort_order,
            minDistance=min_distance_m, maxDistance=max_distance_m, minDuration=min_duration_s,
            maxDuration=max_duration_s, minElevation=min_elevation_m, maxElevation=max_elevation_m,
            minAvgPower=min_avg_power_w, excludeChildren=str(exclude_children).lower(),
        ) or []
        if isinstance(rows, list):
            archive.store_activities(rows)
            return {"results": [compact_activity(r) for r in rows] if compact else rows}
        return rows

    @tool
    def get_activity_types() -> Any:
        """Every activity type and subtype key, for search filters."""
        return api.call(lambda c: c.get_activity_types())

    @tool
    def get_activity(activity_id: int) -> Any:
        """Garmin's own summary for one activity, including splits. For laps, time in HR zones,
        cardiac drift and best efforts from the FIT file, use analyze_activity."""
        return api.call(lambda c: c.get_activity(activity_id))

    @tool
    def get_activity_workout(activity_id: int) -> Any:
        """The structured workout (steps, targets) followed during an activity, if any."""
        return none_if_empty(api.call(lambda c: c.get_activity_workouts(activity_id)), "structured workout for that activity")

    @tool
    def download_activity_fit(activity_id: int) -> dict:
        """Save the activity's original .fit file locally and return its path (cached)."""
        path = config.fit_dir() / f"{activity_id}.fit"
        if not path.exists():
            path.write_bytes(api.download_fit(activity_id))
        return {"path": str(path), "bytes": path.stat().st_size}

    @tool
    def get_profile() -> Any:
        """Profile settings: units, time zone, formats and training-day preferences."""
        return api.call(lambda c: c.get_user_profile_settings())

    @tool
    def get_heart_rate_zones() -> Any:
        """Heart-rate zone floors per sport, with the max/resting/threshold HR they're based on."""
        return api.call(lambda c: c.get_heart_rate_zones())

    @tool
    def get_vo2_max(start: StartArg = None, end: EndArg = None,
                    sport: Annotated[list[str] | None, Field(description="Optional sports, e.g. ['running','cycling']")] = None) -> Any:
        """Daily VO2 max estimates across a range (default 30 days)."""
        s, e = rng(start, end, 30)
        return none_if_empty(api.ranged("vo2_max", s, e, lambda c, a, b: c.get_daily_vo2_max(a, b, sport=sport)), "VO2 max")

    @tool
    def get_fitness_age(date: DateArg = None) -> Any:
        """Fitness age, achievable fitness age and the components behind it."""
        return none_if_empty(api.call(lambda c: c.get_fitness_age(d_(date))), "fitness age")

    @tool
    def get_wellness_activities(start: StartArg = None, end: EndArg = None) -> Any:
        """Wellness activities (e.g. breathwork, auto-detected moves) with summary values and time in zones."""
        s, e = rng(start, end)
        return none_if_empty(api.ranged("wellness_activities", s, e, lambda c, a, b: c.get_wellness_activity_summaries(a, b)), "wellness activities")

    @tool
    def get_menstrual_cycle(date: DateArg = None) -> Any:
        """Cycle summary: phase, day of cycle, fertile window and predictions."""
        return none_if_empty(api.call(lambda c: c.get_menstrual_cycle_summary(d_(date))), "cycle data")

    @tool
    def get_menstrual_day(date: DateArg = None) -> Any:
        """One day's logged cycle detail: symptoms, flow and notes."""
        d = d_(date)
        return none_if_empty(api.call(lambda c: c.get_menstrual_cycle_day_view(d, today())), "cycle data")

    # =================================================================================
    # Prompts: reusable workflows
    # =================================================================================
    @mcp.prompt()
    def morning_checkin() -> str:
        """Daily readiness check against today's plan."""
        return ("Call get_training_context for today. In under 120 words: how recovered am I (readiness score "
                "and the main reasons), what's planned today, and should I do it as planned, adjust it, or swap "
                "it? Give paces in my preferred units. Flag anything unusual (HRV or resting HR well off baseline, "
                "a load spike). If data is missing, say so.")

    @mcp.prompt()
    def weekly_review() -> str:
        """Review of the last 7 days."""
        return ("Review my last 7 days: call get_training_context, get_training_load for the last 28 days, and "
                "get_trend for hrv and sleep_score over 28 days. Cover volume vs last week, planned vs done, "
                "fatigue/fitness/form and ACWR, recovery trend, and one concrete suggestion for next week.")

    @mcp.prompt()
    def analyze_last_run() -> str:
        """Breakdown of the most recent run."""
        return ("Find my most recent run with list_activities (last 7 days, activity_type running), then call "
                "analyze_activity on it. Summarise splits and laps, time in zones, decoupling (and what it says "
                "about aerobic durability), any best efforts, and how it fits my plan.")

    @mcp.prompt()
    def race_readiness(race_name: str = "") -> str:
        """How prepared am I for my next (or a named) race."""
        target = f"the race '{race_name}'" if race_name else "my next A race"
        return (f"Assess my readiness for {target}: call get_training_context, get_training_load for the last 12 "
                "weeks, get_trend for vo2max and hrv over 12 weeks, and get_best_efforts over 12 weeks. Give weeks "
                "out, fitness trend, best recent efforts, a realistic finish-time range with your reasoning, and "
                "the biggest gaps to close before race day.")

    return mcp


def _version() -> str:
    try:
        from importlib.metadata import version
        return version("garmin-athlete-mcp")
    except Exception:
        return "0.0.0"
