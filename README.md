<div align="center">

<h1>BALL x PIT Planner</h1>

<p>
  <strong>Lay out your BALL x PIT town for bigger harvests.</strong><br/>
  Open your save in the browser, let the planner search for a better layout, watch the harvest before and after,
  and put the new town back into your game.
</p>

<p>
  <a href="LICENSE"><img alt="Licence: MIT" src="https://img.shields.io/badge/licence-MIT-blue"></a>
  <a href="https://ballxpit.alldonesites.com"><img alt="Runs in your browser" src="https://img.shields.io/badge/site-runs%20in%20your%20browser-e8b13a"></a>
  <a href="https://github.com/jonathanavis96/ballxpit-planner/releases"><img alt="Helper: Windows .exe" src="https://img.shields.io/badge/helper-Windows%20.exe-lightgrey"></a>
  <img alt="Engine: Rust and WebAssembly" src="https://img.shields.io/badge/engine-Rust%20%2B%20WebAssembly-b7410e">
  <img alt="Game data: version 1.308" src="https://img.shields.io/badge/game%20data-v1.308-6f42c1">
  <img alt="Unofficial fan tool" src="https://img.shields.io/badge/unofficial-fan%20tool-555">
</p>

<p>
  <a href="#quickstart">Quickstart</a> &middot;
  <a href="#screens">Screens</a> &middot;
  <a href="#how-it-works">How it works</a> &middot;
  <a href="#speed">Speed</a> &middot;
  <a href="#measured-results">Measured results</a> &middot;
  <a href="#what-the-helper-touches">What the helper touches</a> &middot;
  <a href="#faq">FAQ</a>
</p>

<img src="docs/assets/replay.gif" alt="The planner's own replay of one harvest on its sample town: the save on the left, the layout a search found on the right, workers bouncing through both, and the town's value an hour rolling up to 1,715 now and 2,309 with the new layout (+594.5 gold equivalents an hour, simulated)." width="100%">

<sub>The site's own replay of one harvest on its sample town, before and after a search, with the town's value an hour
rolling up. Drawn by the planner; no game art.</sub>

</div>

## The forecast is the harvest

<img src="docs/assets/chart-forecast-exact.svg" alt="Bar chart, 4 Dec 2026: for each of 12 helper harvests the forecast wheat, wood and stone equal the game's to the unit; the game's gold falls in or near the forecast range." width="100%">

With the helper aiming, the engine forecast wheat, wood and stone **to the unit** on 12 of the 31 harvests of 4 Dec
2026. Gold is a range: the game rolls each Gold Mine hit. Rerun the biggest (the last bars) from a clone:
`scripts/reproduce-1357.sh` (Rust and jq).

## Quickstart

| 1. Open the site | 2. Find a better layout | 3. Put it in your game |
|---|---|---|
| <https://ballxpit.alldonesites.com>: **Try the demo**, or **Load save** | **Optimise** → **Search**: the harvest before and after, and the moves | Download the new save, or let the helper write it and harvest |

