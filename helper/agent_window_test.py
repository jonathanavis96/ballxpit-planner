"""The real agent (helper/agent/BxpAgent.cs) against a real window on Windows: python -m helper.agent_window_test

A pretend game (a small WinForms program called Balls.exe, drawing a pattern whose every pixel says where it is, and
writing down every click) is put at several places and sizes, windowed and borderless. The agent must capture exactly
its client area, every click must land on the pixel asked for, and nothing may be captured or clicked anywhere else.
It needs an interactive desktop (the release workflow's Windows runner has one) and moves the mouse: not for a PC
someone is using. Elsewhere it says so and passes."""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

PRETEND = r"""
using System; using System.Drawing; using System.Drawing.Imaging; using System.IO; using System.Windows.Forms;
using System.Runtime.InteropServices;
public class Balls : Form {
  [DllImport("user32.dll")] static extern bool SetProcessDpiAwarenessContext(IntPtr v);
  static string dir; Bitmap bmp;
  Balls(int x, int y, int w, int h, bool border) {
    Text = "BALL x PIT (pretend)"; StartPosition = FormStartPosition.Manual; AutoScaleMode = AutoScaleMode.None;
    FormBorderStyle = border ? FormBorderStyle.FixedSingle : FormBorderStyle.None; TopMost = true;
    ClientSize = new Size(w, h); Location = new Point(x, y);
    bmp = new Bitmap(w, h, PixelFormat.Format32bppArgb);
    for (int j = 0; j < h; j++) for (int i = 0; i < w; i++) bmp.SetPixel(i, j, Color.FromArgb(i % 256, j % 256, (i / 256) * 16 + j / 256));
    MouseDown += delegate(object s, MouseEventArgs e) { File.AppendAllText(Path.Combine(dir, "clicks.txt"), e.X + " " + e.Y + "\n"); };
    var t = new Timer(); t.Interval = 100; t.Tick += delegate {
      var p = PointToScreen(Point.Empty);
      File.WriteAllText(Path.Combine(dir, "where.txt"), p.X + " " + p.Y + " " + ClientSize.Width + " " + ClientSize.Height);
      var m = Path.Combine(dir, "move.txt");
      if (File.Exists(m)) { var a = File.ReadAllText(m).Trim().Split(' '); try { File.Delete(m); } catch { }
        if (a[0] == "min") WindowState = FormWindowState.Minimized; else Location = new Point(int.Parse(a[0]), int.Parse(a[1])); }
    }; t.Start();
  }
  protected override void OnPaintBackground(PaintEventArgs e) { }
  protected override void OnPaint(PaintEventArgs e) { e.Graphics.DrawImageUnscaled(bmp, 0, 0); }
  [STAThread] public static void Main(string[] a) {
    try { SetProcessDpiAwarenessContext(new IntPtr(-4)); } catch { }
    dir = a[0]; Application.Run(new Balls(int.Parse(a[1]), int.Parse(a[2]), int.Parse(a[3]), int.Parse(a[4]), a[5] == "1"));
  }
}
"""


def build(d):
    src, exe = os.path.join(d, "Balls.cs"), os.path.join(d, "Balls.exe")
    with open(src, "w", encoding="utf-8") as f:
        f.write(PRETEND)
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                    f"Add-Type -Path '{src}' -ReferencedAssemblies System.Drawing,System.Windows.Forms "
                    f"-OutputAssembly '{exe}' -OutputType WindowsApplication"], check=True, timeout=120)
    return exe


def wait(fn, secs=15, what=""):
    t0 = time.monotonic()
    while time.monotonic() - t0 < secs:
        try:
            v = fn()
            if v:
                return v
        except (OSError, ValueError):
            pass
        time.sleep(0.1)
    raise AssertionError(f"timed out: {what}")


def read(d, name):
    with open(os.path.join(d, name)) as f:
        return f.read()


