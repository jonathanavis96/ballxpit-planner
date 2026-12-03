"""python3 -m helper agent-check [--inline] [--shot]: start the job agent on the game PC, time a few read-only calls,
and close it. Nothing is clicked, typed or written outside the agent's own folder; --shot also captures the game
monitor once (left monitor only) and times it. --inline runs the agent in the ssh session (no desktop, no scheduled
task): a transport check only."""
import json
import time

from .agent import AgentHost


def main(ssh_host, work, inline=False, shot=False):
    t0 = time.monotonic()
    h = AgentHost(ssh_host, work, inline=inline, monitor=None if inline else (0, 0, 2560, 1509))
    rows = [("connect + hello (relay, task, agent start)", time.monotonic() - t0, "")]
    try:
        def t(label, fn):
            a = time.monotonic()
            v = fn()
            rows.append((label, time.monotonic() - a, v if isinstance(v, str) else json.dumps(v)[:120]))
            return v
        t("game running?", h.game_running)
        sd = t("find the save folder", h.find_save_dir)
        if sd:
            meta = h.join(sd, "meta1.yankai")
            t("sha1 of meta1.yankai", lambda: h.sha1(meta))
            t("read meta1.yankai", lambda: f"{len(h.read_file(meta))} bytes")
            t("list the save folder", lambda: len(h.list_dir(sd)))
        if not inline:
            t("window state", h.window_state)
        if shot:
            t("screenshot (game monitor, PNG)", lambda: f"{len(h.screenshot())} bytes")
        rows.append(("hello", 0.0, json.dumps({k: h.hello.get(k) for k in ("version", "session", "virtual",
                                                                            "monitor")})))
    finally:
        a = time.monotonic()
        h.close()
        rows.append(("close", time.monotonic() - a, ""))
    for label, secs, v in rows:
        print(f"{label:45s} {secs * 1000:8.0f} ms  {v}")
    return 0
