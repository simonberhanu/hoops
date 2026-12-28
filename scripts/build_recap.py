"""Build data/recap.json: a recap of each finished game day (last 7 kept), shown as the Daily recap page.

  top     best 9-category lines of the night
  low     biggest letdowns: players ranked in the top LOW_RANK for the season, furthest below their usual game
  stream  best lines by players nobody in the league had that day, and by players a team had just picked up and
          played: add is the day they were picked up (that day or one of the STREAM_DAYS - 1 before it), by the team
  inj     injuries from the night: hurt in the game, or newly out for it. new = this injury wasn't on the report
          before (data/injlog.json); a new date or status on an old one doesn't count
  my      my fantasy team's day against its opponent: both teams' totals that day and for the week up to it (games, then
          STATS as in weeks.json), end = the week's last game day, and my players' lines: on = started, bn = left on the bench

A game is scored on the rankings' own scale: every category value in rankings.json is a straight line in the
stat behind it, so those lines (and each category's weight in the overall value) are fitted from the season list
and applied to one box score. A day is written once all its games are final.

In top and low, k is his streak: how many times he has been on that list since he was last on the other one.
kd is the day he was last on the same list this season, whatever came between.
data/nights.json keeps both lists' names for every day of the season, so they reach back past the 7 days shown."""
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import datetime as dt, json, os, sys, time, urllib.request
from zoneinfo import ZoneInfo

from fetch_score import STATS as LINE, day_page, day_totals, starters
from names import norm

API = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
OUT = sys.argv[1] if len(sys.argv) > 1 else "data"
KEEP, TOP_N, LOW_N, STREAM_N, STREAM_DAYS, INJ_N = 7, 5, 5, 3, 3, 8
LOW_RANK, LOW_MIN, LOW_MAX, LOW_GAP, INJ_RANK = 60, 12, .15, .5, 150
STATS = ["pts", "tpm", "reb", "ast", "stl", "blk"]  # the first six category values in rankings.json, then FG%, FT%, TO


def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "hoops"}), timeout=30) as r:
        return json.load(r)


def load(name, default=None):
    try:
        with open(f"{OUT}/{name}.json") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def fit(rows, ys):
    """Least squares with a constant: coefficients for each column of rows, then the constant."""
    X = [list(r) + [1.0] for r in rows]
    n = len(X[0])
    A = [[sum(x[i] * x[j] for x in X) for j in range(n)] + [sum(x[i] * y for x, y in zip(X, ys))] for i in range(n)]
    for i in range(n):
        p = max(range(i, n), key=lambda r: abs(A[r][i]))
        A[i], A[p] = A[p], A[i]
        for r in range(n):
            if r != i:
                f = A[r][i] / A[i][i]
                A[r] = [a - f * b for a, b in zip(A[r], A[i])]
    return [A[i][n] / A[i][i] for i in range(n)]


def features(p):
    """The numbers behind each category value: per game averages, or one game's box score."""
    return [[p[k]] for k in STATS] + [[p["fga"], p["fgm"]], [p["fta"], p["ftm"]], [p["to"]]]


def model(season):
    use = [p for p in season if all(v is not None for v in p["cats"]) and p.get("value") is not None]
    F = [features({**p, "fgm": p["fgp"] * p["fga"], "ftm": p["ftp"] * p["fta"]}) for p in use]
    lines = [fit([f[i] for f in F], [p["cats"][i] for p in use]) for i in range(9)]
    weights = fit([p["cats"] for p in use], [p["value"] for p in use])
    dot = lambda c, x: sum(a * b for a, b in zip(c, x)) + c[-1]
    cats = lambda p: [dot(c, x) for c, x in zip(lines, features(p))]
    return cats, lambda c: dot(weights, c)


def box(summary):
    """{ESPN id: one game's line} for everyone who played."""
    out = {}
    for side in summary.get("boxscore", {}).get("players", []):
        team = side.get("team", {}).get("abbreviation")
        for grp in side.get("statistics", []):
            keys = grp.get("keys", [])
            for a in grp.get("athletes", []):
                s = dict(zip(keys, a.get("stats") or []))
                if not (s.get("minutes") or "0").isdigit() or int(s.get("minutes") or 0) == 0:
                    continue
                pair = lambda k: [int(x or 0) for x in s.get(k, "0-0").split("-")]
                one = lambda k: int(s.get(k) or 0)
                fg, ft = pair("fieldGoalsMade-fieldGoalsAttempted"), pair("freeThrowsMade-freeThrowsAttempted")
                out[a["athlete"]["id"]] = {
                    "name": a["athlete"]["displayName"], "team": team, "min": one("minutes"), "fgm": fg[0], "fga": fg[1],
                    "ftm": ft[0], "fta": ft[1], "tpm": pair("threePointFieldGoalsMade-threePointFieldGoalsAttempted")[0],
                    "pts": one("points"), "reb": one("rebounds"), "ast": one("assists"), "stl": one("steals"),
                    "blk": one("blocks"), "to": one("turnovers")}
    return out