def main():
    if os.name != "nt":
        print("agent_window_test: Windows only, skipped")
        return 0
    import numpy as np
    from PIL import Image
    from .agent import _gv, local_agent_host
    from .host import HostError, LocalHost
    gv = _gv()
    d = tempfile.mkdtemp(prefix="bxp-window-")
    exe = build(d)
    cov = tempfile.mkdtemp(prefix="bxp-cover-")
    shutil.copy(exe, exe.replace("Balls.exe", "Cover.exe"))
    fails = []

    def rep(ok, what):
        print(("ok   " if ok else "FAIL ") + what, flush=True)
        if not ok:
            fails.append(what)

    h = local_agent_host()
    try:
        _, _, dw, dh = h.hello["virtual"]
        print("desktop", h.hello["virtual"], "agent", h.hello.get("version"))
        rep(h.client, "the agent reads the game window, not a monitor")
    finally:
        h.close()
    cases = [("windowed, offset", 37, 23, 820, 610, True), ("borderless at 0,0", 0, 0, 1024, 700, False),
             ("borderless, offset", 101, 57, 853, 640, False)]
    cases = [c for c in cases if c[1] + c[3] + 20 <= dw and c[2] + c[4] + 50 <= dh]
    rep(bool(cases), "the desktop is large enough for a window")
    for name, x, y, w, ht, border in cases:
        for f in ("clicks.txt", "where.txt"):
            if os.path.exists(os.path.join(d, f)):
                os.remove(os.path.join(d, f))
        proc = subprocess.Popen([exe, d, str(x), str(y), str(w), str(ht), "1" if border else "0"])
        h = None
        try:
            where = [int(v) for v in wait(lambda: read(d, "where.txt"), what="the pretend game").split()]
            time.sleep(1.0)
            h = local_agent_host()
            ws = h.window_state()
            rep(ws["window"] == where and where[2:] == [w, ht] and ws["on_game_monitor"],
                f"{name}: the client area {ws['window']} (the window says {where})")
            # without the agent (PowerShell's BxpWin, a player whose agent did not start): the same client area, not
            # the title bar and borders around it
            ps = LocalHost().window_state()
            rep(ps["window"] == where, f"{name}: without the agent too, the client area {ps['window']}")
            png = h.screenshot()
            im = Image.open(io.BytesIO(png))
            v = gv.view_of(im)
            a = np.asarray(im.convert("RGB")).astype(int)
            jj, ii = np.mgrid[0:ht, 0:w]
            want = np.stack([ii % 256, jj % 256, (ii // 256) * 16 + jj // 256], -1)
            same = (a.shape == want.shape) and float((np.abs(a - want).max(-1) == 0).mean())
            rep(a.shape[:2] == (ht, w) and same > 0.98 and v == gv.View(w, ht),
                f"{name}: the capture is the client area to the pixel ({same:.4f} of its pixels), stamped {v}")
            # clicks: canonical points out, the window's own pixels under them
            pts = [(w // 2, ht // 2), (40, 40), (w - 41, ht - 33), (w // 3, ht - 60)]
            for nx, ny in pts:
                X, Y = v.from_native(nx, ny)
                r = h.desktop_steps([["move", X, Y, 50], ["click_here", X, Y, 150]])
                if r.get("stopped"):
                    rep(False, f"{name}: the click at {nx},{ny} was not made: {r['stopped']}")
            got = [tuple(int(q) for q in ln.split()) for ln in read(d, "clicks.txt").splitlines()]
            rep(got == pts, f"{name}: clicks land on the pixel asked for ({got})")
            for bad in ((v.from_native(-3, 10)), (v.from_native(w, ht // 2)), (v.from_native(10, ht + 1))):
                try:
                    h.desktop_steps([["move", v.from_native(50, 50)[0], v.from_native(50, 50)[1], 0],
                                     ["click", *bad, 0]])
                    rep(False, f"{name}: a point outside the window was not refused")
                except HostError as e:
                    rep("outside the game window" in str(e), f"{name}: a point outside the window is refused")
            try:  # the agent's own check, with the size the steps were made for wrong
                h.call("steps", steps=[["move", "5", "5", "0"]], client=[w + 2, ht])
                rep(False, f"{name}: steps for another window size were not refused")
            except HostError as e:
                rep("steps were made for" in str(e), f"{name}: steps made for another window size are refused")
            with open(os.path.join(d, "move.txt"), "w") as f:
                f.write(f"{x + 11} {y + 9}")
            wait(lambda: [int(q) for q in read(d, "where.txt").split()][:2] == [where[0] + 11, where[1] + 9],
                 what="the window to move")
            rep(h.window_state()["window"][:2] == [where[0] + 11, where[1] + 9], f"{name}: the moved window is found")
            # another program's window over the game and in front: nothing is captured or clicked
            cover = subprocess.Popen([exe.replace("Balls.exe", "Cover.exe"), cov, str(where[0]), str(where[1]),
                                      str(w), str(ht), "0"])
            try:
                wait(lambda: read(cov, "where.txt"), what="the covering window")
                time.sleep(1.0)
                for st in ([["shot", "x"]], [["click", *v.from_native(w // 2, ht // 2), 0]], [["key", "A", 20]]):
                    try:
                        h.desktop_steps(st)
                        rep(False, f"{name}: {st[0][0]} ran with another window over the game")
                    except HostError as e:
                        rep("GameNotFront" in str(e), f"{name}: {st[0][0]} is refused behind another window ({e})")
                rep(not os.path.exists(os.path.join(cov, "clicks.txt")), f"{name}: no click reached the other window")
            finally:
                cover.kill()
                cover.wait(10)
                os.remove(os.path.join(cov, "where.txt"))
            with open(os.path.join(d, "move.txt"), "w") as f:
                f.write("min")
            time.sleep(1.5)
            try:
                h.desktop_steps([["shot", "x"]])
                rep(False, f"{name}: a minimised window was captured")
            except HostError as e:
                rep("closed, minimised" in str(e) or "no game window" in str(e) or "GameNotFront" in str(e),
                    f"{name}: a minimised window is not captured")
        finally:
            if h is not None:
                h.close()
            proc.kill()
            proc.wait(10)
            time.sleep(0.5)
    print(json.dumps({"failed": len(fails)}))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
