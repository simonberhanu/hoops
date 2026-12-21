"""Build data/usage.json: each player's usage rate (share of his team's plays he ends with a shot,
free throws or a turnover while on the floor) by ESPN id, for the season, past month, past 2 weeks
and past week, plus data/usage_games.json with his usage in each game (for game logs).

Usage % = 100 * (FGA + 0.44*FTA + TO) * (team minutes / 5) / (minutes * (team FGA + 0.44*team FTA + team TO)).
For a range, the sums run over the games he played. Box scores come from ESPN's public API and are
cached in data/boxu.json, so each game is fetched once."""
import datetime, json, os, sys, time, urllib.request
from zoneinfo import ZoneInfo

API = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary?event="
OUT = sys.argv[1] if len(sys.argv) > 1 else "data"
CACHE = f"{OUT}/boxu.json"
RANGES = {"season": 10**4, "m1": 30, "w2": 14, "w1": 7}
K = {"minutes": 0, "fieldGoalsMade-fieldGoalsAttempted": 1, "freeThrowsMade-freeThrowsAttempted": 2, "turnovers": 3}

def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "hoops"}), timeout=30) as r:
        return json.load(r)

def num(v, k):
    if not v:
        return 0
    if "-" in v and k != "minutes":
        return int(v.split("-")[1] or 0)  # attempts
    try:
        return int(v)
    except ValueError:
        return 0

def box(eid):
    """{player id: [minutes, FGA, FTA, TO, side]} for everyone who played."""
    out = {}
    for side, team in enumerate(get(API + eid).get("boxscore", {}).get("players", [])):
        for grp in team.get("statistics", []):
            keys = grp.get("keys", [])
            if not all(k in keys for k in K):
                continue
            for a in grp.get("athletes", []):
                st = a.get("stats") or []
                if len(st) < len(keys):
                    continue
                row = [num(st[keys.index(k)], k) for k in K]
                if row[0] > 0:
                    out[a["athlete"]["id"]] = row + [side]
    return out

def poss(r):
    return r[1] + 0.44 * r[2] + r[3]

sched = json.load(open(f"{OUT}/schedule.json"))
done = {g[4]: g[0] for games in sched.values() for g in games if g[5]}
cache = json.load(open(CACHE)) if os.path.exists(CACHE) else {}
new = 0
for eid in sorted(done, key=done.get):
    if eid in cache:
        continue
    try:
        cache[eid] = [done[eid], box(eid)]
        new += 1
    except Exception as e:  # a missing box score is retried next run
        print("skip", eid, e)
    time.sleep(0.05)

today = datetime.datetime.now(ZoneInfo("America/New_York")).date()
acc, games = {}, {}
for eid, (day, lines) in cache.items():
    ago = (today - datetime.date.fromisoformat(day)).days
    team = {}
    for r in lines.values():
        t = team.setdefault(r[4], [0, 0.0])
        t[0] += r[0]; t[1] += poss(r)
    g = {}
    for pid, r in lines.items():
        tm, tp = team[r[4]]
        if not tp:
            continue
        g[pid] = round(100 * poss(r) * (tm / 5) / (r[0] * tp), 1)
        a = acc.setdefault(pid, {k: [0.0, 0, 0, 0.0] for k in RANGES})  # player poss, minutes, team minutes, team poss
        for k, n in RANGES.items():
            if ago <= n:
                v = a[k]; v[0] += poss(r); v[1] += r[0]; v[2] += tm; v[3] += tp
    games[eid] = g
usage = {pid: {k: round(100 * v[0] * (v[2] / 5) / (v[1] * v[3]), 1) for k, v in a.items() if v[1] and v[3]} for pid, a in acc.items()}
json.dump(cache, open(CACHE, "w"), separators=(",", ":"))
json.dump({"updated": int(time.time() * 1000), "p": usage}, open(f"{OUT}/usage.json", "w"), separators=(",", ":"))
json.dump({"updated": int(time.time() * 1000), "g": games}, open(f"{OUT}/usage_games.json", "w"), separators=(",", ":"))
print(new, "new box scores,", len(cache), "games,", len(usage), "players")
