"""Where the game runs: one interface, two setups.

LocalHost   the game is on this PC. Native Windows Python, or WSL on that PC reaching /mnt/c. PowerShell runs
            directly in the user's session, so desktop actions (close, launch, click, screenshot) just run.
RemoteHost  the game is on another Windows PC reached with `ssh HOST` (remote shell PowerShell). A plain ssh
            command runs in session 0 and cannot see the desktop, so desktop actions run as a one-off
            interactive scheduled task (`/it`, started with `conhost.exe --headless`), deleted after use.
            Scratch files live only in %USERPROFILE%\\<remote_work_dir> (default ballxpit-helper).

Paths are the host's own: Windows paths for RemoteHost and native Windows Python, /mnt/c/... under WSL.
"""
import base64
import hashlib
import io
import json
import ntpath
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import time

from . import APP_ID, capturegate

GAME_PROCESS = "Balls"
SAVE_SUBDIR = r"AppData\LocalLow\Kenny Sun\BALL x PIT"
TASK_NAME = "BallxpitHelper"  # the one scheduled task RemoteHost ever creates; deleted after each use
DEFAULT_WORK_DIR = "ballxpit-helper"  # RemoteHost scratch and game-side backups: %USERPROFILE%\\<this>
TMP_SUFFIX = ".bxp-tmp"  # a file being written: uploaded under this name, checked, then renamed over the real one

# Main menu of BALL x PIT, measured on a 2560x1440 game window (shots/launch1.png, 2 December): six pale text
# rows (Continue, Save Slots, Risen Ballbylon, Settings, Credits, Quit) centred on x = 0.5, at these heights as
# a fraction of the window. The menu shows when every row has bright pixels and the gaps between them none.
# Checked against 160 screenshots of the town, menus and dialogs: only the main menu matches.
MENU_DEFAULT = {
    "rows": [0.4833, 0.55, 0.6222, 0.6931, 0.7583, 0.8306],
    "row_half": 0.012, "gap_half": 0.006, "x": [0.41, 0.59],
    "row_min": 0.03, "gap_max": 0.005,
    "click_at": [0.5, 0.4833],
}


class HostError(Exception):
    pass


GAME_MON = (2560, 1509)   # the game monitor: the left 2560 x 1509 of the virtual desktop (the right one is his work
POINTER_OPS = ("move", "click", "click_here", "wheel", "tap")   # desktop, never input there): the steps that put the cursor


def check_steps(steps, mon=GAME_MON):
    """Refuse a step list (HostError, nothing run) with a pointer step outside the game monitor: x in 0 .. w-1, y in
    0 .. h-1 of the monitor shot. The right monitor (x >= 2560) is the player's work desktop and never gets input.
    PS_STEPS and the agent (helper/agent/BxpAgent.cs) check the same again on the game PC."""
    w, h = mon
    for i, st in enumerate(steps):
        if st and st[0] in POINTER_OPS:
            try:
                x, y = int(st[1]), int(st[2])
            except (IndexError, TypeError, ValueError):
                raise HostError(f"step {i} {list(st)}: no integer point; refused, nothing run")
            if not (0 <= x < w and 0 <= y < h):
                raise HostError(f"step {i} {list(st)}: ({x}, {y}) is outside the game monitor {w} x {h}; "
                                "refused, nothing run")


def psq(s):
    """A PowerShell single-quoted string literal."""
    return "'" + str(s).replace("'", "''") + "'"


def sha1_bytes(data):
    return hashlib.sha1(data).hexdigest()


PS_PRELUDE = "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'\n"
PS_FUNCS = r"""
function BxpOpen($p) { [IO.File]::Open($p, 'Open', 'Read', 'ReadWrite,Delete') }
function BxpSha1($p) { $fs = BxpOpen $p; try { $s = [Security.Cryptography.SHA1]::Create(); -join ($s.ComputeHash($fs) | ForEach-Object { $_.ToString('x2') }) } finally { $fs.Close() } }
function BxpEpoch($t) { [int64](($t.ToUniversalTime() - [datetime]'1970-01-01').TotalSeconds) }
function BxpRunning { [bool](Get-Process -Name Balls -ErrorAction SilentlyContinue) }
"""

