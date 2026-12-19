"""Save today's data files into the Postgres database in $DATABASE_URL, fill in any
missing past days of ranks, and export data/history.json (rank trends and movers).

  python scripts/save_history.py [--backfill]

--backfill also fetches season-to-date and two-week ranks for every past day that the
database doesn't have yet (needs $RANKINGS_URL). Safe to run any number of times."""
import datetime as dt, json, os, sys, time
from zoneinfo import ZoneInfo

import psycopg
from psycopg.types.json import Jsonb

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
ET = ZoneInfo("America/New_York")
TODAY = dt.datetime.now(ET).date()
SEASON = TODAY.year if TODAY.month >= 8 else TODAY.year - 1
STAT_KEYS = ["pts", "tpm", "reb", "ast", "stl", "blk", "fgp", "ftp", "to", "min", "fga", "fta"]


def load(name):
    try:
        with open(os.path.join(DATA, name)) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def rank_rows(day, win, players):
    for p in players:
        yield (day, win, p["name"], p.get("team"), p.get("pos"), p["rank"], p.get("value"), p.get("g"),
               p.get("cats"), Jsonb({k: p[k] for k in STAT_KEYS if p.get(k) is not None}))


UPSERT_RANK = """insert into rank_daily (day, win, player, team, pos, rank, value, g, cats, stats)
values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
on conflict (day, win, player) do update set team=excluded.team, pos=excluded.pos, rank=excluded.rank,
  value=excluded.value, g=excluded.g, cats=excluded.cats, stats=excluded.stats"""


def save_today(cur):
    ranks = load("rankings.json")
    if ranks:
        day = dt.datetime.fromtimestamp(ranks["updated"] / 1000, ET).date()
        for win, players in ranks["ranks"].items():
            cur.executemany(UPSERT_RANK, list(rank_rows(day, win, players)))
        print("ranks saved for", day)

    league = load("league.json")
    if league and league.get("teams"):
        day = dt.datetime.fromtimestamp(league["updated"] / 1000, ET).date()
        cur.execute("delete from roster_daily where day=%s", (day,))
        cur.executemany(
            "insert into roster_daily (day, team_id, team_name, player, slot) values (%s,%s,%s,%s,%s) on conflict do nothing",
            [(day, t["id"], t["name"], p["name"], p.get("slot")) for t in league["teams"] for p in t.get("roster", [])])
        rows = []
        for t in league["teams"]:
            try:
                w, l, tie = (int(x) for x in (t.get("record") or "").split("-"))
            except ValueError:
                w = l = tie = None
            rows.append((day, t["id"], t["name"], t.get("place"), w, l, tie))
        cur.executemany("""insert into standings_daily (day, team_id, team_name, place, wins, losses, ties)
            values (%s,%s,%s,%s,%s,%s,%s) on conflict (day, team_id) do update set team_name=excluded.team_name,
            place=excluded.place, wins=excluded.wins, losses=excluded.losses, ties=excluded.ties""", rows)
        week = league.get("week")
        for m in league.get("matchups") or []:
            if week is None:
                break
            tot, games, score = m.get("totals") or {}, m.get("games") or {}, m.get("score") or [None, None]
            for me, opp, i in ((m["a"], m["b"], 0), (m["b"], m["a"], 1)):
                won, lost = score[i], score[1 - i]
                tied = 9 - won - lost if won is not None and lost is not None else None
                cur.execute("""insert into matchup_week (season, week, team_id, opp_id, cats, opp_cats, won, lost, tied,
                    games_played, updated_at) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
                    on conflict (season, week, team_id) do update set opp_id=excluded.opp_id, cats=excluded.cats,
                    opp_cats=excluded.opp_cats, won=excluded.won, lost=excluded.lost, tied=excluded.tied,
                    games_played=excluded.games_played, updated_at=now()""",
                            (SEASON, week, me, opp, Jsonb(tot.get(str(me)) or {}), Jsonb(tot.get(str(opp)) or {}),
                             won, lost, tied, (games.get(str(me)) or {}).get("played")))
        # earlier weeks are over once a new week shows up
        cur.execute("update matchup_week set final=true where season=%s and week<%s and not final", (SEASON, week))
        print("league saved for", day, "week", week)

    inj = load("injuries.json")
    if inj and inj.get("list"):
        day = dt.datetime.fromtimestamp(inj["updated"] / 1000, ET).date()
        cur.executemany("""insert into injury_daily (day, player, team, code, status) values (%s,%s,%s,%s,%s)
            on conflict (day, player) do update set team=excluded.team, code=excluded.code, status=excluded.status""",
                        [(day, p["name"], p.get("team"), p.get("code"), p.get("status")) for p in inj["list"]])
        print("injuries saved for", day)


