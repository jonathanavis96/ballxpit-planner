# Building from source

You need Rust (with the `wasm32-unknown-unknown` target), Node.js 24 and Python 3.10+.

    rustup target add wasm32-unknown-unknown
    cargo install wasm-bindgen-cli --version 0.2.108
    (cd engine-rs && cargo test --release && bash wasm/build.sh)   # the engine, and its WebAssembly build
    cd web && npm ci
    npm run dev            # http://localhost:5173
    npm test               # typecheck and app tests
    npm run build -w app   # the static site, in web/app/dist/

| Folder | What |
|---|---|
| [`engine-rs/`](../engine-rs) | The engine in Rust: save reader and writer, scoring, the harvest simulator, the search (`wasm/` for the site, `cli/` for the `bxp` command line) |
| [`web/app/`](../web/app) | The site (Preact and Vite), served as static files from Cloudflare Workers |
| [`helper/`](../helper) | The optional helper in Python (the save work needs only the standard library; reading the screen needs NumPy, SciPy and Pillow); [`packaging/`](../packaging) builds the `.exe` (tests: `python3 -m helper selftest`) |
| [`tools/`](../tools) | The save writer the helper uses, the game-data extraction, and command-line tools that call the engine |
| [`docs/`](.) | [how-it-works.md](how-it-works.md), [contracts.md](contracts.md) (the data shapes the three parts share) |

Tests that need a real save look for `data/raw/save/meta1.yankai` (git-ignored) and skip without it. Each helper
release is a `vX.Y.Z` tag; the [release notes](https://github.com/jonathanavis96/ballxpit-planner/releases) say what
changed.

The README's pictures come from the live site. `node web/app/scripts/readme-media.mjs --out DIR` takes the screenshots
of the demo. The GIF is the demo town with a Wishing Well added (`python3 tools/readme_well_town.py well.yankai`):
`node web/app/scripts/readme-wedge.mjs well.yankai --out DIR` searches it with the helper aiming and takes the replay's
frames, and `scripts/readme-gif.sh DIR/wedge` turns them into `docs/assets/replay.gif`.