# Desktop scripts (run in the user's session). C# for the pixel work: a PowerShell loop over pixels is too slow.
PS_DESKTOP_TYPES = r"""
Add-Type -AssemblyName System.Windows.Forms,System.Drawing
if (-not ('BxpDesk' -as [type])) {
Add-Type -ReferencedAssemblies System.Drawing,System.Windows.Forms -TypeDefinition @"
using System; using System.Drawing; using System.Drawing.Imaging; using System.Runtime.InteropServices;
public class BxpDesk {
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int L, T, R, B; }
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern bool GetClientRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern bool ClientToScreen(IntPtr h, ref POINT p);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint f, uint dx, uint dy, uint d, UIntPtr e);
  [StructLayout(LayoutKind.Sequential)] public struct POINT { public int X, Y; }
  [DllImport("user32.dll")] public static extern bool GetCursorPos(out POINT p);
  [DllImport("user32.dll")] public static extern void keybd_event(byte vk, byte sc, uint fl, UIntPtr e);
  [DllImport("user32.dll")] public static extern uint MapVirtualKey(uint c, uint t);
  public static Bitmap Grab(int x, int y, int w, int h) {
    var b = new Bitmap(w, h, PixelFormat.Format32bppArgb);
    using (var g = Graphics.FromImage(b)) g.CopyFromScreen(x, y, 0, 0, new Size(w, h));
    return b;
  }
  public static double Frac(Bitmap b, double fx0, double fy0, double fx1, double fy1) {
    int x0 = (int)(fx0 * b.Width), x1 = (int)(fx1 * b.Width), y0 = (int)(fy0 * b.Height), y1 = (int)(fy1 * b.Height);
    var d = b.LockBits(new Rectangle(0, 0, b.Width, b.Height), ImageLockMode.ReadOnly, PixelFormat.Format32bppArgb);
    try {
      int n = 0, t = 0; byte[] row = new byte[d.Stride];
      for (int y = Math.Max(0, y0); y < Math.Min(y1, b.Height); y += 2) {
        Marshal.Copy(new IntPtr(d.Scan0.ToInt64() + (long)y * d.Stride), row, 0, d.Stride);
        for (int x = Math.Max(0, x0); x < Math.Min(x1, b.Width); x += 2) {
          int i = x * 4; t++;
          if (row[i + 2] > 180 && row[i + 1] > 120 && row[i] > 120) n++;
        }
      }
      return t == 0 ? 0 : (double)n / t;
    } finally { b.UnlockBits(d); }
  }
  public static bool IsMenu(Bitmap b, double[] rows, double rh, double gh, double xl, double xr, double rmin, double gmax) {
    for (int i = 0; i < rows.Length; i++) if (Frac(b, xl, rows[i] - rh, xr, rows[i] + rh) < rmin) return false;
    for (int i = 0; i + 1 < rows.Length; i++) { double m = (rows[i] + rows[i + 1]) / 2; if (Frac(b, xl, m - gh, xr, m + gh) > gmax) return false; }
    return true;
  }
  public static void Click(int x, int y) {
    SetCursorPos(x, y); System.Threading.Thread.Sleep(300);
    mouse_event(2, 0, 0, 0, UIntPtr.Zero); System.Threading.Thread.Sleep(80); mouse_event(4, 0, 0, 0, UIntPtr.Zero);
  }
}
"@
}
[void][BxpDesk]::SetProcessDPIAware()
# the game's client area in desktop pixels, as the job agent reads it (BxpAgent.GameWin): a windowed game's title bar
# and borders are not the game (GetWindowRect counted them, so a windowed game's picture and clicks were off by them)
function BxpWin {
  $p = Get-Process -Name Balls -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
  if (-not $p) { return $null }
  $r = New-Object BxpDesk+RECT
  $o = New-Object BxpDesk+POINT
  if ([BxpDesk]::GetClientRect($p.MainWindowHandle, [ref]$r) -and $r.R -gt 0 -and $r.B -gt 0 -and
      [BxpDesk]::ClientToScreen($p.MainWindowHandle, [ref]$o)) {
    return @{ h = $p.MainWindowHandle; x = $o.X; y = $o.Y; w = $r.R; ht = $r.B } }
  # no client area (minimised): the window's own rectangle, at -32000 off the game monitor, as before; never $null,
  # which BxpGrab takes for the whole primary screen
  if (-not [BxpDesk]::GetWindowRect($p.MainWindowHandle, [ref]$r)) { return $null }
  if ($r.R -le $r.L -or $r.B -le $r.T) { return $null }
  @{ h = $p.MainWindowHandle; x = $r.L; y = $r.T; w = $r.R - $r.L; ht = $r.B - $r.T }
}
function BxpGrab($w) {
  if ($w) { [BxpDesk]::Grab($w.x, $w.y, $w.w, $w.ht) }
  else { $s = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds; [BxpDesk]::Grab($s.X, $s.Y, $s.Width, $s.Height) }
}
"""

PS_QUIT = r"""
$p = @(Get-Process -Name Balls -ErrorAction SilentlyContinue)
if ($p.Count -eq 0) { 'not-running'; return }
$sent = 0; foreach ($x in $p) { if ($x.CloseMainWindow()) { $sent++ } }
$t = 0; while ((Get-Process -Name Balls -ErrorAction SilentlyContinue) -and $t -lt __TIMEOUT__) { Start-Sleep 1; $t++ }
if (Get-Process -Name Balls -ErrorAction SilentlyContinue) { "still-running close-sent=$sent waited=$t" } else { "closed close-sent=$sent after=$t" }
"""

PS_LAUNCH = r"""
Start-Process explorer.exe 'steam://rungameid/__APP__'
$t = 0; while (-not (Get-Process -Name Balls -ErrorAction SilentlyContinue) -and $t -lt __TIMEOUT__) { Start-Sleep 1; $t++ }
if (Get-Process -Name Balls -ErrorAction SilentlyContinue) { "started after=$t" } else { "no-process waited=$t" }
"""

PS_MENU = r"""
$cfg = ConvertFrom-Json __CFG__
$m = $cfg.menu
function IsMenu($w) { $b = BxpGrab $w; try { [BxpDesk]::IsMenu($b, [double[]]$m.rows, $m.row_half, $m.gap_half, $m.x[0], $m.x[1], $m.row_min, $m.gap_max) } finally { $b.Dispose() } }
$res = @{ menu_after = $null; clicked = $false; gone_after = $null; window = $null; click = $null }
$t0 = Get-Date
while (((Get-Date) - $t0).TotalSeconds -lt $cfg.menu_timeout) {
  $w = BxpWin
  if ($w -and (IsMenu $w)) { $res.menu_after = [int]((Get-Date) - $t0).TotalSeconds; break }
  Start-Sleep -Milliseconds 1000
}
if ($res.menu_after -ne $null -and $cfg.click) {
  Start-Sleep -Milliseconds $cfg.settle_ms
  $w = BxpWin
  if ($w -and (IsMenu $w)) {
    [void][BxpDesk]::SetForegroundWindow($w.h); Start-Sleep -Milliseconds 300
    $cx = $w.x + [int]($m.click_at[0] * $w.w); $cy = $w.y + [int]($m.click_at[1] * $w.ht)
    [BxpDesk]::Click($cx, $cy); $res.clicked = $true; $res.click = @($cx, $cy)
    $t1 = Get-Date; $gone = 0
    while (((Get-Date) - $t1).TotalSeconds -lt $cfg.gone_timeout) {
      Start-Sleep -Milliseconds 1000
      $w = BxpWin
      if ($w -and -not (IsMenu $w)) { $gone++; if ($gone -ge 3) { $res.gone_after = [int]((Get-Date) - $t1).TotalSeconds; break } } else { $gone = 0 }
    }
    if ($res.gone_after -ne $null) { Start-Sleep -Milliseconds $cfg.after_ms }
  }
}
$w = BxpWin
if ($w) { $res.window = @($w.x, $w.y, $w.w, $w.ht) }
$b = BxpGrab $w; $b.Save($cfg.shot, [System.Drawing.Imaging.ImageFormat]::Png); $b.Dispose()
$res | ConvertTo-Json -Compress
"""

PS_SHOT = r"""
$w = BxpWin
$b = BxpGrab $w; $b.Save(__OUT__, [System.Drawing.Imaging.ImageFormat]::Png); $b.Dispose()
if ($w) { 'window' } else { 'screen' }
"""

