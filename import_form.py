#!/usr/bin/env python3
"""Turn a Google Form responses CSV into submissions/<team>.csv files and flag invalid rosters.

Usage: python import_form.py responses.csv  (wjc.py also uses these functions to read the live sheet)
Players are "Name (ABR)". Valid roster = 5 forwards + 4 defensemen + 1 goalie country, all 10 countries used exactly once.
Team name = the 'Your name' answer. Only the latest response per name is kept. Invalid rosters are still written, with a warning.
"""
import csv
import re
import sys

COUNTRIES = {"Canada", "United States", "Sweden", "Finland", "Czechia", "Switzerland", "Germany", "Latvia", "Slovakia", "Norway"}


ABBR = {
    "CAN": "Canada", "USA": "United States", "SWE": "Sweden", "FIN": "Finland", "CZE": "Czechia",
    "SUI": "Switzerland", "GER": "Germany", "LAT": "Latvia", "SVK": "Slovakia", "NOR": "Norway",
}


def parse_pick(text):
    """'Ivar Stenberg (SWE)' -> ('Ivar Stenberg', 'Sweden'); unknown abbreviation -> country ''."""
    m = re.match(r"\s*(.*?)\s*\(\s*([A-Za-z]+)\s*\)\s*$", text)
    if not m:
        return text.strip(), ""
    return m.group(1), ABBR.get(m.group(2).upper(), "")


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def latest_rows(reader):
    """Latest response per name, keyed by slug."""
    latest = {}
    for row in reader:
        latest[slug(row["Your name"])] = row
    return latest


def write_submissions(latest, outdir, quiet=False):
    """Write <outdir>/<team>.csv and <outdir>/predictions.csv. quiet hides names from the log."""
    for team, row in latest.items():
        picks = []
        for label, n in (("Forward", 5), ("Defenseman", 4)):
            for i in range(1, n + 1):
                name, country = parse_pick(row[f"{label} {i} (name + country)"])
                parts = name.split(None, 1)
                picks.append((parts[0] if len(parts) == 2 else "", parts[-1] if parts else "", country, False))
        picks.append(("null", "null", row["Goalie country"].strip(), True))

        used = [p[2] for p in picks]
        problems = []
        if set(used) != COUNTRIES or len(used) != len(set(used)):
            problems.append(f"countries not each used once: {sorted(used)}")
        if any(not p[0] for p in picks[:-1]):
            problems.append("a player name is missing a first or last name")
        if problems and not quiet:
            print(f"WARNING {team}: " + "; ".join(problems))

        with open(f"{outdir}/{team}.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["firstName", "lastName", "country", "is_goalie"])
            for first, last, country, g in picks:
                w.writerow([first, last, country.lower().replace(" ", "-"), str(g).lower()])

    with open(f"{outdir}/predictions.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["team", "gold", "silver", "bronze", "mvp", "spengler"])
        for team, row in latest.items():
            podium = [row[f"{m} medal"].strip() for m in ("Gold", "Silver", "Bronze")]
            if len(set(podium)) != 3 and not quiet:
                print(f"WARNING {team}: podium repeats a country: {podium}")
            w.writerow([team] + [c.lower().replace(" ", "-") for c in podium] + [parse_pick(row["Tournament MVP (name + country)"])[0], row["Tiebreaker: Spengler Cup winner"].strip()])


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8-sig") as f:
        write_submissions(latest_rows(csv.DictReader(f)), "submissions")