rankings = load("rankings")
season = rankings["ranks"]["season"]
sched, report, league = load("schedule", {}), (load("injreport") or {}).get("p", {}), load("league") or {}
injlog = load("injlog", {})
cats_of, value_of = model(season)
by_name = {norm(p["name"]): p for p in season}
played_on = {}  # {ESPN id: the days he played}, from the usage job's box scores
for d, lines in (load("boxu") or {}).values():
    for i in lines:
        played_on.setdefault(i, set()).add(d)
last_box = max((d for ds in played_on.values() for d in ds), default="")
by_last = {}
for p in season:
    w = norm(p["name"]).split()
    by_last.setdefault((w[0][0], w[-1]), []).append(p)


def ranked(name):
    """His season row in the rankings, also when the two sources spell his first name differently."""
    w = norm(name).split()
    near = by_last.get((w[0][0], w[-1]), [])
    return by_name.get(" ".join(w)) or (near[0] if len(near) == 1 else None)


def entry(b, p):
    keys = ["min", "fgm", "fga", "ftm", "fta", "tpm", "pts", "reb", "ast", "stl", "blk", "to"]
    return {"n": p["name"] if p else b["name"], "t": b["team"], "o": b["opp"], "r": p["rank"] if p else None,
            "l": [b[k] for k in keys], "c": [round(x, 2) for x in b["cats"]], "v": round(b["v"], 2)}


page = lru_cache(None)(day_page)  # one team's lineup and lines on one day


def lineups(day, moves):
    """{player: whether he was in the lineup} for everyone who was on a team that day."""
    teams = league.get("teams", [])
    try:
        if not os.environ.get("LEAGUE_URL"):
            raise OSError("no league pages")
        with ThreadPoolExecutor(4) as pool:
            pages = list(pool.map(lambda t: page(t["id"], day), teams))
        if not all(pages):
            raise OSError("empty team page")
    except Exception as e:  # close enough: today's rosters without the later pickups
        print("lineups from rosters for", day, e)
        later = {n for d, n, _ in moves if d > day}
        pages = [[r for r in t["roster"] if norm(r["name"]) not in later] for t in teams]
    return {norm(r["name"]): r in starters(rows) for rows in pages for r in rows}


def streams(day, best):
    """The best few free agents and the best few fresh pickups who played for their team, best game first."""
    moves = sorted((d, norm(n), int(t)) for t, adds in (league.get("picked") or league.get("adds") or {}).items() for d, n in adds)
    since = (dt.date.fromisoformat(day) - dt.timedelta(days=STREAM_DAYS - 1)).isoformat()
    added, on = {n: (d, t) for d, n, t in moves if since <= d <= day}, lineups(day, moves)
    free, fresh = [], []
    for b in best:
        n = norm((b["p"] or b)["name"])
        if n not in on:
            free.append(entry(b, b["p"]))
        elif n in added:  # picked up that day without playing for his team yet: still there for everyone at game time
            d, team = added[n]
            (fresh if on[n] else free if d == day else []).append({**entry(b, b["p"]), "add": d, "by": team})
    return sorted(free[:STREAM_N] + fresh[:STREAM_N], key=lambda x: -x["v"])


