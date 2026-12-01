"""PLAYOFF POOL: one set of picks for the whole playoffs (the skill is guessing which teams go deep).

Before April this runs as a PREVIEW: "if the playoffs started today", using today's real standings
(top 3 of each division + 2 wild cards per conference, NHL bracket format). A simulator plays the
playoffs out with fake games so you can see the pool mid-playoffs. In April the same page will use
the real bracket and real games.

Picks: 2 from each of 4 tiers (players from the 16 playoff teams only). Same scoring as the weekly pool:
goal 2 · assist 1 · overtime +1 · shorthanded +1.
"""
import json
import math
import random
import time
from pathlib import Path

from . import game, nhl

PLAYOFF_DIR = nhl.ROOT / "data" / "playoffs"
TIER_SIZES = (12, 24, 36, 48)
PICKS_PER_TIER = 2
BOTS = {
    "CHALK BOT": "the best scorers in each tier",
    "DEEP RUN BOT": "players from the teams most likely to go deep (best records)",
    "HOT HAND BOT": "whoever scored the most in the last 2 weeks",
    "RANDOM BOT": "random picks (the luck test)",
}
STAGES = [("before", "Before puck drop"), ("r1", "After round 1"), ("r2", "Round 2, midway"),
          ("r3", "Conference finals"), ("final", "Cup Final done")]


def _path() -> Path:
    return PLAYOFF_DIR / "preview.json"


def _bracket_from_standings() -> tuple[dict, list]:
    st = nhl._get("https://api-web.nhle.com/v1/standings/now", 3600)["standings"]
    teams = {}
    for s in st:
        a = s["teamAbbrev"]["default"]
        teams[a] = dict(abbrev=a, name=s["teamName"]["default"], conf=s["conferenceName"], div=s["divisionName"],
                        pts=s["points"], gp=s["gamesPlayed"], pct=s["pointPctg"], wins=s.get("wins", 0),
                        losses=s.get("losses", 0), otl=s.get("otLosses", 0),
                        divseq=s["divisionSequence"], wcseq=s["wildcardSequence"], confseq=s["conferenceSequence"])
    series = []
    for conf in ("Eastern", "Western"):
        cteams = [t for t in teams.values() if t["conf"] == conf]
        divs = sorted({t["div"] for t in cteams})
        leaders = {d: sorted((t for t in cteams if t["div"] == d), key=lambda t: t["divseq"])[:3] for d in divs}
        wc = sorted((t for t in cteams if t["wcseq"] in (1, 2)), key=lambda t: t["wcseq"])
        if len(wc) < 2 or any(len(v) < 3 for v in leaders.values()):
            continue
        d1, d2 = sorted(divs, key=lambda d: leaders[d][0]["confseq"])   # d1 = division with the better winner
        for d, opp in ((d1, wc[1]), (d2, wc[0])):                      # best winner plays WC2
            l = leaders[d]
            series.append(dict(conf=conf, div=d, top=l[0]["abbrev"], bot=opp["abbrev"], top_seed=f"{d[:3].upper()}1", bot_seed=f"WC{2 if opp is wc[1] else 1}"))
            series.append(dict(conf=conf, div=d, top=l[1]["abbrev"], bot=l[2]["abbrev"], top_seed=f"{d[:3].upper()}2", bot_seed=f"{d[:3].upper()}3"))
    for t in teams.values():
        t["seed"] = None
    for s in series:
        teams[s["top"]]["seed"] = s["top_seed"]
        teams[s["bot"]]["seed"] = s["bot_seed"]
    return teams, series


