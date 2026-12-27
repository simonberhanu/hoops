"""Write data/injreport.json from the public NBA injury report on site.api.espn.com.

For every listed player: status, body part, side, listed return date and a reason
(injury, injury management, rest, illness, personal), and the listed game status ("des").
Both are classified from the report's wording; none of that wording is stored. Recent team games and back-to-back
history come from data/schedule.json and the box score cache data/box3.json
(a player listed in a box score played that game). "rest" = who tends to sit the second night of
back-to-backs, on the report or not, from the minutes in data/boxu.json.

data/injlog.json remembers since when each injury has been listed, so an old one with a new date or status
isn't taken for a new one: {ESPN id: [[body part, side, first day, last day, day of the game he got hurt in], ...]}, first day "" = before the log."""
import datetime, json, os, re, sys, time, urllib.request
from zoneinfo import ZoneInfo

OUT = sys.argv[1] if len(sys.argv) > 1 else "data"
URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries"
req = urllib.request.Request(URL, headers={"User-Agent": "hoops"})
rep = json.load(urllib.request.urlopen(req, timeout=30))
sched = json.load(open(f"{OUT}/schedule.json"))
box = json.load(open(f"{OUT}/box3.json")) if os.path.exists(f"{OUT}/box3.json") else {}
played = {eid: set(v[1]) for eid, v in box.items()}

def reason(i):
    d = i.get("details") or {}
    ty = (d.get("type") or "").lower()
    txt = " ".join([i.get("shortComment") or "", i.get("longComment") or ""]).lower()
    if re.search(r"injury management|load management|maintenance", txt):
        return "mgmt"
    if ty == "rest" or (ty in ("not injury related", "") and re.search(r"\brest(ing|ed)?\b", txt)):
        return "rest"
    if ty == "illness" or re.search(r"\billness\b", ty):
        return "ill"
    if ty in ("personal", "not injury related"):
        return "pers"
    return "inj"

def designation(i):
    """The status the team listed: OFS, D, Q or P when the report says so, O when he's listed out (not just
    day-to-day), else None. "Day-to-day" on its own isn't a status for the next game."""
    st = (i.get("status") or "").lower()
    fs = (((i.get("details") or {}).get("fantasyStatus") or {}).get("abbreviation") or "").upper()
    if fs == "OFS":
        return "OFS"
    m = re.search(r"\b(questionable|doubtful|probable)\b", (i.get("shortComment") or "").lower())
    if m:
        return m.group(1)[0].upper()
    return "O" if st.startswith("out") else None

EXIT = re.compile(r"won't return|(did not|didn't|never) return|\b(left|leaving|exit(ed|ing)?|departed|tweak(ed)?|injured|hurt|suffered|sustained)\b")
DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]

def hurt_day(i):
    """The day of the game he got hurt in, when the report says he left one or was injured in it."""
    try:
        d = datetime.datetime.fromisoformat((i.get("date") or "").replace("Z", "+00:00")).astimezone(ZoneInfo("America/New_York")).date()
    except ValueError:
        return None
    txt = " ".join([i.get("shortComment") or "", i.get("longComment") or ""]).lower()
    for s in re.split(r"(?<=[.!?])\s+", txt):
        day = re.search(r"\b(" + "|".join(DAYS) + r")\b", s)
        if day and EXIT.search(s):
            return (d - datetime.timedelta(days=(d.weekday() - DAYS.index(day.group(1))) % 7)).isoformat()
    return None

def history(team, pid):
    games = [g for g in sched.get(team, []) if g[5] and g[4] in played]
    gp = [[g[0], int(pid in played[g[4]])] for g in games[-8:]]
    b2b = []
    for a, b in zip(games, games[1:]):
        if (datetime.date.fromisoformat(b[0]) - datetime.date.fromisoformat(a[0])).days == 1:
            b2b.append([b[0], int(pid in played[a[4]]), int(pid in played[b[4]])])
    return gp, b2b[-6:]

