"""Pull the season DURANT H2H rank of every player for each team build (one or two punted categories)
from the rankings page in $RANKINGS_URL, and write data/builds.json:
{"updated": ms, "names": [...], "rank": {"": [...], "AST": [...], "PTS+AST": [...]}, "value": {same keys}}.
Every list follows the order of "names". The key "" is no punt, taken in the same pull so ranks compare fairly.
Turnovers are left out: DURANT H2H already ignores them. Runs once a day at most."""
import json, os, sys, time
from concurrent.futures import ThreadPoolExecutor
from itertools import combinations

from fetch_ranks import WANT, fields, num, post, session, table

OUT = sys.argv[1] if len(sys.argv) > 1 else "data/builds.json"
MAX_AGE = 20 * 3600
# category -> its number on the rankings page, in the order the build names use
CATS = {"FG%": 7, "FT%": 8, "3PM": 2, "PTS": 1, "REB": 3, "AST": 4, "STL": 5, "BLK": 6}

def fresh():
    try:
        with open(OUT) as fh:
            return time.time() - json.load(fh)["updated"] / 1000 < MAX_AGE
    except (OSError, ValueError, KeyError, TypeError):
        return False

def read(h):
    """name -> (rank, value). The value column is the third one with or without a punt."""
    rows = table(h)
    hdr = rows[0]
    rank, name = hdr.index("Rank"), hdr.index("Name")
    val = next(i for i, x in enumerate(hdr) if x.lower().startswith(("value", "puntv")))
    return {r[name]: (int(r[rank]), num(r[val])) for r in rows[1:] if len(r) >= len(hdr) and r[rank].isdigit()}

def build(h, cats):
    punt = {f"cat_{CATS[c]}": str(CATS[c]) for c in cats}
    page = post(h, list(punt)[-1], dict(WANT, **punt))
    got = {k: v for k, v in fields(page).items() if k.startswith("cat_") or k in WANT}
    if got != dict(WANT, **punt):
        sys.exit(f"Build settings did not stick for {'+'.join(cats)}: {got}")
    return read(page)

def main():
    if fresh():
        print("Builds are less than a day old, skipping")
        return
    h = session()
    base = read(h)
    names = sorted(base, key=lambda n: base[n][0])
    if len(names) < 100:
        sys.exit(f"Too few players: {len(names)}")
    combos = [(c,) for c in CATS] + list(combinations(CATS, 2))
    with ThreadPoolExecutor(2) as ex:
        got = {"": base, **dict(zip(map("+".join, combos), ex.map(lambda c: build(h, c), combos)))}
    for k, v in got.items():
        if len(v) < len(names) * .95:
            sys.exit(f"Too few players for {k}: {len(v)}")
    out = {"updated": int(time.time() * 1000), "names": names,
           "rank": {k: [v.get(n, (None, None))[0] for n in names] for k, v in got.items()},
           "value": {k: [v.get(n, (None, None))[1] for n in names] for k, v in got.items()}}
    with open(OUT, "w") as fh:
        json.dump(out, fh, separators=(",", ":"))
    print(len(combos), "builds,", len(names), "players")

if __name__ == "__main__":
    main()
