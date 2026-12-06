"""Demo mode: a deterministic stand-in for Garmin's Personal API.

Responses are shaped like the real ones (field names from Garmin's OpenAPI reference),
with a synthetic FIT file for activity analysis. Used by the tests, the evals, and
`garmin-athlete-mcp --demo` so you can try the server without a Garmin key.
"""

from __future__ import annotations

import io
import math
import zipfile
from datetime import date, datetime, timedelta, timezone

from garmin_fit_sdk import Encoder, Profile

TODAY = date(2026, 12, 4)
FIRST_ACTIVITY_ID = 1000


def _days(start, end):
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


def _iso(v) -> date:
    return v if isinstance(v, date) else date.fromisoformat(v)


def make_fit(
    minutes: int = 60,
    speed_mps: float = 3.333,
    hr_start: int = 140,
    hr_end: int = 150,
    fast_segment: tuple[int, int, float] | None = (1800, 250, 4.0),
    power: bool = False,
) -> bytes:
    """A steady treadmill-style run: HR drifts from hr_start to hr_end; optional fast segment
    (start_s, length_s, speed) to create a clear best 1k. Auto-laps every 1000 m."""
    t0 = datetime(2026, 12, 1, 7, 0, 0, tzinfo=timezone.utc)
    enc = Encoder()
    enc.write_mesg({"mesg_num": Profile["mesg_num"]["FILE_ID"], "manufacturer": "development", "product": 1,
                    "time_created": t0, "type": "activity"})
    n = minutes * 60
    dist = 0.0
    lap_start_i, lap_start_d, lap_hrs = 0, 0.0, []
    laps = []
    for i in range(n + 1):
        frac = i / n
        hr = round(hr_start + (hr_end - hr_start) * frac)
        v = speed_mps
        if fast_segment and fast_segment[0] <= i < fast_segment[0] + fast_segment[1]:
            v = fast_segment[2]
        if i > 0:
            dist += v
        rec = {"mesg_num": Profile["mesg_num"]["RECORD"], "timestamp": t0 + timedelta(seconds=i),
               "heart_rate": hr, "distance": dist, "enhanced_speed": v, "speed": v}
        if power:
            rec["power"] = 250 + (60 if fast_segment and fast_segment[0] <= i < fast_segment[0] + fast_segment[1] else 0)
        enc.write_mesg(rec)
        lap_hrs.append(hr)
        if dist - lap_start_d >= 1000 or i == n:
            dur = i - lap_start_i
            laps.append({"mesg_num": Profile["mesg_num"]["LAP"], "timestamp": t0 + timedelta(seconds=i),
                         "start_time": t0 + timedelta(seconds=lap_start_i), "total_elapsed_time": dur,
                         "total_timer_time": dur, "total_distance": dist - lap_start_d,
                         "avg_heart_rate": round(sum(lap_hrs) / len(lap_hrs)), "max_heart_rate": max(lap_hrs),
                         "enhanced_avg_speed": (dist - lap_start_d) / dur if dur else 0})
            lap_start_i, lap_start_d, lap_hrs = i, dist, []
    for lap in laps:
        enc.write_mesg(lap)
    enc.write_mesg({"mesg_num": Profile["mesg_num"]["SESSION"], "timestamp": t0 + timedelta(seconds=n),
                    "start_time": t0, "sport": "running", "sub_sport": "treadmill", "total_elapsed_time": n,
                    "total_timer_time": n, "total_distance": dist, "num_laps": len(laps)})
    enc.write_mesg({"mesg_num": Profile["mesg_num"]["ACTIVITY"], "timestamp": t0 + timedelta(seconds=n),
                    "num_sessions": 1, "total_timer_time": n})
    return enc.close()


