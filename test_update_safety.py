#!/usr/bin/env python3
"""Update-safety tests for PinePort — split-brain detection, health gate, rollback.

Regression tests for the 0.17.x split-brain incident: a manual `git pull`
updated the checkout while the service kept running the older installed copy.
Three guarantees:

1. A checkout/installed VERSION mismatch is detected and surfaced in the UI.
2. An update never restarts into a copy that cannot even load (health gate).
3. If the service does not come back after a restart, the previous copy is
   restored automatically (rollback) instead of leaving a dead dashboard.

Run: python3 test_update_safety.py
"""
import importlib.machinery, importlib.util, os, re, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "pineports")

loader = importlib.machinery.SourceFileLoader("pineports_mod", SCRIPT)
spec = importlib.util.spec_from_loader("pineports_mod", loader)
pp = importlib.util.module_from_spec(spec)
loader.exec_module(pp)


class SplitBrainDetection(unittest.TestCase):
    def test_mismatch_is_detected_and_message_names_both_versions(self):
        with tempfile.TemporaryDirectory() as home, \
             mock.patch.dict(os.environ, {"HOME": home}), \
             mock.patch.object(pp.subprocess, "run") as run:
            os.makedirs(os.path.join(home, "PinePort"))
            open(os.path.join(home, "PinePort", "pineports"), "w").close()
            run.return_value = mock.Mock(returncode=0, stdout="9.9.9\n")
            checkout_version, installed_version = pp.checkout_installed_divergence()
            self.assertEqual(checkout_version, "9.9.9")
            self.assertEqual(installed_version, pp.VERSION)

    def test_matching_versions_and_absent_checkout_return_no_divergence(self):
        with tempfile.TemporaryDirectory() as home, \
             mock.patch.dict(os.environ, {"HOME": home}), \
             mock.patch.object(pp.subprocess, "run") as run:
            run.return_value = mock.Mock(returncode=0, stdout=f"{pp.VERSION}\n")
            self.assertEqual(pp.checkout_installed_divergence(), (None, None))
            run.side_effect = FileNotFoundError
            self.assertEqual(pp.checkout_installed_divergence(), (None, None))

    def test_garbage_checkout_version_is_ignored(self):
        with tempfile.TemporaryDirectory() as home, \
             mock.patch.dict(os.environ, {"HOME": home}), \
             mock.patch.object(pp.subprocess, "run") as run:
            os.makedirs(os.path.join(home, "PinePort"))
            open(os.path.join(home, "PinePort", "pineports"), "w").close()
            run.return_value = mock.Mock(returncode=0, stdout="not-a-version\n")
            self.assertEqual(pp.checkout_installed_divergence(), (None, None))

    def test_dashboard_flags_split_brain_in_settings_status(self):
        with mock.patch.object(pp, "checkout_installed_divergence",
                               return_value=("9.9.9", "0.15.2")):
            payload = pp.settings_snapshot()
            self.assertIn("split_brain", payload)
            self.assertIn("9.9.9", payload["split_brain"]["message"])
            self.assertIn("0.15.2", payload["split_brain"]["message"])

    def test_no_split_brain_key_when_versions_match(self):
        with mock.patch.object(pp, "checkout_installed_divergence",
                               return_value=(None, None)):
            self.assertNotIn("split_brain", pp.settings_snapshot())


class HealthGate(unittest.TestCase):
    def test_new_copy_is_smoke_tested_before_restart(self):
        with mock.patch.object(pp.subprocess, "run") as run:
            venv_python = "/tmp/fake-venv/bin/python"
            run.return_value = mock.Mock(returncode=0, stderr="")
            pp.health_check_installed(venv_python)
            args = run.call_args[0][0]
            self.assertEqual(args[0], venv_python)
            self.assertEqual(args[1], "-c")
            self.assertIn("pineports", args[2])

    def test_broken_copy_aborts_the_update(self):
        with mock.patch.object(pp.subprocess, "run") as run:
            run.return_value = mock.Mock(returncode=1, stderr="SyntaxError")
            with self.assertRaises(RuntimeError):
                pp.health_check_installed("/tmp/fake-venv/bin/python")


