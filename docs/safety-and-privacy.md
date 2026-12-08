# Safety and privacy

The detail behind the short list in the [README](../README.md#what-the-helper-touches).

## What the helper touches

| | What |
|---|---|
| **Reads** | Your save folder; the game window's pixels on its own monitor; the running game's memory (the aim, the harvest state), read-only |
| **Writes to the save** | Only after a full copy of the save folder, with the game closed: building positions and turns, the harvest launch spot and angle, the worker order, the Gatherer's Hut direction, which character works each building, and the purchases and Market sales you press (Buy, Upgrade, Sell) at the game's own prices. Any other changed byte is refused. |
| **Writes to the game's memory** | Two things, only during a harvest the helper runs, both put back after: Unity's frame time (`Time.captureDeltaTime`) and the aim (`InputMgr.LastControlType` and `BasePlayer._lastAimDir`). Only in the game build it knows; otherwise it writes nothing there and aims with a mouse click. |
| **Runs** | The game, through Steam (closed the normal way before a write, started again after); a recording only when you switch Record on. |
| **Never** | Injects code, calls functions in the game, or changes the game's installed files. It installs an update only when it is signed with the project's release key. |

The helper runs on the PC with the game. It answers only on `127.0.0.1`, only to the planner's page, and only with its
token.

**Auto-harvest** is off until you switch it on. It starts only after 10 minutes without input, and stops before its
next step when you touch the mouse or keyboard.

## Backups

Every write starts with a full copy of the save folder, and the helper's **Restore** button puts any copy back. The
Apply sheet always offers your original save next to the new one.

### Put a new save in by hand

1. Close the game and wait a few seconds, so Steam finishes syncing to Steam Cloud.
2. Keep the backup file somewhere safe.
3. Replace `meta1.yankai` with the new file. Leave `meta1_backup.yankai` alone: it is the game's own last save.
4. Start the game. If Steam asks which copy to keep, choose **the copy on this computer**.

To undo, close the game and put the backup back as `meta1.yankai`.

## What is shared

- **Your save is never uploaded.** The site reads it in your browser.
- **Usage counts.** The site and the helper count visits, searches, harvests, installs and downloads under a random
  id. No name, no folders, no save; the site keeps no IP address. The site also uses Google Analytics, with cookies.
  To turn the helper's counts off, set `"usage_stats": false` in its `config.json`.
- **Shared layouts (helper only).** When a search ends, the helper shares the layout it picked: your town's building
  types, levels and positions, the plots you own, the launch, the score with the frame rate and aim (helper or hand)
  it was scored at, the search goal, and the helper's version, under a random id. Nothing else.

To report a security problem privately: [SECURITY.md](../SECURITY.md).