def my_team(day, played, old):
    """My team's day against this week's opponent, or None without one. old: the days already on file.
    Without played, only the totals, as the league has them."""
    mine = ((load("roster") or {}).get("team") or "").lower()
    me = next((t["id"] for t in league.get("teams", []) if t["name"].lower() == mine), None)
    week, now = league.get("week"), (league.get("weeks") or {}).get(str(league.get("week")))
    if not me or not now:
        return None
    if not os.environ.get("LEAGUE_URL"):
        raise OSError("no league pages")
    first, last = now
    pairs = [(m["a"], m["b"]) for m in league.get("matchups", [])]
    if day < first:  # the league has already moved on to the next week
        week, last = week - 1, (dt.date.fromisoformat(first) - dt.timedelta(days=1)).isoformat()
        d = dt.date.fromisoformat(day)
        first = next((x["my"]["w"][1] for x in old if x.get("my") and x["my"]["w"][0] == week), (d - dt.timedelta(days=d.weekday())).isoformat())
        pairs = ((load("weeks") or {}).get("m") or {}).get(str(week), [])
    opp = next((a if b == me else b for a, b in pairs if me in (a, b)), None)
    if not opp:
        return None
    before = [(dt.date.fromisoformat(first) + dt.timedelta(days=k)).isoformat() for k in range((dt.date.fromisoformat(day) - dt.date.fromisoformat(first)).days)]
    score = load("score") or {}
    known = {(int(t), d): x for t, a in (score.get("all") or {}).items() for d, x in a["d"].items()} if score.get("week") == week else {}
    jobs = [(t, d) for t in (me, opp) for d in before + [day] if d == day or (t, d) not in known]
    with ThreadPoolExecutor(4) as pool:
        rows = dict(zip(jobs, pool.map(lambda j: page(*j), jobs)))
    if not all(rows.values()):
        raise OSError("empty team page")
    box = {norm(x): b for b in played.values() for x in {b["name"], (b["p"] or b)["name"]}}
    today, week_so_far = [], []
    for t in (me, opp):
        for r in rows[t, day]:  # the league's own numbers count, but they can trail a late game
            b = box.get(norm(r["name"]))
            # minutes read "30:55" there until the next day, and box scores round them
            if b and (not r["line"] or int((r["line"]["min"] or "0").split(":")[0]) < b["min"] - 1):
                r["line"] = {k: b[k] for k in LINE}
        today.append(day_totals(rows[t, day]))
        week_so_far.append([sum(x) for x in zip(today[-1], *(known.get((t, d)) or day_totals(rows[t, d]) for d in before))])
    best = lambda rs: [entry(b, b["p"]) for b in sorted((box[norm(r["name"])] for r in rs if norm(r["name"]) in box), key=lambda b: -b["v"])]
    return {"w": [week, first], "opp": opp, "day": today, "week": week_so_far, "on": best(starters(rows[me, day])),
            "bn": best(r for r in rows[me, day] if r["slot"] == "BN"), **({} if any(day < g[0] <= last for gs in sched.values() for g in gs) else {"end": 1})}


def injuries(day, played):
    """played: {ESPN id: minutes}. Statuses are the ones listed right now."""
    out = []
    for i, e in report.items():
        p = ranked(e["n"])
        if e.get("why") not in ("inj", "ill") or not p or p["rank"] > INJ_RANK or e.get("t") not in sched:
            continue
        code = e.get("des") or ("Q" if (e.get("st") or "").lower().startswith("day") else None)
        if not code or code == "P":
            continue
        gp = [g for g in e.get("gp", []) if g[0] <= day]
        log = max((x for x in injlog.get(i, []) if x[0] == e.get("ty") and (not x[1] or not e.get("sd") or x[1] == e["sd"])),
                  key=lambda x: x[3], default=None)  # since when this injury has been listed
        mins = played.get(i)
        if mins:  # he played: the report has to say he got hurt in this game
            if day not in (e.get("hd"), log and log[4]):
                continue
            how = "left" if mins < .75 * (p.get("min") or 0) else "hurt"
        else:  # out for this one after playing his team's game before it
            before = [g for g in gp if g[0] < day]
            if not any(g[0] == day for g in sched.get(e["t"], [])) or not before or not before[-1][1]:
                continue
            if log and log[2] > day:  # he got hurt after this game
                continue
            how = "out"
        out.append({"n": p["name"], "t": e["t"], "r": p["rank"], "how": how, "min": mins, "code": code,
                    "ty": e.get("ty"), "dt": e.get("dt"), "ret": e.get("ret"), "ill": e["why"] == "ill"})
        if log and log[2] and (log[2] > before[-1][0] if how == "out" else log[2] == day):
            out[-1]["new"] = 1
    return sorted(out, key=lambda x: ("new" not in x, x["how"] == "out", x["r"]))[:INJ_N]  # new ones first, then hurt in the game


def night(day):
    """(games, {ESPN id: scored line}) for one day; None while it is still being played."""
    events = get(f"{API}/scoreboard?dates={day.replace('-', '')}").get("events", [])
    games, played = [], {}
    for ev in events:
        comp = ev["competitions"][0]
        st = ev["status"]["type"]
        if st.get("name") in ("STATUS_POSTPONED", "STATUS_CANCELED"):
            continue
        if not st.get("completed"):
            return None  # still being played
        side = {c["homeAway"]: c for c in comp["competitors"]}
        a, h = side["away"], side["home"]
        ta, th = a["team"]["abbreviation"], h["team"]["abbreviation"]
        games.append([ta, int(a["score"]), th, int(h["score"]), ev["id"]])
        lines = box(get(f"{API}/summary?event={ev['id']}"))
        for b in lines.values():
            b["opp"] = ("@" if b["team"] == ta else "vs ") + (th if b["team"] == ta else ta)
        played.update(lines)
        time.sleep(0.05)
    for b in played.values():
        b["cats"] = cats_of(b)
        b["v"] = value_of(b["cats"])
        b["p"] = ranked(b["name"])
    return games, played


