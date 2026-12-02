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
"""
import argparse
import json
import sys

from . import VERSION, config


def main(argv=None):
    ap = argparse.ArgumentParser(prog=config.CMD, description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", nargs="?", default="serve", choices=["serve", "selftest", "status", "backups", "fake"])
    ap.add_argument("--setup", action="store_true", help="write helper/config.json")
    ap.add_argument("--config", default=config.CONFIG_PATH)
    ap.add_argument("--port", type=int)
    ap.add_argument("--new-token", action="store_true", help="with --setup: replace the token")
    ap.add_argument("--open", action="store_true", help="open the web app already connected (one-time pairing code)")
    ap.add_argument("--window", action="store_true", help="show a small status window instead of the request log")
    ap.add_argument("--site", help="the web app to open (default: site_url in the config)")
    args = ap.parse_args(argv)

    if args.cmd == "selftest":
        from . import selftest
        return selftest.main()
    if args.cmd == "fake":
        return serve_fake(args)
    if args.setup:
        config.setup(args.config, {"new_token": True} if args.new_token else None)
        return 0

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
               backup_dir=os.path.join(tmp, "backups"), cloud_wait=5, confirm_wait=1)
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