def build_preview(force: bool = False) -> dict:
    """Bracket + tiers + bot picks, rebuilt from today's standings every 6 hours (keeps your picks)."""
    old = json.loads(_path().read_text()) if _path().exists() else None
    if old and not force and time.time() - old.get("built", 0) < 6 * 3600:
        return old
    teams, series = _bracket_from_standings()
    playoff_teams = {s["top"] for s in series} | {s["bot"] for s in series}
    season = nhl.season_id(game.today().isoformat())
    rows = nhl.skater_stats(f"seasonId={season} and gameTypeId=2")
    two_wk = (game.today().toordinal() - 14)
    from datetime import date
    hot = {r["playerId"]: r for r in nhl.skater_stats(
        f'gameTypeId=2 and gameDate>="{date.fromordinal(two_wk).isoformat()}" and gameDate<="{game.today().isoformat()}"')}
    players, seen = [], set()
    for r in rows:
        team = (r.get("teamAbbrevs") or "").split(",")[-1].strip()
        if r["playerId"] in seen or team not in playoff_teams or (r.get("gamesPlayed") or 0) < 5:
            continue
        seen.add(r["playerId"])
        gp = r["gamesPlayed"]
        h = hot.get(r["playerId"])
        players.append(dict(id=r["playerId"], name=r["skaterFullName"], team=team, pos=r.get("positionCode", ""),
                            gp=gp, rate=round(game.pool_points_rate(r), 3), season_pts=r.get("points", 0),
                            hot=round(game.pool_points_rate(h), 3) if h and h.get("gamesPlayed", 0) >= 3 else 0.0,
                            g_rate=(r.get("goals") or 0) / gp, a_rate=(r.get("assists") or 0) / gp,
                            sh_rate=(r.get("shPoints") or 0) / gp, seed=teams[team]["seed"], team_pct=teams[team]["pct"]))
    players.sort(key=lambda p: (-p["rate"], -p["season_pts"]))
    tiers, i = [], 0
    for n in TIER_SIZES:
        tiers.append(players[i:i + n])
        i += n
    pool = dict(built=time.time(), season=season, teams={a: teams[a] for a in playoff_teams}, series=series,
                tiers=tiers, entries={})
    valid = {p["id"] for t in tiers for p in t}
    if old and "YOU" in old.get("entries", {}) and all(pid in valid for pid in old["entries"]["YOU"]["picks"]):
        pool["entries"]["YOU"] = old["entries"]["YOU"]
    for bot in BOTS:
        pool["entries"][bot] = dict(kind="bot", picks=_bot_picks(bot, tiers))
    PLAYOFF_DIR.mkdir(parents=True, exist_ok=True)
    _path().write_text(json.dumps(pool))
    return pool


def _bot_picks(bot: str, tiers: list[list[dict]]) -> list[int]:
    out, rng = [], random.Random(f"playoffs-{bot}")
    for tier in tiers:
        if bot == "CHALK BOT":
            order = sorted(tier, key=lambda p: -p["rate"])
        elif bot == "DEEP RUN BOT":
            order = sorted(tier, key=lambda p: (-p["team_pct"], -p["rate"]))
        elif bot == "HOT HAND BOT":
            order = sorted(tier, key=lambda p: (-p["hot"], -p["rate"]))
        else:
            order = rng.sample(tier, len(tier))
        out += [p["id"] for p in order[:PICKS_PER_TIER]]
    return out


def set_picks(picks: list[int]) -> tuple[bool, str]:
    pool = build_preview()
    if len(set(picks)) != len(picks):
        return False, "same player twice"
    for k, tier in enumerate(pool["tiers"]):
        ids = {p["id"] for p in tier}
        n = sum(pid in ids for pid in picks)
        if n != PICKS_PER_TIER:
            return False, f"pick exactly {PICKS_PER_TIER} from tier {k + 1} (you have {n})"
    if len(picks) != PICKS_PER_TIER * len(pool["tiers"]):
        return False, "some picks aren't in the playoff tiers"
    pool["entries"]["YOU"] = dict(kind="you", picks=picks)
    _path().write_text(json.dumps(pool))
    return True, "saved"


# ---------------------------------------------------------------- the simulator (fake games)
def _poisson(rng: random.Random, lam: float) -> int:
    l, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= l:
            return k
        k += 1