class FakeClient:
    """Implements the official GarminPersonalApiClient methods the server uses."""

    def __init__(self, today: date = TODAY, last_night_hrv: float = 60, last_rhr: float = 45, history_days: int = 120):
        self.today = today
        self.start = today - timedelta(days=history_days)
        self.last_night_hrv = last_night_hrv
        self.last_rhr = last_rhr
        self.calls: list[tuple] = []
        self.fit_bytes = make_fit()

    # deterministic "noise"
    @staticmethod
    def _wobble(d: date, scale: float) -> float:
        return scale * math.sin(d.toordinal() * 1.7)

    def _activity(self, d: date) -> dict | None:
        if d.weekday() == 0 or d < self.start:  # Mondays off
            return None
        long_run = d.weekday() == 6
        dur = 6000 if long_run else 3000
        speed = 3.2 if long_run else 3.35
        return {
            "activityId": FIRST_ACTIVITY_ID + (d - self.start).days,
            "activityName": "Long Run" if long_run else "Treadmill Run",
            "startTimeLocal": f"{d.isoformat()} 07:00:00",
            "activityType": {"typeKey": "running"},
            "distance": dur * speed, "duration": dur, "movingDuration": dur,
            "averageSpeed": speed, "averageHR": 150 if long_run else 145, "maxHR": 165,
            "aerobicTrainingEffect": 3.4, "anaerobicTrainingEffect": 0.8, "vO2MaxValue": 52,
        }

    # ---- endpoints ----
    def get_daily_hrv_summaries(self, s, e):
        self.calls.append(("hrv", s, e))
        out = []
        for d in _days(_iso(s), min(_iso(e), self.today)):
            v = self.last_night_hrv if d == self.today else 60 + self._wobble(d, 4)
            out.append({"calendarDate": d.isoformat(), "lastNightAvg": round(v), "weeklyAvg": 60,
                        "baseline": {"lowUpper": 50, "balancedLow": 54, "balancedUpper": 68}, "status": "BALANCED"})
        return {"hrvSummaries": out, "userProfilePk": 1}

    def get_daily_summaries(self, s, e):
        self.calls.append(("summary", s, e))
        data = []
        for d in _days(_iso(s), min(_iso(e), self.today)):
            rhr = self.last_rhr if d == self.today else 45 + self._wobble(d, 1.5)
            data.append({"calendarDate": d.isoformat(), "heartRate": {"restingValue": round(rhr), "minValue": 40, "maxValue": 160},
                         "stress": {"avgLevel": 25}, "bodyBattery": {"maxValue": 85, "minValue": 20},
                         "movement": {"steps": {"value": 12000, "goal": 10000}}})
        return {"data": data}

    def get_daily_sleep_summaries(self, s, e):
        self.calls.append(("sleep", s, e))
        return [{"calendarDate": d.isoformat(), "sleepTimeSeconds": 27000, "deepSleepSeconds": 5400,
                 "remSleepSeconds": 6000, "awakeCount": 1, "sleepScores": {"overall": {"value": 82}}}
                for d in _days(_iso(s), min(_iso(e), self.today))]

    def get_daily_vo2_max(self, s, e, sport=None):
        return [{"generic": {"calendarDate": d.isoformat(), "vo2MaxPreciseValue": 52.0 + (d - self.start).days * 0.01}}
                for d in _days(_iso(s), min(_iso(e), self.today))]

    def get_heart_rate_zones(self):
        return [{"sport": "RUNNING", "trainingMethod": "HR_RESERVE", "zone1Floor": 112, "zone2Floor": 131,
                 "zone3Floor": 146, "zone4Floor": 160, "zone5Floor": 174, "maxHeartRateUsed": 190,
                 "restingHeartRateUsed": 45}]

    def get(self, path, params=None):
        self.calls.append(("get", path, params))
        if path.startswith("/activitylist-service/activities/search/activities"):
            s = _iso(params.get("startDate", self.start.isoformat()))
            e = _iso(params.get("endDate", self.today.isoformat()))
            acts = [a for d in _days(s, min(e, self.today)) if (a := self._activity(d))]
            # Like Garmin: newest first unless asked otherwise.
            key = {"distance": "distance", "duration": "duration"}.get(params.get("sortBy") or "", "startTimeLocal")
            acts.sort(key=lambda a: a[key], reverse=params.get("sortOrder", "desc") != "asc")
            off, lim = int(params.get("start", 0)), int(params.get("limit", 20))
            return acts[off:off + lim]
        if path.startswith("/usersummary-service/usersummary/daily"):
            return {"calendarDate": params["calendarDate"], "totalSteps": 12000}
        if path.startswith("/weight-service/weight/all/"):
            return {"dateWeightList": [{"weight": 72000}]}
        return {}

    def download_activity(self, activity_id):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(f"{activity_id}_ACTIVITY.fit", self.fit_bytes)
        return buf.getvalue()

    def get_daily_heart_rate(self, d):
        return {"calendarDate": str(d), "restingHeartRate": 45, "heartRateValues": [[i, 60] for i in range(500)]}


def demo_plan(today: date) -> str:
    """A plan file matching the demo data: an A race ~14 weeks out and this week's sessions."""
    race = today + timedelta(days=100)
    lines = ['[athlete]', 'sex = "male"', 'pace_units = "mph"', 'notes = "Demo athlete. Trains mostly on a treadmill."', '',
             '[[races]]', 'name = "Demo City Marathon"', f'date = {race.isoformat()}', 'distance = "marathon"',
             'goal = "sub 3:30"', 'priority = "A"', '']
    # Matches the demo activities: Mondays off, long run on Sundays.
    week = [("rest", "Rest or mobility"), ("tempo", "3 x 2 miles at 8.5 mph, 3 min jog"),
            ("easy", "6 miles at 7.2 mph"), ("intervals", "8 x 800 m at 9.5 mph"), ("easy", "5 miles at 7.0 mph"),
            ("easy", "6 miles at 7.2 mph"), ("long", "16 miles at 7.4 mph")]
    for i in range(-3, 8):
        d = today + timedelta(days=i)
        typ, desc = week[d.weekday()]
        lines += ['[[sessions]]', f'date = {d.isoformat()}', f'type = "{typ}"', f'description = "{desc}"', '']
    return "\n".join(lines)


