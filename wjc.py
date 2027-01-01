#!/usr/bin/env python3
"""Pull live WJC stats from TSN, score every submission, write data.json."""
import csv
import json
import os
import io
import tempfile
import time
import unicodedata
from itertools import combinations
from datetime import datetime, timezone

import requests

import import_form
from scoring import RULES_TEXT, score_goalie, score_podium, score_skater, MVP_BONUS, SPENGLER_BONUS

TSN = "https://stats.sports.bellmedia.ca/sports/hockey/leagues/iihf_juniors/"
SEASON_STATS = TSN + "sortablePlayerSeasonStats/"
SCHEDULE = TSN + "schedule"
BOXSCORE = "https://next-gen.sports.bellmedia.ca/v2/event/hockey/iihf_juniors/{}/boxscore"
# TSN labels a tournament by the year it starts (Dec 2026 - Jan 2027 -> "2026").
_now = datetime.now()
SEASON = os.environ.get("WJC_SEASON") or str(_now.year if _now.month >= 6 else _now.year - 1)
SUBMISSIONS_DIR = os.environ.get("WJC_SUBMISSIONS", "submissions")
OUT = os.environ.get("WJC_OUT", "data.json")
# Rosters stay private until this moment (Dec 26 2026, 12:00 CT). Nothing but an entry count is published before it.
LOCK = datetime.fromisoformat(os.environ.get("WJC_LOCK", "2026-12-26T18:00:00+00:00"))
# Secret: published-to-web CSV of the form's response sheet (GitHub Actions secret, never committed).
RESPONSES_CSV_URL = os.environ.get("RESPONSES_CSV_URL", "")

# Games that don't count for a team (TSN eventIds), with the footnote shown on the site.
DOCKED = {
    "Chris McCorkle": {"games": {314045}, "note": "Docked game 1 of CZE/NOR (Dec 26). Stats from that game don't count for this team."},
}

# Display order and abbreviations for rosters.
COUNTRIES = {
    "canada": "CAN", "united-states": "USA", "sweden": "SWE", "finland": "FIN", "czechia": "CZE",
    "switzerland": "SUI", "germany": "GER", "slovakia": "SVK", "latvia": "LAT", "norway": "NOR",
}

TRANSLIT = str.maketrans({"ø": "o", "æ": "ae", "å": "a", "ł": "l", "ß": "ss", "đ": "d", "ð": "d", "þ": "th"})


def clean(name):
    """Lowercase, strip accents/spaces/punctuation so spellings compare equal."""
    name = unicodedata.normalize("NFD", name.lower().translate(TRANSLIT))
    return "".join(c for c in name if c.isascii() and c.isalnum())


def get(url, **params):
    r = requests.get(url, params={"brand": "tsn", "_": int(time.time()), **params}, timeout=30)
    r.raise_for_status()
    return r.json() if r.content else None


def fetch(kind):
    """Season totals. TSN refreshes these slowly, so they are only used for goalie goals (absent from box scores)."""
    return [p["stats"] for p in get(SEASON_STATS + kind, type="json", seasonType="regularSeason", season=SEASON)]


def fetch_games():
    """Every game that has started, as (game, live box score) pairs."""
    started = []
    games = [g for day in get(SCHEDULE, type="json", season=SEASON) for g in find_games(day)]
    # The schedule leaves out the relegation game; its id sits in a gap in the otherwise consecutive ids.
    ids = {g["eventId"] for g in games}
    for i in sorted(set(range(min(ids), max(ids))) - ids) if ids else []:
        try:
            games += [g for g in find_games(get(f"{TSN}event/{i}", type="json")) if str(g.get("season")) == SEASON]
        except requests.HTTPError:
            pass  # not created yet
    for game in games:
        if game["statusID"] == 1:  # not started
            continue
        # Live games are only filed under globalId; the eventId works once TSN archives the game.
        box = get(BOXSCORE.format(game["globalId"]), lang="en") or get(BOXSCORE.format(game["eventId"]), lang="en")
        if not box:
            print(f"no box score yet for game {game['eventId']}")
            continue
        started.append((game, box))
    return started


