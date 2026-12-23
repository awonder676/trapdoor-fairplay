# Trapdoor fair-play analysis

Move-by-move engine analysis of chess.com **Trap Door** games, for checking whether a player's play looks engine-assisted. Every position is searched twice, at depth 16 with MultiPV 5:

- once with the Gen 2 NNUE nets
- once with the classical (hand-written) evaluation

The results go into self-contained HTML reports: one for each batch of games, plus one with every game.

The engine is TrapDoor v1, a build of Fairy-Stockfish with the Trap Door rules. Its source and the NNUE training pipeline are in the [trapdoor](https://github.com/awonder676/trapdoor) repo.

## Layout

```
trapdoor_fairplay/
├── run.bat / run.sh       analyse new PGNs, then build the reports
├── reports/               the viewers: open in a browser, no server needed
│   ├── all.html           every game
│   └── <batch>.html       one per pgn/ subfolder
├── pgn/                   chess.com PGN exports, one file per game, named by game id; one subfolder per batch
│   ├── 2026-12-21_qualifier/
│   ├── 2026-12-22_qualifier/
│   └── ohnomyqueensadge/
├── data/
│   └── games.json         analysis database: every position, both engines, MultiPV 5
├── fairplay/
│   ├── analyze.py         PGN → engine analysis → data/games.json
│   ├── build_report.py    data/games.json → reports/*.html (stats are computed here)
│   ├── template.html      report page (board, move list, charts, stats)
│   └── pieces.svg         piece set inlined into the report
└── engine/
    ├── windows/trapdoor_v1.exe
    ├── linux/trapdoor_v1_linux
    ├── nets/gen2/         before.bin (before the drop) and six.bin (after the drop)
    └── COPYING.txt        GPL v3 (Fairy-Stockfish licence)
```

## Usage

You need Python 3.9 or newer. The scripts use only the standard library.

1. Save chess.com PGN exports in a subfolder of `pgn/`. Each subfolder gets its own report. File names don't matter, because games are identified by their `[Site]` URL.
2. Run the script for your system:

   ```
   run.bat            # Windows: analyses new games, builds the reports, opens all.html
   bash run.sh        # Linux
   ```

Only games that aren't already in `data/games.json` are analysed. A game saved twice is counted once.

A report whose games haven't changed is never rewritten, so earlier reports stay exactly as they were. `python fairplay/build_report.py --force` rebuilds them all, for example after changing the template.

Useful options, passed through to `analyze.py`:

| option | meaning |
|---|---|
| `--workers N` | parallel processes, each running two engines (default: CPU threads − 2) |
| `--depth N` | search depth (default 16; must match the existing database unless `--fresh`) |
| `--fresh` | ignore `data/games.json` and re-analyse everything |
| `--limit N` | only the first N plies of each game, for quick tests |

Depth 16 takes about 0.5 s per position on 12 workers, so a 40-move game takes roughly 40 s.

The Linux binary was built on an x86-64 box with AVX2. If it won't run on your CPU, build `trapdoor_v1_linux` from the trapdoor repo (`build_linux.sh`) and replace it.

## What the report shows

**Games tab**
- **Board:** the trapdoor holes, the last move, and the engine's best move drawn as an arrow.
- **Move list:** each move shows its engine rank (T1–T5, or "6" for outside the top 5) and its error class.
- **Win-chance chart:** both engines, with critical moves marked and the rim drop drawn as a line.
- **Time chart:** seconds spent per move, with White's bars above the axis and Black's below.

**Players tab:** each player's figures across all their games, for NNUE or classical.

**Counted moves.** Book moves (the first 8 plies), forced moves (one legal move) and already-decided positions (|eval| ≥ 600 cp) are left out of the percentages.

| metric | definition |
|---|---|
| T1 / T2 / T3 % | share of counted moves that match the engine's 1st, top-2 or top-3 choice |
| Inaccuracy / mistake / blunder | the move loses ≥ 5 / ≥ 10 / ≥ 15 win-chance points (win% = 100 / (1 + e^(−cp/150))) |
| Accuracy | Lichess-style per-move accuracy from win-chance loss |
| Critical moves | positions where the best move is ≥ 10 win-chance points better than the 2nd; matching T1 here matters more |
| Time vs difficulty | Spearman correlation of time spent with how hard the position is; humans usually think longer on harder moves |
| Time CV | how uneven the time per move is; very even timing can be a sign of relaying moves |
| Engine disagreement | when NNUE and classical prefer different moves, which one the player followed |
| Drop losses | material each side lost on the rim when it fell after Black's 12th move |

These figures are evidence to weigh, not a verdict. Short games, opening preparation and simple positions all raise match rates honestly.

## Games left out

- **132493621:** at the drop, a black pawn on c2 ends up on the new edge. The engine then only allows it to promote, but chess.com let the game go on (13…Ke6), so the game is skipped.
- **131703111** and **131703087:** older games played under the earlier rules, where the rim never drops, so they are skipped.
- **140059656:** analysed up to ply 59, where the engine scores a threefold repetition, though chess.com played on.