def _add_remaining_endpoints() -> None:
    """Every other official client method, so every tool works in demo mode."""

    def steps(self, s, e):
        return [{"calendarDate": d.isoformat(), "totalSteps": 12000, "totalDistance": 9200, "stepGoal": 10000}
                for d in _days(_iso(s), min(_iso(e), self.today))]

    def stress(self, s, e):
        return [{"calendarDate": d.isoformat(), "overallStressLevel": 25, "restStressDuration": 36000,
                 "lowStressDuration": 14000, "mediumStressDuration": 4000, "highStressDuration": 600}
                for d in _days(_iso(s), min(_iso(e), self.today))]

    def hydration(self, s, e):
        return [{"calendarDate": d.isoformat(), "valueInML": 2400, "goalInML": 2800, "sweatLossInML": 700}
                for d in _days(_iso(s), min(_iso(e), self.today))]

    def body_battery(self, s, e, chunks=None):
        return [{"date": d.isoformat(), "charged": 62, "drained": 60,
                 "bodyBatteryValuesArray": [[i, 40 + i % 50] for i in range(200)],
                 "bodyBatteryActivityEvent": [{"eventType": "SLEEP", "bodyBatteryImpact": 55}]}
                for d in _days(_iso(s), min(_iso(e), self.today))]

    def sleep(self, d):
        return {"dailySleepDTO": {"calendarDate": str(d), "sleepTimeSeconds": 27000, "deepSleepSeconds": 5400,
                                  "remSleepSeconds": 6000, "lightSleepSeconds": 14400, "awakeSleepSeconds": 1200,
                                  "awakeCount": 1, "avgSleepStress": 14, "sleepScores": {"overall": {"value": 82}}},
                "sleepHeartRate": [[i, 48] for i in range(300)]}

    def hrv(self, d):
        d = _iso(d)
        v = self.last_night_hrv if d == self.today else 60 + self._wobble(d, 4)
        return {"hrvSummary": {"calendarDate": d.isoformat(), "lastNightAvg": round(v), "weeklyAvg": 60, "status": "BALANCED"},
                "hrvReadings": [{"hrvValue": 60, "readingTimeGMT": f"{d}T0{i % 6}:00:00"} for i in range(60)]}

    def weight(self, s, e):
        return {"dailyWeightSummaries": [{"summaryDate": _iso(e).isoformat(), "latestWeight": {"weight": 72000}}],
                "totalAverage": {"weight": 72100}}

    def weight_goals(self, s, e):
        return {"weightGoals": [{"goalValue": 70000}]}

    simple = {
        "get_daily_steps": steps,
        "get_daily_stress": stress,
        "get_daily_hydration": hydration,
        "get_daily_body_battery": body_battery,
        "get_daily_sleep": sleep,
        "get_daily_hrv": hrv,
        "get_weight_measurements": weight,
        "get_effective_weight_goals": weight_goals,
        "get_daily_food_logs": lambda self, d: {},  # demo athlete doesn't log food
        "get_user_profile_settings": lambda self: {"measurementSystem": "metric", "timeZone": "Europe/Dublin"},
        "get_fitness_age": lambda self, d: {"chronologicalAge": 27, "fitnessAge": 21.4, "achievableFitnessAge": 20.0},
        "get_menstrual_cycle_summary": lambda self, d: {},
        "get_menstrual_cycle_day_view": lambda self, d, t: {},
        "get_daily_spo2": lambda self, d: {"calendarDate": str(d), "averageSpO2": 96.0, "lowestSpO2": 90,
                                           "spO2SingleValues": [[i, 96] for i in range(100)]},
        "get_wellness_activity_summaries": lambda self, s, e: [],
        "get_activity_types": lambda self, force_refresh=False: [{"typeKey": "running", "children": ["treadmill_running"]},
                                                                {"typeKey": "cycling"}, {"typeKey": "strength_training"}],
        "get_activity": lambda self, aid: {"activityId": aid, "activityName": "Treadmill Run",
                                           "summaryDTO": {"distance": 10050, "duration": 3000, "averageHR": 145}},
        "get_activity_workouts": lambda self, aid: [],
    }
    for name, fn in simple.items():
        setattr(FakeClient, name, fn)


_add_remaining_endpoints()
