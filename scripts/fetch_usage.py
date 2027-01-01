"""Build data/usage.json: each player's usage rate (share of his team's plays he ends with a shot,
free throws or a turnover while on the floor) by ESPN id, for the season, past month, past 2 weeks
and past week, plus data/usage_games.json with his usage in each game and who started it (for game logs).
The same box scores give his fouls per game over each range ("pf" in data/usage.json).

Usage % = 100 * (FGA + 0.44*FTA + TO) * (team minutes / 5) / (minutes * (team FGA + 0.44*team FTA + team TO)).
For a range, the sums run over the games he played. Box scores come from ESPN's public API and are
cached in data/boxu.json, so each game is fetched once."""
import datetime, json, os, sys, time, urllib.request
from zoneinfo import ZoneInfo

from names import norm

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
    """{player id: [minutes, FGA, FTA, TO, side, started, fouls]} for everyone who played."""
    out = {}
    for side, team in enumerate(get(API + eid).get("boxscore", {}).get("players", [])):
        for grp in team.get("statistics", []):
            keys = grp.get("keys", [])
            if not all(k in keys for k in [*K, "fouls"]):
                continue
            for a in grp.get("athletes", []):
                st = a.get("stats") or []
                if len(st) < len(keys):
                    continue
                row = [num(st[keys.index(k)], k) for k in K]
                if row[0] > 0:
                    out[a["athlete"]["id"]] = row + [side, 1 if a.get("starter") else 0, num(st[keys.index("fouls")], "fouls")]
    return out

def poss(r):
    return r[1] + 0.44 * r[2] + r[3]

sched = json.load(open(f"{OUT}/schedule.json"))
done = {g[4]: g[0] for games in sched.values() for g in games if g[5]}
cache = json.load(open(CACHE)) if os.path.exists(CACHE) else {}
new = 0
for eid in sorted(done, key=done.get):
    if eid in cache and all(len(r) >= 7 for r in cache[eid][1].values()):
        continue
    try:
        cache[eid] = [done[eid], box(eid)]
        new += 1
    except Exception as e:  # a missing box score is retried next run
        print("skip", eid, e)
    time.sleep(0.05)

today = datetime.datetime.now(ZoneInfo("America/New_York")).date()
acc, games, fouls = {}, {}, {}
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
                if len(r) > 6:
                    f = fouls.setdefault(pid, {}).setdefault(k, [0, 0])
                    f[0] += r[6]; f[1] += 1
    games[eid] = g
usage = {pid: {k: round(100 * v[0] * (v[2] / 5) / (v[1] * v[3]), 1) for k, v in a.items() if v[1] and v[3]} for pid, a in acc.items()}
pf = {pid: {k: round(n / g, 1) for k, (n, g) in a.items()} for pid, a in fouls.items()}

# why minutes or usage moved: games with vs without each injured teammate, and starting-role changes
def usg_of(lines, pid):
    r = lines[pid]
    tm = sum(x[0] for x in lines.values() if x[4] == r[4]); tp = sum(poss(x) for x in lines.values() if x[4] == r[4])
    return 100 * poss(r) * (tm / 5) / (r[0] * tp) if r[0] and tp else None

players = json.load(open(f"{OUT}/players.json")) if os.path.exists(f"{OUT}/players.json") else {}
team_of = {str(v["id"]): v.get("team") for v in players.values() if isinstance(v, dict) and v.get("id")}
try:
    report = json.load(open(f"{OUT}/injreport.json")).get("p", {})
except (OSError, ValueError):
    report = {}
# positions (rankings): a teammate's absence only counts for players at the same or a neighbouring spot,
# so a point guard being out isn't credited for a center's bump
ORDER = ["PG", "SG", "SF", "PF", "C"]
try:
    ranked = json.load(open(f"{OUT}/rankings.json"))["ranks"]["season"]
except (OSError, ValueError, KeyError):
    ranked = []
pos_by_name = {norm(r["name"]): r.get("pos") for r in ranked if r.get("pos") in ORDER}
pos_of = {str(v["id"]): pos_by_name.get(norm(v.get("name"))) for v in players.values() if isinstance(v, dict) and v.get("id")}
def near(a, b):
    pa, pb = pos_of.get(a), pos_of.get(b)
    return not pa or not pb or abs(ORDER.index(pa) - ORDER.index(pb)) <= 1

