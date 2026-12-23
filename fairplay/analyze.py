"""Analyse Trap Door PGNs (chess.com variants export) for fair-play statistics.

Every position is searched with MultiPV 5 by two engines: the Gen 2 NNUE nets and the
classical evaluation. Output is one JSON file that report.html reads.

  python fairplay/analyze.py                      add games in pgn/ not yet in data/games.json
  python fairplay/analyze.py --fresh --depth 16   re-analyse everything from scratch
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine" / ("windows/trapdoor_v1.exe" if sys.platform == "win32" else "linux/trapdoor_v1_linux")
NETS = ROOT / "engine" / "nets" / "gen2"
DB = ROOT / "data" / "games.json"
MULTIPV = 5
MATE = 10000
ENDINGS = {"R": "resigned", "D": "draw agreed", "T": "lost on time"}
VALUES = {"p": 1, "n": 3, "b": 3, "r": 5, "q": 9, "k": 0}
TAG = re.compile(r'\[(\w+)\s+"([^"]*)"\]')
TOKEN = re.compile(r"(\{[^}]*\})|(\d+(?:\.(?:\.\.)?|:[WB]\.))|(1-0|0-1|1/2-1/2|\*)|([^\s{}]+)")


class Uci:
    def __init__(self, nnue):
        self.p = subprocess.Popen([str(ENGINE)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, text=True, bufsize=1,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.send("uci"); self.until("uciok")
        for opt in ("UCI_Variant value trapdoor", "Threads value 1", "Hash value 64",
                    f"MultiPV value {MULTIPV}"):
            self.send("setoption name " + opt)
        if nnue:
            self.send(f"setoption name BeforeNNUE value {NETS / 'before.bin'}")
            self.send(f"setoption name SixNNUE value {NETS / 'six.bin'}")
        self.send("isready"); self.until("readyok")

    def send(self, s):
        self.p.stdin.write(s + "\n"); self.p.stdin.flush()

    def until(self, prefix, sink=None):
        for line in self.p.stdout:
            if line.startswith(prefix):
                return line.rstrip("\n")
            if sink is not None:
                sink(line.rstrip("\n"))
        raise RuntimeError("engine exited")

    def position(self, moves):
        self.send("position startpos" + (" moves " + " ".join(moves) if moves else ""))

    def state(self, moves):
        self.position(moves)
        self.send("trapstate")
        _, fen, _key, left, check, reason, result, *choices = self.until("trapstate\t").split("\t")
        return dict(fen=fen, left=int(left), check=check == "1", reason=reason, result=result,
                    legal=dict(c.split(":", 1) for c in choices))

    def analyse(self, moves, depth):
        """MultiPV lines from the side to move's view: [(uci, cp)], best first."""
        self.send("ucinewgame")
        self.position(moves)
        lines = {}

        def sink(line):
            if not line.startswith("info") or " multipv " not in line or " pv " not in line:
                return
            f = line.split()
            if "bound" in f[:f.index("pv")] or int(f[f.index("depth") + 1]) != depth:
                return
            k = f.index("score")
            kind, val = f[k + 1], int(f[k + 2])
            cp = val if kind == "cp" else (MATE - abs(val)) * (1 if val > 0 else -1)
            lines[int(f[f.index("multipv") + 1])] = (f[f.index("pv") + 1], cp)

        self.send(f"go depth {depth}")
        self.until("bestmove", sink)
        return [lines[i] for i in sorted(lines)]

    def close(self):
        try:
            self.send("quit"); self.p.wait(timeout=5)
        except Exception:
            self.p.kill()


def parse_pgn(text):
    tags = dict(TAG.findall(text))
    body = TAG.sub("", text)
    sans, clocks = [], []
    for comment, _num, result, san in TOKEN.findall(body):
        if comment:
            m = re.search(r"%clk (\d+):(\d+):([\d.]+)", comment)
            if m and len(clocks) < len(sans):
                clocks.append(int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]))
        elif san:
            sans.append(san)
    # chess.com ends a game by resignation, agreed draw or timeout with a bare "R" / "D" / "T" move.
    end = None
    if sans and sans[-1] in ENDINGS:
        end = ENDINGS[sans.pop()]
        clocks = clocks[:len(sans)]
    return tags, sans, clocks, end


def replay(eng, sans):
    """Map SAN to engine moves under Trap Door rules, and record every position.

    Stops early when the engine scores the game as over, or when chess.com allowed a move the
    engine's rules don't (the reason is returned)."""
    moves, states, stop = [], [eng.state([])], None
    for i, san in enumerate(sans):
        if states[-1]["result"] != "*":
            stop = f"engine scores the game as over ({states[-1]['reason']})"
            break  # e.g. bare kings; chess.com played on
        legal = states[-1]["legal"]
        norm = san.replace("0", "O").rstrip("+#!?")
        move = next((m for m, s in legal.items() if s.rstrip("+#!?") == norm), None)
        if move is None:
            num = f"{i // 2 + 1}{'...' if i % 2 else '.'}"
            stop = (f"rules differ at {num} {san}: chess.com allowed it, the engine only allows "
                    + ", ".join(sorted(legal.values())[:6]))
            break
        moves.append(move)
        states.append(eng.state(moves))
    return moves, states, stop


def material(fen):
    board = fen.split()[0]
    w = sum(VALUES[c.lower()] for c in board if c.isalpha() and c.isupper())
    b = sum(VALUES[c] for c in board if c.isalpha() and c.islower())
    return w, b


def squares(fen):
    out, rank = {}, 7
    for row in fen.split()[0].split("/"):
        f = 0
        for c in row:
            if c.isdigit():
                f += int(c)
            else:
                if c.isalpha():
                    out["abcdefgh"[f] + str(rank + 1)] = c
                f += 1
        rank -= 1
    return out


