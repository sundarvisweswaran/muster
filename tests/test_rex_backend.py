"""Config `backend = "rex"`: the watcher, Scribe's intake sessions, recovery and stop on a Rex-only host."""
import json
import os
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


muster = runpy.run_path(str(Path(__file__).resolve().parents[1] / "bin" / "muster"))
runtime = muster["herd"].__globals__
RUNNING, REX_ORIGIN = muster["RUNNING"], muster["REX_ORIGIN"]


class FakeRex:
    """The Rex server as Muster sees it: sessions, their blocks, and which blocks still run a program."""

    def __init__(self):
        self.sessions: dict[str, list[str]] = {}
        self.running: set[str] = set()
        self.calls: list[tuple] = []
        self.me = {}  # what `rex whoami` answers
        self.fail = ""

    def __call__(self, *args):
        self.calls.append(args)
        if self.fail and args[0] == self.fail:
            raise RuntimeError(f"rex {args[0]}: server refused")
        if args[0] == "whoami":
            return self.me
        if args[0] == "ls":
            return {"sessions": [{"session_id": s} for s in self.sessions]}
        if args[:2] == ("block", "ls"):
            return {"blocks": [{"block_id": b} for b in self.sessions[args[3]]]}
        if args[:2] == ("block", "call"):
            return {"child": {"pid": 1}} if args[5] in self.running else {}
        if args[:2] == ("block", "close"):
            for b in args[4:]:
                self.sessions[args[3]].remove(b)
            return {}
        if args[0] == "new":
            self.sessions["new-session"] = ["new-block"]
            return {"session_id": "new-session", "initial_windows": [{"block_ids": ["new-block"]}]}
        if args[:2] == ("window", "new"):
            return {"window_id": "new-tab", "block_ids": ["new-block"]}
        if args[0] == "run":
            return {"block_ids": ["new-block"]}
        return {}

    def last(self, *head: str) -> tuple:
        return next(c for c in reversed(self.calls) if c[:len(head)] == head)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        self.root = home / "code" / "specs"
        self.spec = self.root / "billing-export"
        self.spec.mkdir(parents=True)
        (self.spec / "spec.md").write_text("| **Status** | Ready |\n")
        self.cfg_dir = home / "config"
        (self.cfg_dir / "omp").mkdir(parents=True)
        for name in ("rex.ts", "rex.yml"):
            (self.cfg_dir / "omp" / name).touch()
        self.cfg = {"spec_roots": [str(self.root)], "backend": "rex", "max_herds": 2,
                    "roles": {"scribe": {"command": "omp --model cheap"}, "intake": {"command": "omp --model m"}}}
        self.rex = FakeRex()
        self.hc = Mock(return_value={})
        self.patch(CFG_DIR=self.cfg_dir, config=lambda: self.cfg, rex=self.rex, hc=self.hc, rex_roles=lambda: {},
                   hc_herders=lambda **_: [], live_terminals=lambda **_: [], role_prompt=lambda role: f"<{role} prompt>")
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for name in ("REX_BLOCK", "HC_TERMINAL_ID", "MUSTER_REX_ORIGIN_INBOX", "MUSTER_INTAKE"):
            os.environ.pop(name, None)

    def patch(self, **names):
        patcher = patch.dict(runtime, names)
        patcher.start()
        self.addCleanup(patcher.stop)

    def in_pane(self, block: str, session: str, **env: str) -> None:
        """Run the next calls as if typed in that Rex pane."""
        self.rex.sessions.setdefault(session, []).append(block)
        self.rex.me = {"block_id": block, "session_id": session}
        os.environ.update(REX_BLOCK=block, **env)

    def leave_pane(self) -> None:
        os.environ.pop("REX_BLOCK")

    def record(self) -> Path:
        return muster["rex_record"](self.spec)


