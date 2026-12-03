# web/

The planner as a static web app (`app/`, Preact) over the Rust engine compiled to WebAssembly (`../engine-rs/wasm`;
build it first with `bash ../engine-rs/wasm/build.sh`, see the top-level README).

    npm ci
    npm run dev            # Vite dev server on http://localhost:5173
    npm test               # typecheck + tests
    npm run build -w app   # static build into app/dist/

- `app/src/engine/` runs the WebAssembly engine in Web Workers (`local.ts`, one worker per search seed); the page never
  talks to a server.
- `app/src/helper/client.ts` talks to the optional helper on `127.0.0.1:8766` (`docs/contracts.md` section 2). The
  token `demo` (or `?helper=demo`) runs an in-page mock with the same answers, labelled as a demo on screen.
- `app/src/data/appdata.json` is built from `data/*.json` by `python3 app/scripts/build-appdata.py`;
  `app/src/data/gamedata.json` by `python3 ../tools/build_web_data.py` (see `tools/README.md`).
- `app/src/lib/links.ts`: the source and helper-download links (change them in a fork). The site serves the helper
  `.exe` itself from `/download/`; `npm run fetch-helper -w app` copies it from the latest release (checks its SHA-256).
- A double-click on the helper opens the site at `#pair=<one-time code>`; `app/src/state.ts` swaps it for the token
  (`POST /api/pair`) and clears it from the address bar.
- `app/scripts/shots.mjs`, `ui-shots.mjs`: Playwright screenshots against a local build, with your own save in
  `data/raw/save/meta1.yankai`.
- Design notes: `app/DESIGN.md`.

The build makes no external requests at runtime except to the helper on localhost; the fonts are bundled.
