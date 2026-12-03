"""A pretend job agent for the selftest: the agent's wire protocol (helper/agent.py) served in a thread over two OS
pipes, backed by FakeHost (the pretend game PC). The harvest and apply tests run through it unchanged, so the client,
the framing and the job's agent paths (local waits, recorder) are tested without a game PC."""
import os
import sys
import threading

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
        self.start()

    def conn(self):
        return Conn(*self.client)

    def run(self):
        try:
            while True:
                m = read_msg(self.rin)
                if m is None:
                    return
                q, payload = m
                op = q.get("op")
                self.ops.append(op)
                r = {"id": q.get("id"), "ok": True, "t_unix_ms": 0}
                try:
                    data = self.dispatch(op, q, payload, r) or b""
                except Exception as e:
                    r.update(ok=False, error=f"{type(e).__name__}: {e}")
                    data = b""
                self.wout.write(pack(r, data))
                if op == "bye":
                    return
        finally:
            self.wout.close()

    def dispatch(self, op, q, payload, r):
        f = self.fake
        if op == "hello":
            if q.get("token") != self.token:
                raise PermissionError("not authorised")
            r.update(version="fake", profile=f.profile, sep="/", steam=os.path.dirname(f.userdata),
                     monitor=q.get("monitor"), game_backup_root=f.game_backup_root())
        elif op in ("bye", "now"):
            pass
        elif op == "running":
            r["running"] = f.game_running()
        elif op == "window":
            r.update(f.window_state())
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
        elif op == "steps":  # numbers arrive as text (as host.py sends them); the real agent parses them, so here too
            steps = [[int(v) if isinstance(v, str) and v.lstrip("-").isdigit() else v for v in st] for st in q["steps"]]
            res = f.desktop_steps(steps)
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
            png, looks = b"", 0
            for looks in range(1, 11):
                res = f.desktop_steps(([["move", park[0], park[1], 0]] if park else []) + [["shot", "w"]])
                png = res["shots"]["w"]
                score, at = ha.find_cool(png)
                if score >= q.get("min", 0.8):
                    break
            r.update(found=score >= q.get("min", 0.8), score=score, at=list(at), looks=looks, waited_ms=looks * 200,
                     seen_unix_ms=0)
            return png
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
        elif op == "rec_stop":
            f.events.append("rec_stop")
            r.update(exit=0, start_unix_ms=1500.0, spawn_unix_ms=1000.0, stop_unix_ms=90000.0, out=self.recording,
                     size=0, log="")
        else:
            raise ValueError(f"unknown op {op}")
        return None


class FakeAgentHost(AgentHost):
    """AgentHost over FakeAgent: the pretend game PC's paths, its mode ("fake": the harvest job writes its evidence
    only where a test asks, log_pairs) and its knobs."""

    mode = "fake"

    def __init__(self, fake, work_dir_name="ballxpit-helper"):
        self.fake = fake
        self.server = FakeAgent(fake)
        super().__init__("fake", work_dir_name, conn=self.server.conn(), token="t")

    @property
    def log_pairs(self):
        return self.fake.log_pairs
