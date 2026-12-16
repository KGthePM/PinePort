#!/usr/bin/env python3
"""Update-safety tests for PinePort — split-brain detection, health gate, rollback.

Regression tests for the 0.17.x split-brain incident: a manual `git pull`
updated the checkout while the service kept running the older installed copy.
Three guarantees:

1. A checkout newer than the installed copy is detected and surfaced in the UI.
2. An update never restarts into a copy that cannot even load (health gate).
3. If the service does not come back after a restart, the previous copy is
   restored automatically (rollback) instead of leaving a dead dashboard. The
   watcher that does this runs in its own systemd unit so the restart can't
   kill it, and is exercised here against a fake systemctl.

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


class SplitBrainDirection(unittest.TestCase):
    def test_older_checkout_after_a_dashboard_update_is_not_flagged(self):
        with tempfile.TemporaryDirectory() as home, \
             mock.patch.dict(os.environ, {"HOME": home}), \
             mock.patch.object(pp.subprocess, "run") as run:
            os.makedirs(os.path.join(home, "PinePort"))
            open(os.path.join(home, "PinePort", "pineports"), "w").close()
            run.return_value = mock.Mock(returncode=0, stdout="0.0.1\n")
            self.assertEqual(pp.checkout_installed_divergence(), (None, None))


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


FAKE_SYSTEMCTL = r"""#!/bin/sh
# Fake systemctl for the rollback watcher. Scenario in $FAKE_MODE:
#   good  - restart gives a new PID that stays active
#   crash - restart leaves the unit failed until a rollback copy is in place
state="$FAKE_DIR/state"
log="$FAKE_DIR/log"
echo "$*" >> "$log"
case "$*" in
  *restart*)
    n=$(($(cat "$FAKE_DIR/restarts" 2>/dev/null || echo 0) + 1)); echo $n > "$FAKE_DIR/restarts"
    if [ "$FAKE_MODE" = good ] || grep -q OLD "$HOME/.local/bin/pineports"; then
      echo "MainPID=$((100 + n))
ActiveState=active" > "$state"
    else
      echo "MainPID=0
ActiveState=failed" > "$state"
    fi ;;
  *show*) cat "$state" ;;
