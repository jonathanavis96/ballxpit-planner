"""python3 -m helper [--setup] [selftest | status | backups] [--config PATH] [--port N]

  python3 -m helper --setup     ask where the game runs, find the save folder and Steam, make a token
  python3 -m helper             start the service on 127.0.0.1:8766 (prints the token)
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
    ap = argparse.ArgumentParser(prog="python3 -m helper", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", nargs="?", default="serve", choices=["serve", "selftest", "status", "backups", "fake"])
    ap.add_argument("--setup", action="store_true", help="write helper/config.json")
    ap.add_argument("--config", default=config.CONFIG_PATH)
    ap.add_argument("--port", type=int)
    ap.add_argument("--new-token", action="store_true", help="with --setup: replace the token")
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
        print(f"No {args.config} yet: run  python3 -m helper --setup  first.", file=sys.stderr)
        return 2
    cfg = config.load(args.config)
    if not cfg.get("token"):
        print("The config has no token: run  python3 -m helper --setup", file=sys.stderr)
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
    port = args.port or cfg.get("port") or 8766
    srv = make_server(game, cfg["token"], port)

    def warm():  # find the save folder and Steam cache now, so the page's first /api/status is quick
        try:
            game.save_dir()
            game.cache_paths()
        except Exception as e:
            print(f"warning: {e}", file=sys.stderr)
    import threading
    threading.Thread(target=warm, daemon=True).start()
    print(f"BALL x PIT helper {VERSION}, {cfg['mode']} mode"
          + (f" (game PC: ssh {cfg.get('ssh_host')})" if cfg["mode"] == "remote" else ""))
    print(f"Listening on http://127.0.0.1:{port}  (this PC only)")
    print(f"Token: {cfg['token']}")
    print("Paste the token into the web app once. Stop with Ctrl+C.")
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
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
