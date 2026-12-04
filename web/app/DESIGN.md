---
name: BALL x PIT Planner
description: The town at the top of the pit. Warm earth, wheat-gold actions, ember for change, our own pixel icons, a map and a 3D model of the same town.
colors:
  pit-0: "#0e0a07"
  pit-1: "#17110c"
  pit-2: "#201811"
  pit-3: "#2a2017"
  seam: "#3a2c20"
  seam-2: "#54412f"
  bone: "#f1e6cc"
  bone-2: "#cdbd9c"
  bone-3: "#a3927a"
  gold: "#e9b84b"
  gold-2: "#ffd36b"
  gold-ink: "#2a1c08"
  ember: "#ff7c48"
  ember-2: "#ffa173"
  ok: "#95d47f"
  bad: "#ff6f5e"
  sky: "#8ec5ff"
  dirt: "#3d2c1d"
  rock: "#19130e"
  r-wheat: "#cfa53d"
  r-forest: "#4f8d46"
  r-stone: "#8d887f"
  r-work: "#bb7639"
  r-house: "#7e62b0"
  r-aura: "#3f9096"
  r-other: "#6f5442"
typography:
  display:
    fontFamily: "'Pixelify Sans', 'Barlow Semi Condensed', system-ui, sans-serif"
    fontWeight: 700
    use: "headings, the wordmark, sheet and mode names: words only, never figures"
  label:
    fontFamily: "'Barlow Semi Condensed', 'Barlow', system-ui, sans-serif"
    fontWeight: 600
    use: "labels, buttons, every figure (scores, step numbers, counters)"
  body:
    fontFamily: "'Barlow', system-ui, sans-serif"
    fontSize: "0.9375rem"
    fontWeight: 400
    lineHeight: 1.5
rounded:
  tag: "2px-3px"
  field: "4px"
  panel: "6px"
  segmented: "8px"
  feature: "10px (mode cards, the start picture)"
  pill: "999px (chips, the save chip, counts)"
  control: "4px pixel notch (clip-path) on buttons and badges, not a radius"
spacing: { 1: "4px", 2: "8px", 3: "12px", 4: "16px", 5: "24px", 6: "36px", 7: "56px" }
---

# Design System: BALL x PIT Planner

## Overview

The town stands at the top of the pit. The page is the dark earth around and below it (`pit-0` to `pit-3`), lit warmly from above (a faint
gold wash at the top of the page, like daylight over the town). The town itself is the dirt floor (`dirt`) inside
hatched rock (`rock`). Panels are slabs of earth: a 1 px `seam` edge, a soft top highlight and an offset shadow.

It is game-adjacent, not a copy of the game: every icon and picture is drawn for this site (pixel glyphs on a 10 x 10
grid in `src/lib/icons.ts`); none of the game's art, logo or lettering is used.