# Harvest job: a list of steps in ONE desktop task, in game-monitor pixels (the left 2560 x 1509 of the virtual
# desktop, as scripts/act.ps1 and the harvest calibration use). Shots capture only that monitor, never the right one.
#   move X Y MS | shot NAME | click X Y MS | click_here X Y MS (only if the cursor is still at X Y, else stop)
#   key NAME MS (hold MS) | wait MS | focus (bring the game window to the front)
#   wheel X Y DELTA MS (the cursor to X Y, one wheel event: 120 = one notch up / zoom in, -120 out; then wait MS)
PS_STEPS = r"""
$cfg = ConvertFrom-Json __CFG__
$v = [System.Windows.Forms.SystemInformation]::VirtualScreen
$vk = @{LEFT=0x25;UP=0x26;RIGHT=0x27;DOWN=0x28;A=0x41;D=0x44;E=0x45;ESCAPE=0x1B;ENTER=0x0D;SPACE=0x20}
$ext = @('LEFT','UP','RIGHT','DOWN')
function KEv($k, $up) { $c = [byte]$vk[$k]; $sc = [byte][BxpDesk]::MapVirtualKey($c, 0); $fl = 0; if ($ext -contains $k) { $fl = 1 }; if ($up) { $fl = $fl -bor 2 }; [BxpDesk]::keybd_event($c, $sc, $fl, [UIntPtr]::Zero) }
New-Item -ItemType Directory -Force $cfg.dir | Out-Null
$log = New-Object System.Collections.ArrayList; $shots = New-Object System.Collections.ArrayList; $stopped = $null
foreach ($s in $cfg.steps) {  # every pointer step on the game monitor (2560 x 1509) before any runs
  if (@('move', 'click', 'click_here', 'wheel') -contains $s[0]) {
    $x = [int]$s[1]; $y = [int]$s[2]
    if ($x -lt 0 -or $y -lt 0 -or $x -ge 2560 -or $y -ge 1509) { throw "step $($s -join ' ') is outside the game monitor 2560 x 1509: refused, nothing run" } } }
foreach ($s in $cfg.steps) {
  $op = $s[0]
  if ($op -eq 'move') { [void][BxpDesk]::SetCursorPos($v.Left + [int]$s[1], $v.Top + [int]$s[2]); Start-Sleep -Milliseconds ([int]$s[3]) }
  elseif ($op -eq 'shot') { $b = [BxpDesk]::Grab($v.Left, $v.Top, 2560, 1509); $b.Save((Join-Path $cfg.dir ($s[1] + '.png')), [System.Drawing.Imaging.ImageFormat]::Png); $b.Dispose(); [void]$shots.Add($s[1]) }
  elseif ($op -eq 'click') { [BxpDesk]::Click($v.Left + [int]$s[1], $v.Top + [int]$s[2]); Start-Sleep -Milliseconds ([int]$s[3]) }
  elseif ($op -eq 'click_here') {
    $p = New-Object BxpDesk+POINT; [void][BxpDesk]::GetCursorPos([ref]$p)
    if ($p.X -ne $v.Left + [int]$s[1] -or $p.Y -ne $v.Top + [int]$s[2]) { $stopped = "cursor-moved $($p.X - $v.Left) $($p.Y - $v.Top)"; break }
    [BxpDesk]::mouse_event(2, 0, 0, 0, [UIntPtr]::Zero); Start-Sleep -Milliseconds 80; [BxpDesk]::mouse_event(4, 0, 0, 0, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds ([int]$s[3]) }
  elseif ($op -eq 'key') {
    $gw = BxpWin  # a key goes to the window in front: only the game's (a player may have just clicked in the browser)
    if (-not $gw -or [BxpDesk]::GetForegroundWindow() -ne $gw.h) { $stopped = 'game-not-in-front'; break }
    KEv $s[1] $false; Start-Sleep -Milliseconds ([int]$s[2]); KEv $s[1] $true; Start-Sleep -Milliseconds 80 }
  elseif ($op -eq 'wheel') { [void][BxpDesk]::SetCursorPos($v.Left + [int]$s[1], $v.Top + [int]$s[2]); Start-Sleep -Milliseconds 30
    [BxpDesk]::mouse_event(0x800, 0, 0, [BitConverter]::ToUInt32([BitConverter]::GetBytes([int]$s[3]), 0), [UIntPtr]::Zero); Start-Sleep -Milliseconds ([int]$s[4]) }
  elseif ($op -eq 'wait') { Start-Sleep -Milliseconds ([int]$s[1]) }
  elseif ($op -eq 'focus') { $w = BxpWin; if ($w) { [void][BxpDesk]::SetForegroundWindow($w.h); Start-Sleep -Milliseconds 300 } }
  [void]$log.Add(($s -join ' '))
}
$p = New-Object BxpDesk+POINT; [void][BxpDesk]::GetCursorPos([ref]$p)
@{ log = $log; shots = $shots; stopped = $stopped; cursor = @(($p.X - $v.Left), ($p.Y - $v.Top)) } | ConvertTo-Json -Compress -Depth 4
"""

# The game window and whether it lies inside the game monitor (the left 2560 x 1509 of the virtual desktop, as
# PS_STEPS and helper/agent.py use): {running, window [x, y, w, h] desktop pixels or null, on_game_monitor, cursor}.
PS_WINDOW = r"""
$v = [System.Windows.Forms.SystemInformation]::VirtualScreen
$w = BxpWin
$p = New-Object BxpDesk+POINT; [void][BxpDesk]::GetCursorPos([ref]$p)
$on = $false; $win = $null
if ($w) { $win = @($w.x, $w.y, $w.w, $w.ht)
  $on = ($w.x -ge $v.Left -and $w.y -ge $v.Top -and ($w.x + $w.w) -le ($v.Left + 2560) -and ($w.y + $w.ht) -le ($v.Top + 1509)) }
@{ running = (BxpRunning); origin = @($v.Left, $v.Top); window = $win; on_game_monitor = $on; cursor = @(($p.X - $v.Left), ($p.Y - $v.Top)) } | ConvertTo-Json -Compress
"""

