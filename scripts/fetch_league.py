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
        roster.append(r)
    teams[tid] = {"id": tid, "name": name, "roster": roster}

CAT_COLS = ["fgma", "fgp", "ftma", "ftp", "tpm", "pts", "reb", "ast", "stl", "blk", "to"]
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
    gp = re.search(r"(\d+) Remaining (\d+)/(\d+) Games Played (\d+)/(\d+) Remaining (\d+)", t)
    totals = {}
    for T in (A, B):
        m = re.search(re.escape(T["name"]) + r" (\d+/\d+|-/-) ([.\d-]+) (\d+/\d+|-/-) ([.\d-]+)" + r" (\d+|-)" * 7, t)
        if m:
            totals[T["id"]] = dict(zip(CAT_COLS, m.groups()))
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

# pairings for the next two weeks, for matchup prep
sched = {}
for w in (week + 1, week + 2):
    try:
        pairs = sorted(set(re.findall(rf"matchup\?week={w}&(?:amp;)?mid1=(\d+)&(?:amp;)?mid2=(\d+)",
                                      get(f"{BASE}?matchup_week={w}"))))
        if pairs:
            sched[str(w)] = [[int(a), int(b)] for a, b in pairs]
    except Exception as e:
        print("no pairings for week", w, e)

json.dump({"updated": int(time.time() * 1000), "week": week, "days": [f"{d} {md}" for d, md in days],
           "teams": list(teams.values()), "matchups": matchups, "sched": sched}, open(OUT, "w"), indent=1)
print("week", week, "-", len(teams), "teams,", len(matchups), "matchups")