def letdowns(played, hurt):
    low = []
    for b in played.values():
        p = b["p"]
        # a letdown needs real minutes; someone who left hurt is listed under injuries instead
        # and a good line is never one, however high his average is
        if p and p["rank"] <= LOW_RANK and b["min"] >= LOW_MIN and p["name"] not in hurt and b["v"] < LOW_MAX:
            low.append((value_of(p["cats"]) - b["v"], b))
    low.sort(key=lambda x: -x[0])
    return [b for gap, b in low[:LOW_N] if gap > LOW_GAP]


def names(day):
    """{top, low}: the names on an older day's two lists. None when it isn't over or couldn't be read."""
    try:
        n = night(day)
    except Exception as e:  # tried again next run
        return print("skip", day, e)
    if not n:
        return None
    # old injury reports are gone: a short night followed by missing his team's next game counts as hurt
    hurt = set()
    for i, b in n[1].items():
        after = min((g[0] for g in sched.get(b["team"], []) if g[0] > day), default="9")
        if b["p"] and b["min"] < .75 * (b["p"].get("min") or 0) and after <= last_box and after not in played_on.get(i, ()):
            hurt.add(b["p"]["name"])
    return {"top": [(b["p"] or b)["name"] for b in sorted(n[1].values(), key=lambda b: -b["v"])[:TOP_N]],
            "low": [b["p"]["name"] for b in letdowns(n[1], hurt)]}


def recap(day, old=()):
    n = night(day)
    if not n or not n[0] or not n[1]:
        return None
    games, played = n
    mins = {i: b["min"] for i, b in played.items()}
    inj = injuries(day, mins)
    hurt = {x["n"] for x in inj if x["how"] == "left"}
    best = sorted(played.values(), key=lambda b: -b["v"])
    try:
        my = {"my": my_team(day, played, old)}
    except Exception as e:  # tried again next run
        my = print("no team recap for", day, e) or {}
    return {**my, "d": day, "g": games, "top": [entry(b, b["p"]) for b in best[:TOP_N]],
            "low": [entry(b, b["p"]) for b in letdowns(played, hurt)],
            "stream": streams(day, best), "inj": inj, "m": mins}


if __name__ == "__main__":
    today = dt.datetime.now(ZoneInfo("America/New_York")).date()
    old = {d["d"]: d for d in (load("recap") or {}).get("days", [])}
    dates_all = sorted({g[0] for gs in sched.values() for g in gs if g[0] <= today.isoformat()})
    dates = dates_all[-KEEP - 1:]
    days = []
    for day in reversed(dates):
        r = old.get(day)
        if not r:
            try:
                r = recap(day, old.values())
            except Exception as e:  # tried again next run
                print("skip", day, e)
        elif "my" not in r:
            try:
                r["my"] = my_team(day, night(day)[1], old.values())
            except Exception as e:
                print("no team recap for", day, e)
        if old.get(day) and not days and r.get("m"):  # the latest day: its injuries keep updating until the next one
            r["inj"] = injuries(day, r["m"])
            try:  # and the league can still correct a stat, which can decide a category
                my = r.get("my") and my_team(day, {}, old.values())
                if my and all(a[0] >= b[0] for a, b in zip(my["day"], r["my"]["day"])):
                    r["my"] |= {k: my[k] for k in ("day", "week")}
            except Exception as e:
                print("team totals kept for", day, e)
        if r:
            if days:
                r.pop("m", None)
            days.append(r)
    days = days[:KEEP]
    # both lists for the whole season: the days above as shown, older ones filled in once
    nights = load("nights", {})
    nights = {d: nights[d] for d in dates_all if d in nights} | {d["d"]: {k: [x["n"] for x in d[k]] for k in ("top", "low")} for d in days}
    gaps = [d for d in dates_all if days and d < days[-1]["d"] and d not in nights]
    with ThreadPoolExecutor(6) as pool:
        nights |= {d: n for d, n in zip(gaps, pool.map(names, gaps)) if n is not None}
    json.dump(dict(sorted(nights.items())), open(f"{OUT}/nights.json", "w"), separators=(",", ":"), ensure_ascii=False)
    for d in days:
        for k, other in (("top", "low"), ("low", "top")):
            for x in d[k]:
                on = lambda key: [e for e, n in nights.items() if e < d["d"] and norm(x["n"]) in map(norm, n[key])]
                before, reset = on(k), max(on(other), default="")
                x["k"], x["kd"] = 1 + sum(e > reset for e in before), max(before, default=None)
    json.dump({"updated": int(time.time() * 1000), "days": days}, open(f"{OUT}/recap.json", "w"), separators=(",", ":"))
    print("recaps:", ", ".join(d["d"] for d in days) or "none")
