# FAQ

## Do I need the helper?

No. Searching, the replay, Buy next and Characters all work in the browser. The helper adds the game controls:
writing the save, exact aim, harvesting for you and one-click buying.

## Why is gold a range?

The game rolls each Gold Mine hit at random. Aiming by hand also varies a shot by a few degrees, so the planner shows
the spread of many shots. With the helper aiming, wheat, wood and stone come out as one number.

## What happens after a game update?

The data is from game version 1.308. The helper writes to the game's memory only in the build it knows; otherwise it
aims with a mouse click. Every save the planner writes is read back and checked. Regenerating the data:
[tools/README.md](../tools/README.md#regenerating-the-game-data).

## Mac, Linux or Steam Deck?

The site runs in any modern browser. The helper `.exe` is for Windows; its source runs with Python 3.10+
([helper/README.md](../helper/README.md)).

## Windows warns about the helper

Windows SmartScreen may warn the first time, because the program is not code-signed: choose **More info**, then
**Run anyway**. The helper updates itself, and only takes an update signed with the project's release key.

## Is any of the game's art or text in here?

The site's icons and pictures are drawn for the planner, and the data files hold only the numbers and names it computes
with. One exception: the helper recognises the game's screens by comparing them with small crops of them, kept in
[`data/ref/`](../data/ref) and bundled in the helper `.exe`. Those crops are the game's own art and belong to its owners.
With the helper connected, the 3D view can also show art from your own installed copy, labelled as such; none of that
is stored or published.
