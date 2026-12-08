// The job-lifetime agent on the game PC (helper/agent.py). Runs in the player's desktop session (a one-off
// interactive scheduled task) for one job, serves one connection on 127.0.0.1:<port> (loopback only: reached through
// the job's own ssh port forward), and exits when that connection ends, on "bye", after max_secs, after idle_secs
// without a message, or when nobody connects within 60 s. It deletes its scheduled task on the way out. C# 5: PowerShell 5.1's Add-Type compiles it (no $"", no ?., no out var).
//
// Wire format, both ways: [4-byte big-endian length][UTF-8 JSON header][4-byte big-endian length][payload bytes].
// A request header is {"id", "op", ...}; the answer is {"id", "ok", "error"?, "t_unix_ms", ...} with any bytes
// (a file, PNG frames back to back) as the payload.
//
// The screen: hello {"client": true} (helper/agent.py since v0.2.9) makes the game window's client area the only thing
// ever captured or clicked: any size, any monitor, fullscreen or windowed, physical pixels (per-monitor DPI aware).
// Coordinates are then pixels of that client area, and it must lie inside Area (the desktop, or the rectangle hello's
// "monitor" names). Without "client" it is the old game monitor (Mon, the left 2560 x 1509 of the virtual desktop by
// default), as scripts/act.ps1 and helper/host.py's PS_STEPS use. A capture rectangle outside Area is refused. Writes
// go only under %USERPROFILE%.
using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Imaging;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;

