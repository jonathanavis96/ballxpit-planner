<div align="center">

<h1>BALL x PIT Planner</h1>

<p><strong>Find a better layout for your BALL x PIT town, and see the harvest before you play it.</strong></p>

<p>
  <a href="https://github.com/jonathanavis96/ballxpit-planner/releases/latest"><img alt="Latest helper release" src="https://img.shields.io/github/v/release/jonathanavis96/ballxpit-planner?label=helper&color=e8b13a"></a>
  <a href="https://github.com/jonathanavis96/ballxpit-planner/actions/workflows/release.yml"><img alt="Release build" src="https://img.shields.io/github/actions/workflow/status/jonathanavis96/ballxpit-planner/release.yml?label=release%20build"></a>
  <a href="LICENSE"><img alt="Licence: MIT" src="https://img.shields.io/github/license/jonathanavis96/ballxpit-planner?label=licence"></a>
  <a href="https://ballxpit.alldonesites.com"><img alt="Website" src="https://img.shields.io/badge/website-ballxpit.alldonesites.com-e8b13a"></a>
  <img alt="Unofficial fan tool" src="https://img.shields.io/badge/unofficial-fan%20tool-555">
</p>

<p>
  <a href="https://ballxpit.alldonesites.com"><b>Open the planner</b></a> &middot;
  <a href="https://github.com/jonathanavis96/ballxpit-planner/releases/latest">Download the helper</a> &middot;
  <a href="#how-it-works">How it works</a> &middot;
  <a href="#safety-and-privacy">Safety</a> &middot;
  <a href="#faq">FAQ</a>
</p>

<img src="docs/assets/result.png" alt="The planner's result after a search on its sample town: the town's value an hour goes from 1,715 to 2,301 gold equivalents, with the gain per resource, the harvest replayed before and after side by side, the 71 steps to move the buildings, and the launch angle." width="100%">

<sub>The demo's own search on the sample town, on the live site (8 Dec 2026): 14,574 layouts tried. Values are the
planner's simulation, in gold equivalents an hour.</sub>

</div>

