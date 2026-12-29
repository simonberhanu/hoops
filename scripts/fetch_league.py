"""Read the fantasy league's public pages (URL in $LEAGUE_URL) and write
data/league.json: teams, rosters, records, this week's matchups and live totals."""
import html, json, os, re, sys, time, urllib.request

BASE = os.environ["LEAGUE_URL"].rstrip("/")
OUT = sys.argv[1] if len(sys.argv) > 1 else "data/league.json"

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

def text(h):
    h = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", h, flags=re.S)
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", h)))

home = get(BASE)
links = sorted(set(re.findall(r"matchup\?week=(\d+)&(?:amp;)?mid1=(\d+)&(?:amp;)?mid2=(\d+)", home)))
if not links:
    sys.exit("No matchups found on the league page")
week = int(links[0][0])
ids = sorted({int(x) for _, a, b in links for x in (a, b)})

teams = {}
for tid in ids:
    h = get(f"{BASE}/{tid}")
    title = html.unescape(re.search(r"<title>(.*?)</title>", h, re.S).group(1))
    name = title.split(" | ")[0].split(" - ", 1)[-1].strip()
    roster = []
    for s, n, tail in re.findall(r'data-pos="([^"]+)">[^<]*</span>.*?<img [^>]*alt="([^"]+)"(.*?)(?=data-pos="|$)', h, re.S):
        if "empty" in n:
            continue
        r = {"slot": s, "name": html.unescape(n)}
        el = re.search(r'class="Fz-xxs">\s*[A-Za-z]{2,4} - ([A-Z,]+)\s*<', tail)
        if el:
            r["el"] = el.group(1)  # eligible lineup positions, e.g. "G,F"
        st = re.search(r'ysf-player-status[^>]*>\s*<span[^>]*>\s*([A-Z]+)\s*<', tail)
        if st:
            r["st"] = "Q" if st.group(1) == "GTD" else st.group(1)  # official fantasy status: O, INJ, OFS, D, Q, P
        roster.append(r)
    teams[tid] = {"id": tid, "name": name, "roster": roster}

CAT_COLS = ["fgma", "fgp", "ftma", "ftp", "tpm", "pts", "reb", "ast", "stl", "blk", "to"]
TOTALS = r" (\d+/\d+|-/-)\*? ([.\d-]+)\*? (\d+/\d+|-/-)\*? ([.\d-]+)\*?" + r" ([\d,]+|-)\*?" * 7  # 1,021 points; * marks a tie

def cat_totals(name, t):
    m = re.search(re.escape(name) + TOTALS, t)
    return dict(zip(CAT_COLS, (x.replace(",", "") for x in m.groups()))) if m else None

GAMES = r"(\d+) Remaining (\d+)/(\d+) Games Played (\d+)/(\d+) Remaining (\d+)"
matchups, days = [], []
for w, a, b in links:
    t = text(get(f"{BASE}/matchup?week={w}&mid1={a}&mid2={b}"))
    if not days:
        days = re.findall(r"(Mon|Tue|Wed|Thu|Fri|Sat|Sun) (\d+/\d+)", t)[:7]
    A, B = teams[int(a)], teams[int(b)]
    for T in (A, B):
        m = re.search(re.escape(T["name"]) + r" --hidden-- (\d+-\d+-\d+) \| (\d+)", t)
        if m:
            T["record"], T["place"] = m.group(1), int(m.group(2))
    score = re.search(r"Compare Managers (\d+) vs (\d+)", t)
    gp = re.search(GAMES, t)
    totals = {T["id"]: x for T in (A, B) for x in [cat_totals(T["name"], t)] if x}
    matchups.append({"a": A["id"], "b": B["id"],
                     "score": [int(score.group(1)), int(score.group(2))] if score else None,
                     "games": {A["id"]: {"played": int(gp.group(2)), "max": int(gp.group(3)), "left": int(gp.group(1))},
                               B["id"]: {"played": int(gp.group(4)), "max": int(gp.group(5)), "left": int(gp.group(6))}} if gp else None,
                     "totals": totals})

# the matchup page sometimes leaves out records: keep the last known ones
try:
    prev = {t["id"]: t for t in json.load(open(OUT)).get("teams", [])}
except Exception:
    prev = {}
for T in teams.values():
    if "record" not in T and T["id"] in prev and "record" in prev[T["id"]]:
        T["record"], T["place"] = prev[T["id"]]["record"], prev[T["id"]].get("place")

