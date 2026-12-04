"""What a job is doing right now, in words a player understands: the overlay on the game PC (helper/overlay.py) and the
website (GET /api/job/<id> "now" and "plan", docs/contracts.md) show the same names.

A job names each activity as it begins (Job.doing); `secs` is how long it usually takes (medians of 51 full runs on
2-3 December), for the progress bar and the time left."""

# id: (what the player reads, usual seconds)
STEPS = {
    "search": ("Searching for a better layout", 120),
    "presearch": ("Searching for a better layout while you play", 120),
    "wait": ("Waiting until the harvest is due", 300),
    "save": ("Saving your game", 9),
    "close": ("Closing the game", 1),
    "backup": ("Backing up your save", 2),
    "layout": ("Re-arranging your town's layout", 1),
    "position": ("Moving your character into position", 1),
    "restore": ("Putting your old save back", 2),
    "start": ("Starting the game", 16),
    "load": ("Loading your town", 3),
    "view": ("Lining up the view", 14),
    "aim": ("Aiming", 3),
    "launch": ("Launching", 2),
    "harvest": ("Harvesting", 25),
    "read": ("Reading what came in", 6),
}

# what each kind of job does, in order. A step that turns out not to be needed is passed over. "autoharvest" is the
# player's own (helper/autoharvest_player.py).
PLANS = {
    "harvest": ["save", "close", "backup", "layout", "position", "start", "load", "view", "aim", "launch", "harvest",
                "read"],
    "autoharvest": ["save", "close", "backup", "layout", "position", "start", "load", "view", "aim", "launch", "harvest",
                    "read"],
    "now": ["save", "close", "search", "backup", "layout", "position", "start", "load", "view", "aim", "launch",
            "harvest", "read"],
    # "now" pressed before the harvest is due (helper/now.py _early): the search first, while he plays
    "now-early": ["presearch", "wait", "save", "close", "backup", "layout", "position", "start", "load", "view", "aim",
                  "launch", "harvest", "read"],
    "apply": ["save", "close", "backup", "layout", "start", "load"],
    "restore": ["close", "backup", "restore", "start", "load"],
}


def plan(kind, skip=()):
    """[{"id", "text", "secs"}] for a kind of job, without the steps in skip; [] for a kind with no plan."""
    return [{"id": i, "text": STEPS[i][0], "secs": STEPS[i][1]} for i in PLANS.get(kind, ()) if i not in skip]


def progress(steps, now_id, elapsed):
    """(n, of, seconds left) at `elapsed` seconds into the step now_id: n from 1; left None for a step not in the plan."""
    ids = [s["id"] for s in steps]
    if now_id not in ids:
        return None, len(ids), None
    k = ids.index(now_id)
    left = max(0.0, steps[k]["secs"] - elapsed) + sum(s["secs"] for s in steps[k + 1:])
    return k + 1, len(ids), left