BALL x PIT Planner reads your town from your save file and searches for a layout that harvests more. It shows the
harvest before and after, lists the moves, and can put the new layout back into your game. It runs in your browser;
your save file never leaves your computer (with the helper, only the layout a search picks is shared: see
[What is shared](#what-is-shared)). An optional Windows helper can write the layout into the save, aim the launch
exactly and harvest for you.

## Features

- **Layout search.** Tries thousands of layouts of your own town and keeps the one with the best simulated harvest.
- **Exact forecasts.** With the helper aiming, the forecast matches the game: in five live harvests on 8 Dec 2026,
  wood and stone matched to the unit every time, and wheat in 3 of 5.
- **Harvest replay.** Every worker's flight, before and after, side by side, with the resources counting up.
- **Step-by-step moves.** The buildings to move, in order, and the launch angle to aim at.
- **Buy next.** Buildings, plots and upgrades ranked by what each adds an hour and how fast it pays back.
- **Characters.** Who to play next for the unlocks that add the most.
- **Put it in your game.** Download the new save (your original comes with it as a backup), or let the helper write
  it, start the game and harvest.
- **Auto-harvest (helper).** Harvests your town while you are away. It starts only after 10 minutes without input,
  and stops before its next step when you touch the mouse or keyboard. Off until you switch it on.

## Quick start

| 1. Open your town | 2. Search | 3. Put it in your game |
|---|---|---|
| Go to <https://ballxpit.alldonesites.com> and press **Try the demo**, or **Load save** | **Optimise** → **Find a better layout**. Pick how long to search (5 s to 30 min) | **Apply**: download the new save, or let the helper write it and harvest |

Your save is in `%USERPROFILE%\AppData\LocalLow\Kenny Sun\BALL x PIT\meta1.yankai`. The site reads it in the browser.

**The helper (optional, Windows).** Download `ballxpit-helper.exe` from the
[latest release](https://github.com/jonathanavis96/ballxpit-planner/releases/latest) and double-click it. It opens
the planner already connected to your game. It updates itself, and only takes an update signed with the project's
release key. Windows SmartScreen may warn the first time, because the program is not code-signed: choose **More
info**, then **Run anyway**. Details: [helper/README.md](helper/README.md).

## How it works

```mermaid
flowchart LR
  A["Your save"] --> B["Search<br/>(browser or helper)"] --> C["Helper writes<br/>the layout"] --> D["Exact<br/>launch"] --> E["Forecast =<br/>harvest"]
```

- **One engine.** The game's harvest is simulated in Rust, following every bounce in the game's own 32-bit physics.
  The site runs it as WebAssembly in your browser; the helper runs the same code natively. The site, the helper and
  the command line all run the one search in that engine.
- **Exact forecast.** Aiming by hand, a shot varies by a few degrees, so the planner scores a spread of shots. With the
  helper, the aim is written into the game to the bit and every frame is the same length, so there is one run, and it
  is the one the game plays. Gold stays a range: the game rolls each Gold Mine hit at random.
- **What the search keeps (helper aim).** When the helper aims, the search does three more things. If your town has a
  wedge that brings the workers up to top speed (under the Wishing Well, or a gap beside an unbought plot), it keeps
  the wedge and its walls in place, and undoes any move after which the first worker no longer reaches top speed
  within 5 s. It starts with Granite Slabs and Grand Trees off the edge cells where a worker that pierces them flies
  out of the town. After it picks a layout, a tidy pass moves harvesting buildings with nothing in range, and tiles
  that nothing reaches; it keeps the result only when it scores higher.
- **Shared starts.** With the helper, each search shares the layout it picked, and later searches start some of their
  tries from the layouts found for the most similar towns. Your search still scores everything on your own town.

The full story, with the problems that had to be solved for each piece: [docs/how-it-works.md](docs/how-it-works.md).

## Measured results

| What | Result | How it was measured |
|---|---|---|
| Live forecasts, 8 Dec 2026 | **5 of 5** harvests: wood and stone equal to the game's count. Wheat equal in 3; 1 and 23 off in the other two (of 2,010 and 1,464). Total miss over all five: 24 units | Live harvests with the aim written and the helper's Fast harvest on (every frame 1/25 s of game time, so the harvest runs about 8x faster), while building helper v0.2.74 and v0.2.75. The forecast is made at the launch's frame and compared with the game's harvest counter. The first two jobs still read the launch a frame off; their rows are re-run at the right frame |
| Reproduce one yourself | Wheat **153**, wood **130**, stone **315**, as the game counted on 4 Dec 2026 | `scripts/reproduce-1357.sh` (needs Rust and jq) forecasts that harvest from the save before it. Rerun with the engine of 8 Dec: still 153, 130 and 315 |
| Search speed | It depends on the town. Layouts tried in a 30 s search on one core: the sample town (65 buildings and tiles, 9 workers) **12,167** with the helper aiming (about 400 a second), **22,137** by hand (about 740); a late-game town (830 buildings and tiles, 17 workers) **1,461** with the helper aiming (about 50) | 8 Dec 2026: the site's search run natively (`bxp one-search`), one 30 s try per row, on one core of a Ryzen 5 5600X while the PC was busy with other work; the seconds include setup and the tidy pass. The site runs one try per core, less one |
| Edge-safe start | **+3.65 %** on a real late-game town (14 of 16 paired searches better); no change on a 12-town benchmark (-0.11 %) | 16 paired searches of 12,000 moves each, on and off, at 25 frames a second |
| Tidy pass (helper aim) | Kept in **8 of 8** tries of a 2-minute search on a real town (it is kept only when the layout scores higher) | The site's search run natively, 8 tries side by side, 20 % of the time kept for the tidy pass |
| Fast harvest | A harvest's flight went from **46-48 s to 5-7 s**; a whole job, game restart included, about 30 s | The helper's own step log, five live jobs on 4 Dec 2026 ([data](docs/assets/data/harvest-time-4dec.json)) |

Forecasts and searches are simulations; a search is random, so two searches of one town can differ.

## Screenshots

<table>
  <tr>
    <td width="50%"><img src="docs/assets/replay.png" alt="The harvest replay: the save on the left and the new layout on the right, each worker's path drawn, and counters for wheat, wood, stone, gold and build points."></td>
    <td width="50%"><img src="docs/assets/town-map.png" alt="The Town sheet: the sample town on a grid, each building at its true size and turn, the town value an hour and the aim."></td>
  </tr>
  <tr>
    <td><b>Harvest replay</b>: before and after, every bounce.</td>
    <td><b>Town</b>: drag a building and the score follows.</td>
  </tr>
  <tr>
    <td><img src="docs/assets/buy-next.png" alt="Buy next: purchases ranked by gain an hour in gold, with cost, payback time and a Buy button when you can afford it."></td>
    <td><img src="docs/assets/characters.png" alt="Characters: who to play next, each with level, XP to the next unlock and what that unlock adds an hour."></td>
  </tr>
  <tr>
    <td><b>Buy next</b>: what to buy for the most gain.</td>
    <td><b>Characters</b>: who to play next.</td>
  </tr>
  <tr>
    <td><img src="docs/assets/apply.png" alt="The Apply sheet: use the new layout, Harvest now with the helper, and the Auto-harvest switch."></td>
    <td></td>
  </tr>
  <tr>
    <td><b>Apply</b>: the new save, or the helper does it.</td>
    <td></td>
  </tr>
</table>

## Safety and privacy

### What the helper touches

| | What |
|---|---|
| **Reads** | Your save folder; the game window's pixels on its own monitor; the running game's memory (the aim, the harvest state), read-only |
| **Writes to the save** | Only after a full copy of the save folder, with the game closed: building positions and turns, the harvest launch spot and angle, the worker order, the Gatherer's Hut direction, which character works each building, and the purchases and Market sales you press (Buy, Upgrade, Sell) at the game's own prices. Any other changed byte is refused. |
| **Writes to the game's memory** | Two things, only during a harvest the helper runs, both put back after: Unity's frame time (`Time.captureDeltaTime`) and the aim (`InputMgr.LastControlType` and `BasePlayer._lastAimDir`). Only in the game build it knows; otherwise it writes nothing there and aims with a mouse click. |
| **Runs** | The game, through Steam (closed the normal way before a write, started again after); a recording only when you switch Record on. |
| **Never** | Injects code, calls functions in the game, or changes the game's installed files. It installs an update only when it is signed with the project's release key. |

The helper runs on the PC with the game. It answers only on `127.0.0.1`, only to the planner's page, and only with its
token.

### Backups

Every write starts with a full copy of the save folder, and the helper's **Restore** button puts any copy back. The
Apply sheet always offers your original save next to the new one.

<details>
<summary>Put a new save in by hand</summary>

1. Close the game and wait a few seconds, so Steam finishes syncing to Steam Cloud.
2. Keep the backup file somewhere safe.
3. Replace `meta1.yankai` with the new file. Leave `meta1_backup.yankai` alone: it is the game's own last save.
4. Start the game. If Steam asks which copy to keep, choose **the copy on this computer**.

To undo, close the game and put the backup back as `meta1.yankai`.
</details>

### What is shared

- **Your save is never uploaded.** The site reads it in your browser.
- **Usage counts.** The site and the helper count visits, searches, harvests, installs and downloads under a random
  id. No name, no folders, no save; the site keeps no IP address. The site also uses Google Analytics, with cookies.
  To turn the helper's counts off, set `"usage_stats": false` in its `config.json`.
- **Shared layouts (helper only).** When a search ends, the helper shares the layout it picked: your town's building
  types, levels and positions, the plots you own, the launch, the score with the frame rate and aim (helper or hand)
  it was scored at, the search goal, and the helper's version, under a random id. Nothing else.

To report a security problem privately: [SECURITY.md](SECURITY.md).

## FAQ

<details><summary><b>Do I need the helper?</b></summary>

No. Searching, the replay, Buy next and Characters all work in the browser. The helper adds the game controls:
writing the save, exact aim, harvesting for you and one-click buying.
</details>

<details><summary><b>Why is gold a range?</b></summary>

The game rolls each Gold Mine hit at random. Aiming by hand also varies a shot by a few degrees, so the planner shows
the spread of many shots. With the helper aiming, wheat, wood and stone come out as one number.
</details>

<details><summary><b>What happens after a game update?</b></summary>

The data is from game version 1.308. The helper writes to the game's memory only in the build it knows; otherwise it
aims with a mouse click. Every save the planner writes is read back and checked. Regenerating the data:
[tools/README.md](tools/README.md#regenerating-the-game-data).
</details>

<details><summary><b>Mac, Linux or Steam Deck?</b></summary>

The site runs in any modern browser. The helper `.exe` is for Windows; its source runs with Python 3.10+
([helper/README.md](helper/README.md)).
</details>

<details><summary><b>Is any of the game's art or text in here?</b></summary>

The site's icons and pictures are drawn for the planner, and the data files hold only the numbers and names it computes
with. One exception: the helper recognises the game's screens by comparing them with small crops of them, kept in
[`data/ref/`](data/ref) and bundled in the helper `.exe`. Those crops are the game's own art and belong to its owners.
With the helper connected, the 3D view can also show art from your own installed copy, labelled as such; none of that
is stored or published.
</details>

## Building from source

You need Rust (with the `wasm32-unknown-unknown` target), Node.js 24 and Python 3.10+.

    rustup target add wasm32-unknown-unknown
    cargo install wasm-bindgen-cli --version 0.2.108
    (cd engine-rs && cargo test --release && bash wasm/build.sh)   # the engine, and its WebAssembly build
    cd web && npm ci
    npm run dev            # http://localhost:5173
    npm test               # typecheck and app tests
    npm run build -w app   # the static site, in web/app/dist/

| Folder | What |
|---|---|
| [`engine-rs/`](engine-rs) | The engine in Rust: save reader and writer, scoring, the harvest simulator, the search (`wasm/` for the site, `cli/` for the `bxp` command line) |
| [`web/app/`](web/app) | The site (Preact and Vite), served as static files from Cloudflare Workers |
| [`helper/`](helper) | The optional helper in Python (the save work needs only the standard library; reading the screen needs NumPy, SciPy and Pillow); [`packaging/`](packaging) builds the `.exe` (tests: `python3 -m helper selftest`) |
| [`tools/`](tools) | The save writer the helper uses, the game-data extraction, and command-line tools that call the engine |
| [`docs/`](docs) | [how-it-works.md](docs/how-it-works.md), [contracts.md](docs/contracts.md) (the data shapes the three parts share) |

Tests that need a real save look for `data/raw/save/meta1.yankai` (git-ignored) and skip without it. Each helper
release is a `vX.Y.Z` tag; the [release notes](https://github.com/jonathanavis96/ballxpit-planner/releases) say what
changed.

## Contributing

Bug reports, numbers from your own harvests and fixes are welcome. Please read [CONTRIBUTING.md](CONTRIBUTING.md)
first: never attach your save to a public issue. This project follows a [code of conduct](CODE_OF_CONDUCT.md).

## Licence

MIT, for this project's own code and drawings ([LICENSE](LICENSE), [NOTICE](NOTICE)). BALL x PIT and its art, audio
and text belong to their owners. The only pieces of the game here are the helper's screen crops in `data/ref/` (see the
FAQ), which the MIT licence does not cover.

---

<sub>BALL x PIT Planner is an unofficial fan tool. It is not affiliated with or endorsed by the developers or publisher
of BALL x PIT.</sub>
