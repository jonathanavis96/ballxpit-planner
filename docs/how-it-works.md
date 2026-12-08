# How the planner forecasts a harvest exactly

A harvest in BALL x PIT is chaotic. Workers bounce thousands of times, and each bounce bends the next one, so a tiny
difference early on becomes a different harvest a few seconds later. Two examples from real harvests:

- Two harvests on 3 Dec 2026 (08:44 and 08:55) had the same layout and the same launch, to the bit. Only the length of
  the game's frames differed. One worker's aim was already 0.000012 off at its second bounce, 0.43 s after the launch.
- On the 05:13 harvest of 4 Dec, the simulator reproduced 100 % of the game's 4,163 bounces. With the aim moved by one
  bit of a 32-bit float (about 0.000001 degrees), it reproduced 0 %.

So "close enough" gives a different harvest. To forecast the one the game will play, everything that feeds it has to be
exactly the game's: the aim, the length of every frame, and the arithmetic of every bounce. Four pieces make that so.
The helper is needed for 1, 2 and 4; aiming by hand, the planner scores a spread of shots instead.

| | What | Measured |
|---|---|---|
| 1 | The exact aim, read from the game's memory | the launched aim equal to the aim read before the click, bit for bit |
| 2 | A fixed frame time | 14,624 frames of one harvest, every one exactly 1/240 s |
| 3 | Exact 32-bit physics | three harvests replayed bounce for bounce: 7,377, 9,600 and 2,505 bounces, all bit-exact |
| 4 | The planned aim written into the game and fired with the Shoot key | planned = written = saved = first worker's aim; 2,160 of 2,160 bounces bit-exact |

## 1. The exact aim, read from the game's memory

**The problem.** The helper aimed by moving the mouse to a pixel. To choose the pixel it needed a camera model: which
point on the ground each screen pixel points at. Over 47 harvests with a plan and a recorded launch, the launch missed
the plan by up to 0.046 degrees (median 0.004). Splitting the miss showed where it came from:

| Part | Largest | Median |
|---|---|---|
| The pixel grid (the nearest pixel to the planned angle) | 0.002° | 0.001° |
| The camera model (our pixel-to-ground map against the game's) | 0.046° | 0.005° |

Timing added nothing: the same pixel in the same view gave a bit-identical angle every time (6 groups, 14 harvests).
Writing the aim into the save did not help either: with a mouse, the game re-aims at the cursor on the first frame
(the save held 73.6138 degrees; the game launched 73.6005).

**How it was solved.** The game keeps the aim it will launch at in `BasePlayer._lastAimDir`, two 32-bit floats. The
helper hovers the pixel the camera model suggests, reads that value from the game's memory (read only), corrects the
model by the difference, tries the neighbouring pixels and keeps the one nearest the plan. The harvest is then
forecast at the angle actually read, not the one planned. A moving mouse or camera, or a read that does not fit the
pixel, stops the job instead of launching. On the harvest of 4 Dec 04:13, the launched aim was equal bit for bit to the
aim read before the click.

## 2. A fixed frame time

**The problem.** The game steps its physics by each frame's own measured length (`Time.deltaTime`), and that length
wobbles. On a 240 Hz monitor the common values were 0.0041625, 0.0041667 and 0.0041707 s, with 3 to 9 % of frames
doubled by a missed refresh; in the traces of 3 Dec, 55 % of frames were not the plain 1/240 s. Nothing in the game,
its settings or its save makes every frame the same length. In the simulator, a frame-time wobble of ±0.1 % alone
spread one harvest's wheat from 59 to 123.

**How it was solved.** Unity has a setting for recording video, `Time.captureDeltaTime`: when it is set, every frame
advances game time by exactly that much, however long it really took. The game never sets it. Reading the setter's
machine code in UnityPlayer.dll showed that it only stores 16 bytes in Unity's time manager: a count
(value × 141,120,000) and the rate 141,120,000 / 1. The helper writes those 16 bytes just before the launch and writes
0 back after. It first finds the setter by its bytes, checks the constant and the offsets it stores to, and refuses
anything it cannot confirm (for example after a game update); then the harvest runs at the game's own frame times and
the job says so. On the 04:13 harvest all 14,624 frames were exactly 1/240 s.

A side effect: during a harvest the game draws fewer frames a second than in the town (181 to 222 instead of 240), so
at 1/240 s per frame the harvest's game time ran slower than real time (0.75 to 0.92). The helper now uses the rate the
game held through its recent harvests. An optional fast harvest fixes each frame at 1/25 s of game time instead, which
runs the harvest 7.5 to 9.6 times faster than real time.

## 3. Exact 32-bit physics

**The problem.** The game computes in 32-bit floats (Unity and Box2D). A simulator in 64-bit floats rounds differently,
by a tiny amount each time, and in a chaotic harvest that is enough: replayed in 64-bit, three 4 Dec harvests reproduced
3.6 %, 0 % and 0.3 % of their bounces. Each difference had to be found in the game's code and copied exactly, one
harvest at a time, by replaying memory-traced harvests (every bounce the game counted) and stopping at the first bounce
that differed.

**What was found**, each confirmed against the game's traces:

- **Unity normalises a ray's direction as x × (1 / length)**, not x / length. With the reciprocal, 55 of 55 clean
  worker paths matched; with a plain divide, 53.
- **The launch speed is computed in 32-bit**: a +40 % worker under a 30 % speed bonus goes at 9.099999, not 9.1.
- **The top wall's normal is 0.99999994, not 1** (Box2D computes an edge's normal as edge × (1 / length), and 119.25
  rounds one unit under 1). Each bounce off it lengthens the aim by 2e-7.