class Rollback(unittest.TestCase):
    def test_rollback_restores_previous_copy_and_restart_hint(self):
        with tempfile.TemporaryDirectory() as home, \
             mock.patch.dict(os.environ, {"HOME": home}), \
             mock.patch.object(pp.shutil, "copy2") as copy2, \
             mock.patch.object(pp, "run_update_command") as run:
            prev = os.path.join(home, ".local/bin/.pineports.prev")
            os.makedirs(os.path.dirname(prev), exist_ok=True)
            open(prev, "w").close()
            pp.rollback_installed()
            copy2.assert_called_once()
            run.assert_called_once()

    def test_restart_watchdog_rolls_back_when_service_stays_down(self):
        with mock.patch.object(pp, "rollback_installed") as rb:
            updater = pp.DashboardUpdater()
            updater.restart_deadline = 1  # long past
            status = updater.status()
            rb.assert_called_once()
            self.assertIn("rolled back", status["error"])
            self.assertEqual(updater.check_after, 0)  # availability check re-armed

    def test_failed_restart_rolls_back_immediately_from_apply(self):
        with mock.patch.object(pp, "install_update") as install, \
             mock.patch.object(pp, "_service_active", return_value=False), \
             mock.patch.object(pp, "rollback_installed") as rb:
            install.side_effect = RuntimeError("restart failed")
            updater = pp.DashboardUpdater()
            updater.apply("9.9.9")
            rb.assert_called_once()
            self.assertFalse(updater.running)
            self.assertIn("rolled back", updater.error)

    def test_health_gate_failure_does_not_touch_the_running_instance(self):
        with mock.patch.object(pp, "install_update") as install, \
             mock.patch.object(pp, "health_check_installed") as gate, \
             mock.patch.object(pp, "_service_active", return_value=True), \
             mock.patch.object(pp, "rollback_installed") as rb:
            install.side_effect = lambda version: gate(version)
            gate.side_effect = RuntimeError("the updated copy failed to load")
            updater = pp.DashboardUpdater()
            updater.apply("9.9.9")
            rb.assert_not_called()  # old copy never restarted, nothing to roll back
            self.assertIn("failed to load", updater.error)

    def test_rollback_without_backup_reports_how_to_recover(self):
        with mock.patch.object(pp.shutil, "copy2") as copy2, \
             mock.patch.object(pp, "run_update_command"):
            with self.assertRaises(RuntimeError) as ctx:
                pp.rollback_installed()
            copy2.assert_not_called()
            self.assertIn(".pineports.prev", str(ctx.exception))

    def test_update_order_is_install_then_health_gate_then_restart(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(pp, "update_supported", return_value=True), \
             mock.patch.object(pp, "TemporaryDirectory") as td, \
             mock.patch.object(pp, "run_update_command",
                               side_effect=lambda cmd, **k: calls.append(cmd[0]) or
                                           ("restart" in cmd and calls.append("restart"))), \
             mock.patch.object(pp, "health_check_installed",
                               side_effect=lambda py: calls.append("health")):
            source = pp.Path(tmp)
            (source / "VERSION").write_text("9.9.9", encoding="ascii")
            td.return_value.__enter__ = lambda self: source
            td.return_value.__exit__ = lambda self, *a: None
            pp.install_update("9.9.9")
        self.assertEqual(calls.index("health"), calls.index("systemctl") - 1)
        self.assertIn("bash", calls[:calls.index("health")])

    def test_rollback_restarts_synchronously_so_failures_propagate(self):
        with tempfile.TemporaryDirectory() as home, \
             mock.patch.dict(os.environ, {"HOME": home}), \
             mock.patch.object(pp.shutil, "copy2"), \
             mock.patch.object(pp, "run_update_command") as run:
            run.side_effect = RuntimeError("restart failed again")
            prev = os.path.join(home, ".local/bin/.pineports.prev")
            os.makedirs(os.path.dirname(prev), exist_ok=True)
            open(prev, "w").close()
            with self.assertRaises(RuntimeError):
                pp.rollback_installed()
            args = run.call_args[0][0]
            self.assertNotIn("--no-block", args)


if __name__ == "__main__":
    unittest.main(verbosity=2)
