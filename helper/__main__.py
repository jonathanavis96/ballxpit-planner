"""python3 -m helper [--setup] [selftest | status | backups] [--config PATH] [--port N] [--open] [--window]

  python3 -m helper --setup     ask where the game runs, find the save folder and Steam, make a token
  python3 -m helper             start the service on 127.0.0.1:8766 (prints the token)
  python3 -m helper --open --window
                                what a double-click on ballxpit-helper.exe does: start the service, open the web app
                                already connected (one-time code in the link) and show the icon by the clock
                                (from source: a small status window)
  python3 -m helper selftest    run the fake-game-PC tests (never touches a real game; -j N processes)
  python3 -m helper status      print /api/status once and exit (read-only)
  python3 -m helper backups     list the backups and exit
  python3 -m helper fake        serve a pretend game PC (a copy of a save in a temp folder), for trying the API
                                and developing the web app without a game; never touches real files
  python3 -m helper harvest PLAN.json [--keys] [--dry-run] [--apply-layout] [--any-order] [--no-record]
                                the harvest job (helper/harvest.py) from the command line, printing each step;
                                without helper/config.json it drives `ssh $BALLXPIT_SSH_HOST` (remote mode)
  python3 -m helper now [PLAN.json | --search [--seconds N] [--goal G] [--aim A]] [--dry-run] [--no-record]
                        [--no-trim] [--no-downloads] [--any-order]
                                layout + harvest in one command, game open or closed (helper/now.py)
  python3 -m helper agent-check [--inline] [--shot] [--wincap [--wincap-out DIR]] [--panel]
                                start the job agent on the game PC, time a few read-only calls, close it
  python3 -m helper autoharvest tick|job|status [--dry-run]
                                the auto-harvest (helper/autoharvest.py, scripts/autoharvest.sh: the 60 s timer)
  python3 -m helper newday [--look] [--unknown-wait S] [--waste-harvest] [--no-save]
                                a new in-game day: start a pit run, abandon it, back to the town, a new harvest
                                (helper/newday.py); --look: one screenshot classified, no input
  python3 -m helper save-quit   save through the pause menu, then quit the game (nothing else)
  python3 -m helper buy BUY.json [--plan PLAN.json] [--check] [--no-relaunch]
                                the site's Buy / Upgrade / Buy all from the command line: save and quit the game, write
                                the purchases (tools/save_buy.py items) and the moves that make room for them in one go,
                                start the game, check its memory holds them; --check: only check them on the save
  python3 -m helper fixed-dt [--restore]
                                read the running game's Time.captureDeltaTime (helper/fixeddt.py); --restore writes 0
                                back when an earlier agent could not
  python3 -m helper mem-probe [--mem-secs N]
                                check the read-only memory trace's layout on the running game (helper/memtrace.py)
Options may come before or after PLAN.json. In remote mode the harvest and now jobs run through one agent connection
(helper/agent.py); --no-agent uses the old one-ssh-per-call path.
"""
import argparse
import json
import os
import sys

from . import VERSION, config


FORCE_RULES = ("build-first", "unlock-first", "tile-rule", "keep-current")  # helper/harvest.py FORCE_RULES


def _force_arg(v):
    """--force RULE[,RULE]: only the rule names (a plan path here means PLAN.json was put after a bare --force)."""
    names = [x.strip() for x in v.split(",") if x.strip()]
    bad = [x for x in names if x not in FORCE_RULES]
    if bad or not names:
        raise argparse.ArgumentTypeError(f"--force names the rule(s) it overrides: {', '.join(FORCE_RULES)} (not "
                                         f"{v!r}; put PLAN.json before --force)")
    return ",".join(names)


