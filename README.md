# BALL x PIT Planner

An unofficial fan tool for [BALL x PIT](https://store.steampowered.com/app/2062430/): open your save, see your town
(New Ballbylon) on a map or in 3D, let the planner search for a better layout, follow the moves step by step, and put
the new layout back into your game.

**Use it at <https://ballxpit.alldonesites.com>.** Everything runs in your browser: your save is read on your
computer and never uploaded.

> Unofficial fan tool. Not affiliated with the developers of BALL x PIT. Every icon and picture on the site is drawn
> for it; none of the game's art, audio or text is included.

## What it does

- **Town**: every building at its true size and rotation, what each one reaches, and a live score as you drag.
- **Optimise**: pick a goal (construction first, mixed, or resources first), and the planner searches for a better layout in
  several Web Workers at once, with live stats. It then plays the moves one by one and replays a harvest before
  and after.
- **Harvest**: where to stand and what the aim line must touch, the worker order, and a construction harvest for
  scaffolds.
- **Upgrades** and **Characters**: every upgrade path with an order to buy them, character levels and unlocks,
  blueprints still to find.
- **Apply**: download the edited save (with your original as a backup), or let the helper write it.

## Two ways to use it

**Manual (nothing to install).** Drop your save on the start screen, plan in the browser, download the new save and
swap it in yourself. You aim by hand; the planner tells you where to stand and what the aim line must touch.

**Fully automated (with the helper).** A small program on the PC with the game reads the save, backs it up, writes
the new layout, restarts the game and presses Continue. See [The helper](#the-helper).

## Where your save lives

    %USERPROFILE%\AppData\LocalLow\Kenny Sun\BALL x PIT\meta1.yankai

Paste `%USERPROFILE%\AppData\LocalLow\Kenny Sun\BALL x PIT` into the File Explorer address bar to open the folder.
Opening the file in the planner does not change it.

## Back up and restore

The Apply sheet always offers your original save as a download next to the new one. To put a new save in:

1. Close the game and wait a few seconds, so Steam finishes syncing to Steam Cloud. (The game saves while it runs,
   so anything changed with the game open is overwritten.)
2. Keep the backup file somewhere safe.
3. Replace `meta1.yankai` with the new file. Leave `meta1_backup.yankai` alone: it is the game's own last save.
4. Start the game. If Steam asks which copy to keep, choose **the copy on this computer**.

To undo, close the game and put the backup back as `meta1.yankai`. The helper does all of this for you, and keeps
a full copy of the save folder before every write (its "Restore" button puts one back).

## The helper

Optional; only for the Fully automated mode. It answers only on `127.0.0.1`, only to the planner's page, and only
with its token. Details, settings and the API: [helper/README.md](helper/README.md).

- **One PC (game and browser on the same Windows PC):** download `ballxpit-helper.exe` with the button on the start
  screen (or straight from
  [ballxpit.alldonesites.com/download/ballxpit-helper.exe](https://ballxpit.alldonesites.com/download/ballxpit-helper.exe)) and
  double-click it. No questions: it finds the save itself, opens the planner already connected (a one-time code in
  the link, never the token) and stays as an icon by the Windows clock. Or run it from source with Python 3.10+:
  `py -m helper --setup` then `py -m helper --open --window`.
- **Two PCs (plan on one, play on the other, advanced):** run the helper from source on the PC with the browser in `remote`
  mode; it reaches the game PC over ssh (Windows OpenSSH Server, key login). `ssh_host` goes in
  `helper/config.json` or `BALLXPIT_SSH_HOST`.

## Limits

- **Gold is a range.** A harvest depends on exactly where your shot lands and what the workers bounce into. The
  planner simulates many shots around your aim (about ±6° for a hand-aimed shot; much tighter when the helper aims)
  and shows the spread, not one number. Idle income comes from a model of the game's rules, not a measurement.
- Data is from game version **1.308**. A game update can change costs, ranges or the save format; the planner checks
  every save it writes by reading it back, and refuses rather than guess.
- The helper's one-PC `.exe` is new; keep the backup it makes until you have seen a write go through.

## Game data

`web/app/src/data/gamedata.json` and `web/app/src/data/appdata.json` hold only the numbers the planner computes with
(footprints, ranges, costs, levels, timers) and names, read from the game's files and code for version 1.308. To
regenerate them after a game update, from your own copy of the game, follow
[tools/README.md](tools/README.md#regenerating-the-game-data).

## Development

    rustup target add wasm32-unknown-unknown
    cargo install wasm-bindgen-cli --version 0.2.108
    (cd engine-rs && cargo test --release && bash wasm/build.sh)   # the engine, as WebAssembly
    cd web && npm ci
    npm run dev            # http://localhost:5173
    npm test               # typecheck + app tests
    npm run build -w app   # static site in web/app/dist/

The site is a static build served by Cloudflare Workers (`web/app/cloudflare.config.ts`; from `web/app`: `npm run fetch-helper` to copy the helper `.exe` from the latest
release into `public/download/`, then `npm run build` and `npx cf deploy ./dist`). Layout: `engine-rs` (the planner's
engine in Rust: save reader and writer, scoring, harvest simulator, search; `engine-rs/wasm` compiles it to
WebAssembly for the site, `engine-rs/cli` is its command line), `web/app` (the Preact app), `helper/` (the local
helper, Python standard library only), `tools/` (the Python originals the engine was ported from, the save writer
the helper uses, and the data extraction), `docs/contracts.md` (the shapes shared by all three).

Tests that need a real save look for one in `data/raw/save/meta1.yankai` (git-ignored) and skip without it.

## Licence

MIT, for this project's own code and drawings. BALL x PIT belongs to its owners.
