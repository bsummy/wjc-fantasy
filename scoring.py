"""Scoring rules for the WJC fantasy game (v2, 2026). Backtested in backtest/backtest.py."""

# Forwards: goals, assists. Defense: goals, assists.
F_GOAL, F_ASSIST = 1.5, 1.0
D_GOAL, D_ASSIST = 2.0, 1.5
# Goalies are scored per shot faced above a .900 save rate, so a busy goalie on a
# weak team gets no edge: 3 * (saves - 0.9 * shots) = 0.3/shot faced - 3/goal against.
G_PER_SHOT, G_PER_GOAL_AGAINST = 0.3, 3.0
G_SHUTOUT = 3.0
G_GOAL = 50.0

# Podium prediction: points per medalist picked, plus a bonus when it is in the exact spot.
PODIUM_PER_MEDALIST = 5
PODIUM_EXACT_BONUS = 3
MVP_BONUS = 10
SPENGLER_BONUS = 5

RULES_TEXT = [
    "Forwards: 1.5 per goal, 1 per assist",
    "Defense: 2 per goal, 1.5 per assist",
    "Goalies: +0.3 per shot faced, -3 per goal against, +3 per shutout, +50 per goal scored",
    "Podium prediction: 5 per medalist you picked, +3 more if in the exact spot",
    "Tournament MVP pick: +10 if you name the IIHF tournament MVP",
    "Spengler Cup winner pick: +5",
]


def score_podium(pred, result):
    """pred/result: {"gold": country, "silver": ..., "bronze": ...}"""
    medalists = {result.get(m) for m in ("gold", "silver", "bronze")} - {None}
    total = 0
    for medal, country in pred.items():
        if country in medalists:
            total += PODIUM_PER_MEDALIST
            if result.get(medal) == country:
                total += PODIUM_EXACT_BONUS
    return total


def _n(stats, key):
    try:
        return float(stats.get(key) or 0)
    except ValueError:
        return 0.0


def score_skater(stats):
    g, a = _n(stats, "goals"), _n(stats, "assists")
    if stats["position"] in ("D", "LD", "RD"):
        return D_GOAL * g + D_ASSIST * a, "D"
    return F_GOAL * g + F_ASSIST * a, "F"


def score_goalie(stats):
    return (
        G_PER_SHOT * _n(stats, "shotsAgainst")
        - G_PER_GOAL_AGAINST * _n(stats, "goalsAgainst")
        + G_SHUTOUT * _n(stats, "shutouts")
        + G_GOAL * _n(stats, "goals")
    )