def make_parser():
    ap = argparse.ArgumentParser(prog=config.CMD, description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", nargs="?", default="serve",
                    choices=["serve", "selftest", "status", "backups", "fake", "harvest", "now", "agent-check",
                             "mem-probe", "fixed-dt", "harvest-check", "overlay-check", "newday", "save-quit", "buy"])
    ap.add_argument("plan", nargs="?", help="harvest: the plan file (launch_exact from tools/layout.py)")
    ap.add_argument("--keys", action="store_true", help="harvest: move the launcher with the arrow keys instead of "
                                                         "writing the launch into the save")
    ap.add_argument("--dry-run", action="store_true", help="harvest: aim and check, never launch")
    ap.add_argument("--apply-layout", action="store_true", help="harvest: also write the plan's positions")
    ap.add_argument("--any-order", action="store_true", help="harvest: launch even if the worker order differs")
    ap.add_argument("--model-aim", action="store_true", help="harvest: when the preview line is too short to read, launch on the camera model alone (launcher x is written into the save)")
    ap.add_argument("--no-read-aim", action="store_true", help="harvest/now: do not read the game's aim before the click "
                    "(helper/aimread.py); aim by the camera model")
    ap.add_argument("--harvest-wait", type=float, default=0, help="harvest/now: the town shows the Harvest button "
                    "dimmed: look again until it lights, up to this many seconds (the game's clock brings the harvest "
                    "back; default 0: stop at once)")
    ap.add_argument("--no-record", action="store_true", help="harvest: no screen recording")
    ap.add_argument("--plan", dest="buy_plan", help="buy: a layout plan (final: [{id, pos}]) written in the same go")
    ap.add_argument("--check", action="store_true", help="buy: only check the purchases on the save, write nothing")
    ap.add_argument("--no-relaunch", action="store_true", help="buy: leave the game closed after the write")
    ap.add_argument("--no-trim", action="store_true", help="harvest/now: keep only the untrimmed recording")
    ap.add_argument("--no-downloads", action="store_true", help="harvest/now: do not copy the trimmed recording to "
                                                                "Downloads (the game PC's, ~/bin/to-downloads --gamepc-only)")
    ap.add_argument("--no-agent", action="store_true", help="harvest/now: one ssh per call (the old path)")
    ap.add_argument("--search", action="store_true", help="now: search a layout on the saved town first")
    ap.add_argument("--force", nargs="?", const=True, default=False, type=_force_arg, metavar="RULE[,RULE]",
                    help="harvest/now: run a plan its search marked NOT ACCEPTABLE (refused without it). A bare "
                         "--force passes the tile rule only; a build-first or unlock-first failure needs the rule named: "
                         "--force build-first (put PLAN.json before --force)")
    ap.add_argument("--seconds", type=float, help="now --search: the search budget (default 120)")
    ap.add_argument("--goal", help="now --search: build | mixed | resources (default build)")
    ap.add_argument("--aim", help="now --search: scripted | human (default scripted: this job aims)")
    ap.add_argument("--no-early", action="store_true",
                    help="now --search: with the harvest not yet due, do not search the live save first and wait; "
                         "save, quit and search as soon as asked")
    ap.add_argument("--inline", action="store_true", help="agent-check: run the agent in the ssh session (no desktop)")
    ap.add_argument("--shot", action="store_true", help="agent-check: also capture the game monitor once")
    ap.add_argument("--wincap", action="store_true", help="agent-check: the game window's own picture against the "
                    "screen's, with a test box carrying the panel's capture flag (read-only; the game open)")
    ap.add_argument("--panel", action="store_true", help="agent-check: does a screen copy leave the panel out (the "
                    "job's panel_check, against a box in its colours), and when a window picture comes back blank")
    ap.add_argument("--wincap-out", help="agent-check --wincap: keep the three frames in this folder")
    ap.add_argument("--look", action="store_true", help="newday: one screenshot, classified and kept; no input")
    ap.add_argument("--unknown-wait", type=float, help="newday: seconds an unknown screen may last (a load) before "
                                                       "the job stops (default 25)")
    ap.add_argument("--waste-harvest", action="store_true", help="newday: go on although today's harvest is unused")
    ap.add_argument("--no-save", action="store_true", help="newday: no pause-menu save + Continue at the end")
    ap.add_argument("--no-run", action="store_true", help="newday: only wait for the harvest refresh (600 world s "
                                                          "after the last harvest); no pit run")
    ap.add_argument("--max-refresh-wait", type=float, help="newday: the longest wait in seconds for the harvest to "
                                                           "come back (600 world s after the last; default 660)")
    ap.add_argument("--mem-trace", action="store_true", help="harvest/now: record the read-only memory trace of the "
                                                             "harvest (helper/memtrace.py) into the job")
    ap.add_argument("--angle-tol", type=float, help="harvest/now: the aim check's angle floor in degrees (default "
                                                    "0.5; the limit is max(this, 2.5 sigma)): for a view whose preview "
                                                    "read is known to be biased")
    ap.add_argument("--fixed-dt", nargs="?", const="auto", metavar="SECS", help="harvest/now: a fixed frame time for "
                    "the harvest: Unity's Time.captureDeltaTime set in the game just before the launch click and written "
                    "back to 0 after the summary (helper/fixeddt.py). On by default at "
                    "1 / the website's frame rate (else the one this PC holds; now --search scores the plan at it), and a "
                    "harvest goes on without it when it cannot be set; with this option it is not launched then. SECS: "
                    "that frame time (e.g. 0.0041625)")
    ap.add_argument("--no-fixed-dt", action="store_true", help="harvest/now: no fixed frame time")
    ap.add_argument("--fast", dest="fast", action="store_true", default=None,
                    help="harvest/now: the fast harvest, 1/25 s of game time a frame (helper/fixeddt.FAST_HZ; the search "
                         "scores at it too); default: config fast_harvest (the website's setting, off)")
    ap.add_argument("--no-fast", dest="fast", action="store_false", help="harvest/now: not the fast harvest")
    ap.add_argument("--write-aim", action="store_true", default=None, help="harvest/now: the aim written into the game "
                    "(helper/aimwrite.py) or no launch. On by default: the launch at the plan's exact angle, by the game's "
                    "Shoot key; the mouse click at the nearest pixel only when the game's build or addresses cannot be "
                    "confirmed")
    ap.add_argument("--no-write-aim", dest="write_aim", action="store_false", help="harvest/now: launch by the mouse click")
    ap.add_argument("--restore", action="store_true", help="fixed-dt: write 0 back")
    ap.add_argument("--set", action="store_true", help="fixed-dt: a launch by hand at a fixed frame time: set it, "
                    "trace, wait for the harvest's save (or --secs), write 0 back and read it back")
    ap.add_argument("--hz", default="auto", help="fixed-dt --set: the rate (default auto: measured now and snapped)")
    ap.add_argument("--secs", type=float, default=300, help="fixed-dt --set: the most seconds to wait (default 300)")
    ap.add_argument("--out", help="fixed-dt --set: a folder for report.json and memtrace.txt")
    ap.add_argument("--mem-secs", type=float, default=0, help="mem-probe: also trace this many seconds")
    ap.add_argument("--jobs", "-j", type=int, help="selftest: worker processes (default one per CPU core, within the "
                                                   "free memory; 1 runs every test in this process)")
    ap.add_argument("--setup", action="store_true", help="write helper/config.json")
    ap.add_argument("--config", default=config.CONFIG_PATH)
    ap.add_argument("--port", type=int)
    ap.add_argument("--new-token", action="store_true", help="with --setup: replace the token")
    ap.add_argument("--open", action="store_true", help="open the web app already connected (one-time pairing code)")
    ap.add_argument("--window", action="store_true", help="show the icon by the clock (from source: a small status window) instead of the request log")
    ap.add_argument("--site", help="the web app to open (default: site_url in the config)")
    ap.add_argument("--updated-from", metavar="VERSION", help=argparse.SUPPRESS)  # set by helper/update.py's restart
    ap.add_argument("--version", action="version", version=VERSION)
    return ap


