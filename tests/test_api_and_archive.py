from datetime import date, timedelta

import pytest
from garmin_athlete_mcp.demo import TODAY, FakeClient

from garmin_athlete_mcp.api import GarminApi, _merge, as_date, chunk_range
from garmin_athlete_mcp.archive import Archive


def test_chunk_range_respects_limit():
    chunks = list(chunk_range(date(2026, 1, 1), date(2026, 3, 1), 28))
    assert chunks[0] == (date(2026, 1, 1), date(2026, 1, 28))
    assert all((e - s).days < 28 for s, e in chunks)
    assert chunks[-1][1] == date(2026, 3, 1)
    assert sum((e - s).days + 1 for s, e in chunks) == 60


def test_chunk_range_rejects_backwards():
    with pytest.raises(ValueError):
        list(chunk_range(date(2026, 2, 1), date(2026, 1, 1), 7))


def test_merge_lists_and_dict_lists():
    assert _merge([[1], [2, 3]]) == [1, 2, 3]
    assert _merge([{"data": [1], "k": 1}, {"data": [2]}]) == {"data": [1, 2], "k": 1}
    assert _merge([None, {"a": 1}]) == {"a": 1}


def test_as_date_validation():
    assert as_date("2026-12-04") == date(2026, 12, 4)
    assert as_date(None, date(2026, 1, 1)) == date(2026, 1, 1)
    with pytest.raises(ValueError):
        as_date("04/12/2026")


def test_ranged_splits_requests():
    fake = FakeClient()
    api = GarminApi(client=fake)
    out = api.ranged("sleep_summaries", TODAY - timedelta(days=59), TODAY, lambda c, s, e: c.get_daily_sleep_summaries(s, e))
    assert len(out) == 60
    assert len([c for c in fake.calls if c[0] == "sleep"]) == 2  # 31-day limit


def test_activities_pagination():
    api = GarminApi(client=FakeClient())
    acts = api.activities_between(TODAY - timedelta(days=99), TODAY, page=25)
    assert len(acts) == len({a["activityId"] for a in acts})
    assert len(acts) > 25  # needed several pages


def test_download_unzips_fit():
    fake = FakeClient()
    data = GarminApi(client=fake).download_fit(1234)
    assert data == fake.fit_bytes


def test_archive_fetches_past_days_once(tmp_path, monkeypatch):
    import garmin_athlete_mcp.archive as archive_mod
    monkeypatch.setattr(archive_mod, "RECENT_REFRESH_SECONDS", -1)  # treat recent days as always stale
    fake = FakeClient()
    arc = Archive(tmp_path / "a.db", GarminApi(client=fake), today=lambda: TODAY)
    start = TODAY - timedelta(days=40)
    first = arc.daily("hrv", start, TODAY)
    assert len(first) == 41
    n_calls = len([c for c in fake.calls if c[0] == "hrv"])
    arc.daily("hrv", start, TODAY)
    refetched = [c for c in fake.calls if c[0] == "hrv"][n_calls:]
    # only the last REFRESH_RECENT_DAYS are fetched again
    assert len(refetched) == 1 and refetched[0][1] == TODAY - timedelta(days=1)


def test_archive_activities_and_stats(tmp_path):
    arc = Archive(tmp_path / "a.db", GarminApi(client=FakeClient()), today=lambda: TODAY)
    acts = arc.activities(TODAY - timedelta(days=13), TODAY)
    assert len(acts) == 12  # two Mondays off
    assert arc.activities(TODAY - timedelta(days=13), TODAY, "cycling", fetch=False) == []
    assert arc.stats()["activities"]["count"] == 12


def test_archive_never_fetches_future(tmp_path):
    fake = FakeClient()
    arc = Archive(tmp_path / "a.db", GarminApi(client=fake), today=lambda: TODAY)
    arc.daily("summary", TODAY + timedelta(days=1), TODAY + timedelta(days=5))
    assert not [c for c in fake.calls if c[0] == "summary"]


def test_recent_days_not_refetched_within_five_minutes(tmp_path):
    fake = FakeClient()
    arc = Archive(tmp_path / "a.db", GarminApi(client=fake), today=lambda: TODAY)
    arc.daily("hrv", TODAY - timedelta(days=3), TODAY)
    n = len(fake.calls)
    arc.daily("hrv", TODAY - timedelta(days=3), TODAY)
    assert len(fake.calls) == n


def test_parent_type_includes_children():
    from garmin_athlete_mcp.archive import type_matches
    assert type_matches("treadmill_running", "running")
    assert type_matches("trail_running", "running")
    assert not type_matches("walking", "running")
    assert type_matches("treadmill_running", "treadmill_running")
    assert not type_matches(None, "running")