def add_up(games):
    """Sum box scores into (skaters, goalies), using the same field names as the season totals."""
    skaters, goalies = {}, {}
    for game, box in games:
        final = game["statusID"] == 4
        for side in ("top", "bottom"):
            country = box[side]["competitor"]["seoIdentifier"]
            cats = box[side].get("playerStatsCategory") or {}
            for p in (cats.get("skater") or {}).get("playersList", []):
                t = total(skaters, p["player"], country)
                for k in ("goals", "assists"):
                    t[k] += int(p["stats"].get(k) or 0)
                t["gamesPlayed"] += 1
                t["live"] = t["live"] or not final  # in the lineup of a game being played now
            # Ice time stays 0 until a game ends, so shots faced also counts as having played.
            played = [p for p in (cats.get("goaltender") or {}).get("playersList", []) if int(p["stats"].get("shotsAgainst") or 0) or (p["stats"].get("timeOnIce") or "").strip("0:")]
            for p in played:
                t = total(goalies, p["player"], country)
                for k in ("shotsAgainst", "saves", "goalsAgainst"):
                    t[k] += int(p["stats"].get(k) or 0)
                t["gamesPlayed"] += 1
                # A shutout counts once the game is over and one goalie played all of it.
                if final and len(played) == 1 and not int(p["stats"].get("goalsAgainst") or 0):
                    t["shutouts"] += 1
    if goalies:
        scored = {(g["competitor-seo-identifier"], clean(g["firstName"] + g["lastName"])): int(g.get("goals") or 0) for g in fetch("goaltender")}
        for g in goalies.values():
            g["goals"] = scored.get((g["competitor-seo-identifier"], clean(g["firstName"] + g["lastName"])), 0)
    return list(skaters.values()), list(goalies.values())


def find_games(node):
    """The schedule nests games at varying depths; a game is any dict with an eventId."""
    if isinstance(node, dict):
        if "eventId" in node:
            return [node]
        node = list(node.values())
    return [g for child in node for g in find_games(child)] if isinstance(node, list) else []


def total(totals, player, country):
    return totals.setdefault(player["playerId"], {
        "firstName": player["firstName"] or "", "lastName": player["lastName"] or "", "position": player["positionShort"],
        "competitor-seo-identifier": country, "gamesPlayed": 0, "goals": 0, "assists": 0,
        "shotsAgainst": 0, "saves": 0, "goalsAgainst": 0, "shutouts": 0, "live": False,
    })


def load_submissions():
    teams = []
    for fn in sorted(os.listdir(SUBMISSIONS_DIR)):
        if not fn.endswith(".csv") or fn == "predictions.csv":
            continue
        team = {"name": os.path.splitext(fn)[0], "skaters": {}, "goalie_country": None}
        with open(os.path.join(SUBMISSIONS_DIR, fn), encoding="utf-8") as f:
            for row in csv.DictReader(f):
                country = row["country"].strip().lower()
                if row["is_goalie"].strip().lower() == "true":
                    team["goalie_country"] = country
                    continue
                key = clean(row["firstName"] + row["lastName"])
                if key in team["skaters"]:
                    print(f"{fn}: duplicate player {key}")
                    continue
                team["skaters"][key] = {
                    "name": f"{row['firstName'].strip()} {row['lastName'].strip()}",
                    "country": country,
                    "score": None,
                    "line": "no games yet",
                    "pos": None,
                    "live": False,
                }
        teams.append(team)
    return teams


def load_podium():
    """predictions.csv (team,gold,silver,bronze) + medals.json ({"gold":..,"silver":..,"bronze":..,"mvp":"First Last","spengler":"HC Davos"}, filled in after the final)."""
    preds, medals = {}, None
    path = os.path.join(SUBMISSIONS_DIR, "predictions.csv")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                preds[row["team"]] = {**{m: row[m].strip().lower() for m in ("gold", "silver", "bronze")}, "mvp": row.get("mvp", "").strip(), "spengler": row.get("spengler", "").strip()}
    if os.path.exists("medals.json"):
        with open("medals.json", encoding="utf-8") as f:
            medals = json.load(f) or None
    return preds, medals