def parse(argv=None):
    """Options before or after the positionals (`harvest --apply-layout PLAN.json` as well as `harvest PLAN.json
    --apply-layout`): plain parse_args stops filling the optional positionals at the first option."""
    return make_parser().parse_intermixed_args(argv)


def relaunch_args(argv):
    """The arguments a restart after an update passes on: the same, without --open (the page is open already) and
    without an earlier --updated-from; a --config path made absolute (the new one starts in the .exe's folder)."""
    out, skip, cfg_next = [], False, False
    for a in argv:
        if skip:
            skip = False
        elif cfg_next:
            out.append(os.path.abspath(a))
            cfg_next = False
        elif a == "--updated-from":
            skip = True
        elif a == "--config":
            out.append(a)
            cfg_next = True
        elif a.startswith("--config="):
            out.append("--config=" + os.path.abspath(a.split("=", 1)[1]))
        elif a != "--open" and not a.startswith("--updated-from="):
            out.append(a)
    return out


def bind(make, wait):
    """make() until the port is free, for up to `wait` seconds (after an update the old helper is just letting go)."""
    import time
    end = time.monotonic() + wait
    while True:
        try:
            return make()
        except OSError:
            if time.monotonic() >= end:
                raise
            time.sleep(0.25)


def main(argv=None):
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv[:1] == ["autoharvest"]:  # its own options (helper/autoharvest.py)
        from . import autoharvest
        return autoharvest.main(raw_argv[1:])
    args = parse(argv)

    if args.cmd == "harvest-check":  # does this helper carry the harvest's screen reading? (plan: a frame to check)
        from . import harvest_check
        return harvest_check.main(args.plan)
    if args.cmd == "overlay-check":  # the panel on the screen and out of screen captures (Windows; plan: a picture)
        from . import overlay
        return overlay.check(args.plan)
    if args.cmd == "selftest":
        from . import selftest
        return selftest.main(jobs=args.jobs)
    if args.cmd == "fake":
        return serve_fake(args)
    if args.setup:
        config.setup(args.config, {"new_token": True} if args.new_token else None)
        return 0
    if args.cmd in ("harvest", "now"):
        return run_harvest_cli(args)
    if args.cmd in ("newday", "save-quit", "buy"):
        return run_newday_cli(args)
    if args.cmd == "agent-check":
        from os import environ
        from . import agent_check
        cfg = config.load(args.config)
        host = environ.get("BALLXPIT_SSH_HOST") or cfg.get("ssh_host")
        if not host:
            print("agent-check needs the game PC: set BALLXPIT_SSH_HOST or ssh_host in the config", file=sys.stderr)
            return 2
        return agent_check.main(host, environ.get("BALLXPIT_REMOTE_DIR") or cfg.get("remote_work_dir"),
                                inline=args.inline, shot=args.shot, do_wincap=args.wincap,
                                wincap_out=args.wincap_out, panel=args.panel)
    if args.cmd == "fixed-dt":
        from os import environ
        from . import fixeddt
        cfg = config.load(args.config)
        host = environ.get("BALLXPIT_SSH_HOST") or cfg.get("ssh_host")
        if not host:
            print("fixed-dt needs the game PC: set BALLXPIT_SSH_HOST or ssh_host in the config", file=sys.stderr)
            return 2
        return fixeddt.main(host, environ.get("BALLXPIT_REMOTE_DIR") or cfg.get("remote_work_dir"), args.restore,
                            do_set=args.set, hz=args.hz, secs=int(args.secs), out=args.out)
    if args.cmd == "mem-probe":
        from os import environ
        from . import memtrace
        cfg = config.load(args.config)
        host = environ.get("BALLXPIT_SSH_HOST") or cfg.get("ssh_host")
        if not host:
            print("mem-probe needs the game PC: set BALLXPIT_SSH_HOST or ssh_host in the config", file=sys.stderr)
            return 2
        return memtrace.main(host, environ.get("BALLXPIT_REMOTE_DIR") or cfg.get("remote_work_dir"), secs=args.mem_secs)

    if not os.path.exists(args.config):
        print(f"No {args.config} yet: run  {config.CMD} --setup  first.", file=sys.stderr)
        return 2
    cfg = config.load(args.config)
    if not cfg.get("token"):
        print(f"The config has no token: run  {config.CMD} --setup", file=sys.stderr)
        return 2
    from .jobs import Game
    game = Game(cfg, config.make_host(cfg))
    if args.cmd == "status":
        print(json.dumps(game.status(), indent=2))
        return 0
    if args.cmd == "backups":
        print(json.dumps(game.backups(), indent=2))
        return 0

    from . import update
    from .server import make_server
    from .window import ask_running, make_window, open_site
    port = args.port or cfg.get("port") or 8766
    site = args.site or cfg.get("site_url") or config.DEFAULTS["site_url"]
    from .control import SharedLock
    game.shared_lock = SharedLock.default()  # the maintainer's PC: the site's jobs queue with the loop and the auto-harvest
    game.config_path = args.config
    if cfg.get("mode") == "remote":
        from .agent import make_agent_host
        game.remote_agent = lambda: make_agent_host(cfg)  # the site's harvests, as the command line's
    updater = update.Updater(cfg, args.config, sys.executable if config.FROZEN else os.path.join(config.HOME_DIR, update.EXE),
                             game.game_lock)
    updater.restart_args = relaunch_args(raw_argv)
    make = lambda: make_server(game, cfg["token"], port, quiet=args.window, updater=updater)  # noqa: E731
    try:
        srv = bind(make, 15 if args.updated_from else 0)
    except OSError:
        # the port is taken: if it is this helper, already running, just open the web app again through it (and
        # leave any update to that one: only the helper that holds the port installs one)
        code = ask_running(port, cfg["token"])
        if code and args.open:
            open_site(site, code, port)
            print("The helper is already running: opened the web app again.")
            return 0
        print(f"Port {port} is in use" + (" by the helper already running." if code else
              f" by another program: set another \"port\" in {args.config}."), file=sys.stderr)
        return 0 if code else 3
    restart_now = False
    if updater.active:
        updater.state = updater._load_state()  # as it is now that this helper holds the port
        update.cleanup(config.HOME_DIR)
        if args.updated_from:
            if update.mark_started(config.HOME_DIR, args.updated_from):
                updater.state = updater._load_state()  # "updated from ... to ..." for the site and the window
        elif updater.pending() and game.game_lock.acquire(blocking=False):
            # staged before the last stop: install it before serving (nothing runs yet; the lock keeps it so)
            print(f"Installing the downloaded helper update (v{updater.available()['version']}) ...")
            updater.locked, updater.phase, restart_now = True, "restarting", True
            if args.open:  # a double-click: the new version opens the web app, as this start would have
                updater.restart_args = updater.restart_args + ["--open"]

    if config.FROZEN and os.name == "nt" and args.window and cfg["mode"] == "local":
        from .overlay import Overlay  # what a job is doing, on top of the game
        game.overlay = Overlay(game, cfg, cfg_path=args.config).start()
    from .autoharvest_player import PlayerAutoHarvest  # OFF unless the player switches it on (Fully automated mode)
    game.auto = PlayerAutoHarvest(game, cfg, args.config).start()

    def warm():  # find the save folder and Steam cache now, so the page's first /api/status is quick
        try:
            game.save_dir()
            game.cache_paths()
        except Exception as e:
            print(f"warning: {e}", file=sys.stderr)
    import threading

    def banner():
        threading.Thread(target=warm, daemon=True).start()
        if args.window:
            return
        if args.open:
            open_site(site, srv.pairing.new_code(), port)
        print(f"BALL x PIT helper {VERSION}, {cfg['mode']} mode"
              + (f" (game PC: ssh {cfg.get('ssh_host')})" if cfg["mode"] == "remote" else ""))
        print(f"Listening on http://127.0.0.1:{port}  (this PC only)")
        print(f"Token: {cfg['token']}")
        print("Paste the token into the web app once (or start with --open to open it connected). Stop with Ctrl+C.")
    first = True
    if not restart_now:
        updater.start()
        from . import usage  # the anonymous usage counts (helper/usage.py): "start", and "install" on the first run
        usage.start(cfg, args.config, "start", mode=cfg.get("mode"), exe=config.FROZEN, win=os.name == "nt")
    while True:
        if restart_now:
            srv.server_close()
        else:
            if first:
                banner()
            win = make_window(game, srv, cfg, port, site, updater=updater, cfg_path=args.config) if args.window else None
            asked = threading.Event()  # set only when the updater asked: Q or Ctrl+C at the same moment still quits

            def stop_serving(win=win, srv=srv, asked=asked):  # the updater found a moment with no job
                asked.set()
                if win:
                    win.stop.set()
                else:
                    threading.Thread(target=srv.shutdown, daemon=True).start()
            updater.request_restart = stop_serving
            quit_ = False
            try:
                if win:
                    threading.Thread(target=srv.serve_forever, daemon=True).start()
                    win.run(open_first=args.open and first)
                else:
                    srv.serve_forever()
            except KeyboardInterrupt:
                print("\nstopped")
                quit_ = True
            finally:
                if win:
                    srv.shutdown()
                srv.server_close()
            first = False
            quit_ = quit_ or bool(win and win.quit)  # Q or Ctrl+C in the window
            if quit_ or not asked.is_set() or updater.phase != "restarting":
                if updater.locked:  # the updater took the job lock just as the helper was told to stop
                    updater.locked = False
                    game.game_lock.release()
                return 0
        restart_now = False
        if updater.restart():
            config.UPDATED = True
            return 0  # the new version serves now
        updater.restart_args = relaunch_args(raw_argv)  # serving on: a later update must not open the page again
        print(f"update not installed: {updater.error}", file=sys.stderr)
        try:
            srv = bind(make, 60)
        except OSError as e:
            print(f"The helper could not take port {port} back after the update failed ({e}); start it again.",
                  file=sys.stderr)
            return 3
        updater.start()


