"""ui-clarity driver for the BALL x PIT Planner (web/app/dist): each function builds one screen's state in a fresh page,
through the demo (the sample town, no save file), so nothing personal is in the pictures. Config: ballxpit.yaml."""
SEARCH_MS = 300000
INIT_SCRIPT = "if (!sessionStorage.getItem('uic')) { localStorage.clear(); localStorage.setItem('view', 'map'); sessionStorage.setItem('uic', '1'); }"


def _go(pg, route="start"):
    pg.goto(pg.base.rstrip("/") + "/#/" + route)


def _settle(pg, ms=400):
    pg.wait_for_timeout(ms)


def _next(pg):
    pg.click(".demo-actions .btn-primary")


def start(pg):
    _go(pg)
    pg.wait_for_selector(".demo-cta button")
    _settle(pg, 1200)


def start_auto(pg):
    start(pg)
    pg.click(".mode:has(#m2-h) .mode-head")
    pg.eval_on_selector("#m2-h", "el => el.scrollIntoView({ block: 'start' })")
    _settle(pg)


def helper_offline(pg):
    start_auto(pg)
    pg.click(".helper-manual summary >> nth=0")
    pg.fill(".helper-form input", "not-a-real-token")
    pg.click(".helper-form button[type=submit]")
    pg.wait_for_selector(".helper-error", timeout=30000)
    pg.eval_on_selector(".mode:has(#m2-h)", "el => el.scrollIntoView({ block: 'start' })")
    _settle(pg)


def bad_file(pg):
    start(pg)
    pg.set_input_files("input[type=file]", files=[{"name": "meta1.yankai", "mimeType": "application/octet-stream", "buffer": b"not a save file"}])
    pg.wait_for_selector(".hero .error", timeout=20000)
    _settle(pg)


def _demo(pg, mode="manual"):
    start(pg)
    if mode == "auto":
        pg.click(".mode:has(#m2-h) .mode-head")
    pg.click(".demo-cta button")
    pg.wait_for_url("**/#/town")
    pg.wait_for_function("() => /\\d/.test(document.querySelector('.sb-value')?.textContent ?? '')", timeout=60000)
    _settle(pg, 800)


def town_map(pg):
    _demo(pg)


def town_3d(pg):
    _demo(pg)
    pg.click(".view-toggle button:has-text('3D')")
    pg.wait_for_selector(".town3d-host canvas", timeout=30000)
    _settle(pg, 2500)


def town_selected(pg):
    _demo(pg)
    pg.locator(".bld").nth(8).click()
    _settle(pg)


def optimise_live(pg):
    _demo(pg)
    _next(pg)
    pg.wait_for_selector(".live-time", timeout=30000)
    _settle(pg, 5000)


def _proposal(pg, mode="manual"):
    _demo(pg, mode)
    _next(pg)
    pg.wait_for_selector(".proposal-view", timeout=SEARCH_MS)
    _settle(pg, 1500)


def proposal(pg):
    _proposal(pg)


def steps(pg):
    _proposal(pg)
    _next(pg)
    _next(pg)
    _settle(pg, 1500)


def aim(pg):
    _proposal(pg)
    pg.click(".tabs button:has-text('How to aim')")
    pg.wait_for_selector(".stage-body svg .guide", timeout=120000)
    _settle(pg, 800)


def replay(pg):
    _proposal(pg)
    pg.click(".tabs button:has-text('Harvest replay')")
    pg.wait_for_selector(".replay", timeout=120000)
    _settle(pg, 3000)


def apply_empty(pg):
    _demo(pg)
    _go(pg, "apply")
    _settle(pg, 2000)


def apply(pg):
    _proposal(pg)
    for _ in range(4):
        _next(pg)
        _settle(pg, 300)
    pg.wait_for_url("**/#/apply")
    pg.wait_for_selector(".apply-plan table", timeout=60000, state="attached")
    _settle(pg, 800)


def apply_auto(pg):
    _proposal(pg, "auto")
    for _ in range(4):
        _next(pg)
        _settle(pg, 300)
    pg.wait_for_url("**/#/apply")
    pg.wait_for_selector(".apply-helper", timeout=60000)
    _settle(pg, 800)


def harvest(pg):
    _demo(pg)
    _go(pg, "harvest")
    pg.wait_for_selector(".replay", timeout=120000)
    _settle(pg, 3000)


def buy_next(pg):
    _demo(pg)
    _go(pg, "upgrades")
    _settle(pg, 3000)


def characters(pg):
    _demo(pg)
    _go(pg, "characters")
    _settle(pg, 1500)
