"""Everything the MCP tools do, as plain Python (testable without MCP)."""

from __future__ import annotations

import statistics
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from . import fitanalysis as fa
from . import metrics as m
from .api import GarminApi
from .archive import Archive
from .plan import Plan, load_plan

SAMPLE_THRESHOLD = 48


def trim(obj: Any, include_samples: bool = False) -> Any:
    """Drop all-day sample arrays (hundreds of [timestamp, value] pairs) unless asked for."""
    if include_samples:
        return obj
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if isinstance(v, list) and len(v) > SAMPLE_THRESHOLD and all(isinstance(x, (list, int, float)) for x in v[:5]):
                out[k] = f"<{len(v)} samples omitted; pass include_samples=true to get them>"
            else:
                out[k] = trim(v, include_samples)
        return out
    if isinstance(obj, list):
        return [trim(x, include_samples) for x in obj]
    return obj


def compact_activity(a: dict) -> dict[str, Any]:
    s = a.get("summaryDTO") or a
    dist = s.get("distance")
    dur = s.get("movingDuration") or s.get("duration")
    speed = s.get("averageMovingSpeed") or s.get("averageSpeed") or (dist / dur if dist and dur else None)
    typ = (a.get("activityType") or a.get("activityTypeDTO") or {}).get("typeKey")
    d = m.activity_date(a)
    return {
        "activity_id": a.get("activityId"),
        "date": d.isoformat() if d else None,
        "start_local": s.get("startTimeLocal"),
        "name": a.get("activityName"),
        "type": typ,
        "distance_km": round(dist / 1000, 2) if dist else None,
        "moving_time": fa.fmt_duration(dur),
        "avg_hr": s.get("averageHR"),
        "max_hr": s.get("maxHR"),
        "aerobic_te": s.get("aerobicTrainingEffect", s.get("trainingEffect")),
        "anaerobic_te": s.get("anaerobicTrainingEffect"),
        "elevation_gain_m": s.get("elevationGain"),
        "avg_power": s.get("avgPower", s.get("averagePower")),
        "vo2max": s.get("vO2MaxValue"),
        **fa.pace_fields(speed),
    }