The mark (favicon, the helper's .exe and tray icon) is a gold ball over the pit, off a bounce from a house on the town's
ledge, drawn pixel for pixel at 16, 24 and 32 (`scripts/brand-art.py` writes every size; larger files are whole-number
enlargements). The tray adds a state dot: green while the planner is connected, ember while a job runs. The share
picture (`public/og.png`, `scripts/og-image.ts`) is the mark, the name and one line, centred above a tilted town of the
same glyphs: the middle 630 x 630 holds all three, so a chat app's square crop still reads (`og-x.png` keeps them beside
the town). The same script draws it in each shape the platforms ask for, every file under 300 KB: `og.png` 1200 x 630
(og:image, 1.91:1), `og-x.png` 1200 x 600 (twitter:image, X's 2:1 large card), `og-square.png` 1200 x 1200 and
`og-512.png` 512 x 512 (the mark large over the name), both served untagged for a card that asks by URL. Only `og.png`
is an og:image: Discord shows two or more as a gallery.

Dark is the identity; there is no light theme.

## Colour

- **Wheat gold** (`gold`, `gold-2`): the one action colour (primary buttons, the current sheet, a selected building's
  edge, the picked mode, the before/after handle). Text on gold is `gold-ink`.
- **Ember** (`ember`): change. The current move's arrow, the moving building's edge, step numbers, a parking spot.
  Nothing else is ember.
- **Green** (`ok`) is a gain (deltas, the pins that mark the proposal's biggest gains); **red** (`bad`) a loss or an
  error, and a spot a dragged building cannot go.
- **Sky** (`sky`): the launch and aim (the preview line, the angle fan, the sensitivity chart).
- Role colours fill buildings on the map and the 3D model: wheat, forest, stone (resource tiles, with a texture each),
  workstation, house, house with an aura, other building. Worker trails use their own light palette
  (`WORKER_COLOURS`), never ember.

## Type

Pixelify Sans (OFL) for headings and names, Barlow / Barlow Semi Condensed for everything else. **Figures never use
the pixel face**: its 5 reads as an 8 at small sizes. Tabular figures everywhere.

## Components

- **Stage**: the framed town. A bar with the Map / 3D toggle and the sheet's tools, the scene, a foot with the key and
  hints. Every town sheet uses it; Map and 3D draw the same buildings, selection and layers (`lib/scene.ts`).
- **Map**: SVG. Buildings at their true footprint and turn, filled by role, with their pixel icon and name fitted into
  the largest solid rectangle of the footprint, a level pip, a soft drop shadow (a stronger one when lifted).
  Editable (drag, arrow keys, R turns).
- **3D**: three.js, loaded on first use. Extruded footprints by role, icon on the roof, wheat stalks, trees, rocks,
  the pit walls stepping up round the land. Orbit, zoom, pan; click selects.
- **Step player**: transport (start, back, play / pause, next, end), a scrubber with one tick per step, a caption in
  plain words. Only the current move shows an arrow; the moving building lifts, glides and turns; future
  destinations are faint dashed ghosts; a parking spot is an ember ghost.
- **Before / after**: two scenes stacked, the proposal clipped from the handle (`clip-path`); keyboard through a range
  input. In 3D the same split is a scissor in one renderer.
- **Harvest replay**: workers as balls with fading trails, tiles dimming as they empty (dashed when empty: workers fly
  through), scaffolds with a gold fill bar, coins and takes popping as `+n`, counters under each side, a shared
  clock with 0.5 / 1 / 2 speeds.
- **Aim panel**: By hand / Helper aims switch, both scores, the landmark instruction as three steps, and the
  sensitivity chart (value of one harvest with the aim off by up to 8 degrees).
- **Aiming guide** (Town, and the proposal's How to aim tab; Map and 3D): a gold figure where to stand (the launch x
  on the bottom edge), the aim as a dashed sky line out to a white cursor cross placed as far up the aim as the view
  goes (the game aims from the player toward the cursor, so a far cursor turns the aim least for a slip of the hand),
  the stretch up to the first touch drawn solid with that building outlined in sky, and the faint sky wedge of aims
  that still first touch the same face (capped at 15 degrees each way). A side card says the same in four steps,
  with the slip angle at the cross worked out from the geometry. In 3D the guide draws over the buildings.
- **Live search**: aim mode chip, a marching gold time bar, the best score in large type with a stepped sparkline of
  how it climbed, four tiles (layouts tried and per second, harvests simulated and per second, cores in use, harvests
  per layout), and chips for what the current best moves; those buildings glow on the map. All from the engine's
  progress reports; rates are taken over the last 2.5 s of reports.
- **Buttons and segmented controls** have pixel-notched corners and a pressed bevel; panels have a 6 px radius.

## Motion

One authored moment per view: the step glide, the wipe, the replay. Sheets rise in once (8 px, 450 ms, ease-out).
Under `prefers-reduced-motion` the step player jumps from step to step, the replay waits for Play, the start
picture's ball stays still, and CSS transitions are cut to nothing.

## Layout

`minmax(0, 1fr) 380px` (stage and side panel, the side sticky). Below 1180 px the side panel flows under the stage
in columns; below 900 px the sheet tabs take their own row, the two replays become one with a switch, the modes
stack; below 560 px everything is one column.

## Do and don't

- Do show real numbers from the engine and the save, and say where a number comes from.
- Do keep one arrow on the map at a time.
- Don't put figures in the pixel face, use ember for anything but change, or use the game's art.