PS_CLICK = r"""
$w = BxpWin
if (-not $w) { 'no-window'; return }
$v = [System.Windows.Forms.SystemInformation]::VirtualScreen
$cx = $w.x + __X__; $cy = $w.y + __Y__
# never input off the game monitor (the left 2560 x 1509 of the desktop) or outside the game window
if ($cx -lt $v.Left -or $cy -lt $v.Top -or $cx -ge $v.Left + 2560 -or $cy -ge $v.Top + 1509 -or $cx -ge $w.x + $w.w -or $cy -ge $w.y + $w.ht -or $cx -lt $w.x -or $cy -lt $w.y) { "refused: click $cx,$cy is off the game monitor or window"; return }
[void][BxpDesk]::SetForegroundWindow($w.h); Start-Sleep -Milliseconds 200
[BxpDesk]::Click($cx, $cy); 'clicked'
"""


def _sub(script, **kw):
    for k, v in kw.items():
        script = script.replace(f"__{k.upper()}__", str(v))
    return script


def _clixml_text(err):
    """Plain text from PowerShell's CLIXML error stream (what -EncodedCommand prints on stderr)."""
    if "#< CLIXML" not in err:
        return err.strip()
    import re
    parts = re.findall(r'<S S="Error">(.*?)</S>', err, re.S)
    return "".join(parts).replace("_x000D__x000A_", "\n").strip() or err.strip()


def encode_ps(script):
    wrapped = (PS_PRELUDE + PS_FUNCS + "try {\n" + script +
               "\n} catch { [Console]::Error.WriteLine('BXP-ERROR: ' + $_.Exception.Message); exit 1 }")
    return base64.b64encode(wrapped.encode("utf-16-le")).decode("ascii")


class Host:
    """Common interface. Subclasses supply the primitives; composite steps live here."""

    mode = "?"
    path = ntpath

    def join(self, *parts):
        return self.path.join(*parts)

    # --- files on the game PC
    def read_file(self, p):
        raise NotImplementedError

    def write_file(self, p, data):
        raise NotImplementedError

    def sha1(self, p):
        raise NotImplementedError

    def hashes(self, d):
        """{name: sha1} for the files (not folders) in d."""
        raise NotImplementedError

    def list_dir(self, d):
        """[{name, size, mtime}] for the files in d, sorted by name."""
        raise NotImplementedError

    def stamp(self, p):
        """A short text that changes whenever file p is written (its size and write time), or None when p is not
        there: what the site polls to see a new save without reading it. Hosts without a cheaper way hash it."""
        return self.sha1(p)

    def exists(self, p):
        raise NotImplementedError

    def remove(self, p):
        raise NotImplementedError

    def replace(self, src, dst):
        """Atomic rename of src over dst (File.Replace / os.replace)."""
        raise NotImplementedError

    def touch_now(self, p):
        raise NotImplementedError

    def makedirs(self, p):
        raise NotImplementedError

    def copy_files(self, src, dst):
        """Copy every file of folder src into a new folder dst on the game PC. Returns hashes(dst)."""
        raise NotImplementedError

    # --- discovery
    def find_save_dir(self):
        raise NotImplementedError

    def find_steam_userdata(self):
        raise NotImplementedError

    def find_remotecaches(self, userdata):
        """Paths of <userdata>/*/<APP_ID>/remotecache.vdf."""
        raise NotImplementedError

    def game_backup_root(self):
        """Folder on the game PC for its copy of each backup, or None when the helper's own copy is on it."""
        return None

    # --- the game
    def game_running(self):
        raise NotImplementedError

    def quit_game(self, timeout=60):
        """Close the game window normally (CloseMainWindow) and wait for the process to end. (ok, detail)."""
        raise NotImplementedError

    def launch_game(self, timeout=120):
        """steam://rungameid/APP_ID; wait for the process. (ok, detail)."""
        raise NotImplementedError

    def menu_continue(self, opts):
        """Wait for the main menu, click Continue, wait for the menu to go. dict + 'screenshot' (PNG bytes)."""
        raise NotImplementedError

    def screenshot(self):
        raise NotImplementedError

    def click(self, x, y):
        """Click at (x, y) pixels inside the game window."""
        raise NotImplementedError

    def desktop_steps(self, steps, timeout=300):
        """Run harvest-job steps (PS_STEPS) in one desktop task. Returns {log, stopped, cursor, shots: {name: png}}."""
        raise NotImplementedError

    def _in_window(self, steps, run):
        """For a player's own PC (LocalHost): run(steps) with the steps made for the game window wherever it is. PS_STEPS reads and clicks game-monitor
        pixels (2560 x 1509 from the desktop's corner), where a canonical point is itself only with the window at
        (0, 69, 2560, 1440). A player's own 2560 x 1440 or 1920 x 1080 screen (the job agent not started: a player,
        8 December) is elsewhere in that grab: the points are mapped into the window and the pictures cut to it and
        stamped, as the job agent's are (tools/game_view.py)."""
        if not any(st and st[0] in POINTER_OPS + ("shot",) for st in steps):
            return run(steps)
        try:
            s = self.window_state()
        except HostError:
            return run(steps)
        win = s.get("window")
        if not win or not s.get("on_game_monitor"):
            return run(steps)
        ox, oy = s.get("origin") or (0, 0)
        x, y, w, h = win[0] - ox, win[1] - oy, win[2], win[3]
        if (x, y, w, h) == (0, 69, 2560, 1440):
            return run(steps)
        try:
            from PIL import Image
            from .agent import AgentHost, _gv
            gv = _gv()
        except ImportError:  # no screen reading here: nothing looks at the pictures
            return run(steps)
        view = gv.make_view(w, h)
        if view.refuse():  # too small or too tall to be read: as before, nothing of it is recognised
            return run(steps)
        mapped = AgentHost._native_steps(steps, view)
        for st in mapped:
            if st[0] in POINTER_OPS:
                st[1], st[2] = st[1] + x, st[2] + y
        res = run(mapped)
        for name, png in res["shots"].items():
            out = io.BytesIO()
            Image.open(io.BytesIO(png)).crop((x, y, x + w, y + h)).save(out, "PNG", compress_level=1)
            res["shots"][name] = gv.stamp(out.getvalue(), view)
        if res.get("cursor"):
            res["cursor"] = list(view.from_native(res["cursor"][0] - x, res["cursor"][1] - y))
        return res

    def window_state(self):
        """{running, window: [x, y, w, h] desktop pixels or None, on_game_monitor, cursor} (PS_WINDOW)."""
        out = self.run_desktop_ps(PS_WINDOW, timeout=60)
        return json.loads(out.strip().splitlines()[-1])

    def _steps_result(self, out, read, remove):
        res = json.loads(out.strip().splitlines()[-1])
        shots = res.get("shots") or []
        res["shots"] = {n: read(n) for n in ([shots] if isinstance(shots, str) else shots)}
        remove()
        if res.get("stopped") == "game-not-in-front":
            raise HostError("the game is not in front (another window has the keyboard): no key pressed")
        return res

    # --- one-call state for /api/status
    def snapshot(self, save_dir, cache_paths):
        """{running, save: {exists, size, mtime, sha1}, caches: {path: text or None}}."""
        out = {"running": self.game_running(), "save": {"exists": False}, "caches": {}}
        meta = self.join(save_dir, "meta1.yankai") if save_dir else None
        if meta and self.exists(meta):
            st = {e["name"]: e for e in self.list_dir(save_dir)}.get("meta1.yankai", {})
            out["save"] = {"exists": True, "size": st.get("size"), "mtime": st.get("mtime"), "sha1": self.sha1(meta)}
        for c in cache_paths:
            out["caches"][c] = self.read_file(c).decode("utf-8", "replace") if self.exists(c) else None
        return out

    # --- composite
    def write_file_atomic(self, p, data, log=None):
        """Upload as <name>.bxp-tmp (meta1.bxp-tmp for the save), compare sha1, rename over p, compare again.
        Raises HostError; on an upload mismatch the temp file is removed and p is untouched."""
        log = log or (lambda m: None)
        name = self.path.basename(p)
        tmp = self.join(self.path.dirname(p), (name.split(".")[0] if name == "meta1.yankai" else name) + TMP_SUFFIX)
        want = sha1_bytes(data)
        self.write_file(tmp, data)
        got = self.sha1(tmp)
        log(f"uploaded {self.path.basename(tmp)} sha1 {got}")
        if got != want:
            try:
                self.remove(tmp)
            except Exception:
                pass
            raise HostError(f"upload hash mismatch for {name} (sent {want}, got {got}); temp file removed, "
                            f"{name} untouched")
        self.replace(tmp, p)
        final = self.sha1(p)
        if final != want:
            raise HostError(f"after the rename {name} is {final}, expected {want}")
        return want


