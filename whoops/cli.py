"""whoops CLI.

  python3 -m whoops init                          write default config.json
  python3 -m whoops demo [--days 14] [--seed 7]   synthetic end-to-end run
  python3 -m whoops auth <whoop|fitbit|gcal>      OAuth dance, stores tokens
  python3 -m whoops sync --provider whoop --from 2026-06-01 --to 2026-06-10
  python3 -m whoops import --provider apple_health --file export.zip
  python3 -m whoops score --from 2026-06-01 --to 2026-06-10 [--provider whoop]
                          [--calendar my.ics] [--out out/] [--no-color]
  python3 -m whoops providers                     setup status per provider
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from . import __version__
from .config import OUT_DIR, load_config, load_tokens, write_default_config
from .providers import get_provider
from .providers.base import save_day


def _parse_date(s: str) -> date:
    return datetime.strptime(s, "%Y-%m-%d").date()


def _add_range(p: argparse.ArgumentParser) -> None:
    p.add_argument("--from", dest="date_from", type=_parse_date, required=True)
    p.add_argument("--to", dest="date_to", type=_parse_date, required=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="whoops", description=__doc__)
    ap.add_argument("--version", action="version", version=f"whoops {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="write default config.json")

    p_demo = sub.add_parser("demo", help="synthetic data end-to-end run")
    p_demo.add_argument("--days", type=int, default=14)
    p_demo.add_argument("--seed", type=int, default=7)
    p_demo.add_argument("--no-color", action="store_true")

    p_auth = sub.add_parser("auth", help="run OAuth flow for a provider")
    p_auth.add_argument("provider", choices=["whoop", "fitbit", "google", "gcal"])

    p_sync = sub.add_parser("sync", help="pull HR from a provider API into the cache")
    p_sync.add_argument("--provider", required=True)
    _add_range(p_sync)

    p_imp = sub.add_parser("import", help="import an export file into the cache")
    p_imp.add_argument("--provider", required=True,
                       choices=["apple_health", "garmin", "google", "whoop"])
    p_imp.add_argument("--file", required=True)

    p_score = sub.add_parser("score", help="score meetings vs HR baseline")
    _add_range(p_score)
    p_score.add_argument("--provider", default=None,
                         help="restrict to one provider's cache (default: merge all)")
    p_score.add_argument("--calendar", default=None,
                         help="override calendar path (.ics or .json)")
    p_score.add_argument("--out", default=None, help="output dir for CSVs")
    p_score.add_argument("--no-color", action="store_true")

    sub.add_parser("providers", help="show setup status per provider")

    args = ap.parse_args(argv)
    cfg = load_config()

    if args.cmd in ("sync", "score") and args.date_from > args.date_to:
        raise SystemExit("--from must be on or before --to")
    if args.cmd == "demo" and args.days < 1:
        raise SystemExit("--days must be >= 1")

    if args.cmd == "init":
        created = write_default_config()
        print("config.json written" if created else "config.json already exists — not touching it")
        return 0

    if args.cmd == "demo":
        return _cmd_demo(cfg, args)

    if args.cmd == "auth":
        if args.provider == "gcal":
            from .calendars import gcal
            gcal.auth(cfg)
        else:
            get_provider(args.provider, cfg).auth()
        return 0

    if args.cmd == "sync":
        prov = get_provider(args.provider, cfg)
        day = args.date_from
        n = 0
        while day <= args.date_to:
            samples = prov.fetch_day(day)
            if samples:
                save_day(prov.name, day.isoformat(), samples)
                print(f"[{prov.name}] {day}: {len(samples)} minutes")
                n += 1
            else:
                print(f"[{prov.name}] {day}: no data")
            day += timedelta(days=1)
        print(f"cached {n} day(s)")
        return 0

    if args.cmd == "import":
        prov = get_provider(args.provider, cfg)
        days = prov.import_file(Path(args.file))
        for iso, samples in sorted(days.items()):
            save_day(prov.name, iso, samples)
            print(f"[{prov.name}] {iso}: {len(samples)} minutes")
        print(f"cached {len(days)} day(s)")
        return 0

    if args.cmd == "score":
        from .pipeline import run_scoring
        report, _, _ = run_scoring(
            cfg,
            args.date_from,
            args.date_to,
            provider=args.provider,
            calendar_path=args.calendar,
            out_dir=Path(args.out) if args.out else None,
            force_color=False if args.no_color else None,
        )
        print(report)
        out = Path(args.out) if args.out else OUT_DIR
        print(f"\nwrote {out / 'meeting_scores.csv'}, {out / 'person_scores.csv'}")
        return 0

    if args.cmd == "providers":
        return _cmd_providers(cfg)

    return 1


def _cmd_demo(cfg, args) -> int:
    from .pipeline import run_scoring
    from .providers.synthetic import GROUND_TRUTH, SyntheticProvider

    print(f"[demo] generating {args.days} days of synthetic HR + calendar (seed={args.seed})")
    prov = SyntheticProvider(cfg)
    _, first, last = prov.generate(days=args.days, seed=args.seed)

    cfg["calendar"] = {"source": "json", "path": "data/samples/calendar_events.json"}
    from .config import PROJECT_ROOT

    report, _, people = run_scoring(
        cfg,
        first,
        last,
        provider="synthetic",
        calendar_path=str(PROJECT_ROOT / "data/samples/calendar_events.json"),
        force_color=False if args.no_color else None,
        source_label="demo",
    )
    print()
    print(report)
    print(f"\nwrote {OUT_DIR / 'meeting_scores.csv'}, {OUT_DIR / 'person_scores.csv'}")

    truth = sorted(GROUND_TRUTH.items(), key=lambda kv: kv[1], reverse=True)
    print("\n[demo] hidden ground truth this run was generated from:")
    for name, w in truth:
        print(f"    {name:<16} {w:+.1f} bpm")

    rho = _spearman(
        {p.attendee: p.ridge for p in people}, GROUND_TRUTH
    )
    est_rank = [p.attendee for p in people]
    true_rank = [name for name, _ in truth]
    top_ok = est_rank and est_rank[0] == true_rank[0]
    bot_ok = est_rank and est_rank[-1] == true_rank[-1]
    print(
        f"\n[demo] validation — ridge effect vs planted truth: "
        f"Spearman rank correlation = {rho:+.2f} "
        f"(1.0 = perfect ordering)"
    )
    print(
        f"[demo]   top stressor identified: {'yes (' + true_rank[0] + ')' if top_ok else 'no'}; "
        f"most calming identified: {'yes (' + true_rank[-1] + ')' if bot_ok else 'no'}"
    )
    print("[demo]   middle ranks may swap — their true effects differ by <0.5 bpm.")
    return 0


def _spearman(est: dict, truth: dict) -> float:
    names = [n for n in truth if n in est]
    if len(names) < 2:
        return 0.0

    def ranks(values: dict) -> dict:
        order = sorted(names, key=lambda n: values[n])
        return {n: i for i, n in enumerate(order)}

    re, rt = ranks(est), ranks(truth)
    n = len(names)
    d2 = sum((re[k] - rt[k]) ** 2 for k in names)
    return 1.0 - (6.0 * d2) / (n * (n * n - 1))


def _cmd_providers(cfg) -> int:
    tokens = load_tokens()
    rows = [
        ("whoop", "API sync", bool(cfg["providers"]["whoop"].get("client_id")),
         "whoop" in tokens),
        ("fitbit", "API sync", bool(cfg["providers"]["fitbit"].get("client_id")),
         "fitbit" in tokens),
        ("gcal", "calendar", bool(cfg["providers"].get("gcal", {}).get("client_id")),
         "gcal" in tokens),
        ("google", "API sync (Google Health API v4)",
         bool(cfg["providers"].get("google", {}).get("client_id")), "google" in tokens),
        ("garmin", "import (FIT/JSON/TCX export)", True, False),
        ("apple_health", "import (export.zip / Health Auto Export)", True, False),
        ("synthetic", "demo", True, True),
    ]
    print(f"{'provider':<14} {'mode':<38} {'configured':<11} authorized")
    for name, mode, conf, authed in rows:
        print(f"{name:<14} {mode:<38} {'yes' if conf else 'no':<11} "
              f"{'yes' if authed else '-'}")
    print("\nnext steps: fill providers.<name> in config.json, then "
          "'python3 -m whoops auth <name>'")
    return 0


if __name__ == "__main__":
    sys.exit(main())