esac
"""


class RollbackWatcher(unittest.TestCase):
    """Runs the real watcher script against a fake systemctl and HOME."""

    def run_watcher(self, mode):
        tmp = tempfile.mkdtemp()
        bindir = os.path.join(tmp, "fakebin")
        os.makedirs(bindir)
        fake = os.path.join(bindir, "systemctl")
        with open(fake, "w") as f:
            f.write(FAKE_SYSTEMCTL)
        os.chmod(fake, 0o755)
        local_bin = os.path.join(tmp, ".local", "bin")
        os.makedirs(local_bin)
        with open(os.path.join(local_bin, "pineports"), "w") as f:
            f.write("NEW")
        with open(os.path.join(local_bin, ".pineports.prev"), "w") as f:
            f.write("OLD")
        with open(os.path.join(tmp, "state"), "w") as f:
            f.write("MainPID=100\nActiveState=active\n")
        status = os.path.join(tmp, "status.json")
        env = dict(os.environ, HOME=tmp, FAKE_DIR=tmp, FAKE_MODE=mode,
                   PATH=bindir + os.pathsep + os.environ["PATH"])
        subprocess.run([sys.executable, "-c", pp.ROLLBACK_WATCHER, status, "3", "0.5", "0.1"],
                       env=env, timeout=30, check=True)
        with open(os.path.join(local_bin, "pineports")) as f:
            installed = f.read()
        with open(os.path.join(tmp, "log")) as f:
            restarts = sum("restart" in line for line in f)
        return installed, restarts, status

    def test_healthy_restart_keeps_the_update(self):
        installed, restarts, status = self.run_watcher("good")
        self.assertEqual(installed, "NEW")
        self.assertEqual(restarts, 1)
        self.assertFalse(os.path.exists(status))

    def test_failed_restart_restores_previous_copy_and_leaves_a_note(self):
        installed, restarts, status = self.run_watcher("crash")
        self.assertEqual(installed, "OLD")
        self.assertEqual(restarts, 2)  # the update restart, then the rollback restart
        with open(status) as f:
            self.assertIn("previous version was restored", f.read())


class Rollback(unittest.TestCase):
    def test_watcher_runs_outside_the_service_cgroup(self):
        with mock.patch.object(pp, "run_update_command") as run:
            pp.restart_with_watcher()
            args = run.call_args[0][0]
            self.assertEqual(args[:2], ["systemd-run", "--user"])
            self.assertIn(pp.ROLLBACK_WATCHER, args)
            # The service is never restarted from inside its own cgroup.
            self.assertNotIn("systemctl", args)

    def test_without_systemd_run_the_update_still_restarts_without_blocking(self):
        calls = []

        def run(cmd, **kwargs):
            calls.append(cmd)
            if cmd[0] == "systemd-run":
                raise RuntimeError("systemd-run: not found")
        with mock.patch.object(pp, "run_update_command", side_effect=run):
            pp.restart_with_watcher()
        self.assertEqual(calls[-1], ["systemctl", "--user", "restart", "--no-block", "pineports"])

    def test_rollback_note_is_shown_once_after_the_restart(self):
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(pp, "UPDATE_STATUS_FILE", os.path.join(tmp, "s.json")), \
             mock.patch.object(pp, "update_supported", return_value=False):
            with open(pp.UPDATE_STATUS_FILE, "w") as f:
                f.write('{"error": "the previous version was restored"}')
            updater = pp.DashboardUpdater()
            self.assertIn("restored", updater.status()["error"])
            self.assertFalse(os.path.exists(pp.UPDATE_STATUS_FILE))
            self.assertEqual(pp.DashboardUpdater().status()["error"], "")

    def test_no_restart_by_the_deadline_puts_the_running_copy_back(self):
        with mock.patch.object(pp, "restore_installed_copy") as restore, \
             mock.patch.object(pp, "take_update_note", return_value=""), \
             mock.patch.object(pp, "update_supported", return_value=False):
            updater = pp.DashboardUpdater()
            updater.previous_copy = b"old"
            updater.restart_deadline = 1  # long past
            status = updater.status()
            restore.assert_called_once_with(b"old")
            self.assertIn("did not restart", status["error"])
            self.assertEqual(updater.check_after, 0)  # availability check re-armed

    def test_failed_install_restores_the_running_copy_without_restarting(self):
        with tempfile.TemporaryDirectory() as home, \
             mock.patch.dict(os.environ, {"HOME": home}), \
             mock.patch.object(pp, "IS_WIN", False), \
             mock.patch.object(pp, "update_supported", return_value=True), \
             mock.patch.object(pp, "TemporaryDirectory") as td, \
             mock.patch.object(pp, "restart_with_watcher") as restart, \
             mock.patch.object(pp, "run_update_command"), \
             mock.patch.object(pp, "health_check_installed",
                               side_effect=RuntimeError("the updated copy failed to load")):
            installed = pp.Path(home) / ".local" / "bin" / "pineports"
            installed.parent.mkdir(parents=True)
            installed.write_text("OLD")
            installed.chmod(0o755)
            source = pp.Path(home) / "src"
            source.mkdir()
            (source / "VERSION").write_text("9.9.9", encoding="ascii")
            td.return_value.__enter__ = lambda self: source
            td.return_value.__exit__ = lambda self, *a: None

            updater = pp.DashboardUpdater()
            installed.write_text("OLD")
            with mock.patch.object(pp, "run_update_command",
                                   side_effect=lambda cmd, **k: installed.write_text("NEW")
                                   if cmd[0] == "bash" else None):
                updater.apply("9.9.9")
            self.assertEqual(installed.read_text(), "OLD")
            self.assertEqual(installed.stat().st_mode & 0o777, 0o755)
            restart.assert_not_called()
            self.assertFalse(updater.running)
            self.assertIn("failed to load", updater.error)

    def test_update_order_is_install_then_health_gate_then_restart(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(pp, "IS_WIN", False), \
             mock.patch.object(pp, "update_supported", return_value=True), \
             mock.patch.object(pp, "TemporaryDirectory") as td, \
             mock.patch.object(pp, "run_update_command",
                               side_effect=lambda cmd, **k: calls.append(cmd[0])), \
             mock.patch.object(pp, "health_check_installed",
                               side_effect=lambda py: calls.append("health")):
            source = pp.Path(tmp)
            (source / "VERSION").write_text("9.9.9", encoding="ascii")
            td.return_value.__enter__ = lambda self: source
            td.return_value.__exit__ = lambda self, *a: None
            pp.install_update("9.9.9")
        self.assertEqual(calls[calls.index("health") + 1], "systemd-run")
        self.assertIn("bash", calls[:calls.index("health")])


if __name__ == "__main__":
    unittest.main(verbosity=2)