# ------------------------------------------------------------------------------------------------ native files

class NativeFiles:
    """File primitives with Python's own file functions (LocalHost, FakeHost)."""

    def read_file(self, p):
        with open(p, "rb") as f:
            return f.read()

    def write_file(self, p, data):
        with open(p, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())

    def sha1(self, p):
        if not os.path.isfile(p):
            return None
        h = hashlib.sha1()
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()

    def hashes(self, d):
        return {e["name"]: self.sha1(os.path.join(d, e["name"])) for e in self.list_dir(d)}

    def list_dir(self, d):
        out = []
        for name in sorted(os.listdir(d)):
            p = os.path.join(d, name)
            if os.path.isfile(p):
                st = os.stat(p)
                out.append({"name": name, "size": st.st_size, "mtime": int(st.st_mtime)})
        return out

    def stamp(self, p):
        try:
            st = os.stat(p)
        except OSError:
            return None
        return f"{st.st_size}:{st.st_mtime_ns}"

    def exists(self, p):
        return os.path.exists(p)

    def remove(self, p):
        os.remove(p)

    def replace(self, src, dst):
        os.replace(src, dst)

    def touch_now(self, p):
        os.utime(p, None)

    def makedirs(self, p):
        os.makedirs(p, exist_ok=True)

    def copy_files(self, src, dst):
        os.makedirs(dst, exist_ok=False)
        for e in self.list_dir(src):
            shutil.copy2(os.path.join(src, e["name"]), os.path.join(dst, e["name"]))
        return self.hashes(dst)


# ------------------------------------------------------------------------------------------------ local

def is_wsl():
    try:
        return "microsoft" in open("/proc/version").read().lower()
    except OSError:
        return False


PS_GAME_DIRS = r"""
$ErrorActionPreference = 'SilentlyContinue'
# base64: a folder's accents would not survive the console's code page
function BxpOut($kind, $p) { if ($p) { "$kind|" + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes([string]$p)) } }
Get-Process Balls | ForEach-Object { if ($_.Path) { BxpOut 'game' (Split-Path -Parent $_.Path) } }
foreach ($k in 'HKLM:\SOFTWARE', 'HKLM:\SOFTWARE\WOW6432Node', 'HKCU:\SOFTWARE') {
  BxpOut 'game' (Get-ItemProperty "$k\Microsoft\Windows\CurrentVersion\Uninstall\Steam App __APP__").InstallLocation
}
foreach ($k in 'HKLM:\SOFTWARE\WOW6432Node\Valve\Steam', 'HKLM:\SOFTWARE\Valve\Steam') {
  BxpOut 'steam' (Get-ItemProperty $k).InstallPath
}
BxpOut 'steam' (Get-ItemProperty 'HKCU:\Software\Valve\Steam').SteamPath
exit 0
"""


