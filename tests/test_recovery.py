import json
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


muster = runpy.run_path(str(Path(__file__).resolve().parents[1] / "bin" / "muster"))
runtime = muster["herd"].__globals__
RUNNING = muster["RUNNING"]


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "specs"
        self.spec = self.root / "billing-export"
        self.spec.mkdir(parents=True)
        (self.spec / "spec.md").write_text("| **Status** | In progress (muster) |\n")
        self.cfg = {"spec_roots": [str(self.root)]}

    def patch(self, **names):
        patcher = patch.dict(runtime, names)
        patcher.start()
        self.addCleanup(patcher.stop)

    def herder(self, resumed: bool = False):
        herder = muster["Herder"](self.spec)
        herder.resumed = resumed
        herder.tell_origin = Mock()
        return herder


class RecoverTests(Base):
    """The watcher restarts a Herder that died, and only that."""

    def setUp(self):
        super().setUp()
        self.start = Mock(return_value="t5")
        self.live: list[dict] = []
        self.patch(start=self.start, live_terminals=lambda **labels: self.live)

    def test_a_herd_whose_herder_is_alive_is_left_alone(self):
        (self.spec / RUNNING).write_text('{"restarts": 0}\n')
        self.live = [{"address": "t1", "labels": {"muster.spec": str(self.spec), "muster.role": "herder"}}]
        muster["recover"](self.cfg)
        self.assertFalse(self.start.called)

    def test_a_finished_or_never_started_herd_is_not_restarted(self):
        muster["recover"](self.cfg)
        self.assertFalse(self.start.called)

    def test_a_dead_herder_is_restarted_for_herds_and_pr_watches(self):
        notes = self.root / "prs" / "app-pr7"
        notes.mkdir(parents=True)
        for d in (self.spec, notes):
            (d / RUNNING).write_text('{"restarts": 0}\n')
        muster["recover"](self.cfg)
        self.assertEqual(sorted(c.args[0] for c in self.start.call_args_list), sorted([self.spec, notes]))
        self.assertEqual(json.loads((self.spec / RUNNING).read_text()), {"restarts": 1})

    def test_it_gives_up_after_three_restarts_and_says_so_in_the_spec(self):
        (self.spec / RUNNING).write_text('{"restarts": 3}\n')
        muster["recover"](self.cfg)
        self.assertFalse(self.start.called)
        self.assertFalse((self.spec / RUNNING).exists())
        self.assertIn("Muster failed: Herder died", (self.spec / "spec.md").read_text())


class MarkerTests(Base):
    """A Herder leaves its marker behind only when it is cut off."""

    def run_with(self, body):
        seen = {}

        class Fake(muster["Herder"]):
            def run(herder):
                seen["resumed"] = herder.resumed
                seen["marker"] = (self.spec / RUNNING).exists()
                body()

            def close(herder):
                pass

            def tell_origin(herder, *a, **k):
                pass

        self.patch(Herder=Fake)
        muster["run"](self.spec)
        return seen

    def test_marker_is_there_while_running_and_gone_after_a_normal_end(self):
        seen = self.run_with(lambda: None)
        self.assertEqual(seen, {"resumed": False, "marker": True})
        self.assertFalse((self.spec / RUNNING).exists())

    def test_an_error_herder_reports_itself_is_not_a_crash_to_recover(self):
        def boom():
            raise RuntimeError("gh is down")
        self.run_with(boom)
        self.assertFalse((self.spec / RUNNING).exists())
        self.assertIn("Muster failed: gh is down", (self.spec / "spec.md").read_text())

    def test_a_marker_left_by_a_dead_herder_makes_the_next_one_resume(self):
        (self.spec / RUNNING).write_text('{"restarts": 1}\n')
        self.assertTrue(self.run_with(lambda: None)["resumed"])


class ResumeTests(Base):
    """A restarted Herder reads the gates from the files, because the messages it missed are gone."""

    def start(self, resumed: bool, **files: str) -> tuple[list[str], Mock, Mock]:
        for name, text in files.items():
            (self.spec / name.replace("_", ".")).write_text(text)
        herder = self.herder(resumed)
        launched: list[str] = []
        herder.prepare_worktrees = Mock(return_value="/wt")
        herder.open_spec = Mock()
        herder.launch = lambda role, task: (launched.append(role), herder.members.__setitem__(role, role))
        herder.messages = lambda: iter(())
        herder.signed_off, herder.watch_shipped = Mock(), Mock()
        herder.run()
        return launched, herder.signed_off, herder.watch_shipped

    def test_a_fresh_herd_starts_at_planning_whatever_an_earlier_run_left_behind(self):
        launched, signed_off, _ = self.start(False, PLAN_md="Status: FINAL\n", IMPL_md="done\n", VERDICT_md="Verdict: SIGNED-OFF\n")
        self.assertEqual(launched, ["plotter"])
        self.assertFalse(signed_off.called)

    def test_resumes_at_building(self):
        launched, signed_off, _ = self.start(True, PLAN_md="Status: FINAL\n")
        self.assertEqual(launched, ["plotter", "tinker"])
        self.assertFalse(signed_off.called)

    def test_resumes_at_verifying_while_nitpick_still_rejects(self):
        launched, signed_off, _ = self.start(True, PLAN_md="Status: FINAL\n", IMPL_md="done\n", VERDICT_md="Verdict: REJECTED\n")
        self.assertEqual(launched, ["plotter", "tinker", "nitpick"])
        self.assertFalse(signed_off.called)

    def test_a_sign_off_that_was_never_shipped_is_shipped(self):
        _, signed_off, watch = self.start(True, PLAN_md="Status: FINAL\n", IMPL_md="done\n", VERDICT_md="Verdict: SIGNED-OFF\n")
        self.assertTrue(signed_off.called)
        self.assertFalse(watch.called)

    def test_a_shipped_herd_goes_back_to_watching_its_prs_without_reporting_twice(self):
        (self.spec / ".muster-watching.json").write_text(json.dumps(["/notes/app-pr7"]))
        self.patch(gh=Mock(return_value={"login": "me"}), PrWatch=lambda d, login: (d, login))
        _, signed_off, watch = self.start(True, PLAN_md="Status: FINAL\n", IMPL_md="done\n", VERDICT_md="Verdict: SIGNED-OFF\n")
        self.assertEqual(watch.call_args.args, ([(Path("/notes/app-pr7"), "me")],))
        self.assertFalse(signed_off.called, "a second ship would open the report again")


