"""ANSI terminal report: daily wear, meeting stress table, per-person table."""

from __future__ import annotations

import os
import sys

from ..models import MeetingScore, PersonScore

RESET = "\x1b[0m"
BOLD = "\x1b[1m"
DIM = "\x1b[2m"
RED = "\x1b[31m"
GREEN = "\x1b[32m"
YELLOW = "\x1b[33m"
CYAN = "\x1b[36m"
GRAY = "\x1b[90m"


def _use_color(force: bool | None = None) -> bool:
    if force is not None:
        return force
    if os.environ.get("NO_COLOR"):
        return False
    return sys.stdout.isatty()


class Painter:
    def __init__(self, force_color: bool | None = None):
        self.on = _use_color(force_color)

    def c(self, code: str, text: str) -> str:
        return f"{code}{text}{RESET}" if self.on else text

    def dbpm_color(self, v: float) -> str:
        if v >= 5.0:
            return RED
        if v >= 0.5:
            return YELLOW
        if v <= -0.5:
            return GREEN
        return ""


def _bar(effect: float, max_abs: float, width: int = 8) -> tuple[str, str]:
    """Return (left, right) bar halves for a value centered at zero."""
    if max_abs < 1e-9:
        return " " * width, " " * width
    n = max(0, min(width, round(abs(effect) / max_abs * width)))
    if effect >= 0:
        return " " * width, "█" * n + " " * (width - n)
    return " " * (width - n) + "█" * n, " " * width


def render(
    wear: list[tuple[str, int]],
    meetings_total: int,
    attendees_total: int,
    scores: list[MeetingScore],
    skipped: list,
    people: list[PersonScore],
    lam: float,
    partial_threshold: float = 0.9,
    force_color: bool | None = None,
    source: str = "whoops",
) -> str:
    p = Painter(force_color)
    out: list[str] = []

    for day, pts in wear:
        flag = ""
        if pts < partial_threshold * 1440:
            flag = "   " + p.c(YELLOW, "partial wear")
        out.append(f"  {p.c(GRAY, day)}   {pts:>5,} pts{flag}")
    total_pts = sum(n for _, n in wear)
    out.append(f"{p.c(CYAN, '[' + source + ']')} {total_pts:,} HR points")
    out.append("")
    out.append(
        f"{p.c(CYAN, '[cal]')}   {meetings_total} meetings, {attendees_total} attendees"
    )
    out.append("")

    out.append(
        p.c(BOLD, "MEETING STRESS") + "   " + p.c(GRAY, "mean HR over surrounding baseline")
    )
    out.append(p.c(GRAY, "─" * 100))
    out.append(
        p.c(GRAY, f"{'dbpm':>7} {'z':>6} {'elev':>5}  {'meeting':<28} attendees")
    )
    for s in scores:
        col = p.dbpm_color(s.dbpm)
        dbpm = f"{s.dbpm:+.1f}"
        att = ", ".join(s.meeting.attendees)
        out.append(
            f"{p.c(col, f'{dbpm:>7}')} {s.z:>6.2f} {s.elev_pct:>4.0%}  "
            f"{s.meeting.title[:28]:<28} {p.c(GRAY, att)}"
        )
    if skipped:
        out.append(
            p.c(GRAY, f"  ({len(skipped)} meetings skipped: insufficient HR/baseline data)")
        )
    out.append("")

    out.append(
        p.c(BOLD, "PER-PERSON")
        + "   "
        + p.c(GRAY, f"ranked by ridge marginal effect (bpm), lambda={lam:g}")
    )
    out.append(p.c(GRAY, "─" * 100))
    out.append(
        p.c(
            GRAY,
            f"{'attendee':<16} {'n':>3} {'naive':>7} {'ridge':>7} {'rel':>4}"
            f"   {'calming':>8} 0 {'stress':<8}",
        )
    )
    max_abs = max((abs(ps.ridge) for ps in people), default=0.0)
    for ps in people:
        col = p.dbpm_color(ps.ridge)
        left, right = _bar(ps.ridge, max_abs)
        left_c = p.c(GREEN, left) if ps.ridge < 0 else left
        right_c = p.c(RED, right) if ps.ridge >= 0 else right
        out.append(
            f"{p.c(BOLD, f'{ps.attendee:<16}')} {ps.n_meetings:>3} {ps.naive:>7.2f} "
            f"{p.c(col, f'{ps.ridge:>7.2f}')} {ps.reliability:>4}"
            f"   {left_c}│{right_c}   {p.c(GRAY, ps.label)}"
        )
    return "\n".join(out)
