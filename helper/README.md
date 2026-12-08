# The BALL x PIT helper

A small program that runs on your PC next to the web app. A website cannot touch files on your disk or close and
start a game, so the helper does those few things for it: read the save, back it up, write a new town layout into
it, and close and restart the game. It only answers this PC (`127.0.0.1`), and only a page that knows its token.

Python 3. With the game closed, writing a layout and restoring a backup need nothing else. Two things read the
screen and need NumPy, SciPy and Pillow (`py -m pip install numpy scipy pillow`; `start-helper.bat` offers to
install them): saving a running game through its pause menu before closing it (closing the window alone would lose
changes the game has not saved), and the harvest job. Without them, a job that finds the game running stops before
pressing anything and says so. The API is `docs/contracts.md` section 2.

The `.exe` carries them when it is built from a tree that has the harvest's own files (`tools/harvest_aim.py`,
`harvest_camera.py`, `harvest_model.py`, the calibrations `data/harvest-*.json` and the screen templates under
`data/ref/`): about 56 MB instead of 11 MB, with only the SciPy parts the harvest imports (`packaging/helper.spec`).
A build without them (the public export today) answers a harvest request with what it lacks.
`ballxpit-helper.exe harvest-check [FRAME.png]` says what a build carries and, given a screenshot of the game
monitor, runs the camera check on it. Touches nothing.

## Set up the helper (one PC, Windows)

You need this if the game and the web app are on the same Windows PC. Nothing to type, nothing to copy.

