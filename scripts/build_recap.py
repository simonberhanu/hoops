"""Build data/recap.json: a recap of each finished game day (last 7 kept), shown as the Daily recap page.

  top     best 9-category lines of the night
  low     biggest letdowns: players ranked in the top LOW_RANK for the season, furthest below their usual game
  stream  best lines by players nobody in the league had that day (or who were picked up that same day)
  inj     injuries from the night: hurt in the game, or newly out for it

A game is scored on the rankings' own scale: every category value in rankings.json is a straight line in the
stat behind it, so those lines (and each category's weight in the overall value) are fitted from the season list
and applied to one box score. A day is written once all its games are final.

In top and low, k is his streak: how many times he has been on that list since he was last on the other one.
kd is the day he was last on the same list this season, whatever came between.
data/nights.json keeps both lists' names for every day of the season, so they reach back past the 7 days shown."""
from concurrent.futures import ThreadPoolExecutor
import datetime as dt, json, os, re, sys, time, unicodedata, urllib.request
from zoneinfo import ZoneInfo

API = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
OUT = sys.argv[1] if len(sys.argv) > 1 else "data"
KEEP, TOP_N, LOW_N, STREAM_N, INJ_N = 7, 5, 5, 3, 8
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


ALIAS = {"cameron johnson": "cam johnson", "alex sarr": "alexandre sarr", "nic claxton": "nicolas claxton",
         "herbert jones": "herb jones", "luguentz dort": "lu dort", "ronald holland": "ron holland"}


def norm(s):
    s = unicodedata.normalize("NFD", s or "")
    s = re.sub(r"[^a-z ]", "", "".join(c for c in s if not unicodedata.combining(c)).lower())
    s = " ".join(w for w in s.split() if w not in ("jr", "sr", "ii", "iii", "iv"))
    return ALIAS.get(s, s)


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


def available(day):
    """Who nobody had when the day began: not on a roster now, or picked up on or after that day."""
    rostered = {norm(r["name"]) for t in league.get("teams", []) for r in t.get("roster", [])}
    late = {norm(n) for adds in (league.get("adds") or {}).values() for d, n in adds if d >= day}
    return lambda name: norm(name) in late or norm(name) not in rostered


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
        mins = played.get(i)
        if mins:  # he played: the report has to say he got hurt in this game
            if e.get("hd") != day:
                continue
            how = "left" if mins < .75 * (p.get("min") or 0) else "hurt"
        else:  # out for this one after playing his team's game before it
            before = [g for g in gp if g[0] < day]
            if not any(g[0] == day for g in sched.get(e["t"], [])) or not before or not before[-1][1]:
                continue
            how = "out"
        out.append({"n": p["name"], "t": e["t"], "r": p["rank"], "how": how, "min": mins, "code": code,
                    "ty": e.get("ty"), "dt": e.get("dt"), "ret": e.get("ret"), "ill": e["why"] == "ill"})
    return sorted(out, key=lambda x: (x["how"] == "out", x["r"]))[:INJ_N]  # hurt in the game first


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


def recap(day):
    n = night(day)
    if not n or not n[0] or not n[1]:
        return None
    games, played = n
    mins = {i: b["min"] for i, b in played.items()}
    inj = injuries(day, mins)
    hurt = {x["n"] for x in inj if x["how"] == "left"}
    best = sorted(played.values(), key=lambda b: -b["v"])
    free = available(day)
    return {"d": day, "g": games, "top": [entry(b, b["p"]) for b in best[:TOP_N]],
            "low": [entry(b, b["p"]) for b in letdowns(played, hurt)],
            "stream": [entry(b, b["p"]) for b in best if free((b["p"] or b)["name"])][:STREAM_N], "inj": inj, "m": mins}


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
                r = recap(day)
            except Exception as e:  # tried again next run
                print("skip", day, e)
        elif not days and r.get("m"):  # the latest day: its injuries keep updating until the next one
            r["inj"] = injuries(day, r["m"])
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
