"""Write data/score.json: this week's day-by-day lineups and stat lines for my
team and this week's opponent, read from the league's public team pages
(URL in $LEAGUE_URL). The app adds live box scores for today on top."""
import datetime, html, json, os, re, sys, time, urllib.request
from zoneinfo import ZoneInfo

BASE = os.environ.get("LEAGUE_URL", "").rstrip("/")
OUT = sys.argv[1] if len(sys.argv) > 1 else "data/score.json"
DATA = os.path.dirname(OUT) or "."
ET = ZoneInfo("America/New_York")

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

    today = datetime.datetime.now(ET).date()
    monday = today - datetime.timedelta(days=today.weekday())
    days = [(monday + datetime.timedelta(days=k)).isoformat() for k in range(7)]
    teams = {}
    for tid in (me["id"], opp_id):
        teams[tid] = {"id": tid, "name": names[tid],
                      "days": {d: day_page(tid, d) for d in days if d <= today.isoformat()}}

    json.dump({"updated": int(time.time() * 1000), "week": league.get("week"), "today": today.isoformat(),
               "days": days, "me": me["id"], "opp": opp_id, "teams": teams}, open(OUT, "w"), separators=(",", ":"))
    print("score:", names[me["id"]], "vs", names[opp_id], "-", sum(len(t["days"]) for t in teams.values()), "team-days")

if __name__ == "__main__":
    main()
