"""Turn data/games.json (from analyze.py) into self-contained HTML reports.

  python fairplay/build_report.py            writes reports/<pgn folder>.html and reports/all.html
  python fairplay/build_report.py --force    rewrite every report, even unchanged ones
"""
import argparse
import json
import math
from pathlib import Path
import re
import statistics as st
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PIECES = HERE / "pieces.svg"
MATE = 10000
SCALE = 150          # eval -> expected score, fitted on the Trap Door training data
BOOK_PLIES = 8       # first 4 moves each are not counted
DECIDED_CP = 600     # positions already decided are not counted
CRITICAL = 10        # best move is at least this many win% points better than the 2nd
THRESH = [(15, "blunder"), (10, "mistake"), (5, "inaccuracy")]


def win(cp):
    cp = max(-2000, min(2000, cp))
    return 100 / (1 + math.exp(-cp / SCALE))


def accuracy(loss):
    return max(0.0, min(100.0, 103.1668 * math.exp(-0.04354 * loss) - 3.1669))


def terminal_cp(g):
    """Score of the final position for the side that just moved."""
    rs = g["result_state"]
    if rs["result"] in ("1-0", "0-1"):
        return MATE
    return 0


def moves_for(g, eng):
    an = g["analysis"][eng]
    out = []
    n = len(g["moves"])
    for ply in range(n):
        lines = an[ply]
        if not lines:
            out.append(None)
            continue
        mv = g["moves"][ply]
        best = lines[0][1]
        scores = {m: cp for m, cp in lines}
        if mv in scores:
            played = scores[mv]
            rank = 1 + sum(1 for _, cp in lines if cp > played)
        else:
            nxt = an[ply + 1] if ply + 1 < len(an) else None
            played = -nxt[0][1] if nxt else terminal_cp(g)
            rank = 6  # outside the top 5 (with fewer than 5 lines every legal move is listed)
        loss = max(0.0, win(best) - win(played))
        cls = next((name for t, name in THRESH if loss >= t), "")
        gap = win(lines[0][1]) - win(lines[1][1]) if len(lines) > 1 else 0.0
        counted = ply >= BOOK_PLIES and g["nlegal"][ply] > 1 and abs(best) < DECIDED_CP
        out.append(dict(ply=ply, best=lines[0][0], bestcp=best, cp=played, rank=rank, loss=round(loss, 2),
                        acc=round(accuracy(loss), 1), cls=cls, gap=round(gap, 2), counted=counted,
                        critical=counted and gap >= CRITICAL, time=g["spent"][ply] if ply < len(g["spent"]) else None,
                        phase="book" if ply < BOOK_PLIES else ("pre-drop" if g["left"][ply] > 0 else "post-drop")))
    return out


def spearman(xs, ys):
    if len(xs) < 5:
        return None
    def ranks(v):
        order = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        i = 0
        while i < len(v):
            j = i
            while j + 1 < len(v) and v[order[j + 1]] == v[order[i]]:
                j += 1
            for k in range(i, j + 1):
                r[order[k]] = (i + j) / 2
            i = j + 1
        return r
    rx, ry = ranks(xs), ranks(ys)
    try:
        return round(st.correlation(rx, ry), 2)
    except st.StatisticsError:
        return None


def summarize(recs, other=None):
    """recs: this player's move records for one engine; other: same plies from the other engine."""
    c = [r for r in recs if r and r["counted"]]
    s = dict(moves=len([r for r in recs if r]), counted=len(c))
    if not c:
        return s
    for k in (1, 2, 3):
        s[f"t{k}"] = round(100 * sum(r["rank"] <= k for r in c) / len(c), 1)
    s["avg_loss"] = round(st.mean(r["loss"] for r in c), 2)
    s["acc"] = round(st.mean(r["acc"] for r in c), 1)
    for _, name in THRESH:
        s[name] = sum(r["cls"] == name for r in c)
    s["error_rate"] = round(100 * sum(bool(r["cls"]) for r in c) / len(c), 1)
    s["blunder_rate"] = round(100 * s["blunder"] / len(c), 1)
    crit = [r for r in c if r["critical"]]
    s["critical"] = len(crit)
    s["critical_found"] = sum(r["rank"] == 1 for r in crit)
    streak = best = 0
    for r in recs:
        if r and r["counted"]:
            streak = streak + 1 if r["rank"] == 1 else 0
            best = max(best, streak)
    s["streak"] = best
    times = [r["time"] for r in c if r["time"] is not None]
    if times:
        s["time_mean"] = round(st.mean(times), 1)
        s["time_median"] = round(st.median(times), 1)
        s["time_cv"] = round(st.pstdev(times) / st.mean(times), 2) if st.mean(times) > 0 else None
        s["time_vs_gap"] = spearman([r["time"] for r in c if r["time"] is not None],
                                    [r["gap"] for r in c if r["time"] is not None])
        fast = [r for r in crit if r["time"] is not None and r["time"] < 2.0]
        s["critical_fast"] = sum(r["rank"] == 1 for r in fast)
    phases = {}
    for ph in ("book", "pre-drop", "post-drop"):
        pr = [r for r in recs if r and r["phase"] == ph]
        if pr:
            pc = [r for r in pr if r["counted"]]
            phases[ph] = dict(moves=len(pr), time=round(sum(r["time"] or 0 for r in pr), 1),
                              acc=round(st.mean(r["acc"] for r in pc), 1) if pc else None,
                              t1=round(100 * sum(r["rank"] == 1 for r in pc) / len(pc), 1) if pc else None)
    s["phases"] = phases
    if other is not None:
        split = dict(n=0, this=0, other=0, neither=0)
        for r in c:
            o = other[r["ply"]]
            if o and o["best"] != r["best"]:
                split["n"] += 1
                mv = r["_move"]
                split["this" if mv == r["best"] else "other" if mv == o["best"] else "neither"] += 1
        s["split"] = split
    return s


