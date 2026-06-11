"""Heart-rate provider registry.

API providers implement fetch_day(); file providers implement
import_file(). Both deliver per-minute HR into the local cache via
store.save_day().
"""

from __future__ import annotations


def get_provider(name: str, cfg: dict):
    if name == "whoop":
        from .whoop import WhoopProvider
        return WhoopProvider(cfg)
    if name == "fitbit":
        from .fitbit import FitbitProvider
        return FitbitProvider(cfg)
    if name == "garmin":
        from .garmin import GarminProvider
        return GarminProvider(cfg)
    if name == "apple_health":
        from .apple_health import AppleHealthProvider
        return AppleHealthProvider(cfg)
    if name == "google":
        from .google_health import GoogleHealthProvider
        return GoogleHealthProvider(cfg)
    if name == "synthetic":
        from .synthetic import SyntheticProvider
        return SyntheticProvider(cfg)
    raise SystemExit(
        f"unknown provider '{name}' — available: whoop, fitbit, garmin, "
        "apple_health, google, synthetic"
    )