# pairings for the rest of the regular season, for matchup prep and the playoff race. They're set for the
# season, so weeks read before are kept
try:
    seen = {int(w): p for w, p in (json.load(open(OUT)).get("sched") or {}).items()}
except Exception:
    seen = {}
sched = {}
for w in range(week + 1, 27):
    if w in seen and w > week + 2:
        sched[str(w)] = seen[w]
        continue
    try:
        pairs = sorted(set(re.findall(rf"matchup\?week={w}&(?:amp;)?mid1=(\d+)&(?:amp;)?mid2=(\d+)",
                                      get(f"{BASE}?matchup_week={w}"))))
        if not pairs:
            break
        sched[str(w)] = [[int(a), int(b)] for a, b in pairs]
    except Exception as e:
        print("no pairings for week", w, e)

# league calendar: playoff weeks, IL slots, active roster spots (lineup and bench), and each remaining week's dates.
# Weeks run Monday to Sunday, except the one with the All-Star break, which runs two weeks; checked against the playoffs' last day.
cal = {}
try:
    st = text(get(f"{BASE}/settings"))
    m = re.search(r"Playoffs:\s*(\d+) teams - Weeks? ([\d, and]+?) \(ends \w+, (\w{3}) (\d+)\)", st)
    po = [int(x) for x in re.findall(r"\d+", m.group(2))] if m else []
    slots = re.search(r"Roster\s+Positions:\s*([A-Za-z, ]+?)\s+Players", st)
    spots = slots.group(1).replace(" ", "").split(",") if slots else []
    il = spots.count("IL")
    import datetime as dt
    today = dt.date.today()
    mon = dt.datetime.strptime(f"{days[0][1]}/{today.year}", "%m/%d/%Y").date() if days else None
    if mon and mon - today > dt.timedelta(days=180):
        mon = mon.replace(year=today.year - 1)
    elif mon and today - mon > dt.timedelta(days=180):
        mon = mon.replace(year=today.year + 1)
    nba = json.load(open(os.path.join(os.path.dirname(OUT), "schedule.json")))
    per_day = {}
    for gs in nba.values():
        for g in gs:
            per_day[g[0]] = per_day.get(g[0], 0) + 1
    gameless = sorted(d for d in (str(mon + dt.timedelta(days=i)) for i in range(200)) if not per_day.get(d)) if mon else []
    # first day of a 3+ day gap with no games (the All-Star break)
    brk = next((d for d in gameless if all(str(dt.date.fromisoformat(d) + dt.timedelta(days=k)) in gameless for k in range(3))), None)
    weeks, start, w = {}, mon, week
    while start and w <= (max(po) if po else week + 15):
        end = start + dt.timedelta(days=6)
        if brk and start <= dt.date.fromisoformat(brk) <= end:
            end += dt.timedelta(days=7)
        weeks[str(w)] = [str(start), str(end)]
        start, w = end + dt.timedelta(days=1), w + 1
    mx = re.search(r"Max Acquisitions per Week:\s*(\d+)", st)
    cal = {"po": po, **({"pon": int(m.group(1))} if m else {}), "il": il, **({"act": len(spots) - il} if spots else {}), "weeks": weeks, **({"maxadds": int(mx.group(1))} if mx else {})}
    if m and po and weeks.get(str(max(po))):
        last = dt.datetime.strptime(f"{m.group(3)} {m.group(4)} {weeks[str(max(po))][1][:4]}", "%b %d %Y").date()
        if str(last) != weeks[str(max(po))][1]:
            print("calendar check failed:", weeks[str(max(po))], "vs", last)
            cal["weeks"] = {}
except Exception as e:
    print("no league calendar", e)