class Service:
    def __init__(self, api: GarminApi, archive: Archive, plan_path: Path, fit_dir: Path, today=date.today):
        self.api = api
        self.archive = archive
        self.plan_path = plan_path
        self.fit_dir = fit_dir
        self.today = today
        self._profile_cache: tuple[float, dict[str, Any]] | None = None

    # ---- context ---------------------------------------------------------------------------
    @property
    def plan(self) -> Plan:
        return load_plan(self.plan_path)  # re-read each time so edits apply immediately

    def heart_rate_profile(self) -> dict[str, Any]:
        """Resting/max HR and zone floors. Cached for 10 minutes (one zones call per burst of questions)."""
        now = time.monotonic()
        if self._profile_cache and now - self._profile_cache[0] < 600:
            return self._profile_cache[1]
        profile = self._heart_rate_profile()
        self._profile_cache = (now, profile)
        return profile

    def _heart_rate_profile(self) -> dict[str, Any]:
        plan = self.plan.athlete
        zones_resp = None
        try:
            zones_resp = self.api.call(lambda c: c.get_heart_rate_zones())
        except Exception:  # zones are a nice-to-have
            zones_resp = None
        zones = zones_resp if isinstance(zones_resp, list) else ([zones_resp] if zones_resp else [])
        running = next((z for z in zones if str(z.get("sport", "")).upper() == "RUNNING"), None)
        default = next((z for z in zones if str(z.get("sport", "")).upper() in ("DEFAULT", "GENERIC")), None)
        zone = running or default or (zones[0] if zones else {})
        floors = [zone.get(f"zone{i}Floor") for i in range(1, 6)]
        end = self.today()
        summaries = self.archive.daily("summary", end - timedelta(days=30), end)
        rhrs = [m.extract_number(v, "heartRate.restingValue") for v in summaries.values()]
        rhrs = [r for r in rhrs if r]
        resting = plan.get("resting_hr") or (statistics.median(rhrs) if rhrs else zone.get("restingHeartRateUsed")) or 50
        max_hr = plan.get("max_hr") or zone.get("maxHeartRateUsed") or 190
        if plan.get("zone_floors"):
            floors, source = list(plan["zone_floors"]), "plan zone_floors"
        elif all(floors):
            source = f"Garmin {zone.get('sport', '').lower()} zones ({zone.get('trainingMethod', '')})".strip()
        else:
            floors, source = fa.zones_from_max_hr(int(max_hr)), "50/60/70/80/90% of max HR (no Garmin zones)"
        return {"resting_hr": float(resting), "max_hr": float(max_hr), "zone_floors": [int(f) for f in floors],
                "zone_source": source, "sex": plan.get("sex", "male")}

    # ---- one day ---------------------------------------------------------------------------
    def day(self, d: date) -> dict[str, Any]:
        summary = self.archive.daily("summary", d, d).get(d)
        sleep = self.archive.daily("sleep", d, d).get(d)
        hrv = self.archive.daily("hrv", d, d).get(d)
        acts = self.archive.activities(d, d)
        sdto = (sleep or {}).get("dailySleepDTO", sleep) or {}
        return {
            "date": d.isoformat(),
            "sleep": {
                "score": m.extract_number(sdto, "sleepScores.overall.value"),
                "hours": round(sdto["sleepTimeSeconds"] / 3600, 2) if sdto.get("sleepTimeSeconds") else None,
                "deep_h": round((sdto.get("deepSleepSeconds") or 0) / 3600, 2) if sdto else None,
                "rem_h": round((sdto.get("remSleepSeconds") or 0) / 3600, 2) if sdto else None,
                "awake_count": sdto.get("awakeCount"),
                "avg_sleep_stress": sdto.get("avgSleepStress"),
                "feedback": sdto.get("sleepScoreFeedback"),
            } if sdto else None,
            "hrv": {
                "last_night_avg": (hrv or {}).get("lastNightAvg"),
                "weekly_avg": (hrv or {}).get("weeklyAvg"),
                "status": (hrv or {}).get("status"),
                "baseline": (hrv or {}).get("baseline"),
            } if hrv else None,
            "wellness": {
                "resting_hr": m.extract_number(summary, "heartRate.restingValue"),
                "avg_stress": m.extract_number(summary, "stress.avgLevel"),
                "body_battery_high": m.extract_number(summary, "bodyBattery.maxValue"),
                "body_battery_low": m.extract_number(summary, "bodyBattery.minValue"),
                "steps": m.extract_number(summary, "movement.steps.value", "movement.steps", "movement.totalSteps"),
                "intensity_minutes": (summary or {}).get("intensityMinutes"),
            } if summary else None,
            "activities": [compact_activity(a) for a in acts],
        }

    # ---- load --------------------------------------------------------------------------------
    def daily_loads(self, start: date, end: date) -> tuple[dict[date, float], list[dict]]:
        prof = self.heart_rate_profile()
        acts = self.archive.activities(start, end)
        loads: dict[date, float] = {}
        for a in acts:
            d = m.activity_date(a)
            load = m.activity_load(a, prof["resting_hr"], prof["max_hr"], prof["sex"])
            if d and load:
                loads[d] = loads.get(d, 0.0) + load
        return loads, acts

    def training_load(self, start: date, end: date) -> dict[str, Any]:
        warm_start = start - timedelta(days=m.WARMUP_DAYS)
        loads, acts = self.daily_loads(warm_start, end)
        series = m.load_series(loads, start, end)
        last = series[-1] if series else None
        ratio = m.acwr(loads, end)
        mono = m.monotony_strain(loads, end)
        days = (end - start).days + 1
        # Long ranges: weekly points keep the response small. A single day's load on a
        # thinned point reads like a weekly total (and is 0 on rest days), so weekly points
        # carry the sum of the 7 days ending on that date instead.
        weekly = days > 31
        if weekly:
            pts = [p for p in series if p.day.weekday() == 6 or p is series[-1]]
            rows = [{"date": p.day.isoformat(),
                     "week_load": round(sum(loads.get(p.day - timedelta(days=i), 0.0) for i in range(7)), 1),
                     "atl": p.atl, "ctl": p.ctl, "tsb": p.tsb} for p in pts]
        else:
            rows = [{"date": p.day.isoformat(), "load": p.load, "atl": p.atl, "ctl": p.ctl, "tsb": p.tsb}
                    for p in series]
        return {
            "as_of": end.isoformat(),
            "current": {"fatigue_atl": last.atl, "fitness_ctl": last.ctl, "form_tsb": last.tsb,
                        "acwr": ratio, **mono} if last else None,
            "interpretation": m.interpret_load(last.tsb, last.ctl, ratio) if last else [],
            "series_granularity": ("weekly: one point per Sunday (plus the last day); week_load = summed load of the "
                                   "7 days ending on that date; atl/ctl/tsb are that day's values") if weekly
                                  else "daily: load = that day's load (0 = rest day)",
            "series": rows,
            "weekly_volume": m.weekly_volume([a for a in acts if (m.activity_date(a) or start) >= start]),
            "method": "Banister TRIMP per activity from avg HR; ATL=7-day EWMA, CTL=42-day EWMA, TSB=CTL-ATL (yesterday); "
                      "ACWR=7-day load / (28-day load / 4). Not Garmin's Training Load.",
        }

    # ---- readiness ---------------------------------------------------------------------------
    def readiness(self, d: date) -> dict[str, Any]:
        hist_start = d - timedelta(days=60)
        hrv = self.archive.daily("hrv", hist_start, d)
        summ = self.archive.daily("summary", hist_start, d)
        sleep = self.archive.daily("sleep", d, d).get(d) or {}
        sdto = sleep.get("dailySleepDTO", sleep)
        today_hrv = hrv.get(d) or {}
        hrv_hist = [v.get("lastNightAvg") for k, v in hrv.items() if k < d]
        rhr_hist = [m.extract_number(v, "heartRate.restingValue") for k, v in summ.items() if d - timedelta(days=30) <= k < d]
        load = self.training_load(d - timedelta(days=6), d)["current"] or {}
        result = m.readiness(
            hrv_last_night=today_hrv.get("lastNightAvg"),
            hrv_history=hrv_hist,
            hrv_status=today_hrv.get("status"),
            resting_hr=m.extract_number(summ.get(d), "heartRate.restingValue"),
            resting_hr_history=rhr_hist,
            sleep_score=m.extract_number(sdto, "sleepScores.overall.value"),
            sleep_hours=(sdto.get("sleepTimeSeconds") or 0) / 3600 or None,
            body_battery_high=m.extract_number(summ.get(d), "bodyBattery.maxValue"),
            tsb=load.get("form_tsb"),
            ctl=load.get("fitness_ctl"),
            acwr_value=load.get("acwr"),
        )
        return {"date": d.isoformat(), **result, "disclaimer": "Not Garmin's Training Readiness and not medical advice."}

    # ---- trends ------------------------------------------------------------------------------
    TREND_METRICS = {
        "hrv": ("hrv", "lastNightAvg"),
        "hrv_weekly": ("hrv", "weeklyAvg"),
        "resting_hr": ("summary", "heartRate.restingValue"),
        "stress": ("summary", "stress.avgLevel"),
        "body_battery_high": ("summary", "bodyBattery.maxValue"),
        "steps": ("summary", "movement.steps.value"),
        "sleep_score": ("sleep", "sleepScores.overall.value"),
        "sleep_hours": ("sleep", "sleepTimeSeconds"),
        "vo2max": ("vo2max", "generic.vo2MaxPreciseValue"),
    }

    def trend(self, metric: str, start: date, end: date) -> dict[str, Any]:
        if metric not in self.TREND_METRICS:
            raise ValueError(f"unknown metric {metric!r}; choose from {sorted(self.TREND_METRICS)}")
        kind, path = self.TREND_METRICS[metric]
        data = self.archive.daily(kind, start, end)
        points = []
        for d, rec in sorted(data.items()):
            src = rec.get("dailySleepDTO", rec) if kind == "sleep" else rec
            v = m.extract_number(src, path)
            if v is not None:
                if metric == "sleep_hours":
                    v = round(v / 3600, 2)
                points.append({"date": d.isoformat(), "value": v})
        vals = [p["value"] for p in points]
        stats: dict[str, Any] = {}
        if vals:
            stats = {"count": len(vals), "mean": round(statistics.fmean(vals), 2), "min": min(vals), "max": max(vals),
                     "first": vals[0], "last": vals[-1]}
            if len(vals) >= 14:
                stats["first_7_avg"] = round(statistics.fmean(vals[:7]), 2)
                stats["last_7_avg"] = round(statistics.fmean(vals[-7:]), 2)
                stats["change_7d_avg"] = round(stats["last_7_avg"] - stats["first_7_avg"], 2)
        if len(points) > 120:  # thin long series to keep responses model-sized
            stride = len(points) // 120 + 1
            points = points[::stride] + ([points[-1]] if points[-1] not in points[::stride] else [])
        return {"metric": metric, "start": start.isoformat(), "end": end.isoformat(), "summary": stats, "points": points}

    # ---- FIT analysis ------------------------------------------------------------------------
    def fit(self, activity_id: int | str) -> fa.FitActivity:
        path = self.fit_dir / f"{activity_id}.fit"
        if not path.exists():
            path.write_bytes(self.api.download_fit(activity_id))
        return fa.load_fit(path.read_bytes())

    def analyze_activity(self, activity_id: int | str, split_unit: str = "km", sections: list[str] | None = None) -> dict[str, Any]:
        fit = self.fit(activity_id)
        want = set(sections or ["overview", "laps", "splits", "zones", "decoupling", "best_efforts"])
        out: dict[str, Any] = {"activity_id": activity_id}
        if "overview" in want:
            out["overview"] = fa.overview(fit)
        if "laps" in want:
            out["laps"] = fa.lap_summaries(fit)
        if "splits" in want:
            out["splits"] = fa.distance_splits(fit, split_unit)
        if "zones" in want:
            prof = self.heart_rate_profile()
            out["time_in_zones"] = {"source": prof["zone_source"], **fa.time_in_zones(fit, prof["zone_floors"])}
        if "decoupling" in want:
            out["decoupling"] = fa.decoupling(fit)
        if "best_efforts" in want:
            out["best_efforts"] = fa.best_efforts(fit)
        if fit.errors:
            out["decode_warnings"] = fit.errors[:5]
        return out

    def best_efforts_history(self, start: date, end: date, activity_type: str = "running", max_activities: int = 40) -> dict[str, Any]:
        acts = [a for a in self.archive.activities(start, end, activity_type)][-max_activities:]
        best: dict[str, dict[str, Any]] = {}
        analysed, failed = 0, []
        for a in acts:
            aid = a.get("activityId")
            try:
                efforts = fa.best_efforts(self.fit(aid))["distance_efforts"]
            except Exception as exc:  # one bad file shouldn't sink the rest
                failed.append({"activity_id": aid, "error": str(exc)[:120]})
                continue
            analysed += 1
            for e in efforts:
                cur = best.get(e["distance"])
                if cur is None or e["seconds"] < cur["seconds"]:
                    best[e["distance"]] = {**e, "activity_id": aid, "date": (m.activity_date(a) or start).isoformat(),
                                           "activity_name": a.get("activityName")}
        order = list(fa.BEST_EFFORT_DISTANCES)
        return {"start": start.isoformat(), "end": end.isoformat(), "activities_analysed": analysed,
                "bests": sorted(best.values(), key=lambda e: order.index(e["distance"])), "failed": failed}

    # ---- plan context ------------------------------------------------------------------------
    def training_context(self, d: date) -> dict[str, Any]:
        plan = self.plan
        week_ago = d - timedelta(days=6)
        done = [compact_activity(a) for a in self.archive.activities(week_ago, d)]
        planned_past = plan.sessions_between(week_ago, d)
        done_days = {a["date"] for a in done}
        adherence = [{**s, "completed": s["date"] in done_days} for s in planned_past]
        return {
            "date": d.isoformat(),
            "plan_file": plan.source or f"none (create {self.plan_path} to add races and sessions)",
            "athlete": plan.athlete,
            "upcoming_races": plan.upcoming_races(d),
            "today": plan.sessions_between(d, d),
            "next_7_days": plan.sessions_between(d + timedelta(days=1), d + timedelta(days=7)),
            "last_7_days_planned_vs_done": adherence,
            "last_7_days_activities": done,
            "readiness": self.readiness(d),
            "load": self.training_load(d - timedelta(days=6), d)["current"],
        }