class LocalHost(NativeFiles, Host):
    """The game on this PC: native Windows Python, or WSL reaching /mnt/c."""

    mode = "local"

    def __init__(self):
        if os.name == "nt":
            self.kind, self.path = "windows", ntpath
        elif is_wsl():
            self.kind, self.path = "wsl", posixpath
        else:
            raise HostError("local mode needs Windows (native Python or WSL); this is " + sys.platform)
        self._ps_exe = None

    # PowerShell
    def ps_exe(self):
        if self._ps_exe:
            return self._ps_exe
        for c in ("powershell.exe", "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"):
            if shutil.which(c) or os.path.exists(c):
                self._ps_exe = c
                return c
        raise HostError("powershell.exe not found")

    def run_ps(self, script, timeout=120):
        kw = {"creationflags": 0x08000000} if os.name == "nt" else {}  # CREATE_NO_WINDOW: no console flash
        try:
            r = subprocess.run([self.ps_exe(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                "-EncodedCommand", encode_ps(script)], capture_output=True, timeout=timeout,
                               stdin=subprocess.DEVNULL, **kw)
        except subprocess.TimeoutExpired:
            raise HostError(f"PowerShell timed out after {timeout} s")
        out = r.stdout.decode("utf-8", "replace").replace("\r", "")
        if r.returncode != 0:
            raise HostError(_clixml_text(r.stderr.decode("utf-8", "replace")) or f"PowerShell exit {r.returncode}")
        return out

    def run_desktop_ps(self, script, timeout=300):
        return self.run_ps(PS_DESKTOP_TYPES + script, timeout=timeout)

    def to_win(self, p):
        if self.kind == "windows":
            return p
        return subprocess.run(["wslpath", "-w", p], capture_output=True, text=True, check=True).stdout.strip()

    def from_win(self, p):
        if self.kind == "windows" or not p:
            return p
        return subprocess.run(["wslpath", "-u", p], capture_output=True, text=True, check=True).stdout.strip()

    def scratch(self):
        if self.kind == "windows":
            d = os.path.join(tempfile.gettempdir(), "ballxpit-helper")
        else:
            d = os.path.join(self.from_win(self.run_ps("$env:TEMP").strip()), "ballxpit-helper")
        os.makedirs(d, exist_ok=True)
        return d

    # discovery
    def find_save_dir(self):
        prof = os.environ.get("USERPROFILE") if self.kind == "windows" else self.from_win(
            self.run_ps("$env:USERPROFILE").strip())
        if not prof:
            return None
        d = self.join(prof, *SAVE_SUBDIR.split("\\"))
        return d if os.path.isdir(d) else None

    def find_steam_userdata(self):
        out = self.run_ps("(Get-ItemProperty HKCU:\\Software\\Valve\\Steam -ErrorAction SilentlyContinue).SteamPath")
        steam = out.strip().replace("/", "\\") or r"C:\Program Files (x86)\Steam"
        d = self.from_win(steam + "\\userdata")
        return d if os.path.isdir(d) else None

    def find_game_dirs(self):
        """(game folders, Steam folders) as Windows paths, for an install Steam's own library list does not lead to:
        the running game's folder, Windows' list of installed programs, Steam's folder in the machine's registry.
        Read-only."""
        out = self.run_ps(PS_GAME_DIRS.replace("__APP__", str(APP_ID)), timeout=30)
        games, steams = [], []
        for line in out.splitlines():
            kind, _, p = line.strip().partition("|")
            try:
                p = base64.b64decode(p, validate=True).decode("utf-8")
            except ValueError:
                continue
            p = p.strip().strip('"').replace("/", "\\").rstrip("\\")
            if p and kind in ("game", "steam"):
                lst = games if kind == "game" else steams
                if p not in lst:
                    lst.append(p)
        return games, steams

    def find_remotecaches(self, userdata):
        out = []
        if userdata and os.path.isdir(userdata):
            for acc in sorted(os.listdir(userdata)):
                p = self.join(userdata, acc, str(APP_ID), "remotecache.vdf")
                if os.path.isfile(p):
                    out.append(p)
        return out

    # game
    def game_running(self):
        return self.run_ps("BxpRunning").strip() == "True"

    def quit_game(self, timeout=60):
        out = self.run_desktop_ps(_sub(PS_QUIT, timeout=int(timeout)), timeout=timeout + 60).strip()
        return out.startswith(("closed", "not-running")), out

    def launch_game(self, timeout=120):
        out = self.run_desktop_ps(_sub(PS_LAUNCH, app=APP_ID, timeout=int(timeout)), timeout=timeout + 60).strip()
        return out.startswith("started"), out

    def menu_continue(self, opts):
        shot = os.path.join(self.scratch(), "menu.png")
        cfg = dict(opts, shot=self.to_win(shot))
        with capturegate.copy():   # it watches this PC's screen: never while the panel's proof lets it in
            out = self.run_desktop_ps(_sub(PS_MENU, cfg=psq(json.dumps(cfg))),
                                      timeout=opts["menu_timeout"] + opts["gone_timeout"] + 120)
        res = json.loads(out.strip().splitlines()[-1])
        if os.path.exists(shot):
            res["screenshot"] = self.read_file(shot)
            os.remove(shot)
        return res

    def screenshot(self):
        shot = os.path.join(self.scratch(), "shot.png")
        with capturegate.copy():   # a screen copy on this PC: never while the panel's proof lets it in
            self.run_desktop_ps(_sub(PS_SHOT, out=psq(self.to_win(shot))), timeout=60)
        data = self.read_file(shot)
        os.remove(shot)
        return data

    def click(self, x, y):
        return self.run_desktop_ps(_sub(PS_CLICK, x=int(x), y=int(y)), timeout=60).strip()

    def desktop_steps(self, steps, timeout=300):
        return self._in_window(steps, lambda s: self._monitor_steps(s, timeout))

    def _monitor_steps(self, steps, timeout):
        d = os.path.join(self.scratch(), "steps")
        check_steps(steps)
        cfg = {"steps": [[str(v) for v in st] for st in steps], "dir": self.to_win(d)}
        with capturegate.copy():   # its shots copy this PC's screen: never while the panel's proof lets it in
            out = self.run_desktop_ps(_sub(PS_STEPS, cfg=psq(json.dumps(cfg))), timeout=timeout)
        return self._steps_result(out, lambda n: self.read_file(os.path.join(d, n + ".png")),
                                  lambda: shutil.rmtree(d, ignore_errors=True))


# ------------------------------------------------------------------------------------------------ remote

class RemoteHost(Host):
    """The game on another Windows PC reached with `ssh HOST` (an OpenSSH server on the game PC, key login)."""

    mode = "remote"
    path = ntpath

    def __init__(self, ssh_host, work_dir_name=DEFAULT_WORK_DIR):
        if not ssh_host:
            raise HostError("remote mode needs ssh_host in helper/config.json (or BALLXPIT_SSH_HOST)")
        if not work_dir_name or any(c in work_dir_name for c in "\\/:'\"%$`"):
            raise HostError(f"remote_work_dir must be a plain folder name, not {work_dir_name!r}")
        self.ssh_host = ssh_host
        self.work_name = work_dir_name
        self._profile = None

    def _ssh(self, args, timeout, input_bytes=None):
        try:
            return subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", self.ssh_host] + args,
                                  capture_output=True, timeout=timeout,
                                  input=input_bytes, stdin=None if input_bytes is not None else subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise HostError(f"ssh {self.ssh_host} timed out after {timeout} s")

    def run_ps(self, script, timeout=120):
        r = self._ssh(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encode_ps(script)], timeout)
        out = r.stdout.decode("utf-8", "replace").replace("\r", "")
        if r.returncode != 0:
            err = _clixml_text(r.stderr.decode("utf-8", "replace"))
            raise HostError(err or f"ssh {self.ssh_host}: exit {r.returncode}")
        return out

    def profile(self):
        if not self._profile:
            self._profile = self.run_ps("$env:USERPROFILE").strip()
            if not self._profile:
                raise HostError("could not read %USERPROFILE% on " + self.ssh_host)
        return self._profile

    def work_dir(self):
        return self.join(self.profile(), self.work_name)

    def _rel_home(self, p):
        prof = self.profile().rstrip("\\") + "\\"
        if not p.lower().startswith(prof.lower()):
            raise HostError(f"refusing to write outside {prof}: {p}")
        return p[len(prof):].replace("\\", "/")

    def _scp_to(self, local, remote_path):
        try:
            r = subprocess.run(["scp", "-q", "-o", "BatchMode=yes", local,
                                f"{self.ssh_host}:{self._rel_home(remote_path)}"],
                               capture_output=True, timeout=300, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise HostError("scp timed out")
        if r.returncode != 0:
            raise HostError("scp failed: " + r.stderr.decode("utf-8", "replace").strip())

    # desktop: one-off interactive scheduled task, deleted after use
    def run_desktop_ps(self, script, timeout=300):
        body = PS_PRELUDE + PS_FUNCS + PS_DESKTOP_TYPES + script
        task_ps = (
            "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'\n"
            f"$o = Join-Path $env:USERPROFILE '{self.work_name}\\bxp-task.out'; $d = Join-Path $env:USERPROFILE "
            f"'{self.work_name}\\bxp-task.done'\n"
            "try { & {\n" + body + "\n} *>&1 | Out-String -Width 4096 | Set-Content -Encoding UTF8 $o }\n"
            "catch { ('BXP-ERROR: ' + $_.Exception.Message) | Set-Content -Encoding UTF8 $o }\n"
            "finally { Set-Content $d ok }\n")
        fd, tmp = tempfile.mkstemp(suffix=".ps1")
        with os.fdopen(fd, "wb") as f:
            f.write(b"\xef\xbb\xbf" + task_ps.encode("utf-8"))
        try:
            self.run_ps(f"New-Item -ItemType Directory -Force (Join-Path $env:USERPROFILE '{self.work_name}') | Out-Null")
            self._scp_to(tmp, self.join(self.work_dir(), "bxp-task.ps1"))
        finally:
            os.remove(tmp)
        runner = _sub(r"""
$w = Join-Path $env:USERPROFILE '__WORK__'; $out = Join-Path $w 'bxp-task.out'; $done = Join-Path $w 'bxp-task.done'
Remove-Item $out, $done -ErrorAction SilentlyContinue
schtasks /create /tn __TASK__ /tr "conhost.exe --headless powershell -NoProfile -ExecutionPolicy Bypass -File %USERPROFILE%\__WORK__\bxp-task.ps1" /sc once /st 23:59 /it /f | Out-Null
try {
  schtasks /run /tn __TASK__ | Out-Null
  $t = 0; while (-not (Test-Path $done) -and $t -lt __TIMEOUT__) { Start-Sleep 1; $t++ }
} finally { schtasks /delete /tn __TASK__ /f | Out-Null }
if (-not (Test-Path $done)) { 'BXP-TIMEOUT' } elseif (Test-Path $out) { [IO.File]::ReadAllText($out) }
Remove-Item (Join-Path $w 'bxp-task.ps1'), $out, $done -ErrorAction SilentlyContinue
""", task=TASK_NAME, timeout=int(timeout), work=self.work_name)
        try:
            out = self.run_ps(runner, timeout=timeout + 60)
        except HostError:
            try:  # never leave the task behind
                self.run_ps(f"schtasks /delete /tn {TASK_NAME} /f | Out-Null", timeout=60)
            except HostError:
                pass
            raise
        out = out.lstrip("\ufeff").strip()
        if out.startswith("BXP-TIMEOUT"):
            raise HostError(f"desktop task did not finish within {timeout} s")
        if out.startswith("BXP-ERROR"):
            raise HostError(out)
        return out

    # files
    def read_file(self, p):
        out = self.run_ps(f"$fs = BxpOpen {psq(p)}; try {{ $ms = New-Object IO.MemoryStream; $fs.CopyTo($ms); "
                          f"[Convert]::ToBase64String($ms.ToArray()) }} finally {{ $fs.Close() }}", timeout=300)
        return base64.b64decode("".join(out.split()))

    def write_file(self, p, data):
        fd, tmp = tempfile.mkstemp()
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        try:
            self._scp_to(tmp, p)
        finally:
            os.remove(tmp)

    def sha1(self, p):
        out = self.run_ps(f"if (Test-Path -LiteralPath {psq(p)} -PathType Leaf) {{ BxpSha1 {psq(p)} }}").strip()
        return out or None

    def hashes(self, d):
        out = self.run_ps(f"$h = [ordered]@{{}}; Get-ChildItem -LiteralPath {psq(d)} -File | Sort-Object Name | "
                          "ForEach-Object { $h[$_.Name] = BxpSha1 $_.FullName }; $h | ConvertTo-Json -Compress")
        return json.loads(out.strip() or "{}")

    def list_dir(self, d):
        out = self.run_ps(f"ConvertTo-Json -Compress -InputObject @(Get-ChildItem -LiteralPath {psq(d)} -File | "
                          "Sort-Object Name | ForEach-Object { [ordered]@{ name = $_.Name; size = $_.Length; "
                          "mtime = BxpEpoch $_.LastWriteTime } })")
        return json.loads(out.strip() or "[]")

    STAMP_RE = re.compile(r"^(\d+:\d+|none)$")

    def stamp(self, p):
        """The size and write time, no read of the file. Polled every few seconds while a page is open, so it is one
        PowerShell on the game PC (its ssh default shell, about 0.5 s) rather than run_ps's two and its prelude
        (about 1.5 s); a game PC whose ssh shell is not PowerShell answers something else and gets run_ps."""
        cmd = (f"$i = Get-Item -LiteralPath {psq(p)} -ErrorAction SilentlyContinue; "
               "if ($i) { '' + $i.Length + ':' + $i.LastWriteTimeUtc.Ticks } else { 'none' }")
        r = self._ssh([cmd], 30)
        out = r.stdout.decode("utf-8", "replace").strip()
        if r.returncode != 0 or not self.STAMP_RE.match(out):
            out = self.run_ps(cmd, timeout=30).strip()
        return None if out in ("", "none") else out

    def exists(self, p):
        return self.run_ps(f"Test-Path -LiteralPath {psq(p)}").strip() == "True"

    def remove(self, p):
        self.run_ps(f"Remove-Item -LiteralPath {psq(p)}")

    def replace(self, src, dst):
        self.run_ps(f"if (Test-Path -LiteralPath {psq(dst)}) {{ [IO.File]::Replace({psq(src)}, {psq(dst)}, [NullString]::Value) }} "
                    f"else {{ [IO.File]::Move({psq(src)}, {psq(dst)}) }}")

    def touch_now(self, p):
        self.run_ps(f"(Get-Item -LiteralPath {psq(p)}).LastWriteTime = Get-Date")

    def makedirs(self, p):
        self._rel_home(p)
        self.run_ps(f"New-Item -ItemType Directory -Force {psq(p)} | Out-Null")

    def copy_files(self, src, dst):
        self._rel_home(dst)
        self.run_ps(f"if (Test-Path -LiteralPath {psq(dst)}) {{ throw ('exists: ' + {psq(dst)}) }}; "
                    f"New-Item -ItemType Directory {psq(dst)} | Out-Null; "
                    f"Get-ChildItem -LiteralPath {psq(src)} -File | ForEach-Object {{ "
                    f"Copy-Item -LiteralPath $_.FullName -Destination {psq(dst)} }}")
        return self.hashes(dst)

    # discovery
    def find_save_dir(self):
        d = self.join(self.profile(), SAVE_SUBDIR)
        return d if self.exists(d) else None

    def find_steam_userdata(self):
        out = self.run_ps("(Get-ItemProperty HKCU:\\Software\\Valve\\Steam -ErrorAction SilentlyContinue).SteamPath")
        steam = out.strip().replace("/", "\\") or r"C:\Program Files (x86)\Steam"
        d = self.join(steam, "userdata")
        return d if self.exists(d) else None

    def find_remotecaches(self, userdata):
        if not userdata:
            return []
        out = self.run_ps(f"Get-ChildItem -Path (Join-Path {psq(userdata)} '*\\{APP_ID}\\remotecache.vdf') "
                          "-ErrorAction SilentlyContinue | ForEach-Object { $_.FullName }")
        return [ln.strip() for ln in out.splitlines() if ln.strip()]

    def game_backup_root(self):
        return self.join(self.work_dir(), "save-backups")

    # game
    def game_running(self):
        return self.run_ps("BxpRunning").strip() == "True"

    def quit_game(self, timeout=60):
        out = self.run_desktop_ps(_sub(PS_QUIT, timeout=int(timeout)), timeout=timeout + 60).strip()
        return out.startswith(("closed", "not-running")), out

    def launch_game(self, timeout=120):
        out = self.run_desktop_ps(_sub(PS_LAUNCH, app=APP_ID, timeout=int(timeout)), timeout=timeout + 60).strip()
        return out.startswith("started"), out

    def menu_continue(self, opts):
        shot = self.join(self.work_dir(), "bxp-menu.png")
        cfg = dict(opts, shot=shot)
        out = self.run_desktop_ps(_sub(PS_MENU, cfg=psq(json.dumps(cfg))),
                                  timeout=opts["menu_timeout"] + opts["gone_timeout"] + 120)
        res = json.loads(out.strip().splitlines()[-1])
        if self.exists(shot):
            res["screenshot"] = self.read_file(shot)
            self.remove(shot)
        return res

    def screenshot(self):
        shot = self.join(self.work_dir(), "bxp-shot.png")
        self.run_desktop_ps(_sub(PS_SHOT, out=psq(shot)), timeout=60)
        data = self.read_file(shot)
        self.remove(shot)
        return data

    def click(self, x, y):
        return self.run_desktop_ps(_sub(PS_CLICK, x=int(x), y=int(y)), timeout=60)

    def desktop_steps(self, steps, timeout=300):
        d = self.join(self.work_dir(), "bxp-steps")
        check_steps(steps)
        cfg = {"steps": [[str(v) for v in st] for st in steps], "dir": d}
        out = self.run_desktop_ps(_sub(PS_STEPS, cfg=psq(json.dumps(cfg))), timeout=timeout)
        return self._steps_result(out, lambda n: self.read_file(self.join(d, n + ".png")),
                                  lambda: self.run_ps(f"Remove-Item -Recurse -Force {psq(d)} -ErrorAction "
                                                      "SilentlyContinue"))

    def snapshot(self, save_dir, cache_paths):
        """Everything /api/status needs in one ssh round trip."""
        caches = "@(" + ",".join(psq(c) for c in cache_paths) + ")"
        meta = self.join(save_dir, "meta1.yankai") if save_dir else ""
        out = self.run_ps(f"""
$r = [ordered]@{{ running = (BxpRunning); save = [ordered]@{{ exists = $false }}; caches = [ordered]@{{}} }}
$m = {psq(meta)}
if ($m -and (Test-Path -LiteralPath $m -PathType Leaf)) {{ $i = Get-Item -LiteralPath $m
  $r.save = [ordered]@{{ exists = $true; size = $i.Length; mtime = (BxpEpoch $i.LastWriteTime); sha1 = (BxpSha1 $m) }} }}
foreach ($c in {caches}) {{ if (Test-Path -LiteralPath $c) {{ $r.caches[$c] = [IO.File]::ReadAllText($c) }} else {{ $r.caches[$c] = $null }} }}
$r | ConvertTo-Json -Compress -Depth 4
""")
        return json.loads(out.strip())


def wait_until(fn, timeout, every=3.0, sleep=time.sleep):
    """Call fn() until it returns a truthy value or timeout seconds pass; return the last value."""
    t0 = time.monotonic()
    while True:
        v = fn()
        if v or time.monotonic() - t0 >= timeout:
            return v
        sleep(every)
