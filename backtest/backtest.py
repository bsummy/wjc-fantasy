"""Compare scoring rule sets on the 2023-2025 WJCs (TSN data cached in backtest/data).

For each ruleset it reports, averaged over the seasons:
  best-pick F/D/G   points of the single best player at each position (slot parity)
  corr w/ wins      rank correlation between a country's best pick and its goalies' wins
                    (how much "pick from a strong country" matters)
  strong3-weak3     best-pick points of the 3 countries with most wins minus the 3 with fewest
"""
import json
import os
import statistics as st

HERE = os.path.dirname(__file__)
SEASONS = (2023, 2024, 2025)


def n(d, k):
    return float(d.get(k) or 0)


def rank(v):
    o = sorted(range(len(v)), key=lambda i: v[i])
    r = [0] * len(v)
    for k, i in enumerate(o):
        r[i] = k
    return r


def spearman(a, b):
    ra, rb = rank(a), rank(b)
    m = (len(a) - 1) / 2
    num = sum((x - m) * (y - m) for x, y in zip(ra, rb))
    return num / sum((x - m) ** 2 for x in ra)


def load(season):
    def f(kind):
        with open(os.path.join(HERE, "data", f"{season}-{kind}.json")) as fh:
            return [x["stats"] for x in json.load(fh)]
    return f("skater"), f("goaltender")


# name: (F goal, F assist, D goal, D assist, goalie fn, adjust skaters for team offense)
def last_year(g):
    return 0.15 * n(g, "saves") + 5 * n(g, "wins") + 5 * n(g, "shutouts") - 3 * n(g, "losses") + 50 * n(g, "goals")


def per_shot(per_shot=0.3, per_ga=3.0, so=3.0, w=0.0):
    return lambda g: per_shot * n(g, "shotsAgainst") - per_ga * n(g, "goalsAgainst") + so * n(g, "shutouts") + w * n(g, "wins")


RULESETS = {
    "last year": (1.5, 1, 3, 2, last_year, False),
    "D nerf only": (1.5, 1, 2, 1.5, last_year, False),
    "D nerf + goalie per-shot (PROPOSED)": (1.5, 1, 2, 1.5, per_shot(), False),
    "  ...plus 1/win": (1.5, 1, 2, 1.5, per_shot(w=1), False),
    "  ...goalie x1.33": (1.5, 1, 2, 1.5, per_shot(0.4, 4, 4), False),
    "chosen + team-offense adjust": (1.5, 1, 2, 1.5, per_shot(), True),
}


def evaluate(rs):
    fg, fa, dg, da, gfn, adj = rs
    rows = []
    for season in SEASONS:
        sk, gl = load(season)
        countries = sorted({p["competitor-seo-identifier"] for p in sk})
        gfpg = {}
        for c in countries:
            ps = [p for p in sk if p["competitor-seo-identifier"] == c]
            gfpg[c] = sum(n(p, "goals") for p in ps) / max(n(p, "gamesPlayed") for p in ps)
        lg = st.mean(gfpg.values())
        bf, bd, bg, wins = [], [], [], []
        for c in countries:
            k = lg / gfpg[c] if adj else 1
            ps = [p for p in sk if p["competitor-seo-identifier"] == c]
            bf.append(max(k * (fg * n(p, "goals") + fa * n(p, "assists")) for p in ps if p["position"] != "D"))
            bd.append(max(k * (dg * n(p, "goals") + da * n(p, "assists")) for p in ps if p["position"] == "D"))
            gs = [g for g in gl if g["competitor-seo-identifier"] == c]
            bg.append(sum(gfn(g) for g in gs))
            wins.append(sum(n(g, "wins") for g in gs) + 0.01 * gfpg[c])
        order = sorted(range(len(countries)), key=lambda i: wins[i])
        gap = lambda v: st.mean(v[i] for i in order[-3:]) - st.mean(v[i] for i in order[:3])
        rows.append((max(bf), max(bd), max(bg), spearman(bf, wins), spearman(bd, wins), spearman(bg, wins), gap(bf), gap(bd), gap(bg)))
    return [st.mean(r[i] for r in rows) for i in range(9)]


if __name__ == "__main__":
    print(f"{'ruleset':36}{'best pick F  D  G':>20}{'corr w/ wins F  D  G':>24}{'strong3-weak3 F  D  G':>26}")
    for name, rs in RULESETS.items():
        m = evaluate(rs)
        print(f"{name:36}{m[0]:8.1f}{m[1]:5.1f}{m[2]:5.1f}{m[3]:11.2f}{m[4]:5.2f}{m[5]:5.2f}{m[6]:12.1f}{m[7]:5.1f}{m[8]:5.1f}")
