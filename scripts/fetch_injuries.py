"""Write data/injuries.json: current injury list (status, games-out estimate,
when it was last updated) from the rankings site ($RANKINGS_URL host)."""
import html, json, os, re, sys, time, urllib.parse, urllib.request

URL = urllib.parse.urljoin(os.environ["RANKINGS_URL"], "/injuries.aspx")
OUT = sys.argv[1] if len(sys.argv) > 1 else "data/injuries.json"
req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
h = urllib.request.urlopen(req, timeout=60).read().decode("utf-8", "replace")
clean = lambda s: html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s))).strip()
out = []
for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", h, re.S):
    td = [clean(t) for t in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
    td = [t for t in td if t != ""] if len(td) > 7 else td
    if len(td) < 6 or not re.match(r"^[A-Z]{2,4}$", td[1]):
        continue
    name, team, pos, since, code, status = td[:6]
    g = re.search(r"(\d+)\s*g", code)
    out.append({"name": name, "team": team, "pos": pos, "since": since, "code": code,
                "status": status, "games": int(g.group(1)) if g else None})
if not out:
    sys.exit("No injuries parsed")
json.dump({"updated": int(time.time() * 1000), "list": out}, open(OUT, "w"), indent=0)
print(len(out), "injuries")
