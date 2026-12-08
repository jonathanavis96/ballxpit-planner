# Measured results

The full table behind the short one in the [README](../README.md#measured-results). Forecasts and searches are
simulations; a search is random, so two searches of one town can differ.

| What | Result | How it was measured |
|---|---|---|
| Live forecasts, 8 Dec 2026 | **5 of 5** harvests: wood and stone equal to the game's count. Wheat equal in 3; 1 and 23 off in the other two (of 2,010 and 1,464). Total miss over all five: 24 units | Live harvests with the aim written and the helper's Fast harvest on (every frame 1/25 s of game time, so the harvest runs about 8x faster), while building helper v0.2.74 and v0.2.75. The forecast is made at the launch's frame and compared with the game's harvest counter. The first two jobs still read the launch a frame off; their rows are re-run at the right frame |
| Reproduce one yourself | Wheat **153**, wood **130**, stone **315**, as the game counted on 4 Dec 2026 | `scripts/reproduce-1357.sh` (needs Rust and jq) forecasts that harvest from the save before it. Rerun with the engine of 8 Dec: still 153, 130 and 315 |
| Search speed | It depends on the town. Layouts tried in a 30 s search on one core: the sample town (65 buildings and tiles, 9 workers) **12,167** with the helper aiming (about 400 a second), **22,137** by hand (about 740); a late-game town (830 buildings and tiles, 17 workers) **1,461** with the helper aiming (about 50) | 8 Dec 2026: the site's search run natively (`bxp one-search`), one 30 s try per row, on one core of a Ryzen 5 5600X while the PC was busy with other work; the seconds include setup and the tidy pass. The site runs one try per core, less one |
| Edge-safe start | **+3.65 %** on a real late-game town (14 of 16 paired searches better); no change on a 12-town benchmark (-0.11 %) | 16 paired searches of 12,000 moves each, on and off, at 25 frames a second |
| Tidy pass (helper aim) | Kept in **8 of 8** tries of a 2-minute search on a real town (it is kept only when the layout scores higher) | The site's search run natively, 8 tries side by side, 20 % of the time kept for the tidy pass |
| Fast harvest | A harvest's flight went from **46-48 s to 5-7 s**; a whole job, game restart included, about 30 s | The helper's own step log, five live jobs on 4 Dec 2026 ([data](assets/data/harvest-time-4dec.json)) |

How the forecast is made exact, and what the search keeps when the helper aims: [how-it-works.md](how-it-works.md).
