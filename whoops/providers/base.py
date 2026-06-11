"""Provider base classes and the local HR cache.

Cache layout: data/hr_cache/<provider>/YYYY-MM-DD.json
  {"date": "2026-06-08", "provider": "whoop",
   "samples": [[epoch_minute, bpm], ...]}

Per-minute resolution is the common denominator across providers;
finer-grained sources (Fitbit 1-sec, WHOOP 6-sec, Apple workouts) are
averaged into minute buckets on import.
"""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from pathlib import Path

from ..config import HR_CACHE_DIR
from ..models import HRSeries


class HRProvider:
    """Subclass and implement fetch_day() (API) or import_file() (export)."""

    name = "base"

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.pcfg = cfg.get("providers", {}).get(self.name, {})

    def auth(self) -> None:
        raise SystemExit(f"{self.name}: no auth step needed")

    def fetch_day(self, day: date) -> list[tuple[int, float]]:
        """Return [(epoch_minute, bpm), ...] for one local calendar day."""
        raise SystemExit(f"{self.name}: API sync not supported — use 'import' instead")

    def import_file(self, path: Path) -> dict[str, list[tuple[int, float]]]:
        """Parse an export file, return {iso_date: [(epoch_minute, bpm), ...]}."""
        raise SystemExit(f"{self.name}: file import not supported — use 'sync' instead")

    # -- shared helpers ------------------------------------------------

    def day_bounds(self, day: date) -> tuple[datetime, datetime]:
        from ..config import tzinfo

        tz = tzinfo(self.cfg)
        start = datetime.combine(day, time.min, tzinfo=tz)
        return start, start + timedelta(days=1)


def bucket_minutes(samples: list[tuple[float, float]]) -> list[tuple[int, float]]:
    """Average arbitrary (epoch_seconds, bpm) samples into minute buckets."""
    acc: dict[int, list[float]] = {}
    for ts, bpm in samples:
        if bpm is None or bpm <= 0:
            continue
        acc.setdefault(int(ts // 60), []).append(float(bpm))
    return sorted((m, sum(v) / len(v)) for m, v in acc.items())


# -- cache ------------------------------------------------------------


def cache_path(provider: str, day_iso: str) -> Path:
    return HR_CACHE_DIR / provider / f"{day_iso}.json"


def save_day(provider: str, day_iso: str, samples: list[tuple[int, float]]) -> Path:
    path = cache_path(provider, day_iso)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "date": day_iso,
                "provider": provider,
                "samples": [[m, round(b, 2)] for m, b in samples],
            }
        )
    )
    return path


def load_range(provider: str | None, start: date, end: date, tz=None) -> HRSeries:
    """Merge cached days in [start, end] into one HRSeries.

    provider=None merges every provider subdirectory. When two providers
    have data for the same minute, the most recently written file wins
    (so a fresh re-sync deterministically overrides older data, regardless
    of provider directory name).
    """
    hr: HRSeries = {}
    if not HR_CACHE_DIR.exists():
        return hr
    dirs = (
        [HR_CACHE_DIR / provider]
        if provider
        else [d for d in sorted(HR_CACHE_DIR.iterdir()) if d.is_dir()]
    )
    day = start
    while day <= end:
        iso = day.isoformat()
        # files sorted oldest-first so the newest write applies last
        files = [d / f"{iso}.json" for d in dirs]
        files = [f for f in files if f.exists()]
        files.sort(key=lambda f: f.stat().st_mtime)
        for f in files:
            data = json.loads(f.read_text())
            for m, b in data.get("samples", []):
                hr[int(m)] = float(b)
        day += timedelta(days=1)
    return hr