def backfill(cur, limit_days=200):
    """Fill in past days: season-to-date ranks as of each day, and the two weeks ending that day."""
    if not os.environ.get("RANKINGS_URL"):
        print("RANKINGS_URL not set, skipping backfill")
        return
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    import fetch_ranks as fr
    h = fr.session()
    h = fr.post(h, "DateFilterControl", dict(fr.WANT, DateFilterControl="DateRange"))
    start = dt.date.fromisoformat(fr.season_start(h) or f"{SEASON}-10-20")
    cur.execute("select day from rank_daily where win='season' group by day having count(*) > 100")
    have = {r[0] for r in cur.fetchall()}
    first = start + dt.timedelta(days=6)  # a week of games before ranks mean much
    want = [first + dt.timedelta(days=i) for i in range((TODAY - first).days)]
    todo = [d for d in want if d not in have][:limit_days]
    print(len(todo), "past days to backfill")
    for d in todo:
        for win, s in (("season", start), ("w2", max(start, d - dt.timedelta(days=13)))):
            h, players = fr.date_range(h, s.isoformat(), d.isoformat())
            if len(players) < 100:
                print("skip", d, win, len(players))
                continue
            cur.executemany(UPSERT_RANK, list(rank_rows(d, win, players)))
        cur.connection.commit()
        print("backfilled", d)


def export(cur, out):
    """Daily season and two-week rank series for every player ranked in the top 400 lately
    or on a roster, plus the biggest movers over the past 7 days."""
    cur.execute("""with recent as (
          select distinct player from rank_daily where day >= current_date - 14 and rank <= 400
          union select distinct player from roster_daily where day >= current_date - 3)
        select r.player, r.win, r.day, r.rank from rank_daily r join recent using (player)
        where r.win in ('season','w2') order by r.player, r.win, r.day""")
    days = set()
    series = {}
    for player, win, day, rank in cur.fetchall():
        days.add(day)
        series.setdefault(player, {}).setdefault(win, {})[day] = rank
    days = sorted(days)
    if not days:
        return
    idx = {d: i for i, d in enumerate(days)}
    players = {}
    for name, wins in series.items():
        entry = {}
        for win, pts in wins.items():
            arr = [None] * len(days)
            for d, r in pts.items():
                arr[idx[d]] = r
            entry[win] = arr
        players[name] = entry

    def moved(win, back=7):
        out = []
        for name, e in players.items():
            arr = e.get(win) or []
            now = arr[-1] if arr else None
            then = next((x for x in reversed(arr[:-back]) if x is not None), None) if len(arr) > back else None
            if now is not None and then is not None and min(now, then) <= 250:
                out.append({"name": name, "now": now, "then": then, "delta": then - now})
        out.sort(key=lambda x: -x["delta"])
        return {"up": out[:15], "down": out[::-1][:15]}

    with open(out, "w") as fh:
        json.dump({"updated": int(time.time() * 1000), "days": [d.isoformat() for d in days],
                   "players": players, "movers": {"season": moved("season"), "w2": moved("w2")}},
                  fh, separators=(",", ":"))
    print("history exported:", len(players), "players,", len(days), "days")


def main():
    url = os.environ.get("DATABASE_URL")
    if not url:
        print("DATABASE_URL not set, skipping")
        return
    with psycopg.connect(url) as conn, conn.cursor() as cur:
        save_today(cur)
        conn.commit()
        if "--backfill" in sys.argv:
            backfill(cur)
            conn.commit()
        export(cur, os.path.join(DATA, "history.json"))


if __name__ == "__main__":
    main()