def run_harvest_cli(args):
    import os
    import time
    if args.cmd == "harvest" and not args.plan:
        print("usage: python3 -m helper harvest PLAN.json [--keys] [--dry-run] ...", file=sys.stderr)
        return 2
    if args.cmd == "now" and bool(args.plan) == bool(args.search):
        print("usage: python3 -m helper now PLAN.json | --search [--seconds N] [--goal G] ...", file=sys.stderr)
        return 2
    plan = json.load(open(args.plan)) if args.plan else None
    if os.path.exists(args.config):
        cfg = config.load(args.config)
    elif os.environ.get("BALLXPIT_SSH_HOST"):  # no config: the game PC over ssh (scripts/br-harvest.sh sets it)
        cfg = dict(config.DEFAULTS, mode="remote", ssh_host=os.environ["BALLXPIT_SSH_HOST"])
    else:
        print(f"No {args.config}: run  {config.CMD} --setup  first, or set BALLXPIT_SSH_HOST to the game PC's ssh "
              "host.", file=sys.stderr)
        return 2
    if os.environ.get("BALLXPIT_REMOTE_DIR"):
        cfg["remote_work_dir"] = os.environ["BALLXPIT_REMOTE_DIR"]
    from .jobs import Game, save_layout
    from . import harvest, usage
    if not args.dry_run:   # the job is counted (anonymous usage counts, helper/usage.py; off in the config or BXP_USAGE=off)
        usage.start(cfg, args.config if os.path.exists(args.config) else None, what=None)
    t_host = time.monotonic()
    if cfg["mode"] == "remote" and not args.no_agent:
        from .agent import make_agent_host
        host = make_agent_host(cfg)
        print(f"agent on {cfg.get('ssh_host')} ready in {time.monotonic() - t_host:.1f} s (one connection for the job)",
              flush=True)
    else:
        host = config.make_host(cfg)
    try:
        game = Game(cfg, host)
        opts = {"mode": "keys" if args.keys else "save", "dry_run": args.dry_run, "apply_layout": args.apply_layout,
                "any_order": args.any_order, "model_aim": args.model_aim, "record": not args.no_record, "trim": not args.no_trim,
                "downloads": not args.no_downloads, "mem_trace": args.mem_trace or None,
                "read_aim": not args.no_read_aim, "force": args.force,
                "harvest_wait": max(0.0, args.harvest_wait)}
        if args.no_fixed_dt:
            opts["fixed_frame"] = False
        if getattr(args, "fast", None) is not None:
            opts["fast"] = args.fast
        if args.angle_tol is not None:
            opts["angle_tol"] = args.angle_tol
        try:
            if args.cmd == "now":
                from . import now
                o = harvest.with_fixed_dt(harvest.options(dict(opts, apply_layout=True, launch_if_closed=True,
                                                                force=args.force)), args.fixed_dt)
                o = harvest.with_write_aim(o, args.write_aim)
                if plan is not None:
                    harvest.validate(plan, o)  # refuses a NOT ACCEPTABLE plan without --force
                search = {k: v for k, v in (("seconds", args.seconds), ("goal", args.goal), ("aim", args.aim)) if v}
                if args.no_early:
                    search["early"] = False
                job = game.start("now", lambda j: now.run(game, j, plan, o, search if args.search else None),
                                 dict(o, search=search if args.search else None))
            else:
                job = game.start_harvest(plan, opts, fixed_dt=args.fixed_dt, write_aim=args.write_aim)
        except save_layout.SaveError as e:  # refused before anything is touched
            print(f"refused: {e}", file=sys.stderr)
            return 2
        print(f"{args.cmd} job {job.id} ({cfg['mode']} mode{', ' + cfg.get('ssh_host', '') if cfg['mode'] == 'remote' else ''})"
              f"; frames and job.json in {job.dir}", flush=True)
        seen = 0
        while job.thread.is_alive() or seen < len(job.log_lines):
            lines = list(job.log_lines)
            for ln in lines[seen:]:
                print(ln, flush=True)
            seen = len(lines)
            time.sleep(0.5)
        r = job.to_json()
        print(json.dumps({k: r.get("result", {}).get(k) for k in ("check", "recorded_launch", "gathered", "recording",
                                                                  "launch_written")}, indent=1))
        from .now import report
        print(report(job))
        if getattr(host, "agent", False):
            print(f"agent connection: started in {host.connect_secs:.1f} s")
        print(f"status: {r['status']}")
        return 0 if r["status"] == "done" else 1
    finally:
        if hasattr(host, "close"):
            host.close()
        usage.flush()   # the job's count, if any, on its way before the process ends


