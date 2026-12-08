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
  <a href="docs/how-it-works.md">How it works</a> &middot;
  <a href="docs/safety-and-privacy.md">Safety</a> &middot;
  <a href="docs/faq.md">FAQ</a>
</p>

<img src="docs/assets/replay.gif" alt="The planner's replay of one harvest of the sample town with a Wishing Well, shown twice. 1, normal launch (the town as it is, with its own launch): the workers speed up slowly, to an average of 38.8 tiles a second by the end, 1,637 hits, wheat 3 of 11 and stone 21 of 27 gathered. 2, wedge launch (the layout a search found with the helper aiming, the Well in the bottom row): every worker at top speed, 88.9 tiles a second, by 5 seconds in, 11,760 hits, wheat 11 of 11 and stone 27 of 27. The town's value an hour: 2,973 now, 3,119 with the new layout and the wedge (simulated)." width="520">

<sub>The site's own replay of the sample town, with a Wishing Well added, at 4x speed: the town as it is with its own
launch, then the layout a search found with the helper aiming, launched into the Well's wedge. Drawn by the planner; no
game art.</sub>

</div>

The planner reads your town from your save, searches thousands of layouts for a bigger harvest, and can put the new
layout back into your game. It runs in your browser, and your save never leaves your computer
([what is shared](docs/safety-and-privacy.md#what-is-shared): usage counts, and with the helper the layout a search picks).

**Your save → search (browser or helper) → helper writes the layout → exact launch → forecast = harvest**
([how it works](docs/how-it-works.md))

## Features

- **Layout search**: keeps the layout with the best simulated harvest of your own town.
- **Exact forecasts**: with the helper aiming, wood and stone matched the game to the unit in 5 of 5 live harvests.
- **Harvest replay**: every worker's flight, before and after, side by side.
- **Wedge launch (helper aim)**: when standing your Wishing Well in the bottom row gets the workers to top speed
  within seconds, the search keeps the Well there and launches into the wedge under it
  ([how](docs/how-it-works.md#what-the-search-keeps-when-the-helper-aims)).
- **Step-by-step moves**: the buildings to move, in order, and the angle to aim at.
- **Buy next**: buildings, plots and upgrades ranked by gain an hour and payback.
- **Characters**: who to play next for the unlocks that add the most.
- **Put it in your game**: download the new save (with your original as a backup), or let the helper write it.
- **Auto-harvest (helper)**: starts after 10 min without input, stops before its next step when you touch the mouse
  or keyboard. Off by default.

<table>
  <tr>
    <td width="50%"><img src="docs/assets/town-map.png" alt="The Town sheet: the sample town on a grid, each building at its true size and turn, the town value an hour and the aim."></td>
    <td width="50%"><img src="docs/assets/buy-next.png" alt="Buy next: purchases ranked by gain an hour in gold, with cost, payback time and a Buy button when you can afford it."></td>
  </tr>
  <tr>
    <td><b>Town</b>: drag a building and the score follows.</td>
    <td><b>Buy next</b>: what to buy for the most gain.</td>
  </tr>
  <tr>
    <td><img src="docs/assets/characters.png" alt="Characters: who to play next, each with level, XP to the next unlock and what that unlock adds an hour."></td>
    <td><img src="docs/assets/apply.png" alt="The Apply sheet: use the new layout, Harvest now with the helper, and the Auto-harvest switch."></td>
  </tr>
  <tr>
    <td><b>Characters</b>: who to play next.</td>
    <td><b>Apply</b>: the new save, or the helper does it.</td>
  </tr>
</table>

## Quick start

1. Open <https://ballxpit.alldonesites.com> and press **Try the demo** or **Load save**
   (`%USERPROFILE%\AppData\LocalLow\Kenny Sun\BALL x PIT\meta1.yankai`).
2. **Optimise** → **Find a better layout**, and pick how long to search (5 s to 30 min).
3. **Apply**: download the new save, or let the helper write it and harvest.

The helper is optional (Windows): download `ballxpit-helper.exe` from the
[latest release](https://github.com/jonathanavis96/ballxpit-planner/releases/latest) and double-click it
([details](helper/README.md)).

## Measured results

| What | Result |
|---|---|
| Live forecasts, 8 Dec 2026 | **5 of 5** harvests: wood and stone equal to the game's count; wheat in 3 of 5 |
| Reproduce one yourself | `scripts/reproduce-1357.sh` gives wheat **153**, wood **130**, stone **315**, as the game counted |
| Search speed, 30 s on one core | **~400** layouts a second on the sample town, **~50** on a late-game town (helper aim) |
| Fast harvest | a harvest's flight in **5-7 s** instead of 46-48 s |

How each was measured, and more: [docs/measured-results.md](docs/measured-results.md).

## Safety and privacy

### What the helper touches

- **Reads** your save folder, the game window, and the game's memory (read-only).
- **Writes to the save** only after a full backup, with the game closed: building positions and turns, the launch,
  the worker order and staffing, the Gatherer's Hut's direction, and the purchases and sales you press. Any other
  changed byte is refused.
- **Writes to the game's memory** only during a harvest it runs, and only in the game build it knows: the frame time
  and the aim, both put back after.
- **Runs** the game through Steam (closes it before a write, starts it after); records only when you switch Record on.
- **Never** injects code, calls into the game or changes its installed files; it updates only when signed.

It answers only on `127.0.0.1`, only to the planner's page, with its token. The exact fields, backups and what is
shared: [docs/safety-and-privacy.md](docs/safety-and-privacy.md).

## More

[FAQ](docs/faq.md) · [Building from source](docs/building.md) · [Contributing](CONTRIBUTING.md) ·
[Security](SECURITY.md) · [Licence](LICENSE): MIT for this project's own code and drawings ([NOTICE](NOTICE))

---

<sub>BALL x PIT Planner is an unofficial fan tool. It is not affiliated with or endorsed by the developers or publisher
of BALL x PIT. BALL x PIT's art, audio and text belong to their owners; the helper's screen crops in `data/ref/` are
the game's own art and are not under the MIT licence.</sub>