class AdoptTests(Base):
    """A restarted Herder never starts a second agent beside one that is still running."""

    def setUp(self):
        super().setUp()
        self.hc = Mock(return_value={"address": "t7", "first_message": {"sent": True}})
        self.live: list[dict] = []
        self.patch(hc=self.hc, write_layout=Mock(), live_terminals=lambda **labels: self.live)

    def test_takes_over_a_live_agent(self):
        self.live = [{"address": "t3"}]
        herder = self.herder(resumed=True)
        herder.launch("tinker", "task")
        self.assertEqual(herder.members["tinker"], "t3")
        self.assertFalse(self.hc.called)

    def test_starts_a_missing_agent_and_tells_it_to_continue(self):
        herder = self.herder(resumed=True)
        herder.launch("tinker", "task.")
        self.assertEqual(herder.members["tinker"], "t7")
        self.assertIn("starting again after this herd was interrupted", self.hc.call_args.args[-1])

    def test_a_fresh_herd_starts_its_agents_with_the_plain_task(self):
        self.live = [{"address": "t3"}]  # e.g. a stale listing: a fresh herd doesn't look
        herder = self.herder()
        herder.launch("tinker", "task.")
        self.assertEqual(self.hc.call_args.args[-1], "task.")


class IntakeCloseTests(Base):
    """Once a ticket's PRs are merged or closed, its intake session closes; a person's own agent never does."""

    def finish(self, origin_labels: dict) -> tuple[Mock, Mock, Mock]:
        kill, layout = Mock(), Mock()
        self.patch(kill=kill, write_layout=layout, watch_prs=Mock(), hc=Mock(return_value={"labels": origin_labels}))
        herder = self.herder()
        herder.origin = herder.members["origin"] = "t9"
        herder.send, herder.prompt = Mock(), Mock(return_value="")
        watch = Mock(url="https://github.com/acme/app/pull/7", d=self.root / "prs" / "app-pr7",
                     meta={"branch": "muster/x", "base": "main", "checkout": "/wt"})
        (self.spec / ".muster-watching.json").write_text("[]")
        herder.watch_shipped([watch])
        return kill, layout, herder.tell_origin

    def test_intake_session_and_its_space_close(self):
        kill, layout, tell = self.finish({"muster.intake": "ALIB-12"})
        kill.assert_called_once_with("t9")
        self.assertIsNone(layout.call_args.args[2], "with nobody left, the herd's space is removed")

    def test_a_persons_agent_stays_and_gets_the_final_report(self):
        kill, layout, tell = self.finish({"muster.spec": str(self.spec)})
        self.assertFalse(kill.called)
        self.assertEqual(layout.call_args.args[2], {"origin": "t9"})
        self.assertIn("is done", tell.call_args.args[0])


class CostTests(Base):
    def test_sums_sessions_by_role_and_skips_a_file_being_written(self):
        out = self.spec / ".muster-usage"
        out.mkdir()
        (out / "tinker-a.json").write_text('{"role": "Tinker", "cost": 2.5, "tokens": 900000}')
        (out / "tinker-b.json").write_text('{"role": "Tinker", "cost": 0.5, "tokens": 100000}')  # restarted after a crash
        (out / "nitpick-c.json").write_text('{"role": "Nitpick", "cost": 0.62, "tokens": 300000}')
        (out / "plotter-d.json").write_text('{"role": "Plo')
        self.assertEqual(muster["usage_text"](self.spec), "$3.62, 1.3M tokens (Nitpick $0.62, Tinker $3.00)")
        self.assertEqual(self.herder().cost(), " Cost: $3.62, 1.3M tokens (Nitpick $0.62, Tinker $3.00).")

    def test_says_nothing_before_any_agent_finished_a_turn(self):
        self.assertEqual(self.herder().cost(), "")


class StopAndSubjectTests(Base):
    def test_stop_closes_herder_and_roles_but_not_your_agent_and_blocks_recovery(self):
        (self.spec / RUNNING).write_text('{"restarts": 0}\n')
        kill = Mock()
        live = [{"address": "t1", "labels": {"muster.role": "herder"}}, {"address": "t2", "labels": {"muster.role": "tinker"}},
                {"address": "t9", "labels": {"muster.spec": str(self.spec)}}]
        self.patch(kill=kill, live_terminals=lambda **labels: live)
        muster["stop"](self.spec)
        self.assertEqual([c.args[0] for c in kill.call_args_list], ["t1", "t2"])
        self.assertFalse((self.spec / RUNNING).exists())
        self.assertIn("Stopped (muster)", (self.spec / "spec.md").read_text())

    def test_pane_subject_is_the_spec_folder_or_the_pr(self):
        notes = self.root / "prs" / "app-pr7"
        notes.mkdir(parents=True)
        (notes / ".muster-pr.json").write_text('{"repo": "acme/app", "number": 7}')
        self.assertIn("muster.subject=billing-export", muster["spec_labels"](self.spec))
        self.assertIn("muster.subject=app#7", muster["spec_labels"](notes))


if __name__ == "__main__":
    unittest.main()