class TicketTests(Base):
    def test_intake_session_opens_in_rex_and_can_be_the_origin_of_its_herd(self):
        out = muster["ticket"]("ALIB-7", "https://linear.app/x/issue/ALIB-7/y", "fix-export")
        d = self.root / "ALIB-7-fix-export"
        self.assertIn("Rex session new-session", out)
        self.hc.assert_not_called()
        launch = self.rex.last("new")
        self.assertEqual(launch[1], "muster-alib-7-fix-export")
        env = dict(a.split("=", 1) for a in launch if a.startswith("MUSTER_"))
        self.assertEqual(env["MUSTER_ROLE"], "Intake")
        self.assertEqual(env["MUSTER_INTAKE"], "ALIB-7")
        self.assertEqual(env["MUSTER_REX_INBOX"], env["MUSTER_REX_ORIGIN_INBOX"])  # Herder's reports reach the agent
        self.assertTrue(Path(env["MUSTER_REX_INBOX"]).is_dir())
        self.assertIn(f"Spec dir D: `{d}`", launch[-1])
        self.assertTrue(launch[-1].startswith("<intake prompt>"))
        self.assertIn("m", launch)  # the intake role's model, not Scribe's cheap one
        self.assertNotIn("cheap", launch)

    def test_a_session_rex_refused_leaves_the_ticket_unclaimed(self):
        self.rex.fail = "new"
        with self.assertRaisesRegex(RuntimeError, "could not start an intake session for ALIB-7"):
            muster["ticket"]("ALIB-7", "https://linear.app/x/issue/ALIB-7/y", "fix-export")
        self.assertFalse((self.root / "ALIB-7-fix-export").exists())


class OriginTests(Base):
    def queue_from_intake_pane(self) -> None:
        self.cfg["max_herds"] = 0
        self.patch(running_herds=lambda: [], rex_jobs=lambda: [])
        self.in_pane("intake-pane", "intake-session", MUSTER_REX_ORIGIN_INBOX="/inbox", MUSTER_INTAKE="ALIB-7")
        self.assertIn("queued #1", muster["herd"](self.spec))
        self.leave_pane()  # the watcher starts it later, from no pane

    def test_a_queued_herd_still_opens_beside_the_pane_that_started_it(self):
        self.queue_from_intake_pane()
        job = muster["rex_start"](self.spec)
        launch = self.rex.last("window", "new")
        self.assertEqual(launch[2:5], ("muster-billing-export", "-s", "intake-session"))
        for want in ("MUSTER_REX_ORIGIN_BLOCK=intake-pane", "MUSTER_REX_ORIGIN_INBOX=/inbox", "MUSTER_REX_ORIGIN_INTAKE=1"):
            self.assertIn(want, launch)
        self.assertEqual(job["session"], "intake-session")

    def test_an_origin_pane_closed_meanwhile_is_not_joined(self):
        self.queue_from_intake_pane()
        self.rex.sessions["intake-session"].remove("intake-pane")
        muster["rex_start"](self.spec)
        self.assertFalse(any(a.startswith("MUSTER_REX_ORIGIN_") for a in self.rex.last("new")))

    def test_a_status_set_by_hand_forgets_an_earlier_origin(self):
        self.queue_from_intake_pane()
        (self.spec / ".muster-queued").unlink()
        (self.spec / "spec.md").write_text("| **Status** | Herd |\n")
        self.cfg.update(trigger="Herd", max_herds=2)
        self.patch(drain_queue=Mock(), recover=Mock(), notify_blocked=Mock(), time=Mock(sleep=Mock(side_effect=KeyboardInterrupt),
                                                                                         time=lambda: 0, strftime=lambda *_: ""))
        with self.assertRaises(KeyboardInterrupt):
            muster["watch"]()
        self.assertFalse((self.spec / REX_ORIGIN).exists())
        self.assertFalse(any(a.startswith("MUSTER_REX_ORIGIN_") for a in self.rex.last("new")))


