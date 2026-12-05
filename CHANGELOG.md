# Changelog

Each helper release is a tag `vX.Y.Z` with `ballxpit-helper.exe` and its SHA-256 on the
[Releases](https://github.com/jonathanavis96/ballxpit-planner/releases) page; the site is deployed from the same code.
The helper updates itself, so you only ever need the latest. Newest first.

## v0.2.47 (5 Dec 2026)

- The harvest countdown on the panel only counts down smoothly now. It no longer jumps around during the workers' run
  (one harvest read 1:30, then 30 s, then 1:20, then 6 minutes): when the end moves later it climbs gently, when it
  moves sooner it counts faster, and it never says more than twice the run's estimate.

## v0.2.46 (5 Dec 2026)

- The harvest countdown on the panel now follows the game's own Harvest Clock during the Fast harvest, read twice a
  second, instead of guessing from earlier harvests. If the helper cannot read it, the old estimate stays.
- Opening another window for a moment (the tray menu, say) while the helper waits for the harvest summary no longer
  stops the job: it waits until the game is in front again.
- When a job stops, the panel and the tray icon say "Stopped" straight away, not after the helper has finished tidying
  up.
- The tray icon's menu opens fully above the taskbar.

## v0.2.43 (5 Dec 2026)

- The helper keeps a short record of your harvests (when the save was written and how many harvests it counts), so
  the site's re-roll advice can count paybacks in days of your own play: "pays back in about 3 days at your 37
  harvests a day, last 3 days". It starts from the saves already in its backups folder. Without a day of records the
  site keeps its old estimate, the page's harvests an hour over 24 hours.

## v0.2.42 (5 Dec 2026)

- The status panel stays on the screen through the harvest: one picture the helper could not take while the game was
  starting used to switch the panel back to hiding for the rest of the run. Now only that one picture is taken the old
  way. At the start of each run the helper also checks whether Windows already leaves the panel out of its pictures;
  where it does, the panel never has to hide at all.

## v0.2.41 (5 Dec 2026)

- The helper's status panel now stays on the screen for the whole harvest: the helper's pictures of the game are taken
  of the game window itself, so the panel is never in them and no longer has to disappear while the helper looks (it
  was hidden for most of the launch, the main menu and the whole flight). If a PC cannot take such a picture, the
  helper falls back to the old way and hides the panel just for its pictures.

## v0.2.40 (5 Dec 2026)

- Harvest forecast: the Wishing Well is six-sided and the Crystal Cavern and Crystal Monolith are eight-sided, as in
  the game, so balls glance off their slanted faces instead of bouncing off square corners that are not there. The
  layout search uses the same shapes. On the harvests recorded with the helper this matched the game on more than
  1,000 additional bounces, and none fewer.

## v0.2.39 (5 Dec 2026)

- Fast harvest: the forecast now matches the game much more closely. Buildings with a box-shaped body (the Exorcist,
  Unwalled Garden, Disheveled Studio, Glass House, Soup Kitchen and Staff's Quarters) block balls across their whole
  footprint, as in the game, also where something else stands in one of their empty corners. The layout search uses the
  same rule.
- The harvest replay check waits for forced restocks in game time, so it no longer drifts at the Fast harvest's frame.

## v0.2.38 (5 Dec 2026)

- Find a better layout now ends each search the way the planner ends its own: on the layout it found, it tries who works
  each Gold Mine and the order your workers launch in, and keeps a change only if it does better. On test towns this
  never made a result worse and sometimes made it better (up to 1.8 %). It adds about half a second to each search.

## v0.2.37 (5 Dec 2026)

- The harvest result shows the replay's gold on the game's own Gold Mine rolls, read back from its random generator
  (the helper only reads it), beside the gold the game paid, and how many of the rolls are known.
- Recorded harvests replay their gold on those rolls too, instead of guessed rolls.

## v0.2.36 (5 Dec 2026)

- With the helper aiming, each layout is scored on the stock the coming harvest will really find (counted from the
  save's own clock), not on each tile's typical stock. On a real town that gave 1-5 % more at the next harvest.
- The layout you have now is also tried at a better launch with nothing moved, so a short search can still offer it.
- When two layouts are within 0.5 % on the coming harvest, the one that does better over the next three harvests wins.
- The replay and the numbers after Accept use the same stock as the search.

## v0.2.35 (5 Dec 2026)

- Find a better layout runs the same search as the planner: one search per core, each starting from a kind of layout in
  proportion to how often that kind has won, including the Iron Fortress cluster and harvester-pack starts.
- When no spot for the Iron Fortress covers every open site, the search tries the spots that cover the most.
- The result and Apply say in one line which sites a layout leaves unbuilt, with their names. A layout that builds
  fewer sites than yours is never offered.

## v0.2.33 (4 Dec 2026)

- Buy next: the Market's price for stone, wheat and wood is what selling a game day's income pays, day after day.
- Buy next in hand aim checks every row closely.
- "Buy by itself" switch (off by default): the top purchase is bought when a ranking ends.
- A re-laid row shows the re-layout's own gain beside it, never in it.
- The harvest replay counts what was gathered so far against what the tiles hold, so stock left behind shows as missed.
- Step by step plays by itself; a slider that is easy to see; the live panel shows green or red.

## v0.2.32 (4 Dec 2026)

- The Physicist's and The Hoary Hoarder's real game portraits.
- Who to play next numbers only the characters whose next unlock adds to your town, and says why for the rest.

## v0.2.31 (4 Dec 2026)

- A player's auto-harvest reads no game memory again.
- The pause menu is recognised by its buttons, and every job leaves the game running.
- Going back from Apply to Optimise keeps the search's result.
- Buy next: put several purchases in a basket and confirm them once.

## v0.2.30 (4 Dec 2026)

- Fast harvest fixes: the forecast is one exact run, and the helper picks an exact frame rate for your monitor.
- Buy next: every row is checked closely in helper aim, in one ranked list; the stuck worker is named; places are
  given in words, with a map that lights them up; how many you own is shown on each row.
- Values stay within what the Market pays, with the Market's upgrade and sale as advice.
- The red aim check is faster.

## v0.2.29 (4 Dec 2026)

- Harvest mode opens about 8x faster: the fixed frame time is set before the Harvest button is pressed.
- Auto-harvest is one switch in the top bar.
- New icon, favicon set and share image.

## v0.2.28 (4 Dec 2026)

- Record this harvest (opt-in): a video, the helper's memory trace and a replay check of the harvest.
- Hand aim: the launch may stand anywhere when the save carries it.

## v0.2.27 (4 Dec 2026)

- Find a better layout runs on the helper's native engine when a helper is connected (WebAssembly in the browser
  without one).
- One-click Buy, Upgrade and Buy all, written into the save as the game writes a purchase.

## v0.2.26 (4 Dec 2026)

- Fast harvest: an optional fixed frame time that plays the harvest about 8x faster.
- The result shows the harvest replay first, with a rolling counter.

## v0.2.25 (4 Dec 2026)

- Errors in plain words, with Report a bug on a helper job that stopped.

## v0.2.24 (4 Dec 2026)

- The written aim: the helper launches at exactly the planned angle.
- The save on the site follows the game's own saves.
- A 30-minute search; the full building list.
- Gatherer's Hut scored on one exact run in helper aim.

## v0.2.23 (4 Dec 2026)

- Buy next on the site.

## v0.2.22 (4 Dec 2026)

- Who to play next, ranked by the engine, with run pictures.
- Buy next faster.

## v0.2.21 (4 Dec 2026)

- The game's own rule for a red aim preview; a memory check before a harvest.

## v0.2.20 (4 Dec 2026)

- Helper aim is one exact run everywhere; re-roll advice for workstation upgrades.

## v0.2.19 (4 Dec 2026)

- Staffing: who works each mine, and the worker order.
- The browser search builds the Fortress before the other sites.
- Buy next's move order, Upgrades income, the demo forecast and the gold slider all come from the Rust engine.
- Guild Hall re-roll advice.

## v0.2.18 (4 Dec 2026)

- A faster harvest job; New layout + harvest starts earlier.

## v0.2.17 (4 Dec 2026)

- The helper aims at exactly the planned angle.
- One exact harvest in every helper-aim search; one number per aim mode.

## v0.2.16 (4 Dec 2026)

- The shortest proven move order, with a step-by-step guide on the result, Apply and Buy next.

## v0.2.15 (4 Dec 2026)

- Site polish; the search shows its CPU use.

## v0.2.14 (4 Dec 2026)

- The camera fit is only a first guess; red preview dots no longer refuse a launch; exact replay.

## v0.2.13 (4 Dec 2026)

- One 3D renderer; exact replay; zoned search starts; blueprint cards; a demo guide.

## v0.2.12 (4 Dec 2026)

- A panel on top of the game with a countdown.

## v0.2.11 (4 Dec 2026)

- The harvest works at any window size, shape, monitor and Windows scaling.

## v0.2.10 (4 Dec 2026)

- The helper runs in the background with an icon by the clock, updates while running, and carries the Rust engine.
- The search ends on its time and Stop keeps the best layout.

## v0.2.9 (4 Dec 2026)

- The 3D view draws the game's own art from your install when the helper has it, labelled as such; the helper finds
  more installs.

## v0.2.8 (4 Dec 2026)

- The helper `.exe` carries the harvest; Harvest buttons on the start page.

## v0.2.7 (4 Dec 2026)

- Harvest buttons in the top bar; Buy next ranked by the gain after a re-layout; helper safety fixes.

## v0.2.6 (3 Dec 2026)

- The helper updates itself; Lighthouse 95+ on the site; a smoother intro on phones.

## v0.2.5 (3 Dec 2026)

- The rules ported to Rust and checked against the originals; measured frame timing.

## v0.2.4 (3 Dec 2026)

- The site runs the Rust engine as WebAssembly; a frame-rate setting; Buy next.

## v0.2.2 and v0.2.3 (3 Dec 2026)

- 3D models, a live view and the Optimise screen.

## v0.2.1 (3 Dec 2026)

- Homepage pass and the town's value.

## v0.2.0 (3 Dec 2026)

- One-click helper, a demo town, character portraits and rankings, the Gatherer's Hut.

## v0.1.0 (2 Dec 2026)

- First release: the web app, the engine, the helper and the tools.
