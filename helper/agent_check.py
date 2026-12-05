"""python3 -m helper agent-check [--inline] [--shot] [--wincap] [--panel]: start the job agent on the game PC, time a few read-only calls,
and close it. Nothing is clicked, typed or written outside the agent's own folder; --shot also captures the game
monitor once (left monitor only) and times it. --inline runs the agent in the ssh session (no desktop, no scheduled
task): a transport check only. --wincap (the game open): the game window's own picture (PrintWindow, what the agent's
pictures are) next to the screen's (CopyFromScreen) of the same moment, with a test box carrying the panel's capture flag
over the top centre (a quarter of a second, no focus, no click): the same pixels outside the box, the game's inside it
(wincap(); the three frames are kept with --out)."""
import json
import os
import time

from .agent import AgentHost


def compare(before, win, screen, box, tol=8):
    """The three frames of wincap_check (PNG bytes) and the box (x, y, w, h): what differs where."""
    import io

    import numpy as np
    from PIL import Image
    a, b, c = (np.asarray(Image.open(io.BytesIO(p)).convert("RGB")).astype(np.int16) for p in (before, win, screen))
    x, y, w, h = box
    inside = np.zeros(a.shape[:2], bool)
    inside[y:y + h, x:x + w] = True

    def share(p, q, m):
        return round(float((np.abs(p - q).max(axis=2) > tol)[m].mean()), 4)
    rep = {"size": [a.shape[1], a.shape[0]],
           "outside_box_window_vs_screen": share(b, c, ~inside),       # the same moment: the same pixels
           "inside_box_window_vs_before": share(b, a, inside),         # the game's pixels, not the box
           "inside_box_screen_vs_before": share(c, a, inside),         # the box (or its black) in the screen's picture
           "outside_box_window_vs_before": share(b, a, ~inside),       # how much the game itself moved meanwhile
           "screen_box_mean_rgb": [round(float(v), 1) for v in c[inside].reshape(-1, 3).mean(axis=0)],
           "window_blank": bool((b == b[0, 0]).all())}
    moved = rep["outside_box_window_vs_before"]
    rep["ok"] = bool(not rep["window_blank"] and rep["outside_box_window_vs_screen"] < 0.01
                     and rep["inside_box_window_vs_before"] <= max(0.05, 2 * moved))
    return rep


def wincap(h, out=None, box_ms=250, affinity=True):
    """agent wincap_check: (report, the three PNGs)."""
    hd, data = h.call("wincap_check", box_ms=int(box_ms), affinity=bool(affinity), timeout=60)
    sizes = hd["sizes"]
    frames, off = [], 0
    for n in sizes:
        frames.append(data[off:off + n])
        off += n
    rep = compare(*frames, hd["box"])
    rep.update({k: hd.get(k) for k in ("box", "box_affinity", "box_layered", "win_ms", "screen_ms", "win_blank", "client")})
    if out:
        import os
        os.makedirs(out, exist_ok=True)
        for name, png in zip(("before", "window", "screen"), frames):
            with open(os.path.join(out, f"wincap-{name}.png"), "wb") as f:
                f.write(png)
    return rep, frames


def main(ssh_host, work, inline=False, shot=False, wincap_out=None, do_wincap=False, panel=False):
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
        if do_wincap:
            rep = t("window picture vs screen picture (wincap_check)", lambda: wincap(h, wincap_out, affinity=not os.environ.get("BXP_WINCAP_BOX_SEEN"))[0])
            print(json.dumps(rep, indent=1))
        if panel:
            # the job's own check (AgentHost.check_screen) against a capture-excluded box in the panel's colours, and
            # when a window picture comes back blank (wincap_probe: each PrintWindow way, with such a box up and after)
            rep = {"leaves_out": t("screen copy leaves the panel out? (panel_check)", lambda: h.check_screen(test=True)),
                   "check": h.screen_check}
            hd, _ = h.call("wincap_probe", box=True, timeout=30)
            rep["probe"] = {k: v for k, v in hd.items() if k not in ("id", "ok", "t_unix_ms")}
            print(json.dumps(rep, indent=1))
        rows.append(("hello", 0.0, json.dumps({k: h.hello.get(k) for k in ("version", "session", "virtual",
                                                                            "monitor")})))
    finally:
        a = time.monotonic()
        h.close()
        rows.append(("close", time.monotonic() - a, ""))
    for label, secs, v in rows:
        print(f"{label:45s} {secs * 1000:8.0f} ms  {v}")
    if panel:
        return 0 if rep["leaves_out"] is not None else 1
    return 0 if not do_wincap or rep.get("ok") else 1