class RecoverTests(Base):
    def interrupted(self, session_alive: bool = True) -> Path:
        """A Rex herd whose Herder died: marker and record are there, the Herder pane is gone."""
        run_dir = self.record().parent / "run-1"
        (run_dir / "herder").mkdir(parents=True)
        (self.spec / RUNNING).write_text(json.dumps({"restarts": 0, "rex": True}))
        self.record().write_text(json.dumps({"dir": str(self.spec), "label": "muster-billing-export", "run": str(run_dir),
                                             "session": "herd-session", "block": "dead-herder"}))
        if session_alive:
            self.rex.sessions["herd-session"] = ["tinker-pane", "nitpick-pane"]
            self.rex.running = {"tinker-pane"}
            (run_dir / "blocks.json").write_text(json.dumps({"plotter": "plotter-pane", "tinker": "tinker-pane",
                                                             "nitpick": "nitpick-pane"}))
        return run_dir

    def test_the_watcher_restarts_a_dead_rex_herder_in_rex(self):
        self.interrupted()
        start = Mock()
        self.patch(start=start)
        muster["recover"](self.cfg)
        start.assert_not_called()
        self.assertEqual(json.loads((self.spec / RUNNING).read_text()), {"restarts": 1, "rex": True})
        self.assertEqual(self.rex.last("run")[1:3], ("-s", "herd-session"))

    def test_a_running_rex_herder_is_left_alone(self):
        self.interrupted()
        self.rex.sessions["herd-session"].append("dead-herder")
        self.rex.running.add("dead-herder")
        muster["recover"](self.cfg)
        self.assertFalse([c for c in self.rex.calls if c[0] in ("run", "new")])

    def test_restart_keeps_the_run_dir_when_the_session_survived(self):
        run_dir = self.interrupted()
        job = muster["rex_start"](self.spec)
        self.assertEqual((job["run"], job["session"], job["block"]), (str(run_dir), "herd-session", "new-block"))
        self.assertEqual(self.rex.last("run")[-1], str(run_dir))
        self.assertEqual(json.loads(self.record().read_text()), job)

    def test_restart_after_the_session_is_gone_starts_a_new_one(self):
        run_dir = self.interrupted(session_alive=False)
        job = muster["rex_start"](self.spec)
        self.assertEqual(job["session"], "new-session")
        self.assertNotEqual(job["run"], str(run_dir))

    def test_new_herder_takes_over_the_agents_still_running_and_starts_the_rest(self):
        run_dir = self.interrupted()
        self.in_pane("new-herder", "herd-session")
        session = muster["RexSession"](run_dir)
        self.assertEqual(session.blocks, {"tinker": "tinker-pane"})  # Plotter's pane is closed, Nitpick's agent exited
        self.assertEqual(self.rex.last("api")[4], "session.detach_block")
        herder = muster["Herder"](self.spec, session)
        herder.resumed = True
        session.launch = Mock(return_value="fresh-pane")
        herder.launch("tinker", "task")
        session.launch.assert_not_called()
        herder.launch("nitpick", "task")
        self.assertIn("starting again after this herd was interrupted", session.launch.call_args.args[3])
        self.assertEqual(herder.members, {"tinker": "tinker-pane", "nitpick": "fresh-pane"})


class StopAndCloseTests(Base):
    def test_stop_ends_the_herder_closes_the_role_panes_and_blocks_recovery(self):
        run_dir = RecoverTests.interrupted(self)
        (run_dir / "herder.pid").write_text("4242\n")
        self.rex.sessions["herd-session"].append("plotter-pane")
        killed = Mock()
        self.patch(os=Mock(kill=killed, environ=os.environ, fsencode=os.fsencode))
        out = muster["stop"](self.spec)
        self.assertEqual(killed.call_args.args[0], 4242)
        self.assertEqual(self.rex.sessions["herd-session"], [])
        self.assertIn("closed 4 terminal(s)", out)
        self.assertFalse((self.spec / RUNNING).exists())
        self.assertFalse(self.record().exists())
        muster["recover"](self.cfg)
        self.assertFalse([c for c in self.rex.calls if c[0] in ("run", "new")])

    def test_only_an_intake_origin_is_closed_when_the_prs_are_done(self):
        for intake, left in (("1", []), ("", ["origin-pane"])):
            self.rex.calls.clear()
            self.rex.sessions["s"] = ["origin-pane"]
            self.in_pane("herder-pane", "s", MUSTER_REX_ORIGIN_BLOCK="origin-pane", MUSTER_REX_ORIGIN_INTAKE=intake)
            run_dir = self.record().parent / f"run-{intake}"
            run_dir.mkdir(parents=True)
            herder = muster["Herder"](self.spec, muster["RexSession"](run_dir))
            herder.tell_origin = herder.send = Mock()
            self.patch(watch_prs=Mock())
            herder.watch_shipped([Mock(url="u", d=self.spec, meta={"branch": "b", "base": "main", "checkout": "/c"})])
            self.assertEqual([b for b in self.rex.sessions["s"] if b == "origin-pane"], left)
            herder.rex.end()  # the emptied intake session is ended; a person's session never is
            self.assertEqual(bool([c for c in self.rex.calls if c[0] == "kill"]), bool(intake))
            self.rex.sessions["s"].clear()


if __name__ == "__main__":
    unittest.main()
