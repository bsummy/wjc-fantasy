#!/usr/bin/env python3
"""Pull live WJC stats from TSN, score every submission, write data.json."""
import csv
import json
import os
import io
import tempfile
import time
import unicodedata
from datetime import datetime, timezone

import requests

import import_form
from scoring import RULES_TEXT, score_goalie, score_podium, score_skater, MVP_BONUS

BASE = "https://stats.sports.bellmedia.ca/sports/hockey/leagues/iihf_juniors/sortablePlayerSeasonStats/"
# TSN labels a tournament by the year it starts (Dec 2026 - Jan 2027 -> "2026").
_now = datetime.now()
SEASON = os.environ.get("WJC_SEASON") or str(_now.year if _now.month >= 6 else _now.year - 1)
SUBMISSIONS_DIR = os.environ.get("WJC_SUBMISSIONS", "submissions")
OUT = os.environ.get("WJC_OUT", "data.json")
# Rosters stay private until this moment (Dec 26 2026, 12:00 CT). Nothing but an entry count is published before it.
LOCK = datetime.fromisoformat(os.environ.get("WJC_LOCK", "2026-12-26T18:00:00+00:00"))
# Secret: published-to-web CSV of the form's response sheet (GitHub Actions secret, never committed).
RESPONSES_CSV_URL = os.environ.get("RESPONSES_CSV_URL", "")

TRANSLIT = str.maketrans({"ø": "o", "æ": "ae", "å": "a", "ł": "l", "ß": "ss", "đ": "d", "ð": "d", "þ": "th"})


def clean(name):
    """Lowercase, strip accents/spaces/punctuation so spellings compare equal."""
    name = unicodedata.normalize("NFD", name.lower().translate(TRANSLIT))
    return "".join(c for c in name if c.isascii() and c.isalnum())


def fetch(kind):
    # The timestamp param skips TSN's one-hour CloudFront cache.
    params = {"brand": "tsn", "type": "json", "seasonType": "regularSeason", "season": SEASON, "_": int(time.time())}
    r = requests.get(BASE + kind, params=params, timeout=30)
    r.raise_for_status()
    return [p["stats"] for p in r.json()]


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
                    "line": "not found yet",
                    "pos": None,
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
                "line": f"{int(saves)} saves / {int(shots)} shots" if gs else "not found yet",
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
            players.append({"name": "Podium prediction", "pos": "", "line": pick, "score": score_podium(podium, medals) if medals else None})
            if pred["mvp"]:
                hit = bool(medals and medals.get("mvp") and clean(medals["mvp"]) == clean(pred["mvp"]))
                players.append({"name": "MVP pick", "pos": "", "line": pred["mvp"], "score": (MVP_BONUS if hit else 0) if medals and medals.get("mvp") else None})
        tiebreak = 0
        if pred and pred["spengler"]:
            known = bool(medals and medals.get("spengler"))
            tiebreak = int(known and clean(medals["spengler"]) == clean(pred["spengler"]))
            players.append({"name": "Tiebreaker (Spengler Cup winner)", "pos": "", "line": pred["spengler"], "score": None})
        players.sort(key=lambda p: (p["score"] is not None, p["score"] or 0), reverse=True)
        out.append({"tiebreak": tiebreak, "name": t["name"].replace("-", " ").title(), "score": round(sum(p["score"] or 0 for p in players), 2), "players": players})
    out.sort(key=lambda t: (t["score"], t["tiebreak"]), reverse=True)
    for i, t in enumerate(out):
        t["rank"] = i + 1
        del t["tiebreak"]
    return out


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
    if locked or responses is None:
        teams = load_submissions()
        skaters, goalies = fetch("skater"), fetch("goaltender")
        apply_scores(teams, skaters, goalies)
        for t in teams:
            for p in t["skaters"].values():
                if p["score"] is None and skaters:
                    print(f"{t['name']}: no match for {p['name']} ({p['country']})")
        data["teams"] = build(teams, *load_podium())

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
