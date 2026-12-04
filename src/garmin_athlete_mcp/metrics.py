"""Training science computed from raw Garmin data.

Garmin's Personal API does not expose Training Status, Training Readiness or
Training Load. These are transparent, well-known replacements:

- TRIMP (Banister): heart-rate-weighted training impulse per activity
- ATL / CTL / TSB: 7- and 42-day exponentially weighted load ("fatigue",
  "fitness") and their difference ("form")
- ACWR: acute (7-day) vs chronic (28-day) workload ratio
- Monotony and strain (Foster)
- Readiness: last night's HRV, resting HR and sleep against your own baseline

None of this is medical advice, and none of it is Garmin's own algorithm.
"""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

ATL_DAYS = 7
CTL_DAYS = 42


# ---- per-activity load -------------------------------------------------------------------------
def trimp(duration_s: float, avg_hr: float, resting_hr: float, max_hr: float, sex: str = "male") -> float | None:
    """Banister TRIMP = minutes x HRr x 0.64 x e^(1.92 x HRr)  (0.86 / 1.67 for women)."""
    if not duration_s or not avg_hr or not max_hr or max_hr <= resting_hr:
        return None
    hrr = (avg_hr - resting_hr) / (max_hr - resting_hr)
    hrr = max(0.0, min(1.0, hrr))
    a, b = (0.86, 1.67) if sex.lower().startswith("f") else (0.64, 1.92)
    return round(duration_s / 60 * hrr * a * math.exp(b * hrr), 1)


def activity_date(activity: dict) -> date | None:
    raw = activity.get("startTimeLocal") or (activity.get("summaryDTO") or {}).get("startTimeLocal")
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw).replace(" ", "T").split(".")[0]).date()
    except ValueError:
        return None


def activity_load(activity: dict, resting_hr: float, max_hr: float, sex: str = "male") -> float | None:
    s = activity.get("summaryDTO") or activity
    duration = s.get("movingDuration") or s.get("duration")
    return trimp(duration, s.get("averageHR"), resting_hr, max_hr, sex)


# ---- load series -------------------------------------------------------------------------------
@dataclass
class LoadDay:
    day: date
    load: float
    atl: float
    ctl: float
    tsb: float  # yesterday's CTL - ATL, i.e. form going into the day


WARMUP_DAYS = 120


def load_series(daily_load: dict[date, float], start: date, end: date, warmup_days: int = WARMUP_DAYS) -> list[LoadDay]:
    """EWMA fatigue/fitness/form.

    Runs from `warmup_days` before `start` and seeds both averages with the mean daily
    load of the first 28 days of that window, so CTL isn't dragged down by starting at 0.
    """
    ka, kc = 1 - math.exp(-1 / ATL_DAYS), 1 - math.exp(-1 / CTL_DAYS)
    first = start - timedelta(days=warmup_days)
    seed = sum(daily_load.get(first + timedelta(days=i), 0.0) for i in range(28)) / 28
    atl = ctl = seed
    out: list[LoadDay] = []
    day = first
    while day <= end:
        load = daily_load.get(day, 0.0)
        tsb = ctl - atl
        atl += (load - atl) * ka
        ctl += (load - ctl) * kc
        if day >= start:
            out.append(LoadDay(day, round(load, 1), round(atl, 1), round(ctl, 1), round(tsb, 1)))
        day += timedelta(days=1)
    return out


def acwr(daily_load: dict[date, float], on: date) -> float | None:
    """Acute:chronic workload ratio (rolling 7-day vs 28-day weekly average)."""
    acute = sum(daily_load.get(on - timedelta(days=i), 0.0) for i in range(7))
    chronic_week = sum(daily_load.get(on - timedelta(days=i), 0.0) for i in range(28)) / 4
    return round(acute / chronic_week, 2) if chronic_week > 0 else None


def monotony_strain(daily_load: dict[date, float], on: date) -> dict[str, float | None]:
    week = [daily_load.get(on - timedelta(days=i), 0.0) for i in range(7)]
    total = sum(week)
    sd = statistics.pstdev(week)
    mono = round(statistics.fmean(week) / sd, 2) if sd > 0 else None
    return {"weekly_load": round(total, 1), "monotony": mono, "strain": round(total * mono, 1) if mono else None}


def interpret_load(tsb: float, ctl: float, ratio: float | None) -> list[str]:
    notes = []
    if ratio is not None:
        if ratio > 1.5:
            notes.append(f"ACWR {ratio}: load has jumped well above what you're used to; injury risk is elevated.")
        elif ratio > 1.3:
            notes.append(f"ACWR {ratio}: building quickly; keep an eye on niggles.")
        elif ratio < 0.8:
            notes.append(f"ACWR {ratio}: lighter than usual (taper, recovery or detraining).")
        else:
            notes.append(f"ACWR {ratio}: in the usual 0.8-1.3 range.")
    if ctl > 0:
        rel = tsb / ctl
        if rel < -0.3:
            notes.append("Form is deeply negative: carrying heavy fatigue.")
        elif rel < -0.1:
            notes.append("Form is negative: normal during a training block.")
        elif rel > 0.15:
            notes.append("Form is positive: fresh, typical of a taper or after rest.")
    return notes


