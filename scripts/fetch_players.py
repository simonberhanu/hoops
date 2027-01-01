"""Build data/players.json (headshots), data/teams.json (logos, colors) and
data/schedule.json (every team's games by US Eastern date) from ESPN's public NBA feed."""
import datetime, json, re, sys, unicodedata, urllib.request
from zoneinfo import ZoneInfo

API = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
OUT = sys.argv[1] if len(sys.argv) > 1 else "data"

def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "hoops"}), timeout=60) as r:
        return json.load(r)

def norm(s):
    s = unicodedata.normalize("NFD", s)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = re.sub(r"[^a-z ]", "", s)
    s = re.sub(r"\b(jr|sr|ii|iii|iv)\b", "", s)
    return " ".join(s.split())

teams, players, schedule = {}, {}, {}
ET = ZoneInfo("America/New_York")
for t in get(f"{API}/teams")["sports"][0]["leagues"][0]["teams"]:
    t = t["team"]
    hrefs = [l["href"] for l in t.get("logos", [])]
    pick = lambda part: next((h for h in hrefs if f"/teamlogos/nba/{part}/" in h), hrefs[0] if hrefs else None)
    teams[t["abbreviation"]] = {"id": t["id"], "name": t["displayName"], "color": "#" + t.get("color", "777777"),
                                "logo": pick("500"), "logoDark": pick("500-dark")}
    games = []
    for e in get(f"{API}/teams/{t['id']}/schedule").get("events", []):
        comp = e["competitions"][0]
        me = next(c for c in comp["competitors"] if c["team"]["abbreviation"] == t["abbreviation"])
        opp = next(c for c in comp["competitors"] if c is not me)
        day = datetime.datetime.fromisoformat(e["date"].replace("Z", "+00:00")).astimezone(ET).date().isoformat()
        res = ""
        if comp.get("status", {}).get("type", {}).get("completed"):
            sc = lambda c: str(int(float((c.get("score") or {}).get("value") or 0)))
            res = ("W " if me.get("winner") else "L ") + sc(me) + "-" + sc(opp)
        # [ET date, opponent, home?, tip-off (UTC), game id, final result]
        games.append([day, opp["team"]["abbreviation"], me["homeAway"] == "home", e["date"], e["id"], res])
    schedule[t["abbreviation"]] = games
    for a in get(f"{API}/teams/{t['id']}/roster").get("athletes", []):
        players[norm(a["displayName"])] = {"id": a["id"], "name": a["displayName"], "team": t["abbreviation"],
                                           "photo": (a.get("headshot") or {}).get("href"), "no": a.get("jersey")}
# fallback key "~lastname|TEAM" for nicknames (Nic / Nicolas, Herb / Herbert)
seen = {}
for k, v in list(players.items()):
    key = "~" + k.split()[-1] + "|" + v["team"]
    seen[key] = None if key in seen else v
players.update({k: v for k, v in seen.items() if v})
json.dump(teams, open(f"{OUT}/teams.json", "w"), indent=1)
json.dump(schedule, open(f"{OUT}/schedule.json", "w"), separators=(",", ":"))
json.dump(players, open(f"{OUT}/players.json", "w"), separators=(",", ":"))
print(len(teams), "teams,", len(players), "players")
