"""python3 -m helper [--setup] [selftest | status | backups] [--config PATH] [--port N] [--open] [--window]

  python3 -m helper --setup     ask where the game runs, find the save folder and Steam, make a token
  python3 -m helper             start the service on 127.0.0.1:8766 (prints the token)
  python3 -m helper --open --window
                                what a double-click on ballxpit-helper.exe does: start the service, open the web app
                                already connected (one-time code in the link) and show a small status window
  python3 -m helper selftest    run the fake-game-PC tests (never touches a real game)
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
  python3 -m helper agent-check [--inline] [--shot]
                                start the job agent on the game PC, time a few read-only calls, close it
  python3 -m helper mem-probe [--mem-secs N]
                                check the read-only memory trace's layout on the running game (helper/memtrace.py)
Options may come before or after PLAN.json. In remote mode the harvest and now jobs run through one agent connection
(helper/agent.py); --no-agent uses the old one-ssh-per-call path.
"""
import argparse
import json
import sys

from . import VERSION, config


def make_parser():
    ap = argparse.ArgumentParser(prog=config.CMD, description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", nargs="?", default="serve",
                    choices=["serve", "selftest", "status", "backups", "fake", "harvest", "now", "agent-check",
                             "mem-probe"])
    ap.add_argument("plan", nargs="?", help="harvest: the plan file (launch_exact from tools/layout.py)")
    ap.add_argument("--keys", action="store_true", help="harvest: move the launcher with the arrow keys instead of "
                                                         "writing the launch into the save")
    ap.add_argument("--dry-run", action="store_true", help="harvest: aim and check, never launch")
    ap.add_argument("--apply-layout", action="store_true", help="harvest: also write the plan's positions")
    ap.add_argument("--any-order", action="store_true", help="harvest: launch even if the worker order differs")
    ap.add_argument("--model-aim", action="store_true", help="harvest: when the preview line is too short to read, launch on the camera model alone (launcher x is written into the save)")
    ap.add_argument("--no-record", action="store_true", help="harvest: no screen recording")
    ap.add_argument("--no-trim", action="store_true", help="harvest/now: keep only the untrimmed recording")
    ap.add_argument("--no-downloads", action="store_true", help="harvest/now: do not copy the trimmed recording to "
                                                                "Downloads (both PCs, ~/bin/to-downloads)")
    ap.add_argument("--no-agent", action="store_true", help="harvest/now: one ssh per call (the old path)")
    ap.add_argument("--search", action="store_true", help="now: search a layout on the saved town first")
    ap.add_argument("--seconds", type=float, help="now --search: the search budget (default 120)")
    ap.add_argument("--goal", help="now --search: build | mixed | resources (default build)")
    ap.add_argument("--aim", help="now --search: scripted | human (default scripted: this job aims)")
    ap.add_argument("--inline", action="store_true", help="agent-check: run the agent in the ssh session (no desktop)")
    ap.add_argument("--shot", action="store_true", help="agent-check: also capture the game monitor once")
    ap.add_argument("--mem-trace", action="store_true", help="harvest/now: record the read-only memory trace of the "
                                                             "harvest (helper/memtrace.py) into the job")
    ap.add_argument("--mem-secs", type=float, default=0, help="mem-probe: also trace this many seconds")
    ap.add_argument("--setup", action="store_true", help="write helper/config.json")
    ap.add_argument("--config", default=config.CONFIG_PATH)
    ap.add_argument("--port", type=int)
    ap.add_argument("--new-token", action="store_true", help="with --setup: replace the token")
    ap.add_argument("--open", action="store_true", help="open the web app already connected (one-time pairing code)")
    ap.add_argument("--window", action="store_true", help="show a small status window instead of the request log")
    ap.add_argument("--site", help="the web app to open (default: site_url in the config)")
    return ap


