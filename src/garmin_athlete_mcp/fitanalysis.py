"""Analysis of an activity's original .FIT file.

Garmin's Personal API returns activity summaries, but the per-second detail
(laps, time in zones, cardiac drift, best efforts) only lives in the FIT file.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from garmin_fit_sdk import Decoder, Stream

MPS_TO_MPH = 2.2369362920544
MILE_M = 1609.344

BEST_EFFORT_DISTANCES = {
    "400m": 400.0,
    "1k": 1000.0,
    "1 mile": MILE_M,
    "5k": 5000.0,
    "10k": 10000.0,
    "half marathon": 21097.5,
    "marathon": 42195.0,
}
BEST_POWER_WINDOWS = {"1 min": 60, "5 min": 300, "20 min": 1200, "60 min": 3600}


@dataclass
class FitActivity:
    records: list[dict[str, Any]]
    laps: list[dict[str, Any]] = field(default_factory=list)
    sessions: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def sport(self) -> str | None:
        return str(self.sessions[0].get("sport")) if self.sessions and self.sessions[0].get("sport") is not None else None


def load_fit(data: bytes) -> FitActivity:
    decoder = Decoder(Stream.from_byte_array(bytearray(data)))
    messages, errors = decoder.read(convert_datetimes_to_dates=True)
    records = sorted(
        (r for r in messages.get("record_mesgs", []) if r.get("timestamp") is not None),
        key=lambda r: r["timestamp"],
    )
    return FitActivity(
        records=records,
        laps=messages.get("lap_mesgs", []),
        sessions=messages.get("session_mesgs", []),
        errors=[str(e) for e in errors],
    )


# ---- small helpers ------------------------------------------------------------------------
def _speed(r: dict) -> float | None:
    v = r.get("enhanced_speed", r.get("speed"))
    return float(v) if v is not None else None


def _secs(a: datetime, b: datetime) -> float:
    return (b - a).total_seconds()


def pace_fields(speed_mps: float | None) -> dict[str, Any]:
    """Speed expressed every way a runner might want it."""
    if not speed_mps or speed_mps <= 0:
        return {"speed_mph": None, "pace_per_km": None, "pace_per_mile": None}
    return {
        "speed_mph": round(speed_mps * MPS_TO_MPH, 2),
        "pace_per_km": fmt_duration(1000 / speed_mps),
        "pace_per_mile": fmt_duration(MILE_M / speed_mps),
    }


def fmt_duration(seconds: float | None) -> str | None:
    if seconds is None:
        return None
    seconds = int(round(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


# ---- laps & splits -------------------------------------------------------------------------
def lap_summaries(fit: FitActivity) -> list[dict[str, Any]]:
    """The laps recorded on the watch (manual, auto-lap or workout steps)."""
    out = []
    for i, lap in enumerate(fit.laps, start=1):
        dist = lap.get("total_distance")
        dur = lap.get("total_timer_time") or lap.get("total_elapsed_time")
        speed = lap.get("enhanced_avg_speed", lap.get("avg_speed"))
        if speed is None and dist and dur:
            speed = dist / dur
        out.append({
            "lap": i,
            "start": lap.get("start_time").isoformat() if isinstance(lap.get("start_time"), datetime) else lap.get("start_time"),
            "duration": fmt_duration(dur),
            "duration_s": round(dur, 1) if dur else None,
            "distance_m": round(dist, 1) if dist is not None else None,
            "avg_hr": lap.get("avg_heart_rate"),
            "max_hr": lap.get("max_heart_rate"),
            "avg_cadence": lap.get("avg_running_cadence", lap.get("avg_cadence")),
            "avg_power": lap.get("avg_power"),
            "ascent_m": lap.get("total_ascent"),
            "intensity": str(lap["intensity"]) if lap.get("intensity") is not None else None,
            **pace_fields(speed),
        })
    return out


def distance_splits(fit: FitActivity, unit: str = "km") -> list[dict[str, Any]]:
    """Even splits (every km or mile) computed from the record stream."""
    step = 1000.0 if unit == "km" else MILE_M
    recs = [r for r in fit.records if r.get("distance") is not None]
    if len(recs) < 2:
        return []
    splits = []
    seg_start = recs[0]
    next_mark = (recs[0]["distance"] // step + 1) * step
    hrs: list[float] = []
    for r in recs[1:]:
        if r.get("heart_rate") is not None:
            hrs.append(r["heart_rate"])
        if r["distance"] >= next_mark or r is recs[-1]:
            dist = r["distance"] - seg_start["distance"]
            dur = _secs(seg_start["timestamp"], r["timestamp"])
            if dist > 0 and dur > 0:
                splits.append({
                    "split": len(splits) + 1,
                    "distance_m": round(dist, 1),
                    "duration": fmt_duration(dur),
                    "avg_hr": round(_mean(hrs)) if hrs else None,
                    "partial": r is recs[-1] and r["distance"] < next_mark,
                    **pace_fields(dist / dur),
                })
            seg_start, hrs = r, []
            next_mark += step
    return splits


# ---- heart-rate zones -----------------------------------------------------------------------
def zones_from_max_hr(max_hr: int) -> list[int]:
    """Fallback zone floors (Z1..Z5) at 50/60/70/80/90% of max HR."""
    return [round(max_hr * p) for p in (0.5, 0.6, 0.7, 0.8, 0.9)]


def time_in_zones(fit: FitActivity, zone_floors: list[int]) -> dict[str, Any]:
    """Seconds and % of moving time in each zone. zone_floors = [Z1, Z2, Z3, Z4, Z5] lower bounds in bpm."""
    floors = sorted(zone_floors)
    totals = [0.0] * (len(floors) + 1)  # index 0 = below Z1
    recs = [r for r in fit.records if r.get("heart_rate") is not None]
    for a, b in zip(recs, recs[1:]):
        dt = _secs(a["timestamp"], b["timestamp"])
        if dt <= 0 or dt > 30:  # skip pauses / gaps
            continue
        hr = a["heart_rate"]
        zone = sum(1 for f in floors if hr >= f)
        totals[zone] += dt
    total = sum(totals) or 1.0
    labels = ["below Z1"] + [f"Z{i}" for i in range(1, len(floors) + 1)]
    return {
        "zone_floors_bpm": dict(zip(labels[1:], floors)),
        "zones": [
            {"zone": label, "seconds": round(t), "time": fmt_duration(t), "percent": round(100 * t / total, 1)}
            for label, t in zip(labels, totals)
        ],
    }


# ---- aerobic decoupling ------------------------------------------------------------------------
def decoupling(fit: FitActivity, skip_warmup_s: int = 600) -> dict[str, Any]:
    """Cardiac drift: how much output per heartbeat falls from the first half to the second.

    Efficiency = speed (or power) / heart rate for each half of the steady part of the
    session (warm-up skipped). Under 5% on a long steady run is usually read as good
    aerobic durability; above that, fatigue, heat or dehydration are pulling HR up.
    """
    recs = [r for r in fit.records if r.get("heart_rate") and (_speed(r) or r.get("power"))]
    if len(recs) < 20:
        return {"available": False, "reason": "not enough heart-rate + speed/power samples"}
    t0 = recs[0]["timestamp"]
    steady = [r for r in recs if _secs(t0, r["timestamp"]) >= skip_warmup_s] or recs
    if _secs(steady[0]["timestamp"], steady[-1]["timestamp"]) < 1200:
        return {"available": False, "reason": "needs at least ~20 minutes after the warm-up"}
    mid = steady[0]["timestamp"] + (steady[-1]["timestamp"] - steady[0]["timestamp"]) / 2
    halves = [[r for r in steady if r["timestamp"] < mid], [r for r in steady if r["timestamp"] >= mid]]

    def efficiency(rs: list[dict], key: str) -> tuple[float | None, float | None, float | None]:
        out = [(_speed(r) if key == "speed" else r.get("power")) for r in rs]
        pairs = [(o, r["heart_rate"]) for o, r in zip(out, rs) if o]
        if not pairs:
            return None, None, None
        avg_o = _mean([p[0] for p in pairs])
        avg_hr = _mean([p[1] for p in pairs])
        return avg_o / avg_hr, avg_o, avg_hr

    result: dict[str, Any] = {"available": True, "warmup_skipped_s": skip_warmup_s}
    for key in ("speed", "power"):
        (e1, o1, h1), (e2, o2, h2) = efficiency(halves[0], key), efficiency(halves[1], key)
        if e1 and e2:
            pct = round((e1 - e2) / e1 * 100, 1)
            entry = {"decoupling_percent": pct, "first_half_avg_hr": round(h1), "second_half_avg_hr": round(h2)}
            if key == "speed":
                entry |= {"first_half": pace_fields(o1), "second_half": pace_fields(o2)}
            else:
                entry |= {"first_half_avg_power": round(o1), "second_half_avg_power": round(o2)}
            entry["read"] = "good aerobic durability" if pct < 5 else "notable drift" if pct < 10 else "large drift"
            result[f"{key}_hr"] = entry
    return result


# ---- best efforts ----------------------------------------------------------------------------
def best_efforts(fit: FitActivity) -> dict[str, Any]:
    """Fastest time for standard distances, and best average power for standard windows."""
    recs = [r for r in fit.records if r.get("distance") is not None]
    efforts = []
    if len(recs) >= 2:
        total = recs[-1]["distance"] - recs[0]["distance"]
        for label, target in BEST_EFFORT_DISTANCES.items():
            if target > total + 1:
                continue
            best, j = None, 0
            for i in range(len(recs)):
                while j < len(recs) and recs[j]["distance"] - recs[i]["distance"] < target:
                    j += 1
                if j >= len(recs):
                    break
                dt = _secs(recs[i]["timestamp"], recs[j]["timestamp"])
                if best is None or dt < best[0]:
                    best = (dt, recs[i]["timestamp"])
            if best:
                efforts.append({"distance": label, "time": fmt_duration(best[0]), "seconds": round(best[0]),
                                "started_at": best[1].isoformat(), **pace_fields(target / best[0])})
    power = []
    precs = [r for r in fit.records if r.get("power") is not None]
    if len(precs) >= 60:
        for label, window in BEST_POWER_WINDOWS.items():
            best, j, acc = None, 0, 0.0
            for i in range(len(precs)):
                while j < len(precs) and _secs(precs[i]["timestamp"], precs[j]["timestamp"]) < window:
                    acc += precs[j]["power"]
                    j += 1
                if j >= len(precs):
                    break
                avg = acc / (j - i)
                if best is None or avg > best:
                    best = avg
                acc -= precs[i]["power"]
            if best:
                power.append({"window": label, "avg_power_w": round(best)})
    return {"distance_efforts": efforts, "power_efforts": power}


def overview(fit: FitActivity) -> dict[str, Any]:
    recs = fit.records
    if not recs:
        return {"records": 0}
    hrs = [r["heart_rate"] for r in recs if r.get("heart_rate")]
    dist = next((r["distance"] for r in reversed(recs) if r.get("distance") is not None), None)
    dur = _secs(recs[0]["timestamp"], recs[-1]["timestamp"])
    s = fit.sessions[0] if fit.sessions else {}
    moving = s.get("total_timer_time") or dur
    return {
        "sport": fit.sport,
        "sub_sport": str(s["sub_sport"]) if s.get("sub_sport") is not None else None,
        "start": recs[0]["timestamp"].isoformat(),
        "elapsed": fmt_duration(dur),
        "moving": fmt_duration(moving),
        "distance_m": round(dist, 1) if dist is not None else None,
        "avg_hr": round(_mean(hrs)) if hrs else None,
        "max_hr": max(hrs) if hrs else None,
        "records": len(recs),
        "laps": len(fit.laps),
        **pace_fields(dist / moving if dist and moving else None),
    }