- **A house that speeds its worker up multiplies in 32-bit**: the 64-bit product was one unit off in the last place in
  half of the traced bounces.
- **The wheat pickup reaches 0.135, not 0.125**: Box2D's polygon skin counts in the overlap. Two grazes, one each way,
  decided it.
- **Concave buildings are several convex pieces.** Unity splits a concave collider into convex Box2D pieces with the
  libtess2 tessellator, read from UnityPlayer.dll with Unity's public debug symbols and checked by running Unity's own
  code under an emulator. 56 of the 59 shaped building types are 2 to 6 pieces, and a ball 0.001 inside one piece still
  hits the inner edges of the others. One harvest went from 4,983 of 5,441 bounces to 5,441 of 5,441.
- **The pieces can depend on where the building stands.** Unity tessellates the points after its own 32-bit transform,
  whose rounding flips a collinear test in some places: 22,052 positions, now tabulated.

With these, three harvests made with a fixed frame time replay bit-exact in every bounce: 7,377, 9,600 and 2,505
bounces.

## 4. The planned aim, written into the game and fired with the Shoot key

**The problem.** Reading the aim (1) made the forecast exact for the angle the cursor gave, but a pixel moves the aim in
steps of about 0.002 degrees, and one bit of aim is another harvest: 47.000000 planned became 47.000009 launched, and
132.000000 became 132.000949. So the search's score of a plan was one random draw of that layout, not the harvest that
would be played.

**How it was solved.** From the game's code: when the game believes a controller is in use (`InputMgr.LastControlType`
= 1), it takes the aim from the right stick, which reads 0, so `_lastAimDir` keeps whatever is written there, and the
launch needs only the Shoot button. The game switches back to mouse mode only when the last device used *changes*, so
the order matters: Shoot key down (the game switches to keyboard and mouse), then the write, then key up, which
launches. Afterwards the helper sets `LastControlType` back to 0 and reads it back. It writes only those two fields,
only in the game build it knows, and falls back to the mouse click when it cannot confirm the build or an address.

Live on 4 Dec 06:03: planned 110 degrees. The bits written, the aim the game saved as its last launch, and the first
worker's direction in the trace were all the same (110.000001 as a 32-bit float). All 2,160 bounces replayed
bit-exact; stone 108 forecast against 107 in the game, gold 670 against 671.

## Other hard problems on the way