# adds each team has made this week (the weekly add limit), newest first from the transactions list,
# and everyone picked up in the last few days, also across weeks (the recap's streamers)
adds, picked = {}, {}
try:
    import datetime as dt
    mon_s = (cal.get("weeks") or {}).get(str(week), [None])[0]
    if mon_s:
        mon = dt.date.fromisoformat(mon_s); today = dt.date.today(); done = False
        since = min(mon, today - dt.timedelta(days=5))
        for off in range(0, 200, 25):
            h = get(f"{BASE}/transactions?transactionsfilter=add" + (f"&count={off}" if off else ""))
            rows = re.findall(r"<tr>(.*?)</tr>", h, flags=re.S)
            if not rows:
                break
            for row in rows:
                tm = re.search(r'class="Tst-team-name" href="[^"]*/(\d+)"', row)
                ts = re.search(r'F-timestamp[^>]*>\s*(\w{3} \d+), (\d+):\d+ ([ap]m)', row)
                if not tm or not ts:
                    continue
                # a commissioner's roster fix isn't a move of that team and doesn't use up an add
                if "by Commissioner" in row:
                    continue
                d = dt.datetime.strptime(f"{ts.group(1)} {today.year}", "%b %d %Y").date()
                if d > today + dt.timedelta(days=1):
                    d = d.replace(year=today.year - 1)
                # the fantasy day rolls over at 3 AM: a move at 2:22 am Monday still counts toward the week before
                if ts.group(3) == "am" and int(ts.group(2)) % 12 < 3:
                    d -= dt.timedelta(days=1)
                if d < since:
                    done = True
                    break
                for nm, h6 in re.findall(r'target="sports">([^<]+)</a>.*?<h6[^>]*>([^<]*)</h6>', row, flags=re.S):
                    if not h6.strip().startswith("To"):
                        move = [str(d), html.unescape(nm.strip())]
                        picked.setdefault(tm.group(1), []).append(move)
                        if d >= mon:
                            adds.setdefault(tm.group(1), []).append(move)
            # a page can list fewer than 25 moves while older ones still follow, so only the date ends it
            if done:
                break
except Exception as e:
    print("no transactions", e)

# dropped players still on waivers, and the day each one clears: nobody can add them before that day
wv = {}
try:
    import datetime as dt
    today = dt.date.today()
    for off in range(0, 100, 25):
        h = get(f"{BASE}/players?status=W" + (f"&count={off}" if off else ""))
        n = 0
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", h, flags=re.S):
            nm = re.search(r'class="[^"]*\bname\b[^"]*"[^>]*>([^<]+)</a>', row)
            m = re.search(r">\s*W \((\w{3} \d+)\)", row)
            if not nm or not m:
                continue
            n += 1
            d = dt.datetime.strptime(f"{m.group(1)} {today.year}", "%b %d %Y").date()
            if d < today - dt.timedelta(days=30):
                d = d.replace(year=today.year + 1)
            wv[html.unescape(nm.group(1).strip())] = str(d)
        if n < 25:
            break
except Exception as e:
    print("no waivers", e)

# what every team did in the finished weeks (games and category totals, and who played whom), for the playoff race and
# the weekly totals. Each week is read once, and last week again in the first days of a new one, when stat corrections come in
past_file = os.path.join(os.path.dirname(OUT) or ".", "weeks.json")
try:
    saved = json.load(open(past_file))
    past, met = saved["w"], saved.get("m") or {}
except Exception:
    past, met = {}, {}
try:
    import datetime as dt
    for w in range(1, week):
        done = len(past.get(str(w), {})) == len(teams) and not (w == week - 1 and dt.date.today().weekday() < 3)
        if done and met.get(str(w)):
            continue
        pairs = sorted(set(re.findall(rf"matchup\?week={w}&(?:amp;)?mid1=(\d+)&(?:amp;)?mid2=(\d+)", get(f"{BASE}?matchup_week={w}"))))
        if len(pairs) * 2 == len(teams):
            met[str(w)] = [[int(a), int(b)] for a, b in pairs]
        if done:
            continue
        rows = {}
        for a, b in pairs:
            t = text(get(f"{BASE}/matchup?week={w}&mid1={a}&mid2={b}"))
            gp = re.search(GAMES, t)
            for tid, g in ((int(a), 2), (int(b), 4)):
                x = cat_totals(teams[tid]["name"], t)
                if x and gp and "-" not in x["pts"]:
                    rows[str(tid)] = [int(gp.group(g)), *map(int, x["fgma"].split("/")), *map(int, x["ftma"].split("/")), *(int(x[k]) for k in CAT_COLS[4:])]
        if len(rows) == len(teams):
            past[str(w)] = rows
        else:
            print("week", w, "incomplete:", len(rows), "teams")
    json.dump({"w": past, "m": met}, open(past_file, "w"), separators=(",", ":"))
except Exception as e:
    print("no past weeks", e)

json.dump({"updated": int(time.time() * 1000), "week": week, "days": [f"{d} {md}" for d, md in days],
           "teams": list(teams.values()), "matchups": matchups, "sched": sched, "adds": adds, "picked": picked, "wv": wv, **cal}, open(OUT, "w"), indent=1)
print("week", week, "-", len(teams), "teams,", len(matchups), "matchups")
