"""Build data/threes.json: each player's 3-point makes and attempts (by ESPN id) for the
season, past month, past 2 weeks and past week, from ESPN's public box scores.
Box scores already read are cached in data/box3.json, so each game is fetched once."""
import datetime, json, os, sys, time, urllib.request
from zoneinfo import ZoneInfo

API = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary?event="
OUT = sys.argv[1] if len(sys.argv) > 1 else "data"
CACHE = f"{OUT}/box3.json"
RANGES = {"season": 10**4, "m1": 30, "w2": 14, "w1": 7}

def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "hoops"}), timeout=30) as r:
        return json.load(r)

def box(eid):
    out = {}
    for side in get(API + eid).get("boxscore", {}).get("players", []):
        for grp in side.get("statistics", []):
            keys = grp.get("keys", [])
            if "threePointFieldGoalsMade-threePointFieldGoalsAttempted" not in keys:
                continue
            i = keys.index("threePointFieldGoalsMade-threePointFieldGoalsAttempted")
            for a in grp.get("athletes", []):
                st = a.get("stats") or []
                if len(st) > i and "-" in st[i]:
                    m, att = (int(x or 0) for x in st[i].split("-"))
                    out[a["athlete"]["id"]] = [m, att]
    return out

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
tot = {}
for day, lines in cache.values():
    ago = (today - datetime.date.fromisoformat(day)).days
    for pid, (m, a) in lines.items():
        t = tot.setdefault(pid, {k: [0, 0, 0] for k in RANGES})
        for k, n in RANGES.items():
            if ago <= n:
                t[k][0] += m; t[k][1] += a; t[k][2] += 1
json.dump(cache, open(CACHE, "w"), separators=(",", ":"))
json.dump({"updated": int(time.time() * 1000), "p": tot}, open(f"{OUT}/threes.json", "w"), separators=(",", ":"))
print(new, "new box scores,", len(cache), "games,", len(tot), "players")