games_by_day = sorted(cache.values(), key=lambda g: g[0])
team_games = {t: [g[4] for g in gs if g[5]] for t, gs in sched.items()}
splits = {}  # injured player -> teammate -> [without him, with him], each a list of (minutes, usage, started)
for tid, e in report.items():
    st = (e.get("st") or "").lower()
    if not (st.startswith("out") or "question" in st or "doubt" in st):
        continue
    team = e.get("t")
    mates = {}
    seen = False  # only games after he joined this team
    for eid in sorted((x for x in team_games.get(team, []) if x in cache), key=lambda x: cache[x][0]):
        day, lines = cache[eid]
        if tid in lines:
            side = lines[tid][4]
        else:
            # his team's side: where most of its current players lined up
            votes = [r[4] for pid, r in lines.items() if team_of.get(pid) == team]
            side = max(set(votes), key=votes.count) if votes else None
        played = tid in lines
        if played:
            seen = True
        if side is None or not seen:
            continue
        for pid, r in lines.items():
            if pid == tid or r[4] != side or team_of.get(pid) != team or not near(pid, tid):
                continue
            m = mates.setdefault(pid, [[], []])
            m[1 if played else 0].append((r[0], usg_of(lines, pid) or 0, r[5] if len(r) > 5 else 0))
    splits[tid] = mates
enough = lambda wo, w: len(wo) >= 2 and len(w) >= 3
avg = lambda L, i: sum(x[i] for x in L) / len(L)
# whose spot he has: he starts when that teammate is out and comes off the bench when he plays. Other teammates'
# absences are then compared over his starts only, or they'd get credit for the minutes he gained by starting
spot = {}
for tid, mates in splits.items():
    for pid, (wo, w) in mates.items():
        if (report[tid].get("st") or "").lower().startswith("out") and enough(wo, w) and avg(wo, 2) >= 0.8 and avg(w, 2) <= 0.2:
            spot.setdefault(pid, set()).add(tid)
inj = []
for tid, mates in splits.items():
    e, out = report[tid], {}
    for pid, (wo, w) in mates.items():
        if tid not in spot.get(pid, {tid}):
            wo, w = ([x for x in L if x[2]] for L in (wo, w))
        if not enough(wo, w):
            continue
        if avg(wo, 0) - avg(w, 0) >= 2 or avg(wo, 1) - avg(w, 1) >= 2:
            out[pid] = [v for L in (wo, w) for v in (len(L), round(avg(L, 0), 1), round(avg(L, 1), 1))] + [sum(x[2] for x in L) for L in (wo, w)]
    if out:
        inj.append({"id": tid, "n": e.get("n"), "t": e.get("t"), "st": e.get("st"), "ret": e.get("ret"), "since": e.get("d"), "m": out})
# starting role: starts in the last week vs before, or a switch in his last two games
role, runs = {}, {}
for pid in acc:
    recent = [0, 0]; before = [0, 0]; seq = []
    for day, lines in games_by_day:
        if pid not in lines or len(lines[pid]) < 6:
            continue
        ago = (today - datetime.date.fromisoformat(day)).days
        b = recent if ago <= 7 else before
        b[0] += lines[pid][5]; b[1] += 1
        seq.append(lines[pid][5])
    runs[pid] = next((i for i, x in enumerate(reversed(seq)) if x != seq[-1]), len(seq))  # straight games in his current role
    if recent[1] >= 2 and before[1] >= 5 and abs(recent[0] / recent[1] - before[0] / before[1]) >= 0.5:
        role[pid] = recent + before
    elif recent[1] >= 2 and len(seq) >= 7 and seq[-1] == seq[-2]:
        n = runs[pid]
        old = seq[:-n]
        last10 = old[-10:]
        if n <= 6 and len(last10) >= 5 and abs(seq[-1] - sum(last10) / len(last10)) >= 0.7:
            role[pid] = [seq[-1] * n, n, sum(old), len(old)]

