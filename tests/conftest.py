import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from garmin_athlete_mcp.demo import TODAY, FakeClient  # noqa: E402

from garmin_athlete_mcp.api import GarminApi  # noqa: E402
from garmin_athlete_mcp.archive import Archive  # noqa: E402
from garmin_athlete_mcp.service import Service  # noqa: E402


@pytest.fixture
def fake():
    return FakeClient()


@pytest.fixture
def make_service(tmp_path):
    counter = {"n": 0}

    def _make(client=None, plan_text: str | None = None):
        counter["n"] += 1
        base = tmp_path / f"svc{counter['n']}"  # each service gets its own archive
        base.mkdir()
        client = client or FakeClient()
        api = GarminApi(client=client)
        archive = Archive(base / "archive.sqlite3", api, today=lambda: TODAY)
        plan_path = base / "plan.toml"
        if plan_text:
            plan_path.write_text(plan_text)
        fit_dir = base / "fit"
        fit_dir.mkdir(exist_ok=True)
        return Service(api, archive, plan_path, fit_dir, today=lambda: TODAY), client
    return _make