def apply_scores(teams, skaters, goalies):
    by_country_last = {}
    for s in skaters:
        by_country_last.setdefault((s["competitor-seo-identifier"], clean(s["lastName"])), []).append(s)
    by_name = {clean(s["firstName"] + s["lastName"]): s for s in skaters}

    for team in teams:
        for key, p in team["skaters"].items():
            s = by_name.get(key)
            if s is None:  # fall back to same country + last name when it is unambiguous
                lasts = clean(p["name"].split()[-1])
                hits = by_country_last.get((p["country"], lasts), [])
                s = hits[0] if len(hits) == 1 else None
            if s is None:
                continue
            p["score"], p["pos"] = score_skater(s)
            p["score"] = round(p["score"], 2)
            p["live"] = s["live"]
            p["line"] = f"{s.get('goals') or 0} G, {s.get('assists') or 0} A in {s.get('gamesPlayed') or 0} GP"

        c = team["goalie_country"]
        if c:
            gs = [g for g in goalies if g["competitor-seo-identifier"] == c]
            shots = sum(float(g.get("shotsAgainst") or 0) for g in gs)
            saves = sum(float(g.get("saves") or 0) for g in gs)
            team["goalie"] = {
                "name": f"Goalies ({c.replace('-', ' ').title()})",
                "country": c,
                "pos": "G",
                "score": round(sum(score_goalie(g) for g in gs), 2) if gs else None,
                "line": f"{int(saves)} saves / {int(shots)} shots" if gs else "no games yet",
                "live": any(s["live"] for s in skaters if s["competitor-seo-identifier"] == c),
            }


def build(teams, preds, medals):
    out = []
    for t in teams:
        players = list(t["skaters"].values())
        if t.get("goalie"):
            players.append(t["goalie"])
        pred = preds.get(t["name"])
        if pred:
            podium = {m: pred[m] for m in ("gold", "silver", "bronze")}
            pick = " / ".join(f"{m[0].upper()}: {c.replace('-', ' ').title()}" for m, c in podium.items())
            players.append({"name": "Podium prediction", "pos": "", "line": pick, "score": score_podium(podium, medals) if medals and medals.get("gold") else None})
            if pred["mvp"]:
                hit = bool(medals and medals.get("mvp") and clean(medals["mvp"]) == clean(pred["mvp"]))
                players.append({"name": "MVP pick", "pos": "", "line": pred["mvp"], "score": (MVP_BONUS if hit else 0) if medals and medals.get("mvp") else None})
        if pred and pred["spengler"]:
            known = bool(medals and medals.get("spengler"))
            hit = known and clean(medals["spengler"]) == clean(pred["spengler"])
            players.append({"name": "Spengler Cup pick", "pos": "", "line": pred["spengler"], "score": (SPENGLER_BONUS if hit else 0) if known else None})
        # Same country order for every team; bonus picks have no country and go last.
        order = list(COUNTRIES)
        players.sort(key=lambda p: order.index(p["country"]) if p.get("country") in COUNTRIES else len(order))
        for p in players:
            p["abbr"] = COUNTRIES.get(p.get("country"), "")
        out.append({"name": t["name"], "note": DOCKED.get(t["name"], {}).get("note", ""), "score": round(sum(p["score"] or 0 for p in players), 2), "players": players})
    out.sort(key=lambda t: t["score"], reverse=True)
    for i, t in enumerate(out):
        t["rank"] = i + 1
    return out