def rim(sq):
    return sq[0] in "ah" or sq[1] in "18"


def drop_losses(states, moves):
    """Material each side had on the rim when it fell (pieces, after the last pre-drop move)."""
    for i in range(len(moves)):
        if states[i]["left"] > 0 and states[i + 1]["left"] == 0:
            board = squares(states[i]["fen"])
            src, dst = moves[i][:2], moves[i][2:4]
            piece = board.pop(src)
            if len(moves[i]) > 4:
                piece = moves[i][4].upper() if piece.isupper() else moves[i][4]
            board[dst] = piece
            lost = {"w": [], "b": []}
            for sq, c in board.items():
                if rim(sq):
                    lost["w" if c.isupper() else "b"].append(c)
            return dict(ply=i + 1, white="".join(sorted(lost["w"])), black="".join(sorted(lost["b"])),
                        white_value=sum(VALUES[c.lower()] for c in lost["w"]),
                        black_value=sum(VALUES[c] for c in lost["b"]))
    return None


def worker(job):
    """Analyse one position with both engines. Runs in a pool process."""
    global ENGINES
    if "ENGINES" not in globals():
        ENGINES = {"nnue": Uci(True), "classical": Uci(False)}
    moves, depth = job
    return {name: eng.analyse(moves, depth) for name, eng in ENGINES.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pgn-dir", type=Path, default=ROOT / "pgn", help="searched recursively")
    ap.add_argument("--glob", default="*.pgn")
    ap.add_argument("--out", type=Path, default=DB)
    ap.add_argument("--depth", type=int, default=16)
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    ap.add_argument("--limit", type=int, help="Only the first N positions of each game (for testing)")
    ap.add_argument("--merge", type=Path, default=DB,
                    help="Existing results: analyse only games not in it, then add them (default data/games.json)")
    ap.add_argument("--fresh", action="store_true", help="Ignore existing results and analyse every game")
    args = ap.parse_args()
    if args.fresh or not args.merge.exists():
        args.merge = None
    old = json.loads(args.merge.read_text()) if args.merge else None
    if old and old["meta"]["depth"] != args.depth:
        ap.error(f"{args.merge} was analysed at depth {old['meta']['depth']}; use --depth {old['meta']['depth']}")
    known = {g["site"] for g in old["games"]} if old else set()

    rules = Uci(False)
    games, jobs = [], []
    for path in sorted(args.pgn_dir.rglob(args.glob)):
        tags, sans, clocks, end = parse_pgn(path.read_text(encoding="utf-8"))
        site = tags.get("Site", "")
        if site in known or any(g["site"] == site for g in games):
            continue  # already analysed, or the same game saved twice
        moves, states, stop = replay(rules, sans)
        if stop and stop.startswith("rules differ"):
            print(f"  skipped {site or path.name}: {stop}", flush=True)
            continue
        if stop:
            print(f"  {path.name}: stopped after {len(moves)} plies, {stop}", flush=True)
        ignored = len(sans) - len(moves)
        sans, clocks = sans[:len(moves)], clocks[:len(moves)]
        base = int(tags.get("TimeControl", "180+0").split("+")[0])
        inc = float(tags.get("TimeControl", "180+0").split("+")[1]) if "+" in tags.get("TimeControl", "") else 0
        spent, last = [], {0: base, 1: base}
        for i, c in enumerate(clocks):
            spent.append(round(max(0.0, last[i % 2] - c + (inc if i > 1 else 0)), 3))
            last[i % 2] = c
        g = dict(file=path.relative_to(args.pgn_dir).as_posix(), site=site, tags=tags, end=end, ignored=ignored, stop=stop, sans=sans, moves=moves,
                 clocks=clocks, spent=spent, fens=[s["fen"] for s in states],
                 left=[s["left"] for s in states], nlegal=[len(s["legal"]) for s in states],
                 result_state=dict(result=states[-1]["result"], reason=states[-1]["reason"]),
                 drop=drop_losses(states, moves))
        games.append(g)
        last_pos = len(moves) if states[-1]["result"] == "*" else len(moves) - 1
        for ply in range(last_pos + 1):
            if args.limit is None or ply < args.limit:
                jobs.append((len(games) - 1, ply, moves[:ply]))
    rules.close()
    if not games:
        print("no new games to analyse")
        return
    print(f"{len(games)} new games, {len(jobs)} positions, depth {args.depth}, {args.workers} workers"
          + (f" ({len(known)} already analysed in {args.merge.name})" if old else ""), flush=True)

    t0 = time.monotonic()
    for g in games:
        g["analysis"] = {"nnue": [None] * len(g["fens"]), "classical": [None] * len(g["fens"])}
    with ProcessPoolExecutor(args.workers) as pool:
        done = 0
        for (gi, ply, _), res in zip(jobs, pool.map(worker, [(m, args.depth) for _, _, m in jobs],
                                                     chunksize=1)):
            for name, lines in res.items():
                games[gi]["analysis"][name][ply] = lines
            done += 1
            if done % 50 == 0 or done == len(jobs):
                el = time.monotonic() - t0
                print(f"  {done}/{len(jobs)} positions, {el:.0f}s, ETA {el / done * (len(jobs) - done):.0f}s",
                      flush=True)
    meta = dict(depth=args.depth, multipv=MULTIPV, engine=ENGINE.name, nets="gen2",
                generated=time.strftime("%Y-%m-%d %H:%M"), seconds=round(time.monotonic() - t0))
    if old:
        meta["seconds"] += old["meta"].get("seconds", 0)
        games = old["games"] + games
    args.out.write_text(json.dumps(dict(meta=meta, games=games), separators=(",", ":")))
    print(f"wrote {args.out} in {meta['seconds']}s")


if __name__ == "__main__":
    main()
