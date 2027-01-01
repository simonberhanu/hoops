"""Build data/blowouts.json: which finished games were blowouts, and by how much each coming game should be won.

tag  = {game id: 1 blowout, 0 not}, as tagged on the box score pages next to the rankings page ($RANKINGS_URL).
line = {game id: points the home team was favoured by}, for finished games.
next = {game id: [points the home team is favoured by, 1 = the real line, 0 = worked out]} for the next two weeks.

The same pages say who was in foul trouble, which goes to data/fouls.json (only game logs need it, so the app loads it there):
g     = {game id: [ESPN ids of the players tagged with foul trouble]}
early = games read before noon the day after. Those are read once more then, in case a tag came late.
Against the play-by-play, the tag goes by when the fouls came, not how many there were: two in the first quarter always gets it, a third
before halftime mostly when it cost him minutes.
Over this season regulars played 2.8 minutes less than usual in those games, and as much as usual after early fouls without the tag.

A line only exists for a day or so ahead. Before that it is worked out from the lines of the past weeks: one strength per team
plus home court, recent games counting more (half as much after 20 days), so a team missing its stars drops within a few games.
Over this season that lands about 3 points from the real line."""
import datetime, html, json, os, re, sys, time, urllib.parse, urllib.request
from zoneinfo import ZoneInfo

from fetch_ranks import URL, fields, opener
from names import norm

API = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
OUT = sys.argv[1] if len(sys.argv) > 1 else "data"
FILE = f"{OUT}/blowouts.json"
FOULS = f"{OUT}/fouls.json"
CODES = {"NYK": "NY", "SAS": "SA", "GSW": "GS", "NOR": "NO", "WAS": "WSH", "UTA": "UTAH", "PHO": "PHX"}
AHEAD, HALF, MAXDAYS = 14, 20, 12  # MAXDAYS = box score pages per run, so a long gap is filled over a few runs
D = datetime.date.fromisoformat

def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "hoops"}), timeout=30) as r:
        return json.load(r)

def line_of(odds):
    """Points the home team is favoured by. The feed has it the other way round: -7.5 when home is favoured by 7.5."""
    s = next((o.get("spread") for o in odds or [] if o and o.get("spread") is not None), None)
    return None if s is None else -float(s) + 0.0

def read_day(h, day, games, ids):
    """One day's box score page: {game id: 1 blowout, 0 not} and {game id: [ids of players in foul trouble]}, finished games only."""
    blow, foul = {}, {}
    # each box score: <a name='AWYHOMA'> and a title with the final score, plus the tag when it was one. Then the two teams' players
    parts = re.split(r"<a name='([A-Z]{6})\w*'>", h)
    for code, box in zip(parts[1::2], parts[2::2]):
        m = re.search(r"<h3>(.*?)</h3>", box, re.S)
        away, home = (CODES.get(c, c) for c in (code[:3], code[3:]))
        g = games.get((day, away, home))
        score = [int(x) for x in re.findall(r">\s*(\d{2,3})\b", m.group(1))] if m else []
        if not g or sorted(score) != sorted(g[1]):  # the same final score, so it's surely this game
            continue
        blow[g[0]] = int("blowout" in m.group(1).lower())
        names = [html.unescape(n) for n in re.findall(r">([^<>]+)</a>[^<]*<small[^>]*title='foul trouble'", box)]
        foul[g[0]] = sorted({ids[norm(n)] for n in names if norm(n) in ids})
    return blow, foul

def tags(days, games, ids):
    """read_day() over those days, one page per day."""
    page_url = urllib.parse.urljoin(URL, "boxscores.aspx")
    def page(data=None):
        with opener.open(page_url, urllib.parse.urlencode(data).encode() if data else None, timeout=60) as r:
            return r.read().decode("utf-8", "replace")
    h, blow, foul = page(), {}, {}
    cal = re.search(r"__doPostBack\('([^']*Calendar[^']*)','\d+'\)", h).group(1)
    for day in days:
        f = fields(h)
        # the calendar counts days since 2000
        f["__EVENTTARGET"], f["__EVENTARGUMENT"] = html.unescape(cal), str((D(day) - datetime.date(2000, 1, 1)).days)
        h = page(f)
        b, f = read_day(h, day, games, ids)
        blow.update(b); foul.update(f)
        time.sleep(0.3)
    return blow, foul

