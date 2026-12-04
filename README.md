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
  <a href="#what-is-in-it">What is in it</a> &middot;
  <a href="#how-it-works">How it works</a> &middot;
  <a href="#measured-results">Measured results</a> &middot;
  <a href="#what-the-helper-touches">What the helper touches</a> &middot;
  <a href="#faq">FAQ</a>
</p>

<img src="docs/assets/replay.gif" alt="The planner's own harvest replay on a sample town: before, the workers bounce up one narrow channel (16 building hits, 23 stone, 113 gold); the search then moves 96 buildings; after, the same harvest spreads over the town (50 building hits, 91 stone, 588 gold)." width="100%">

<sub>The site's own replay of one harvest on a sample town, drawn by the planner (no game art).</sub>

</div>

**The planner's forecast is the harvest the game plays.** A live harvest on 4 Dec 2026, the helper aiming: from the
save before it, the engine forecast the wheat, wood and stone to the unit.

| | Forecast | Game |
|---|---|---|
| Wheat | **153** | **153** |
| Wood | **130** | **130** |
| Stone | **315** | **315** |
| Gold | 859 (754 to 969) | 847 |

<sub>Gold is a range: each Gold Mine hit rolls its amount at random in the game. [How it was
measured.](#measured-results)</sub>

Rerun this forecast from a clone of this repository (needs Rust and jq):

```sh
scripts/reproduce-1357.sh
```

## Quickstart

**1. Open <https://ballxpit.alldonesites.com> and pick one of three ways to use it:**

- **Try the demo**: a sample town, no save needed.
- **Plan by hand**: load your save, then move the buildings and aim the harvest yourself.
- **Fully automatic, with the helper**: it backs up your save, writes the new layout, aims and launches the harvest,
  and can harvest by itself while you are away.

**Load save** opens your own:

    %USERPROFILE%\AppData\LocalLow\Kenny Sun\BALL x PIT\meta1.yankai

Your save is read on your computer and never uploaded. Opening it in the planner does not change it.

**2. Find a better layout.** On **Optimise**, choose who aims the harvest (you by hand, or the helper) and how long to
search, then press **Search**. The result plays the harvest before and after, and lists the moves one by one.

**3. Put it in your game**, one of two ways:

| | Manual | Fully automated |
|---|---|---|
| Install | nothing | the helper, one `.exe` |
| Moving the buildings | you, in the game, following the steps; or download the edited save and swap it in | the helper writes the save, restarts the game and presses Continue |
| Aiming the harvest | you, with the aim guide (where to stand, what the aim line must touch) | the helper, at the exact planned angle |
| Backup | your original save is offered next to the new one | a full copy of the save folder before every write, with a Restore button |

**The helper** (optional, Windows): press **Install helper** on the start page, or download `ballxpit-helper.exe` from
[Releases](https://github.com/jonathanavis96/ballxpit-planner/releases), and double-click it. Windows SmartScreen may
warn about a new program: **More info**, then **Run anyway**. It finds your save and Steam by itself, opens the planner
already connected, and stays as an icon by the clock. Setup, settings and its API: [helper/README.md](helper/README.md).

## Screens

<table>
  <tr>
    <td width="50%"><img src="docs/assets/town-map.png" alt="The Town sheet: the sample town on a grid map, each building at its true size and turn, with the town's value per hour and the aim dial beside it."></td>
    <td width="50%"><img src="docs/assets/town-3d.png" alt="The same town in 3D, drawn with the planner's own art."></td>
  </tr>
  <tr>
    <td><b>Town</b>: every building at its true size and turn, what each reaches, and the town's value an hour.</td>
    <td><b>3D</b>: the same town to turn and zoom, in the planner's own art.</td>
  </tr>
  <tr>
    <td><img src="docs/assets/harvest.png" alt="The harvest sheet: a harvest replays on the map, with the value by hand against the helper aiming, and the steps to stand and aim."></td>
    <td><img src="docs/assets/optimise.png" alt="The Optimise sheet after a search: the new layout and the gain over the save."></td>
  </tr>
  <tr>
    <td><b>Harvest</b>: where to stand, the angle, how far off the aim may be, and the harvest played out.</td>
    <td><b>Optimise</b>: a search for a better layout, with the result checked on a replayed harvest.</td>
  </tr>
</table>

## What is in it

| Sheet | What it does |
|---|---|
| **Town** | The town on a map or in 3D; drag a building and the score updates as you go. |
| **Optimise** | Searches for a better layout for your goal (build first, mixed, or resources), in several Web Workers at once, or on the helper's native engine when it is connected. |
| **Harvest** | Where to stand and what the aim line must touch, the worker order, a construction harvest for scaffolds; the harvest replayed. |
| **Apply** | Downloads the edited save with your original as a backup, or has the helper write it. |
| **Buy next** | Which building or upgrade to buy next for the most gain, with one-click Buy and Upgrade through the helper. |
| **Characters** | Levels, unlocks, who to play next, and blueprints still to find. |

The repository:

| Folder | What |
|---|---|
| [`engine-rs/`](engine-rs) | The engine in Rust: save reader and writer, scoring, the harvest simulator, the layout search. `wasm/` builds it for the site, `cli/` is its command line. |
| [`web/app/`](web) | The site (Preact + Vite), served as static files. |
| [`helper/`](helper) | The optional helper, Python standard library; [`packaging/`](packaging) builds the `.exe`. |
| [`tools/`](tools) | The Python originals the engine was ported from, the save writer the helper uses, and the game-data extraction. |
| [`docs/contracts.md`](docs/contracts.md) | The data shapes shared by all three. |

## How it works

1. **Read the save.** `meta1.yankai` is an unencrypted binary file; the engine decodes it in your browser
   (WebAssembly) into buildings, tiles, characters and resources.
2. **Score a town by playing its harvest.** The simulator launches the workers from the save's own launch spot and
   angle and follows every bounce, frame by frame, in the game's own 32-bit floating-point physics, with the game's
   rules for what each building and tile gives. The score is what the town makes an hour, in gold equivalents.
3. **Aim.** By hand, the planner scores a spread of shots around your aim (about ±6°), because a hand-aimed shot lands a
   little differently each time, and shows the range. When the helper aims, it launches at exactly the planned angle at
   a fixed frame time, so there is one run, and it is the one the planner scored.
4. **Search.** The search moves, swaps and turns buildings within the land you own, keeps what scores better on
   replayed harvests, and ends on its time budget. Building sites and character unlocks finish before gold and stone.
5. **Write it back.** The new layout goes into the save field by field, as the game writes it; the file is read back and
   compared, and the writer refuses any change outside its list rather than guess.

The four pieces that make a helper harvest forecast exactly (the aim read from memory, a fixed frame time, the game's
32-bit physics, the aim written and fired), and the hard problems met on the way:
[docs/how-it-works.md](docs/how-it-works.md).

## Measured results

| What | Result | How it was measured |
|---|---|---|
| Harvest forecast, helper aiming | wheat **153**, wood **130**, stone **315**: forecast and game equal; gold **859** forecast (754 to 969) / **847** in the game | A live harvest on 4 Dec 2026, 13:57, the helper run from its source of that day (before release v0.2.22): written aim, fixed 1/240 s frame time. The forecast is the engine's `bxp forecast` from the save before (3 h 47 min of town time before the launch, 13,625 s of it offline), with the launch the game recorded; game = the save after minus the save before |
| Every helper harvest of that day | **12 of 31** exact on wheat, wood and stone; over all 31 the forecast was off by **2.2 %** of the wheat, **1.2 %** of the wood and **1.2 %** of the stone | The same forecast for each of the 31 harvests the helper made with a fixed frame time on 4 Dec 2026, with the engine of the same day |
| Search speed in the browser | **2,877 to 3,581** trial moves a second (demo town, 12 Web Workers, Chromium) | The site's own search, before and after the engine's flight cast (before: 1,184) |
| Search speed, native | **2,289** trial moves a second on one thread (demo town) | The engine's command line, same search |
| Fast harvest (optional) | the harvest's game time runs **7.5 to 9.6x** faster than real time | 1/25 s of game time a frame against the game rendering at 190 to 240 fps; a 48.3 s flight (63.5 s real) would take 5 to 7 s |
| What fast costs | **-3 %** to **+0 %** of a harvest's value | 64 hand-aim runs at 1/25 s against 1/240 s, on one real town and nine benchmark towns |

To rerun the 4 Dec forecast: [`data/fixtures/harvests/n-20261204-1357/`](data/fixtures/harvests/n-20261204-1357)
holds the save before the harvest (decoded) and the request (the recorded launch, the worker order, the town seconds,
1/240 s frames, 64 runs). Wheat, wood and stone come out the same in every run; gold differs only by the Gold Mine rolls.

```sh
scripts/reproduce-1357.sh
```

It builds the engine's command line if needed (Rust), then runs `bxp forecast` on that request and prints each
resource's p10, median and p90 (jq). The script shows the exact command at its top.

On the site's sample town, one 30-second search in the browser (aiming by hand) took the town from **1,715** to
**2,321** gold equivalents an hour (**+35 %**, 63 buildings moved), and the helper aiming at the same spot and angle
gives **2,266** instead of 1,715 before any move. Those are the planner's own simulation, not measured harvests, and a
search is random: another run finds a different layout.

## What the helper touches

The helper runs on the PC with the game. It answers only on `127.0.0.1`, only to the planner's own page, and only with
its token.

| | What |
|---|---|
| **Reads** | Your save folder; the game window's pixels on its own monitor; the running game's memory (the aim, the harvest state), read-only |
| **Writes to the save** | Only after a full copy of the save folder, with the game closed: building positions and turns, the harvest launch spot and angle, the worker order, the Gatherer's Hut direction, which character works each building, and purchases you press (Buy, Upgrade) at the game's own prices. Any other changed byte is refused. |
| **Writes to the game's memory** | Two values, around the launch only, both put back after: Unity's frame time (`Time.captureDeltaTime`, a fixed frame time so the harvest plays exactly as simulated) and the aim (`InputMgr.LastControlType` and `BasePlayer._lastAimDir`, so it launches at exactly the planned angle). Only in the game build it knows: when it cannot confirm the build or an address it writes nothing there and aims with a mouse click. |
| **Runs** | The game, through Steam (it closes it the normal way before a write and starts it again after); a recording of the harvest only when you switch Record on. |
| **Never** | Injects code, calls functions in the game, or changes the game's installed files. It checks this site for its own updates and installs one only when it is signed with the project's release key. |

Details: [helper/README.md](helper/README.md). To report a problem privately: [SECURITY.md](SECURITY.md).

### Back up and restore

The Apply sheet always offers your original save as a download next to the new one. To put a new save in by hand:

1. Close the game and wait a few seconds, so Steam finishes syncing to Steam Cloud. (The game saves while it runs,
   so anything changed with the game open is overwritten.)
2. Keep the backup file somewhere safe.
3. Replace `meta1.yankai` with the new file. Leave `meta1_backup.yankai` alone: it is the game's own last save.
4. Start the game. If Steam asks which copy to keep, choose **the copy on this computer**.

To undo, close the game and put the backup back as `meta1.yankai`. The helper does all of this for you, and its
**Restore** button puts any of its copies back.

## FAQ

### Is this made by the game's developers?

No. It is an unofficial fan tool, not affiliated with or endorsed by the developers or publisher of BALL x PIT.

### Is my save uploaded anywhere?

No. The site reads it in your browser. The helper keeps its backups on your own PC.

### Do I need the helper?

No. Everything but the game controls (writing the save, harvesting for you, one-click buying) works without it:
download the new save, or move the buildings by hand following the steps.

### Why is gold a range when I aim by hand?

A harvest depends on exactly where the shot lands and what the workers bounce into. A hand-aimed shot varies by a few
degrees, so the planner shows the spread of many shots. With the helper aiming there is one exact run.

### What happens after a game update?

The game data is from version 1.308. The helper writes to the game's memory only in the build it knows; with any other
build it aims with a mouse click instead. Every save the planner writes is read back and checked, and it refuses
rather than guess. Regenerating the data from your own copy of the game:
[tools/README.md](tools/README.md#regenerating-the-game-data).

### Does the helper work on Mac, Linux or the Steam Deck?

The site runs in any modern browser. The helper `.exe` is for Windows; the source runs with Python 3.10+, and the
advanced two-PC setup is in [helper/README.md](helper/README.md).

### Is any of the game's art or text in here?

No. Every icon and picture on the site is drawn for it, and the data files hold only numbers and names the planner
computes with. When the helper is connected, the 3D view can show art from your own installed copy, labelled as such;
none of it is stored or published.

### Can I help?

Yes: bug reports, numbers from your own harvests, fixes. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Development

    rustup target add wasm32-unknown-unknown
    cargo install wasm-bindgen-cli --version 0.2.108
    (cd engine-rs && cargo test --release && bash wasm/build.sh)   # the engine, as WebAssembly
    cd web && npm ci
    npm run dev            # http://localhost:5173
    npm test               # typecheck + app tests
    npm run build -w app   # static site in web/app/dist/

The site is a static build served by Cloudflare Workers (`web/app/cloudflare.config.ts`; from `web/app`:
`npm run fetch-helper` to copy the helper `.exe` from the latest release into `public/download/`, then `npm run build`
and `npx cf deploy ./dist`). The helper's tests: `python3 -m helper selftest`. Tests that need a real save look for one
in `data/raw/save/meta1.yankai` (git-ignored) and skip without it. Release history: [CHANGELOG.md](CHANGELOG.md).

## Licence

MIT, for this project's own code and drawings ([LICENSE](LICENSE), [NOTICE](NOTICE)). BALL x PIT and its art, audio and text belong to
their owners; none of it is included here. Unofficial fan tool, not affiliated with the game's developers or publisher.