def run_newday_cli(args):
    """newday and save-quit: one agent connection, the job's log as it goes, the timings at the end."""
    import os
    import time
    if os.path.exists(args.config):
        cfg = config.load(args.config)
    elif os.environ.get("BALLXPIT_SSH_HOST"):
        cfg = dict(config.DEFAULTS, mode="remote", ssh_host=os.environ["BALLXPIT_SSH_HOST"])
    else:
        print(f"No {args.config}: set BALLXPIT_SSH_HOST to the game PC's ssh host.", file=sys.stderr)
        return 2
    if os.environ.get("BALLXPIT_REMOTE_DIR"):
        cfg["remote_work_dir"] = os.environ["BALLXPIT_REMOTE_DIR"]
    if cfg["mode"] != "remote":
        print("newday / save-quit drive the game PC through the job agent: remote mode only", file=sys.stderr)
        return 2
    from .agent import make_agent_host
    from .jobs import Game
    from . import newday
    t_host = time.monotonic()
    host = make_agent_host(cfg)
    print(f"agent on {cfg.get('ssh_host')} ready in {time.monotonic() - t_host:.1f} s", flush=True)
    try:
        game = Game(cfg, host)
        o = newday.options({"unknown_wait": args.unknown_wait, "waste_harvest": args.waste_harvest,
                            "save": not args.no_save, "max_refresh_wait": args.max_refresh_wait,
                            "run": not args.no_run})
        if args.cmd == "buy":
            with open(args.plan) as f:
                buys = json.load(f)
            lay = None
            if args.buy_plan:
                with open(args.buy_plan) as f:
                    lay = json.load(f)
            if args.check:
                print(json.dumps(game.check_buy(buys, lay), indent=1))
                return 0
            job = game.start_buy(buys, lay, relaunch=not args.no_relaunch)
        elif args.cmd == "save-quit":
            def fn(j):
                if game.host.game_running():
                    newday.leave_harvest_mode(game, j, o)
                game.step_quit(j, save_first=True)
        elif args.look:
            fn = lambda j: newday.look_only(game, j, o)  # noqa: E731
        else:
            fn = lambda j: newday.run(game, j, o)  # noqa: E731
        if args.cmd != "buy":
            job = game.start(args.cmd, fn, dict(o, look=args.look))
        print(f"{args.cmd} job {job.id}; frames and job.json in {job.dir}", flush=True)
        seen = 0
        while job.thread.is_alive() or seen < len(job.log_lines):
            lines = list(job.log_lines)
            for ln in lines[seen:]:
                print(ln, flush=True)
            seen = len(lines)
            time.sleep(0.3)
        r = job.to_json()
        print(newday.report(job) if args.cmd != "buy" else json.dumps(job.result, indent=1, default=str))
        print(f"agent: {json.dumps(host.stats())[:400]}")
        print(f"status: {r['status']}")
        return 0 if r["status"] == "done" else 1
    finally:
        host.close()