def strengths(past, today):
    """One number per team and home court, from [day, away, home, line] (weighted least squares)."""
    T = sorted({x for g in past for x in g[1:3]})
    at, n = {t: i for i, t in enumerate(T)}, len(T)
    A = [[0.5 * (i == j) for j in range(n + 1)] + [0.0] for i in range(n + 1)]
    for day, away, home, pts in past:
        w = 0.5 ** ((today - D(day)).days / HALF)
        v = ((at[home], 1), (at[away], -1), (n, 1))
        for i, a in v:
            for j, b in v:
                A[i][j] += w * a * b
            A[i][-1] += w * a * pts
    for i in range(n + 1):
        for j in range(n + 1):
            if j != i:
                k = A[j][i] / A[i][i]
                A[j] = [x - k * y for x, y in zip(A[j], A[i])]
    r = [A[i][-1] / A[i][i] for i in range(n + 1)]
    return {t: r[i] for t, i in at.items()}, r[n]

def main():
    sched = json.load(open(f"{OUT}/schedule.json"))
    old = json.load(open(FILE)) if os.path.exists(FILE) else {}
    tag, line, was = old.get("tag", {}), old.get("line", {}), old.get("next", {})
    now = datetime.datetime.now(ZoneInfo("America/New_York"))
    today, settled = now.date(), str((now - datetime.timedelta(hours=36)).date())  # settled = the last day with no late tags to come
    fouls = json.load(open(FOULS)) if os.path.exists(FOULS) else {}
    foul, early = fouls.get("g", {}), set(fouls.get("early", []))
    done, todo = {}, []
    for home, games in sched.items():
        for day, away, at_home, _, eid, res in games:
            if not at_home:
                continue
            if res:
                done[eid] = (day, away, home, [int(x) for x in res.split()[1].split("-")])
            elif 0 <= (D(day) - today).days <= AHEAD:
                todo.append((day, away, home, eid))

    # the line before a finished game: the last one seen, else from its summary
    for eid in done:
        if eid in line:
            continue
        if was.get(eid, [0, 0])[1]:
            line[eid] = was[eid][0]
            continue
        try:
            s = line_of(get(f"{API}/summary?event={eid}").get("pickcenter"))
            if s is not None:
                line[eid] = s
        except Exception as e:  # asked for again next run
            print("no line", eid, e)

    # a game or two never show up there: those are given up on after 10 days, unless much of the season is missing
    todo_tags = [g[0] for e, g in done.items() if e not in tag or e not in foul or (e in early and g[0] <= settled)]
    missing = sorted({d for d in todo_tags if (today - D(d)).days <= 10 or len(todo_tags) > 20}, reverse=True)[:MAXDAYS]
    if missing and URL:
        try:
            players = json.load(open(f"{OUT}/players.json"))
            ids = {norm(v["name"]): int(v["id"]) for v in players.values() if isinstance(v, dict) and v.get("id")}
            got, got_fouls = tags(missing, {(d, a, h): (e, s) for e, (d, a, h, s) in done.items()}, ids)
            tag.update(got)
            foul.update(got_fouls)
            early = {e for e in early - set(got) if e in done} | {e for e in got if done[e][0] > settled}
            with open(FOULS, "w") as f:
                json.dump({"updated": int(time.time() * 1000), "early": sorted(early), "g": foul}, f, separators=(",", ":"))
            print(len(got), "games checked on", len(missing), "days,", sum(got.values()), "blowouts,",
                  sum(map(len, got_fouls.values())), "players in foul trouble")
        except Exception as e:  # the app goes by the final margin until the tag is known
            print("tags not read:", e)

    real = {}
    for k in range(3):
        try:
            for e in get(f"{API}/scoreboard?dates={today + datetime.timedelta(k):%Y%m%d}").get("events", []):
                s = line_of(e["competitions"][0].get("odds"))
                if s is not None:
                    real[e["id"]] = s
        except Exception as e:
            print("no lines for day", k, e)
    for eid, (s, known) in was.items():  # a run that couldn't reach the feed keeps the lines it had
        if known:
            real.setdefault(eid, s)
    past = [[*done[e][:3], s] for e, s in line.items() if e in done]
    past += [[day, a, h, real[e]] for day, a, h, e in todo if e in real]
    nxt = {}
    if len(past) >= 100:
        power, home_court = strengths(past, today)
        for day, a, h, e in todo:
            if e in real:
                nxt[e] = [real[e], 1]
            elif a in power and h in power:
                nxt[e] = [round(power[h] - power[a] + home_court, 1), 0]
    with open(FILE, "w") as f:
        json.dump({"updated": int(time.time() * 1000), "tag": tag, "line": line, "next": nxt}, f, separators=(",", ":"))
    print(sum(tag.values()), "blowouts in", len(tag), "of", len(done), "games,", len(line), "lines,",
          sum(v[1] for v in nxt.values()), "real and", sum(1 - v[1] for v in nxt.values()), "worked out ahead")

if __name__ == "__main__":
    main()