def rests():
    """Players who sat the second night of a back-to-back twice or more after playing the first: {ESPN id: [times sat, chances,
    day of his team's last game if he missed it]}. Counts this season with every team he's played for."""
    path = f"{OUT}/boxu.json"
    box = json.load(open(path)) if os.path.exists(path) else {}
    out = {}
    for games in sched.values():
        # minutes of the team's own players in each game: rows are [minutes, ..., side (0 away, 1 home), started]
        g = [(x[0], {p: r[0] for p, r in box[x[4]][1].items() if r[4] == int(x[2])}) for x in games if x[5] and x[4] in box]
        on = lambda pid, j: 0 <= j < len(g) and g[j][1].get(pid, 0) > 0
        for j in range(len(g) - 1):
            if (datetime.date.fromisoformat(g[j + 1][0]) - datetime.date.fromisoformat(g[j][0])).days != 1:
                continue
            for pid, m in g[j][1].items():
                # still on this team if he also played for it just before or after
                if m >= 15 and any(on(pid, k) for k in (j - 1, j - 2, j + 2, j + 3)):
                    n = out.setdefault(pid, [0, 0, None])
                    n[0] += not on(pid, j + 1)
                    n[1] += 1
        for pid in {p for x in g[-6:-1] for p in x[1]}:
            if pid in out and not on(pid, len(g) - 1) and sum(on(pid, len(g) - k) for k in (2, 3, 4, 5)) >= 2:
                out[pid][2] = g[-1][0]
    return {k: v if v[2] else v[:2] for k, v in out.items() if v[0] > 1}

def remember(log, players, day):
    """Add one day's report. The same body part (and side) within two weeks is the same injury."""
    old = lambda d, n: (datetime.date.fromisoformat(day) - datetime.date.fromisoformat(d)).days > n
    for pid, e in players.items():
        ty, sd, hd = e.get("ty"), e.get("sd"), e.get("hd")
        if e["why"] in ("rest", "pers") or not ty:
            continue
        rows = log.setdefault(pid, [])
        row = next((x for x in rows if x[0] == ty and (not x[1] or not sd or x[1] == sd) and not old(x[3], 14)), None)
        if row:
            row[1:] = row[1] or sd, min(row[2], hd or day), max(row[3], day), max(row[4] or "", hd or "") or None
        else:
            rows.append([ty, sd, min(hd or day, day), day, hd])
    return {k: v for k, v in ((k, [x for x in rows if not old(x[3], 45)]) for k, rows in log.items()) if v}

out = {}
for t in rep.get("injuries", []):
    for i in t.get("injuries", []):
        a = i.get("athlete") or {}
        m = re.search(r"/id/(\d+)", json.dumps(a.get("links") or []))
        team = ((a.get("team") or {}).get("abbreviation") or "").upper()
        if not m:
            continue
        d = i.get("details") or {}
        gp, b2b = history(team, m.group(1)) if team in sched else ([], [])
        out[m.group(1)] = {
            "n": a.get("displayName"), "t": team, "st": i.get("status"), "d": (i.get("date") or "")[:10],
            "fs": ((d.get("fantasyStatus") or {}).get("abbreviation")), "ty": d.get("type"),
            "des": designation(i), "dt": d.get("detail"), "sd": d.get("side"), "ret": d.get("returnDate"),
            "why": reason(i), "hd": hurt_day(i), "gp": gp, "b2b": b2b}
if not out:
    sys.exit("No injuries parsed")
json.dump({"updated": int(time.time() * 1000), "p": out, "rest": rests()}, open(f"{OUT}/injreport.json", "w"), separators=(",", ":"))
# a night's games run past midnight: until 6 AM it's still the day before
now = datetime.datetime.now(ZoneInfo("America/New_York")) - datetime.timedelta(hours=6)
log_file = f"{OUT}/injlog.json"
log = json.load(open(log_file)) if os.path.exists(log_file) else {}
json.dump(remember(log, out, now.date().isoformat()), open(log_file, "w"), separators=(",", ":"))
print(len(out), "players on the injury report")