def simulate(pool: dict, stage: str, seed: int) -> dict:
    """Play the bracket with fake games up to `stage`. Returns series results + every player's points."""
    rng = random.Random(seed)
    teams = pool["teams"]
    roster: dict[str, list[dict]] = {}
    for t in pool["tiers"]:
        for p in t:
            roster.setdefault(p["team"], []).append(p)
    pts: dict[int, dict] = {}
    games_played: dict[str, int] = {a: 0 for a in teams}
    stop = {"before": (0, 0), "r1": (1, 99), "r2": (2, 4), "r3": (3, 99), "final": (4, 99)}[stage]

    def play_game(a: str, b: str) -> str:
        pa = 0.5 + 1.2 * (teams[a]["pct"] - teams[b]["pct"])
        win = a if rng.random() < min(0.72, max(0.28, pa)) else b
        ot = rng.random() < 0.22
        for t in (a, b):
            games_played[t] += 1
            for p in roster.get(t, []):
                g, a_ = _poisson(rng, p["g_rate"] * 0.92), _poisson(rng, p["a_rate"] * 0.92)
                sh = 1 if (g or a_) and rng.random() < p["sh_rate"] / max(0.05, p["g_rate"] + p["a_rate"]) else 0
                d = pts.setdefault(p["id"], dict(pts=0, g=0, a=0, ot=0, sh=0))
                d["g"] += g; d["a"] += a_; d["sh"] += sh
                d["pts"] += 2 * g + a_ + sh
        if ot:   # the OT winner: one of the winning team's best scorers, +1 bonus on top
            cands = sorted(roster.get(win, []), key=lambda p: -p["g_rate"])[:6]
            if cands:
                p = rng.choice(cands)
                d = pts.setdefault(p["id"], dict(pts=0, g=0, a=0, ot=0, sh=0))
                d["g"] += 1; d["ot"] += 1; d["pts"] += 3
        return win

    rounds = []
    cur = [dict(s) for s in pool["series"]]
    for rnd in range(1, 5):
        if rnd > stop[0]:
            break
        res = []
        for s in cur:
            wa = wb = 0
            limit = stop[1] if rnd == stop[0] else 99
            n = 0
            while wa < 4 and wb < 4 and n < limit:
                if play_game(s["top"], s["bot"]) == s["top"]:
                    wa += 1
                else:
                    wb += 1
                n += 1
            res.append(dict(s, top_wins=wa, bot_wins=wb, winner=s["top"] if wa == 4 else s["bot"] if wb == 4 else None))
        rounds.append(res)
        if any(r["winner"] is None for r in res):
            break
        nxt = []
        if rnd < 3:     # winners meet inside their own half of the conference bracket
            for k in range(0, len(res), 2):
                a, b = res[k]["winner"], res[k + 1]["winner"]
                if teams[b]["pct"] > teams[a]["pct"]:
                    a, b = b, a
                nxt.append(dict(conf=res[k]["conf"], top=a, bot=b, top_seed=teams[a]["seed"], bot_seed=teams[b]["seed"]))
        elif rnd == 3:
            a, b = res[0]["winner"], res[1]["winner"]
            if teams[b]["pct"] > teams[a]["pct"]:
                a, b = b, a
            nxt.append(dict(conf="Final", top=a, bot=b, top_seed=teams[a]["seed"], bot_seed=teams[b]["seed"]))
        cur = nxt
    if not rounds:
        rounds = [[dict(s, top_wins=0, bot_wins=0, winner=None) for s in pool["series"]]]
    out_teams = set()
    for r in rounds:
        for s in r:
            if s["winner"]:
                out_teams.add(s["bot"] if s["winner"] == s["top"] else s["top"])
    return dict(rounds=rounds, pts=pts, out=sorted(out_teams), games_played=games_played,
                champion=rounds[-1][0]["winner"] if len(rounds) == 4 else None)


def view(stage: str = "before", seed: int = 1) -> dict:
    pool = build_preview()
    sim = simulate(pool, stage, seed)
    players = {p["id"]: dict(p, tier=k + 1) for k, t in enumerate(pool["tiers"]) for p in t}
    alive_series = {}
    for r in sim["rounds"]:
        for s in r:
            for t, w, l in ((s["top"], s["top_wins"], s["bot_wins"]), (s["bot"], s["bot_wins"], s["top_wins"])):
                opp = s["bot"] if t == s["top"] else s["top"]
                if s["winner"] is None:
                    txt = f"vs {opp}: " + ("series starts" if w + l == 0 else "tied %d-%d" % (w, l) if w == l else
                                           ("leads %d-%d" % (w, l) if w > l else "trails %d-%d" % (w, l)))
                elif s["winner"] == t:
                    txt = f"beat {opp} 4-{l}"
                else:
                    txt = f"lost to {opp} {w}-4"
                alive_series[t] = txt
    entries = []
    for name, e in pool["entries"].items():
        ros = []
        for pid in e["picks"]:
            p = players.get(pid)
            if not p:
                continue
            s = sim["pts"].get(pid, dict(pts=0, g=0, a=0, ot=0, sh=0))
            ros.append(dict(id=pid, name=p["name"], team=p["team"], pos=p["pos"], tier=p["tier"], seed=p["seed"],
                            alive=p["team"] not in sim["out"], series=alive_series.get(p["team"], ""),
                            games=sim["games_played"].get(p["team"], 0), **s))
        entries.append(dict(name=name, kind=e["kind"], about=BOTS.get(name, ""), roster=ros,
                            pts=sum(r["pts"] for r in ros), alive=sum(r["alive"] for r in ros)))
    entries.sort(key=lambda x: (-x["pts"], -x["alive"], x["name"]))
    for x in entries:
        x["rank"] = 1 + sum(1 for y in entries if y["pts"] > x["pts"])
    teams = [dict(t) for t in pool["teams"].values()]
    return dict(preview=True, stage=stage, stages=STAGES, seed=seed, season=pool["season"], teams=teams,
                rounds=sim["rounds"], out=sim["out"], champion=sim["champion"], entries=entries,
                tiers=pool["tiers"], picks_per_tier=PICKS_PER_TIER, you="YOU",
                built=game.iso_utc(pool["built"]))