# whose starting spot he took: compare the lineups since he became a starter with the last one before that.
# role[pid][4] = {id, n: name, why: "out" (missed the last game) | "bench" | "trade", b: [his starts, games]
# before the switch}
def lineups(team):
    """[(starters, everyone who played)] for the team's games, oldest first."""
    out = []
    for eid in sorted((x for x in team_games.get(team, []) if x in cache), key=lambda x: cache[x][0]):
        lines = cache[eid][1]
        votes = [r[4] for pid, r in lines.items() if team_of.get(pid) == team]
        if votes:
            side = max(set(votes), key=votes.count)
            out.append(({p for p, r in lines.items() if r[4] == side and len(r) > 5 and r[5]}, {p for p, r in lines.items() if r[4] == side}))
    return out

def replaced(pid, L, taken, end=None):
    # his current run of starts (games he missed don't break it), and the lineup just before it
    run, i = [], (len(L) if end is None else end) - 1
    while i >= 0 and (pid in L[i][0] or pid not in L[i][1]):
        if pid in L[i][0]:
            run.append(i)
        i -= 1
    if not run or run[-1] == 0:
        return None
    first, best = run[-1], None
    missing = [q for q in L[first - 1][0] if q not in L[-1][0] and q not in taken]  # not anyone who's starting again
    # someone who started next to him since isn't the one he replaced, unless nobody else fits
    for q in [q for q in missing if not any(q in L[j][0] for j in run)] or missing:
        prior = [q in st for st, pl in L[:first] if q in pl][-15:]
        score = sum(prior) / len(prior) + (0.5 if near(pid, q) else 0)  # the usual starter at a nearby spot
        if best is None or score > best[0]:
            best = (score, q, prior)
    if not best:
        return None
    _, q, prior = best
    if sum(prior) < len(prior) / 2:  # a stand-in himself: go back to the starter he was covering for
        x = replaced(q, L, taken, first)
        if x:
            return x
    since = [1 for st, pl in L[first:] if q in pl and q not in st]
    why = "trade" if team_of.get(q) and team_of[q] != team_of[pid] else "bench" if since else "out"
    return {"id": q, "n": name_of.get(q), "why": why, "b": [sum(prior), len(prior)]}

name_of = {str(v["id"]): v.get("name") for v in players.values() if isinstance(v, dict) and v.get("id")}
by_team, taken = {}, set()  # one spot can't be taken twice: whoever has started longest gets first pick
def started_since(pid, L):
    return next((i for i in range(len(L) - 1, -1, -1) if pid in L[i][1] and pid not in L[i][0]), -1)
ups = [pid for pid, r in role.items() if r[0] / r[1] > r[2] / r[3] and team_of.get(pid)]
for pid in ups:
    if team_of[pid] not in by_team:
        by_team[team_of[pid]] = lineups(team_of[pid])
for pid in sorted(ups, key=lambda p: started_since(p, by_team[team_of[p]])):
    x = replaced(pid, by_team[team_of[pid]], taken)
    if x and x["n"]:
        taken.add(x["id"])
        role[pid].append(x)
# and for a player who lost his spot: who has it now
for pid, r in role.items():
    if len(r) == 4 and r[0] / r[1] < r[2] / r[3]:
        for p2, r2 in role.items():
            if len(r2) > 4 and r2[4]["id"] == pid and r2[4]["why"] == "bench" and p2 in by_team[team_of[p2]][-1][0]:
                r.append({"id": p2, "n": name_of.get(p2), "why": "lost"})
                break
for pid, r in role.items():  # [starts, games, starts before, games before, who or None, straight games in this role]
    r += [None] * (5 - len(r)) + [runs[pid]]
# who started each game (for the GS column in game logs)
starts = {eid: [int(pid) for pid, r in lines.items() if len(r) > 5 and r[5]] for eid, (_, lines) in cache.items()}
json.dump(cache, open(CACHE, "w"), separators=(",", ":"))
json.dump({"updated": int(time.time() * 1000), "p": usage, "pf": pf, "inj": inj, "role": role}, open(f"{OUT}/usage.json", "w"), separators=(",", ":"))
json.dump({"updated": int(time.time() * 1000), "g": games, "s": starts}, open(f"{OUT}/usage_games.json", "w"), separators=(",", ":"))
print(new, "new box scores,", len(cache), "games,", len(usage), "players")
