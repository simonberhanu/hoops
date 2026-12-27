"""Write data/score.json: this week's day-by-day lineups and stat lines for my
team and this week's opponent, plus every team's totals per finished day and
today's starters, read from the league's public team pages (URL in $LEAGUE_URL).
The app adds live box scores for today on top. "Today" is the game day: after
midnight it's still last night until its last game is over."""
import datetime, html, json, os, re, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from zoneinfo import ZoneInfo

BASE = os.environ.get("LEAGUE_URL", "").rstrip("/")
OUT = sys.argv[1] if len(sys.argv) > 1 else "data/score.json"
DATA = os.path.dirname(OUT) or "."
ET = ZoneInfo("America/New_York")
SCORES = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard"

def get(url):
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read().decode("utf-8", "replace")
        except Exception:
            if attempt == 2:
                raise
            time.sleep(3)

clean = lambda s: html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s))).strip()
num = lambda s: None if s in ("", "-") else float(s) if "." in s else int(s)
SPLIT = re.compile(r"^(\d+|-)/(\d+|-)$")
KEYS = ["tpm", "pts", "reb", "ast", "stl", "blk", "to"]

def day_page(tid, day):
    h = get(f"{BASE}/{tid}/team?date={day}")
    s = h.find('id="statTable0"')
    h = h[s:h.find("</table>", s)] if s >= 0 else ""
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", h, re.S):
        alt = re.search(r'<img [^>]*alt="([^"]+)"', tr)
        tds = [clean(t) for t in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
        if not alt or len(tds) < 10 or "empty" in alt.group(1):
            continue
        name = html.unescape(alt.group(1))
        info = re.search(r"\b([A-Z]{2,4}) - ([A-Z,]+)\s*(.*)$", tds[1])
        nba, pos, status = (info.group(1), info.group(2), info.group(3).strip()) if info else ("", "", "")
        status = re.sub(r"^(?:[A-Z]{1,4}\s+)?(?:New\s+)?Player Note\s*", "", status).strip()
        i = next((k for k, t in enumerate(tds) if k > 2 and SPLIT.match(t)), None)
        line = None
        if i is not None and len(tds) >= i + 11:
            fg, ft = SPLIT.match(tds[i]), SPLIT.match(tds[i + 2])
            if fg.group(1) != "-":
                line = {"min": tds[i - 1], "fgm": int(fg.group(1)), "fga": int(fg.group(2)),
                        "ftm": int(ft.group(1)) if ft.group(1) != "-" else 0,
                        "fta": int(ft.group(2)) if ft.group(2) != "-" else 0}
                for k, t in zip(KEYS, tds[i + 4:i + 11]):
                    line[k] = num(t) or 0
        rows.append({"slot": tds[0], "name": name, "nba": nba, "pos": pos, "status": status, "line": line})
    return rows

STATS = ["fgm", "fga", "ftm", "fta"] + KEYS

def starters(rows):
    return [r for r in rows if not re.match(r"BN|IL|NA", r["slot"])]

def day_totals(rows):
    """games played and stats of the starters, in the order of weeks.json"""
    lines = [r["line"] for r in starters(rows) if r["line"]]
    return [len(lines)] + [sum(l[k] for l in lines) for k in STATS]

def week_so_far(league, today, pages):
    """Every team's week: {id: {"d": {finished day: totals}, "t": today's starters}}. A finished day is read again
    the day after and then kept, so an hourly run only reads yesterday and today."""
    w = (league.get("weeks") or {}).get(str(league.get("week")))
    first = datetime.date.fromisoformat(w[0]) if w else today - datetime.timedelta(days=today.weekday())
    last = datetime.date.fromisoformat(w[1]) if w else first + datetime.timedelta(days=6)
    days = [first + datetime.timedelta(days=k) for k in range((min(today, last) - first).days + 1)]
    try:
        old = json.load(open(OUT))
        old = {t: x["d"] for t, x in old["all"].items()} if old.get("week") == league.get("week") else {}
    except Exception:
        old = {}
    settled = today - datetime.timedelta(days=1)
    jobs = [(t["id"], d) for t in league["teams"] for d in days
            if (t["id"], d.isoformat()) not in pages and not (d < settled and d.isoformat() in old.get(str(t["id"]), {}))]
    with ThreadPoolExecutor(4) as ex:
        for (tid, d), rows in zip(jobs, ex.map(lambda j: day_page(j[0], j[1].isoformat()), jobs)):
            pages[tid, d.isoformat()] = rows
    out = {}
    for t in league["teams"]:
        tid, now = t["id"], today.isoformat()
        out[tid] = {"d": {d.isoformat(): day_totals(pages[tid, d.isoformat()]) if (tid, d.isoformat()) in pages else old[str(tid)][d.isoformat()]
                          for d in days if d < today},
                    "t": [[r["name"], r["nba"], r["line"]] for r in starters(pages.get((tid, now), []))]}
    return out

def unfinished(day, now):
    """whether a game of that day is still on or to come, from the public scoreboard"""
    try:
        with urllib.request.urlopen(f"{SCORES}?dates={day:%Y%m%d}", timeout=30) as r:
            return any(e["status"]["type"]["state"] != "post" for e in json.load(r).get("events", []))
    except Exception as e:  # late games end around 1 AM
        print("no scoreboard for", day, e)
        return now.date() == day or now.hour < 2

def game_day(league, now):
    """The day the app shows as today, and whether it's done: its games are over and the next file moves on.
    The league itself only starts a new week at 3 AM, so the last day of a week lasts until then."""
    today = now.date()
    w = (league.get("weeks") or {}).get(str(league.get("week")))
    first, last = (datetime.date.fromisoformat(x) for x in w) if w else (datetime.date.min, None)
    if now.hour < 6:
        before = today - datetime.timedelta(days=1)
        if before >= first and (last == before or unfinished(before, now)):
            today = before
    return today, today != last and not unfinished(today, now)

def main():
    league = json.load(open(f"{DATA}/league.json"))
    mine = (json.load(open(f"{DATA}/roster.json")).get("team") or "").lower()
    me = next((t for t in league["teams"] if t["name"].lower() == mine), None)
    if not me:
        sys.exit("My team is not in league.json")
    m = next((x for x in league["matchups"] if me["id"] in (x["a"], x["b"])), None)
    if not m:
        sys.exit("No matchup this week")
    opp_id = m["b"] if m["a"] == me["id"] else m["a"]
    names = {t["id"]: t["name"] for t in league["teams"]}

    today, done = game_day(league, datetime.datetime.now(ET))
    monday = today - datetime.timedelta(days=today.weekday())
    days = [(monday + datetime.timedelta(days=k)).isoformat() for k in range(7)]
    teams = {}
    for tid in (me["id"], opp_id):
        teams[tid] = {"id": tid, "name": names[tid],
                      "days": {d: day_page(tid, d) for d in days if d <= today.isoformat()}}

    try:
        everyone = week_so_far(league, today, {(tid, d): rows for tid, t in teams.items() for d, rows in t["days"].items()})
    except Exception as e:  # the app falls back to the hourly totals in league.json
        print("no league-wide totals", e)
        everyone = None
    json.dump({"updated": int(time.time() * 1000), "week": league.get("week"), "today": today.isoformat(), "done": done,
               "days": days, "me": me["id"], "opp": opp_id, "teams": teams, **({"all": everyone} if everyone else {})},
              open(OUT, "w"), separators=(",", ":"))
    print("score:", names[me["id"]], "vs", names[opp_id], "-", sum(len(t["days"]) for t in teams.values()), "team-days")

if __name__ == "__main__":
    main()