public static class BxpAgent {
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int L, T, R, B; }
  [StructLayout(LayoutKind.Sequential)] public struct POINT { public int X, Y; }
  [DllImport("user32.dll")] static extern bool SetProcessDPIAware();
  // per-monitor DPI awareness (Windows 10 1607 / 1703): without it a window on a monitor whose scaling differs from the
  // main one's is reported, captured and clicked in scaled pixels
  [DllImport("user32.dll")] static extern bool SetProcessDpiAwarenessContext(IntPtr v);
  [DllImport("user32.dll")] static extern IntPtr SetThreadDpiAwarenessContext(IntPtr v);
  [DllImport("user32.dll")] static extern bool GetClientRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] static extern bool PrintWindow(IntPtr h, IntPtr hdc, uint flags);
  [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] static extern bool SetWindowDisplayAffinity(IntPtr h, uint affinity);
  [StructLayout(LayoutKind.Sequential)] public struct SIZE { public int W, H; }
  [StructLayout(LayoutKind.Sequential)] public struct BLEND { public byte Op, Flags, Alpha, Format; }
  [DllImport("user32.dll")] static extern bool UpdateLayeredWindow(IntPtr h, IntPtr dst, ref POINT pt, ref SIZE sz, IntPtr src, ref POINT srcPt, int key, ref BLEND bl, int flags);
  [DllImport("user32.dll")] static extern IntPtr GetDC(IntPtr h);
  [DllImport("user32.dll")] static extern int ReleaseDC(IntPtr h, IntPtr dc);
  [DllImport("gdi32.dll")] static extern IntPtr CreateCompatibleDC(IntPtr dc);
  [DllImport("gdi32.dll")] static extern bool DeleteDC(IntPtr dc);
  [DllImport("gdi32.dll")] static extern IntPtr SelectObject(IntPtr dc, IntPtr o);
  [DllImport("gdi32.dll")] static extern bool DeleteObject(IntPtr o);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern IntPtr FindWindowW(string cls, string title);
  [DllImport("user32.dll")] static extern bool ClientToScreen(IntPtr h, ref POINT p);
  [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] static extern bool IsIconic(IntPtr h);
  [DllImport("user32.dll")] static extern bool ShowWindow(IntPtr h, int cmd);
  [DllImport("user32.dll")] static extern bool BringWindowToTop(IntPtr h);
  [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] static extern bool AttachThreadInput(uint a, uint b, bool on);
  [DllImport("kernel32.dll")] static extern uint GetCurrentThreadId();
  [DllImport("user32.dll")] static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")] static extern bool GetCursorPos(out POINT p);
  [DllImport("user32.dll")] static extern IntPtr WindowFromPoint(POINT p);
  [DllImport("user32.dll")] static extern IntPtr GetAncestor(IntPtr h, uint flags);
  [DllImport("user32.dll")] static extern void mouse_event(uint f, uint dx, uint dy, uint d, UIntPtr e);
  [DllImport("user32.dll")] static extern void keybd_event(byte vk, byte sc, uint fl, UIntPtr e);
  [DllImport("user32.dll")] static extern uint MapVirtualKey(uint c, uint t);
  [StructLayout(LayoutKind.Sequential)] public struct LASTINPUTINFO { public uint cbSize; public uint dwTime; }
  [DllImport("user32.dll")] static extern bool GetLastInputInfo(ref LASTINPUTINFO p);
  [DllImport("kernel32.dll")] static extern uint GetTickCount();

  public const string Version = "4";
  const string Game = "Balls";
  static readonly JavaScriptSerializer J = new JavaScriptSerializer { MaxJsonLength = int.MaxValue };
  static string Profile, LogPath, TaskName;
  static Rectangle Virt, MonRect, Area;
  static bool ClientMode, Local;
  static bool WinCap;  // hello "wincap": every picture inside the game window is its own (Grab, GrabWin), never a window on top
  // what is captured and what coordinates count from: the game window's client area, or the old game monitor
  static Rectangle Mon {
    get {
      if (!ClientMode) return MonRect;
      var w = GameWin();
      if (w == null) throw new Exception("no game window (closed, minimised or still starting)");
      if (!Area.Contains(w.Item2)) throw new Exception("the game window " + w.Item2 + " is not wholly inside " + Area + ": refused");
      return w.Item2;
    }
  }
  static Point Origin() {  // where coordinates count from, also while there is no window
    if (!ClientMode) return MonRect.Location;
    var w = GameWin(); return w == null ? Area.Location : w.Item2.Location;
  }
  static float[] Tpl; static int TplW, TplH; static float[] TplD; static int TplDW, TplDH;
  const int DS = 4;  // the coarse template search runs at 1/DS resolution
  static Process Rec; static readonly StringBuilder RecErr = new StringBuilder(); static string RecOut;
  static double RecSpawn;
  static volatile bool Quit;

  static double Now() { return (DateTime.UtcNow - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalMilliseconds; }

  // ------------------------------------------------------------------------------------------- the input guard
  // The auto-harvest (helper/autoharvest.py) runs only while nobody has touched the PC for 10 minutes, and stops at the
  // next input it would send once someone does. GetLastInputInfo is the session's last input of any kind (keyboard,
  // mouse, and what Mouse Without Borders injects); the agent's own input is told apart by time: OwnTick is when it
  // last sent input itself, and input more than GuardSlack ms after that (and after the guard was armed) is someone
  // else's. A game controller is not in GetLastInputInfo: XInput pads are sampled (buttons, triggers, sticks past the
  // dead zone) and any change since the guard was armed counts as someone. Armed by the "guard" op; while armed every
  // injection first checks (PreInput) and throws UserActive, a click is refused when the cursor is no longer where the
  // agent put it, and the agent never brings the game to the front over another window (Focus: GameNotFront).
  public class UserActive : Exception { public UserActive(string m) : base(m) { } }
  public class GameNotFront : Exception { public GameNotFront(string m) : base(m) { } }
  static volatile bool GuardOn; static uint GuardSince, OwnTick; static uint TouchedTick; static bool Touched;
  static string PadBase = "", PadBaseSlots = "";
  static bool[] PadSlots = new bool[4];  // the slots connected when the guard was armed: read before every input
  static IntPtr GameHwnd = IntPtr.Zero;  // the game window last seen in front (PreInput's fast path)
  const uint GuardSlack = 40;   // ms: tick granularity and the input queue's latency for the agent's own input
  static uint LastInput() {  // a failed read counts as input now (idle 0): never "away" by mistake
    var li = new LASTINPUTINFO(); li.cbSize = (uint)Marshal.SizeOf(li);
    return GetLastInputInfo(ref li) ? li.dwTime : GetTickCount();
  }
  static long Age(uint t, uint now) { long d = unchecked((int)(now - t)); return d < 0 ? 0 : d; }  // ms since t
  static long IdleMs() { uint li = LastInput(); uint now = GetTickCount(); return Age(li, now); }  // li first

  [StructLayout(LayoutKind.Sequential)] public struct XGAMEPAD { public ushort Buttons; public byte LT, RT; public short LX, LY, RX, RY; }
  [StructLayout(LayoutKind.Sequential)] public struct XSTATE { public uint Packet; public XGAMEPAD Pad; }
  [DllImport("xinput1_4.dll", EntryPoint = "XInputGetState")] static extern uint XInputGetState(int i, out XSTATE s);
  static bool NoXInput;
  static int Dir(short v) { return v > 12000 ? 1 : v < -12000 ? 2 : 0; }  // wide: a drifting stick stays 0
  static string PadSig() { return PadSig(null); }
  static string PadSig(bool[] only) {  // pads 0-3: "-" not connected, else buttons, triggers, stick directions past the
    if (NoXInput) return "";               // dead zone; only: the slots to read (an empty slot's read is slow)
    var sb = new StringBuilder();
    try {
      for (int i = 0; i < 4; i++) {
        XSTATE x;
        if (only != null && !only[i]) { sb.Append("-;"); continue; }
        if (XInputGetState(i, out x) != 0) { sb.Append("-;"); continue; }
        var g = x.Pad;
        sb.Append(g.Buttons).Append(',').Append(g.LT > 30 ? 1 : 0).Append(g.RT > 30 ? 1 : 0)
          .Append(Dir(g.LX)).Append(Dir(g.LY)).Append(Dir(g.RX)).Append(Dir(g.RY)).Append(';');
      }
    } catch (Exception) { NoXInput = true; return ""; }
    return sb.ToString();
  }
  static int PadsConnected(string sig) { int n = 0; foreach (var p in sig.Split(';')) if (p != "" && p != "-") n++; return n; }

  static bool SomeoneElse() {  // input since the guard was armed that is not the agent's own
    if (Touched) return true;
    uint li = LastInput(); uint now = GetTickCount();
    long ageLi = Age(li, now), ageGuard = Age(GuardSince, now), ageOwn = Age(OwnTick, now);
    if (ageLi < ageGuard && ageOwn - ageLi > GuardSlack) { Touched = true; TouchedTick = li; }
    else if (PadSig(PadSlots) != PadBaseSlots) { Touched = true; TouchedTick = now; }
    return Touched;
  }
  static void PreInput() {
    if (GuardOn && SomeoneElse())
      throw new UserActive("someone used the PC " + Age(TouchedTick, GetTickCount()) + " ms ago: stopped before sending input");
    if (GuardOn) {  // a window that took the focus without input (a notification, a Steam popup), or no game window at
      IntPtr fg = GetForegroundWindow();  // all (closed, crashed, loading), never gets our input
      if (fg == IntPtr.Zero || fg != GameHwnd) {  // fast path: one call while the game stays in front
        var w = GameWin();
        if (w == null) throw new GameNotFront("no game window: stopped before sending input");
        GameHwnd = w.Item1;
        if (fg != GameHwnd) throw new GameNotFront("the game is no longer the foreground window: stopped before sending input");
      }
    }
  }
  static void PostInput() { OwnTick = GetTickCount(); }
  // before a key or button UP: never refused (nothing may stay held down), but input by someone else during the hold
  // is noted first, so the agent's own up event cannot hide it and the next PreInput stops the job
  static void PreUp() { if (GuardOn) SomeoneElse(); }
  static bool FgIsGame(Tuple<IntPtr, Rectangle> w) { return w != null && GetForegroundWindow() == w.Item1; }
  static void Focus(Tuple<IntPtr, Rectangle> w) {  // SetForegroundWindow, refused while armed when another window is in front
    if (GuardOn && !FgIsGame(w)) throw new GameNotFront("the game is not the foreground window: not brought to the front");
    PreInput(); SetForegroundWindow(w.Item1); PostInput();
  }

  // a player's own PC: the window's rectangle is the game's only while the game is in front; another window over it is
  // never captured, clicked or typed into
  static void NeedFront() {
    if (Local && ClientMode && !FgIsGame(GameWin())) throw new GameNotFront("the game window is not in front: click on it, then try again");
  }
  // for a job the player started (the auto-harvest never does): the game restored and brought to the front. Windows lets a
  // background program do that only with its input attached to the window in front; when it still will not, the player
  // has waitMs to click on the game. Never repeated by Steps on one connection: a player who leaves the game stops the job
  static bool Raised;
  static void RaiseOnce() { if (!Raised) { Raised = true; EnsureFront(15000); } }  // the connection's first steps or shot
  static void EnsureFront(int waitMs) {
    if (!Local || !ClientMode || GuardOn) return;
    var w = GameWin(); if (FgIsGame(w)) return;
    IntPtr h = w != null ? w.Item1 : IntPtr.Zero;
    if (h == IntPtr.Zero) foreach (var p in Process.GetProcessesByName(Game)) if (p.MainWindowHandle != IntPtr.Zero) { h = p.MainWindowHandle; break; }
    if (h == IntPtr.Zero) return;
    Log("bringing the game to the front");
    if (IsIconic(h)) ShowWindow(h, 9);  // SW_RESTORE
    uint pid, me = GetCurrentThreadId(), fg = GetWindowThreadProcessId(GetForegroundWindow(), out pid);
    bool tied = fg != 0 && fg != me && AttachThreadInput(me, fg, true);
    try { BringWindowToTop(h); SetForegroundWindow(h); } finally { if (tied) AttachThreadInput(me, fg, false); }
    var sw = Stopwatch.StartNew();
    do { Thread.Sleep(150); if (FgIsGame(GameWin())) { Thread.Sleep(300); return; } } while (sw.ElapsedMilliseconds < waitMs);
  }
  // right before a press or wheel: the window still where it was (r0, when given) with the point in it, and (a player's
  // PC) the game the window under the point
  static void PressOk(int x, int y, Rectangle? r0) {
    if (!ClientMode) return;
    var w = GameWin();
    if (w == null || !w.Item2.Contains(x, y) || (r0.HasValue && w.Item2 != r0.Value)) throw new Exception("the game window moved or closed before the click: not clicked");
    if (!Local) return;
    var h = WindowFromPoint(new POINT { X = x, Y = y });
    if (h == IntPtr.Zero || GetAncestor(h, 2) != w.Item1) throw new GameNotFront("another window is over the game: not clicked");
  }

  static void Log(string s) {
    try { File.AppendAllText(LogPath, DateTime.Now.ToString("HH:mm:ss.fff") + " " + s + "\r\n"); } catch { }
  }

  // ------------------------------------------------------------------------------------------- entry point
  static long LastMs; static volatile bool Busy;  // idle watchdog: the client pings while it has nothing to ask

  public static int Run(int port, string token, string logPath, string taskName, int maxSecs, int idleSecs, string readyPath) {
    LogPath = logPath; TaskName = taskName;
    Profile = Path.GetFullPath(Environment.GetEnvironmentVariable("USERPROFILE")).TrimEnd('\\');
    Local = string.IsNullOrEmpty(taskName);  // the helper on this PC started it (agent.py connect_local): a player's PC
    if (Local) {  // per monitor (v2): a window on a monitor of another scaling is reported in its own pixels
      bool pm = false;
      try { pm = SetProcessDpiAwarenessContext(new IntPtr(-4)); } catch (EntryPointNotFoundException) { }
      if (!pm) SetProcessDPIAware();
      try { if (SetThreadDpiAwarenessContext(new IntPtr(-4)) == IntPtr.Zero) SetThreadDpiAwarenessContext(new IntPtr(-3)); }
      catch (EntryPointNotFoundException) { }  // this thread serves every op (the process may be fixed already)
    } else SetProcessDPIAware();  // a remote agent as ever: its game monitor (hello "monitor") counts from Virt in these pixels
    Virt = SystemInformation.VirtualScreen;
    MonRect = new Rectangle(Virt.Left, Virt.Top, Math.Min(2560, Virt.Width), Math.Min(1509, Virt.Height));
    Area = MonRect;
    Log("start pid " + Process.GetCurrentProcess().Id + " session " + Process.GetCurrentProcess().SessionId +
        " port " + port + " virtual " + Virt);
    var watchdog = new Thread(delegate() {
      Thread.Sleep(Math.Max(60, maxSecs) * 1000);
      Log("max lifetime reached: exiting"); Cleanup(); Environment.Exit(3);
    });
    watchdog.IsBackground = true; watchdog.Start();
    // a client that went away without closing (ssh dropped, the relay stuck): no message for idle_secs ends the agent
    var clock = Stopwatch.StartNew(); LastMs = 0;
    var idle = new Thread(delegate() {
      while (true) {
        Thread.Sleep(2000);
        if (!Busy && clock.ElapsedMilliseconds - Interlocked.Read(ref LastMs) > Math.Max(30, idleSecs) * 1000L) {
          Log("no message for " + idleSecs + " s: exiting"); Cleanup(); Environment.Exit(4);
        }
      }
    });
    idle.IsBackground = true; idle.Start();
    int rc = 0;
    try {
      var listener = new TcpListener(IPAddress.Loopback, port);
      try { listener.Start(1); }
      catch (SocketException e) {
        // a port in a range Windows reserves (10013, access denied) or one already taken (10048): the relay reads this
        // marker from the ready file and tells the client, which retries on another port; any other failure is fatal
        if (e.ErrorCode != 10013 && e.ErrorCode != 10048) throw;
        Log("bind refused on port " + port + ": " + e.ErrorCode + " " + e.Message);
        File.WriteAllText(readyPath, "bind-refused " + e.ErrorCode + " " + e.Message);
        return 5;
      }
      File.WriteAllText(readyPath, Process.GetCurrentProcess().Id + " " + port);  // the relay waits for this
      var ar = listener.BeginAcceptTcpClient(null, null);
      if (!ar.AsyncWaitHandle.WaitOne(60000)) { Log("nobody connected within 60 s"); listener.Stop(); return 2; }
      var client = listener.EndAcceptTcpClient(ar);
      listener.Stop();  // one connection per agent
      client.NoDelay = true;
      using (client)
      using (var pipe = client.GetStream()) {
        Log("connected from " + client.Client.RemoteEndPoint);
        bool authed = false;
        while (!Quit) {
          byte[] payload;
          var req = ReadMsg(pipe, out payload);
          if (req == null) { Log("connection closed"); break; }
          Busy = true; Interlocked.Exchange(ref LastMs, clock.ElapsedMilliseconds);
          if (Str(req, "op", "") != "now") Log("op " + Str(req, "op", "?") + " " + payload.Length + " B");
          var resp = new Dictionary<string, object>();
          byte[] outPayload = null;
          resp["id"] = req.ContainsKey("id") ? req["id"] : null;
          string op = Str(req, "op", "");
          try {
            if (!authed && (op != "hello" || Str(req, "token", "") != token)) throw new Exception("not authorised");
            WinCapFailed = null; WinCapOk = 0;
            outPayload = Dispatch(op, req, payload, resp);
            if (WinCapFailed != null) resp["wincap_failed"] = WinCapFailed;
            if (WinCapOk > 0) resp["wincap_n"] = WinCapOk;
            authed = true;  // only after a hello that worked: a failed one ends the connection
            resp["ok"] = true;
          } catch (Exception e) {
            resp["ok"] = false; resp["error"] = e.GetType().Name + ": " + e.Message;
            Log("op " + op + " failed: " + e);
            if (!authed) { WriteMsg(pipe, resp, null); break; }
          }
          resp["t_unix_ms"] = Now();
          WriteMsg(pipe, resp, outPayload);
          Interlocked.Exchange(ref LastMs, clock.ElapsedMilliseconds); Busy = false;
        }
      }
    } catch (Exception e) { Log("fatal: " + e); rc = 1; }
    finally { Cleanup(); }
    return rc;
  }

  static void Cleanup() {
    AwCleanup();   // the input device back to the mouse, when an aim write was interrupted (below)
    CapCleanup();  // first: the game's frame time back to its own (fixed frame time, below)
    try { if (Rec != null && !Rec.HasExited) { StopRec(3000); } } catch { }
    try { MemStopAndClose(); } catch { }
    if (!string.IsNullOrEmpty(TaskName)) try {  // no task when the helper started the agent itself (local mode)
      var p = new ProcessStartInfo("schtasks.exe", "/delete /tn " + TaskName + " /f");
      p.CreateNoWindow = true; p.UseShellExecute = false; p.RedirectStandardOutput = true; p.RedirectStandardError = true;
      var x = Process.Start(p); x.WaitForExit(10000);
    } catch { }
    Log("exit");
  }

  // ------------------------------------------------------------------------------------------- framing
  static byte[] ReadExact(Stream s, int n) {
    var b = new byte[n]; int got = 0;
    while (got < n) { int r = s.Read(b, got, n - got); if (r <= 0) return null; got += r; }
    return b;
  }
  static int ReadLen(Stream s) {
    var b = ReadExact(s, 4); if (b == null) return -1;
    return (b[0] << 24) | (b[1] << 16) | (b[2] << 8) | b[3];
  }
  static Dictionary<string, object> ReadMsg(Stream s, out byte[] payload) {
    payload = null;
    int hl = ReadLen(s); if (hl < 0) return null;
    var h = ReadExact(s, hl); if (h == null) return null;
    int pl = ReadLen(s); if (pl < 0) return null;
    payload = pl == 0 ? new byte[0] : ReadExact(s, pl); if (payload == null) return null;
    return J.Deserialize<Dictionary<string, object>>(Encoding.UTF8.GetString(h));
  }
  static void WriteLen(Stream s, int n) { s.Write(new byte[] { (byte)(n >> 24), (byte)(n >> 16), (byte)(n >> 8), (byte)n }, 0, 4); }
  static void WriteMsg(Stream s, Dictionary<string, object> h, byte[] payload) {
    var hb = Encoding.UTF8.GetBytes(J.Serialize(h));
    payload = payload ?? new byte[0];
    var ms = new MemoryStream(8 + hb.Length);
    WriteLen(ms, hb.Length); ms.Write(hb, 0, hb.Length); WriteLen(ms, payload.Length);
    var head = ms.ToArray();
    s.Write(head, 0, head.Length);
    if (payload.Length > 0) s.Write(payload, 0, payload.Length);
    s.Flush();
  }

  // ------------------------------------------------------------------------------------------- arguments
  static string Str(Dictionary<string, object> d, string k, string def) { object v; return d.TryGetValue(k, out v) && v != null ? Convert.ToString(v) : def; }
  static int Int(Dictionary<string, object> d, string k, int def) { object v; return d.TryGetValue(k, out v) && v != null ? Convert.ToInt32(v) : def; }
  static double Dbl(Dictionary<string, object> d, string k, double def) { object v; return d.TryGetValue(k, out v) && v != null ? Convert.ToDouble(v) : def; }
  static bool Bool(Dictionary<string, object> d, string k, bool def) { object v; return d.TryGetValue(k, out v) && v != null ? Convert.ToBoolean(v) : def; }
  static double[] Dbls(object o) { var a = (ArrayList)o; var r = new double[a.Count]; for (int i = 0; i < a.Count; i++) r[i] = Convert.ToDouble(a[i]); return r; }
  static int[] Ints(object o) { var a = (ArrayList)o; var r = new int[a.Count]; for (int i = 0; i < a.Count; i++) r[i] = Convert.ToInt32(a[i]); return r; }

  static string Writable(string p) {
    var f = Path.GetFullPath(p);
    if (!f.StartsWith(Profile + "\\", StringComparison.OrdinalIgnoreCase)) throw new Exception("refusing to write outside " + Profile + ": " + p);
    return f;
  }

  // ------------------------------------------------------------------------------------------- dispatch
  static byte[] Dispatch(string op, Dictionary<string, object> q, byte[] payload, Dictionary<string, object> r) {
    switch (op) {
      case "hello": {
        if (q.ContainsKey("monitor") && q["monitor"] != null) {
          var m = Ints(q["monitor"]);
          var want = new Rectangle(Virt.Left + m[0], Virt.Top + m[1], m[2], m[3]);
          if (!Virt.Contains(want)) throw new Exception("monitor " + want + " is outside the desktop " + Virt);
          MonRect = want;
        }
        ClientMode = Bool(q, "client", false);
        Area = ClientMode && (!q.ContainsKey("monitor") || q["monitor"] == null) ? Virt : MonRect;
        r["client"] = ClientMode;
        WinCap = Bool(q, "wincap", false); r["wincap"] = WinCap && ClientMode;
        r["version"] = Version; r["pid"] = Process.GetCurrentProcess().Id;
        r["session"] = Process.GetCurrentProcess().SessionId; r["profile"] = Profile; r["sep"] = "\\";
        r["virtual"] = new int[] { Virt.Left, Virt.Top, Virt.Width, Virt.Height };
        r["monitor"] = new int[] { Area.Left - Virt.Left, Area.Top - Virt.Top, Area.Width, Area.Height };
        r["steam"] = SteamPath();
        return null;
      }
      case "bye": Quit = true; return null;
      case "now": return null;
      case "running": r["running"] = Running(); return null;
      case "idle": {  // the session's last input and the foreground window: no capture, no window titles
        r["idle_ms"] = (double)IdleMs(); r["guard"] = GuardOn;
        string allPads = PadSig();  // every slot (the guard's own check reads only those connected at arming)
        if (GuardOn && !Touched) {   // a controller connected or woken since arming counts as input
          var ap = allPads.Split(';');
          for (int i = 0; i < 4 && i < ap.Length; i++)
            if (!PadSlots[i] && ap[i] != "" && ap[i] != "-") { Touched = true; TouchedTick = GetTickCount(); }
        }
        r["touched"] = GuardOn && SomeoneElse();
        r["touched_ms_ago"] = Touched ? (double)Age(TouchedTick, GetTickCount()) : (object)null;
        r["pads"] = allPads; r["pads_connected"] = PadsConnected(allPads);
        var w = GameWin(); r["running"] = Running(); r["fg_is_game"] = FgIsGame(w);
        IntPtr fg = GetForegroundWindow(); RECT fr;
        if (fg != IntPtr.Zero && GetWindowRect(fg, out fr)) {
          var c = new Point((fr.L + fr.R) / 2, (fr.T + fr.B) / 2);
          r["fg_on_game_monitor"] = Area.Contains(c);  // where the foreground window is, never what it shows
        }
        if (w != null) r["game_on_game_monitor"] = Area.Contains(w.Item2);
        return null;
      }
      case "pads_watch": {  // watch the controllers for ms (50 ms samples): changed when two samples in a row differ
        int ms = Math.Max(200, Math.Min(10000, Int(q, "ms", 2000)));  // from the first (a held stick or a
        string pbase = PadSig(); int run = 0, n = 0; bool changed = false;  // drift never reads as a change)
        var sw = Stopwatch.StartNew();
        while (sw.ElapsedMilliseconds < ms && !changed) {
          Thread.Sleep(50); n++;
          run = PadSig() != pbase ? run + 1 : 0;
          if (run >= 2) changed = true;
        }
        r["changed"] = changed; r["samples"] = n; r["pads_connected"] = PadsConnected(pbase);
        return null;
      }
      case "guard": {  // arm (on: true) or disarm the input guard; arming starts from now
        r["idle_ms"] = (double)IdleMs(); PadBase = PadSig(); GameHwnd = IntPtr.Zero;
        var parts = PadBase.Split(';');
        for (int i = 0; i < 4; i++) PadSlots[i] = parts.Length > i && parts[i] != "" && parts[i] != "-";
        PadBaseSlots = PadSig(PadSlots);
        GuardOn = Bool(q, "on", true); GuardSince = GetTickCount(); OwnTick = GuardSince; Touched = false;
        r["guard"] = GuardOn; r["pads_connected"] = PadsConnected(PadBase);
        return null;
      }
      case "window": {
        var w = GameWin(); r["running"] = Running();
        if (w != null) {
          var rc = w.Item2;
          r["window"] = new int[] { rc.Left, rc.Top, rc.Width, rc.Height };  // desktop coordinates, as host.py reports them
          r["on_game_monitor"] = Area.Contains(rc);
        }
        var og = Origin();
        POINT p; GetCursorPos(out p); r["cursor"] = new int[] { p.X - og.X, p.Y - og.Y };
        return null;
      }
      // files
      case "read": {
        string p = Str(q, "path", "");
        using (var fs = new FileStream(p, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete)) {
          long off = (long)Dbl(q, "offset", 0); long len = (long)Dbl(q, "length", -1);
          r["size"] = fs.Length;
          if (off > fs.Length) off = fs.Length;
          if (len < 0 || off + len > fs.Length) len = fs.Length - off;
          fs.Seek(off, SeekOrigin.Begin);
          var b = new byte[len]; int got = 0;
          while (got < len) { int n = fs.Read(b, got, (int)(len - got)); if (n <= 0) break; got += n; }
          return b;
        }
      }
      case "write": {
        string p = Writable(Str(q, "path", ""));
        using (var fs = new FileStream(p, FileMode.Create, FileAccess.Write, FileShare.None)) { fs.Write(payload, 0, payload.Length); fs.Flush(true); }
        r["sha1"] = Sha1(p); return null;
      }
      case "sha1": { string p = Str(q, "path", ""); r["sha1"] = File.Exists(p) ? Sha1(p) : null; return null; }
      case "hashes": r["hashes"] = Hashes(Str(q, "dir", "")); return null;
      case "list": {
        var l = new List<object>();
        var files = new DirectoryInfo(Str(q, "dir", "")).GetFiles(); Array.Sort(files, (a, b) => string.CompareOrdinal(a.Name, b.Name));
        foreach (var f in files) {
          var e = new Dictionary<string, object>(); e["name"] = f.Name; e["size"] = f.Length;
          e["mtime"] = (long)(f.LastWriteTimeUtc - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalSeconds; l.Add(e);
        }
        r["files"] = l; return null;
      }
      case "exists": { string p = Str(q, "path", ""); r["exists"] = File.Exists(p) || Directory.Exists(p); return null; }
      case "remove": File.Delete(Writable(Str(q, "path", ""))); return null;
      case "replace": {
        string s = Writable(Str(q, "src", "")), d = Writable(Str(q, "dst", ""));
        if (File.Exists(d)) File.Replace(s, d, null); else File.Move(s, d);
        return null;
      }
      case "touch": File.SetLastWriteTime(Writable(Str(q, "path", "")), DateTime.Now); return null;
      case "makedirs": Directory.CreateDirectory(Writable(Str(q, "path", ""))); return null;
      case "copy_files": {
        string s = Str(q, "src", ""), d = Writable(Str(q, "dst", ""));
        if (Directory.Exists(d) || File.Exists(d)) throw new Exception("exists: " + d);
        Directory.CreateDirectory(d);
        foreach (var f in new DirectoryInfo(s).GetFiles()) {
          using (var src = new FileStream(f.FullName, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
          using (var dst = new FileStream(Path.Combine(d, f.Name), FileMode.CreateNew, FileAccess.Write)) src.CopyTo(dst);
          File.SetLastWriteTimeUtc(Path.Combine(d, f.Name), f.LastWriteTimeUtc);
        }
        r["hashes"] = Hashes(d); return null;
      }
      case "find_caches": {
        var l = new List<string>(); string ud = Str(q, "userdata", ""), app = Str(q, "app", "");
        if (Directory.Exists(ud)) foreach (var acc in Directory.GetDirectories(ud)) {
          var c = Path.Combine(acc, app, "remotecache.vdf"); if (File.Exists(c)) l.Add(c);
        }
        l.Sort(StringComparer.Ordinal); r["paths"] = l; return null;
      }
      case "snapshot": {
        r["running"] = Running();
        var save = new Dictionary<string, object>(); save["exists"] = false;
        string m = Str(q, "meta", "");
        if (m != "" && File.Exists(m)) {
          var fi = new FileInfo(m); save["exists"] = true; save["size"] = fi.Length;
          save["mtime"] = (long)(fi.LastWriteTimeUtc - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalSeconds;
          save["sha1"] = Sha1(m);
        }
        r["save"] = save;
        var caches = new Dictionary<string, object>();
        if (q.ContainsKey("caches") && q["caches"] != null) foreach (var c in (ArrayList)q["caches"]) {
          string cp = Convert.ToString(c); caches[cp] = File.Exists(cp) ? ReadText(cp) : null;
        }
        r["caches"] = caches; return null;
      }
      case "wait_change": {  // until the file's sha1 differs from "sha1" (polled locally), or the timeout
        string p = Str(q, "path", ""), was = Str(q, "sha1", ""); int every = Int(q, "every_ms", 200);
        var sw = Stopwatch.StartNew(); string now = File.Exists(p) ? Sha1(p) : null; DateTime lw = File.Exists(p) ? File.GetLastWriteTimeUtc(p) : DateTime.MinValue;
        while (now == was && sw.ElapsedMilliseconds < Int(q, "timeout_ms", 30000)) {
          Thread.Sleep(every);
          var l2 = File.Exists(p) ? File.GetLastWriteTimeUtc(p) : DateTime.MinValue;
          if (l2 != lw) { lw = l2; Thread.Sleep(100); now = File.Exists(p) ? Sha1(p) : null; }
        }
        r["changed"] = now != was; r["sha1"] = now; r["waited_ms"] = sw.ElapsedMilliseconds; return null;
      }
      case "wait_text": {  // until the file holds "text", or the timeout; the payload is the file's text
        string p = Str(q, "path", ""), t = Str(q, "text", ""); int every = Int(q, "every_ms", 250), want = Int(q, "min_count", 1);
        var sw = Stopwatch.StartNew(); string s = File.Exists(p) ? ReadText(p) : "";
        while (Count(s, t) < want && sw.ElapsedMilliseconds < Int(q, "timeout_ms", 20000)) {
          Thread.Sleep(every); s = File.Exists(p) ? ReadText(p) : "";
        }
        r["found"] = Count(s, t) >= want; r["waited_ms"] = sw.ElapsedMilliseconds;
        return Encoding.UTF8.GetBytes(s);
      }
      // the game
      case "quit": {
        var ps = Process.GetProcessesByName(Game);
        if (ps.Length == 0) { r["out"] = "not-running"; return null; }
        int sent = 0; foreach (var p in ps) { try { if (p.CloseMainWindow()) sent++; } catch { } }
        var sw = Stopwatch.StartNew(); int to = Int(q, "timeout_ms", 60000);
        while (Running() && sw.ElapsedMilliseconds < to) Thread.Sleep(100);
        r["out"] = (Running() ? "still-running close-sent=" + sent + " waited=" : "closed close-sent=" + sent + " after=") +
                   (sw.ElapsedMilliseconds / 1000.0).ToString("0.0");
        return null;
      }
      case "launch": {
        var psi = new ProcessStartInfo("explorer.exe", "steam://rungameid/" + Str(q, "app", "")); psi.UseShellExecute = false;
        Process.Start(psi);
        var sw = Stopwatch.StartNew(); int to = Int(q, "timeout_ms", 120000);
        while (!Running() && sw.ElapsedMilliseconds < to) Thread.Sleep(100);
        r["out"] = (Running() ? "started after=" : "no-process waited=") + (sw.ElapsedMilliseconds / 1000.0).ToString("0.0");
        return null;
      }
      case "menu_continue": return MenuContinue(q, r);
      case "shot": { RaiseOnce(); var ms = Mon; if (ClientMode) r["client"] = new int[] { ms.Left, ms.Top, ms.Width, ms.Height }; var b = Grab(ms); try { return Png(b); } finally { b.Dispose(); } }
      case "wincap_check": return WinCapCheck(q, r);
      case "wincap_probe": return WinCapProbe(q, r);
      case "panel_check": return PanelCheck(q, r);
      case "wincap": WinCap = Bool(q, "on", false); r["wincap"] = WinCap && ClientMode; return null;  // the helper's choice

      case "live": return Live(q, r);
      case "steps": return Steps(q, r);
      case "click": {  // a click inside the game window (host.click): window pixels
        var w = GameWin(); if (w == null) { r["out"] = "no-window"; return null; }
        int cx = w.Item2.Left + Int(q, "x", 0), cy = w.Item2.Top + Int(q, "y", 0);
        if (!Area.Contains(cx, cy) || !w.Item2.Contains(cx, cy))  // never input off the game monitor or the window
          throw new Exception("click " + cx + "," + cy + " is outside the game window " + w.Item2 + " or monitor " + Area + ": refused");
        Focus(w); Thread.Sleep(200);
        Click(cx, cy, null); r["out"] = "clicked"; return null;
      }
      case "set_template": {  // a grey template (float32, row-major) for wait_cool
        TplW = Int(q, "w", 0); TplH = Int(q, "h", 0);
        if (payload.Length != TplW * TplH * 4) throw new Exception("template size");
        Tpl = new float[TplW * TplH]; Buffer.BlockCopy(payload, 0, Tpl, 0, payload.Length);
        TplD = Down(Tpl, TplW, TplH, out TplDW, out TplDH);
        return null;
      }
      case "wait_cool": return WaitCool(q, r);
      case "screens_set": {  // named grey templates (float32, row-major, concatenated) with their search boxes, for screens_wait
        NT.Clear();
        foreach (var o in (ArrayList)q["templates"]) {
          var d = (Dictionary<string, object>)o; var t = new NTpl();
          t.W = Int(d, "w", 0); t.H = Int(d, "h", 0); int off = Int(d, "off", 0);
          if (t.W <= 0 || t.H <= 0 || (off + t.W * t.H) * 4 > payload.Length) throw new Exception("template size");
          t.T = new float[t.W * t.H]; Buffer.BlockCopy(payload, off * 4, t.T, 0, t.W * t.H * 4);
          t.TD = Down(t.T, t.W, t.H, out t.DW, out t.DH); t.Search = Ints(d["search"]);
          var sb = t.Search;
          if (ClientMode) throw new Exception("screens_set reads the old game monitor: hello without client first");
          if (sb.Length != 4 || sb[0] < 0 || sb[1] < 0 || sb[2] > Mon.Width || sb[3] > Mon.Height)
            throw new Exception("search box " + string.Join(",", sb) + " is not inside the game monitor " + Mon.Width + "x" + Mon.Height + ": refused");
          if (sb[2] - sb[0] < t.W || sb[3] - sb[1] < t.H) throw new Exception("search box smaller than its template");
          t.Min = Dbl(d, "min", 0.8); t.Bright = Dbl(d, "bright", 0); NT[Str(d, "name", "")] = t;
        }
        r["count"] = NT.Count; return null;
      }
      case "screens_wait": return ScreensWait(q, r);
      case "match": {  // the template's best match in a region of one capture, or of a PNG sent with it (tests)
        var reg = Ints(q["region"]); var b = payload.Length > 0 ? new Bitmap(new MemoryStream(payload)) : Grab(Mon);
        try { var g = Gray(b, reg[0], reg[1], reg[2] - reg[0], reg[3] - reg[1]); var m = Match(g, reg[2] - reg[0], reg[3] - reg[1]);
          r["score"] = m[0]; r["at"] = new int[] { reg[0] + (int)m[1], reg[1] + (int)m[2] }; } finally { b.Dispose(); }
        return null;
      }
      case "mem_probe": return MemProbe(q, r);
      case "mem_aim": return MemAim(q, r);
      case "mem_trace_start": return MemTraceStart(q, r);
      case "mem_trace_stop": return MemTraceStop(q, r);
      case "counter_follow": return CounterFollow(q, r);
      case "rng_read": return RngRead(q, r);
      case "capture_dt": return CaptureDt(q, r);
      case "aim_write": return AimWrite(q, r);
      case "mem_expect": return MemExpect(q, r);
      case "rec_start": return RecStart(q, r);
      case "rec_stop": {
        if (Rec == null) throw new Exception("not recording");
        StopRec(Int(q, "wait_ms", 15000)); RecResult(r); return null;
      }
      default: throw new Exception("unknown op " + op);
    }
  }

  // ------------------------------------------------------------------------------------------- helpers
  static string ReadText(string p) {
    using (var fs = new FileStream(p, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
    using (var sr = new StreamReader(fs, Encoding.UTF8)) return sr.ReadToEnd();
  }
  static int Count(string s, string t) {
    if (t == "") return 0; int n = 0, i = 0;
    while ((i = s.IndexOf(t, i, StringComparison.Ordinal)) >= 0) { n++; i += t.Length; }
    return n;
  }
  static string Sha1(string p) {
    using (var fs = new FileStream(p, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
    using (var s = SHA1.Create()) {
      var h = s.ComputeHash(fs); var sb = new StringBuilder(); foreach (var x in h) sb.Append(x.ToString("x2")); return sb.ToString();
    }
  }
  static Dictionary<string, object> Hashes(string d) {
    var h = new Dictionary<string, object>();
    var files = new DirectoryInfo(d).GetFiles(); Array.Sort(files, (a, b) => string.CompareOrdinal(a.Name, b.Name));
    foreach (var f in files) h[f.Name] = Sha1(f.FullName);
    return h;
  }
  static string SteamPath() {
    try { using (var k = Microsoft.Win32.Registry.CurrentUser.OpenSubKey(@"Software\Valve\Steam")) { if (k != null) { var v = k.GetValue("SteamPath"); if (v != null) return ((string)v).Replace('/', '\\'); } } } catch { }
    return null;
  }
  static bool Running() { return Process.GetProcessesByName(Game).Length > 0; }
  static Tuple<IntPtr, Rectangle> GameWin() {
    foreach (var p in Process.GetProcessesByName(Game)) {
      IntPtr h = p.MainWindowHandle; if (h == IntPtr.Zero) continue;
      if (ClientMode) {  // the drawn area, without a window's title bar and borders, on whatever monitor it is
        RECT c; POINT o = new POINT();
        if (IsIconic(h) || !GetClientRect(h, out c) || c.R < 16 || c.B < 16 || !ClientToScreen(h, ref o)) continue;
        return Tuple.Create(h, new Rectangle(o.X, o.Y, c.R, c.B));
      }
      RECT r; if (!GetWindowRect(h, out r) || r.R <= r.L || r.B <= r.T) continue;
      return Tuple.Create(h, new Rectangle(r.L, r.T, r.R - r.L, r.B - r.T));
    }
    return null;
  }
  // Every picture inside the game window that the helper's panel overlaps is the window's own (GrabWin) while hello asked
  // for "wincap"; the screen's (CopyFromScreen, with whatever is on top of the game) when that cannot be had: then the reply carries
  // "wincap_failed", the helper takes that one picture again with its panel off the screen (helper/capturegate.py), and
  // the next picture is the window's again (job 20261205-125945: one blank one while the game started, then none).
  // The helper turns window pictures off ("wincap" on false) when panel_check found that a screen copy leaves its panel out.
  static string WinCapFailed;  // this request's window picture that could not be had
  static int WinCapOk;         // this request's window pictures
  // the helper's panel (helper/overlay.py, window class BxpHelperOverlay) can be over rc: only then is a window picture
  // needed; a look away from it (the Cool button, the menu's rows) is the screen's, exactly as before. Decided by where
  // the panel's window stands, shown or not: it can come back at any moment (its thread no longer waits for the gate),
  // so whether it is visible now says nothing about the picture. A window not placed yet (10 x 10 at 0,0) may come up
  // anywhere: treated as over everything. No panel window (no helper panel on this PC): the screen's.
  static bool PanelOver(Rectangle rc) {
    var h = FindWindowW("BxpHelperOverlay", null); RECT pr;
    if (h == IntPtr.Zero) return false;
    if (!GetWindowRect(h, out pr) || pr.R - pr.L <= 16 || pr.B - pr.T <= 16) return true;
    var p = Rectangle.FromLTRB(pr.L, pr.T, pr.R, pr.B); p.Inflate(8, 8);
    return p.IntersectsWith(rc);
  }
  static Bitmap Grab(Rectangle rc) {
    if (!WinCap || !ClientMode) return GrabScreen(rc);
    var w = GameWin();
    if (w == null || !w.Item2.Contains(rc) || !PanelOver(rc)) return GrabScreen(rc);
    if (!Area.Contains(rc)) throw new Exception("capture " + rc + " is outside the game monitor " + Area + ": refused");
    Bitmap full = null; string why = null;
    try { full = GrabWin(w); if (full == null) why = "PrintWindow failed"; }
    catch (GameNotFront) { throw; }
    catch (Exception e) { why = e.GetType().Name + ": " + e.Message; }
    if (full != null && Blank(full)) {  // a blank window picture is one PrintWindow could not draw, unless the screen is blank too
      var sc = GrabScreen(w.Item2); bool both = Blank(sc); sc.Dispose();
      if (!both) { full.Dispose(); full = null; why = "the window picture was blank, the screen's was not"; }
    }
    if (full == null) { WinCapFailed = why; return GrabScreen(rc); }
    WinCapOk++;
    if (rc == w.Item2) return full;
    try { return full.Clone(new Rectangle(rc.Left - w.Item2.Left, rc.Top - w.Item2.Top, rc.Width, rc.Height), PixelFormat.Format32bppArgb); }
    finally { full.Dispose(); }
  }
  // a look inside a wait: null when the game left the front between the check and the picture (a tray menu opened for a
  // moment, job 20261205-150142): the wait looks again on its next turn and fails only on its own timeout
  static Bitmap GrabIfFront(Rectangle rc) {
    try { return Grab(rc); } catch (GameNotFront) { return null; }
  }
  static Bitmap GrabScreen(Rectangle r) {
    if (!Area.Contains(r)) throw new Exception("capture " + r + " is outside the game monitor " + Area + ": refused");
    NeedFront();
    var b = new Bitmap(r.Width, r.Height, PixelFormat.Format32bppArgb);
    using (var g = Graphics.FromImage(b)) g.CopyFromScreen(r.Left, r.Top, 0, 0, r.Size);
    return b;
  }
  // The game window's own picture (PrintWindow PW_CLIENTONLY | PW_RENDERFULLCONTENT): what DWM has of the game, never a
  // window on top of it, so the helper's panel stays on the screen while it is taken (job 20261205-120009: GDI's
  // CopyFromScreen showed the panel as a black box although it asks to be left out of captures, so it had to go off the
  // screen for each picture). The whole client area; null when PrintWindow fails.
  static Bitmap GrabWin(Tuple<IntPtr, Rectangle> w) {
    var rc = w.Item2;
    NeedFront();
    var b = new Bitmap(rc.Width, rc.Height, PixelFormat.Format32bppArgb); bool ok;
    using (var g = Graphics.FromImage(b)) { var hdc = g.GetHdc(); try { ok = PrintWindow(w.Item1, hdc, 3); } finally { g.ReleaseHdc(hdc); } }
    if (!ok) { b.Dispose(); return null; }
    // GDI leaves the alpha byte 0: opaque, as CopyFromScreen gives it (the PNG and every reader the same as before)
    var bd = b.LockBits(new Rectangle(0, 0, b.Width, b.Height), ImageLockMode.ReadWrite, PixelFormat.Format32bppArgb);
    try {
      var px = new int[bd.Stride / 4 * b.Height]; Marshal.Copy(bd.Scan0, px, 0, px.Length);
      for (int i = 0; i < px.Length; i++) px[i] |= unchecked((int)0xFF000000);
      Marshal.Copy(px, 0, bd.Scan0, px.Length);
    } finally { b.UnlockBits(bd); }
    return b;
  }
  // one colour at every point of a 16 x 9 grid (a black or blank frame)
  static bool Blank(Bitmap b) {
    int first = b.GetPixel(b.Width / 16, b.Height / 9).ToArgb();
    for (int i = 1; i < 16; i++) for (int j = 1; j < 9; j++) {
      var c = b.GetPixel(b.Width * i / 16, b.Height * j / 9).ToArgb();
      if (Math.Abs(((c >> 16) & 255) - ((first >> 16) & 255)) + Math.Abs(((c >> 8) & 255) - ((first >> 8) & 255)) + Math.Abs((c & 255) - (first & 255)) > 6) return false;
    }
    return true;
  }
  // wincap_check (read-only, the proof on a game PC): the game window by CopyFromScreen (before), then a test box with
  // the panel's capture flag (WDA_EXCLUDEFROMCAPTURE) over the top centre for box_ms, the window's own picture and
  // CopyFromScreen while it is up, the box gone. Returns the three PNGs (sizes in "sizes") and the box's place.
  static byte[] WinCapCheck(Dictionary<string, object> q, Dictionary<string, object> r) {
    if (!ClientMode) throw new Exception("wincap_check needs client mode");
    var ms = new MemoryStream(); var sizes = new List<int>();
    Action<Bitmap> add = delegate(Bitmap bm) { var p = Png(bm); ms.Write(p, 0, p.Length); sizes.Add(p.Length); bm.Dispose(); };
    var m0 = Mon; r["client"] = new int[] { m0.Left, m0.Top, m0.Width, m0.Height };
    add(GrabScreen(m0));
    int bw = m0.Width * 3 / 10, bh = m0.Height / 8;
    var box = new Rectangle(m0.Left + (m0.Width - bw) / 2, m0.Top + m0.Height / 50, bw, bh);
    r["box"] = new int[] { box.Left - m0.Left, box.Top - m0.Top, box.Width, box.Height };
    using (var f = new TestBox()) {
      f.Bounds = box; f.Show(); f.Bounds = box;
      r["box_affinity"] = Bool(q, "affinity", true) && SetWindowDisplayAffinity(f.Handle, 0x11);  // false: a box every capture sees
      // a layered window painted with per-pixel alpha (UpdateLayeredWindow), as the helper's panel is (helper/overlay.py)
      using (var bm = new Bitmap(box.Width, box.Height, PixelFormat.Format32bppArgb)) {
        using (var g = Graphics.FromImage(bm)) g.Clear(Color.FromArgb(255, 200, 40, 200));
        IntPtr sdc = GetDC(IntPtr.Zero), mdc = CreateCompatibleDC(sdc), hb = bm.GetHbitmap(Color.FromArgb(0)), old = SelectObject(mdc, hb);
        var pt = new POINT { X = box.Left, Y = box.Top }; var sz = new SIZE { W = box.Width, H = box.Height }; var z = new POINT();
        var bl = new BLEND { Op = 0, Flags = 0, Alpha = 255, Format = 1 };
        r["box_layered"] = UpdateLayeredWindow(f.Handle, sdc, ref pt, ref sz, mdc, ref z, 0, ref bl, 2);
        SelectObject(mdc, old); DeleteObject(hb); DeleteDC(mdc); ReleaseDC(IntPtr.Zero, sdc);
      }
      var sw = Stopwatch.StartNew(); while (sw.ElapsedMilliseconds < Int(q, "box_ms", 250)) { Application.DoEvents(); Thread.Sleep(10); }
      var t0 = Stopwatch.StartNew(); var gw = GameWin(); var bwin = gw != null && gw.Item2 == m0 ? GrabWin(gw) : null;
      r["win_ms"] = t0.ElapsedMilliseconds;
      if (bwin == null) { f.Hide(); throw new Exception("no window picture (PrintWindow failed)"); }
      r["win_blank"] = Blank(bwin);
      t0.Restart(); var bscr = GrabScreen(m0); r["screen_ms"] = t0.ElapsedMilliseconds;
      f.Hide();
      add(bwin); add(bscr);
    }
    r["sizes"] = sizes;
    return ms.ToArray();
  }
  // panel_check (read-only): the helper's panel's box over the game, as a screen copy and as the game window's own picture,
  // taken one after the other (PNG, sizes in "sizes"): the helper compares them (agent.py panel_leaves_out) to learn whether
  // this PC's screen copies leave the panel out (WDA_EXCLUDEFROMCAPTURE). Nothing to compare (no panel, not shown, not over
  // the game, no window picture): no payload and r["note"] says why.
  static byte[] PanelCheck(Dictionary<string, object> q, Dictionary<string, object> r) {
    if (!Bool(q, "test", false)) return PanelCheck(FindWindowW("BxpHelperOverlay", null), r);
    // the proof without a job (agent-check --panel): a layered box in the panel's colours, asking to be left out of
    // captures as the panel does, over the top centre of the game window for the check
    var gw = GameWin(); if (gw == null) { r["note"] = "no game window"; return null; }
    int bw = gw.Item2.Width * 3 / 10, bh = gw.Item2.Height / 8;
    var box = new Rectangle(gw.Item2.Left + (gw.Item2.Width - bw) / 2, gw.Item2.Top + gw.Item2.Height / 50, bw, bh);
    using (var f = new TestBox()) {
      f.Bounds = box; f.Show(); f.Bounds = box;
      r["box_affinity"] = SetWindowDisplayAffinity(f.Handle, 0x11);
      using (var bm = new Bitmap(box.Width, box.Height, PixelFormat.Format32bppArgb)) {
        using (var g = Graphics.FromImage(bm)) { g.Clear(Color.FromArgb(245, 14, 20, 25)); g.FillRectangle(new SolidBrush(Color.FromArgb(255, 217, 180, 74)), 20, 20, box.Width / 3, 12); }
        IntPtr sdc = GetDC(IntPtr.Zero), mdc = CreateCompatibleDC(sdc), hb = bm.GetHbitmap(Color.FromArgb(0)), old = SelectObject(mdc, hb);
        var pt = new POINT { X = box.Left, Y = box.Top }; var sz = new SIZE { W = box.Width, H = box.Height }; var z = new POINT();
        var bl = new BLEND { Op = 0, Flags = 0, Alpha = 255, Format = 1 };
        r["box_layered"] = UpdateLayeredWindow(f.Handle, sdc, ref pt, ref sz, mdc, ref z, 0, ref bl, 2);
        SelectObject(mdc, old); DeleteObject(hb); DeleteDC(mdc); ReleaseDC(IntPtr.Zero, sdc);
      }
      var sw = Stopwatch.StartNew(); while (sw.ElapsedMilliseconds < Int(q, "box_ms", 300)) { Application.DoEvents(); Thread.Sleep(10); }
      try { return PanelCheck(f.Handle, r); } finally { f.Hide(); }
    }
  }
  static byte[] PanelCheck(IntPtr ph, Dictionary<string, object> r) {
    RECT pr;
    r["panel"] = ph != IntPtr.Zero;
    if (ph == IntPtr.Zero) { r["note"] = "no panel window"; return null; }
    if (!IsWindowVisible(ph) || !GetWindowRect(ph, out pr)) { r["note"] = "the panel is not shown"; return null; }
    var w = GameWin(); if (w == null) { r["note"] = "no game window"; return null; }
    var rc = Rectangle.Intersect(Rectangle.FromLTRB(pr.L, pr.T, pr.R, pr.B), w.Item2);
    if (rc.Width < 32 || rc.Height < 16 || !Area.Contains(rc)) { r["note"] = "the panel is not over the game"; return null; }
    r["rect"] = new int[] { rc.Left - w.Item2.Left, rc.Top - w.Item2.Top, rc.Width, rc.Height };
    var sw = Stopwatch.StartNew();
    Bitmap sc = GrabScreen(rc), full = GrabWin(w), win = null;
    try {
      r["ms"] = sw.ElapsedMilliseconds;
      if (!IsWindowVisible(ph)) { r["note"] = "the panel went off during the check"; return null; }
      if (full == null) { r["note"] = "PrintWindow failed"; return null; }
      if (Blank(full)) { r["note"] = "the window picture was blank"; return null; }
      win = full.Clone(new Rectangle(rc.Left - w.Item2.Left, rc.Top - w.Item2.Top, rc.Width, rc.Height), PixelFormat.Format32bppArgb);
      var a = Png(sc); var b = Png(win);
      r["sizes"] = new List<int> { a.Length, b.Length };
      var ms = new MemoryStream(); ms.Write(a, 0, a.Length); ms.Write(b, 0, b.Length); return ms.ToArray();
    } finally { sc.Dispose(); if (full != null) full.Dispose(); if (win != null) win.Dispose(); }
  }
  // wincap_probe (read-only; no window of its own unless "box"): when a window picture comes back blank. For each
  // PrintWindow flag set, ok / blank / failed and its ms; whether the screen's is blank; the session's idle time; whether
  // the game is in front; the helper's panel window (there, shown). With "box": the same again while a capture-excluded
  // box stands over the top centre (a window over the game, as the panel), for box_ms.
  static byte[] WinCapProbe(Dictionary<string, object> q, Dictionary<string, object> r) {
    r["idle_ms"] = (double)IdleMs();
    var w = GameWin(); if (w == null) { r["window"] = null; return null; }
    r["window"] = new int[] { w.Item2.Left, w.Item2.Top, w.Item2.Width, w.Item2.Height };
    r["front"] = GetForegroundWindow() == w.Item1;
    var ph = FindWindowW("BxpHelperOverlay", null);
    r["panel"] = ph != IntPtr.Zero; r["panel_visible"] = ph != IntPtr.Zero && IsWindowVisible(ph);
    r["now"] = ProbeOnce(w);
    if (Bool(q, "box", false)) {
      int bw = w.Item2.Width * 3 / 10, bh = w.Item2.Height / 8;
      var box = new Rectangle(w.Item2.Left + (w.Item2.Width - bw) / 2, w.Item2.Top + w.Item2.Height / 50, bw, bh);
      using (var f = new TestBox()) {
        f.Bounds = box; f.Show(); f.Bounds = box; SetWindowDisplayAffinity(f.Handle, 0x11);
        var sw = Stopwatch.StartNew(); while (sw.ElapsedMilliseconds < Int(q, "box_ms", 250)) { Application.DoEvents(); Thread.Sleep(10); }
        try { r["with_box"] = ProbeOnce(w); } finally { f.Hide(); }
      }
      var s2 = Stopwatch.StartNew(); while (s2.ElapsedMilliseconds < Int(q, "box_ms", 250)) { Application.DoEvents(); Thread.Sleep(10); }
      r["after_box"] = ProbeOnce(w);
    }
    return null;
  }
  static Dictionary<string, object> ProbeOnce(Tuple<IntPtr, Rectangle> w) {
    var d = new Dictionary<string, object>(); var rc = w.Item2;
    foreach (uint fl in new uint[] { 3, 2, 1 }) {
      var sw = Stopwatch.StartNew(); bool ok;
      using (var b = new Bitmap(rc.Width, rc.Height, PixelFormat.Format32bppArgb)) {
        using (var g = Graphics.FromImage(b)) { var hdc = g.GetHdc(); try { ok = PrintWindow(w.Item1, hdc, fl); } finally { g.ReleaseHdc(hdc); } }
        d["pw" + fl] = !ok ? "failed" : Blank(b) ? "blank" : "ok";
      }
      d["pw" + fl + "_ms"] = sw.ElapsedMilliseconds;
    }
    try { using (var sc = GrabScreen(rc)) d["screen"] = Blank(sc) ? "blank" : "ok"; }
    catch (Exception e) { d["screen"] = e.GetType().Name + ": " + e.Message; }
    return d;
  }
  sealed class TestBox : Form {  // a plain magenta box on top that never takes the focus or a click
    public TestBox() { FormBorderStyle = FormBorderStyle.None; ShowInTaskbar = false; TopMost = true; StartPosition = FormStartPosition.Manual; BackColor = Color.FromArgb(200, 40, 200); }
    protected override bool ShowWithoutActivation { get { return true; } }
    protected override CreateParams CreateParams { get { var p = base.CreateParams; p.ExStyle |= 0x08000000 | 0x80000 | 0x80 | 0x20 | 0x8; return p; } }
  }
  static byte[] Png(Bitmap b) { using (var ms = new MemoryStream()) { b.Save(ms, ImageFormat.Png); return ms.ToArray(); } }
  // a look that is only classified (helper/harvest.py, pause.py): JPEG quality 92, about 25 ms and 1 MB for the game
  // monitor against the PNG's 0.35 s and 8 MB (3 Dec); the templates read it within 0.005 NCC of the PNG
  static byte[] Jpg(Bitmap b, int quality) {
    var enc = Array.Find(ImageCodecInfo.GetImageEncoders(), c => c.FormatID == ImageFormat.Jpeg.Guid);
    using (var ps = new EncoderParameters(1)) {
      ps.Param[0] = new EncoderParameter(System.Drawing.Imaging.Encoder.Quality, (long)Math.Max(30, Math.Min(100, quality)));
      using (var ms = new MemoryStream()) { b.Save(ms, enc, ps); return ms.ToArray(); }
    }
  }
  static byte[] Encode(Bitmap b, string fmt) { return fmt == "jpg" ? Jpg(b, 92) : Png(b); }
  // a point of the monitor shot (0 .. Mon.Width-1, 0 .. Mon.Height-1) as a desktop point; anything else is refused
  static Point OnMon(int x, int y) { return OnMon(Mon, x, y); }
  static Point OnMon(Rectangle m, int x, int y) {
    if (x < 0 || y < 0 || x >= m.Width || y >= m.Height)
      throw new Exception("point " + x + "," + y + " is outside the game " + (ClientMode ? "window " : "monitor ") + m.Width + "x" + m.Height + ": refused, nothing run");
    return new Point(m.Left + x, m.Top + y);
  }

  // The live view (helper/live.py): the game window only, cut to the game monitor, scaled to at most max_w wide, as
  // a JPEG. This copies the screen inside the window's rectangle, so it captures only while the game is the
  // foreground window (nothing else can be drawn over it then); otherwise no picture and r["note"] says why. No
  // window, or a window off the game monitor: no picture either (r["window"] says which).
  static byte[] Live(Dictionary<string, object> q, Dictionary<string, object> r) {
    var w = GameWin(); r["running"] = Running();
    if (w == null) { r["window"] = null; return null; }
    if (IsIconic(w.Item1)) { r["window"] = null; r["note"] = "the game is minimised"; return null; }
    if (GetForegroundWindow() != w.Item1) { r["note"] = "the game is behind another window"; r["window"] = null; return null; }
    var rc = Rectangle.Intersect(w.Item2, Area);
    r["window"] = new int[] { w.Item2.Left - Area.Left, w.Item2.Top - Area.Top, w.Item2.Width, w.Item2.Height };
    r["on_game_monitor"] = Area.Contains(w.Item2);
    if (rc.Width < 16 || rc.Height < 16) { r["window"] = null; return null; }
    int maxW = Math.Max(160, Math.Min(1920, Int(q, "max_w", 960)));
    double s = Math.Min(1.0, (double)maxW / rc.Width);
    int ow = Math.Max(1, (int)Math.Round(rc.Width * s)), oh = Math.Max(1, (int)Math.Round(rc.Height * s));
    using (var b = Grab(rc))
    using (var o = new Bitmap(ow, oh, PixelFormat.Format24bppRgb)) {
      using (var g = Graphics.FromImage(o)) {
        g.InterpolationMode = System.Drawing.Drawing2D.InterpolationMode.HighQualityBilinear;
        g.DrawImage(b, new Rectangle(0, 0, ow, oh));
      }
      var enc = Array.Find(ImageCodecInfo.GetImageEncoders(), c => c.FormatID == ImageFormat.Jpeg.Guid);
      var ps = new EncoderParameters(1);
      ps.Param[0] = new EncoderParameter(System.Drawing.Imaging.Encoder.Quality, (long)Math.Max(30, Math.Min(90, Int(q, "quality", 70))));
      r["w"] = ow; r["h"] = oh; r["type"] = "image/jpeg";
      using (var ms = new MemoryStream()) { o.Save(ms, enc, ps); return ms.ToArray(); }
    }
  }
  static Point SkipPt(Tuple<IntPtr, Rectangle> w, double[] f) {
    return new Point(w.Item2.Left + (int)(f[0] * w.Item2.Width), w.Item2.Top + (int)(f[1] * w.Item2.Height));
  }
  // the game window itself (not a window over it: a Steam popup, his own) is the one under the splash click point
  static bool GameAt(Tuple<IntPtr, Rectangle> w, double[] f) {
    var sp = SkipPt(w, f); var p = new POINT { X = sp.X, Y = sp.Y };
    var h = WindowFromPoint(p);
    return h != IntPtr.Zero && GetAncestor(h, 2) == w.Item1;  // GA_ROOT
  }
  static void Gate(Dictionary<string, object> r, string why) {  // how often each gate held the splash click back
    if (!r.ContainsKey("splash_gates")) r["splash_gates"] = new Dictionary<string, object>();
    var g = (Dictionary<string, object>)r["splash_gates"];
    g[why] = (g.ContainsKey(why) ? Convert.ToInt32(g[why]) : 0) + 1;
  }
  // one splash click, re-checked after the move: the point in the game window and on the game monitor, the cursor on the
  // game monitor before (never taken from the other monitor, where he may be working) and still at the point after,
  // the game window unchanged and still the window under the point. Returns null when clicked, else why not.
  static string SplashClick(Tuple<IntPtr, Rectangle> w, double[] f) {
    var pt = SkipPt(w, f);
    if (!Area.Contains(pt) || !w.Item2.Contains(pt)) return "point off the game window";
    POINT c; GetCursorPos(out c);
    if (!Area.Contains(new Point(c.X, c.Y))) return "cursor off the game monitor";
    PreInput(); SetCursorPos(pt.X, pt.Y); PostInput(); Thread.Sleep(100);
    GetCursorPos(out c); var w2 = GameWin();
    if (c.X != pt.X || c.Y != pt.Y) return "cursor moved";
    if (w2 == null || w2.Item1 != w.Item1 || w2.Item2 != w.Item2 || !GameAt(w, f)) return "window changed";
    GetCursorPos(out c);  // once more, right before the press
    if (c.X != pt.X || c.Y != pt.Y) return "cursor moved";
    PreInput(); mouse_event(2, 0, 0, 0, UIntPtr.Zero); PostInput(); Thread.Sleep(80);
    PreUp(); mouse_event(4, 0, 0, 0, UIntPtr.Zero); PostInput();
    return null;
  }
  static void Click(int x, int y, Rectangle? r0) {
    PressOk(x, y, r0); PreInput(); SetCursorPos(x, y); PostInput(); Thread.Sleep(300);
    POINT p; GetCursorPos(out p);  // the click lands where the cursor is: refused if someone moved it meanwhile
    if (GuardOn && (p.X != x || p.Y != y)) { Touched = true; TouchedTick = GetTickCount(); throw new UserActive("the cursor moved from " + x + "," + y + " to " + p.X + "," + p.Y + " before the click: not clicked"); }
    PressOk(x, y, r0); PreInput(); mouse_event(2, 0, 0, 0, UIntPtr.Zero); PostInput(); Thread.Sleep(80);
    PreUp(); mouse_event(4, 0, 0, 0, UIntPtr.Zero); PostInput();
  }

  // the main menu (host.py PS_MENU / BxpDesk.IsMenu), on a capture of the game window
  static double Frac(Bitmap b, double fx0, double fy0, double fx1, double fy1) {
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
  static bool IsMenu(Bitmap b, Dictionary<string, object> m) { return IsMenuAt(b, m, 0); }
  // the menu's rows on a window whose canvas is `units` units high (0: the fractions as given, a 2560 x 1440 window, 360
  // units). The rows hang from the top at whole canvas units (tools/game_view.py), so on another canvas they are at
  // 360 / units of those fractions, and their width goes by the units too
  static double[] MenuX(Dictionary<string, object> m, Bitmap b, double units) {
    var xs = Dbls(m["x"]); if (units <= 0) return xs;
    double k = 640.0 / (units * b.Width / b.Height);
    return new double[] { 0.5 + (xs[0] - 0.5) * k, 0.5 + (xs[1] - 0.5) * k };
  }
  static bool IsMenuAt(Bitmap b, Dictionary<string, object> m, double units) {
    var rows = Dbls(m["rows"]); var xs = MenuX(m, b, units); double f = units <= 0 ? 1.0 : 360.0 / units;
    double rh = f * Dbl(m, "row_half", 0.012), gh = f * Dbl(m, "gap_half", 0.006), rmin = Dbl(m, "row_min", 0.03), gmax = Dbl(m, "gap_max", 0.005);
    for (int i = 0; i < rows.Length; i++) if (Frac(b, xs[0], f * rows[i] - rh, xs[1], f * rows[i] + rh) < rmin) return false;
    for (int i = 0; i + 1 < rows.Length; i++) { double mm = f * (rows[i] + rows[i + 1]) / 2; if (Frac(b, xs[0], mm - gh, xs[1], mm + gh) > gmax) return false; }
    return true;
  }
  static double MenuUnits;  // the canvas height the menu was last seen at (0: the given fractions)
  static string MenuLog = ""; static Stopwatch LogClock; static int LogScale;  // Player.log's own "UI Scale = N"
  static readonly int[] RenderRows = { 2160, 1800, 1600, 1440, 1200, 1152, 1080, 1050, 1024, 960, 900, 864, 800, 768, 720 };  // game_view.COMMON_HEIGHTS
  static int LoggedScale() {
    if (LogClock != null && LogClock.ElapsedMilliseconds < 2000) return LogScale;
    LogClock = Stopwatch.StartNew(); LogScale = 0;
    try {
      if (MenuLog != "" && File.Exists(MenuLog)) {
        var all = Regex.Matches(ReadText(MenuLog), @"(?m)^UI Scale = (\d+)/");
        if (all.Count > 0) LogScale = int.Parse(all[all.Count - 1].Groups[1].Value);
      }
    } catch (IOException) { }
    return LogScale;
  }
  static bool MenuNow(Dictionary<string, object> m, out Tuple<IntPtr, Rectangle> w) {
    w = GameWin(); if (w == null || !Area.Contains(w.Item2)) return false;
    if (Local && ClientMode && !FgIsGame(w)) return false;
    var b = GrabIfFront(w.Item2); if (b == null) return false;
    try {
      if (!ClientMode || !Bool(m, "anchored", false)) { MenuUnits = 0; return IsMenu(b, m); }
      int scale = Math.Max(1, b.Height / 360); double own = (double)b.Height / scale;  // sUIScale = floor(Screen.height / 360)
      if (IsMenuAt(b, m, own)) { MenuUnits = own; return true; }
      int logged = LoggedScale();  // another resolution: one whose rows give the UI scale the game's log has (known, and
      // never on a 1440-row window that has its own scale: the reference is read as it always was)
      if (logged == 0 || (logged == scale && b.Height == 1440)) return false;
      foreach (var rows in RenderRows) {
        if (rows == b.Height || Math.Max(1, rows / 360) != logged) continue;
        double u = (double)rows / logged;
        if (Math.Abs(u - own) > 1 && IsMenuAt(b, m, u)) { MenuUnits = u; return true; }
      }
      return false;
    } finally { b.Dispose(); }
  }
  static byte[] MenuContinue(Dictionary<string, object> q, Dictionary<string, object> r) {
    var m = (Dictionary<string, object>)q["menu"]; int poll = Int(q, "poll_ms", 150);
    MenuLog = Str(q, "log_path", ""); LogClock = null; int raised = 0; var lastRaise = Stopwatch.StartNew();
    r["menu_after"] = null; r["clicked"] = false; r["gone_after"] = null; r["window"] = null; r["click"] = null;
    var sw = Stopwatch.StartNew(); Tuple<IntPtr, Rectangle> w;
    // skip_splash [fx, fy]: the game's splash (logo, health notice) ends at any button release (MainMenuUI.MyUpdate:
    // IsRunningSplashScreen and Rewired GetAnyButtonUp -> _skipSplash). Clicked there (window fractions, empty background
    // on the main menu) every 400 ms until the menu shows, but only once the game's own black loading screen has shown
    // with the click point in the game window on the game monitor and the game the window under it: never a click on
    // another window or the desktop
    double[] skip = q.ContainsKey("skip_splash") && q["skip_splash"] != null ? Dbls(q["skip_splash"]) : null;
    if (skip != null && (skip.Length != 2 || skip[0] < 0.05 || skip[0] > 0.95 || skip[1] < 0.05 || skip[1] > 0.95))
      throw new Exception("skip_splash must be two window fractions within 0.05 .. 0.95");
    bool armed = false; int skips = 0; var lastSkip = Stopwatch.StartNew();
    while (sw.ElapsedMilliseconds < Int(q, "menu_timeout", 180) * 1000L) {
      if (MenuNow(m, out w)) { r["menu_after"] = Math.Round(sw.ElapsedMilliseconds / 1000.0, 2); break; }
      if (w != null && !Area.Contains(w.Item2)) { r["off_monitor"] = true; break; }
      if (w != null && Local && ClientMode && !FgIsGame(w)) {  // a game this job started that opened behind another window
        if (raised < 3 && lastRaise.ElapsedMilliseconds >= 5000) { EnsureFront(0); raised++; lastRaise.Restart(); }
        Thread.Sleep(poll); continue;
      }
      // at most 8 clicks (~4 s from the black screen: the splash only; live 11:08 the menu showed 3 s after arming),
      // so a screen that is not the expected menu (a modal, another layout) never gets a run of blind clicks
      if (skip != null && armed && skips >= 8) { }
      else if (skip != null && w != null && !(Area.Contains(w.Item2) && w.Item2.Contains(SkipPt(w, skip)))) {
        Gate(r, "click point not in the game window on the game monitor");
        r["splash_window_seen"] = new int[] { w.Item2.Left, w.Item2.Top, w.Item2.Width, w.Item2.Height };
      }
      else if (skip != null && w != null && !GameAt(w, skip)) Gate(r, "another window over the click point");
      else if (skip != null && w != null) {
        if (!armed) {
          var bk = GrabIfFront(w.Item2); double sum = 0; int n = 0;
          if (bk == null) { Thread.Sleep(poll); continue; }
          try { for (int i = 1; i < 16; i++) for (int j = 1; j < 9; j++) {
            var c = bk.GetPixel(bk.Width * i / 16, bk.Height * j / 9); sum += (c.R + c.G + c.B) / 3.0; n++; } }
          finally { bk.Dispose(); }
          if (sum / n < 10) { armed = true; r["splash_armed_after"] = Math.Round(sw.ElapsedMilliseconds / 1000.0, 2); }
          else Gate(r, "no black loading screen yet");
        }
        if (armed && lastSkip.ElapsedMilliseconds >= 400) {
          string why = SplashClick(w, skip);
          if (why == null) skips++; else r["splash_skipped_click"] = why;
          lastSkip.Restart();
        }
      }
      Thread.Sleep(poll);
    }
    r["splash_clicks"] = skips;
    if (r["menu_after"] != null && Bool(q, "click", true)) {
      double units1 = MenuUnits; Thread.Sleep(Int(q, "settle_ms", 1000));
      if (MenuNow(m, out w) && MenuUnits == units1) {
        string lp = Str(q, "log_path", "");  // Player.log's loads just before the click: the next is this Continue's
        if (lp != "") r["log_count"] = File.Exists(lp) ? Count(ReadText(lp), Str(q, "log_text", "OnSaveLoaded")) : 0;
        Focus(w); Thread.Sleep(300);
        var ca = Dbls(m["click_at"]);
        if (MenuUnits > 0) {
          r["menu_units"] = MenuUnits;
          ca = new double[] { 0.5 + (ca[0] - 0.5) * 640.0 / (MenuUnits * w.Item2.Width / w.Item2.Height), ca[1] * 360.0 / MenuUnits };
        }
        int cx = w.Item2.Left + (int)(ca[0] * w.Item2.Width), cy = w.Item2.Top + (int)(ca[1] * w.Item2.Height);
        Click(cx, cy, w.Item2); r["clicked"] = true; r["click"] = new int[] { cx, cy }; r["click_unix_ms"] = Now();
        var s1 = Stopwatch.StartNew(); int gone = 0;
        while (s1.ElapsedMilliseconds < Int(q, "gone_timeout", 90) * 1000L) {
          Thread.Sleep(poll);
          if (!MenuNow(m, out w) && w != null && (!Local || !ClientMode || FgIsGame(w))) { gone++; if (gone >= 3) { r["gone_after"] = Math.Round(s1.ElapsedMilliseconds / 1000.0, 2); break; } } else gone = 0;
        }
        if (r["gone_after"] != null) Thread.Sleep(Int(q, "after_ms", 0));
      }
    }
    w = GameWin();
    if (ClientMode && (w == null || !Area.Contains(w.Item2) || (Local && !FgIsGame(w)))) return null;  // no game window to capture
    Rectangle shot = ClientMode ? w.Item2 : MonRect;
    if (w != null && Area.Contains(w.Item2)) { r["window"] = new int[] { w.Item2.Left, w.Item2.Top, w.Item2.Width, w.Item2.Height }; shot = w.Item2; }
    var bb = Grab(shot); try { return Encode(bb, Str(q, "shot_fmt", "png")); } finally { bb.Dispose(); }
  }

  // harvest-job steps (host.py PS_STEPS), game-monitor pixels
  static readonly Dictionary<string, byte> VK = new Dictionary<string, byte> {
    {"LEFT", 0x25}, {"UP", 0x26}, {"RIGHT", 0x27}, {"DOWN", 0x28}, {"A", 0x41}, {"D", 0x44}, {"E", 0x45},
    {"ESCAPE", 0x1B}, {"ENTER", 0x0D}, {"SPACE", 0x20} };
  static void Key(string k, bool up) {
    KeyVk(VK[k], up, k == "LEFT" || k == "UP" || k == "RIGHT" || k == "DOWN");
  }
  static void KeyVk(byte c, bool up, bool extended) {
    byte sc = (byte)MapVirtualKey(c, 0); uint fl = extended ? 1u : 0u; if (up) fl |= 2;
    if (up) PreUp(); else PreInput();  // a key up always follows its key down
    keybd_event(c, sc, fl, UIntPtr.Zero); PostInput();
  }
  static byte[] Steps(Dictionary<string, object> q, Dictionary<string, object> r) {
    var log = new List<string>(); var shots = new List<string>(); var sizes = new List<int>(); var times = new Dictionary<string, object>();
    var data = new MemoryStream(); string stopped = null;
    // every pointer step on the game window (or the old game monitor) before any runs: never input anywhere else. The
    // rectangle is fixed for the list; in client mode it must be the size the caller mapped its points for ("client"),
    // and a window that moves or changes size meanwhile stops the list before the next pointer step or shot
    Rectangle m0 = Rectangle.Empty; bool pointed = false, pressedHere = false;
    RaiseOnce();
    foreach (var o in (ArrayList)q["steps"]) {
      string op = Convert.ToString(((ArrayList)o)[0]);
      if (op == "move" || op == "click" || op == "click_here" || op == "wheel" || op == "tap" || op == "shot") pointed = true;
    }
    if (pointed) m0 = Mon;
    if (pointed && ClientMode && q.ContainsKey("client") && q["client"] != null) {
      var cs = Ints(q["client"]);
      if (cs[0] != m0.Width || cs[1] != m0.Height) throw new Exception("the game window is " + m0.Width + "x" + m0.Height + ", not the " + cs[0] + "x" + cs[1] + " the steps were made for: refused, nothing run");
    }
    foreach (var o in (ArrayList)q["steps"]) {
      var s = (ArrayList)o; string op = Convert.ToString(s[0]);
      if (op == "move" || op == "click" || op == "click_here" || op == "wheel" || op == "tap") OnMon(m0, Convert.ToInt32(s[1]), Convert.ToInt32(s[2]));
    }
    foreach (var o in (ArrayList)q["steps"]) {
      var s = (ArrayList)o; string op = Convert.ToString(s[0]);
      Func<int, int> I = delegate(int i) { return Convert.ToInt32(s[i]); };
      if (ClientMode && pointed && (op == "move" || op == "click" || op == "click_here" || op == "wheel" || op == "tap" || op == "shot")) {
        if (!(op == "shot" && pressedHere)) {
          var m1 = Mon; if (m1 != m0) throw new Exception("the game window moved from " + m0 + " to " + m1 + ": stopped");
        }
      }
      if (op == "click" || op == "click_here" || op == "tap" || op == "wheel" || op == "key") {
        string why = ExpFails();   // the game's own state and town, read just before the input (mem_expect)
        if (why != null) { stopped = "memory: " + why; break; }
      }
      if (op == "move") { PreInput(); SetCursorPos(m0.Left + I(1), m0.Top + I(2)); PostInput(); Thread.Sleep(I(3)); }
      else if (op == "shot") {  // shot NAME [png|jpg]
        byte[] png;
        try {
          if (pressedHere && ClientMode) { var m1 = Mon; if (m1.Size != m0.Size) throw new Exception("the game window is " + m1.Size + " now"); m0 = m1; }
          var b = Grab(m0); try { png = Encode(b, s.Count > 2 ? Convert.ToString(s[2]) : "png"); } finally { b.Dispose(); }
        } catch (Exception e) {  // the launch went out: a frame that cannot be had is left out, never a failed list
          if (!pressedHere || !ClientMode) throw;
          Log("shot left out: " + e.Message); continue;
        }
        data.Write(png, 0, png.Length); shots.Add(Convert.ToString(s[1])); sizes.Add(png.Length);
      }
      else if (op == "click") { Click(m0.Left + I(1), m0.Top + I(2), m0); times["click"] = Now(); Thread.Sleep(I(3)); }
      else if (op == "tap") {  // tap X Y HOVER_MS: a quick click (the new-day walker): the cursor there, HOVER_MS, press 40 ms
        SetCursorPos(m0.Left + I(1), m0.Top + I(2)); Thread.Sleep(I(3)); PressOk(m0.Left + I(1), m0.Top + I(2), m0);
        mouse_event(2, 0, 0, 0, UIntPtr.Zero); Thread.Sleep(40); mouse_event(4, 0, 0, 0, UIntPtr.Zero); times["tap"] = Now();
      }
      else if (op == "aim_is") {  // aim_is XBITS YBITS: the game still aims with exactly these float bits, or stop here
        string why = AimIs(I(1), I(2));
        if (why != null) { stopped = "aim-changed " + why; break; }
      }
      else if (op == "click_here") {
        POINT p; GetCursorPos(out p);
        if (p.X != m0.Left + I(1) || p.Y != m0.Top + I(2)) { stopped = "cursor-moved " + (p.X - m0.Left) + " " + (p.Y - m0.Top); break; }
        PressOk(p.X, p.Y, m0); pressedHere = true;
        PreInput(); mouse_event(2, 0, 0, 0, UIntPtr.Zero); PostInput(); times["click_here"] = Now(); Thread.Sleep(80); PreUp(); mouse_event(4, 0, 0, 0, UIntPtr.Zero); PostInput();
        Thread.Sleep(I(3));
      }
      else if (op == "key") { string k = Convert.ToString(s[1]); NeedFront(); Key(k, false); Thread.Sleep(I(2)); Key(k, true); Thread.Sleep(80); }
      else if (op == "wheel") {  // wheel X Y DELTA MS: one wheel event at the point (120 = one notch up = zoom in)
        var wp = OnMon(m0, I(1), I(2)); PreInput(); SetCursorPos(wp.X, wp.Y); PostInput(); Thread.Sleep(30);
        PressOk(wp.X, wp.Y, m0); PreInput(); mouse_event(0x800, 0, 0, unchecked((uint)I(3)), UIntPtr.Zero); PostInput(); Thread.Sleep(I(4));
      }
      else if (op == "wait") Thread.Sleep(I(1));
      else if (op == "focus") { var w = GameWin(); if (w != null) { Focus(w); Thread.Sleep(300); } }
      else throw new Exception("unknown step " + op);
      var parts = new List<string>(); foreach (var v in s) parts.Add(Convert.ToString(v)); log.Add(string.Join(" ", parts));
    }
    POINT c; GetCursorPos(out c);
    r["log"] = log; r["shots"] = shots; r["sizes"] = sizes; r["stopped"] = stopped; r["times"] = times;
    var og = pointed ? m0.Location : Origin();
    r["cursor"] = new int[] { c.X - og.X, c.Y - og.Y };
    if (pointed && ClientMode) r["client"] = new int[] { m0.Left, m0.Top, m0.Width, m0.Height };
    return data.ToArray();
  }

  // grey template matching (tools/harvest_aim.match_template's NCC), coarse at 1/DS then refined at full resolution
  static float[] Gray(Bitmap b, int x, int y, int w, int h) {
    var g = new float[w * h];
    var d = b.LockBits(new Rectangle(x, y, w, h), ImageLockMode.ReadOnly, PixelFormat.Format32bppArgb);
    try {
      var row = new byte[w * 4];
      for (int j = 0; j < h; j++) {
        Marshal.Copy(new IntPtr(d.Scan0.ToInt64() + (long)j * d.Stride), row, 0, w * 4);
        for (int i = 0; i < w; i++) g[j * w + i] = 0.299f * row[i * 4 + 2] + 0.587f * row[i * 4 + 1] + 0.114f * row[i * 4];
      }
    } finally { b.UnlockBits(d); }
    return g;
  }
  static float[] Down(float[] a, int w, int h, out int dw, out int dh) {
    dw = w / DS; dh = h / DS; var o = new float[dw * dh];
    for (int j = 0; j < dh; j++) for (int i = 0; i < dw; i++) {
      float s = 0; for (int y = 0; y < DS; y++) for (int x = 0; x < DS; x++) s += a[(j * DS + y) * w + i * DS + x];
      o[j * dw + i] = s / (DS * DS);
    }
    return o;
  }
  static double Ncc(float[] g, int gw, float[] t, int tw, int th, int ox, int oy) {
    double st = 0, sg = 0, sgg = 0, sgt = 0, stt = 0; int n = tw * th;
    for (int j = 0; j < th; j++) { int gr = (oy + j) * gw + ox, tr = j * tw;
      for (int i = 0; i < tw; i++) { double a = g[gr + i], b = t[tr + i]; sg += a; sgg += a * a; st += b; stt += b * b; sgt += a * b; } }
    double cov = sgt - sg * st / n, vg = sgg - sg * sg / n, vt = stt - st * st / n;
    return vg <= 1e-6 || vt <= 1e-6 ? 0 : cov / Math.Sqrt(vg * vt);
  }
  static double[] Match(float[] g, int gw, int gh) {
    if (Tpl == null) throw new Exception("no template: set_template first");
    return MatchWith(g, gw, gh, Tpl, TplW, TplH, TplD, TplDW, TplDH);
  }
  static double[] MatchWith(float[] g, int gw, int gh, float[] Tpl, int TplW, int TplH, float[] TplD, int TplDW, int TplDH) {
    int dw, dh; var gd = Down(g, gw, gh, out dw, out dh);
    var cand = new List<double[]>();
    for (int y = 0; y + TplDH <= dh; y++) for (int x = 0; x + TplDW <= dw; x++) cand.Add(new double[] { Ncc(gd, dw, TplD, TplDW, TplDH, x, y), x, y });
    cand.Sort((a, b) => b[0].CompareTo(a[0]));
    double[] best = new double[] { -1, 0, 0 };
    var tried = new List<double[]>();
    foreach (var c in cand) {
      if (tried.Count >= 3) break;
      bool near = false; foreach (var t in tried) if (Math.Abs(t[1] - c[1]) <= 2 && Math.Abs(t[2] - c[2]) <= 2) near = true;
      if (near) continue; tried.Add(c);
      int cx = (int)c[1] * DS, cy = (int)c[2] * DS;
      for (int y = Math.Max(0, cy - DS - 1); y <= Math.Min(gh - TplH, cy + DS + 1); y++)
        for (int x = Math.Max(0, cx - DS - 1); x <= Math.Min(gw - TplW, cx + DS + 1); x++) {
          double s = Ncc(g, gw, Tpl, TplW, TplH, x, y); if (s > best[0]) best = new double[] { s, x, y };
        }
    }
    return best;
  }
  // screens_wait: look at every listed screen's template (and its buttons) in its own small box of the game monitor,
  // every every_ms, until one shows (NCC at least its min, 95th-percentile grey at least its bright), then answer with
  // its name and its buttons' centres; "not" is skipped for its first not_ms (the screen just acted on, still fading).
  // Nothing found within timeout_ms: found false and (png "miss") a capture of the game monitor for the caller.
  class NTpl { public float[] T, TD; public int W, H, DW, DH; public int[] Search; public double Min, Bright; }
  static Dictionary<string, NTpl> NT = new Dictionary<string, NTpl>();
  static double[] MatchNamed(string name, Dictionary<string, double[]> cache) {
    double[] got; if (cache.TryGetValue(name, out got)) return got;
    NTpl t; if (!NT.TryGetValue(name, out t)) throw new Exception("no template " + name + ": screens_set first");
    var sb = t.Search; var b = Grab(new Rectangle(Mon.Left + sb[0], Mon.Top + sb[1], sb[2] - sb[0], sb[3] - sb[1]));
    float[] g; int gw = b.Width, gh = b.Height;
    try { g = Gray(b, 0, 0, gw, gh); } finally { b.Dispose(); }
    var m = MatchWith(g, gw, gh, t.T, t.W, t.H, t.TD, t.DW, t.DH);
    int x = Math.Max(0, (int)m[1]), y = Math.Max(0, (int)m[2]); var v = new float[t.W * t.H]; int k = 0;
    for (int j = 0; j < t.H && y + j < gh; j++) for (int i = 0; i < t.W && x + i < gw; i++) v[k++] = g[(y + j) * gw + x + i];
    Array.Sort(v, 0, k); double p95 = k > 0 ? v[(int)(0.95 * (k - 1))] : 0;
    got = new double[] { m[0], sb[0] + x, sb[1] + y, p95 }; cache[name] = got; return got;
  }
  static byte[] ScreensWait(Dictionary<string, object> q, Dictionary<string, object> r) {
    var screens = (ArrayList)q["screens"]; string not = Str(q, "not", ""); int notMs = Int(q, "not_ms", 0);
    int every = Int(q, "every_ms", 50), timeout = Int(q, "timeout_ms", 3000); string png = Str(q, "png", "miss");
    var sw = Stopwatch.StartNew(); int looks = 0; var best = new Dictionary<string, object>();
    while (true) {
      looks++; var cache = new Dictionary<string, double[]>();
      foreach (var o in screens) {
        var sc = (Dictionary<string, object>)o; string name = Str(sc, "name", ""), tpl = Str(sc, "tpl", "");
        if (name == not && sw.ElapsedMilliseconds < notMs) continue;
        var m = MatchNamed(tpl, cache); var t = NT[tpl];
        best[name] = new double[] { Math.Round(m[0], 3), Math.Round(m[3]) };
        if (m[0] < t.Min || m[3] < t.Bright) continue;
        var btns = new Dictionary<string, object>(); bool ok = true;
        if (sc.ContainsKey("buttons") && sc["buttons"] != null)
          foreach (var bo in (ArrayList)sc["buttons"]) {
            var bd = (Dictionary<string, object>)bo; string bn = Str(bd, "name", ""), bt = Str(bd, "tpl", "");
            var bm = MatchNamed(bt, cache); var tt = NT[bt];
            btns[bn] = new object[] { Math.Round(bm[0], 3), (int)bm[1] + tt.W / 2, (int)bm[2] + tt.H / 2, Math.Round(bm[3]) };
            if (bm[0] < tt.Min || bm[3] < tt.Bright) ok = false;
          }
        r["found"] = true; r["screen"] = name; r["score"] = Math.Round(m[0], 4); r["at"] = new int[] { (int)m[1], (int)m[2] };
        r["p95"] = Math.Round(m[3], 1); r["buttons"] = btns; r["buttons_ok"] = ok; r["waited_ms"] = sw.ElapsedMilliseconds;
        r["looks"] = looks; r["seen_unix_ms"] = Now();
        if (png != "always") return null;
        var f1 = Grab(Mon); try { return Png(f1); } finally { f1.Dispose(); }
      }
      if (sw.ElapsedMilliseconds >= timeout) break;
      Thread.Sleep(every);
    }
    r["found"] = false; r["waited_ms"] = sw.ElapsedMilliseconds; r["looks"] = looks; r["scores"] = best;
    if (png == "never") return null;
    var f = Grab(Mon); try { return Png(f); } finally { f.Dispose(); }
  }

  static byte[] WaitCool(Dictionary<string, object> q, Dictionary<string, object> r) {
    var reg = Ints(q["region"]); double min = Dbl(q, "min", 0.8); int every = Int(q, "every_ms", 200);
    var m0 = Mon;
    if (ClientMode && q.ContainsKey("client") && q["client"] != null) {  // before anything moves
      var cs = Ints(q["client"]);
      if (cs[0] != m0.Width || cs[1] != m0.Height) throw new Exception("the game window is " + m0.Width + "x" + m0.Height + ", not the " + cs[0] + "x" + cs[1] + " this look was made for");
    }
    if (q.ContainsKey("park") && q["park"] != null) { var pk = Ints(q["park"]); var pp = OnMon(m0, pk[0], pk[1]); PreInput(); SetCursorPos(pp.X, pp.Y); PostInput(); }
    var sw = Stopwatch.StartNew(); double[] m = new double[] { -1, 0, 0 }; int looks = 0;
    while (true) {
      // each look where the window is now (moved: followed; another size, closed, minimised or behind another window: not
      // looked at), never at what stands where it was
      var w = ClientMode ? GameWin() : null;
      bool see = !ClientMode || (w != null && Area.Contains(w.Item2) && w.Item2.Size == m0.Size && (!Local || FgIsGame(w)));
      if (see) {
        var ma = ClientMode ? w.Item2 : MonRect;
        var b = GrabIfFront(new Rectangle(ma.Left + reg[0], ma.Top + reg[1], reg[2] - reg[0], reg[3] - reg[1]));
        if (b != null) {
          try { m = Match(Gray(b, 0, 0, b.Width, b.Height), b.Width, b.Height); } finally { b.Dispose(); }
          looks++;
        }
      }
      if (m[0] >= min || sw.ElapsedMilliseconds >= Int(q, "timeout_ms", 150000)) break;
      Thread.Sleep(every);
    }
    r["found"] = m[0] >= min; r["score"] = Math.Round(m[0], 4); r["at"] = new int[] { reg[0] + (int)m[1], reg[1] + (int)m[2] };
    r["waited_ms"] = sw.ElapsedMilliseconds; r["looks"] = looks; r["seen_unix_ms"] = Now();
    if (m[0] < min && !Bool(q, "png_miss", true)) return null;   // a short look between reads of the harvest clock
    if (!ClientMode) { var fm = Grab(MonRect); try { return Png(fm); } finally { fm.Dispose(); } }
    var wf = GameWin();  // nothing to show of a window that is gone or behind another one
    if (wf == null || !Area.Contains(wf.Item2) || (Local && !FgIsGame(wf))) return null;
    r["client"] = new int[] { wf.Item2.Left, wf.Item2.Top, wf.Item2.Width, wf.Item2.Height };
    var full = GrabIfFront(wf.Item2); if (full == null) return null;
    try { return Png(full); } finally { full.Dispose(); }
  }

  // recording: ffmpeg gdigrab of the game monitor (scripts/rec.ps1), started and stopped from here
  static string FindExe(string name) {
    foreach (var d in (Environment.GetEnvironmentVariable("PATH") ?? "").Split(';')) {
      try { var p = Path.Combine(d.Trim(), name); if (d.Trim() != "" && File.Exists(p)) return p; } catch { }
    }
    return null;
  }
  static byte[] RecStart(Dictionary<string, object> q, Dictionary<string, object> r) {
    if (Rec != null && !Rec.HasExited) throw new Exception("already recording");
    // the helper's own ffmpeg.exe when the request names one (the .exe carries it: packaging/ffmpeg), else one on PATH
    string ff = Str(q, "ffmpeg", ""); if (ff == "" || !File.Exists(ff)) ff = FindExe("ffmpeg.exe");
    if (ff == null) throw new Exception("no ffmpeg.exe (none with the helper, none on PATH)");
    RecOut = Writable(Str(q, "out", "")); RecErr.Clear();
    // the whole game monitor when hello named one (the maintainer's: tools/trace_check.py reads its 2560 x 1508 videos), else
    // only the game window, cut to the monitor it is on: never a pixel of another monitor
    var mr = Area != Virt ? Area : Mon;
    if (Area == Virt) mr = Rectangle.Intersect(mr, Screen.FromRectangle(mr).Bounds);
    int h = mr.Height / 2 * 2, w = mr.Width / 2 * 2;
    if (w < 16 || h < 16) throw new Exception("nothing of the game window to record (" + mr + ")");
    // the encoder: libx264 (the game PC's own full ffmpeg) unless the request names one (the helper's: h264_mf)
    string venc = Str(q, "venc", "-c:v libx264 -preset ultrafast -crf 23 -g 15 -pix_fmt yuv420p");
    var psi = new ProcessStartInfo(ff, string.Format("-y -f gdigrab -framerate {0} -offset_x {1} -offset_y {2} -video_size {3}x{4} -draw_mouse 1 -i desktop -t {5} {7} \"{6}\"",
      Int(q, "framerate", 30), mr.Left, mr.Top, w, h, Int(q, "secs", 180), RecOut, venc));
    psi.UseShellExecute = false; psi.CreateNoWindow = true; psi.RedirectStandardInput = true; psi.RedirectStandardError = true; psi.RedirectStandardOutput = true;
    Rec = new Process(); Rec.StartInfo = psi;
    Rec.ErrorDataReceived += delegate(object s, DataReceivedEventArgs e) { if (e.Data != null) lock (RecErr) { if (RecErr.Length < 200000) RecErr.AppendLine(e.Data); } };
    RecSpawn = Now(); Rec.Start(); Rec.BeginErrorReadLine();
    // gdigrab stamps frames with the wall clock: its "start:" (unix seconds of the first frame) dates the video
    var sw = Stopwatch.StartNew();
    while (RecStartUnix() == null && sw.ElapsedMilliseconds < Int(q, "wait_start_ms", 0) && !Rec.HasExited) Thread.Sleep(20);
    r["spawn_unix_ms"] = RecSpawn; r["start_unix_ms"] = RecStartUnix(); r["out"] = RecOut;
    r["rect"] = new int[] { mr.Left - Virt.Left, mr.Top - Virt.Top, w, h };
    if (Rec.HasExited) throw new Exception("ffmpeg exited at once: " + Tail(RecErr.ToString(), 600));
    return null;
  }
  static object RecStartUnix() {
    string s; lock (RecErr) s = RecErr.ToString();
    var m = Regex.Match(s, @"Input #0, gdigrab.*?start: ([0-9.]+)", RegexOptions.Singleline);
    if (!m.Success) return null;
    return double.Parse(m.Groups[1].Value, System.Globalization.CultureInfo.InvariantCulture) * 1000.0;
  }
  static void StopRec(int waitMs) {
    try { Rec.StandardInput.Write("q"); Rec.StandardInput.Flush(); } catch { }
    if (!Rec.WaitForExit(waitMs)) { try { Rec.Kill(); } catch { } Rec.WaitForExit(5000); }
  }
  static void RecResult(Dictionary<string, object> r) {
    r["exit"] = Rec.HasExited ? (object)Rec.ExitCode : null; r["start_unix_ms"] = RecStartUnix(); r["spawn_unix_ms"] = RecSpawn;
    r["out"] = RecOut; r["size"] = File.Exists(RecOut) ? new FileInfo(RecOut).Length : 0; r["stop_unix_ms"] = Now();
    string s; lock (RecErr) s = RecErr.ToString(); r["log"] = Tail(s, 1500);
  }
  static string Tail(string s, int n) { return s.Length <= n ? s : s.Substring(s.Length - n); }

  // ------------------------------------------------------------------------------------------- memory trace
  // A read-only trace of a harvest from the game's own objects (approved by the maintainer 3 Dec): the game process is
  // opened with PROCESS_VM_READ | PROCESS_QUERY_LIMITED_INFORMATION only and read with ReadProcessMemory; nothing is
  // written to it, nothing is injected, nothing is installed. Where to read comes with the request (helper/mem_layout.json,
  // made by tools/mem_layout.py from the game's metadata dump): the RVAs of the metadata slots that point at the
  // singletons' classes (BaseMgr, BuildingMgr, TimeMgr) and the field offsets. Every class pointer is checked by its
  // name (Il2CppClass.name) before anything read through it is used, and every object read through a list by its
  // class name too: a wrong layout (a game update) gives an error, never wrong numbers.
  [DllImport("kernel32.dll", SetLastError = true)] static extern IntPtr OpenProcess(uint access, bool inherit, int pid);
  [DllImport("kernel32.dll", SetLastError = true)] static extern bool ReadProcessMemory(IntPtr h, IntPtr addr, byte[] buf, IntPtr size, out IntPtr read);
  [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
  // this process's timer resolution (1 ms while the frame reader runs, so Sleep(1) is ~1 ms, not 15.6 ms); restored at
  // its end; on Windows 10 2004+ it affects only this process
  [DllImport("winmm.dll")] static extern uint timeBeginPeriod(uint ms);
  [DllImport("winmm.dll")] static extern uint timeEndPeriod(uint ms);
  // a high-resolution waitable timer (Windows 10 1803+): the frame reader waits 0.5 ms between reads; Sleep(1) overshot
  // past a whole 4.17 ms frame now and then even with timeBeginPeriod(1) (n-20261203-0740: 45 frames missed)
  [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
  static extern IntPtr CreateWaitableTimerExW(IntPtr attr, string name, uint flags, uint access);
  [DllImport("kernel32.dll", SetLastError = true)]
  static extern bool SetWaitableTimer(IntPtr h, ref long due, int period, IntPtr cb, IntPtr arg, bool resume);
  [DllImport("kernel32.dll")] static extern uint WaitForSingleObject(IntPtr h, uint ms);
  const uint PROCESS_VM_READ = 0x0010, PROCESS_QUERY_LIMITED_INFORMATION = 0x1000;
  static IntPtr MemH = IntPtr.Zero; static long MemGA; static int MemPid;
  static Dictionary<string, object> MemL;
  // One trace run: its own stop flag, buffers and counters, so a thread that outlives a timed-out stop can neither
  // write into the next run nor be woken by it. Neither reader allocates per sample (a collection stops every thread
  // of the agent: the trace of n-20261203-0833 counted ~3 gen-2 collections a second and 678 gaps over 8 ms): each
  // writes ints into its own buffer, allocated once at the start (the sample thread Rec, the frame reader DRec, 7 ints
  // a frame, sized for 1200 frames a second), and publishes its count only once a whole sample is in; the text is made
  // at the stop (MemTraceStop -> MemText).
  class MemRun {
    public volatile bool Stop; public bool Taken, Pos; public double T0; public string Head;
    public int[] Rec, DRec, RRec;
    public int RecN, DRecN, RRecN;
    public long RngAt; public long RngFull;   // the random generator's state (0: not read), its records (R lines)
    public readonly List<string> Errs = new List<string>(), FErrs = new List<string>();
    public long Samples, Torn, Frames, Full, FramesFull; public volatile string Err; public volatile string FrameTimer;
    public MemRun(int maxMs) { Rec = new int[8 << 20]; DRec = new int[7 * Math.Max(200000, maxMs / 1000 * 1200)]; }
    public void RngOn(long at, int maxMs) { RngAt = at; RRec = new int[6 * Math.Max(200000, maxMs / 1000 * 2400)]; }
    public Thread T, FT;
    public bool Alive() { return (T != null && T.IsAlive) || (FT != null && FT.IsAlive); }
  }
  static MemRun MemCur;
  static readonly Dictionary<long, string> MemNames = new Dictionary<long, string>();

  static int L(string k) { object v; if (MemL == null || !MemL.TryGetValue(k, out v)) throw new Exception("mem layout has no " + k); return Convert.ToInt32(v); }
  static long LL(string k) { object v; if (MemL == null || !MemL.TryGetValue(k, out v)) throw new Exception("mem layout has no " + k); return Convert.ToInt64(v); }

  static byte[] MemRead(long addr, int n) { var b = new byte[n]; MemReadInto(addr, b, n); return b; }
  static void MemReadInto(long addr, byte[] b, int n) {  // into the caller's buffer: no allocation unless it fails
    if (addr <= 0x10000) throw new Exception("null pointer read at 0x" + addr.ToString("X"));
    IntPtr got;
    if (!ReadProcessMemory(MemH, new IntPtr(addr), b, new IntPtr(n), out got) || got.ToInt64() != n)
      throw new Exception("read failed at 0x" + addr.ToString("X") + " (" + Marshal.GetLastWin32Error() + ")");
  }
  static long Ptr(long addr) { return BitConverter.ToInt64(MemRead(addr, 8), 0); }
  static string CStr(long addr, int max) {
    var b = MemRead(addr, max); int n = Array.IndexOf(b, (byte)0); if (n < 0) n = max;
    return Encoding.ASCII.GetString(b, 0, n);
  }
  static string ClassName(long klass) {
    string s; if (MemNames.TryGetValue(klass, out s)) return s;
    s = CStr(Ptr(klass + L("klass_name")), 64); MemNames[klass] = s; return s;
  }
  static long Expect(long obj, string cls) {  // obj, after checking that its class is named cls
    string n = ClassName(Ptr(obj));
    if (n != cls) throw new Exception("object at 0x" + obj.ToString("X") + " is a " + n + ", not a " + cls);
    return obj;
  }
  static long Singleton(string cls) {  // the static field I of cls (static field offset 0), through its metadata slot
    long klass = Ptr(MemGA + LL("slot_" + cls));
    string n = ClassName(klass);
    if (n != cls) throw new Exception("slot_" + cls + " points at class " + n);
    long inst = Ptr(Ptr(klass + L("klass_static")));
    if (inst == 0) throw new Exception(cls + ".I is null (the town not loaded?)");
    return Expect(inst, cls);
  }
  static void MemOpen(Dictionary<string, object> q) {
    MemL = (Dictionary<string, object>)q["layout"];
    var ps = Process.GetProcessesByName(Game);
    if (ps.Length == 0) throw new Exception(Game + " is not running");
    var p = ps[0];
    if (MemH != IntPtr.Zero && MemPid == p.Id) return;
    MemStopAndClose();
    MemGA = 0;
    foreach (ProcessModule m in p.Modules)
      if (string.Equals(m.ModuleName, "GameAssembly.dll", StringComparison.OrdinalIgnoreCase)) MemGA = m.BaseAddress.ToInt64();
    if (MemGA == 0) throw new Exception("GameAssembly.dll not loaded in " + Game);
    MemH = OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_LIMITED_INFORMATION, false, p.Id);
    if (MemH == IntPtr.Zero) throw new Exception("OpenProcess failed (" + Marshal.GetLastWin32Error() + ")");
    MemPid = p.Id; MemNames.Clear();
  }
  static void MemStopAndClose() {
    var run = MemCur;
    if (run != null) {
      run.Stop = true;
      if (run.T != null) run.T.Join(3000);
      if (run.FT != null) run.FT.Join(3000);
    }
    var cf = CfCur;   // the counter's follower reads through the same handle and this process's addresses
    if (cf != null) { cf.Stop = true; if (cf.T != null) cf.T.Join(2000); }
    if (MemH != IntPtr.Zero) { CloseHandle(MemH); MemH = IntPtr.Zero; AimPl = 0; }
  }
  static long[] ListItems(long list, string itemCls) {  // a List<T>'s items (checked by class name when itemCls)
    int n = BitConverter.ToInt32(MemRead(list + L("list_size"), 4), 0);
    if (n < 0 || n > 4096) throw new Exception("list size " + n);
    long arr = Ptr(list + L("list_items"));
    var out_ = new long[n];
    if (n == 0) return out_;
    var b = MemRead(arr + L("arr_items"), 8 * n);
    for (int i = 0; i < n; i++) { out_[i] = BitConverter.ToInt64(b, 8 * i); if (itemCls != null && out_[i] != 0) Expect(out_[i], itemCls); }
    return out_;
  }
  static List<long> AllBuildings() {  // every BuildingInst, from BuildingMgr.BuildingsByType (an array of List<BuildingInst>)
    long bm = Singleton("BuildingMgr");
    long arr = Ptr(bm + L("BuildingMgr_BuildingsByType"));
    int n = BitConverter.ToInt32(MemRead(arr + L("arr_len"), 4), 0);
    if (n < 0 || n > 1024) throw new Exception("BuildingsByType length " + n);
    var b = MemRead(arr + L("arr_items"), 8 * n);
    var all = new List<long>();
    for (int i = 0; i < n; i++) { long lst = BitConverter.ToInt64(b, 8 * i); if (lst != 0) foreach (var x in ListItems(lst, "BuildingInst")) if (x != 0) all.Add(x); }
    return all;
  }
  static float F(byte[] b, int o) { return BitConverter.ToSingle(b, o); }
  static int I(byte[] b, int o) { return BitConverter.ToInt32(b, o); }
  static long P(byte[] b, int o) { return BitConverter.ToInt64(b, o); }
  static string Fs(float v) { return v.ToString("R", System.Globalization.CultureInfo.InvariantCulture); }

  // ---- positions: Unity's native Transform (UnityPlayer.dll, Unity 6000.0; tools/unity_layout.py reads the offsets
  // from the DLL's own Component::get_transform and Transform::GetPosition). A harvest worker's position is in no C#
  // field (BaseMgr.MoveBalls moves it with Transform.set_position), so it is read where Unity keeps it:
  //   managed component +m_CachedPtr -> native component; +gameObject -> native GameObject; its component array
  //   (+components) holds the Transform first (+comp0); Transform +hierarchy -> TransformHierarchy, +index -> its slot;
  //   hierarchy +trs -> local {pos, rot (quaternion), scale} per slot (ntrs_size bytes), +parents -> each slot's parent
  //   (-1 at the root); world position = walk to the root: p = parent.rot * (p * parent.scale) + parent.pos.
  // Checked before use: the native component's managed back-reference is the managed object (unless it is a tagged
  // handle), and the Transform's own GameObject is the component's. A failed check gives no position (NaN), never a
  // wrong one. Read-only like the rest; read at a line the trace writes anyway (not a change key: no extra lines).
  [StructLayout(LayoutKind.Explicit)] struct FI { [FieldOffset(0)] public float f; [FieldOffset(0)] public int i; }   // a float's bits, no allocation
  static long NativeTransform(long managed, byte[] s) { string why; return NativeTransform(managed, s, out why); }
  static long NativeTransform(long managed, byte[] s, out string why) {   // why: the check that failed (probe only)
    why = null;
    MemReadInto(managed + L("uobj_cachedPtr"), s, 8); long nat = P(s, 0);
    if (nat == 0) { why = "m_CachedPtr is 0"; return 0; }
    MemReadInto(nat + L("ncomp_managed"), s, 8); long back = P(s, 0);   // the managed back-reference (its slot)
    if (back != 0 && (back & 1) == 0) {
      MemReadInto(back, s, 8);
      if (P(s, 0) != managed) { why = "native back-reference is not the managed object"; return 0; }
    }
    MemReadInto(nat + L("ncomp_gameObject"), s, 8); long go = P(s, 0);
    if (go == 0) { why = "native GameObject is 0"; return 0; }
    MemReadInto(go + L("ngo_components"), s, 8); long arr = P(s, 0);
    if (arr == 0) { why = "component array is 0"; return 0; }
    MemReadInto(arr + L("ngo_comp0_ptr"), s, 8); long tf = P(s, 0);
    if (tf == 0) { why = "first component is 0"; return 0; }
    MemReadInto(tf + L("ncomp_gameObject"), s, 8);
    if (P(s, 0) != go) { why = "first component's GameObject differs (not the Transform?)"; return 0; }
    return tf;
  }
  // the world position of a native Transform into xyz[0..2]; false (NaN) when it cannot be read. s: >= 64 bytes.
  static int[] NOff;   // the native offsets, looked up once per layout (WorldPos runs for every changed ball every frame)
  static Dictionary<string, object> NOffOf;
  static bool WorldPos(long tf, byte[] s, float[] xyz) {
    xyz[0] = xyz[1] = xyz[2] = float.NaN;
    if (tf == 0) return false;
    if (NOffOf != MemL) {
      NOff = new int[] { L("ntrs_rot"), L("ntrs_scale"), L("ntrs_size"), L("ntf_hierarchy"), L("ntf_index"), L("nth_trs"), L("nth_parents") };
      NOffOf = MemL;
    }
    int oT = NOff[0], oS = NOff[1], tsz = NOff[2];
    MemReadInto(tf + NOff[3], s, 8); long h = P(s, 0);
    MemReadInto(tf + NOff[4], s, 4); int idx = I(s, 0);
    if (h == 0 || idx < 0) return false;
    MemReadInto(h + NOff[5], s, 8); long trs = P(s, 0);
    MemReadInto(h + NOff[6], s, 8); long par = P(s, 0);
    if (trs == 0 || par == 0) return false;
    MemReadInto(trs + (long)idx * tsz, s, tsz);
    double x = F(s, 0), y = F(s, 4), z = F(s, 8);
    MemReadInto(par + 4L * idx, s, 4); int p = I(s, 0);
    for (int depth = 0; p >= 0; depth++) {
      if (depth > 64) return false;
      MemReadInto(trs + (long)p * tsz, s, tsz);
      x *= F(s, oS); y *= F(s, oS + 4); z *= F(s, oS + 8);
      double qx = F(s, oT), qy = F(s, oT + 4), qz = F(s, oT + 8), qw = F(s, oT + 12);
      // v' = v + 2w(q x v) + 2 q x (q x v)
      double cx = qy * z - qz * y, cy = qz * x - qx * z, cz = qx * y - qy * x;
      double dx = qy * cz - qz * cy, dy = qz * cx - qx * cz, dz = qx * cy - qy * cx;
      x += 2 * (qw * cx + dx); y += 2 * (qw * cy + dy); z += 2 * (qw * cz + dz);
      x += F(s, 0); y += F(s, 4); z += F(s, 8);
      MemReadInto(par + 4L * p, s, 4); p = I(s, 0);
    }
    if (double.IsNaN(x) || double.IsInfinity(x) || double.IsNaN(y) || double.IsInfinity(y) || double.IsNaN(z) || double.IsInfinity(z))
      return false;   // NaN, never Infinity, in the trace
    xyz[0] = (float)x; xyz[1] = (float)y; xyz[2] = (float)z;
    return true;
  }
  // every building's tile (BuildingInst.X, Y) and world position (its BuildingObj's Transform): "id,X,Y,wx,wy" each;
  // ties a worker's position to the town's tiles (python3 -m helper mem-probe fits the map)
  static List<string> BuildingPositions(List<long> blds) {
    var outp = new List<string>(); var s = new byte[64]; var xyz = new float[3];
    int oX = L("BuildingInst_X"), oY = L("BuildingInst_Y"), oObj = L("BuildingInst_Obj"), oId = L("BuildingInst_Id");
    foreach (var k in blds) {
      var b = MemRead(k, Math.Max(oObj + 8, oY + 4));
      long obj = P(b, oObj); long tf = 0;
      try { if (obj != 0) { Expect(obj, "BuildingObj"); tf = NativeTransform(obj, s); } } catch (Exception) { tf = 0; }
      try { WorldPos(tf, s, xyz); } catch (Exception) { xyz[0] = xyz[1] = float.NaN; }
      outp.Add(I(b, oId).ToString(System.Globalization.CultureInfo.InvariantCulture) + "," + Fs(F(b, oX)) + "," + Fs(F(b, oY)) +
               "," + Fs(xyz[0]) + "," + Fs(xyz[1]));
    }
    return outp;
  }

  static byte[] MemProbe(Dictionary<string, object> q, Dictionary<string, object> r) {
    MemOpen(q);
    var sw = Stopwatch.StartNew();
    // clock_only: the harvest clock and the frame time alone (the panel's countdown reads it twice a second in the flight:
    // helper/harvest.py _ClockFollow), not the buildings, balls and transforms
    bool clockOnly = Bool(q, "clock_only", false);
    // the native Transform chain on each manager that exists (TimeMgr is there at the main menu, BaseMgr only in the
    // town): checks the chain and its offsets even when no town is loaded
    if (!clockOnly && MemL.ContainsKey("ntf_hierarchy")) {
      var st = new List<string>(); var s0 = new byte[64]; var p0 = new float[3];
      foreach (var cls in new string[] { "TimeMgr", "BaseMgr", "BuildingMgr" }) {
        string why = null;
        try {
          long inst = Singleton(cls);
          long tf = NativeTransform(inst, s0, out why);
          if (tf != 0) { WorldPos(tf, s0, p0); why = "ok, world " + Fs(p0[0]) + "," + Fs(p0[1]) + "," + Fs(p0[2]); }
        } catch (Exception e) { why = e.Message; }
        st.Add(cls + ": " + why);
      }
      r["manager_transforms"] = st;
    }
    long bmgr, tmgr = Singleton("TimeMgr");
    try { bmgr = Singleton("BaseMgr"); } catch (Exception e) { r["town"] = "not loaded: " + e.Message; return null; }
    var bb = MemRead(bmgr, 0x100); var tb = MemRead(tmgr, 0x80);
    r["base_state"] = I(bb, L("BaseMgr_CurState")); r["remaining_secs"] = F(bb, L("BaseMgr_RemainingHarvestSecs"));
    r["game_time"] = F(tb, L("TimeMgr_gameTime")); r["game_dt"] = F(tb, L("TimeMgr_gameDeltaTime"));
    r["game_fixed_dt"] = F(tb, L("TimeMgr_gameFixedDeltaTime"));
    if (MemL.ContainsKey("TimeMgr_physicsTime")) r["physics_time_bits"] = I(tb, L("TimeMgr_physicsTime"));
    // the harvest's own counters (ResourcesGathered, Cost.Num int[5]: gold, wheat, wood, stone, gem), as the trace's F
    // lines read them: reset at the launch, so the load's idle earnings are not in them (helper/harvest.py
    // _read_counter, at the summary's Cool click)
    // never in the way of the clock: a failed read leaves "gathered" out and says why
    if (MemL.ContainsKey("BaseMgr_ResourcesGathered") && MemL.ContainsKey("Cost_Num")) {
      try {
        var gath = new List<int>();
        long cost = P(bb, L("BaseMgr_ResourcesGathered"));
        if (cost != 0) {
          long arr = P(MemRead(cost + L("Cost_Num"), 8), 0);
          if (arr != 0) {
            int ng = Math.Min(8, I(MemRead(arr + L("arr_len"), 4), 0));
            if (ng > 0) { var gb = MemRead(arr + L("arr_items"), 4 * ng); for (int i = 0; i < ng; i++) gath.Add(I(gb, 4 * i)); }
          }
        }
        r["gathered"] = gath;
      } catch (Exception e) { r["gathered_why"] = e.Message; }
    }
    if (clockOnly) { r["read_ms"] = sw.Elapsed.TotalMilliseconds; return null; }
    long balls = P(bb, L("BaseMgr_ActiveBalls"));
    var bls = balls == 0 ? new long[0] : ListItems(balls, "BallObj");
    r["balls"] = bls.Length;
    var blds = AllBuildings(); r["buildings"] = blds.Count;
    var ids = new List<int>();
    foreach (var x in blds) ids.Add(I(MemRead(x + L("BuildingInst_Id"), 4), 0));
    ids.Sort(); r["building_ids"] = ids;
    // each building as the game holds it, "id,type,upgradeLvl,state" (a purchase's check after the game loads the save)
    var info = new List<string>();
    int kSz = L("BuildingInst_size");
    foreach (var x in blds) {
      var bx = MemRead(x, kSz);
      info.Add(I(bx, L("BuildingInst_Id")) + "," + I(bx, L("BuildingInst_Type")) + "," + I(bx, L("BuildingInst_UpgradeLvl"))
               + "," + I(bx, L("BuildingInst_CurState")));
    }
    r["building_info"] = info;
    r["read_ms"] = sw.Elapsed.TotalMilliseconds;
    if (MemL.ContainsKey("ntf_hierarchy")) {   // positions (a layout without the native offsets: an older helper)
      var sw2 = Stopwatch.StartNew();
      r["building_positions"] = BuildingPositions(blds);
      var bp = new List<string>(); var s = new byte[64]; var xyz = new float[3];
      foreach (var b in bls) {
        if (b == 0) continue;
        long tf = 0; try { tf = NativeTransform(b, s); WorldPos(tf, s, xyz); } catch (Exception) { xyz[0] = xyz[1] = float.NaN; }
        bp.Add("0x" + b.ToString("X") + "," + Fs(xyz[0]) + "," + Fs(xyz[1]));
      }
      r["ball_positions"] = bp;
      // the first building's and ball's chain, step by step, for a probe that finds no positions
      var diag = new List<string>();
      if (blds.Count > 0) {
        string why = "BuildingInst.Obj is 0";
        try {
          long obj = P(MemRead(blds[0], L("BuildingInst_Obj") + 8), L("BuildingInst_Obj"));
          if (obj != 0) NativeTransform(obj, s, out why);
        } catch (Exception e) { why = e.Message; }
        diag.Add("building: " + (why ?? "ok"));
      }
      foreach (var b in bls) {
        if (b == 0) continue;
        string why; try { NativeTransform(b, s, out why); } catch (Exception e) { why = e.Message; }
        diag.Add("ball: " + (why ?? "ok")); break;
      }
      r["position_checks"] = diag;
      r["positions_ms"] = sw2.Elapsed.TotalMilliseconds;
    }
    r["classes"] = new string[] { "BaseMgr", "BuildingMgr", "TimeMgr", "BuildingInst" };
    return null;
  }

  // ---- the aim the game will launch with (helper/aimread.py): read-only like the trace, in every helper (4 Dec).
  // BaseMgr.I.BPlayer (checked to be a BasePlayer) -> _lastAimDir, what LaunchWorkers launches with and writes into
  // LastHarvestAim, and _mousePos, the cursor's world position that aim was made from: in kMouseKeyboard
  // BasePlayer.MyUpdate sets both every frame of kAimWorkers (4). Waits until `frames` of the game's own frames in a row
  // since the call began showed the same aim, so what it returns is settled; answers the raw float bits.
  static long AimMgr, AimPl;   // BaseMgr and its BasePlayer, as the last mem_aim checked them
  static byte[] MemAim(Dictionary<string, object> q, Dictionary<string, object> r) {
    AimMgr = AimPl = 0;
    MemOpen(q);
    long bmgr = Singleton("BaseMgr"), tmgr = Singleton("TimeMgr");
    long pl = Ptr(bmgr + L("BaseMgr_BPlayer"));
    if (pl == 0) throw new Exception("BaseMgr.BPlayer is null (the town not loaded?)");
    Expect(pl, "BasePlayer");
    int oMouse = L("BasePlayer_mousePos"), oAim = L("BasePlayer_lastAimDir"), oTime = L("TimeMgr_gameTime"), oState = L("BaseMgr_CurState");
    int want = Math.Min(60, Math.Max(1, Int(q, "frames", 3))), tmo = Math.Min(5000, Math.Max(50, Int(q, "timeout_ms", 1500)));
    byte[] t = new byte[4], m = new byte[12], a = new byte[8], pm = null, pa = null;
    MemReadInto(tmgr + oTime, t, 4); int last = I(t, 0), seen = 0, same = 0;
    var sw = Stopwatch.StartNew();
    while (true) {
      MemReadInto(tmgr + oTime, t, 4);
      if (I(t, 0) != last) {   // a new game frame since the last look
        last = I(t, 0); seen++;
        int st = I(MemRead(bmgr + oState, 4), 0);
        if (st != 4) throw new Exception("BaseMgr.CurState is " + st + ", not kAimWorkers (4): the game is not in harvest mode");
        MemReadInto(pl + oMouse, m, 12); MemReadInto(pl + oAim, a, 8);
        bool eq = pa != null && I(a, 0) == I(pa, 0) && I(a, 4) == I(pa, 4) && I(m, 0) == I(pm, 0) && I(m, 4) == I(pm, 4) && I(m, 8) == I(pm, 8);
        same = eq ? same + 1 : 1;
        pa = (byte[])a.Clone(); pm = (byte[])m.Clone();
        if (same >= want) break;
      }
      if (sw.ElapsedMilliseconds > tmo)
        throw new Exception("the game's aim did not settle in " + tmo + " ms (" + seen + " frames seen, the same aim in the last " + same + " of " + want + ")");
      Thread.Sleep(1);
    }
    if (Ptr(bmgr + L("BaseMgr_BPlayer")) != pl) throw new Exception("BaseMgr.BPlayer changed while it was read");
    float ax = F(pa, 0), ay = F(pa, 4);
    double len = Math.Sqrt((double)ax * ax + (double)ay * ay);
    if (!(Math.Abs(len - 1) <= 1e-3)) throw new Exception("_lastAimDir (" + Fs(ax) + ", " + Fs(ay) + ") is not a direction: the layout does not fit this game");
    r["aim_bits"] = new int[] { I(pa, 0), I(pa, 4) };
    r["aim"] = Fs(ax) + "," + Fs(ay);
    r["angle_deg"] = Math.Atan2(ay, ax) * 180 / Math.PI;
    r["mouse_bits"] = new int[] { I(pm, 0), I(pm, 4), I(pm, 8) };
    // the launcher's world position (BasePlayer's Transform), from which the game aims; absent when it cannot be read
    if (MemL.ContainsKey("ntf_hierarchy")) {
      var s = new byte[64]; var xyz = new float[3]; string why = null;
      try { if (WorldPos(NativeTransform(pl, s, out why), s, xyz)) r["launcher"] = new double[] { xyz[0], xyz[1], xyz[2] }; }
      catch (Exception e) { why = e.Message; }
      if (why != null) r["launcher_why"] = why;
    }
    var og = Origin(); POINT c; GetCursorPos(out c);
    r["cursor"] = new int[] { c.X - og.X, c.Y - og.Y };   // as the steps' answer gives it: window pixels in client mode
    r["frames"] = seen; r["waited_ms"] = sw.Elapsed.TotalMilliseconds; r["game_time"] = F(t, 0);
    AimMgr = bmgr; AimPl = pl;
    return null;
  }
  // null when the game (as the last mem_aim found it) still aims with these bits in harvest mode, else why not. Reads
  // only addresses mem_aim checked, and no class names: the trace's threads may be using those.
  static string AimIs(int bx, int by) {
    try {
      if (MemH == IntPtr.Zero || AimPl == 0) return "the aim was not read before";
      int st = I(MemRead(AimMgr + L("BaseMgr_CurState"), 4), 0);
      if (st != 4) return "the game left harvest mode (state " + st + ")";
      if (Ptr(AimMgr + L("BaseMgr_BPlayer")) != AimPl) return "another BasePlayer";
      var a = MemRead(AimPl + L("BasePlayer_lastAimDir"), 8);
      if (I(a, 0) != bx || I(a, 4) != by) return "to " + Fs(F(a, 0)) + " " + Fs(F(a, 4));
      return null;
    } catch (Exception e) { return "unreadable: " + e.Message; }
  }

  static byte[] MemTraceStart(Dictionary<string, object> q, Dictionary<string, object> r) {
    if (MemCur != null && MemCur.Alive()) throw new Exception(MemCur.Stop ? "the last trace's threads are still ending" : "already tracing");
    MemOpen(q);
    long bmgr = Singleton("BaseMgr"), tmgr = Singleton("TimeMgr");
    var blds = AllBuildings();
    // at most 30 minutes: the records keep time as int microseconds
    int maxMs = Math.Min(1800, Math.Max(1, Int(q, "max_secs", 180))) * 1000;
    var run = new MemRun(maxMs); run.T0 = Now();
    // v2: B lines end with the worker's world position (x, y); P lines: every building's tile and world position
    bool pos = MemL.ContainsKey("ntf_hierarchy");
    var head = new StringBuilder("# bxp mem trace " + (pos ? "v2" : "v1") + " t0_unix_ms=" +
                                 run.T0.ToString("R", System.Globalization.CultureInfo.InvariantCulture) + "\n");
    if (pos) foreach (var ln in BuildingPositions(blds)) head.Append("P,").Append(ln).Append('\n');
    // the random generator's state (read only): R lines from the frame reader whenever it changed
    long rng = RngFind();
    if (rng != 0) { run.RngOn(rng, maxMs); head.Append("# rng xorshift128\n"); }
    else head.Append("# rng none: ").Append((RngWhy ?? "?").Replace("\n", " ")).Append('\n');
    r["rng"] = rng != 0; if (rng == 0) r["rng_why"] = RngWhy;
    run.Head = head.ToString(); run.Pos = pos;
    MemCur = run;
    run.T = new Thread(delegate() {
      try { MemLoop(run, bmgr, tmgr, blds, maxMs); } catch (Exception e) { run.Err = e.GetType().Name + ": " + e.Message; Log("mem trace: " + e); }
    });
    run.T.IsBackground = true; run.T.Priority = ThreadPriority.BelowNormal; run.T.Start();
    // the frame reader: TimeMgr only (0x80 bytes), every ~1 ms, so every frame's time and dt is recorded even when a
    // full sample takes longer than a frame (the F lines skip ~0.5 % of frames)
    run.FT = new Thread(delegate() {
      try { MemFrameLoop(run, tmgr, maxMs); }
      catch (Exception e) { lock (run.FErrs) run.FErrs.Add("E,frames," + e.Message.Replace(",", ";").Replace("\n", " ")); }
    });
    run.FT.IsBackground = true; run.FT.Priority = ThreadPriority.BelowNormal; run.FT.Start();
    r["buildings"] = blds.Count; r["t0_unix_ms"] = run.T0; r["max_secs"] = maxMs / 1000;
    return null;
  }

  // One sample per game frame: wait until TimeMgr._gameTime moves, read everything, then read _gameTime again; a sample
  // during which the frame moved on is marked torn (T line) and the next one is taken at once. Lines (CSV):
  //   F,ms,gameTime,gameDt,fixedDt,baseState,remainingSecs,nBalls[,gathered gold..gem]   a frame
  //   B,ms,gameTime,ball,char,state,numBounces,numWall,speed,aimX,aimY,lastHitCol,speedMult[,x,y]   a ball that changed
  //   K,ms,gameTime,id,type,bouncesThisHarvest,upgradePts,upgradeLvl,state,held0..4   a building that changed
  // (numWall and lastHitCol stay 0 in a harvest: only the battle's BallMgr.MoveBall sets them, BaseMgr.MoveBalls does
  // not; x, y: the worker's world position when the line is written, read from its native Transform, not a change key)
  // Records in MemRun.Rec (ints; floats as their bits, a ball's key floats with -0 as 0 and one NaN (Fk), pointers as two
  // ints, ms as microseconds since T0; ~8 M ints last well past a 3-minute harvest, buffer_full says when not):
  //   1 F: us gt dt fdt state rem nBalls ng g[ng]      2 B: us gt ballLo ballHi char + 9 key ints + x y
  //   3 K: us gt id type + 10 key ints (bounces pts lvl state nHeld held0..4)   4 T: gt gt2   5 E: index in Errs
  const int MaxBalls = 4096;
  static void MemLoop(MemRun run, long bmgr, long tmgr, List<long> blds, int maxMs) {
    var sw = Stopwatch.StartNew();
    int oTime = L("TimeMgr_gameTime"), oDt = L("TimeMgr_gameDeltaTime"), oFdt = L("TimeMgr_gameFixedDeltaTime");
    int oState = L("BaseMgr_CurState"), oRem = L("BaseMgr_RemainingHarvestSecs"), oBalls = L("BaseMgr_ActiveBalls"), oGath = L("BaseMgr_ResourcesGathered");
    int bN = L("BallObj_size");
    int oBState = L("BallObj_CurState"), oSpeed = L("BallObj_Speed"), oAim = L("BallObj_AimDir"), oNB = L("BallObj_NumBounces"),
        oNW = L("BallObj_NumWallBounces"), oHit = L("BallObj_LastHitCol"), oW = L("BallObj_WInst"), oSM = L("BallObj_SpeedMult");
    int oCT = L("CharMetaInst_Type");
    int kN = L("BuildingInst_size"), oId = L("BuildingInst_Id"), oTy = L("BuildingInst_Type"), oPts = L("BuildingInst_UpgradePts"),
        oLvl = L("BuildingInst_UpgradeLvl"), oNbh = L("BuildingInst_NumBouncesThisHarvest"), oKs = L("BuildingInst_CurState"),
        oHeld = L("BuildingInst_HeldResources");
    int oLsz = L("list_size"), oLit = L("list_items"), oArr = L("arr_items"), oAlen = L("arr_len"), oCN = L("Cost_Num");
    int nk = blds.Count;
    // every buffer is made here, once
    byte[] tb = new byte[0x80], bb = new byte[0x100], ob = new byte[Math.Max(bN, kN)], sm = new byte[64], lb = new byte[8 * MaxBalls];
    long[] bl = new long[MaxBalls];
    var slotOf = new Dictionary<long, int>(); int slots = 0;   // a ball's slot (its last key, its character)
    int[] lastB = new int[256 * 9], chOf = new int[256]; bool[] hasB = new bool[256];   // grown when full
    long[] tfOf = new long[256];   // each ball's native Transform (0: none or not checked out)
    byte[] ps = new byte[64]; float[] xyz = new float[3]; bool pos = run.Pos;
    int[] lastK = new int[Math.Max(1, nk) * 10]; bool[] hasK = new bool[Math.Max(1, nk)];
    long[] heldArr = new long[Math.Max(1, nk)]; bool[] heldSet = new bool[Math.Max(1, nk)];
    int[] pend = new int[2 * MaxBalls], pendK = new int[2 * Math.Max(1, nk)];
    int[] R = run.Rec;
    int worst = 32 + 17 * MaxBalls + 15 * nk;   // the most one sample can write
    float lastT = float.NaN;
    int errs = 0;
    while (!run.Stop && sw.ElapsedMilliseconds < maxMs) {
      MemReadInto(tmgr, tb, 0x80);
      float gt = F(tb, oTime);
      if (gt == lastT) { Thread.Sleep(0); continue; }
      int n0 = run.RecN;
      if (n0 + worst + 2 > R.Length) { run.Full = 1; break; }   // ~8 M ints: far beyond a 3-minute harvest
      int n = n0, np = 0, npk = 0, gtb = I(tb, oTime);
      try {
      int us = (int)Math.Round((Now() - run.T0) * 1000);
      MemReadInto(bmgr, bb, 0x100);
      long balls = P(bb, oBalls);
      int nbl = 0;
      if (balls != 0) {
        MemReadInto(balls + oLsz, sm, 4); nbl = I(sm, 0);
        if (nbl < 0 || nbl > MaxBalls) throw new Exception("list size " + nbl);
        if (nbl > 0) {
          MemReadInto(balls + oLit, sm, 8); long arr = P(sm, 0);
          MemReadInto(arr + oArr, lb, 8 * nbl);
          for (int i = 0; i < nbl; i++) bl[i] = P(lb, 8 * i);
        }
      }
      R[n++] = 1; R[n++] = us; R[n++] = gtb; R[n++] = I(tb, oDt); R[n++] = I(tb, oFdt); R[n++] = I(bb, oState); R[n++] = I(bb, oRem);
      R[n++] = nbl;
      int ng = 0; long cost = P(bb, oGath);   // ResourcesGathered (Cost.Num, int[5])
      if (cost != 0) {
        MemReadInto(cost + oCN, sm, 8); long arr = P(sm, 0);
        if (arr != 0) {
          MemReadInto(arr + oAlen, sm, 4); ng = Math.Min(8, I(sm, 0));
          if (ng > 0) { MemReadInto(arr + oArr, sm, 4 * ng); } else ng = 0;
        }
      }
      R[n++] = ng; for (int i = 0; i < ng; i++) R[n++] = I(sm, 4 * i);
      for (int i = 0; i < nbl; i++) {
        long ball = bl[i];
        if (ball == 0) continue;
        int slot;
        if (!slotOf.TryGetValue(ball, out slot)) {   // a ball first seen (allocates, once per ball)
          Expect(ball, "BallObj");
          if (slots == chOf.Length) {   // more distinct balls than slots (the game pools them: rare)
            Array.Resize(ref lastB, lastB.Length * 2); Array.Resize(ref chOf, chOf.Length * 2); Array.Resize(ref hasB, hasB.Length * 2);
            Array.Resize(ref tfOf, tfOf.Length * 2);
          }
          MemReadInto(ball, ob, bN); long w = P(ob, oW); int ch = -1;
          if (w != 0) { MemReadInto(w + oCT, sm, 4); ch = I(sm, 0); }
          slot = slots++; chOf[slot] = ch; slotOf[ball] = slot;
          if (pos) { try { tfOf[slot] = NativeTransform(ball, ps); } catch (Exception) { tfOf[slot] = 0; } }
        }
        MemReadInto(ball, ob, bN);
        long hit = P(ob, oHit);
        int k0 = I(ob, oBState), k1 = I(ob, oNB), k2 = I(ob, oNW), k3 = Fk(I(ob, oSpeed)), k4 = Fk(I(ob, oAim)),
            k5 = Fk(I(ob, oAim + 4)), k6 = (int)hit, k7 = (int)(hit >> 32), k8 = Fk(I(ob, oSM));
        int q = slot * 9;
        if (!hasB[slot] || lastB[q] != k0 || lastB[q + 1] != k1 || lastB[q + 2] != k2 || lastB[q + 3] != k3 || lastB[q + 4] != k4 ||
            lastB[q + 5] != k5 || lastB[q + 6] != k6 || lastB[q + 7] != k7 || lastB[q + 8] != k8) {
          R[n++] = 2; R[n++] = us; R[n++] = gtb; R[n++] = (int)ball; R[n++] = (int)(ball >> 32); R[n++] = chOf[slot];
          // change keys are remembered only once the whole sample is in: a sample that fails partway must not swallow
          // the changes it had already seen (the next sample records them again)
          pend[np++] = slot; pend[np++] = n;
          R[n++] = k0; R[n++] = k1; R[n++] = k2; R[n++] = k3; R[n++] = k4; R[n++] = k5; R[n++] = k6; R[n++] = k7; R[n++] = k8;
          if (pos) {
            try { WorldPos(tfOf[slot], ps, xyz); } catch (Exception) { xyz[0] = xyz[1] = float.NaN; }
            FI fi; fi.i = 0; fi.f = xyz[0]; R[n++] = fi.i; fi.f = xyz[1]; R[n++] = fi.i;
          }
        }
      }
      for (int i = 0; i < nk; i++) {
        long k = blds[i];
        MemReadInto(k, ob, kN);
        if (!heldSet[i]) {
          long held = P(ob, oHeld); long arr = 0;
          if (held != 0) { MemReadInto(held + oCN, sm, 8); arr = P(sm, 0); }
          heldArr[i] = arr; heldSet[i] = true;
        }
        int nh = 0;
        if (heldArr[i] != 0) { MemReadInto(heldArr[i] + oArr, sm, 20); nh = 5; }
        int q = i * 10;
        bool same = hasK[i] && lastK[q] == I(ob, oNbh) && lastK[q + 1] == I(ob, oPts) && lastK[q + 2] == I(ob, oLvl) &&
                    lastK[q + 3] == I(ob, oKs) && lastK[q + 4] == nh;
        for (int j = 0; j < nh && same; j++) same = lastK[q + 5 + j] == I(sm, 4 * j);
        if (!same) {
          R[n++] = 3; R[n++] = us; R[n++] = gtb; R[n++] = I(ob, oId); R[n++] = I(ob, oTy);
          pendK[npk++] = i; pendK[npk++] = n;
          R[n++] = I(ob, oNbh); R[n++] = I(ob, oPts); R[n++] = I(ob, oLvl); R[n++] = I(ob, oKs); R[n++] = nh;
          for (int j = 0; j < 5; j++) R[n++] = j < nh ? I(sm, 4 * j) : 0;
        }
      }
      MemReadInto(tmgr + oTime, sm, 4);
      int gt2 = I(sm, 0);
      if (gt2 != gtb) { run.Torn++; R[n++] = 4; R[n++] = gtb; R[n++] = gt2; }
      Volatile.Write(ref run.RecN, n);   // the sample is in
      for (int j = 0; j < np; j += 2) { Array.Copy(R, pend[j + 1], lastB, pend[j] * 9, 9); hasB[pend[j]] = true; }
      for (int j = 0; j < npk; j += 2) { Array.Copy(R, pendK[j + 1], lastK, pendK[j] * 10, 10); hasK[pendK[j]] = true; }
      run.Samples++;
      } catch (Exception e) {
        // a worker removed between reading the list and reading it, a building replaced: this sample is lost (E
        // record, its partial records dropped), the trace goes on; after 2000 failed samples it gives up (the layout
        // is wrong for this game build)
        errs++;
        if (errs <= 50) {
          int ix; lock (run.Errs) { ix = run.Errs.Count; run.Errs.Add("E," + Fs(gt) + "," + e.Message.Replace(",", ";").Replace("\n", " ")); }
          R[n0] = 5; R[n0 + 1] = ix; Volatile.Write(ref run.RecN, n0 + 2);
        }
        if (errs >= 2000) throw;
      }
      lastT = gt;
    }
  }

  static void MemFrameLoop(MemRun run, long tmgr, int maxMs) {
    var sw = Stopwatch.StartNew();
    int oTime = L("TimeMgr_gameTime"), oDt = L("TimeMgr_gameDeltaTime"), oFdt = L("TimeMgr_gameFixedDeltaTime");
    float lastT = float.NaN; int errs = 0;
    byte[] tb = new byte[0x80]; int[] D = run.DRec;
    byte[] rb = new byte[16]; int[] RR = run.RRec; long rngAt = run.RngAt; int rx = 0, ry = 0, rz = 0, rw = 0; bool rHas = false;
    IntPtr timer = IntPtr.Zero; bool period = false;
    var latency = System.Runtime.GCSettings.LatencyMode;
    try {
      timeBeginPeriod(1); period = true;
      timer = CreateWaitableTimerExW(IntPtr.Zero, null, 0x2 /* HIGH_RESOLUTION */, 0x1F0003 /* TIMER_ALL_ACCESS */);
      run.FrameTimer = timer != IntPtr.Zero ? "high-resolution 0.5 ms" : "Sleep(1)";
      // fewer blocking full collections in this process while it traces; the D records carry the GC counts, so a gap
      // in both readers can be matched to a collection (neither reader allocates per sample now)
      System.Runtime.GCSettings.LatencyMode = System.Runtime.GCLatencyMode.SustainedLowLatency;
      while (!run.Stop && sw.ElapsedMilliseconds < maxMs) {
        try {
          MemReadInto(tmgr, tb, 0x80);
          float gt = F(tb, oTime);
          if (gt != lastT) {
            int n = run.DRecN;
            if (n + 7 > D.Length) { run.FramesFull = 1; break; }   // sized for 1200 frames a second
            D[n] = (int)Math.Round((Now() - run.T0) * 1000); D[n + 1] = I(tb, oTime); D[n + 2] = I(tb, oDt); D[n + 3] = I(tb, oFdt);
            D[n + 4] = GC.CollectionCount(0); D[n + 5] = GC.CollectionCount(1); D[n + 6] = GC.CollectionCount(2);
            Volatile.Write(ref run.DRecN, n + 7);
            Interlocked.Increment(ref run.Frames); lastT = gt;
          }
          if (rngAt != 0) {   // R: us, gameTime (read before the state), x, y, z, w, whenever the state changed
            MemReadInto(rngAt, rb, 16);
            int a = I(rb, 0), b = I(rb, 4), c = I(rb, 8), d = I(rb, 12);
            if (!rHas || a != rx || b != ry || c != rz || d != rw) {
              int m = run.RRecN;
              if (m + 6 > RR.Length) { run.RngFull = 1; rngAt = 0; }
              else {
                RR[m] = (int)Math.Round((Now() - run.T0) * 1000); RR[m + 1] = I(tb, oTime); RR[m + 2] = a; RR[m + 3] = b; RR[m + 4] = c; RR[m + 5] = d;
                Volatile.Write(ref run.RRecN, m + 6);
                rx = a; ry = b; rz = c; rw = d; rHas = true;
              }
            }
          }
        } catch (Exception) { if (++errs >= 4000) throw; }   // ~2 s of failed reads at ~0.5 ms
        if (timer != IntPtr.Zero) {
          long due = -5000;   // 0.5 ms, relative, in 100 ns units
          if (SetWaitableTimer(timer, ref due, 0, IntPtr.Zero, IntPtr.Zero, false)) WaitForSingleObject(timer, 5);
          else Thread.Sleep(1);
        } else Thread.Sleep(1);
      }
    } finally {
      if (period) timeEndPeriod(1);
      if (timer != IntPtr.Zero) CloseHandle(timer);
      System.Runtime.GCSettings.LatencyMode = latency;
    }
  }

  // The trace as text (CSV lines, as before the records: F/B/K/T/E from the sample thread, then D and E,frames):
  //   F,ms,gameTime,gameDt,fixedDt,baseState,remainingSecs,nBalls[,gathered gold..gem]   a frame
  //   B,ms,gameTime,ball,char,state,numBounces,numWall,speed,aimX,aimY,lastHitCol,speedMult[,x,y]   a ball that changed
  //   K,ms,gameTime,id,type,bouncesThisHarvest,upgradePts,upgradeLvl,state,held0..4   a building that changed
  //   P,id,tileX,tileY,worldX,worldY   a building's place (v2, in the head)
  //   T,gameTime,gameTime after   a torn sample      D,ms,gameTime,gameDt,fixedDt,gc0,gc1,gc2   the frame reader
  static string MemText(MemRun run) {
    var ic = System.Globalization.CultureInfo.InvariantCulture;
    var sb = new StringBuilder(run.Head);
    int[] R = run.Rec; int n = Volatile.Read(ref run.RecN);
    string[] errs; lock (run.Errs) errs = run.Errs.ToArray();
    int i = 0;
    while (i < n) {
      int tag = R[i];
      if (tag == 1) {
        int ng = R[i + 8];
        sb.Append("F,").Append(Ms(R[i + 1])).Append(',').Append(Fb(R[i + 2])).Append(',').Append(Fb(R[i + 3])).Append(',')
          .Append(Fb(R[i + 4])).Append(',').Append(R[i + 5].ToString(ic)).Append(',').Append(Fb(R[i + 6])).Append(',')
          .Append(R[i + 7].ToString(ic));
        for (int j = 0; j < ng; j++) sb.Append(',').Append(R[i + 9 + j].ToString(ic));
        sb.Append('\n'); i += 9 + ng;
      } else if (tag == 2) {
        long ball = (uint)R[i + 3] | ((long)R[i + 4] << 32), hit = (uint)R[i + 12] | ((long)R[i + 13] << 32);
        sb.Append("B,").Append(Ms(R[i + 1])).Append(',').Append(Fb(R[i + 2])).Append(",0x").Append(ball.ToString("X")).Append(',')
          .Append(R[i + 5].ToString(ic)).Append(',').Append(R[i + 6].ToString(ic)).Append(',').Append(R[i + 7].ToString(ic)).Append(',')
          .Append(R[i + 8].ToString(ic)).Append(',').Append(Fb(R[i + 9])).Append(',').Append(Fb(R[i + 10])).Append(',')
          .Append(Fb(R[i + 11])).Append(",0x").Append(hit.ToString("X")).Append(',').Append(Fb(R[i + 14]));
        i += 15;
        if (run.Pos) { sb.Append(',').Append(Fb(R[i])).Append(',').Append(Fb(R[i + 1])); i += 2; }
        sb.Append('\n');
      } else if (tag == 3) {
        sb.Append("K,").Append(Ms(R[i + 1])).Append(',').Append(Fb(R[i + 2]));
        for (int j = 3; j <= 8; j++) sb.Append(',').Append(R[i + j].ToString(ic));
        for (int j = 0; j < R[i + 9]; j++) sb.Append(',').Append(R[i + 10 + j].ToString(ic));
        sb.Append('\n'); i += 15;
      } else if (tag == 4) {
        sb.Append("T,").Append(Fb(R[i + 1])).Append(',').Append(Fb(R[i + 2])).Append('\n'); i += 3;
      } else if (tag == 5) {
        sb.Append(R[i + 1] < errs.Length ? errs[R[i + 1]] : "E,?").Append('\n'); i += 2;
      } else { sb.Append("E,records,unknown tag ").Append(tag.ToString(ic)).Append('\n'); break; }
    }
    int[] D = run.DRec; int dn = Volatile.Read(ref run.DRecN);
    for (int k = 0; k + 7 <= dn; k += 7)
      sb.Append("D,").Append(Ms(D[k])).Append(',').Append(Fb(D[k + 1])).Append(',').Append(Fb(D[k + 2])).Append(',').Append(Fb(D[k + 3]))
        .Append(',').Append(D[k + 4].ToString(ic)).Append(',').Append(D[k + 5].ToString(ic)).Append(',').Append(D[k + 6].ToString(ic)).Append('\n');
    int[] RR = run.RRec; int rn = RR == null ? 0 : Volatile.Read(ref run.RRecN);
    for (int k = 0; k + 6 <= rn; k += 6)
      sb.Append("R,").Append(Ms(RR[k])).Append(',').Append(Fb(RR[k + 1])).Append(',').Append(Hex8(RR[k + 2])).Append(',').Append(Hex8(RR[k + 3]))
        .Append(',').Append(Hex8(RR[k + 4])).Append(',').Append(Hex8(RR[k + 5])).Append('\n');
    lock (run.FErrs) foreach (var e in run.FErrs) sb.Append(e).Append('\n');
    return sb.ToString();
  }
  // a float's bits as a change key: -0 as 0 and every NaN as one, as their text (Fs) shows them
  static int Fk(int bits) {
    if (bits == unchecked((int)0x80000000)) return 0;
    return (bits & 0x7F800000) == 0x7F800000 && (bits & 0x7FFFFF) != 0 ? 0x7FC00000 : bits;
  }
  static string Ms(int us) { return (us / 1000.0).ToString("0.###", System.Globalization.CultureInfo.InvariantCulture); }
  static string Fb(int bits) { return Fs(BitConverter.ToSingle(BitConverter.GetBytes(bits), 0)); }

  static byte[] MemTraceStop(Dictionary<string, object> q, Dictionary<string, object> r) {
    var run = MemCur;
    if (run == null || run.Taken) throw new Exception("not tracing");
    run.Stop = true;
    if (run.T != null) run.T.Join(5000);
    if (run.FT != null) run.FT.Join(5000);
    run.Taken = true;
    r["frame_lines"] = Interlocked.Read(ref run.Frames); r["frame_timer"] = run.FrameTimer;
    r["samples"] = Interlocked.Read(ref run.Samples); r["torn"] = Interlocked.Read(ref run.Torn); r["error"] = run.Err;
    r["t0_unix_ms"] = run.T0; r["stop_unix_ms"] = Now(); r["buffer_full"] = Interlocked.Read(ref run.Full) != 0;
    r["frame_buffer_full"] = Interlocked.Read(ref run.FramesFull) != 0;
    r["rng_lines"] = run.RRec == null ? 0 : Volatile.Read(ref run.RRecN) / 6; r["rng_buffer_full"] = Interlocked.Read(ref run.RngFull) != 0;
    string s = MemText(run);
    if (!run.Alive()) { run.Rec = null; run.DRec = null; run.RRec = null; }   // the buffers (~38 MB at 180 s, up to ~92 MB) once both threads ended
    return Encoding.UTF8.GetBytes(s);
  }

  // ----------------------------------------------------------------------- the counter after the clock (read only)
  // The harvest's counter (BaseMgr.ResourcesGathered, as the clock probe reads it) followed from the frame the harvest
  // clock reads 0: every change with its game time. The units the workers took last still fly to the store then (gaps
  // under 0.83 game s until at most +2.9 s in 76 traced harvests); what the town's idle harvesters send lands later, after
  // a longer gap (8 Dec 05:02: the Lumberyard's 38 wood at +8.1 s), and the forecast does not hold it. So the harvest's
  // number is the counter at its first standstill of steady_s game seconds after the clock ran out ("settled"), and what
  // lands after that is reported apart (helper/harvest.py _read_counter). op counter_follow, action start / get / stop.
  // The thread sleeps between reads (Sleep(1): 1 to 15 ms, a frame or two at a fixed frame time), so it holds no core.
  class CfRun {
    public volatile bool Stop; public Thread T; public readonly object Lk = new object();
    public string Err; public long Reads; public int State = -1; public float Rem = float.NaN;
    public bool Armed, Ended; public float EndGt, LastGt, NowGt, SettledAt; public int[] AtEnd, Last, Settled;
    public List<object> Changes = new List<object>(); public bool ChangesFull;
  }
  static CfRun CfCur;
  const int CfMaxChanges = 600;
  static int[] CfCounter(long bmgr, byte[] bb, int oGath, int oNum, int oLen, int oItems) {
    long cost = P(bb, oGath); if (cost == 0) return null;
    long arr = P(MemRead(cost + oNum, 8), 0); if (arr == 0) return null;
    int ng = I(MemRead(arr + oLen, 4), 0); if (ng < 1 || ng > 8) return null;
    var gb = MemRead(arr + oItems, 4 * ng); var g = new int[ng];
    for (int i = 0; i < ng; i++) { g[i] = I(gb, 4 * i); if (g[i] < 0) return null; }
    return g;
  }
  static bool CfSame(int[] a, int[] b) {
    if (a == null || b == null || a.Length != b.Length) return false;
    for (int i = 0; i < a.Length; i++) if (a[i] != b[i]) return false;
    return true;
  }
  static void CfLoop(CfRun run, long bmgr, long tmgr, double steady, int maxMs) {
    int oState = L("BaseMgr_CurState"), oRem = L("BaseMgr_RemainingHarvestSecs"), oGath = L("BaseMgr_ResourcesGathered");
    int oNum = L("Cost_Num"), oLen = L("arr_len"), oItems = L("arr_items"), oGt = L("TimeMgr_gameTime");
    var sw = Stopwatch.StartNew(); int bad = 0;
    while (!run.Stop && sw.ElapsedMilliseconds < maxMs) {
      try {
        int g0 = I(MemRead(tmgr + oGt, 4), 0);
        var bb = MemRead(bmgr, 0x100);
        int st = I(bb, oState); float rem = F(bb, oRem);
        int[] c = CfCounter(bmgr, bb, oGath, oNum, oLen, oItems);
        int g1 = I(MemRead(tmgr + oGt, 4), 0);
        if (g0 != g1) continue;                       // a frame passed during the read: again at once
        float gt = BitConverter.ToSingle(BitConverter.GetBytes(g0), 0);
        if (c == null || float.IsNaN(rem) || float.IsNaN(gt)) throw new Exception("the counter is not readable");
        bad = 0;
        lock (run.Lk) {
          run.Reads++; run.State = st; run.Rem = rem; run.NowGt = gt;
          if (!run.Ended) {
            // the clock ran out: 0 in a launched harvest (bouncing, or already its summary) whose clock this follower
            // has seen running (never a 0 left from the harvest before); before the launch it reads full
            if (rem > 0) run.Armed = true;
            else if (run.Armed && st != 4) { run.Ended = true; run.EndGt = run.LastGt = gt; run.AtEnd = c; run.Last = c; }
          } else {
            if (!CfSame(c, run.Last)) {
              if (run.Changes.Count < CfMaxChanges) {
                var row = new List<object>(); row.Add((double)(gt - run.EndGt)); foreach (int v in c) row.Add(v);
                run.Changes.Add(row);
              } else run.ChangesFull = true;
              run.Last = c; run.LastGt = gt;
            } else if (run.Settled == null && gt - run.LastGt >= steady) { run.Settled = run.Last; run.SettledAt = run.LastGt; }
          }
        }
      } catch (Exception e) {
        if (++bad >= 50) { lock (run.Lk) run.Err = e.Message; return; }
      }
      Thread.Sleep(1);
    }
  }
  static byte[] CounterFollow(Dictionary<string, object> q, Dictionary<string, object> r) {
    string action = Str(q, "action", "get");
    if (action == "start") {
      var old = CfCur; if (old != null) { old.Stop = true; if (old.T != null) old.T.Join(2000); }
      MemOpen(q);
      if (!MemL.ContainsKey("BaseMgr_ResourcesGathered") || !MemL.ContainsKey("Cost_Num")) throw new Exception("the layout has no harvest counter");
      long bmgr = Singleton("BaseMgr"), tmgr = Singleton("TimeMgr");
      double steady = Math.Min(10, Math.Max(0.2, Dbl(q, "steady_s", 1.5)));
      int maxMs = Math.Min(1800, Math.Max(1, Int(q, "max_secs", 600))) * 1000;
      var run = new CfRun(); CfCur = run;
      run.T = new Thread(delegate() {
        try { CfLoop(run, bmgr, tmgr, steady, maxMs); } catch (Exception e) { lock (run.Lk) run.Err = e.GetType().Name + ": " + e.Message; }
      });
      run.T.IsBackground = true; run.T.Start();
      r["following"] = true; r["steady_s"] = steady;
      return null;
    }
    if (action != "get" && action != "stop") throw new Exception("action must be start, get or stop");
    var cur = CfCur;
    if (cur == null) throw new Exception("not following the counter");
    if (action == "stop") { cur.Stop = true; if (cur.T != null) cur.T.Join(2000); }
    lock (cur.Lk) {
      r["following"] = cur.T != null && cur.T.IsAlive; r["reads"] = cur.Reads; r["error"] = cur.Err;
      r["state"] = cur.State; if (!float.IsNaN(cur.Rem)) r["remaining_secs"] = cur.Rem; r["ended"] = cur.Ended;
      if (cur.Ended) {
        r["end_game_time"] = cur.EndGt; r["at_end"] = cur.AtEnd; r["last"] = cur.Last;
        r["last_after_s"] = (double)(cur.LastGt - cur.EndGt); r["now_after_s"] = (double)(cur.NowGt - cur.EndGt);
        r["changes"] = new List<object>(cur.Changes); r["changes_full"] = cur.ChangesFull;
        if (cur.Settled != null) { r["settled"] = cur.Settled; r["settled_after_s"] = (double)(cur.SettledAt - cur.EndGt); }
      }
    }
    return null;
  }


  // ------------------------------------------------------------------------------------------- the random generator
  // Read only (5 Dec 00:5x): UnityEngine.Random's state, the generator the Gold Mine's roll draws from
  // (BuildingInst.GetHitByWorker -> Random.RandomRangeInt(1, bonus + 1); helper/rngread.py, notes/gold-exact.md).
  // UnityPlayer.dll keeps it as xorshift128 {x, y, z, w} (4 uint32) behind a pointer in its .data. The agent finds that
  // pointer from the generator's own code: get_value, Range(float) and the RandomRangeInt icall stub each load it with
  // a rip-relative mov, each signature matches exactly once in the module's .text, all three name the same pointer, the
  // stub jumps to the known RandomRangeInt body, and GameAssembly's Gold Mine roll is the known code (bytes at its RVA).
  // Anything else: not found, and the forecast keeps its gold range. Nothing is written.
  const string RngValueSig = "488b15????????0f57c08b42048b0ac1e10b330a89028b42088942048b420c894208c1e80b33c1c1e80833420c33c189420c25ffff7f00f3480f2ac0f30f5905????????c3";
  const string RngRangeSig = "488b15????????0f28d10f28d80f57c9f30f1005????????8b42048b0ac1e10b330a89028b42088942048b420c894208c1e80b33c1c1e80833420c33c189420c25ffff7f00f3480f2ac8f30f590d????????f30f5cc1f30f59cbf30f59c2f30f58c1c3";
  const string RngIntCoreSig = "448bd24c8bc9413bd07d358b11452bc28b4104c1e20b331189018b41088941048b410c894108c1e80b33c2c1e80833410c33c233d289410c41f7f0418d0412c3";
  const string RngIntStubSig = "448bc28bd1488b0d????????e9????????";
  // GameAssembly.dll RVA 0x4B10ED (in GetHitByWorker, type 26): GetStatBonusAmt; RandomRangeInt(1, bonus + 1)
  const long GaRollRva = 0x4B10ED; const string GaRollHex = "33d2488bcfe8590c00004533c0b9010000008d5001e8a92ff601";
  static long RngPtr; static int RngPid; static string RngWhy;

  // the state's address (0 when it cannot be confirmed; RngWhy says why), found once per game process
  static long RngFind() {
    if (MemH == IntPtr.Zero) { RngWhy = "the game is not open for reading"; return 0; }
    if (RngPid == MemPid && RngPtr != 0) return RngPtr;
    RngPtr = 0; RngPid = MemPid;
    try {
      var ga = ReadH(MemH, MemGA + GaRollRva, GaRollHex.Length / 2);
      var want = Hex(GaRollHex);
      for (int i = 0; i < want.Length; i++) if (ga[i] != want[i]) throw new Exception("GameAssembly's Gold Mine roll is not the known code (another game build)");
      var p = Process.GetProcessById(MemPid);
      long mbase = 0;
      foreach (ProcessModule m in p.Modules)
        if (string.Equals(m.ModuleName, "UnityPlayer.dll", StringComparison.OrdinalIgnoreCase)) mbase = m.BaseAddress.ToInt64();
      if (mbase == 0) throw new Exception("UnityPlayer.dll not loaded");
      var hdr = ReadH(MemH, mbase, 0x1000);
      int pe = BitConverter.ToInt32(hdr, 0x3c), nsec = BitConverter.ToUInt16(hdr, pe + 6), opt = BitConverter.ToUInt16(hdr, pe + 20);
      long tRva = 0, tSize = 0;
      for (int i = 0; i < nsec; i++) {
        int sh = pe + 24 + opt + 40 * i;
        if (Encoding.ASCII.GetString(hdr, sh, 8) == ".text\0\0\0") { tSize = BitConverter.ToUInt32(hdr, sh + 8); tRva = BitConverter.ToUInt32(hdr, sh + 12); }
      }
      if (tRva == 0) throw new Exception("UnityPlayer.dll: no .text section");
      long t0 = mbase + tRva;
      var v = SigScan(MemH, t0, tSize, RngValueSig); if (v.Count != 1) throw new Exception("Random.get_value: " + v.Count + " matches");
      var g = SigScan(MemH, t0, tSize, RngRangeSig); if (g.Count != 1) throw new Exception("Random.Range: " + g.Count + " matches");
      var c = SigScan(MemH, t0, tSize, RngIntCoreSig); if (c.Count != 1) throw new Exception("RandomRangeInt body: " + c.Count + " matches");
      long slot = RipTarget(MemH, v[0] + 7, v[0] + 3);
      if (RipTarget(MemH, g[0] + 7, g[0] + 3) != slot) throw new Exception("Random.Range reads another generator");
      int stubs = 0;
      foreach (long s in SigScan(MemH, t0, tSize, RngIntStubSig))
        if (RipTarget(MemH, s + 12, s + 8) == slot && RipTarget(MemH, s + 17, s + 13) == c[0]) stubs++;
      if (stubs != 1) throw new Exception("RandomRangeInt: " + stubs + " stubs on this generator");
      // the float constant get_value multiplies by: 1 / 8388607 as a float
      if (BitConverter.ToInt32(ReadH(MemH, RipTarget(MemH, v[0] + 0x44, v[0] + 0x40), 4), 0) != 0x34000001)
        throw new Exception("Random.get_value's scale is not 1/8388607");
      long ptr = BitConverter.ToInt64(ReadH(MemH, slot, 8), 0);
      if (ptr <= 0x10000) throw new Exception("the generator's pointer is null");
      RngPtr = ptr; RngWhy = null;
    } catch (Exception e) { RngWhy = e.Message; RngPtr = 0; }
    return RngPtr;
  }
  static string Hex8(int v) { return ((uint)v).ToString("x8"); }
  static byte[] RngRead(Dictionary<string, object> q, Dictionary<string, object> r) {
    MemOpen(q);
    long a = RngFind();
    if (a == 0) { r["found"] = false; r["why"] = RngWhy; return null; }
    var tb = MemRead(Singleton("TimeMgr") + L("TimeMgr_gameTime"), 4);
    var b = MemRead(a, 16);
    var tb2 = MemRead(Singleton("TimeMgr") + L("TimeMgr_gameTime"), 4);
    r["found"] = true;
    r["state"] = new string[] { Hex8(I(b, 0)), Hex8(I(b, 4)), Hex8(I(b, 8)), Hex8(I(b, 12)) };
    r["game_time_bits"] = I(tb, 0); r["torn"] = I(tb, 0) != I(tb2, 0);
    return null;
  }

  // ------------------------------------------------------------------------------------------- fixed frame time
  // The one write into the game that is approved (3 Dec 22:1x; for every helper, 4 Dec 05:4x): Unity's native
  // Time.captureDeltaTime, set just before a scripted harvest's launch and written back to 0 after (helper/fixeddt.py,
  // notes/fixed-dt.md). The setter UnityEngine.Time::set_captureDeltaTime (UnityPlayer.dll) stores a RationalTime in
  // the TimeManager and nothing else: count (int64) = trunc((double)value x 141120000), then the rate 141120000 / 1
  // (two uint32). The agent finds the setter by its bytes (the signature comes with the request; exactly one match in
  // the module's .text), takes the TimeManager global from its own instruction, checks the rate constant, that the
  // getter reads the same global, and that timeScale is 1; anything else is refused. The previous 16 bytes are kept and written back by "restore", by the hold timer, and in Cleanup()
  // on every way out (bye, connection closed, idle, max lifetime, fatal).
  [DllImport("kernel32.dll", SetLastError = true)] static extern bool WriteProcessMemory(IntPtr h, IntPtr addr, byte[] buf, IntPtr size, out IntPtr written);
  const uint PROCESS_VM_OPERATION = 0x0008, PROCESS_VM_WRITE = 0x0020;
  static readonly object CapLock = new object();
  static byte[] CapOrig; static long CapAddr; static int CapPid; static long CapCount; static int CapGen;
  static DateTime CapStart; static bool CapExiting;  // the game process's start (a reused pid is not ours); set after Cleanup
  // the field offsets, fixed here and checked against the live setter's own instructions (never from the request)
  const int CapCountOff = 0x170, CapScaleOff = 0x1ac, CapCountDisp = 111, CapRateDisp = 123;
  // the signatures and displacement offsets (helper/fixeddt.py LAYOUT): the agent's own, the request must match them
  const string CapSetSig = "0f57c9c744241000526908f30f5ac8c7442414010000000f57c0660f2fc80f28d1f20f5915????????7621f20f1005????????660f2fc27607f2480f2cc2eb2548b8ffffffffffffff7feb19660f2f15????????f2480f2cc2770a48b80000000000000080488b0d????????48898170010000488b44241048898178010000c3";
  const string CapGetSig = "488b0d????????0f57c983b97801000000741d8b817c0100000f57c0f2480f2ac88b8178010000f2480f2ac0f20f5ec80f57c0f2480f2a8170010000f20f59c1660f5ac0c3";
  const int SetConstDisp = 37, SetConstEnd = 41, SetGlobDisp = 104, SetGlobEnd = 108, GetGlobDisp = 3, GetGlobEnd = 7;
  const double CapRate = 141120000.0;
  static readonly List<string> CapLog = new List<string>();

  static void CapNote(string s) { Log("capture_dt: " + s); lock (CapLog) CapLog.Add(DateTime.Now.ToString("HH:mm:ss.fff") + " " + s); }

  static byte[] Hex(string h) {  // a signature in hex, "??" for a wildcard byte (Mask says which bytes count)
    var b = new byte[h.Length / 2];
    for (int i = 0; i < b.Length; i++) b[i] = h.Substring(2 * i, 2) == "??" ? (byte)0 : Convert.ToByte(h.Substring(2 * i, 2), 16);
    return b;
  }
  static bool[] Mask(string h) { var m = new bool[h.Length / 2]; for (int i = 0; i < m.Length; i++) m[i] = h.Substring(2 * i, 2) != "??"; return m; }

  // every match of the signature in [start, start + len) of the process h (read in 1 MB pieces with overlap)
  static List<long> SigScan(IntPtr h, long start, long len, string sig) {
    var pat = Hex(sig); var mask = Mask(sig); var hits = new List<long>();
    const int Chunk = 1 << 20;
    var buf = new byte[Chunk + pat.Length];
    for (long off = 0; off < len; off += Chunk) {
      int n = (int)Math.Min(Chunk + pat.Length - 1, len - off);
      IntPtr got;
      if (!ReadProcessMemory(h, new IntPtr(start + off), buf, new IntPtr(n), out got)) continue;  // an unreadable page
      int m = (int)got.ToInt64();
      for (int i = 0; i + pat.Length <= m && i < Chunk; i++) {
        if (mask[0] && buf[i] != pat[0]) continue;
        int k = 1; while (k < pat.Length && (!mask[k] || buf[i + k] == pat[k])) k++;
        if (k == pat.Length) hits.Add(start + off + i);
      }
    }
    return hits;
  }
  static byte[] ReadH(IntPtr h, long addr, int n) {
    var b = new byte[n]; IntPtr got;
    if (addr <= 0x10000 || !ReadProcessMemory(h, new IntPtr(addr), b, new IntPtr(n), out got) || got.ToInt64() != n)
      throw new Exception("read failed at 0x" + addr.ToString("X") + " (" + Marshal.GetLastWin32Error() + ")");
    return b;
  }
  static void WriteH(IntPtr h, long addr, byte[] b) {
    IntPtr put;
    if (!WriteProcessMemory(h, new IntPtr(addr), b, new IntPtr(b.Length), out put) || put.ToInt64() != b.Length)
      throw new Exception("write failed at 0x" + addr.ToString("X") + " (" + Marshal.GetLastWin32Error() + ")");
  }
  static long RipTarget(IntPtr h, long insnEnd, long dispAt) { return insnEnd + BitConverter.ToInt32(ReadH(h, dispAt, 4), 0); }

  // the TimeManager's capture field address (count at +0, rate at +8), found and checked as described above
  static long CapFind(IntPtr h, Process p, Dictionary<string, object> q, Dictionary<string, object> r) {
    string modName = Str(q, "module", "UnityPlayer.dll");
    long mbase = 0;
    foreach (ProcessModule m in p.Modules)
      if (string.Equals(m.ModuleName, modName, StringComparison.OrdinalIgnoreCase)) mbase = m.BaseAddress.ToInt64();
    if (mbase == 0) throw new Exception(modName + " not loaded in " + Game);
    var hdr = ReadH(h, mbase, 0x1000);  // the PE headers: the .text section's place and size
    int pe = BitConverter.ToInt32(hdr, 0x3c), nsec = BitConverter.ToUInt16(hdr, pe + 6), opt = BitConverter.ToUInt16(hdr, pe + 20);
    long tRva = 0, tSize = 0;
    for (int i = 0; i < nsec; i++) {
      int sh = pe + 24 + opt + 40 * i;
      if (Encoding.ASCII.GetString(hdr, sh, 8) == ".text\0\0\0") { tSize = BitConverter.ToUInt32(hdr, sh + 8); tRva = BitConverter.ToUInt32(hdr, sh + 12); }
    }
    if (tRva == 0) throw new Exception(modName + ": no .text section");
    if (Str(q, "set_sig", "") != CapSetSig || Str(q, "get_sig", "") != CapGetSig || Int(q, "set_const_disp", 0) != SetConstDisp
        || Int(q, "set_const_end", 0) != SetConstEnd || Int(q, "set_glob_disp", 0) != SetGlobDisp || Int(q, "set_glob_end", 0) != SetGlobEnd
        || Int(q, "get_glob_disp", 0) != GetGlobDisp || Int(q, "get_glob_end", 0) != GetGlobEnd || Dbl(q, "rate", 0) != CapRate)
      throw new Exception("the request's layout is not this agent's: refused");
    var set = SigScan(h, mbase + tRva, tSize, CapSetSig);
    var get = SigScan(h, mbase + tRva, tSize, CapGetSig);
    r["set_matches"] = set.Count; r["get_matches"] = get.Count;
    if (set.Count != 1 || get.Count != 1)
      throw new Exception("signature: " + set.Count + " setter and " + get.Count + " getter matches in " + modName + " (want 1 and 1: a game update?)");
    long s0 = set[0], g0 = get[0];
    r["set_rva"] = "0x" + (s0 - mbase).ToString("x"); r["get_rva"] = "0x" + (g0 - mbase).ToString("x");
    long glob = RipTarget(h, s0 + SetGlobEnd, s0 + SetGlobDisp);
    long glob2 = RipTarget(h, g0 + GetGlobEnd, g0 + GetGlobDisp);
    if (glob != glob2) throw new Exception("the setter and the getter read different globals (0x" + glob.ToString("X") + ", 0x" + glob2.ToString("X") + ")");
    long konst = RipTarget(h, s0 + SetConstEnd, s0 + SetConstDisp);
    double k = BitConverter.ToDouble(ReadH(h, konst, 8), 0);
    if (k != CapRate) throw new Exception("the setter's rate constant is " + k + ", not " + CapRate);
    r["global_rva"] = "0x" + (glob - mbase).ToString("x");
    // the setter's mov [rcx+disp32], rax for the count and for the rate: the offsets it stores at, from its own bytes
    int cOff = BitConverter.ToInt32(ReadH(h, s0 + CapCountDisp, 4), 0), rOff = BitConverter.ToInt32(ReadH(h, s0 + CapRateDisp, 4), 0);
    if (cOff != CapCountOff || rOff != CapCountOff + 8 || Int(q, "count_off", 0) != CapCountOff || Int(q, "scale_off", 0) != CapScaleOff)
      throw new Exception("the setter stores at +0x" + cOff.ToString("x") + " / +0x" + rOff.ToString("x") + ", not +0x170 / +0x178: refused");
    long tm = BitConverter.ToInt64(ReadH(h, glob, 8), 0);
    if (tm == 0) throw new Exception("the TimeManager pointer is null");
    float scale = BitConverter.ToSingle(ReadH(h, tm + CapScaleOff, 4), 0);
    r["time_scale"] = (double)scale;
    if (scale != 1.0f) throw new Exception("Time.timeScale is " + scale + ", not 1: refused");
    return tm + CapCountOff;
  }
  static void CapState(IntPtr h, long a, Dictionary<string, object> r, string prefix) {
    var b = ReadH(h, a, 16);
    long c = BitConverter.ToInt64(b, 0); uint num = BitConverter.ToUInt32(b, 8), den = BitConverter.ToUInt32(b, 12);
    r[prefix + "count"] = c; r[prefix + "num"] = (long)num; r[prefix + "den"] = (long)den;
    r[prefix + "value"] = num == 0 ? 0.0 : (double)(float)((double)c * ((double)den / (double)num));  // as the getter
  }
  static byte[] CaptureDt(Dictionary<string, object> q, Dictionary<string, object> r) {
    string action = Str(q, "action", "get");
    lock (CapLock) try {
      bool force = action == "restore" && Bool(q, "force", false);
      if (action == "restore" && !force) { CapRestore("asked", r); return null; }
      var ps = Process.GetProcessesByName(Game);
      if (ps.Length == 0) throw new Exception(Game + " is not running");
      var p = ps[0];
      uint acc = PROCESS_VM_READ | PROCESS_QUERY_LIMITED_INFORMATION | (action != "get" ? PROCESS_VM_WRITE | PROCESS_VM_OPERATION : 0);
      IntPtr h = OpenProcess(acc, false, p.Id);
      if (h == IntPtr.Zero) throw new Exception("OpenProcess failed (" + Marshal.GetLastWin32Error() + ")");
      try {
        long a = CapFind(h, p, q, r);
        CapState(h, a, r, "");
        if (action == "get") return null;
        if (force) {  // a value an earlier agent set and could not put back (killed): count 0 at the setter's rate only
          if (CapOrig == null) {
            if (Convert.ToInt64(r["count"]) == 0) { r["restored"] = false; r["note"] = "already 0"; return null; }
            if (Convert.ToInt64(r["num"]) != Convert.ToInt64(q["rate"]) || Convert.ToInt64(r["den"]) != 1)
              throw new Exception("the rate is " + r["num"] + "/" + r["den"] + ", not the setter's: not written");
            CapOrig = ReadH(h, a, 16); CapAddr = a; CapPid = p.Id; CapStart = p.StartTime; CapCount = Convert.ToInt64(r["count"]);
          }
          CapRestore("asked (force)", r); return null;
        }
        if (action != "set") throw new Exception("action must be get, set or restore");
        if (CapOrig != null) throw new Exception("already set by this agent: restore first");
        if (CapExiting) throw new Exception("the agent is exiting: not set");
        if (Convert.ToInt64(r["count"]) != 0) throw new Exception("captureDeltaTime is not 0 (count " + r["count"] + "): refused");
        // the count comes with the request (helper/fixeddt.py: round(dt x rate), dt = 1 / the refresh rate the PC
        // holds, or a value asked for): the 16 bytes are then what set_captureDeltaTimeRational stores
        uint num = (uint)Convert.ToInt64(q["rate"]);
        long count = Convert.ToInt64(q["count"]);
        if (count <= 0 || count > num / 10) throw new Exception("count must be in [1, " + (num / 10) + "] (up to 0.1 s), not " + count);
        double secs = (double)count / num;
        var orig = ReadH(h, a, 16);
        var rate = new byte[8]; Array.Copy(BitConverter.GetBytes(num), 0, rate, 0, 4); Array.Copy(BitConverter.GetBytes(1u), 0, rate, 4, 4);
        CapOrig = orig; CapAddr = a; CapPid = p.Id; CapStart = p.StartTime; CapCount = count; CapGen++;
        bool rateSame = true; for (int i = 0; i < 8; i++) if (orig[8 + i] != rate[i]) rateSame = false;
        if (!rateSame) { WriteH(h, a + 8, rate); CapNote("wrote rate " + num + "/1 at TimeManager+0x178 (was " + BitConverter.ToString(orig, 8, 8) + ")"); }
        WriteH(h, a, BitConverter.GetBytes(count));
        CapNote("wrote count " + count + " (" + secs.ToString("R", System.Globalization.CultureInfo.InvariantCulture) + " s) at TimeManager+0x170, pid " + p.Id);
        CapState(h, a, r, "after_");
        CapNote("read back count " + r["after_count"] + " rate " + r["after_num"] + "/" + r["after_den"] + " = " + r["after_value"] + " s");
        if (Convert.ToInt64(r["after_count"]) != count || Convert.ToInt64(r["after_num"]) != num || Convert.ToInt64(r["after_den"]) != 1) {
          var rr = new Dictionary<string, object>(); CapRestore("read-back mismatch", rr);
          throw new Exception("read back " + r["after_count"] + " " + r["after_num"] + "/" + r["after_den"] + ", not what was written: restored");
        }
        r["set_count"] = count;
        int gen = CapGen, hold = Math.Max(10, Math.Min(1800, Int(q, "hold_secs", 600)));
        r["hold_secs"] = hold;
        var t = new Thread(delegate() {
          Thread.Sleep(hold * 1000);
          lock (CapLock) { if (CapOrig != null && CapGen == gen) { try { CapRestore("hold timer (" + hold + " s)", new Dictionary<string, object>()); } catch (Exception e) { Log("capture_dt: hold restore failed: " + e.Message); } } }
        });
        t.IsBackground = true; t.Start();
        return null;
      } finally { CloseHandle(h); }
    } finally {  // every write and read-back since the last answer (a hold-timer restore included) goes to the job log
      lock (CapLog) { r["log"] = CapLog.ToArray(); CapLog.Clear(); }
    }
  }
  // writes the kept 16 bytes back (count first, so the capture is off at once, then the rate), reads back, clears the
  // keep only when the count reads 0; call with CapLock held
  static void CapRestore(string why, Dictionary<string, object> r) {
    {
      if (CapOrig == null) { r["restored"] = false; r["note"] = "nothing set by this agent"; return; }
      Process p = null;
      try { p = Process.GetProcessById(CapPid); if (p.ProcessName != Game || p.StartTime != CapStart) p = null; } catch { p = null; }
      if (p == null) { CapNote("restore (" + why + "): the game process " + CapPid + " is gone (or a new one): nothing to write back"); CapOrig = null; r["restored"] = false; r["note"] = "game gone"; return; }
      IntPtr h = OpenProcess(PROCESS_VM_READ | PROCESS_VM_WRITE | PROCESS_VM_OPERATION | PROCESS_QUERY_LIMITED_INFORMATION, false, CapPid);
      if (h == IntPtr.Zero) throw new Exception("OpenProcess failed (" + Marshal.GetLastWin32Error() + ")");
      try {
        var curB = ReadH(h, CapAddr, 16);
        long cur = BitConverter.ToInt64(curB, 0);
        if (cur != CapCount) {  // someone else changed it: write 0 only while the rate still reads the setter's own
          if (BitConverter.ToUInt32(curB, 8) != 141120000u || BitConverter.ToUInt32(curB, 12) != 1u)
            throw new Exception("restore (" + why + "): count " + cur + " and rate " + BitConverter.ToString(curB, 8, 8) + " are not what was written: not touched");
          CapNote("restore (" + why + "): count was " + cur + ", not the " + CapCount + " written: writing 0 anyway");
        }
        WriteH(h, CapAddr, new byte[8]);
        var rate = new byte[8]; Array.Copy(CapOrig, 8, rate, 0, 8);
        WriteH(h, CapAddr + 8, rate);
        CapNote("restore (" + why + "): wrote count 0 and rate " + BitConverter.ToString(rate));
        CapState(h, CapAddr, r, "after_");
        CapNote("read back count " + r["after_count"] + " rate " + r["after_num"] + "/" + r["after_den"] + " = " + r["after_value"] + " s");
        if (Convert.ToInt64(r["after_count"]) != 0) throw new Exception("read back count " + r["after_count"] + " after the restore");
        CapOrig = null; r["restored"] = true;
      } finally { CloseHandle(h); }
    }
  }
  static void CapCleanup() {
    lock (CapLock) { CapExiting = true; if (CapOrig != null) { try { CapRestore("agent exit", new Dictionary<string, object>()); } catch (Exception e) { Log("capture_dt: restore at exit failed: " + e.Message); } } }
  }

  // ---- the launch at an exact aim (helper/aimwrite.py, notes/aim-write.md): the second approved write into the game
  // (4 Dec 05:5x; for every helper, 06:1x). Two fields, only between a Shoot key's press and its release:
  // InputMgr.LastControlType (+0x28) = 1 (gamepad: BasePlayer.MyUpdate then leaves the aim alone) and BasePlayer._lastAimDir
  // (+0x3C, two floats). Pressing a keyboard key after the mouse makes the game write LastControlType 0 itself (only when the
  // last active device changes), so the order is: rehearse (write, see that it holds, the preview enabled), key down, write
  // again, see that it holds, key up (the launch: MyUpdate calls LaunchWorkers(_lastAimDir) on Shoot's release), then
  // LastControlType back to 0. Every object is resolved and class-checked each time, every write read back; on a failure
  // with the key down Escape leaves harvest mode before the key goes up, so nothing is launched. Only in the exact game build the layout was made from
  // (GameAssembly.dll's PE timestamp and image size). What cannot be confirmed before any key is AimUnconfirmed (the mouse
  // click launches instead); a stop of another kind before any key is AimStop; after the key it is AimPressed.
  static readonly object AwLock = new object();
  static bool AwOn; static int AwPid; static DateTime AwStart; static byte AwDown;   // type 1 written and not put back; the key held
  const int AwTypeOff = 0x28, AwAimOff = 0x3C;
  static readonly List<string> AwLog = new List<string>();
  static void AwNote(string s) { Log("aim_write: " + s); AwLog.Add(DateTime.Now.ToString("HH:mm:ss.fff") + " " + s); }

  // like Singleton / Expect but without MemNames (the trace's threads may be using it)
  static string AwClass(long obj) { return CStr(Ptr(Ptr(obj) + L("klass_name")), 64); }
  static long AwSingleton(string cls) {
    long klass = Ptr(MemGA + LL("slot_" + cls));
    string n = CStr(Ptr(klass + L("klass_name")), 64);
    if (n != cls) throw new Exception("slot_" + cls + " points at class " + n);
    long inst = Ptr(Ptr(klass + L("klass_static")));
    if (inst == 0) throw new Exception(cls + ".I is null");
    n = AwClass(inst); if (n != cls) throw new Exception(cls + ".I is a " + n);
    return inst;
  }
  public class AimUnconfirmed : Exception { public AimUnconfirmed(string m) : base(m) { } }
  public class AimStop : Exception { public AimStop(string m) : base(m) { } }
  public class AimPressed : Exception { public AimPressed(string m) : base(m) { } }
  static void AwBuild() {  // the game's own GameAssembly.dll is the one the layout was made from
    var b = MemRead(MemGA, 0x1000); int pe = I(b, 0x3c);
    if (pe < 0 || pe > 0xf00 || I(b, pe) != 0x4550) throw new Exception("GameAssembly.dll has no PE header");
    uint ts = BitConverter.ToUInt32(b, pe + 8), img = BitConverter.ToUInt32(b, pe + 80);
    if (ts != (uint)LL("ga_timestamp") || img != (uint)LL("ga_image"))
      throw new Exception("this game build (" + ts.ToString("X") + ", " + img.ToString("X") + ") is not the one this helper knows");
  }
  class AwObj { public long Mgr, Pl, Im, Bp, Tm; }
  static AwObj AwFind() {
    var o = new AwObj(); o.Mgr = AwSingleton("BaseMgr"); o.Tm = AwSingleton("TimeMgr"); o.Im = AwSingleton("InputMgr"); o.Bp = AwSingleton("BallPreview");
    o.Pl = Ptr(o.Mgr + L("BaseMgr_BPlayer"));
    if (o.Pl == 0) throw new Exception("BaseMgr.BPlayer is null");
    string n = AwClass(o.Pl); if (n != "BasePlayer") throw new Exception("BaseMgr.BPlayer is a " + n);
    return o;
  }
  static int AwI(long a) { return I(MemRead(a, 4), 0); }
  static int AwState(AwObj o) { return AwI(o.Mgr + L("BaseMgr_CurState")); }
  static bool AwEnabled(AwObj o) { return MemRead(o.Bp + L("BallPreview_isEnabled"), 1)[0] == 1; }
  static int[] AwAim(AwObj o) { var b = MemRead(o.Pl + AwAimOff, 8); return new int[] { I(b, 0), I(b, 4) }; }
  static void AwFrames(AwObj o, int n) {  // n of the game's own frames
    int last = AwI(o.Tm + L("TimeMgr_gameTime")), seen = 0; var sw = Stopwatch.StartNew();
    while (seen < n) {
      int t = AwI(o.Tm + L("TimeMgr_gameTime")); if (t != last) { last = t; seen++; }
      if (sw.ElapsedMilliseconds > 1500) throw new Exception("only " + seen + " of " + n + " game frames in 1.5 s");
      Thread.Sleep(1);
    }
  }
  // the keyboard buttons the game has on an action (InputMgr._kbBtnMapping: List<KeyboardBtn>[] by GameActionType)
  static int[] AwKeys(AwObj o, int action) {
    long arr = Ptr(o.Im + L("InputMgr_kbBtnMapping")); if (arr == 0) throw new Exception("no keyboard mapping");
    int n = AwI(arr + L("arr_len")); if (n != 22) throw new Exception("the keyboard mapping has " + n + " actions, not 22");
    long list = Ptr(arr + L("arr_items") + 8 * action); if (list == 0) return new int[0];
    int c = AwI(list + L("list_size")); if (c < 0 || c > 16) throw new Exception("key list size " + c);
    long items = Ptr(list + L("list_items")); var ks = new int[c];
    for (int i = 0; i < c; i++) { ks[i] = AwI(items + L("arr_items") + 4 * i); if (ks[i] < 0 || ks[i] >= 53) throw new Exception("keyboard button " + ks[i]); }
    return ks;
  }
  // a KeyboardBtn's virtual key, 0 for one this does not press (the mouse buttons among them)
  static byte AwVk(int k) {
    if (k >= 0 && k <= 25) return (byte)(0x41 + k);
    if (k >= 26 && k <= 35) return (byte)(0x30 + k - 26);
    return k == 41 ? (byte)0x20 : k == 43 ? (byte)0x0D : (byte)0;
  }
  static void AwWrite(IntPtr h, AwObj o, int[] aim) {
    WriteH(h, o.Im + AwTypeOff, BitConverter.GetBytes(1));
    AwOn = true;
    int t = AwI(o.Im + AwTypeOff); if (t != 1) throw new Exception("LastControlType reads " + t + " after writing 1");
    var b = new byte[8]; Array.Copy(BitConverter.GetBytes(aim[0]), 0, b, 0, 4); Array.Copy(BitConverter.GetBytes(aim[1]), 0, b, 4, 4);
    // the game may be inside its mouse branch for the frame that saw the old type: let that frame pass, then write
    AwFrames(o, 2);
    if ((t = AwI(o.Im + AwTypeOff)) != 1) throw new Exception("LastControlType went back to " + t);
    if (AwState(o) != 4) throw new AimStop("BaseMgr.CurState is " + AwState(o) + ", not kAimWorkers (4)");
    WriteH(h, o.Pl + AwAimOff, b);
    var a = AwAim(o); AwNote("wrote LastControlType 1 and _lastAimDir " + aim[0] + " " + aim[1] + "; read back " + a[0] + " " + a[1]);
    AwFrames(o, 4);
    AwHolds(o, aim);
  }
  static void AwHolds(AwObj o, int[] aim) {
    var a = AwAim(o); int t = AwI(o.Im + AwTypeOff), st = AwState(o);
    if (st != 4) throw new AimStop("BaseMgr.CurState is " + st + ", not kAimWorkers (4)");
    if (t != 1) throw new Exception("LastControlType went back to " + t);
    if (a[0] != aim[0] || a[1] != aim[1]) throw new Exception("_lastAimDir reads " + a[0] + " " + a[1] + ", not what was written");
    if (!AwEnabled(o)) throw new AimStop("the game will not launch at this aim: its preview is red (the first hit is a face looking down right at the launcher, below y -0.5); BaseMgr.LaunchWorkers ignores every click and key while BallPreview._isEnabled is false, so nothing was pressed");
  }
  // LastControlType back to 0 and read back: only while it reads the 1 that was written. Call with AwLock held
  static void AwRestore(string why) {
    if (!AwOn) return;
    Process p = null;
    try { p = Process.GetProcessById(AwPid); if (p.ProcessName != Game || p.StartTime != AwStart) p = null; } catch { p = null; }
    if (p == null) { AwNote("restore (" + why + "): the game process " + AwPid + " is gone: nothing to write back"); AwOn = false; return; }
    if (MemH == IntPtr.Zero || MemPid != AwPid) throw new Exception("restore (" + why + "): the game is not open for reading");
    IntPtr h = OpenProcess(PROCESS_VM_READ | PROCESS_VM_WRITE | PROCESS_VM_OPERATION | PROCESS_QUERY_LIMITED_INFORMATION, false, AwPid);
    if (h == IntPtr.Zero) throw new Exception("OpenProcess failed (" + Marshal.GetLastWin32Error() + ")");
    try {
      long im = AwSingleton("InputMgr");   // checked again: the managers are new after a scene reload
      int t = AwI(im + AwTypeOff);
      if (t == 1) { WriteH(h, im + AwTypeOff, BitConverter.GetBytes(0)); int back = AwI(im + AwTypeOff); AwNote("restore (" + why + "): LastControlType 1 -> 0, read back " + back);
        if (back != 0) throw new Exception("LastControlType reads " + back + " after the restore"); }
      else AwNote("restore (" + why + "): LastControlType already reads " + t + " (the game's own): not written");
      AwOn = false;
    } finally { CloseHandle(h); }
  }
  // a key goes to whatever window is in front, so always checked here (NeedFront only checks on a player's own PC)
  static void AwFront() { if (!FgIsGame(GameWin())) throw new GameNotFront("the game is not the foreground window: no key sent"); }
  // The reads at the launch (read only), made the moment CurState is seen to leave kAimWorkers.
  static void AwLaunchReads(AwObj o, long wt, long rngAt, Dictionary<string, object> r) {
    // TimeMgr._physicsTime at the launch: the engine sums the launch gaps in f32 from it, as the game does
    if (MemL.ContainsKey("TimeMgr_physicsTime")) r["physics_time_bits"] = AwI(o.Tm + L("TimeMgr_physicsTime"));
    // WorldTimeMgr._timeProgress at the launch: when the town's ticks fall during the harvest (the forecast's clock
    // phase). Between two reads of _physicsTime: unequal ones mean a frame passed in between (torn)
    if (wt != 0) {
      try {
        int p0 = AwI(o.Tm + L("TimeMgr_physicsTime")); int wp = AwI(wt + L("WorldTimeMgr_timeProgress")); int p1 = AwI(o.Tm + L("TimeMgr_physicsTime"));
        r["world_progress_bits"] = wp; r["world_physics_bits"] = p0; r["world_torn"] = p0 != p1;
      } catch (Exception e) { r["world_why"] = e.Message; }
    }
    // UnityEngine.Random's state at the launch: the Gold Mine rolls' generator (helper/rngread.py)
    if (rngAt != 0) {
      try {
        int g0 = AwI(o.Tm + L("TimeMgr_gameTime")); var rs = MemRead(rngAt, 16); int g1 = AwI(o.Tm + L("TimeMgr_gameTime"));
        r["rng_at_launch"] = new string[] { Hex8(I(rs, 0)), Hex8(I(rs, 4)), Hex8(I(rs, 8)), Hex8(I(rs, 12)) };
        r["rng_game_time_bits"] = g0; r["rng_torn"] = g0 != g1;
      } catch (Exception e) { r["rng_why"] = e.Message; }
    }
  }
  // After the release: the launch watched frame by frame (read only). A frame here is the time between two steps of
  // WorldTimeMgr._timeProgress, and its last read between two equal reads of that clock is the frame's end, when
  // everything of it has run: {_gameTime, the world clock, RemainingHarvestSecs, CurState} as bits and how many reads
  // the frame had ("launch_frames", the last 12 frames; "launch_frames_key": "world clock"). The harvest clock stands
  // at its full value until the launch's frame and loses one frame time in it and in every frame after, so the first
  // frame that ends with less is the launch's, and its world clock is the phase the town's ticks fall at in the harvest
  // (helper/harvest.py launch_phase). The frames are keyed on the world clock because it is the first of these the game
  // moves in a frame (then _gameTime, the physics passes and _physicsTime, the launch, the harvest clock; live, 8 Dec):
  // keyed on _gameTime a frame's last read can fall between the two and hold the next frame's world clock (12:32: the
  // frame before the launch's read the launch's clock), keyed on _physicsTime it nearly always does (11:55). Before
  // this the world clock was read after a Sleep(1) wait, which at a fixed frame time (a frame every ~6 ms) came up to 4
  // frames late (8 Dec: every forecast that missed by hundreds had a late read). The reads at the launch
  // (AwLaunchReads) are made the moment the state is seen to change, in the launch's own frame, where the sleeping
  // wait's read came then or later. Spins for at most 250 ms before the launch and until two frames have ended after it
  // (150 ms at most; LastControlType is put back after that, a few frames later than before); a launch later than that
  // is waited for with a sleep between reads, as before. Returns CurState (4: not launched).
  static int AwLaunchWatch(AwObj o, long wt, long rngAt, Dictionary<string, object> r, Stopwatch sw) {
    var fr = new List<object>(); int[] cur = null; int st = 4, after = 0; bool read = false, slow = false; long seenAt = 0;
    try {
      int oGt = L("TimeMgr_gameTime"), oWp = L("WorldTimeMgr_timeProgress"), oRem = L("BaseMgr_RemainingHarvestSecs"), oSt = L("BaseMgr_CurState");
      // the harvest clock still full (read before the key went up): a frame after the launch ends with less
      int full = r.ContainsKey("clock_before_up_bits") ? (int)r["clock_before_up_bits"] : AwI(o.Mgr + oRem);
      while (true) {
        long ms = sw.ElapsedMilliseconds;
        if (!read && ms >= 2000) break;                                   // not launched
        if (read && (after >= 2 || ms - seenAt >= 150)) break;
        int w0 = AwI(wt + oWp), g = AwI(o.Tm + oGt), rem = AwI(o.Mgr + oRem), s = AwI(o.Mgr + oSt), w1 = AwI(wt + oWp);
        if (s != 4 && !read) { st = s; AwLaunchReads(o, wt, rngAt, r); read = true; seenAt = sw.ElapsedMilliseconds; r["launch_seen_ms"] = seenAt; }
        if (w0 == w1) {
          if (cur != null && cur[1] != w0) { AwFrameEnd(fr, cur, full, ref after); cur = null; }   // the frame before has ended
          if (cur == null) cur = new int[] { g, w0, rem, s, 0 }; else { cur[0] = g; cur[2] = rem; cur[3] = s; }
          cur[4]++;
        } else if (cur != null) { AwFrameEnd(fr, cur, full, ref after); cur = null; }          // a frame began during the read
        if (!read && ms >= 250) { slow = true; Thread.Sleep(1); }
      }
    } catch (Exception e) { r["launch_frames_why"] = e.Message; }
    r["launch_frames"] = fr; r["launch_frames_key"] = "world clock"; if (slow) r["launch_frames_slow"] = true;
    if (!read) {   // not launched within 2 s, or a read failed before the launch was seen: the wait and reads as before
      while (sw.ElapsedMilliseconds < 2000 && (st = AwState(o)) == 4) Thread.Sleep(1);
      AwLaunchReads(o, wt, rngAt, r);
    }
    return st;
  }
  static void AwFrameEnd(List<object> fr, int[] cur, int full, ref int after) {
    fr.Add(cur); if (fr.Count > 12) fr.RemoveAt(0);
    if (cur[3] != 4 && cur[2] != full) after++;   // launched and the harvest clock counting (its bits have left the full value)
  }
  static byte[] AimWrite(Dictionary<string, object> q, Dictionary<string, object> r) {
    string action = Str(q, "action", "get");
    lock (AwLock) try {
      bool pressed = false;
      try {
        MemOpen(q);
        if (action == "restore") {  // only what this agent wrote: nothing is read through a layout it has not confirmed
          r["wrote"] = AwOn;
          if (AwOn) { AwRestore("asked"); r["restored"] = !AwOn; r["control_type"] = AwI(AwSingleton("InputMgr") + AwTypeOff); }
          return null;
        }
        if (L("InputMgr_LastControlType") != AwTypeOff || L("BasePlayer_lastAimDir") != AwAimOff)
          throw new Exception("the layout puts LastControlType / _lastAimDir elsewhere: refused");
        AwBuild();
        var o = AwFind();
        var keys = AwKeys(o, 0);
        r["shoot_keys"] = keys; r["state"] = AwState(o); r["control_type"] = AwI(o.Im + AwTypeOff); r["aim_bits"] = AwAim(o); r["preview_enabled"] = AwEnabled(o);
        if (action == "get") return null;
        if (action != "launch") throw new AimStop("action must be get, launch or restore");
        var want = Ints(q["bits"]); var cur = Ints(q["cursor"]); int hold = Math.Min(2000, Math.Max(20, Int(q, "hold_ms", 80)));
        if (want.Length != 2 || cur.Length != 2) throw new AimStop("bits and cursor are two ints each");
        float ax = F(BitConverter.GetBytes(want[0]), 0), ay = F(BitConverter.GetBytes(want[1]), 0);
        double len = Math.Sqrt((double)ax * ax + (double)ay * ay), deg = Math.Atan2(ay, ax) * 180 / Math.PI;
        if (!(Math.Abs(len - 1) <= 1e-6) || !(deg > 20 && deg < 160)) throw new AimStop("the aim " + Fs(ax) + " " + Fs(ay) + " is not a direction in (20, 160) degrees: refused");
        if (AwState(o) != 4) throw new AimStop("BaseMgr.CurState is " + AwState(o) + ", not kAimWorkers (4): the game is not in harvest mode");
        if (AwOn) { try { AwRestore("before a new launch"); } catch (Exception e) { throw new AimStop("an earlier aim write is not put back (" + e.Message + "): refused"); } }
        if (AwI(o.Im + AwTypeOff) != 0) throw new AimStop("LastControlType is " + AwI(o.Im + AwTypeOff) + ", not mouse and keyboard (0): refused");
        byte vk = 0; foreach (int k in keys) if (vk == 0) vk = AwVk(k);
        if (vk == 0) throw new Exception("no keyboard key this agent presses is on Shoot (" + string.Join(",", keys) + ")");
        r["key"] = (int)vk;
        var og = Origin(); POINT c; GetCursorPos(out c);
        if (c.X - og.X != cur[0] || c.Y - og.Y != cur[1]) throw new AimStop("the cursor is at " + (c.X - og.X) + "," + (c.Y - og.Y) + ": someone moved the mouse");
        AwFront();
        DateTime started = Process.GetProcessById(MemPid).StartTime;
        IntPtr h = OpenProcess(PROCESS_VM_READ | PROCESS_VM_WRITE | PROCESS_VM_OPERATION | PROCESS_QUERY_LIMITED_INFORMATION, false, MemPid);
        if (h == IntPtr.Zero) throw new Exception("OpenProcess failed (" + Marshal.GetLastWin32Error() + ")");
        AwPid = MemPid; AwStart = started;
        bool up = false;
        try {
          AwWrite(h, o, want);                       // the rehearsal: nothing pressed yet, a failure here costs nothing
          r["rehearsed"] = true;
          AwFront();                                 // the rehearsal took a few frames: still the game in front
          { string why = ExpFails(); if (why != null) throw new AimStop("memory: " + why); }
          long rngAt = RngFind();                    // found before the key (a first find scans UnityPlayer's code)
          // the phase-locked launch: the Shoot key goes up when WorldTimeMgr._timeProgress (read-only) is within half a
          // frame of the plan's phase, so the town's ticks fall in the harvest where the plan's score had them
          double lockPhase = Dbl(q, "lock_phase", -1), lockDt = Dbl(q, "lock_dt", 0);
          int lockMs = Math.Min(3000, Math.Max(0, Int(q, "lock_ms", 2500)));
          long lockWt = 0, lockOff = 0;
          if (lockPhase >= 0 && lockPhase < 1 && lockDt > 0 && MemL.ContainsKey("slot_WorldTimeMgr") && MemL.ContainsKey("WorldTimeMgr_timeProgress")) {
            try { lockWt = AwSingleton("WorldTimeMgr"); lockOff = L("WorldTimeMgr_timeProgress"); }
            catch (Exception e) { r["lock_why"] = e.Message; lockWt = 0; }
          } else if (lockPhase >= 0) r["lock_why"] = "no world clock in the layout, or no frame time";
          if (rngAt == 0) r["rng_why"] = RngWhy;
          // WorldTimeMgr for the reads at the launch (read only), found before the key: nothing to resolve after the release
          long wtAt = 0;
          if (MemL.ContainsKey("slot_WorldTimeMgr") && MemL.ContainsKey("WorldTimeMgr_timeProgress") && MemL.ContainsKey("TimeMgr_physicsTime")) {
            try { wtAt = AwSingleton("WorldTimeMgr"); } catch (Exception e) { r["world_why"] = e.Message; }
          }
          KeyVk(vk, false, false); AwDown = vk; pressed = true; r["down_unix_ms"] = Now();
          AwFrames(o, 4);
          r["control_type_key_down"] = AwI(o.Im + AwTypeOff); r["state_key_down"] = AwState(o);
          AwNote("Shoot key down: LastControlType reads " + r["control_type_key_down"] + ", CurState " + r["state_key_down"]);
          var o2 = AwFind();                         // resolved and class-checked again: the same objects
          if (o2.Pl != o.Pl || o2.Im != o.Im || o2.Mgr != o.Mgr || o2.Tm != o.Tm || o2.Bp != o.Bp) throw new Exception("the game's objects changed under the key");
          AwWrite(h, o, want);                       // again: the press made the keyboard the last active device
          Thread.Sleep(hold);
          // every check before the release; with a lock they run before the spin, so the key goes up on the frame it hits
          GetCursorPos(out c);
          if (c.X - og.X != cur[0] || c.Y - og.Y != cur[1]) throw new Exception("someone moved the mouse");
          AwHolds(o, want);
          AwFront();
          r["aim_before_up"] = AwAim(o);
          // the harvest clock before the release (read only): it stands at this until the launch's frame (AwLaunchWatch)
          try { r["clock_before_up_bits"] = AwI(o.Mgr + L("BaseMgr_RemainingHarvestSecs")); } catch (Exception e) { r["launch_frames_why"] = e.Message; }
          if (lockWt != 0) {
            // spin (a Sleep(1) can oversleep a 15.6 ms timer tick and miss the frame), at most lockMs. A failed read
            // ends the wait and the launch goes ahead unlocked (the lock is an improvement, never a reason to abort);
            // input (the mouse) or another window in front still stops it, as before the lock
            var lw = Stopwatch.StartNew(); bool hit = false; float lp = 0; int reads = 0; long front = 0;
            while (lw.ElapsedMilliseconds < lockMs) {
              try { lp = BitConverter.ToSingle(BitConverter.GetBytes(AwI(lockWt + lockOff)), 0); reads++; }
              catch (Exception e) { r["lock_why"] = "read failed: " + e.Message; break; }
              double ahead = lockPhase - lp; ahead -= Math.Floor(ahead);   // how far the clock still has to go, [0, 1)
              if (ahead < lockDt / 2 || ahead > 1 - lockDt / 2) { hit = true; break; }
              GetCursorPos(out c);
              if (c.X - og.X != cur[0] || c.Y - og.Y != cur[1]) throw new Exception("someone moved the mouse");
              if (lw.ElapsedMilliseconds - front >= 25) {   // the aim still the one written, the game still in front
                var la = AwAim(o);
                if (la[0] != want[0] || la[1] != want[1]) throw new Exception("_lastAimDir changed while waiting for the phase");
                AwFront(); front = lw.ElapsedMilliseconds;
              }
              Thread.Yield();
            }
            r["lock_hit"] = hit; r["lock_wait_ms"] = lw.Elapsed.TotalMilliseconds; r["lock_reads"] = reads;
            r["lock_progress_bits"] = BitConverter.ToInt32(BitConverter.GetBytes(lp), 0);
          }
          KeyVk(vk, true, false); AwDown = 0; up = true; r["up_unix_ms"] = Now();
          var sw = Stopwatch.StartNew(); int st = 4;
          if (wtAt != 0) st = AwLaunchWatch(o, wtAt, rngAt, r, sw);
          else {
            while (sw.ElapsedMilliseconds < 2000 && (st = AwState(o)) == 4) Thread.Sleep(1);
            AwLaunchReads(o, 0, rngAt, r);
          }
          r["state_after"] = st; r["aim_after"] = AwAim(o); r["control_type_after"] = AwI(o.Im + AwTypeOff);
          AwNote("Shoot key up: CurState " + st + " after " + (r.ContainsKey("launch_seen_ms") ? r["launch_seen_ms"] : sw.ElapsedMilliseconds) + " ms, _lastAimDir " + string.Join(" ", AwAim(o)) + ", LastControlType " + r["control_type_after"]);
          r["launched"] = st == 5;
        } finally {
          try {
            if (AwDown != 0) {  // the key is down and must not launch: Escape leaves harvest mode, then it goes up
              AwAbort(o);
              try { AwNote("not launched: CurState " + AwState(o)); } catch { }
            }
          } finally {
            try { AwRestore(up ? "after the launch" : "not launched"); }
            catch (Exception e) {   // the launch itself is not a failure (the next launch and the agent's exit try again); before it, a stop:
              AwNote("restore failed: " + e.Message);   // LastControlType may still be 1, so no click may follow
              if (!up) throw new AimStop("LastControlType not put back: " + e.Message);
            }
            finally { CloseHandle(h); r["restored"] = !AwOn; }
          }
          try { r["control_type_end"] = AwI(AwSingleton("InputMgr") + AwTypeOff); } catch { }
        }
        return null;
      } catch (Exception e) {
        if (action != "launch") throw;
        if (pressed) throw new AimPressed(e.Message);   // whatever it was: the key was down, so the job must ask the game
        if (e is AimStop || e is GameNotFront || e is UserActive) throw;
        if (AwOn) throw new AimStop("LastControlType not put back after: " + e.Message);   // never a click with it written
        throw new AimUnconfirmed(e.Message);
      }
    } finally { r["log"] = AwLog.ToArray(); AwLog.Clear(); }
  }
  // the key is down and must not launch: Escape (only into the game, as the guard's refusal must not keep it from being
  // left) so the game leaves harvest mode, then the key goes up
  static void AwAbort(AwObj o) {
    try {
      if (AwState(o) != 4) throw new Exception("not in harvest mode (state " + AwState(o) + "): no Escape");
      AwFront();
      keybd_event(0x1B, (byte)MapVirtualKey(0x1B, 0), 0, UIntPtr.Zero); PostInput(); Thread.Sleep(60);
      keybd_event(0x1B, (byte)MapVirtualKey(0x1B, 0), 2, UIntPtr.Zero); PostInput();
    } catch (Exception e) { AwNote("escape: " + e.Message); }
    for (int i = 0; i < 100; i++) { try { if (AwState(o) != 4) break; } catch { break; } Thread.Sleep(5); }
    AwKeyUp();
    Thread.Sleep(100);
  }
  // up without the guard: a key this agent pressed always goes up
  static void AwKeyUp() { if (AwDown == 0) return; byte vk = AwDown; AwDown = 0; keybd_event(vk, (byte)MapVirtualKey(vk, 0), 2, UIntPtr.Zero); PostInput(); }
  static void AwCleanup() {
    lock (AwLock) { AwKeyUp(); if (AwOn) { try { AwRestore("agent exit"); } catch (Exception e) { Log("aim_write: restore at exit failed: " + e.Message); } } }
  }

  // ---- the game's own state and town before every click and key (helper/memcheck.py; 4 Dec: "a check that the
  // game is really in harvest mode and showing your town before anything is clicked"). Read-only. mem_expect arms it for
  // this connection: the BaseMgr.CurState values a click may come in (BaseState: 0 kNormal, 4 kAimWorkers, 12
  // kHarvestSummary, ...) and the town: every building's Id and tile (BuildingInst.X, Y, float bits), as the save the job
  // loaded holds them. Steps then stops before a click, tap, wheel or key ("memory: ..."), and the aim write before its key,
  // when the state is not one of those, the town differs, or the game cannot be read. Armed only when it can be read now.
  static readonly object ExpLock = new object();
  static int[] ExpStates; static Dictionary<int, long> ExpTown;
  static byte[] MemExpect(Dictionary<string, object> q, Dictionary<string, object> r) {
    lock (ExpLock) {
      ExpStates = null; ExpTown = null;
      if (q["states"] == null) { r["armed"] = false; return null; }
      var st = Ints(q["states"]);
      Dictionary<int, long> town = null;
      if (q.ContainsKey("town") && q["town"] != null) {
        town = new Dictionary<int, long>();
        foreach (var o in (ArrayList)q["town"]) { var b = Ints(o); town[b[0]] = ((long)b[1] << 32) | (uint)b[2]; }
      }
      try { MemOpen(q); AwBuild(); ExpRead(); }
      catch (Exception e) { r["armed"] = false; r["why"] = e.Message; return null; }   // not this build, or no town loaded
      ExpStates = st; ExpTown = town;
      r["armed"] = true;
      string now = ExpFails(); if (now != null) r["now"] = now;
      return null;
    }
  }
  // the state and every building (Id, X bits, Y bits), read without the trace's name cache
  static int ExpRead(Dictionary<int, long> into = null) {
    long bmgr = AwSingleton("BaseMgr");
    int state = AwI(bmgr + L("BaseMgr_CurState"));
    if (into == null) return state;
    long bm = AwSingleton("BuildingMgr");
    long arr = Ptr(bm + L("BuildingMgr_BuildingsByType"));
    int n = AwI(arr + L("arr_len")); if (n < 0 || n > 1024) throw new Exception("BuildingsByType length " + n);
    var b = MemRead(arr + L("arr_items"), 8 * n);
    int oId = L("BuildingInst_Id"), oX = L("BuildingInst_X"), oY = L("BuildingInst_Y");
    for (int i = 0; i < n; i++) {
      long lst = BitConverter.ToInt64(b, 8 * i); if (lst == 0) continue;
      int c = AwI(lst + L("list_size")); if (c < 0 || c > 4096) throw new Exception("list size " + c);
      long items = Ptr(lst + L("list_items"));
      for (int k = 0; k < c; k++) {
        long bi = Ptr(items + L("arr_items") + 8 * k); if (bi == 0) continue;
        string cls = AwClass(bi); if (cls != "BuildingInst") throw new Exception("a building is a " + cls);
        var d = MemRead(bi, Math.Max(oId, Math.Max(oX, oY)) + 4);
        into[I(d, oId)] = ((long)I(d, oX) << 32) | (uint)I(d, oY);
      }
    }
    return state;
  }
  // null when armed and as expected (or not armed), else why not
  static string ExpFails() {
    int[] st; Dictionary<int, long> town;
    lock (ExpLock) { st = ExpStates; town = ExpTown; }
    if (st == null) return null;
    try {
      // a state that is about to change (harvest mode sets kAimWorkers at the end of its opening, a notice closes): read
      // again for up to 1 s before it counts; the town is never waited for
      int state = ExpRead(); var sw = Stopwatch.StartNew();
      while (Array.IndexOf(st, state) < 0 && sw.ElapsedMilliseconds < 1000) { Thread.Sleep(20); state = ExpRead(); }
      if (Array.IndexOf(st, state) < 0) return "BaseMgr.CurState is " + state + ", not " + string.Join(" or ", st);
      var got = town != null ? new Dictionary<int, long>() : null;
      if (got != null) ExpRead(got);
      if (town != null) {
        if (got.Count != town.Count) return "the town in the game has " + got.Count + " buildings, the save " + town.Count;
        foreach (var kv in town) {
          long v; if (!got.TryGetValue(kv.Key, out v)) return "building " + kv.Key + " of the save is not in the game";
          if (v != kv.Value) return "building " + kv.Key + " is at another tile in the game (" + Fs(BitConverter.ToSingle(BitConverter.GetBytes((int)(v >> 32)), 0)) + ", " + Fs(BitConverter.ToSingle(BitConverter.GetBytes((int)v), 0)) + ")";
        }
      }
      return null;
    } catch (Exception e) { return "the game could not be read (" + e.Message + ")"; }
  }
}