def best_roster(skaters, goalies, medals=None):
    """The highest-scoring legal roster so far: 5 forwards + 4 defensemen + 1 goalie country, every country once,
    plus every bonus pick that is already decided, made perfectly (exact podium, the MVP, the Spengler winner)."""
    if not skaters:
        return None
    best_f, best_d = {}, {}
    for s in skaters:
        pts, pos = score_skater(s)
        slot = best_d if pos == "D" else best_f
        c = s["competitor-seo-identifier"]
        if c not in slot or pts > slot[c][0]:
            slot[c] = (pts, s)
    g_pts = {c: sum(score_goalie(g) for g in goalies if g["competitor-seo-identifier"] == c) for c in COUNTRIES}
    best = None
    for gc in COUNTRIES:
        rest = [c for c in COUNTRIES if c != gc]
        for ds in combinations(rest, 4):
            fs = [c for c in rest if c not in ds]
            if any(c not in best_f for c in fs) or any(c not in best_d for c in ds):
                continue
            total = g_pts[gc] + sum(best_f[c][0] for c in fs) + sum(best_d[c][0] for c in ds)
            if best is None or total > best[0]:
                best = (total, gc, fs, ds)
    if best is None:
        return None
    total, gc, fs, ds = best
    players = []
    for c, (pts, s) in [(c, best_f[c]) for c in fs] + [(c, best_d[c]) for c in ds]:
        players.append({
            "name": f"{s['firstName']} {s['lastName']}".strip(), "country": c, "pos": score_skater(s)[1],
            "score": round(pts, 2), "live": s["live"],
            "line": f"{s.get('goals') or 0} G, {s.get('assists') or 0} A in {s.get('gamesPlayed') or 0} GP",
        })
    gs = [g for g in goalies if g["competitor-seo-identifier"] == gc]
    players.append({
        "name": f"Goalies ({gc.replace('-', ' ').title()})", "country": gc, "pos": "G", "score": round(g_pts[gc], 2),
        "live": any(s["live"] for s in skaters if s["competitor-seo-identifier"] == gc),
        "line": f"{int(sum(float(g.get('saves') or 0) for g in gs))} saves / {int(sum(float(g.get('shotsAgainst') or 0) for g in gs))} shots",
    })
    order = list(COUNTRIES)
    players.sort(key=lambda p: order.index(p["country"]))
    for p in players:
        p["abbr"] = COUNTRIES[p["country"]]
    # Bonus picks: full marks once decided, pending until then.
    m = medals or {}
    podium = {k: m.get(k) for k in ("gold", "silver", "bronze")}
    decided = bool(m.get("gold"))
    players.append({"name": "Podium prediction", "pos": "", "abbr": "",
                    "line": " / ".join(f"{k[0].upper()}: {c.replace('-', ' ').title()}" for k, c in podium.items()) if decided else "after the medal games",
                    "score": score_podium(podium, podium) if decided else None})
    players.append({"name": "MVP pick", "pos": "", "abbr": "", "line": m.get("mvp") or "after the final",
                    "score": MVP_BONUS if m.get("mvp") else None})
    players.append({"name": "Spengler Cup pick", "pos": "", "abbr": "", "line": m.get("spengler") or "after the final",
                    "score": SPENGLER_BONUS if m.get("spengler") else None})
    total += sum(p["score"] or 0 for p in players[-3:])
    return {"name": "Best possible roster", "score": round(total, 2), "players": players}


def fetch_responses():
    if not RESPONSES_CSV_URL:
        return None
    r = requests.get(RESPONSES_CSV_URL, params={"_": int(time.time())}, timeout=30)
    r.raise_for_status()
    return import_form.latest_rows(csv.DictReader(io.StringIO(r.content.decode("utf-8-sig"))))


if __name__ == "__main__":
    locked = datetime.now(timezone.utc) >= LOCK
    data = {"season": SEASON, "rules": RULES_TEXT, "lock": LOCK.isoformat(), "locked": locked, "teams": []}
    tmp = None
    responses = fetch_responses()
    if responses is not None:
        data["entries"] = len(responses)
        if locked:
            tmp = tempfile.mkdtemp()
            import_form.write_submissions(responses, tmp)
            SUBMISSIONS_DIR = tmp
    if locked:
        teams = load_submissions()
        games = fetch_games()
        skaters, goalies = add_up(games)
        apply_scores([t for t in teams if t["name"] not in DOCKED], skaters, goalies)
        for t in teams:
            if t["name"] in DOCKED:
                apply_scores([t], *add_up([g for g in games if g[0]["eventId"] not in DOCKED[t["name"]]["games"]]))
        for t in teams:
            for p in t["skaters"].values():
                if p["score"] is None and skaters:
                    print(f"{t['name']}: no match for {p['name']} ({p['country']})")
        data["teams"] = build(teams, *load_podium())
        data["best"] = best_roster(skaters, goalies, load_podium()[1])

    old = {}
    if os.path.exists(OUT):
        with open(OUT, encoding="utf-8") as f:
            old = json.load(f)
    # Only bump the timestamp when something changed, so unchanged runs make no commit.
    if {k: old.get(k) for k in data} != data:
        data["updated"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, ensure_ascii=False)
        print("wrote", OUT)
    else:
        print("no change")