**The red aim line: misread, then proven from the game's code.** In harvest mode the game draws the aim line red for
some aims and will not launch them. The helper first judged "red" from the screenshot. On 4 Dec 04:07 to 04:12 it
refused three launches for red dots that were in fact orange scenery; one of them, clicked by hand at 04:13, fired
normally, and the rule was dropped on that evidence. Reading the code settled it: `BallPreview.SetAimDirWorker` turns
the line red and disables the launch when the aim's first hit is below y = -0.5 on a face that points straight down
(the constants -0.5 and 0.1 read from GameAssembly.dll), and `BaseMgr.LaunchWorkers` returns at once when the launch
is disabled. The 04:13 aim was white by that rule (its first hit at y +0.56). A live test at 09:08 clicked an aim the
rule calls red: no worker launched in 33,581 frames. Of 68 launches the game had recorded, 0 were red by the rule,
where 48 would be if aims were random. The search, Buy next and the helper now use the code's rule, never a colour on
screen.

**The 0.3 s launch gap is a knife edge.** Workers launch one after another when the game's physics clock, a 32-bit sum
of every step since the game started, has moved 0.3 s since the last launch. At 1/240 s, 72 frames is 0.30000001 s: a
margin of 1.5e-8 s, so rounding in that long sum decides whether a worker leaves on frame 72 or 73 (the traces show
73). The simulator has to land on the same frame, or every worker after it starts from a different place. At the fast
harvest's 1/25 s the gap falls between 0.28 and 0.32 s, 0.02 s from either side, which no drift in under about 4.5
hours of play can cross.

**Regrowth while the game was closed, and during the harvest.** When the game loads, it credits the time it was closed
in 125 s steps (407 s away counts as 375): resource tiles regrow, but the town's harvesters stand still. The split
between offline and online time is read from the harvesters' timers in the saves before and after (on one harvest:
41 s online, 11 s offline, where the two PCs' clocks said 13). The town also keeps ticking while the workers fly:
tiles regrow and Farms, Lumberyards and houses take from the tiles in range. Without that tick a replay reproduced
39.3 % of one harvest's bounces; with it, 100 %. The game's own clock is a 32-bit sum too, 0.4 % slow after 1,849 s,
and the simulator keeps it the same way.

**The screen replaced by memory.** The first versions read everything from screenshots and video: a camera model for
the aim, red pixels for the aim line, a recording for where the workers went. Each was approximate. Now the helper
reads the game's memory (read only, apart from the two approved writes above): the aim, the frame times, every
bounce and building hit as the game counted it, and the physics clock. The recording is kept only as a cross-check.

## What it adds up to

For a harvest the helper aims, with a fixed frame time and the aim written, there is one run, and it is the one the
planner scored. The search therefore scores each layout once instead of averaging many shots. On the harvest of 4 Dec
13:57 the forecast from the save before it matched the game exactly on wheat (153), wood (130) and stone (315); gold
is the only part left to chance, because the game rolls each Gold Mine hit at random. In five live harvests of 8 Dec
2026, at the fast harvest's 1/25 s frames, wood and stone matched the game to the unit every time. See
[Measured results](measured-results.md).

Aiming by hand, a shot lands a little differently each time (about ±6 degrees), so the planner scores a spread of shots
around your aim and shows the range.

## One engine, one search

The game's harvest is simulated in Rust, following every bounce in the game's own 32-bit physics. The site runs it as
WebAssembly in your browser; the helper runs the same code natively. The site, the helper and the command line all run
the one search in that engine.

## What the search keeps when the helper aims

- **Wedge lock.** If your town has a wedge that brings the workers up to top speed (under the Wishing Well, or a gap
  beside an unbought plot), the search keeps the wedge and its walls in place, and undoes any move after which the first
  worker no longer reaches top speed within 5 s. A Wishing Well that is not in the bottom row yet is moved there first,
  with the launch into the wedge under it; when that launch does not bring the crew to top speed, nothing is locked.
- **Edge-safe start.** It starts with Granite Slabs and Grand Trees off the edge cells where a worker that pierces them
  flies out of the town.
- **Tidy pass.** After it picks a layout, it moves harvesting buildings with nothing in range, and tiles that nothing
  reaches; it keeps the result only when it scores higher.
- **Shared starts.** With the helper, each search shares the layout it picked, and later searches start some of their
  tries from the layouts found for the most similar towns. Your search still scores everything on your own town.