def weekly_volume(activities: list[dict]) -> list[dict[str, Any]]:
    weeks: dict[date, dict[str, Any]] = defaultdict(lambda: {"activities": 0, "distance_km": 0.0, "hours": 0.0, "by_type": defaultdict(float)})
    for a in activities:
        d = activity_date(a)
        if not d:
            continue
        s = a.get("summaryDTO") or a
        wk = d - timedelta(days=d.weekday())
        w = weeks[wk]
        w["activities"] += 1
        km = (s.get("distance") or 0) / 1000
        w["distance_km"] += km
        w["hours"] += (s.get("movingDuration") or s.get("duration") or 0) / 3600
        t = (a.get("activityType") or a.get("activityTypeDTO") or {}).get("typeKey", "other")
        w["by_type"][t] += km
    return [
        {"week_starting": wk.isoformat(), "activities": w["activities"], "distance_km": round(w["distance_km"], 1),
         "hours": round(w["hours"], 1), "distance_km_by_type": {k: round(v, 1) for k, v in w["by_type"].items()}}
        for wk, w in sorted(weeks.items())
    ]


# ---- readiness ---------------------------------------------------------------------------------
def _z(value: float | None, history: list[float]) -> float | None:
    hist = [h for h in history if h is not None]
    if value is None or len(hist) < 7:
        return None
    sd = statistics.pstdev(hist)
    if sd == 0:
        return 0.0
    return (value - statistics.fmean(hist)) / sd


def readiness(
    *,
    hrv_last_night: float | None,
    hrv_history: list[float],
    hrv_status: str | None,
    resting_hr: float | None,
    resting_hr_history: list[float],
    sleep_score: float | None,
    sleep_hours: float | None,
    body_battery_high: float | None,
    tsb: float | None,
    ctl: float | None,
    acwr_value: float | None,
) -> dict[str, Any]:
    """A transparent 0-100 readiness score with the reasons behind it.

    Starts at 75 and moves with each signal relative to YOUR baseline (z-scores over
    recent history), so a "low" HRV means low for you, not for the population.
    """
    score = 75.0
    reasons: list[str] = []
    missing: list[str] = []

    z = _z(hrv_last_night, hrv_history)
    if z is None:
        missing.append("HRV (need 7+ nights of history)")
    else:
        score += max(-25, min(15, z * 10))
        avg = statistics.fmean([h for h in hrv_history if h is not None])
        reasons.append(f"HRV {hrv_last_night:.0f} ms vs your {avg:.0f} ms average ({'+' if z >= 0 else ''}{z:.1f} SD).")
    if hrv_status:
        reasons.append(f"Garmin HRV status: {hrv_status}.")

    z = _z(resting_hr, resting_hr_history)
    if z is None:
        missing.append("resting HR (need 7+ days of history)")
    else:
        score -= max(-10, min(20, z * 8))  # higher RHR = worse
        avg = statistics.fmean([h for h in resting_hr_history if h is not None])
        reasons.append(f"Resting HR {resting_hr:.0f} vs your {avg:.0f} average ({'+' if z >= 0 else ''}{z:.1f} SD).")

    if sleep_score is not None:
        score += (sleep_score - 75) * 0.3
        reasons.append(f"Sleep score {sleep_score:.0f}" + (f", {sleep_hours:.1f} h." if sleep_hours else "."))
    else:
        missing.append("sleep score")
    if body_battery_high is not None:
        score += (body_battery_high - 70) * 0.1
        reasons.append(f"Body Battery peaked at {body_battery_high:.0f}.")

    if tsb is not None and ctl:
        rel = tsb / ctl
        if rel < -0.3:
            score -= 10
            reasons.append("Training fatigue is high (form deeply negative).")
        elif rel > 0.1:
            score += 3
    if acwr_value is not None and acwr_value > 1.5:
        score -= 10
        reasons.append(f"Recent load spike (ACWR {acwr_value}).")

    score = round(max(0, min(100, score)))
    if score >= 80:
        verdict = "ready for a hard session"
    elif score >= 65:
        verdict = "fine for planned training; keep hard efforts controlled"
    elif score >= 50:
        verdict = "favour easy/aerobic work today"
    else:
        verdict = "recovery day: rest or very easy"
    return {
        "score": score,
        "verdict": verdict,
        "reasons": reasons,
        "missing_signals": missing,
        "method": "starts at 75; HRV, resting HR, sleep, Body Battery and load adjust it relative to your own baseline",
    }


def extract_number(obj: Any, *paths: str) -> float | None:
    """First non-null numeric value among dotted paths, e.g. 'sleepScores.overall.value'."""
    for path in paths:
        cur = obj
        for part in path.split("."):
            cur = cur.get(part) if isinstance(cur, dict) else None
            if cur is None:
                break
        if isinstance(cur, (int, float)) and not isinstance(cur, bool):
            return float(cur)
    return None