1. **Download** it with the "Download the helper" button on the web app's start screen (or straight from
   [ballxpit.alldonesites.com/download/ballxpit-helper.exe](https://ballxpit.alldonesites.com/download/ballxpit-helper.exe)) and put it in
   a folder of its own, for example `Documents\ballxpit-helper`. Its settings (`config.json`), backups and job logs go
   next to it.
2. **Double-click it.** Windows SmartScreen may warn about an unknown publisher (the program is not code-signed):
   click "More info", then "Run anyway". It finds your save folder and Steam by itself, opens the web app in your
   browser **already connected**, and stays as an icon by the Windows clock (behind the **^** arrow at first; drag it
   out to keep it in view). No window stays open.

Click the icon for its menu: what the helper is doing (waiting for the planner, connected, harvesting, updating), **Open
the planner**, **Check for updates**, **Start with Windows** (off until you tick it; it adds one entry for your own
Windows user, no administrator rights), **Copy the token** (to connect by hand) and **Quit**. Double-clicking the program
while it already runs just opens the web app again. What it notes while running is in `ballxpit-helper.log` next to it.

While it works on the game (writing a layout, a harvest, a restore) a small panel at the top of the game's screen says
what it is doing, how long is left and not to touch the mouse or keyboard, and turns green when it is done. It takes no
clicks, counts the seconds down, is never in a screen capture, and is off the screen while the workers run. **Show what it does on screen** in the
icon's menu (or the switch on the website) turns it off. When a run from the website is finished and the game is in the
town, the helper presses Esc, so the game's pause menu shows that it is done (not while you are using the PC, or while the auto-harvest is on).

How the page gets connected without a token to copy: the helper opens
`https://ballxpit.alldonesites.com/#pair=<one-time code>`. The code is in the link's fragment, which the browser never
sends to any server, and the page swaps it at once for the token (`POST /api/pair` to the helper on 127.0.0.1) and
clears it from the address bar. A code works once, for 5 minutes, and only from the web app's own address; the
token itself never appears in a link or a log.

**From source instead** (any OS with Python 3.10+, no packages needed): download or clone the repository and run
`py -m helper --setup` then `py -m helper --open --window` from its folder (`python3` on Linux;
`helper\start-helper.bat` does both on Windows). Keep the whole folder: the helper uses the `tools` and `data` folders next to it.

What it will do when you press "Send to game": close the game the normal way, wait for Steam to finish saving to
the cloud, copy your whole save folder to `backups\<date-time>`, write the new layout, start the game through
Steam and press Continue. Every step is shown in the web app. If anything looks wrong, "Restore" puts the copy back.

If it says "Steam has not synced": wait a minute after closing the game and try again. If you have Steam Cloud
turned off for BALL x PIT, open `config.json` in Notepad and change `"cloud_check": true` to `false`.

## Updates

The .exe keeps itself up to date. At start, every 30 minutes and when the web app connects, it asks the site whether there is a newer version
(`download/helper.json`, a few hundred bytes; usually the answer is "unchanged"). When there is, it downloads it next to
itself, and the next time no job is running it restarts as the new version: the icon goes and comes back, and the
web app keeps working with the same token after a few seconds. A job (writing a layout, a harvest, a restore) is never
interrupted. The web app shows the version and "updated to vX" or "update available"; its "Turn automatic updates off"
switch (or `"auto_update": false` in `config.json`) stops it, and "Install now" installs an available one anyway.

Anonymous usage counts: the helper tells the site when it is installed and started, and when it ran a search, a harvest
or wrote a layout, under a random id it makes once (`install_id` in `config.json`), with its version and a few small
numbers (a search's seconds, aim and frame rate). No name, no paths, no save; the site keeps no IP address. A failed or
blocked send changes nothing. `"usage_stats": false` in `config.json` (or `BXP_USAGE=off` in the environment) turns it
off. Test runs, CI and a helper run from source (`python3 -m helper`) send nothing.

Safety: an update is used only when it is signed with the project's release key, which the helper has built in and
which only the release build holds; whoever controls the website alone cannot make the helper run anything else. The
file must also have the signed size and SHA-256, and only a newer version is taken. The version before stays next to
it as `ballxpit-helper.previous.exe`; if a new version does not start properly, the helper puts the old one back,
says so, and does not try that version again. Files it keeps next to itself: `update-state.json` and, while one is
waiting, `ballxpit-helper.update.exe`.

## Shared layouts

When a "Find a better layout" search runs on the helper, it asks the site for the layouts other players' searches found
for towns like yours, and some of its seeds start from them (your search still scores everything on your own town, so a
shared layout is only ever a head start). When the search ends, it shares the layout it picked the same way. What goes
up: your town's building types with their counts and levels and the plots you own, the layout (each building's type,
level and position), the launch, the score and the frame rate it was scored at, the helper's version and a random id
made on first use. Nothing else: not your save, names, folders or PC. No network, or the site down: the search runs as
it would without it.

## Set up the helper (two PCs, advanced)

If you plan on one PC and play on another, run the helper (from source) on the PC with the browser and let it
reach the game PC over ssh:

1. On the game PC, enable Windows' **OpenSSH Server** (Settings, Optional features) and set up key login for
   your account, so `ssh <game-pc> powershell -c "echo ok"` works without a password from the planning PC.
2. On the planning PC, run `python3 -m helper --setup`, answer `remote`, and give the game PC's ssh host name
   (an entry in `~/.ssh/config` or `user@address`). You can also set `BALLXPIT_SSH_HOST` instead.
3. Start it with `python3 -m helper --open --window` (opens the web app connected) or `python3 -m helper` and paste
   the token it prints into the web app under "Paste a token instead".

## Commands

    python3 -m helper --setup     ask where the game runs, find the save folder and Steam, make a token
    python3 -m helper             start the service on 127.0.0.1:8766 (prints the token)
    python3 -m helper --open --window
                                  what a double-click on the .exe does: start the service, open the web app
                                  connected (one-time pairing code) and show the icon by the
                                  clock (from source: a small status window)
    python3 -m helper selftest    the fake-game-PC tests (never touches a real game; -j N worker processes)
    python3 -m helper status      print the status once (read-only)
    python3 -m helper backups     list the backups
    python3 -m helper fake        serve a pretend game PC (a copy of the save in a temp folder, token
                                  `fake-token` or $HELPER_TOKEN): try the API or build the web app without a game;
                                  with --site URL it prints a one-time pairing link for that copy of the web app
    python3 -m helper harvest PLAN.json [--dry-run] ...
                                  the harvest job from the command line (scripts/br-harvest.sh)
    python3 -m helper now PLAN.json | --search [--seconds N] [--goal G] [--dry-run] [--no-downloads] ...
                                  layout + harvest in one command, game open or closed (scripts/br-now.sh)
    python3 -m helper agent-check [--shot]
                                  start the job agent on the game PC, time a few read-only calls, close it

Options may come before or after PLAN.json.

On Windows use `py -m helper` (or `python -m helper`).

## The two setups

`helper/config.json` (git-ignored; `config.example.json` shows every key):

| key | |
|---|---|
| `mode` | `local`: the game is on this PC (native Windows Python, or WSL on that PC reaching `/mnt/c`). `remote`: the game is on `ssh_host` |
| `ssh_host` | remote only: the game PC's ssh host (`null`: use `$BALLXPIT_SSH_HOST`) |
| `remote_work_dir` | remote only: scratch files and game-side backups, `%USERPROFILE%\<this>` (default `ballxpit-helper`) |
| `save_dir`, `steam_userdata` | `null` = found automatically (`%USERPROFILE%\AppData\LocalLow\Kenny Sun\BALL x PIT`; Steam's folder from the registry + `\userdata`); set a path to override |
| `token` | made by `--setup`; `--setup --new-token` replaces it |
| `backup_dir` | `null` = `data/backups` in this repo (`backups` next to the .exe) |
| `cloud_check` | `true`: refuse to write until Steam Auto-Cloud holds the current save (see `notes/save-writing.md`) |
| `cloud_wait`, `quit_timeout`, `launch_timeout`, `menu_timeout`, `gone_timeout`, `confirm_wait` | seconds |
| `menu` | override parts of the main-menu detector (`host.MENU_DEFAULT`: row heights, thresholds, `click_at`) |

`helper/host.py` puts both setups behind one interface (`LocalHost`, `RemoteHost`; `FakeHost` for tests):

- **local**: PowerShell runs directly in the user's session (`powershell.exe -EncodedCommand`), files with Python.
- **remote**: PowerShell over `ssh <ssh_host>`; files are read through PowerShell and uploaded with `scp`, only
  under `%USERPROFILE%`. Anything on the desktop (close the game, launch it, screenshot, click, read the menu) runs
  as the one-off interactive scheduled task `BallxpitHelper` (`/it`, `conhost.exe --headless`, deleted after each
  use, also when it fails). Scratch files only in `%USERPROFILE%\<remote_work_dir>`. Backups go to
  `<remote_work_dir>\save-backups\<TS>` on the game PC and `data/backups/<TS>` here.

## What apply does

`POST /api/apply` (`helper/jobs.py`) runs these checks in this order:

0. quit the game normally (`CloseMainWindow`, as tested on 2 December) if it runs;
1. refuse while `Balls` runs;
2. refuse unless Steam's `remotecache.vdf` (the one for the account in the save folder's `steam_autocloud.vdf`)
   has the sha1 of the current `meta1.yankai`, waiting up to `cloud_wait` seconds for Steam's exit sync;
3. back up the whole save folder (both machines in remote mode) and compare every hash; `SHA1SUMS.txt`,
   `plan.json` and `note.txt` go with it;
4. build the new save from that copy with `tools/save_layout.py` (which verifies it; a refusal stops here);
5. check again: game closed, `meta1.yankai` unchanged since the backup;
6. upload `meta1.bxp-tmp`, compare its sha1 (on a mismatch: remove it, stop), `File.Replace` it over
   `meta1.yankai`, compare again. `meta1_backup.yankai` is left as the game wrote it;
7. with `relaunch` (default): `steam://rungameid/2062430`, wait for the main menu (six pale text rows at fixed
   heights, measured on `shots/launch1.png`, checked against 160 town and dialog screenshots: only the menu
   matches), click Continue (the middle of the window, 48% down), wait for the menu to leave, then confirm:
   `Player.log` shows `BuildingMgr:OnSaveLoaded` and no `SaveMgr:LoadMeta*` error, and the save read back has the
   planned positions. A screenshot is kept with the job.

The page sends only a plan; the helper never accepts save bytes. Nothing is written unless every check passes.
`POST /api/restore`: quit, refuse while running, check the backup's files
against its `SHA1SUMS.txt` (and against the game PC's copy), snapshot the current folder as
`<TS>-pre-restore`, put `meta1.yankai`, `meta1_backup.yankai` and `saveslotinfo.balls` back (temp file, hash,
rename) stamped with the current time so Steam uploads them, check every hash, relaunch.

One job at a time: a second apply or restore while one runs gets `409`.

## What harvest does

`POST /api/harvest` `{plan, options}` and `python3 -m helper harvest PLAN.json` (`scripts/br-harvest.sh`) run
`helper/harvest.py`: write the plan's `launch_exact` and its worker order into the save when they are not there yet
(the apply steps above, with the launch, `CharWorkerOrder` and the plan's `staffing`: who works where, when it has
one), open harvest mode with the Harvest button, fit the
camera from the frame's wheat fields, check the worker order the game loaded against the plan, put the cursor on the far point of the aim ray, read the dotted preview back from one
screenshot (launcher x within 0.1 tile, angle within max(0.5, 2.5 sigma) degrees; once more from the next pixel on the
ray when it has too few dots; a preview with only 1-2 dots near the plan's predicted one, as a tight first leg gives,
is aimed by the camera model when those dots agree with it within 3 sigma or the angle tolerance, and the plan's
predicted preview is white: `check.aimed_by` says "bent fit" or "model, N dots agree"), click without moving
the cursor,
wait for the summary, close it, and read the launch the game recorded and the resources gathered from the save.
Before that the job reads, from the running game's memory (read-only), the aim the game
will launch with at that pixel and its neighbours, keeps the pixel nearest the plan, and clicks only while the game
still holds exactly that aim (`helper/aimread.py`, on in every helper; `--no-read-aim` / `read_aim: false` turns it off).
Two values are written to the game's memory, both on by default and both put back after the launch, and only in the
game build the helper knows: Unity's `Time.captureDeltaTime`, a fixed frame time so the harvest plays exactly as
simulated (`helper/fixeddt.py`), and the exact aim, `InputMgr.LastControlType` and `BasePlayer._lastAimDir` around the
press of the game's Shoot key, so the launch is the planned angle bit for bit (`helper/aimwrite.py`; `write_aim: false`
turns it off). When the build or an address cannot be confirmed, nothing is written and the mouse click launches.
Nothing else is written, no code is injected and nothing in the game is called.
When it cannot be read, for example after a game update, the camera model aims and the job says CAMERA MODEL AIM.
`dry_run` stops before the click. Desktop steps run as one interactive task per round (`desktop_steps`), in
game-monitor pixels, with screenshots of that monitor only. Any surprise stops the job before the click; nothing is
retried in a loop. Details and accuracy: `notes/harvest-aim.md`.

Any window: the harvest, apply and restore jobs read and click the game window's own client area, whatever its size
(from 800 x 600), shape (4:3 to 32:9), monitor, place and Windows scaling, fullscreen or windowed. On a player's own PC
(local mode) the job starts the job agent below for itself. How a window of any size becomes the one 2560 x 1440 frame
the templates and calibrations were made for: `tools/game_view.py`, `notes/harvest-aim.md` ("Any window size").
Checked offline by `python3 tools/game_view_check.py selftest` and, against a real window on the release's Windows
runner, by `python -m helper.agent_window_test`.

From the command line in remote mode the job runs through the **job agent** (`helper/agent.py`, `--no-agent` for the
old path): one scp of the agent's files and one ssh session for the whole job. The ssh session starts a small C#
program (`helper/agent/BxpAgent.cs`, compiled by PowerShell's Add-Type, nothing installed) in the player's desktop
session as a one-off scheduled task, which listens on 127.0.0.1 only and is reached through that session's port
forward. It does the screen and file work on the game PC: captures of the game window only, input, the main menu,
the summary's Cool button and the save watched there, the recorder (ffmpeg). Only results, the PNGs the analysis needs
and files cross the wire. It exits with the job, after 120 s without a message, or after 2 hours, and deletes its
task. Each step's time is in the job's `timings`; `notes/harvest-speed.md` has the before and after.

`python3 -m helper now` (`scripts/br-now.sh`): with the game open, its window must be on the game monitor; it is
saved through the pause menu and closed. Then the save is copied (`data/now/<time>/`), optionally searched
(`--search`, on that exact save, while the cloud check and backup run beside it), written (layout, launch, worker
order), the game started and the harvest run as above. The recording is cut to 1 s before the launch .. 1 s after the
summary (`recordings/<job>-trimmed.mp4`, the full one beside it) and copied to the game PC's Downloads at most 1280 wide (`--no-downloads`: not).

## Security

- Binds `127.0.0.1` only (exclusively on Windows, so a second start cannot bind beside it). Every request needs
  `X-Helper-Token`; otherwise `401`. The one exception is `POST /api/pair { code }`, which swaps a one-time pairing
  code (made by the helper when it opens the web app, good once for 5 minutes, all thrown away after 20 wrong codes)
  for the token; it needs an allowed `Origin`, so only the web app's own page can use it. A second start of the
  helper gets a code from the running one with a handshake (`/api/hello`, `/api/pair/new`) in which each side proves
  it knows the token (HMAC) without sending it, so a program squatting on the port learns nothing.
- CORS: only `https://ballxpit.alldonesites.com`, `http://localhost:*` and `http://127.0.0.1:*`. Preflights
  (which browsers send without custom headers, so without the token) are answered for those origins only, with
  `Access-Control-Allow-Private-Network: true`. Any request from another origin gets `403`, token or not.
- The `Host` header must be `127.0.0.1` or `localhost` (no DNS rebinding).

## API, with real output

Run against `python3 -m helper fake --port 8799` (a copy of the save in a temp folder, the fake game "running"),
2 December. `T=fake-token`. Long hashes and paths are as printed.

No token:

    $ curl -s http://127.0.0.1:8799/api/status
    {"error": "missing or wrong X-Helper-Token"}

`GET /api/status`:

    $ curl -s -H "X-Helper-Token: $T" http://127.0.0.1:8799/api/status
    {"version": "0.1.0", "mode": "fake", "game_running": true, "save_path": "/tmp/bxp-fake-lkw01h69/pc/Users/player/AppData/LocalLow/Kenny Sun/BALL x PIT/meta1.yankai", "save_mtime": 1796203124, "save_sha1": "f39f80dea73979a423e4de64e27fae16878c6f71", "cloud_synced": true, "backups": 0, "job": null}

CORS preflight from the hosted site, and from anywhere else:

    $ curl -s -i -X OPTIONS -H "Origin: https://ballxpit.alldonesites.com" -H "Access-Control-Request-Method: POST" -H "Access-Control-Request-Headers: x-helper-token, content-type" -H "Access-Control-Request-Private-Network: true" http://127.0.0.1:8799/api/apply
    HTTP/1.0 204 No Content
    Server: ballxpit-helper/0.1.0 Python/3.12.3
    Date: Wed, 02 Dec 2026 09:54:21 GMT
    Access-Control-Allow-Origin: https://ballxpit.alldonesites.com
    Vary: Origin
    Access-Control-Expose-Headers: X-Save-Sha1
    Access-Control-Allow-Methods: GET, POST, OPTIONS
    Access-Control-Allow-Headers: Content-Type, X-Helper-Token
    Access-Control-Allow-Private-Network: true
    Access-Control-Max-Age: 600
    Content-Length: 0

    $ curl -s -i -X OPTIONS -H "Origin: https://evil.example" http://127.0.0.1:8799/api/apply
    HTTP/1.0 403 Forbidden
    Server: ballxpit-helper/0.1.0 Python/3.12.3
    Date: Wed, 02 Dec 2026 09:54:21 GMT
    Content-Length: 0

    $ curl -s -H "X-Helper-Token: $T" -H "Origin: https://evil.example" http://127.0.0.1:8799/api/status
    {"error": "origin not allowed"}

`GET /api/save` (fresh from disk; `X-Save-Sha1` is the file's sha1):

    $ curl -s -H "X-Helper-Token: $T" -o meta1.yankai -D - http://127.0.0.1:8799/api/save
    HTTP/1.0 200 OK
    Server: ballxpit-helper/0.1.0 Python/3.12.3
    Date: Wed, 02 Dec 2026 09:54:21 GMT
    Content-Type: application/octet-stream
    Content-Length: 312841
    Cache-Control: no-store
    Content-Disposition: attachment; filename="meta1.yankai"
    X-Save-Sha1: f39f80dea73979a423e4de64e27fae16878c6f71

`POST /api/check` (`tools/save_layout.py check` on a fresh copy; writes nothing):

    $ curl -s -H "X-Helper-Token: $T" -H "Content-Type: application/json" -d '{"plan": {"final": [{"id": 5, "pos": [8, 2, 1]}]}}' http://127.0.0.1:8799/api/check
    {"ok": true, "save_sha1": "f39f80dea73979a423e4de64e27fae16878c6f71", "n_buildings": 36, "moved": [{"id": 5, "type": "kBoulder", "from": [17, 6, 0], "to": [8, 2, 1]}]}

    $ curl -s -H "X-Helper-Token: $T" -H "Content-Type: application/json" -d '{"plan": {"final": [{"id": 5, "pos": [0, 0, 0]}]}}' http://127.0.0.1:8799/api/check
    {"ok": false, "refused": "building 5 (kBoulder) at 0,0 r0: cell (0, 0) is not on a purchased chunk", "save_sha1": "f39f80dea73979a423e4de64e27fae16878c6f71"}

`POST /api/apply`, then a second one while the first runs:

    $ curl -s -H "X-Helper-Token: $T" -H "Content-Type: application/json" -d '{"plan": {"final": [{"id": 5, "pos": [8, 2, 1]}]}, "relaunch": true}' http://127.0.0.1:8799/api/apply
    {"job": "20261202-115431-apply-e1c728"}

    $ curl -s -H "X-Helper-Token: $T" -H "Content-Type: application/json" -d '{"plan": {"final": [{"id": 5, "pos": [8, 2, 1]}]}}' http://127.0.0.1:8799/api/apply
    {"error": "another job is running", "job": "20261202-115431-apply-e1c728"}

    $ curl -s -H "X-Helper-Token: $T" -H "Content-Type: application/json" -d '{"save": "AAAA"}' http://127.0.0.1:8799/api/apply
    {"error": "body needs a plan"}

`GET /api/job/<id>` (poll until `status` is `done` or `failed`; `log` shortened here, `result` in full):

    $ curl -s -H "X-Helper-Token: $T" http://127.0.0.1:8799/api/job/20261202-115431-apply-e1c728
    {
        "id": "20261202-115431-apply-e1c728",
        "kind": "apply",
        "status": "done",
        "steps": [
            {"name": "quit the game", "ok": true, "detail": "closed close-sent=1 after=2"},
            {"name": "game closed", "ok": true, "detail": "Balls is not running"},
            {"name": "Steam Auto-Cloud in sync", "ok": true, "detail": "meta1.yankai f39f80dea73979a423e4de64e27fae16878c6f71 = cloud cache"},
            {"name": "back up the save folder", "ok": true, "detail": "5 files, hashes match: /tmp/bxp-fake-lkw01h69/backups/20261202-115431"},
            {"name": "build the new save", "ok": true, "detail": "1 of 36 buildings move; verified by tools/save_layout.py; new sha1 c92b8ad24b24891af5b72a24cbc698c940608b6d"},
            {"name": "re-check before replacing", "ok": true, "detail": "game closed, meta1.yankai unchanged since the backup"},
            {"name": "write the save", "ok": true, "detail": "meta1.yankai is now c92b8ad24b24891af5b72a24cbc698c940608b6d (was f39f80dea73979a423e4de64e27fae16878c6f71); meta1_backup.yankai left as the game wrote it; backup 20261202-115431"},
            {"name": "launch the game", "ok": true, "detail": "started after=3"},
            {"name": "main menu", "ok": true, "detail": "seen after 7 s"},
            {"name": "click Continue", "ok": true, "detail": "clicked at [1280, 695]; menu gone after 4 s"},
            {"name": "town loaded", "ok": true, "detail": "Player.log shows the save loaded, no load error; save read back has the planned positions; screenshot kept"}
        ],
        "log": [
            "11:54:31 ok   quit the game: closed close-sent=1 after=2",
            "...",
            "11:54:31 uploaded meta1.bxp-tmp sha1 c92b8ad24b24891af5b72a24cbc698c940608b6d",
            "...",
            "11:54:31 Steam cloud cache for meta1.yankai: c92b8ad24b24891af5b72a24cbc698c940608b6d (matches the save on disk; Steam uploads at launch and exit)"
        ],
        "result": {
            "moves_planned": 1,
            "backup": "20261202-115431",
            "moved": [{"id": 5, "type": "kBoulder", "from": [17, 6, 0], "to": [8, 2, 1]}],
            "old_sha1": "f39f80dea73979a423e4de64e27fae16878c6f71",
            "new_sha1": "c92b8ad24b24891af5b72a24cbc698c940608b6d",
            "written": true,
            "menu": {"menu_after": 7, "clicked": true, "gone_after": 4, "window": [0, 0, 2560, 1440], "click": [1280, 695]},
            "save_sha1_after_load": "c92b8ad24b24891af5b72a24cbc698c940608b6d"
        },
        "created": 1796205271.2789516,
        "finished": 1796205271.9239926,
        "screenshot": true
    }

A failed job has `"status": "failed"` and the failing step last with `"ok": false`; `result.written` says whether
the save was replaced (it can be `true` when only the relaunch failed). `result.save_changed` says whether the job
replaced any save file, for either kind of job: a restore sets it (and `restored`) before it relaunches, and a restore
that fails part way sets it with `restored_files` listing the files already replaced.

`GET /api/job/<id>/screenshot` (the screen after Continue; the fake one is 4x3 pixels):

    $ curl -s -H "X-Helper-Token: $T" -o shot.png -w '%{http_code} %{content_type} %{size_download}\n' http://127.0.0.1:8799/api/job/20261202-115431-apply-e1c728/screenshot
    200 image/png 73

`GET /api/art/characters` and `GET /api/art/character/<type>.png` (the game's own character pictures, for the
Characters screen; `helper/gameart.py`): read on request from the install on this PC
(`<Steam library>\steamapps\common\BALLxPIT\Balls_Data\*.assets` and the `.resS` files next to them, found through
Steam's `libraryfolders.vdf`, or `game_dir` in `config.json`), opened read-only, kept in memory only, behind the same
token and origin checks. Remote mode and a missing install answer `{"available": false, "reason": ...}`; a character
without a readable sprite answers 404, and the page draws its own portrait instead.

`GET /api/assets`, `GET /api/assets/model/<type>.glb[?lvl=N]` and `GET /api/assets/texture/<name>.png` (the game's own
building models, for the 3D view; `helper/gamemodels.py`): the building prefabs (`Building_<Name>`, `Trophy_<Name>`) in
the same install are read on request with the standard library only, every part's mesh baked into one binary glTF
per building and level (`lvl` 1-5 as the game shows it; for a wheat field, forest or rock its growth stage, 0 harvested
to 3 full), one unit per tile, centred on the footprint in rotation 0. Materials name their texture in
`extras.texture` (the 1024 x 1024 village atlas), served once as a PNG. Moving parts (`BasicRotator`, the gold mine's
`GoldMineAnimation`) are child nodes with `extras.spin` / `extras.swing`; the looping particle effects (smoke, bees,
rays, embers, bats; `helper/gameeffects.py`) are numbers in `extras.effects` that the page plays as sprites with the
effect's own texture. `GET /api/assets/scene.glb` (`helper/gamescene.py`) is the town scene from `level2`: the ground,
the pit's walls and rocks (static-batched meshes, already in world space), and the chunk covers as nodes named
`cover:<base|vert|horz|corner>:i,j` that the page shows or hides from the bought chunks, as
`BaseGridMgr.RefreshChunkCovers` does; about 7.5 MB, built in about 3 s once. Results are kept in `cache/models/<install key>/` next to the helper, so the next start answers
at once; a new game version has another key. Nothing is ever uploaded, and the site ships none of it: without a
helper the 3D view draws its own models and says so; the demo, too, shows the game's when a helper is paired (these
reads touch no save). An install Steam's libraries do not lead to is looked for in the running game's folder and
Windows' list of installed programs; one not found is looked for again a minute later (`retry_s`). Same token and origin checks. In remote mode (the helper on
another PC) the models are read from the game PC itself through the job agent (`helper/gamefiles.py`: the agent's
read-only `list` and `read` ops, 1 MB blocks kept in memory; `Balls_Data` found through the game PC's Steam libraries,
or `game_dir` in `config.json` as a Windows path there; a local copy of `Balls_Data` named in `game_dir` is read
instead when there is one). The connection opens on the first read and closes after 30 s without one; while a job runs
the game PC is not read (the models answer later, not "none"). The scan (which prefab is which building, the mesh and
texture tables) is kept in `index.json` beside the cached models, so after the first time a restart lists the data
folder once (the install key) and reads nothing else. `tools/unity_parity.py` checks this reader
against UnityPy on a copy of the install (3 Dec: 287 meshes, 18 materials, 2 textures, 0 mismatches); with `--effects`,
the particle reader (3 Dec: 1340 particle systems and renderers in sharedassets1 and level1-3, 0 mismatches).

`GET /api/live` and `GET /api/live/frame?w=960` (the live game view; `helper/live.py`): one picture of the game
window per request, at most 3 a second (a faster request gets the last picture again), nothing captured between
requests. Local mode (Windows): `PrintWindow` on the game window only; if the game answers that with black, the screen
inside the window's rectangle on its own monitor, only while the game is the foreground window. Remote mode: the job
agent's `live` op (`BxpAgent.cs`): the window's rectangle cut to the game monitor, only while the game is in front,
scaled and JPEG-encoded on the game PC (about 80 ms and 70 KB a 960 x 540 frame, measured 3 Dec); the agent connection
opens on the first frame and closes after 30 s without one, and waits while a job runs. No window, or the game behind
another window: 404 with the reason.

`GET /api/backups` (newest first; `files` are the save folder's files; `verified`: has `SHA1SUMS.txt`):

    $ curl -s -H "X-Helper-Token: $T" http://127.0.0.1:8799/api/backups
    [
        {
            "id": "20261202-115431",
            "time": "2026-12-02T11:54:31",
            "files": ["Player.log", "meta1.yankai", "meta1_backup.yankai", "saveslotinfo.balls", "steam_autocloud.vdf"],
            "note": "before writing a layout (1 buildings moved), job 20261202-115431-apply-e1c728",
            "verified": true
        }
    ]

`POST /api/restore` (`relaunch` defaults to true):

    $ curl -s -H "X-Helper-Token: $T" -H "Content-Type: application/json" -d '{"id": "20261202-115431"}' http://127.0.0.1:8799/api/restore
    {"job": "20261202-115442-restore-8b2e8f"}

    $ curl -s -H "X-Helper-Token: $T" http://127.0.0.1:8799/api/job/20261202-115442-restore-8b2e8f
    steps: quit the game (closed close-sent=1 after=2) / game closed / check the backup ("meta1.yankai
    f39f80dea739, meta1_backup.yankai 6caf0bced8c0, saveslotinfo.balls 134a55f7d3cd (match SHA1SUMS.txt)") /
    snapshot the current save ("5 files, hashes match: .../backups/20261202-115442-pre-restore") / restore
    ("restored 20261202-115431: 3 files, hashes match, stamped now so Steam uploads them") / launch the game /
    main menu / click Continue / town loaded; "status": "done",
    "result": {"pre_restore_backup": "20261202-115442-pre-restore", "restored": "20261202-115431", ...,
               "save_sha1_after_load": "f39f80dea73979a423e4de64e27fae16878c6f71"}

    $ curl -s -H "X-Helper-Token: $T" -d '{"id": "../../etc"}' http://127.0.0.1:8799/api/restore
    {"error": "no backup '../../etc'"}

## Tests

`python3 -m helper selftest`: 194 tests against `FakeHost` (a temporary folder with a copy of the real save and a
`remotecache.vdf` in Steam's format; a simulated game, Steam sync and menu). They run in worker processes, one per
CPU core within the memory free at the start (`-j N` to choose, `-j 1` for all in one process), longest first from
the last run's times (`~/.cache/bxp-selftest-times.json`); the output is unittest's, in finishing order, with the
slowest ten listed before the summary. About 77 s on the dev PC (6 cores) against 11-17 minutes in one process. Apply and restore run twice, with and
without a game-PC backup copy. Failure cases: the game will not close, Steam out of sync (and syncing after a
wait), two Steam accounts, a corrupted upload, a writer refusal, the game started or the save changed during the
write, no main menu, a load error in `Player.log`, the game falling back to `meta1_backup.yankai`, a tampered
backup, bad plans and bad backup ids, a second job while one runs. HTTP: token, CORS for allowed and other
origins, loopback bind, every endpoint.

The selftest runs against a simulated game PC. The packaged one-PC `.exe` is built by the release workflow; its
first live run against a real game is still to be reported, so keep the backup it makes.
