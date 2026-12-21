-- hoops database (Postgres). Applied once; scripts/save_history.py fills it.

-- Shared data, written by the scheduled refresh
create table rank_daily (
  day date not null,
  win text not null check (win in ('season','m1','w2','w1')),  -- season = season-to-date as of day
  player text not null,
  team text, pos text,
  rank int not null,
  value real,
  g int,
  cats real[],
  stats jsonb,
  primary key (day, win, player)
);
create index rank_daily_player on rank_daily (player, win, day);

create table roster_daily (
  day date not null, team_id int not null, team_name text, player text not null, slot text,
  primary key (day, team_id, player)
);
create index roster_daily_player on roster_daily (player, day);

create table standings_daily (
  day date not null, team_id int not null, team_name text, place int,
  wins int, losses int, ties int,
  primary key (day, team_id)
);

create table matchup_week (
  season int not null, week int not null, team_id int not null, opp_id int not null,
  cats jsonb, opp_cats jsonb, won int, lost int, tied int, games_played int,
  final boolean not null default false,
  updated_at timestamptz not null default now(),
  primary key (season, week, team_id)
);

create table injury_daily (
  day date not null, player text not null, team text, code text, status text,
  primary key (day, player)
);

-- Your own data (signed in)
create table watchlist (
  user_id text not null, player text not null,
  added_at timestamptz not null default now(),
  primary key (user_id, player)
);

create table player_note (
  user_id text not null, player text not null, body text not null,
  updated_at timestamptz not null default now(),
  primary key (user_id, player)
);

create table trade_log (
  id bigint generated always as identity primary key,
  user_id text not null,
  partner_team_id int,
  give text[] not null default '{}',
  get text[] not null default '{}',
  direction text not null default 'idea' check (direction in ('offered','received','idea')),
  status text not null default 'pending' check (status in ('pending','accepted','declined','countered','withdrawn')),
  verdict text, note text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

-- Alerts
create table push_subscription (
  endpoint text primary key, user_id text not null, keys jsonb not null,
  prefs jsonb not null default '{"injury":true,"minutes":true,"hot_fa":true}',
  created_at timestamptz not null default now()
);

create table alert (
  id bigint generated always as identity primary key,
  kind text not null check (kind in ('injury','ret','minutes','hot_fa','rank')),
  player text, title text not null, body text,
  dedupe_key text unique,
  created_at timestamptz not null default now(),
  sent_at timestamptz
);

-- Server-only settings (push keys). No API access.
create table app_config (key text primary key, value text not null);

-- Access: the hoops API (a Neon Function) uses the owner role and filters by user.
-- Row-level security is on everywhere; only the "your data" tables allow the
-- authenticated role, and only for its own rows.
alter table watchlist alter column user_id set default auth.user_id();
alter table player_note alter column user_id set default auth.user_id();
alter table trade_log alter column user_id set default auth.user_id();
alter table push_subscription alter column user_id set default auth.user_id();
alter table watchlist enable row level security;
alter table player_note enable row level security;
alter table trade_log enable row level security;
alter table push_subscription enable row level security;
create policy own_rows on watchlist for all to authenticated using (user_id = auth.user_id()) with check (user_id = auth.user_id());
create policy own_rows on player_note for all to authenticated using (user_id = auth.user_id()) with check (user_id = auth.user_id());
create policy own_rows on trade_log for all to authenticated using (user_id = auth.user_id()) with check (user_id = auth.user_id());
create policy own_rows on push_subscription for all to authenticated using (user_id = auth.user_id()) with check (user_id = auth.user_id());
grant select, insert, update, delete on watchlist, player_note, trade_log, push_subscription to authenticated;
alter table rank_daily enable row level security;
alter table roster_daily enable row level security;
alter table standings_daily enable row level security;
alter table matchup_week enable row level security;
alter table injury_daily enable row level security;
alter table alert enable row level security;
alter table app_config enable row level security;

-- Which alerts each user has read (Dec 20).
create table alert_read (
  user_id text not null default auth.user_id(),
  alert_id bigint not null references alert(id) on delete cascade,
  read_at timestamptz not null default now(),
  primary key (user_id, alert_id)
);
alter table alert_read enable row level security;
create policy own_rows on alert_read for all to authenticated using (user_id = auth.user_id()) with check (user_id = auth.user_id());
grant select, insert, update, delete on alert_read to authenticated;