def serve_fake(args):
    import os
    import tempfile
    import time

    from .fakehost import FakeHost
    from .jobs import Game
    from .selftest import find_save_src
    from .server import make_server
    tmp = tempfile.mkdtemp(prefix="bxp-fake-")
    fake = FakeHost(find_save_src(), root=os.path.join(tmp, "pc"), running=True)
    cfg = dict(config.DEFAULTS, mode="fake", token=os.environ.get("HELPER_TOKEN") or "fake-token",
               backup_dir=os.path.join(tmp, "backups"), cloud_wait=5, confirm_wait=1,
               # a local copy of the game's Balls_Data for the art and models (BALLXPIT_GAME_DIR), never shipped
               game_dir=os.environ.get("BALLXPIT_GAME_DIR") or None)
    game = Game(cfg, fake, sleep=lambda s: time.sleep(min(s, 0.5)), jobs_dir=os.path.join(tmp, "jobs"))
    from .autoharvest_player import PlayerAutoHarvest  # the switch works; the pretend player is always at the PC
    game.auto = PlayerAutoHarvest(game, cfg, unsupported=False, probe=lambda: {"fg_is_game": True, "idle_s": 0}).start()
    port = args.port or 8766
    srv = make_server(game, cfg["token"], port)
    print(f"FAKE game PC in {tmp} (nothing real is touched)")
    print(f"Listening on http://127.0.0.1:{port}  token: {cfg['token']}")
    if args.site or args.open:  # a pretend double-click: a one-time link to the web app, connected
        from .server import PAIR_TTL
        from .window import open_site, site_link
        site = args.site or config.DEFAULTS["site_url"]
        code = srv.pairing.new_code()
        print(f"Pairing link (one use, {PAIR_TTL} s): {site_link(site, code, port)}", flush=True)
        if args.open:
            open_site(site, code, port)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
