"""A pretend job agent for the selftest: the agent's wire protocol (helper/agent.py) served in a thread over two OS
pipes, backed by FakeHost (the pretend game PC). The harvest and apply tests run through it unchanged, so the client,
the framing and the job's agent paths (local waits, recorder) are tested without a game PC."""
import io
import os
import sys
import threading

from . import aimread
from .agent import AgentHost, Conn, pack, read_msg
from .config import ROOT


class FakeAgent(threading.Thread):
    def __init__(self, fake, token="t"):
        super().__init__(daemon=True, name="fake-agent")
        self.fake, self.token = fake, token
        r1, w1 = os.pipe()  # client -> agent
        r2, w2 = os.pipe()  # agent -> client
        self.rin, self.wout = os.fdopen(r1, "rb", 0), os.fdopen(w2, "wb", 0)
        self.client = (os.fdopen(r2, "rb", 0), os.fdopen(w1, "wb", 0))
        self.ops = []        # every op served, in order (tests read it)
        self.recording = None
        # the auto-harvest's view of the PC (ops idle, guard, mem_probe; helper/autoharvest.py): the tests set these
        self.idle_ms, self.fg_is_game, self.base_state = 10 ** 7, True, 0
        self.game_time = 1.0
        # the game's harvest clock (BaseMgr.RemainingHarvestSecs) and frame time: a number, or a function called at each
        # read (a test's pretend flight); the clock_only reads are counted
        self.harvest_clock, self.harvest_dt, self.clock_reads = 0.0, 0.004, 0
        self.gathered = None   # the harvest's counters the probe reads (gold .. gem), or a function giving them at each read;
        # None: an agent that does not read them
        # the counter follower (op counter_follow): None is an agent without the op; a function giving the answer of
        # each "get" / "stop" (a dict as BxpAgent.cs CounterFollow's); the actions asked are kept
        self.counter_follow, self.counter_follow_actions = None, []
        self.guard, self.touched = False, False
        self.touch_at_op = None  # someone touches the PC when this op (counted from the guard) is served
        self.guarded_ops = 0
        self.pads_connected = 0
        self.pads_moving = False  # pads_watch: a controller in use
        # mem_aim: an error, an aim that does not follow the mouse (and what it holds), a test's change to the answer
        self.aim_error, self.aim_stuck, self.aim_held, self.aim_hook = None, False, None, None
        # the pretend game's window (tools/game_view.View): None the old 2560 x 1509 monitor; a view: the agent's client
        # mode, frames drawn as that window shows them (tools/game_view_check.synth), points in its own pixels
        self.view, self.windowed = None, False
        self.at = (137, 91)  # where that window is on the pretend desktop
        self.hook = None  # tests: called with each op before it is served (someone at the PC, a switch flipped)
        # Time.captureDeltaTime (op capture_dt, helper/fixeddt.py): the TimeManager's count and rate, what the agent
        # keeps to put back, and the knobs the tests turn (signature matches, timeScale, a restore that fails)
        self.cap = {"count": 0, "num": 0, "den": 0}
        self.cap_orig, self.cap_matches, self.cap_scale, self.cap_restore_fails = None, 1, 1.0, False
        self.cap_events = []
        self.cap_screens = []   # the pretend screen at each set (the Fast harvest's goes on in the town)
        # the aim write (op aim_write, helper/aimwrite.py): InputMgr.LastControlType, the knobs the tests turn (an error
        # before anything is pressed, a launch the game refuses, the error of a lost answer) and what was written
        self.control_type, self.aim_write_error, self.aim_write_stays = 0, None, False   # (error: (class, text))
        self.aim_written = []
        self.aim_write_actions = []          # every action asked, in order
        self.aim_write_extra = {}            # more of the launch's answer (the lock, the world clock, launch_frames)
        self.aim_write_launch_anyway = False  # an error after the key whose release launched all the same
        self.restore_leaves = 0              # what LastControlType reads after a restore
        self.aim_write_wrote = False         # an error came after the rehearsal's write (the restore then reads)
        # the memory check (op mem_expect, helper/memcheck.py): what was armed, and the knobs the tests turn (the game not
        # readable, a building that is elsewhere in the game than in the save, a state forced)
        self.exp, self.exp_unreadable, self.exp_moved, self.exp_state = None, None, None, None
        self.exp_stops = []
        self.measure_trace = None  # the text a short trace (fixeddt.measure) returns while the capture is off
        # the window's own pictures (hello "wincap", BxpAgent.cs Grab: PrintWindow): what this pretend PC can (wincap_ok),
        # and which picture calls fail ("wincap_failed", the screen's for that call): every one after wincap_fail_after,
        # or those numbered (from 1) in wincap_fail_calls
        self.wincap, self.wincap_fail_after, self.wincap_fail_calls, self.wincap_calls = False, None, (), 0
        # panel_check: what this pretend PC's screen copies do with the helper's panel ("out": leave it out, "shown":
        # show it, "black": a black box where it stands, None: no panel on the screen); panel_checks counts the calls
        self.panel_seen, self.panel_checks = None, 0
        self.start()

    def conn(self):
        return Conn(*self.client)

    @staticmethod
    def _looks(op, q, payload):
        """The agent call takes a picture inside the game window (BxpAgent.cs Grab)."""
        if op == "steps":
            return any(st and str(st[0]) == "shot" for st in (q.get("steps") or ()))
        if op == "match":
            return not payload
        return op in ("shot", "live", "menu_continue", "screens_wait", "wait_cool")

    def run(self):
        try:
            while True:
                m = read_msg(self.rin)
                if m is None:
                    return
                q, payload = m
                op = q.get("op")
                self.ops.append(op)
                if self.hook:
                    self.hook(op)
                if self.guard and op in self.INPUT_OPS:
                    self.guarded_ops += 1
                    if self.touch_at_op is not None and self.guarded_ops >= self.touch_at_op:
                        self.touched = True
                r = {"id": q.get("id"), "ok": True, "t_unix_ms": 0}
                try:
                    data = self.dispatch(op, q, payload, r) or b""
                    if self.wincap and self._looks(op, q, payload):
                        self.wincap_calls += 1
                        if (self.wincap_fail_after is not None and self.wincap_calls > self.wincap_fail_after) \
                                or self.wincap_calls in self.wincap_fail_calls:
                            r["wincap_failed"] = "the window picture was blank, the screen's was not"
                        else:
                            r["wincap_n"] = 1
                except Exception as e:
                    r.update(ok=False, error=f"{type(e).__name__}: {e}")
                    data = b""
                self.wout.write(pack(r, data))
                if op == "bye":
                    return
        finally:
            self._cap_restore("agent exit")  # the agent's Cleanup, on every way out
            self.wout.close()

    def canonical(self, op, x, y):
        """A window pixel as the pretend game's own point: on a panel (a click on a screen with panels) where that panel
        is in the 2560 x 1440 window, else the picture's point under the cursor."""
        gv = _tools("game_view")
        scr = self.fake.screen
        zones = (["centre"] if scr in ("away", "unknown", "unlock", "dialog", "dialog-short", "pause", "pause-confirm",
                                       "pause-unknown") else ["sidebar"] if scr.startswith("town") else [])
        if op == "click":
            for z in gv.ZONES:
                if z[0] in zones:
                    _, (x0, y0, x1, y1), ax, ay = z
                    X = ax * 2560 + (x + 0.5 - ax * self.view.w) / self.view.unit * 4
                    Y = 69 + ay * 1440 + (y + 0.5 - ay * self.view.h) / self.view.unit * 4
                    if x0 <= X <= x1 and y0 <= Y <= y1:
                        return round(X), round(Y)
        return self.view.from_native(x, y)

    def native(self, png):
        """The pretend 2560 x 1509 frame as the window shows it (PNG)."""
        gvc, ha = _tools("game_view_check"), _tools("harvest_aim")
        from PIL import Image
        gv = _tools("game_view")
        scr = self.fake.screen
        panels = ([gvc.SIDEBAR_PANEL] if scr.startswith("town") else [gvc.MENU_PANEL] if scr == "menu" else
                  [gvc.CENTRE_PANEL] if scr in ("away", "unknown", "unlock", "dialog", "dialog-short", "pause",
                                                "pause-confirm", "pause-unknown") else gvc.PANELS)
        was = gv.current()
        gv.set_current(None)
        im = Image.fromarray(gvc.synth(ha.load_rgb(png), self.view, panels=panels))
        gv.set_current(was)
        b = io.BytesIO()
        im.save(b, "PNG", compress_level=1)
        return b.getvalue()

    wincap_ok = True   # this pretend PC can take the game window's own pictures (hello "wincap")

    INPUT_OPS = ("steps", "click", "menu_continue", "wait_cool")  # ops whose real version sends input (PreInput)

    def dispatch(self, op, q, payload, r):
        f = self.fake
        if self.guard and self.touched and op in self.INPUT_OPS:  # the agent's PreInput
            raise RuntimeError("UserActive: someone used the PC 5 ms ago: stopped before sending input")
        if self.guard and not self.fg_is_game and op in self.INPUT_OPS:  # PreInput's foreground check
            raise RuntimeError("GameNotFront: the game is no longer the foreground window: stopped before sending input")
        if op == "idle":
            r.update(idle_ms=self.idle_ms, guard=self.guard, touched=self.guard and self.touched,
                     touched_ms_ago=5 if self.touched else None, running=f.game_running(), fg_is_game=self.fg_is_game,
                     fg_on_game_monitor=True, game_on_game_monitor=True, pads_connected=self.pads_connected,
                     pads="")
            return None
        if op == "pads_watch":
            r.update(changed=self.pads_moving, samples=int(q.get("ms", 2000)) // 50, pads_connected=self.pads_connected)
            return None
        if op == "guard":
            self.guard, self.touched, self.guarded_ops = bool(q.get("on", True)), False, 0
            r.update(guard=self.guard, idle_ms=self.idle_ms)
            return None
        if op == "capture_dt":
            return self._capture_dt(q, r)
        if op == "aim_write":
            return self._aim_write(q, r)
        if op == "mem_expect":
            self.exp = None
            if q.get("states") is None:
                r["armed"] = False
                return None
            if self.exp_unreadable:
                r.update(armed=False, why=self.exp_unreadable)
                return None
            self.exp = (list(q["states"]), {b[0]: (b[1], b[2]) for b in (q.get("town") or [])} if q.get("town") else None)
            r["armed"] = True
            now = self._exp_fails()
            if now:
                r["now"] = now
            return None
        if op == "counter_follow":
            if self.counter_follow is None:
                raise ValueError(f"unknown op {op}")
            self.counter_follow_actions.append(q.get("action"))
            if q.get("action") == "start":
                r.update(following=True, steady_s=q.get("steady_s"))
            else:
                r.update(self.counter_follow(q.get("action")))
            return None
        if op == "mem_probe":
            if self.base_state is None:
                raise RuntimeError("BaseMgr: no instance")
            # the game's clock: it moves while the game runs, not under the pause menu (helper/pause.py _running)
            if not str(getattr(self.fake, "screen", "")).startswith("pause"):
                self.game_time += 0.5
            hc = self.harvest_clock() if callable(self.harvest_clock) else self.harvest_clock
            r.update(base_state=self.base_state, remaining_secs=hc, game_time=self.game_time, game_dt=self.harvest_dt,
                     game_fixed_dt=0.02, read_ms=1.0)
            if self.gathered is not None:
                r["gathered"] = list(self.gathered() if callable(self.gathered) else self.gathered)
            if q.get("clock_only"):
                self.clock_reads += 1
                return None
            r.update(balls=0, buildings=0, building_ids=[], classes=[])
            return None
        if op == "hello":
            if q.get("token") != self.token:
                raise PermissionError("not authorised")
            r.update(version="fake", profile=f.profile, sep="/", steam=os.path.dirname(f.userdata),
                     monitor=q.get("monitor"), game_backup_root=f.game_backup_root())
            self.windowed = bool(q.get("client")) and self.view is not None
            r["client"] = self.windowed
            self.wincap = r["wincap"] = bool(q.get("wincap")) and self.windowed and self.wincap_ok
        elif op in ("bye", "now"):
            pass
        elif op == "wincap":
            self.wincap = r["wincap"] = bool(q.get("on")) and self.windowed and self.wincap_ok
        elif op == "panel_check":
            self.panel_checks += 1
            r["panel"] = self.panel_seen is not None
            if self.panel_seen is None:
                r["note"] = "no panel window"
                return b""
            from PIL import Image
            w, h = 400, 90
            game = Image.new("RGB", (w, h), (120, 90, 60))
            for x in range(0, w, 20):  # a little of the town: stripes
                game.paste((200, 170, 90), (x, 0, x + 8, h))
            screen = {"out": game, "shown": Image.new("RGB", (w, h), (30, 42, 51)),
                      "black": Image.new("RGB", (w, h), (0, 0, 0))}[self.panel_seen]
            pngs = []
            for im in (screen, game):
                b = io.BytesIO()
                im.save(b, "PNG", compress_level=1)
                pngs.append(b.getvalue())
            r.update(rect=[1000, 20, w, h], ms=40, sizes=[len(p) for p in pngs])
            return b"".join(pngs)
        elif op == "running":
            r["running"] = f.game_running()
        elif op == "window":
            r.update(f.window_state())
            if self.windowed and f.running:
                r.update(window=[*self.at, self.view.w, self.view.h], on_game_monitor=True)
        elif op == "read":
            data = f.read_file(q["path"])
            off = int(q.get("offset") or 0)
            n = q.get("length")
            r["size"] = len(data)
            return data[off:] if n is None or n < 0 else data[off:off + int(n)]
        elif op == "write":
            f.write_file(q["path"], payload)
            r["sha1"] = f.sha1(q["path"])
        elif op == "sha1":
            r["sha1"] = f.sha1(q["path"])
        elif op == "hashes":
            r["hashes"] = f.hashes(q["dir"])
        elif op == "list":
            r["files"] = f.list_dir(q["dir"])
        elif op == "exists":
            r["exists"] = f.exists(q["path"])
        elif op == "remove":
            f.remove(q["path"])
        elif op == "replace":
            f.replace(q["src"], q["dst"])
        elif op == "touch":
            f.touch_now(q["path"])
        elif op == "makedirs":
            f.makedirs(q["path"])
        elif op == "copy_files":
            r["hashes"] = f.copy_files(q["src"], q["dst"])
        elif op == "find_caches":
            r["paths"] = f.find_remotecaches(q["userdata"])
        elif op == "snapshot":
            meta = q.get("meta") or ""
            s = f.snapshot(os.path.dirname(meta) if meta else None, q.get("caches") or [])
            r.update(running=s["running"], save=s["save"], caches=s["caches"])
        elif op == "quit":
            ok, out = f.quit_game(q.get("timeout_ms", 60000) / 1000)
            r["out"] = out
        elif op == "launch":
            ok, out = f.launch_game(q.get("timeout_ms", 120000) / 1000)
            r["out"] = out
        elif op == "menu_continue":
            res = f.menu_continue(q)
            if q.get("log_path"):  # the pretend game writes a new Player.log at the load: none counted before it
                res["log_count"] = 0
            png = res.pop("screenshot", None)
            r.update(res)
            return png
        elif op == "shot":
            return f.screenshot()
        elif op == "steps" and self.windowed:
            if q.get("client") and q["client"] != [self.view.w, self.view.h]:
                raise RuntimeError("the game window is not the one the steps were made for: refused, nothing run")
            names, pngs, stopped, log = [], [], None, []
            for st in q["steps"]:  # one at a time: a click's panel depends on the screen it is made on
                st = [int(v) if isinstance(v, str) and v.lstrip("-").isdigit() else v for v in st]
                if st[0] in ("move", "click", "click_here", "wheel"):
                    if not self.view.inside(st[1], st[2]):
                        raise RuntimeError(f"point {st[1]},{st[2]} is outside the game window: refused")
                    st[1:3] = self.canonical(st[0], st[1], st[2])
                res = f.desktop_steps([st])
                log += res["log"]
                for n, png in res["shots"].items():
                    names.append(n)
                    pngs.append(self.native(png))
                stopped = res["stopped"]
                if stopped:
                    break
            x, y = self.view.to_native(*f.cursor)
            r.update(log=log, stopped=stopped, cursor=[x, y], shots=names, sizes=[len(p) for p in pngs], times={})
            return b"".join(pngs)
        elif op == "steps":  # numbers arrive as text (as host.py sends them); the real agent parses them, so here too
            steps = [[int(v) if isinstance(v, str) and v.lstrip("-").isdigit() else v for v in st] for st in q["steps"]]
            def before(op):   # BxpAgent.Steps: the check before each click, tap, wheel turn and key, in the one list
                if not self.exp or op not in ("click", "click_here", "tap", "wheel", "key"):
                    return None
                why = self._exp_fails()
                if why:
                    self.exp_stops.append((op, why))
                    return "memory: " + why
                return None
            f.before_input = before
            try:
                res = f.desktop_steps(steps)
            finally:
                f.before_input = None
            names = list(res["shots"])
            r.update(log=res["log"], stopped=res["stopped"], cursor=res["cursor"], shots=names,
                     sizes=[len(res["shots"][n]) for n in names], times={})
            return b"".join(res["shots"][n] for n in names)
        elif op == "click":
            r["out"] = f.click(q["x"], q["y"])
        elif op == "set_template":
            pass
        elif op == "wait_cool":  # the pretend screen, looked at until a Cool button shows (or 10 looks)
            sys.path.insert(0, os.path.join(ROOT, "tools"))
            import harvest_aim as ha
            park = q.get("park")
            if park and self.windowed:
                park = self.view.from_native(*park)
                park = [round(v) for v in park]
            png, looks = b"", 0
            for looks in range(1, 11):
                res = f.desktop_steps(([["move", park[0], park[1], 0]] if park else []) + [["shot", "w"]])
                png = res["shots"]["w"]
                score, at = ha.find_cool(png)
                if score >= q.get("min", 0.8):
                    break
            r.update(found=score >= q.get("min", 0.8), score=score, at=list(at), looks=looks, waited_ms=looks * 200,
                     seen_unix_ms=0)
            return self.native(png) if self.windowed else png
        elif op == "wait_change":
            now = f.sha1(q["path"])
            r.update(changed=now != q.get("sha1"), sha1=now, waited_ms=0)
        elif op == "wait_text":
            p = q["path"]
            text = f.read_file(p).decode("utf-8", "replace") if f.exists(p) else ""
            r.update(found=text.count(q["text"]) >= int(q.get("min_count") or 1), waited_ms=0)
            return text.encode("utf-8")
        elif op == "rec_start":  # an empty pretend video where the real one would be
            self.recording = q["out"]
            os.makedirs(os.path.dirname(q["out"]), exist_ok=True)
            open(q["out"], "wb").close()
            f.events.append("rec_start")
            r.update(spawn_unix_ms=1000.0, start_unix_ms=1500.0, out=q["out"])
        elif op == "mem_aim":   # the aim the game would launch with (helper/aimread.py): read-only
            if self.aim_error:
                raise RuntimeError(self.aim_error)
            if f.screen != "harvest":
                raise RuntimeError("BaseMgr.CurState is 0, not kAimWorkers (4): the game is not in harvest mode")
            aim, mouse, launcher = f.game_aim()
            if self.aim_stuck:   # a gamepad used last: the aim and the cursor position do not follow the mouse
                self.aim_held = self.aim_held or (aim, mouse)
                aim, mouse = self.aim_held
            r.update(aim_bits=[aimread.bits_of(v) for v in aim], angle_deg=aimread.angle(aim),
                     mouse_bits=[aimread.bits_of(v) for v in mouse], launcher=list(launcher),
                     cursor=list(self.view.to_native(*f.cursor) if self.windowed else f.cursor),
                     frames=3, waited_ms=12.0, game_time=1.0)
            if self.aim_hook:
                self.aim_hook(r)
        elif op == "mem_trace_start":  # the read-only memory trace: a pretend one of two frames
            f.events.append("mem_trace_start")
            r.update(buildings=99, t0_unix_ms=0)
        elif op == "mem_trace_stop":
            f.events.append("mem_trace_stop")
            if self.measure_trace is not None and self.cap["count"] == 0 and "measured" not in f.events:
                f.events.append("measured")  # the first trace of the job: the frame-rate measurement
                r.update(samples=1, torn=0, error=None, t0_unix_ms=0, stop_unix_ms=1200)
                return self.measure_trace.encode("utf-8")
            r.update(samples=2, torn=0, error=None, t0_unix_ms=0, stop_unix_ms=1000)
            return (b"# fake trace\nF,0,0.0,0.0166,0.02,1,30,2\nF,16,0.0166,0.0166,0.02,1,29.98,2\n")
        elif op == "rec_stop":
            f.events.append("rec_stop")
            r.update(exit=0, start_unix_ms=1500.0, spawn_unix_ms=1000.0, stop_unix_ms=90000.0, out=self.recording,
                     size=0, log="")
        else:
            raise ValueError(f"unknown op {op}")
        return None


    def _cap_state(self, r, prefix=""):
        c = self.cap
        r.update({prefix + "count": c["count"], prefix + "num": c["num"], prefix + "den": c["den"],
                  prefix + "value": 0.0 if not c["num"] else c["count"] * c["den"] / c["num"]})

    def _cap_restore(self, why, r=None):
        r = {} if r is None else r
        if self.cap_orig is None:
            r.update(restored=False, note="nothing set by this agent")
            return
        self.cap = dict(self.cap_orig, count=0)
        self.cap_orig = None
        self.cap_events.append(("restore", why))
        self._cap_state(r, "after_")
        r.update(restored=True, log=[f"restore ({why}): wrote count 0", f"read back count {self.cap['count']}"])

    class AimStop(Exception):
        pass

    class AimUnconfirmed(Exception):
        pass

    class AimPressed(Exception):
        pass

    def _exp_fails(self):
        """BxpAgent.ExpFails on the pretend game: its screen as a BaseMgr.CurState, its save as the town."""
        from . import memcheck
        from .fakehost import _parsed
        f = self.fake
        states, town = self.exp
        state = self.exp_state if self.exp_state is not None else {
            "harvest": 4, "harvest-moved": 4, "running": 5, "dialog": 12 if f.launched_aim else 0,
            "away": 15, "unknown": 15}.get(f.screen, 0)   # While You Were Gone: kBaseReturn (memcheck.BASE_RETURN)
        if state not in states:
            return f"BaseMgr.CurState is {state}, not {' or '.join(map(str, states))}"
        if town:
            got = {b[0]: (b[1], b[2]) for b in memcheck.town_of(_parsed(open(f.meta(), "rb").read()))}
            if self.exp_moved is not None:   # this building elsewhere in the game
                got[self.exp_moved] = (0, 0)
            if got != town:
                bad = next((k for k in town if got.get(k) != town[k]), None)
                return f"building {bad} is at another tile in the game"
        return None

    def _aim_write(self, q, r):
        """BxpAgent.AimWrite on a pretend game: the aim as written, launched by the Shoot key."""
        f = self.fake
        lay = q["layout"]
        if (lay.get("InputMgr_LastControlType"), lay.get("BasePlayer_lastAimDir")) != (0x28, 0x3C):
            raise self.AimUnconfirmed("the layout puts LastControlType / _lastAimDir elsewhere: refused")
        state = {"harvest": 4, "running": 5}.get(f.screen, 0)
        self.aim_write_actions.append(q["action"])
        if self.aim_write_error and self.aim_write_error[0] is ValueError:   # an agent without the op
            raise ValueError(self.aim_write_error[1])
        if q["action"] == "restore":   # BxpAgent: reads only when it wrote (the rehearsal of a failed launch)
            wrote = self.aim_write_wrote
            r.update(wrote=wrote, **({"restored": True, "control_type": self.restore_leaves} if wrote else {}))
            return None
        r.update(shoot_keys=[41], state=state, control_type=self.control_type, preview_enabled=True)
        if q["action"] == "get":
            return None
        if state != 4:
            raise self.AimStop(f"BaseMgr.CurState is {state}, not kAimWorkers (4): the game is not in harvest mode")
        if self.exp and self._exp_fails():
            raise self.AimStop("memory: " + self._exp_fails())
        if self.control_type != 0:
            raise self.AimStop(f"LastControlType is {self.control_type}, not mouse and keyboard (0): refused")
        if self.aim_write_error:
            if self.aim_write_launch_anyway:
                f.launched_aim, f.screen, f.running_shots = tuple(aimread.f32(b) for b in q["bits"]), "running", 0
                f.save_nudge = 1e-4
            raise self.aim_write_error[0](self.aim_write_error[1])
        cur = self.view.to_native(*f.cursor) if self.windowed else f.cursor
        if list(q["cursor"]) != list(cur):
            raise self.AimStop(f"the cursor is at {cur}: someone moved the mouse")
        aim = tuple(aimread.f32(b) for b in q["bits"])
        self.aim_written.append(list(q["bits"]))
        f.events.append("aim_write launch")
        if not self.aim_write_stays:
            f.launched_aim, f.screen, f.running_shots = aim, "running", 0
            f.save_nudge = 1e-4
        r.update(key=32, control_type_key_down=0, aim_before_up=list(q["bits"]), aim_after=list(q["bits"]),
                 state_after=4 if self.aim_write_stays else 5, control_type_after=1, control_type_end=0, restored=True,
                 launched=not self.aim_write_stays, down_unix_ms=1.0, up_unix_ms=2.0,
                 log=["wrote LastControlType 1", "restore: LastControlType 1 -> 0, read back 0"])
        r.update(self.aim_write_extra)
        return None

    def _capture_dt(self, q, r):
        """BxpAgent.CaptureDt's checks and writes on a pretend TimeManager."""
        from . import fixeddt
        for k, v in fixeddt.LAYOUT.items():
            if q.get(k) != v:
                raise RuntimeError(f"layout {k} differs")
        action = q.get("action")
        if action == "restore" and not q.get("force"):
            if self.cap_restore_fails:
                raise RuntimeError("write failed at 0x1234 (5)")
            self._cap_restore("asked", r)
            return None
        r.update(set_matches=self.cap_matches, get_matches=self.cap_matches, time_scale=self.cap_scale)
        if self.cap_matches != 1:
            raise RuntimeError(f"signature: {self.cap_matches} setter and {self.cap_matches} getter matches in "
                               "UnityPlayer.dll (want 1 and 1: a game update?)")
        if self.cap_scale != 1.0:
            raise RuntimeError(f"Time.timeScale is {self.cap_scale}, not 1: refused")
        r.update(set_rva="0xb7e00", get_rva="0xb7db0", global_rva="0x1f23ab8")
        self._cap_state(r)
        if action == "get":
            return None
        if action == "restore":  # force
            if self.cap["count"] == 0:
                r.update(restored=False, note="already 0")
                return None
            self.cap_orig = dict(self.cap)
            self._cap_restore("asked (force)", r)
            return None
        if self.cap_orig is not None:
            raise RuntimeError("already set by this agent: restore first")
        if self.cap["count"] != 0:
            raise RuntimeError(f"captureDeltaTime is not 0 (count {self.cap['count']}): refused")
        count = int(q["count"])
        if not 0 < count <= q["rate"] // 10:
            raise RuntimeError(f"count must be in [1, {q['rate'] // 10}] (up to 0.1 s), not {count}")
        self.cap_orig = dict(self.cap)
        self.cap = {"count": count, "num": q["rate"], "den": 1}
        self.cap_events.append(("set", count))
        self.cap_screens.append(self.fake.screen)
        self.fake.events.append("capture_dt set")
        self._cap_state(r, "after_")
        r.update(set_count=count, hold_secs=q.get("hold_secs"),
                 log=[f"wrote count {count} at TimeManager+0x170", f"read back count {count}"])
        return None


def _tools(name):
    d = os.path.join(ROOT, "tools")
    if d not in sys.path:
        sys.path.insert(0, d)
    import importlib
    return importlib.import_module(name)


class FakeAgentHost(AgentHost):
    """AgentHost over FakeAgent: the pretend game PC's paths, its mode ("fake": the harvest job writes its evidence
    only where a test asks, log_pairs) and its knobs."""

    mode = "fake"

    def __init__(self, fake, work_dir_name="ballxpit-helper", view=None):
        self.fake = fake
        self.server = FakeAgent(fake)
        self.server.view = view
        super().__init__("fake", work_dir_name, conn=self.server.conn(), token="t")

    @property
    def log_pairs(self):
        return self.fake.log_pairs
