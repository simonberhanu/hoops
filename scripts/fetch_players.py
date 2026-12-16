"""Build data/players.json (headshot + ESPN id by player) and data/teams.json
(logos and colors) from ESPN's public NBA roster feed."""
import json, re, sys, unicodedata, urllib.request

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

teams, players = {}, {}
for t in get(f"{API}/teams")["sports"][0]["leagues"][0]["teams"]:
    t = t["team"]
    hrefs = [l["href"] for l in t.get("logos", [])]
    pick = lambda part: next((h for h in hrefs if f"/teamlogos/nba/{part}/" in h), hrefs[0] if hrefs else None)
    teams[t["abbreviation"]] = {"id": t["id"], "name": t["displayName"], "color": "#" + t.get("color", "777777"),
                                "logo": pick("500"), "logoDark": pick("500-dark")}
    for a in get(f"{API}/teams/{t['id']}/roster").get("athletes", []):
        players[norm(a["displayName"])] = {"id": a["id"], "name": a["displayName"], "team": t["abbreviation"],
                                           "photo": (a.get("headshot") or {}).get("href")}
# fallback key "~lastname|TEAM" for nicknames (Nic / Nicolas, Herb / Herbert)
seen = {}
for k, v in list(players.items()):
    key = "~" + k.split()[-1] + "|" + v["team"]
    seen[key] = None if key in seen else v
players.update({k: v for k, v in seen.items() if v})
json.dump(teams, open(f"{OUT}/teams.json", "w"), indent=1)
json.dump(players, open(f"{OUT}/players.json", "w"), separators=(",", ":"))
print(len(teams), "teams,", len(players), "players")