Your save stays on your computer:
`%USERPROFILE%\AppData\LocalLow\Kenny Sun\BALL x PIT\meta1.yankai`. The helper is optional (Windows, one `.exe` from
[Releases](https://github.com/jonathanavis96/ballxpit-planner/releases)): [helper/README.md](helper/README.md).

## Screens

<table>
  <tr>
    <td width="50%"><img src="docs/assets/result.png" alt="The result of a search on the sample town: the town value an hour before and after, the gain per resource, and the first steps to move the buildings."></td>
    <td width="50%"><img src="docs/assets/buy-next.png" alt="Buy next: buildings and upgrades ranked by what each adds to the town's value an hour, with Buy and Upgrade buttons."></td>
  </tr>
  <tr>
    <td><b>Result</b>: the gain an hour, per resource, and the moves.</td>
    <td><b>Buy next</b>: what to buy for the most gain.</td>
  </tr>
  <tr>
    <td><img src="docs/assets/characters.png" alt="Characters: levels, unlocks and who to play next."></td>
    <td><img src="docs/assets/apply.png" alt="The Apply sheet: download the new save with the original as a backup, or have the helper write it."></td>
  </tr>
  <tr>
    <td><b>Characters</b>: levels, unlocks, who to play next.</td>
    <td><b>Apply</b>: the new save, with your original as a backup.</td>
  </tr>
  <tr>
    <td><img src="docs/assets/town-map.png" alt="The Town sheet: the sample town on a grid map, each building at its true size and turn."></td>
    <td><img src="docs/assets/town-3d.png" alt="The same town in 3D, drawn with the planner's own art."></td>
  </tr>
  <tr>
    <td><b>Town</b>: every building at its true size and turn; drag one and the score follows.</td>
    <td><b>3D</b>: the same town to turn and zoom.</td>
  </tr>
</table>

## How it works

```mermaid
flowchart LR
  A["Your save"] --> B["Rust engine<br/>search"] --> C["Helper writes<br/>the layout"] --> D["Exact<br/>launch"] --> E["Replay<br/>check"]
```

The engine scores each layout by a simulated harvest that follows every bounce in the game's own 32-bit physics. By
hand it scores a spread of shots (about ±6°); with the helper aiming (the planned angle, a fixed frame time) there is
one exact run, and the helper backs the save up before it writes. The four pieces and the hard problems:
[docs/how-it-works.md](docs/how-it-works.md).

## Speed

<img src="docs/assets/chart-search-speed.svg" alt="Bar chart of layouts tried a second on one core, sample town: in the browser 732 aiming by hand and 2,018 with the helper aiming; on the helper's native engine 1,024 and 2,343." width="100%">

With the helper aiming, each layout is scored on one exact run instead of a spread of shots, so a search tries
**2.3 to 2.8x** as many layouts a second. With the helper connected the search runs on its native engine, here
1.2 to 1.4x the browser's speed. The site runs one search per core.

<img src="docs/assets/chart-harvest-time.svg" alt="Stacked bars of five live harvest jobs on 4 Dec 2026: at a normal frame time the flight took 46 to 48 s and the job 61 to 62 s; with the fast harvest the flight took 5.3 and 6.8 s and the job 26 and 34 s, including a game restart." width="100%">

The optional **Fast harvest** runs the flight at 1/25 s of game time a frame: **46 to 48 s became 5 to 7 s**, and a
whole job, restart included, about 30 s. It costs **-3 % to +0 %** of a harvest's value.

## Measured results

<img src="docs/assets/chart-forecast-all.svg" alt="Dot chart of game minus forecast for all 31 fixed-frame helper harvests of 4 Dec 2026, per resource: most dots on zero, the largest misses +17 and +24 stone and +11 wheat." width="100%">

Every helper harvest of 4 Dec at a fixed frame time: 12 of 31 exact on all three; over all 31 the forecast was off by
**2.2 %** of the wheat, **1.2 %** of the wood and **1.2 %** of the stone.

<details>
<summary>How each number was measured</summary>

| What | Result | How |
|---|---|---|
| Headline harvest | wheat **153**, wood **130**, stone **315**: forecast = game; gold **859** forecast (754 to 969), **847** in the game | 4 Dec 2026, 13:57, helper from its source of that day (before release v0.2.22): written aim, fixed 1/240 s frames. `bxp forecast` from the save before (3 h 47 min of town time before the launch, 13,625 s of it offline), at the launch the game recorded; game = save after minus save before. Inputs: [`data/fixtures/harvests/n-20261204-1357/`](data/fixtures/harvests/n-20261204-1357) |
| Every helper harvest that day | 12 of 31 exact on wheat, wood and stone | The same forecast for each harvest at a fixed frame time, with the engine of that day ([data](docs/assets/data/forecast-4dec.json)) |
| Search speed | One core, sample town: browser **732** (hand) / **2,018** (helper); native **1,024** / **2,343** layouts a second | `web/app/scripts/native-search-check.ts`, two 20 s runs per bar on a Ryzen 7 9850X3D, mean shown; runs of one bar differ by up to 27 % ([data](docs/assets/data/search-speed.json)). The site's own figure, layouts per CPU-second over 60 s on four towns, is 3.9x to 11.5x for helper aim |
| Fast harvest | flight 46.0 to 47.8 s → 5.3 and 6.8 s; job 61 to 62 s → 26 and 34 s | The helper `.exe`'s own step log, five live jobs on 4 Dec 2026 ([data](docs/assets/data/harvest-time-4dec.json)) |
| What fast costs | -3 % to +0 % of a harvest's value | 64 hand-aim runs at 1/25 s against 1/240 s, on one real town and nine benchmark towns |
| Sample town (the GIF) | 1,715 → 2,309 gold equivalents an hour (+35 %) | The demo's own search on the live site, 4 Dec 2026: the planner's simulation, not a measured harvest; a search is random |

The charts are drawn from those data files by `python3 scripts/readme-charts.py`.

</details>

## What the helper touches

| | What |
|---|---|
| **Reads** | Your save folder; the game window's pixels on its own monitor; the running game's memory (the aim, the harvest state), read-only |
| **Writes to the save** | Only after a full copy of the save folder, with the game closed: building positions and turns, the harvest launch spot and angle, the worker order, the Gatherer's Hut direction, which character works each building, and purchases you press (Buy, Upgrade) at the game's own prices. Any other changed byte is refused. |
| **Writes to the game's memory** | Two values, around the launch only, both put back after: Unity's frame time (`Time.captureDeltaTime`) and the aim (`InputMgr.LastControlType` and `BasePlayer._lastAimDir`). Only in the game build it knows; otherwise it writes nothing there and aims with a mouse click. |
| **Runs** | The game, through Steam (closed the normal way before a write, started again after); a recording only when you switch Record on. |
| **Never** | Injects code, calls functions in the game, or changes the game's installed files. It installs an update only when it is signed with the project's release key. |

The helper runs on the PC with the game and answers only on `127.0.0.1`, only to the planner's page, only with its token.

<details>
<summary>Back up and restore by hand</summary>

The Apply sheet always offers your original save next to the new one. To put a new save in:

1. Close the game and wait a few seconds, so Steam finishes syncing to Steam Cloud.
2. Keep the backup file somewhere safe.
3. Replace `meta1.yankai` with the new file. Leave `meta1_backup.yankai` alone: it is the game's own last save.
4. Start the game. If Steam asks which copy to keep, choose **the copy on this computer**.

To undo, close the game and put the backup back as `meta1.yankai`. The helper does all of this itself, and its
**Restore** button puts any of its copies back.

</details>

Details: [helper/README.md](helper/README.md). To report a problem privately: [SECURITY.md](SECURITY.md).

## FAQ

<details><summary><b>Is this made by the game's developers?</b></summary>

No. It is an unofficial fan tool, not affiliated with or endorsed by the developers or publisher of BALL x PIT.
</details>

<details><summary><b>Is my save uploaded anywhere?</b></summary>

No. The site reads it in your browser. The helper keeps its backups on your own PC.
</details>

<details><summary><b>Do I need the helper?</b></summary>

No. Everything but the game controls (writing the save, harvesting for you, one-click buying) works without it.
</details>

<details><summary><b>Why is gold a range when I aim by hand?</b></summary>

A hand-aimed shot varies by a few degrees, so the planner shows the spread of many shots. With the helper aiming there
is one exact run.
</details>

<details><summary><b>What happens after a game update?</b></summary>

The data is from version 1.308. The helper writes to the game's memory only in the build it knows; otherwise it aims
with a mouse click. Every save the planner writes is read back and checked. Regenerating the data:
[tools/README.md](tools/README.md#regenerating-the-game-data).
</details>

<details><summary><b>Mac, Linux or the Steam Deck?</b></summary>

The site runs in any modern browser. The helper `.exe` is for Windows; its source runs with Python 3.10+
([helper/README.md](helper/README.md)).
</details>

<details><summary><b>Is any of the game's art or text in here?</b></summary>

The site's icons and pictures are all drawn for the planner, and the data files hold only numbers and names it computes
with. One exception: the helper recognises the game's screens by comparing them with small crops of them, kept in
[`data/ref/`](data/ref) (menu buttons, dialog titles, building tiles at map size, patches of scenery) and bundled in the
helper `.exe`. Those crops are the game's own art and belong to its owners. With the helper connected, the 3D view can
also show art from your own installed copy, labelled as such; none of that is stored or published.
</details>

<details><summary><b>Can I help?</b></summary>

Yes: bug reports, numbers from your own harvests, fixes. See [CONTRIBUTING.md](CONTRIBUTING.md).
</details>

## Development

    rustup target add wasm32-unknown-unknown
    cargo install wasm-bindgen-cli --version 0.2.108
    (cd engine-rs && cargo test --release && bash wasm/build.sh)   # the engine, as WebAssembly
    cd web && npm ci
    npm run dev            # http://localhost:5173
    npm test               # typecheck + app tests
    npm run build -w app   # static site in web/app/dist/

| Folder | What |
|---|---|
| [`engine-rs/`](engine-rs) | The engine in Rust: save reader and writer, scoring, the harvest simulator, the search (`wasm/` for the site, `cli/` its command line) |
| [`web/app/`](web) | The site (Preact + Vite), static files on Cloudflare Workers (`web/app/cloudflare.config.ts`) |
| [`helper/`](helper) | The optional helper, Python standard library; [`packaging/`](packaging) builds the `.exe` (`python3 -m helper selftest`) |
| [`tools/`](tools) | The Python originals the engine was ported from, the save writer the helper uses, the game-data extraction |
| [`docs/`](docs) | [contracts.md](docs/contracts.md) (the shapes shared by all three), [how-it-works.md](docs/how-it-works.md), the README's charts and their data |

Tests that need a real save look for `data/raw/save/meta1.yankai` (git-ignored) and skip without it. Releases:
[CHANGELOG.md](CHANGELOG.md).

## Licence

MIT, for this project's own code and drawings ([LICENSE](LICENSE), [NOTICE](NOTICE)). BALL x PIT and its art, audio
and text belong to their owners. The only pieces of it here are the helper's screen crops in `data/ref/` (see the FAQ),
which the MIT licence does not cover.