def build(data):
    games = data["games"]
    players = {}
    for gi, g in enumerate(games):
        recs = {e: moves_for(g, e) for e in ("nnue", "classical")}
        for e in recs:
            for r in recs[e]:
                if r:
                    r["_move"] = g["moves"][r["ply"]]
        g["recs"] = {e: [None if r is None else {k: v for k, v in r.items() if k != "_move"} for r in recs[e]]
                     for e in recs}
        g["summary"] = {}
        for side, name in ((0, g["tags"].get("White", "?")), (1, g["tags"].get("Black", "?"))):
            g["summary"][side] = {}
            for e, o in (("nnue", "classical"), ("classical", "nnue")):
                mine = [r if r and r["ply"] % 2 == side else None for r in recs[e]]
                g["summary"][side][e] = summarize(mine, recs[o])
                players.setdefault(name, {}).setdefault(e, []).extend(r for r in mine if r)
            players[name].setdefault("games", []).append(gi)
        del g["analysis"]
    agg = {}
    for name, d in players.items():
        agg[name] = dict(games=d["games"])
        for e, o in (("nnue", "classical"), ("classical", "nnue")):
            # cross-engine split needs per-game alignment; sum the per-game splits instead
            s = summarize(d[e])
            sp = dict(n=0, this=0, other=0, neither=0)
            for gi in d["games"]:
                g = games[gi]
                side = 0 if g["tags"].get("White") == name else 1
                for k, v in g["summary"][side][e].get("split", {}).items():
                    sp[k] += v
            s["split"] = sp
            agg[name][e] = s
    for name in agg:
        for e in ("nnue", "classical"):
            agg[name][e].pop("phases", None)
    return dict(meta=data["meta"], games=games, players=agg,
                rules=dict(book_plies=BOOK_PLIES, decided_cp=DECIDED_CP, critical=CRITICAL, scale=SCALE,
                           thresholds={n: t for t, n in THRESH}))


def render(data, out):
    report = build(data)
    svg = PIECES.read_text(encoding="utf-8")
    svg = svg[svg.index("<defs>"): svg.index("</svg>")]
    html = (HERE / "template.html").read_text(encoding="utf-8")
    html = html.replace("<!--PIECES-->", f'<svg width="0" height="0" style="position:absolute">{svg}</svg>')
    html = html.replace("/*DATA*/null", json.dumps(report, separators=(",", ":")).replace("</", "<\\/"))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    print(f"  wrote {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out} "
          f"({out.stat().st_size // 1024} KB, {len(report['games'])} games)")


def game_ids(text):
    return set(re.findall(r"chess\.com/variants/game/(\d+)", text))


def main():
    ap = argparse.ArgumentParser(description="One report per pgn/ subfolder, plus all.html with every game.")
    ap.add_argument("--db", type=Path, default=ROOT / "data" / "games.json")
    ap.add_argument("--out-dir", type=Path, default=ROOT / "reports")
    ap.add_argument("--force", action="store_true", help="rewrite reports even if their games have not changed")
    args = ap.parse_args()
    data = json.loads(args.db.read_text())
    groups = {"all": data["games"]}
    for g in data["games"]:
        folder = g["file"].split("/")[0] if "/" in g["file"] else "unsorted"
        groups.setdefault(folder, []).append(g)
    for name, games in groups.items():
        out = args.out_dir / f"{name}.html"
        ids = {re.search(r"game/(\d+)", g["site"]).group(1) for g in games}
        if out.exists() and not args.force and game_ids(out.read_text(encoding="utf-8")) == ids:
            print(f"  {out.name}: unchanged ({len(games)} games), kept as is")
            continue
        render(dict(meta=data["meta"], games=[json.loads(json.dumps(g)) for g in games]), out)


if __name__ == "__main__":
    main()
