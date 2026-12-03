// The job-lifetime agent on the game PC (helper/agent.py). Runs in the player's desktop session (a one-off
// interactive scheduled task) for one job, serves one connection on 127.0.0.1:<port> (loopback only: reached through
// the job's own ssh port forward), and exits when that connection ends, on "bye", after max_secs, after idle_secs
// without a message, or when nobody connects within 60 s. It deletes its scheduled task on the way out. C# 5: PowerShell 5.1's Add-Type compiles it (no $"", no ?., no out var).
//
// Wire format, both ways: [4-byte big-endian length][UTF-8 JSON header][4-byte big-endian length][payload bytes].
// A request header is {"id", "op", ...}; the answer is {"id", "ok", "error"?, "t_unix_ms", ...} with any bytes
// (a file, PNG frames back to back) as the payload.
//
// The screen: only the game monitor (Mon, the left 2560 x 1509 of the virtual desktop by default) is ever captured;
// a capture rectangle outside it is refused. Coordinates in requests are game-monitor pixels, as scripts/act.ps1 and
// helper/host.py's PS_STEPS use. Writes go only under %USERPROFILE%.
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
  [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] static extern bool IsIconic(IntPtr h);
  [DllImport("user32.dll")] static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")] static extern bool GetCursorPos(out POINT p);
  [DllImport("user32.dll")] static extern void mouse_event(uint f, uint dx, uint dy, uint d, UIntPtr e);
  [DllImport("user32.dll")] static extern void keybd_event(byte vk, byte sc, uint fl, UIntPtr e);
  [DllImport("user32.dll")] static extern uint MapVirtualKey(uint c, uint t);

  public const string Version = "1";
  const string Game = "Balls";
  static readonly JavaScriptSerializer J = new JavaScriptSerializer { MaxJsonLength = int.MaxValue };
  static string Profile, LogPath, TaskName;
  static Rectangle Virt, Mon;
  static float[] Tpl; static int TplW, TplH; static float[] TplD; static int TplDW, TplDH;
  const int DS = 4;  // the coarse template search runs at 1/DS resolution
  static Process Rec; static readonly StringBuilder RecErr = new StringBuilder(); static string RecOut;
  static double RecSpawn;
  static volatile bool Quit;

  static double Now() { return (DateTime.UtcNow - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalMilliseconds; }

  static void Log(string s) {
    try { File.AppendAllText(LogPath, DateTime.Now.ToString("HH:mm:ss.fff") + " " + s + "\r\n"); } catch { }
  }

  // ------------------------------------------------------------------------------------------- entry point
  static long LastMs; static volatile bool Busy;  // idle watchdog: the client pings while it has nothing to ask

  public static int Run(int port, string token, string logPath, string taskName, int maxSecs, int idleSecs, string readyPath) {
    LogPath = logPath; TaskName = taskName;
    Profile = Path.GetFullPath(Environment.GetEnvironmentVariable("USERPROFILE")).TrimEnd('\\');
    SetProcessDPIAware();
    Virt = SystemInformation.VirtualScreen;
    Mon = new Rectangle(Virt.Left, Virt.Top, Math.Min(2560, Virt.Width), Math.Min(1509, Virt.Height));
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
      listener.Start(1);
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
            outPayload = Dispatch(op, req, payload, resp);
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
    try { if (Rec != null && !Rec.HasExited) { StopRec(3000); } } catch { }
    try {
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
          Mon = want;
        }
        r["version"] = Version; r["pid"] = Process.GetCurrentProcess().Id;
        r["session"] = Process.GetCurrentProcess().SessionId; r["profile"] = Profile; r["sep"] = "\\";
        r["virtual"] = new int[] { Virt.Left, Virt.Top, Virt.Width, Virt.Height };
        r["monitor"] = new int[] { Mon.Left - Virt.Left, Mon.Top - Virt.Top, Mon.Width, Mon.Height };
        r["steam"] = SteamPath();
        return null;
      }
      case "bye": Quit = true; return null;
      case "now": return null;
      case "running": r["running"] = Running(); return null;
      case "window": {
        var w = GameWin(); r["running"] = Running();
        if (w != null) {
          var rc = w.Item2;
          r["window"] = new int[] { rc.Left, rc.Top, rc.Width, rc.Height };  // desktop coordinates, as host.py reports them
          r["on_game_monitor"] = Mon.Contains(rc);
        }
        POINT p; GetCursorPos(out p); r["cursor"] = new int[] { p.X - Mon.Left, p.Y - Mon.Top };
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
      case "shot": { var b = Grab(Mon); try { return Png(b); } finally { b.Dispose(); } }
      case "live": return Live(q, r);
      case "steps": return Steps(q, r);
      case "click": {  // a click inside the game window (host.click): window pixels
        var w = GameWin(); if (w == null) { r["out"] = "no-window"; return null; }
        SetForegroundWindow(w.Item1); Thread.Sleep(200);
        Click(w.Item2.Left + Int(q, "x", 0), w.Item2.Top + Int(q, "y", 0)); r["out"] = "clicked"; return null;
      }
      case "set_template": {  // a grey template (float32, row-major) for wait_cool
        TplW = Int(q, "w", 0); TplH = Int(q, "h", 0);
        if (payload.Length != TplW * TplH * 4) throw new Exception("template size");
        Tpl = new float[TplW * TplH]; Buffer.BlockCopy(payload, 0, Tpl, 0, payload.Length);
        TplD = Down(Tpl, TplW, TplH, out TplDW, out TplDH);
        return null;
      }
      case "wait_cool": return WaitCool(q, r);
      case "match": {  // the template's best match in a region of one capture, or of a PNG sent with it (tests)
        var reg = Ints(q["region"]); var b = payload.Length > 0 ? new Bitmap(new MemoryStream(payload)) : Grab(Mon);
        try { var g = Gray(b, reg[0], reg[1], reg[2] - reg[0], reg[3] - reg[1]); var m = Match(g, reg[2] - reg[0], reg[3] - reg[1]);
          r["score"] = m[0]; r["at"] = new int[] { reg[0] + (int)m[1], reg[1] + (int)m[2] }; } finally { b.Dispose(); }
        return null;
      }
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
      RECT r; if (!GetWindowRect(h, out r) || r.R <= r.L || r.B <= r.T) continue;
      return Tuple.Create(h, new Rectangle(r.L, r.T, r.R - r.L, r.B - r.T));
    }
    return null;
  }
  static Bitmap Grab(Rectangle r) {
    if (!Mon.Contains(r)) throw new Exception("capture " + r + " is outside the game monitor " + Mon + ": refused");
    var b = new Bitmap(r.Width, r.Height, PixelFormat.Format32bppArgb);
    using (var g = Graphics.FromImage(b)) g.CopyFromScreen(r.Left, r.Top, 0, 0, r.Size);
    return b;
  }
  static byte[] Png(Bitmap b) { using (var ms = new MemoryStream()) { b.Save(ms, ImageFormat.Png); return ms.ToArray(); } }

  // The live view (helper/live.py): the game window only, cut to the game monitor, scaled to at most max_w wide, as
  // a JPEG. This copies the screen inside the window's rectangle, so it captures only while the game is the
  // foreground window (nothing else can be drawn over it then); otherwise no picture and r["note"] says why. No
  // window, or a window off the game monitor: no picture either (r["window"] says which).
  static byte[] Live(Dictionary<string, object> q, Dictionary<string, object> r) {
    var w = GameWin(); r["running"] = Running();
    if (w == null) { r["window"] = null; return null; }
    if (IsIconic(w.Item1)) { r["window"] = null; r["note"] = "the game is minimised"; return null; }
    if (GetForegroundWindow() != w.Item1) { r["note"] = "the game is behind another window"; r["window"] = null; return null; }
    var rc = Rectangle.Intersect(w.Item2, Mon);
    r["window"] = new int[] { w.Item2.Left - Mon.Left, w.Item2.Top - Mon.Top, w.Item2.Width, w.Item2.Height };
    r["on_game_monitor"] = Mon.Contains(w.Item2);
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
  static void Click(int x, int y) {
    SetCursorPos(x, y); Thread.Sleep(300);
    mouse_event(2, 0, 0, 0, UIntPtr.Zero); Thread.Sleep(80); mouse_event(4, 0, 0, 0, UIntPtr.Zero);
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
  static bool IsMenu(Bitmap b, Dictionary<string, object> m) {
    var rows = Dbls(m["rows"]); var xs = Dbls(m["x"]);
    double rh = Dbl(m, "row_half", 0.012), gh = Dbl(m, "gap_half", 0.006), rmin = Dbl(m, "row_min", 0.03), gmax = Dbl(m, "gap_max", 0.005);
    for (int i = 0; i < rows.Length; i++) if (Frac(b, xs[0], rows[i] - rh, xs[1], rows[i] + rh) < rmin) return false;
    for (int i = 0; i + 1 < rows.Length; i++) { double mm = (rows[i] + rows[i + 1]) / 2; if (Frac(b, xs[0], mm - gh, xs[1], mm + gh) > gmax) return false; }
    return true;
  }
  static bool MenuNow(Dictionary<string, object> m, out Tuple<IntPtr, Rectangle> w) {
    w = GameWin(); if (w == null || !Mon.Contains(w.Item2)) return false;
    var b = Grab(w.Item2); try { return IsMenu(b, m); } finally { b.Dispose(); }
  }
  static byte[] MenuContinue(Dictionary<string, object> q, Dictionary<string, object> r) {
    var m = (Dictionary<string, object>)q["menu"]; int poll = Int(q, "poll_ms", 150);
    r["menu_after"] = null; r["clicked"] = false; r["gone_after"] = null; r["window"] = null; r["click"] = null;
    var sw = Stopwatch.StartNew(); Tuple<IntPtr, Rectangle> w;
    while (sw.ElapsedMilliseconds < Int(q, "menu_timeout", 180) * 1000L) {
      if (MenuNow(m, out w)) { r["menu_after"] = Math.Round(sw.ElapsedMilliseconds / 1000.0, 2); break; }
      if (w != null && !Mon.Contains(w.Item2)) { r["off_monitor"] = true; break; }
      Thread.Sleep(poll);
    }
    if (r["menu_after"] != null && Bool(q, "click", true)) {
      Thread.Sleep(Int(q, "settle_ms", 1000));
      if (MenuNow(m, out w)) {
        string lp = Str(q, "log_path", "");  // Player.log's loads just before the click: the next is this Continue's
        if (lp != "") r["log_count"] = File.Exists(lp) ? Count(ReadText(lp), Str(q, "log_text", "OnSaveLoaded")) : 0;
        SetForegroundWindow(w.Item1); Thread.Sleep(300);
        var ca = Dbls(m["click_at"]);
        int cx = w.Item2.Left + (int)(ca[0] * w.Item2.Width), cy = w.Item2.Top + (int)(ca[1] * w.Item2.Height);
        Click(cx, cy); r["clicked"] = true; r["click"] = new int[] { cx, cy }; r["click_unix_ms"] = Now();
        var s1 = Stopwatch.StartNew(); int gone = 0;
        while (s1.ElapsedMilliseconds < Int(q, "gone_timeout", 90) * 1000L) {
          Thread.Sleep(poll);
          if (!MenuNow(m, out w) && w != null) { gone++; if (gone >= 3) { r["gone_after"] = Math.Round(s1.ElapsedMilliseconds / 1000.0, 2); break; } } else gone = 0;
        }
        if (r["gone_after"] != null) Thread.Sleep(Int(q, "after_ms", 0));
      }
    }
    w = GameWin();
    Rectangle shot = Mon;
    if (w != null && Mon.Contains(w.Item2)) { r["window"] = new int[] { w.Item2.Left, w.Item2.Top, w.Item2.Width, w.Item2.Height }; shot = w.Item2; }
    var bb = Grab(shot); try { return Png(bb); } finally { bb.Dispose(); }
  }

  // harvest-job steps (host.py PS_STEPS), game-monitor pixels
  static readonly Dictionary<string, byte> VK = new Dictionary<string, byte> {
    {"LEFT", 0x25}, {"UP", 0x26}, {"RIGHT", 0x27}, {"DOWN", 0x28}, {"A", 0x41}, {"D", 0x44}, {"E", 0x45},
    {"ESCAPE", 0x1B}, {"ENTER", 0x0D}, {"SPACE", 0x20} };
  static void Key(string k, bool up) {
    byte c = VK[k]; byte sc = (byte)MapVirtualKey(c, 0); uint fl = 0;
    if (k == "LEFT" || k == "UP" || k == "RIGHT" || k == "DOWN") fl = 1; if (up) fl |= 2;
    keybd_event(c, sc, fl, UIntPtr.Zero);
  }
  static byte[] Steps(Dictionary<string, object> q, Dictionary<string, object> r) {
    var log = new List<string>(); var shots = new List<string>(); var sizes = new List<int>(); var times = new Dictionary<string, object>();
    var data = new MemoryStream(); string stopped = null;
    foreach (var o in (ArrayList)q["steps"]) {
      var s = (ArrayList)o; string op = Convert.ToString(s[0]);
      Func<int, int> I = delegate(int i) { return Convert.ToInt32(s[i]); };
      if (op == "move") { SetCursorPos(Mon.Left + I(1), Mon.Top + I(2)); Thread.Sleep(I(3)); }
      else if (op == "shot") {
        var b = Grab(Mon); byte[] png; try { png = Png(b); } finally { b.Dispose(); }
        data.Write(png, 0, png.Length); shots.Add(Convert.ToString(s[1])); sizes.Add(png.Length);
      }
      else if (op == "click") { Click(Mon.Left + I(1), Mon.Top + I(2)); times["click"] = Now(); Thread.Sleep(I(3)); }
      else if (op == "click_here") {
        POINT p; GetCursorPos(out p);
        if (p.X != Mon.Left + I(1) || p.Y != Mon.Top + I(2)) { stopped = "cursor-moved " + (p.X - Mon.Left) + " " + (p.Y - Mon.Top); break; }
        mouse_event(2, 0, 0, 0, UIntPtr.Zero); times["click_here"] = Now(); Thread.Sleep(80); mouse_event(4, 0, 0, 0, UIntPtr.Zero);
        Thread.Sleep(I(3));
      }
      else if (op == "key") { string k = Convert.ToString(s[1]); Key(k, false); Thread.Sleep(I(2)); Key(k, true); Thread.Sleep(80); }
      else if (op == "wait") Thread.Sleep(I(1));
      else if (op == "focus") { var w = GameWin(); if (w != null) { SetForegroundWindow(w.Item1); Thread.Sleep(300); } }
      else throw new Exception("unknown step " + op);
      var parts = new List<string>(); foreach (var v in s) parts.Add(Convert.ToString(v)); log.Add(string.Join(" ", parts));
    }
    POINT c; GetCursorPos(out c);
    r["log"] = log; r["shots"] = shots; r["sizes"] = sizes; r["stopped"] = stopped; r["times"] = times;
    r["cursor"] = new int[] { c.X - Mon.Left, c.Y - Mon.Top };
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
  static byte[] WaitCool(Dictionary<string, object> q, Dictionary<string, object> r) {
    var reg = Ints(q["region"]); double min = Dbl(q, "min", 0.8); int every = Int(q, "every_ms", 200);
    if (q.ContainsKey("park") && q["park"] != null) { var pk = Ints(q["park"]); SetCursorPos(Mon.Left + pk[0], Mon.Top + pk[1]); }
    var sw = Stopwatch.StartNew(); double[] m = new double[] { -1, 0, 0 }; int looks = 0;
    var area = new Rectangle(Mon.Left + reg[0], Mon.Top + reg[1], reg[2] - reg[0], reg[3] - reg[1]);
    while (true) {
      var b = Grab(area);
      try { m = Match(Gray(b, 0, 0, b.Width, b.Height), b.Width, b.Height); } finally { b.Dispose(); }
      looks++;
      if (m[0] >= min || sw.ElapsedMilliseconds >= Int(q, "timeout_ms", 150000)) break;
      Thread.Sleep(every);
    }
    r["found"] = m[0] >= min; r["score"] = Math.Round(m[0], 4); r["at"] = new int[] { reg[0] + (int)m[1], reg[1] + (int)m[2] };
    r["waited_ms"] = sw.ElapsedMilliseconds; r["looks"] = looks; r["seen_unix_ms"] = Now();
    var full = Grab(Mon); try { return Png(full); } finally { full.Dispose(); }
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
    string ff = FindExe("ffmpeg.exe"); if (ff == null) throw new Exception("ffmpeg.exe not on PATH");
    RecOut = Writable(Str(q, "out", "")); RecErr.Clear();
    int h = Mon.Height / 2 * 2, w = Mon.Width / 2 * 2;
    var psi = new ProcessStartInfo(ff, string.Format("-y -f gdigrab -framerate {0} -offset_x {1} -offset_y {2} -video_size {3}x{4} -draw_mouse 1 -i desktop -t {5} -c:v libx264 -preset ultrafast -crf 23 -g 15 -pix_fmt yuv420p \"{6}\"",
      Int(q, "framerate", 30), Mon.Left, Mon.Top, w, h, Int(q, "secs", 180), RecOut));
    psi.UseShellExecute = false; psi.CreateNoWindow = true; psi.RedirectStandardInput = true; psi.RedirectStandardError = true; psi.RedirectStandardOutput = true;
    Rec = new Process(); Rec.StartInfo = psi;
    Rec.ErrorDataReceived += delegate(object s, DataReceivedEventArgs e) { if (e.Data != null) lock (RecErr) { if (RecErr.Length < 200000) RecErr.AppendLine(e.Data); } };
    RecSpawn = Now(); Rec.Start(); Rec.BeginErrorReadLine();
    // gdigrab stamps frames with the wall clock: its "start:" (unix seconds of the first frame) dates the video
    var sw = Stopwatch.StartNew();
    while (RecStartUnix() == null && sw.ElapsedMilliseconds < Int(q, "wait_start_ms", 0) && !Rec.HasExited) Thread.Sleep(20);
    r["spawn_unix_ms"] = RecSpawn; r["start_unix_ms"] = RecStartUnix(); r["out"] = RecOut;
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
}