def parse(argv=None):
    """Options before or after the positionals (`harvest --apply-layout PLAN.json` as well as `harvest PLAN.json
    --apply-layout`): plain parse_args stops filling the optional positionals at the first option."""
    return make_parser().parse_intermixed_args(argv)


def main(argv=None):
    args = parse(argv)

    if args.cmd == "selftest":
        from . import selftest
        return selftest.main()
    if args.cmd == "fake":
        return serve_fake(args)
    if args.setup:
        config.setup(args.config, {"new_token": True} if args.new_token else None)
        return 0
    if args.cmd in ("harvest", "now"):
        return run_harvest_cli(args)
    if args.cmd == "agent-check":
        from os import environ
        from . import agent_check
        cfg = config.load(args.config)
        host = environ.get("BALLXPIT_SSH_HOST") or cfg.get("ssh_host")
        if not host:
            print("agent-check needs the game PC: set BALLXPIT_SSH_HOST or ssh_host in the config", file=sys.stderr)
            return 2
        return agent_check.main(host, environ.get("BALLXPIT_REMOTE_DIR") or cfg.get("remote_work_dir"),
                                inline=args.inline, shot=args.shot)
    if args.cmd == "mem-probe":
        from os import environ
        from . import memtrace
        cfg = config.load(args.config)
        host = environ.get("BALLXPIT_SSH_HOST") or cfg.get("ssh_host")
        if not host:
            print("mem-probe needs the game PC: set BALLXPIT_SSH_HOST or ssh_host in the config", file=sys.stderr)
            return 2
        return memtrace.main(host, environ.get("BALLXPIT_REMOTE_DIR") or cfg.get("remote_work_dir"), secs=args.mem_secs)

    import os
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

    from .server import make_server
    from .window import StatusWindow, ask_running, open_site
    port = args.port or cfg.get("port") or 8766
    site = args.site or cfg.get("site_url") or config.DEFAULTS["site_url"]
    try:
        srv = make_server(game, cfg["token"], port, quiet=args.window)
    except OSError:
        # the port is taken: if it is this helper, already running, just open the web app again through it
        code = ask_running(port, cfg["token"])
        if code and args.open:
            open_site(site, code, port)
            print("The helper is already running: opened the web app again.")
            return 0
        print(f"Port {port} is in use" + (" by the helper already running." if code else
              f" by another program: set another \"port\" in {args.config}."), file=sys.stderr)
        return 0 if code else 3

    def warm():  # find the save folder and Steam cache now, so the page's first /api/status is quick
        try:
            game.save_dir()
            game.cache_paths()
        except Exception as e:
            print(f"warning: {e}", file=sys.stderr)
    import threading
    threading.Thread(target=warm, daemon=True).start()
    if args.window:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            return StatusWindow(game, srv, cfg, port, site).run(open_first=args.open)
        finally:
            srv.shutdown()
            srv.server_close()
    if args.open:
        open_site(site, srv.pairing.new_code(), port)
    print(f"BALL x PIT helper {VERSION}, {cfg['mode']} mode"
          + (f" (game PC: ssh {cfg.get('ssh_host')})" if cfg["mode"] == "remote" else ""))
    print(f"Listening on http://127.0.0.1:{port}  (this PC only)")
    print(f"Token: {cfg['token']}")
    print("Paste the token into the web app once (or start with --open to open it connected). Stop with Ctrl+C.")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        srv.server_close()
    return 0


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
    from . import harvest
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
                "downloads": not args.no_downloads, "mem_trace": args.mem_trace or None}
        try:
            if args.cmd == "now":
                from . import now
                o = harvest.options(dict(opts, apply_layout=True, launch_if_closed=True))
                if plan is not None:
                    harvest.validate(plan, o)
                search = {k: v for k, v in (("seconds", args.seconds), ("goal", args.goal), ("aim", args.aim)) if v}
                job = game.start("now", lambda j: now.run(game, j, plan, o, search if args.search else None),
                                 dict(o, search=search if args.search else None))
            else:
                job = game.start_harvest(plan, opts)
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
