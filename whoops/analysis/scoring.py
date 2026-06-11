"""Per-person attribution: naive means + ridge marginal effects."""

from __future__ import annotations

from ..models import MeetingScore, PersonScore
from .ridge import ridge_with_loocv


def _label(effect: float, reliability: str, rank_top: bool) -> str:
    if reliability == "low":
        return "thin data"
    if effect >= 4.0:
        return "prime suspect" if rank_top else "strong stressor"
    if effect >= 1.8:
        return "mild stressor"
    if effect >= 0.5:
        return "slightly raises HR"
    if effect > -0.5:
        return "neutral"
    return "calming"


def score_people(
    scores: list[MeetingScore],
    lambdas: list[float],
    min_meetings: int = 1,
) -> tuple[list[PersonScore], float]:
    """Fit attendee model over scored meetings.

    Returns (person_scores ranked by ridge effect desc, chosen_lambda).
    """
    people = sorted({a for s in scores for a in s.meeting.attendees})
    if not people or len(scores) < 3:
        return [], 0.0

    x = [[1.0 if p in s.meeting.attendees else 0.0 for p in people] for s in scores]
    y = [s.dbpm for s in scores]
    try:
        beta, lam = ridge_with_loocv(x, y, lambdas)
        effects: dict[str, float] | None = dict(zip(people, beta[1:]))
    except ValueError:
        # singular design (e.g. ridge_lambdas=[0] with collinear attendees)
        # — degrade to naive effects so a leaderboard still prints.
        effects, lam = None, 0.0

    out: list[PersonScore] = []
    overall = sum(y) / len(y)
    for p in people:
        attended = [s.dbpm for s in scores if p in s.meeting.attendees]
        n = len(attended)
        if n < min_meetings:
            continue
        naive = sum(attended) / n - overall
        rel = "high" if n >= 5 else ("med" if n >= 3 else "low")
        out.append(
            PersonScore(
                attendee=p,
                n_meetings=n,
                naive=naive,
                ridge=effects[p] if effects is not None else naive,
                reliability=rel,
                label="",
            )
        )

    out.sort(key=lambda s: s.ridge, reverse=True)
    for i, ps in enumerate(out):
        ps.label = _label(ps.ridge, ps.reliability, rank_top=(i == 0))
    return out, lam
