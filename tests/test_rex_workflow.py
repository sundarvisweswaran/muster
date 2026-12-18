import json
import os
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


muster = runpy.run_path(str(Path(__file__).resolve().parents[1] / "bin" / "muster"))
runtime = muster["watch_prs"].__globals__


class SessionNameTests(unittest.TestCase):
    def test_name_preserves_full_context(self):
        label = muster["rex_label"]
        self.assertEqual(label(Path("/specs/Verify MCP Data Across Environments")),
                         "muster-verify-mcp-data-across-environments")
        self.assertEqual(label(Path("/specs/prs/app-pr123")), "muster-app-pr123")


class OriginTests(unittest.TestCase):
    def test_stale_block_does_not_join_the_focused_pane_or_route_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            assets = root / "omp"
            assets.mkdir()
            for name in ("rex.ts", "rex.yml"):
                (assets / name).touch()
            spec = root / "change"
            spec.mkdir()
            (spec / "spec.md").write_text("| **Status** | Ready |\n")

            def rex(*args):
                if args[:1] == ("whoami",):
                    return {"block_id": "focused-pane", "session_id": "unrelated-session"}
                self.assertEqual(args[0], "new")
                self.assertFalse(any(arg.startswith("MUSTER_REX_ORIGIN_") for arg in args))
                return {"session_id": "standalone", "initial_windows": [{"block_ids": ["controller"]}]}

            with patch.dict(os.environ, REX_BLOCK="gone", MUSTER_REX_ORIGIN_INBOX=str(root / "inbox")), \
                    patch.dict(runtime, CFG_DIR=root, rex_roles=lambda: {}, hc_herders=lambda **_: [], rex=rex):
                job = muster["rex_start"](spec)
                self.assertEqual(muster["rex_location"](job), "Rex session standalone")
                self.assertEqual(job["block"], "controller")

    def test_closed_origin_does_not_hide_report_in_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp)
            with patch.dict(os.environ, REX_BLOCK="controller", MUSTER_REX_ORIGIN_BLOCK="main",
                            MUSTER_REX_ORIGIN_INBOX=str(notes / "closed-inbox")), \
                    patch.dict(runtime, rex=lambda *_: {
                        "block_id": "controller", "session_id": "session", "window_id": "tab",
                    }):
                herder = muster["Herder"](notes, muster["RexSession"](notes))
                herder.tell_origin("Muster: change is SIGNED OFF.")
            self.assertIn("Muster: change is SIGNED OFF.", (notes / "muster.log").read_text())

    def test_pending_prompt_reports_once_and_clears_after_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp)
            prompt = {"id": "ask", "state": "blocked", "kind": "question", "msg": "Choose scope"}
            reports = iter([[prompt], [prompt], [], [prompt]])

            def rex(*args):
                if args[0] == "whoami":
                    return {"session_id": "session", "block_id": "controller"}
                return {"records": next(reports)}

            with patch.dict(os.environ, REX_BLOCK="controller", MUSTER_REX_ORIGIN_BLOCK="main",
                            MUSTER_REX_ORIGIN_INBOX=str(notes)), patch.dict(runtime, rex=rex, config=lambda: {
                                "notify": {"rex": {"needs_you": "Reply to {role}"}},
                            }):
                session = muster["RexSession"](notes)
                session.check_blocked("tinker", "role-pane")
                session.check_blocked("tinker", "role-pane")
                self.assertEqual(len(list(notes.glob("*.msg"))), 1)
                self.assertEqual((notes / "waiting").read_text(), "Tinker")
                session.check_blocked("tinker", "role-pane")
                self.assertEqual((notes / "waiting").read_text(), "")
                session.check_blocked("tinker", "role-pane")
                self.assertEqual([p.read_text() for p in notes.glob("*.msg")], [
                    "Muster: Reply to Tinker — Choose scope. Answer in the Tinker pane.",
                ] * 2)


class PrConvergenceTests(unittest.TestCase):
    def test_reviewed_failure_and_merge_gate_are_not_green(self):
        with tempfile.TemporaryDirectory() as tmp:
            notes = Path(tmp)
            (notes / "PR.md").write_text("| **Status** | Watching |\n")
            (notes / ".muster-pr.json").write_text(json.dumps({
                "repo": "team/app", "number": 7, "url": "https://github.com/team/app/pull/7",
                "branch": "change", "base": "main", "checkout": tmp,
            }))
            watch = muster["PrWatch"](notes, "muster-bot")
            watch.head, watch.quiet_until = "same-head", 0
            herder = Mock(rex=True, cli="muster rex", d=notes)
            run = {"id": 27, "name": "unit", "status": "completed", "conclusion": "cancelled"}
            verdict = notes / "round-1-check.md"
            checks = []
            observed = []
            polls = iter([
                ("BLOCKED", []),
                ("CLEAN", [run]),
                ("CLEAN", [run]),
                ("CLEAN", [{**run, "conclusion": "success"}]),
                ("CLEAN", [{**run, "status": "in_progress", "conclusion": None}]),
                ("CLOSED", []),
            ])

            def github(*args):
                observed.append(watch.green)
                gate, current = next(polls)
                checks[:] = current
                return {"state": "CLOSED" if gate == "CLOSED" else "OPEN", "headRefOid": "same-head", "mergeStateStatus": gate}

            def api(path):
                if path.startswith("actions/runs?"):
                    return {"workflow_runs": [{"id": 42}]}
                if path.endswith("/pending_deployments"):
                    return [{"environment": {"name": "staging"}, "reviewers": []},
                            {"environment": {"name": "production"}, "reviewers": [{"id": 1}]}]
                if "/check-runs?" in path:
                    return {"check_runs": checks}
                return {"statuses": []} if path.endswith("/status") else []

            watch.api = api

            def approve():
                self.assertFalse(watch.handled)
                verdict.write_text("Verdict: APPROVED\n")
                return ["NO_CHANGE round 1"]

            receive = iter([[], [], ["NO_CHANGE round 1"], approve, [], [], [], []])
            herder.receive.side_effect = lambda _: (value() if callable(value := next(receive)) else value)
            with patch.dict(runtime, {"gh": github, "config": lambda: {}}):
                muster["watch_prs"](herder, [watch], None)

            self.assertEqual(observed, [False, False, False, False, True, False])
            herder.send.assert_called_once_with("tinker", f"ROUND 1: {notes / 'round-1.md'}")
            self.assertIn("unit (cancelled", (notes / "round-1.md").read_text())
            self.assertIn("CLOSED (muster)", (notes / "PR.md").read_text())
            notices = [call.args[0] for call in herder.tell_origin.call_args_list]
            self.assertEqual(sum("is green with no open feedback" in text for text in notices), 1)
            self.assertTrue(any("is not green: BLOCKED" in text for text in notices))
            self.assertEqual([text for text in notices if "waiting for approval" in text], [
                "Muster: https://github.com/team/app/pull/7 is waiting for approval to deploy to production: "
                "https://github.com/team/app/actions/runs/42",
            ])


if __name__ == "__main__":
    unittest.main()
