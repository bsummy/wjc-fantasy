#!/usr/bin/env python3
"""Turn a Google Form responses CSV into submissions/<team>.csv files and flag invalid rosters.

Usage: python import_form.py responses.csv
Valid roster = 5 forwards + 4 defensemen + 1 goalie country, all 10 countries used exactly once.
Team name = the 'Your name' answer. Only the latest response per name is kept. Invalid rosters are still written, with a warning.
"""
import csv
import re
import sys

COUNTRIES = {"Canada", "United States", "Sweden", "Finland", "Czechia", "Switzerland", "Germany", "Latvia", "Slovakia", "Norway"}


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def main(path):
    latest = {}
    with open(path, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            latest[slug(row["Your name"])] = row  # later rows override earlier ones

    for team, row in latest.items():
        picks = []
        for label, n in (("Forward", 5), ("Defenseman", 4)):
            for i in range(1, n + 1):
                country = row[f"{label} {i} - country"].strip()
                parts = row[f"{label} {i} - player name"].strip().split(None, 1)
                first, last = (parts + [""])[:2] if len(parts) == 2 else ("", parts[0] if parts else "")
                picks.append((first, last, country, False))
        picks.append(("null", "null", row["Goalie country"].strip(), True))

        used = [p[2] for p in picks]
        problems = []
        if set(used) != COUNTRIES or len(used) != len(set(used)):
            problems.append(f"countries not each used once: {sorted(used)}")
        if any(not p[0] for p in picks[:-1]):
            problems.append("a player name is missing a first or last name")
        if problems:
            print(f"WARNING {team}: " + "; ".join(problems))

        with open(f"submissions/{team}.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["firstName", "lastName", "country", "is_goalie"])
            for first, last, country, g in picks:
                w.writerow([first, last, country.lower().replace(" ", "-"), str(g).lower()])
        print("wrote", team)

    with open("submissions/predictions.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["team", "gold", "silver", "bronze", "mvp"])
        for team, row in latest.items():
            podium = [row[f"{m} medal"].strip() for m in ("Gold", "Silver", "Bronze")]
            if len(set(podium)) != 3:
                print(f"WARNING {team}: podium repeats a country: {podium}")
            w.writerow([team] + [c.lower().replace(" ", "-") for c in podium] + [row["Tournament MVP"].strip()])


if __name__ == "__main__":
    main(sys.argv[1])
