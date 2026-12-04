"""Thin layer over Garmin's official Personal API client.

Adds what the official client leaves to callers:
- key discovery + token exchange + one automatic retry when a token is rejected
- splitting date ranges that exceed an endpoint's documented limit
- the two endpoints the official client has no wrapper for
- the full set of activity-search filters from Garmin's OpenAPI reference
"""

from __future__ import annotations

import io
import threading
import zipfile
from collections.abc import Callable, Iterator
from datetime import date, timedelta
from typing import Any

from garmin_personal_api.api_keys import resolve_api_key
from garmin_personal_api.auth import PersonalApiAuthenticator
from garmin_personal_api.client import GarminPersonalApiClient
from garmin_personal_api.errors import GarminPersonalApiError, HttpError

JsonValue = Any

# Documented maximum range (days, inclusive) per range endpoint, from Garmin's OpenAPI reference.
RANGE_LIMITS: dict[str, int] = {
    "steps": 28,
    "stress": 28,
    "hydration": 31,
    "sleep_summaries": 31,
    "body_battery": 31,
    "daily_summaries": 365,
    "weight_all": 364,
    # Undocumented in the reference; conservative so requests don't get rejected.
    "hrv_summaries": 31,
    "weight_range": 90,
    "weight_goals": 365,
    "vo2_max": 365,
    "wellness_activities": 31,
}


class GarminAuthError(RuntimeError):
    """No usable key, or Garmin rejected it."""


def as_date(value: str | date | None, default: date | None = None) -> date:
    if value is None:
        if default is None:
            raise ValueError("a date is required")
        return default
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise ValueError(f"dates must be YYYY-MM-DD, got {value!r}") from exc


def chunk_range(start: date, end: date, max_days: int) -> Iterator[tuple[date, date]]:
    """Yield inclusive (start, end) windows no longer than max_days."""
    if end < start:
        raise ValueError(f"end date {end} is before start date {start}")
    cursor = start
    while cursor <= end:
        window_end = min(end, cursor + timedelta(days=max_days - 1))
        yield cursor, window_end
        cursor = window_end + timedelta(days=1)


def _merge(parts: list[JsonValue]) -> JsonValue:
    """Merge chunked responses: concatenate lists, or list-valued keys of dicts."""
    parts = [p for p in parts if p is not None]
    if not parts:
        return None
    if len(parts) == 1:
        return parts[0]
    if all(isinstance(p, list) for p in parts):
        return [item for p in parts for item in p]
    if all(isinstance(p, dict) for p in parts):
        merged: dict[str, Any] = dict(parts[0])
        for p in parts[1:]:
            for key, value in p.items():
                if isinstance(value, list) and isinstance(merged.get(key), list):
                    merged[key] = merged[key] + value
                elif key not in merged:
                    merged[key] = value
        return merged
    return parts


class GarminApi:
    """Lazily authenticated, thread-safe access to the Personal API."""

    def __init__(
        self,
        api_key: str | None = None,
        client_factory: Callable[[str], Any] | None = None,
        client: Any = None,
    ):
        """`client` injects a ready client (tests, or a caller that manages tokens itself)."""
        self._explicit_key = api_key
        self._client_factory = client_factory or (lambda token: GarminPersonalApiClient(token))
        self._client: Any = client
        self._injected = client is not None
        self._lock = threading.Lock()

    # ---- auth -------------------------------------------------------------------------
    def _new_client(self, force_refresh: bool = False) -> Any:
        try:
            key = resolve_api_key(self._explicit_key)
        except GarminPersonalApiError as exc:
            raise GarminAuthError(
                "No Garmin Personal API key found. Create one at "
                "https://connect.garmin.com/app/settings/personalApiToken and run "
                "`garmin-athlete-mcp auth`, or set GARMIN_PERSONAL_API_KEY."
            ) from exc
        try:
            with PersonalApiAuthenticator() as auth:
                token = auth.obtain_token(key, force_refresh=force_refresh)
        except HttpError as exc:
            raise GarminAuthError(
                f"Garmin rejected the Personal API key (HTTP {exc.status_code}). It may have "
                "expired or been deleted: create a new one and run `garmin-athlete-mcp auth`."
            ) from exc
        return self._client_factory(token.access_token)

    def client(self) -> Any:
        with self._lock:
            if self._client is None:
                self._client = self._new_client()
            return self._client

    def call(self, fn: Callable[[Any], JsonValue]) -> JsonValue:
        """Run fn(client); on a 401 refresh the token once and retry."""
        try:
            return fn(self.client())
        except HttpError as exc:
            if exc.status_code != 401 or self._injected:
                raise
            with self._lock:
                self._client = self._new_client(force_refresh=True)
            return fn(self._client)

    def ranged(self, limit_key: str, start: date, end: date, fn: Callable[[Any, date, date], JsonValue]) -> JsonValue:
        parts = [self.call(lambda c, s=s, e=e: fn(c, s, e)) for s, e in chunk_range(start, end, RANGE_LIMITS[limit_key])]
        return _merge(parts)

    # ---- endpoints the official client doesn't wrap -------------------------------------
    def user_summary(self, day: date) -> JsonValue:
        return self.call(lambda c: c.get("/usersummary-service/usersummary/daily", params={"calendarDate": day.isoformat()}))

    def weight_all(self, start: date, end: date) -> JsonValue:
        return self.ranged(
            "weight_all", start, end,
            lambda c, s, e: c.get(f"/weight-service/weight/all/{s.isoformat()}/{e.isoformat()}"),
        )

    def search_activities(self, **filters: Any) -> JsonValue:
        """Activity search with every documented filter (camelCase names, None = unset)."""
        params = {k: (v.isoformat() if isinstance(v, date) else v) for k, v in filters.items() if v is not None}
        params.setdefault("start", 0)
        params.setdefault("limit", 20)
        return self.call(lambda c: c.get("/activitylist-service/activities/search/activities", params=params))

    def activities_between(self, start: date, end: date, activity_type: str | None = None, page: int = 100) -> list[dict]:
        """Every activity in a date range, following pagination."""
        out: list[dict] = []
        offset = 0
        while True:
            batch = self.search_activities(
                start=offset, limit=page, startDate=start, endDate=end, activityType=activity_type,
                sortOrder="asc",
            ) or []
            if isinstance(batch, dict):  # defensive: some list endpoints wrap results
                batch = batch.get("activities") or batch.get("results") or []
            out.extend(batch)
            if len(batch) < page:
                return out
            offset += page

    def download_fit(self, activity_id: int | str) -> bytes:
        """Return the activity's original .fit bytes (Garmin serves a ZIP)."""
        raw = self.call(lambda c: c.download_activity(activity_id))
        if raw[:2] == b"PK":
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                names = [n for n in zf.namelist() if n.lower().endswith(".fit")] or zf.namelist()
                return zf.read(names[0])
        return raw
