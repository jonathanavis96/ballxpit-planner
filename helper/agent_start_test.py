"""helper/agent.py connect_ssh: a start whose loopback bind Windows refuses (a reserved range) is retried on another
port; any other start failure is not. Offline: subprocess.Popen and random.randint are mocked.

    python3 -m unittest helper.agent_start_test
"""
import io
import random
import unittest
from unittest import mock

from . import agent


class FakeProc:
    """An ssh relay whose stdout says `out` and stderr `err`."""

    def __init__(self, out, err=b""):
        self.stdout = io.BytesIO(out)
        self.stderr = io.BytesIO(err)
        self.killed = self.waited = False

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        self.waited = True
        return 0


class StartRetryTest(unittest.TestCase):
    def run_start(self, outputs, ports=(50001, 50002, 50003)):
        """connect_ssh with one FakeProc per start (outputs: (stdout, stderr) each). Returns (result or exception,
        the remote port each start forwarded to, the procs)."""
        procs, rports = [], []

        def popen(cmd, **kw):
            rports.append(int(cmd[cmd.index("-L") + 1].rsplit(":", 1)[1]))
            procs.append(FakeProc(*outputs[len(procs)]))
            return procs[-1]
        with mock.patch.object(agent, "copy_agent_files") as cp, \
                mock.patch.object(agent.subprocess, "Popen", side_effect=popen), \
                mock.patch.object(random, "randint", side_effect=list(ports)), \
                mock.patch.object(agent, "_free_port", return_value=40000), \
                mock.patch.object(agent.socket, "create_connection"), \
                mock.patch.object(agent, "Conn", return_value=mock.MagicMock()):
            try:
                res = agent.connect_ssh("host", "work", ready_timeout=5)
            except Exception as e:  # noqa: BLE001 - returned for the test to check
                res = e
        cp.assert_called_once()  # the files are copied once, not per try
        return res, rports, procs

    def test_plain_failure_not_retried(self):
        res, rports, procs = self.run_start([(b"", b"ssh: connect to host gamepc port 22: Connection timed out\n")])
        self.assertIsInstance(res, agent.HostError)
        self.assertNotIsInstance(res, agent.AgentNotStarted)
        self.assertIn("Connection timed out", str(res))
        self.assertEqual(rports, [50001])
        self.assertTrue(procs[0].killed and procs[0].waited)  # killed and reaped

    def test_bind_refused_retried_on_another_port(self):
        refused = (b"BXPB" + b"bind-refused 10013 An attempt was made to access a socket in a way forbidden", b"")
        conn, token = self.run_start([refused, (agent.READY, b"")])[0]
        self.assertEqual(len(token), 32)
        res, rports, procs = self.run_start([refused, refused, (agent.READY, b"")])
        self.assertIsInstance(res, tuple)
        self.assertEqual(rports, [50001, 50002, 50003])  # a different port each try
        self.assertTrue(all(p.killed and p.waited for p in procs[:2]))
        self.assertFalse(procs[2].killed)

    def test_gives_up_after_the_tries_with_each_port_and_error(self):
        outs = [(b"BXPBbind-refused 10013 forbidden", b""), (b"BXPBbind-refused 10048 in use", b""),
                (b"BXPBbind-refused 10013 forbidden again", b"")]
        res, rports, _ = self.run_start(outs)
        self.assertIsInstance(res, agent.HostError)
        self.assertEqual(rports, [50001, 50002, 50003])
        for port, text in zip(rports, ("10013 forbidden", "10048 in use", "forbidden again")):
            self.assertIn(f"port {port}: bind-refused", str(res))
            self.assertIn(text, str(res))

    def test_failure_after_a_refusal_stops_the_retries(self):
        res, rports, _ = self.run_start([(b"BXPBbind-refused 10013 forbidden", b""), (b"", b"Permission denied\n")])
        self.assertNotIsInstance(res, agent.AgentNotStarted)
        self.assertIn("Permission denied", str(res))
        self.assertEqual(rports, [50001, 50002])


if __name__ == "__main__":
    unittest.main()
