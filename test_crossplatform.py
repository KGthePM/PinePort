#!/usr/bin/env python3
"""Cross-platform logic tests for PinePort — runs on any OS (Linux CI, dev box).

Mocks PowerShell + psutil responses and exercises the Windows code paths
(win_listeners, win_gather, win_kill_pid, win_sys_stats) plus the shared
platform/config helpers. Real-Windows behavior is covered separately by
test_windows.py; Linux behavior by test_easywins.py / test_addon_path.py.

Run: python3 test_crossplatform.py
"""
import hashlib, http.client, importlib.machinery, importlib.util, json, os, shutil, ssl, subprocess, sys, tempfile, threading, unittest
from contextlib import closing
from io import BytesIO
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "pineports")

loader = importlib.machinery.SourceFileLoader("pineports_mod", SCRIPT)
spec = importlib.util.spec_from_loader("pineports_mod", loader)
pp = importlib.util.module_from_spec(spec)
loader.exec_module(pp)


class Versioning(unittest.TestCase):
    def test_version_matches_file_and_dashboard(self):
        with open(os.path.join(HERE, "VERSION"), encoding="utf-8") as f:
            version = f.read().strip()
        self.assertEqual(pp.VERSION, version)
        self.assertIn(f"Version: {version}", pp.PAGE)
        self.assertNotIn("__VERSION__", pp.PAGE)

    def test_dashboard_contains_settings_panel(self):
        self.assertIn('id=schip', pp.PAGE)
        self.assertIn('id=spanel', pp.PAGE)
        self.assertIn('/api/settings/pin', pp.PAGE)

    def test_dashboard_contains_mobile_service_layout(self):
        self.assertIn('#t{box-sizing:border-box;max-width:100%;table-layout:fixed}',
                      pp.PAGE)
        self.assertIn('#t td:first-child{overflow-wrap:break-word;word-break:normal}',
                      pp.PAGE)
        self.assertIn('#t th:nth-child(4){width:3.75rem}', pp.PAGE)


class MobileRefresh(unittest.TestCase):
    def test_indicator_uses_dashboard_theme(self):
        self.assertNotIn("pull-indicator", pp.LOGIN_PAGE)
        indicator = pp.PAGE.split("<div class=pull-indicator", 1)[1].split("</div>", 1)[0]
        self.assertIn('stroke="currentColor"', indicator)
        self.assertIn('class="pull-progress"', indicator)
        self.assertIn('class="pull-check"', indicator)
        self.assertRegex(pp.PAGE, r"\.pull-indicator\{[^}]*color:var\(--accent\)")
        self.assertIn(".pull-track{stroke:var(--line)}", pp.PAGE)

    def test_pull_moves_the_frame_with_its_contents(self):
        # Wasteland and other skins draw their borders and backgrounds on body.
        self.assertIn("body[data-pull]{position:relative;top:var(--pull)", pp.PAGE)
        self.assertNotIn("[data-pull] main{transform:", pp.PAGE)
        self.assertRegex(pp.PAGE, r"\.pull-indicator\{[^}]*position:fixed")

    @unittest.skipUnless(shutil.which("node"), "Gesture test requires Node.js")
    def test_pull_gesture(self):
        start = pp.PAGE.index("function enablePullToRefresh()")
        end = pp.PAGE.index("enablePullToRefresh();", start) + len("enablePullToRefresh();")
        subprocess.run([shutil.which("node"), os.path.join(HERE, "test_pull_refresh.cjs")],
                       input=pp.PAGE[start:end].encode(), check=True, timeout=10)


class NeedleUsage(unittest.TestCase):
    def test_tray_visibility_on_cached_and_live_reads(self):
        addon = {"cmd": "needle", "cached": ["--cached"], "live": [], "timeout": (10, 120)}
        providers = [{"id": "codex"}, {"id": "codex:work", "service": "codex"}, {"id": "zai"}]
        with tempfile.TemporaryDirectory() as td, \
             mock.patch.dict(os.environ, {"NEEDLE_CONFIG": os.path.join(td, "config.json")}), \
             mock.patch.object(pp, "IS_WIN", True), \
             mock.patch.dict(pp.ADDONS, {"needle": addon}), \
             mock.patch.object(pp, "check_auth", return_value=True), \
             mock.patch.object(pp, "check_hub_auth", return_value=None), \
             mock.patch.object(pp.subprocess, "run") as run:
            run.return_value = subprocess.CompletedProcess(
                [], 0, stdout=json.dumps({"providers": providers}))
            for query, hidden in [("", ["codex"]), ("?live=1", ["zai"]), ("", [])]:
                with open(os.environ["NEEDLE_CONFIG"], "w", encoding="utf-8-sig") as f:
                    json.dump({"windows": {"hidden_services": hidden},
                               "zai": {"api_key": "private"}}, f)
                handler = mock.Mock(path="/api/addon/needle" + query)
                # _serve_addon is a real Handler method now; bind it onto the
                # mock so do_GET's routing still exercises the real code.
                handler._serve_addon = pp.Handler._serve_addon.__get__(handler)
                pp.Handler.do_GET(handler)
                status, body, _ = handler._send.call_args.args
                self.assertEqual(status, 200)
                self.assertNotIn("private", body)
                shown = [p["id"] for p in json.loads(body)["providers"] if not p.get("hidden")]
                self.assertEqual(shown, [p["id"] for p in providers
                                         if p.get("service", p["id"]) not in hidden])

    @unittest.skipUnless(shutil.which("node"), "Card rendering test requires Node.js")
    def test_usage_shows_only_connected_visible_accounts(self):
        renderer = pp.PAGE[pp.PAGE.index("function fmtLeft("):pp.PAGE.index("async function loadAddon(")]
        checks = """
const assert = require('node:assert/strict'), esc = String, meter = () => '', box = {};
const setup = {name:'OpenRouter', ok:false, connected:false, needs_key:true};
const local = {name:'Local AI', ok:true, connected:false, tally:{all_time:0}};
CARD_RENDER.needle(box, {providers:[setup, local,
  {name:'Hidden', ok:true, connected:true, hidden:true},
  {name:'Codex', ok:true, connected:true, stale:true, error:'offline', windows:[{used:25}]},
  {name:'Legacy', ok:true, balance:{remaining:0, total:10}},
  {name:'API', ok:true, balance:{remaining:null, spent:4.5}}
]});
assert.doesNotMatch(box.innerHTML, /OpenRouter|Local AI|Hidden/);
assert.match(box.innerHTML, /Codex.*offline.*75% left/);
assert.match(box.innerHTML, /Legacy.*\\$0.00 left of \\$10.00/);
assert.ok(box.innerHTML.includes('$4.50 spent, no limit'));
CARD_RENDER.needle(box, {providers:[setup, local]});
assert.match(box.innerHTML, /No services visible/);
CARD_RENDER.needle(box, {providers:[{name:'OpenRouter', ok:true, connected:true, balance:{remaining:5}}]});
assert.match(box.innerHTML, /OpenRouter.*\\$5.00 left/);
"""
        subprocess.run([shutil.which("node")], input=(renderer + checks).encode(),
                       check=True, timeout=10)


class DashboardUpdates(unittest.TestCase):
    def test_only_valid_newer_versions_are_offered_and_check_is_cached(self):
        for body, available in [(b"0.13.2\n", None), (b"0.9.15", None),
                                (b"0.13.10\r\n", "0.13.10"), (b"0.13.03", None),
                                (b"<html>GitHub error</html>", None)]:
            with self.subTest(body=body), mock.patch.object(pp, "VERSION", "0.13.2"), \
                 mock.patch.object(pp, "update_supported", return_value=True), \
                 mock.patch.object(pp, "urlopen", return_value=BytesIO(body)) as fetch:
                updater = pp.DashboardUpdater()
                self.assertEqual(updater.status()["available"], available)
                self.assertEqual(updater.status()["available"], available)
                fetch.assert_called_once_with(pp.UPDATE_VERSION_URL, timeout=5)

    def test_offline_does_not_offer_an_update(self):
        with mock.patch.object(pp, "update_supported", return_value=True), \
             mock.patch.object(pp, "urlopen", side_effect=TimeoutError):
            self.assertIsNone(pp.DashboardUpdater().status()["available"])

    def test_only_advertised_version_can_start_and_parallel_attempt_is_rejected(self):
        updater = pp.DashboardUpdater()
        with mock.patch.object(pp, "update_supported", return_value=True), \
             mock.patch.object(updater, "check", return_value="0.14.0"), \
             mock.patch.object(pp.threading, "Thread") as thread:
            with self.assertRaisesRegex(RuntimeError, "no longer available"):
                updater.start("0.15.0")
            updater.start("0.14.0")
            with self.assertRaisesRegex(RuntimeError, "already in progress"):
                updater.start("0.14.0")
            thread.assert_called_once_with(target=updater.apply, args=("0.14.0",), daemon=True)
            thread.return_value.start.assert_called_once()

    def test_linux_does_not_install_when_latest_version_changes(self):
        def commands(args, **_):
            if args[:2] == ["git", "clone"]:
                pp.Path(args[-1], "VERSION").write_text("0.15.0\n", encoding="ascii")

        with mock.patch.object(pp, "IS_WIN", False), \
             mock.patch.object(pp, "run_update_command", side_effect=commands) as run:
            with self.assertRaisesRegex(RuntimeError, "GitHub version changed"):
                pp.install_update("0.14.0")
            self.assertEqual(run.call_count, 1)

    def test_auto_update_defaults_off_and_persists_between_starts(self):
        with tempfile.TemporaryDirectory() as td, \
             mock.patch.object(pp, "AUTO_UPDATE_FILE", os.path.join(td, "auto-update")), \
             mock.patch.object(pp, "update_supported", return_value=True), \
             mock.patch.object(pp, "urlopen", return_value=BytesIO(b"0.14.0\n")) as fetch, \
             mock.patch.object(pp, "VERSION", "0.13.0"):
            updater = pp.DashboardUpdater()
            updater.update_on_startup()
            fetch.assert_not_called()
            updater.set_auto_update(True)
            after_restart = pp.DashboardUpdater()
            with mock.patch.object(after_restart, "_queue_update") as queue:
                after_restart.update_on_startup()
                queue.assert_called_once_with("0.14.0")
            after_restart.set_auto_update(False)
            pp.DashboardUpdater().update_on_startup()
            fetch.assert_called_once()

    def test_auto_update_retries_failed_boot_check_and_stops_if_current(self):
        clock = 0

        def sleep(seconds):
            nonlocal clock
            clock += seconds

        with mock.patch.object(pp, "auto_update_enabled", return_value=True), \
             mock.patch.object(pp, "update_supported", return_value=True), \
             mock.patch.object(pp, "urlopen", side_effect=[TimeoutError, BytesIO(b"0.13.0\n")]) as fetch, \
             mock.patch.object(pp.time, "monotonic", side_effect=lambda: clock), \
             mock.patch.object(pp.time, "sleep", side_effect=sleep), \
             mock.patch.object(pp, "VERSION", "0.13.0"):
            updater = pp.DashboardUpdater()
            with mock.patch.object(updater, "_queue_update") as queue:
                updater.update_on_startup()
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(clock, pp.UPDATE_RETRY_SECONDS)
            queue.assert_not_called()


class WinListeners(unittest.TestCase):
    def test_parses_listener_rows(self):
        rows = [
            {"OwningProcess": 4242, "LocalPort": 6310, "LocalAddress": "0.0.0.0"},
            # "::" = all interfaces -> externally reachable, same as Linux "*:"
            {"OwningProcess": 800, "LocalPort": 5357, "LocalAddress": "::"},
        ]
        with mock.patch.object(pp, "_ps_json", return_value=rows):
            got = pp.win_listeners()
        self.assertEqual(sorted(got), [(800, 5357, True), (4242, 6310, True)])

    def test_loopback_not_external(self):
        rows = [{"OwningProcess": 99, "LocalPort": 8101, "LocalAddress": "127.0.0.1"}]
        with mock.patch.object(pp, "_ps_json", return_value=rows):
            got = pp.win_listeners()
        self.assertEqual(got, [(99, 8101, False)])

    def test_single_result_dict_normalized(self):
        # ConvertTo-Json emits a bare object for one row, not a list
        row = {"OwningProcess": 7, "LocalPort": 80, "LocalAddress": "192.168.1.5"}
        with mock.patch.object(pp, "_ps_json", return_value=[row]):
            got = pp.win_listeners()
        self.assertEqual(got, [(7, 80, True)])

    def test_garbage_rows_skipped(self):
        rows = [
            {"OwningProcess": "x", "LocalPort": 80, "LocalAddress": "0.0.0.0"},
            {"OwningProcess": 0, "LocalPort": 81, "LocalAddress": "0.0.0.0"},
            {"OwningProcess": 5, "LocalPort": "bad", "LocalAddress": "0.0.0.0"},
            {"OwningProcess": 12, "LocalPort": 443, "LocalAddress": "0.0.0.0"},
        ]
        with mock.patch.object(pp, "_ps_json", return_value=rows):
            got = pp.win_listeners()
        self.assertEqual(got, [(12, 443, True)])

    def test_psutil_missing_returns_empty(self):
        with mock.patch.object(pp, "_ps_json", return_value=None):
            self.assertEqual(pp.win_listeners(), [])


class WinGather(unittest.TestCase):
    def _run(self, listeners, procs, labels=None):
        with mock.patch.object(pp, "win_listeners", return_value=listeners), \
             mock.patch.object(pp, "win_proc",
                               side_effect=lambda pid: procs.get(pid, ("", None, ""))), \
             mock.patch.object(pp, "load_labels", return_value=labels or {}), \
             mock.patch.object(pp, "badge_ports",
                               side_effect=lambda ports, labels: []):
            return pp.win_gather()

    def test_row_schema_and_grouping(self):
        rows = self._run(
            [(4242, 6310, True), (4242, 8797, False), (800, 5357, False)],
            {4242: ("python.exe", 120.5, "python pineports"), 800: ("svchost.exe", 40.0, "")})
        self.assertEqual(len(rows), 2)
        py = next(r for r in rows if r["pid"] == 4242)
        self.assertEqual(py["name"], "python.exe")
        self.assertEqual(py["ports"], [6310, 8797])
        self.assertEqual(py["links"], [6310])
        self.assertEqual(py["kind"], "user")
        self.assertEqual(py["rss"], 120.5)
        self.assertEqual(py["cmd"], "python pineports")
        self.assertEqual(py["new"], [])
        self.assertIn("pid", py)

    def test_docker_process_flagged(self):
        rows = self._run(
            [(900, 13378, True)],
            {900: ("com.docker.backend.exe", 300.0, "")})
        self.assertEqual(rows[0]["kind"], "docker")

    def test_unknown_pid_fallback_name(self):
        rows = self._run([(31337, 9000, False)], {})
        self.assertEqual(rows[0]["name"], "pid 31337")
        self.assertIsNone(rows[0]["rss"])

    def test_label_overrides_name(self):
        rows = self._run([(4242, 6310, False)],
                         {4242: ("python.exe", 10.0, "")},
                         labels={6310: "PinePort UI"})
        self.assertEqual(rows[0]["name"], "PinePort UI")
        self.assertEqual(rows[0]["process"], "python.exe")

    def test_sorted_by_rss_desc(self):
        rows = self._run(
            [(1, 100, False), (2, 200, False)],
            {1: ("a.exe", 10.0, ""), 2: ("b.exe", 500.0, "")})
        self.assertEqual([r["pid"] for r in rows], [2, 1])


class LinuxGather(unittest.TestCase):
    def test_label_keeps_original_process_name(self):
        output = ('Netid State Recv-Q Send-Q Local Address:Port Peer Address:Port Process\n'
                  'tcp LISTEN 0 128 127.0.0.1:631 0.0.0.0:* users:(("cupsd",pid=80,fd=6))\n')
        with mock.patch.object(pp, "ss_out", return_value=output), \
             mock.patch.object(pp, "load_labels", return_value={631: "Local printing"}), \
             mock.patch.object(pp, "mem_mb", return_value=10.0), \
             mock.patch.object(pp, "cmdline", return_value=""), \
             mock.patch.object(pp, "badge_ports", return_value=[]):
            row, = pp.linux_gather()
        self.assertEqual(row["name"], "Local printing")
        self.assertEqual(row["process"], "cupsd")


class WinKill(unittest.TestCase):
    def test_terminate_success(self):
        fake = mock.MagicMock()
        fake.name.return_value = "node.exe"
        fake.wait.return_value = 0
        with mock.patch.object(pp, "_psutil") as ps:
            ps.Process.return_value = fake
            ps.NoSuchProcess = type("NoSuchProcess", (Exception,), {})
            ps.AccessDenied = type("AccessDenied", (Exception,), {})
            msg = pp.win_kill_pid(4242, 3000)
        self.assertEqual(msg, "stopped node.exe (pid 4242) on :3000")
        fake.terminate.assert_called_once()
        fake.kill.assert_not_called()

    def test_escalates_to_kill(self):
        fake = mock.MagicMock()
        fake.name.return_value = "node.exe"
        fake.wait.side_effect = [Exception("timeout"), 0]
        with mock.patch.object(pp, "_psutil") as ps:
            ps.Process.return_value = fake
            ps.NoSuchProcess = type("NoSuchProcess", (Exception,), {})
            ps.AccessDenied = type("AccessDenied", (Exception,), {})
            msg = pp.win_kill_pid(4242, 3000)
        self.assertIn("stopped node.exe", msg)
        fake.kill.assert_called_once()

    def test_access_denied_honest_message(self):
        fake = mock.MagicMock()
        fake.name.return_value = "system.exe"
        with mock.patch.object(pp, "_psutil") as ps:
            AD = type("AccessDenied", (Exception,), {})
            fake.terminate.side_effect = AD()
            ps.Process.return_value = fake
            ps.NoSuchProcess = type("NoSuchProcess", (Exception,), {})
            ps.AccessDenied = AD
            msg = pp.win_kill_pid(4, 445)
        self.assertIn("elevated", msg)
        self.assertIn("no permission", msg)

    def test_no_such_process(self):
        with mock.patch.object(pp, "_psutil") as ps:
            ns = type("NoSuchProcess", (Exception,), {})
            ps.Process.side_effect = ns("gone")
            ps.NoSuchProcess = ns
            ps.AccessDenied = type("AccessDenied", (Exception,), {})
            msg = pp.win_kill_pid(9999, 80)
        self.assertIn("already gone", msg)

    def test_no_psutil(self):
        with mock.patch.object(pp, "_psutil", None):
            msg = pp.win_kill_pid(5, 80)
        self.assertIn("pip install psutil", msg)

    def test_win_kill_port_finds_listener(self):
        with mock.patch.object(pp, "win_listeners",
                               return_value=[(4242, 6310, True)]), \
             mock.patch.object(pp, "win_kill_pid",
                               return_value="stopped x (pid 4242) on :6310") as kp, \
             mock.patch.object(pp, "docker_container_for_port", return_value=None):
            msg = pp.win_kill_port("6310")
        self.assertEqual(msg, "stopped x (pid 4242) on :6310")
        kp.assert_called_once_with(4242, 6310)

    def test_win_kill_port_nothing_there(self):
        with mock.patch.object(pp, "win_listeners", return_value=[]), \
             mock.patch.object(pp, "docker_container_for_port", return_value=None):
            msg = pp.win_kill_port(1234)
        self.assertEqual(msg, "nothing listening on :1234")

    def test_win_kill_port_rejects_changed_listener(self):
        with mock.patch.object(pp, "win_listeners",
                               return_value=[(1111, 6310, True)]), \
             mock.patch.object(pp, "win_kill_pid") as kp, \
             mock.patch.object(pp, "docker_container_for_port", return_value=None):
            msg = pp.win_kill_port(6310, expected_pid=2222)
        self.assertIn("listener on :6310 changed", msg)
        kp.assert_not_called()

    def test_win_kill_port_docker_first(self):
        with mock.patch.object(pp, "docker_container_for_port", return_value="abc123"), \
             mock.patch.object(pp.subprocess, "run") as run, \
             mock.patch.object(pp, "win_listeners") as wl:
            run.return_value = mock.MagicMock(returncode=0, stdout="pine_container", stderr="")
            msg = pp.win_kill_port(5432)
        self.assertIn("docker container pine_container", msg)
        wl.assert_not_called()

    def test_docker_missing_is_not_an_error(self):
        with mock.patch.object(pp.subprocess, "run",
                               side_effect=FileNotFoundError):
            self.assertIsNone(pp.docker_container_for_port(5432))

    def test_docker_timeout_is_reported(self):
        with mock.patch.object(
                pp.subprocess, "run",
                side_effect=subprocess.TimeoutExpired("docker", 5)):
            with self.assertRaises(pp.DockerTimeout):
                pp.docker_container_for_port(5432)


class WinStats(unittest.TestCase):
    def test_shape_with_psutil(self):
        t = mock.MagicMock(idle=500.0, user=100.0, system=50.0)
        t.__iter__ = lambda s: iter([100.0, 50.0, 500.0])
        vm = mock.MagicMock(percent=55.5, used=8 * 2**30, total=16 * 2**30)
        du = mock.MagicMock(percent=70.2, free=100 * 2**30)
        with mock.patch.object(pp, "_psutil") as ps, \
             mock.patch.object(pp, "_last_win_cpu", None):
            ps.cpu_times.return_value = t
            ps.virtual_memory.return_value = vm
            ps.disk_usage.return_value = du
            ps.boot_time.return_value = 0
            st = pp.win_sys_stats()
        for k in ("ram_pct", "ram_used", "ram_total", "cpu_pct", "disk_pct",
                  "disk_free", "uptime", "load1", "net_down", "net_up", "conns"):
            self.assertIn(k, st)
        self.assertEqual(st["ram_pct"], 55.5)
        self.assertEqual(st["ram_used"], 8.0)
        self.assertEqual(st["ram_total"], 16.0)
        self.assertEqual(st["disk_pct"], 70.2)
        self.assertEqual(st["load1"], 0.0)

    def test_shape_without_psutil(self):
        with mock.patch.object(pp, "_psutil", None):
            st = pp.win_sys_stats()
        self.assertEqual(st["uptime"], "-")
        self.assertEqual(st["conns"], 0)
        self.assertEqual(st["load1"], 0.0)


class PlatformConfig(unittest.TestCase):
    def test_windows_needle_installed_location(self):
        with tempfile.TemporaryDirectory() as td:
            needle = os.path.join(td, "Needle", "bin", "needle.py")
            os.makedirs(os.path.dirname(needle))
            with open(needle, "w") as f:
                f.write("# test")
            with mock.patch.object(pp, "IS_WIN", True), \
                 mock.patch.object(pp.shutil, "which", return_value=None), \
                 mock.patch.dict(os.environ, {"LOCALAPPDATA": td}):
                cmd = pp._addon_cmd("needle")
        self.assertEqual(cmd, [sys.executable, needle])

    def test_windows_python_addon_on_path(self):
        found = os.path.join("C:\\", "tools", "needle.py")
        with mock.patch.object(pp, "IS_WIN", True), \
             mock.patch.object(pp.shutil, "which",
                               side_effect=[None, found]):
            cmd = pp._addon_cmd("needle")
        self.assertEqual(cmd, [sys.executable, found])

    def test_linux_config_path(self):
        with mock.patch.object(pp, "IS_WIN", False):
            p = pp.CONFIG_PATH("pineports-pin")
        self.assertTrue(p.endswith(os.path.join(".config", "pineports-pin")))

    def test_windows_config_path(self):
        with mock.patch.object(pp, "IS_WIN", True), \
             mock.patch.dict(os.environ, {"APPDATA": tempfile.gettempdir()}):
            p = pp.CONFIG_PATH("pineports-pin")
        self.assertEqual(p, os.path.join(tempfile.gettempdir(), "pineports",
                                         "pineports-pin"))
        self.assertTrue(os.path.isdir(os.path.dirname(p)))

    def test_docker_constant(self):
        expected = "docker" if pp.IS_WIN else "/usr/bin/docker"
        self.assertEqual(pp.DOCKER, expected)

    def test_dispatch_matches_platform(self):
        if pp.IS_WIN:
            self.assertIs(pp.gather, pp.win_gather)
            self.assertIs(pp.sys_stats, pp.win_sys_stats)
            self.assertIs(pp.kill_port, pp.win_kill_port)
        else:
            self.assertIs(pp.gather, pp.linux_gather)
            self.assertIs(pp.sys_stats, pp.linux_sys_stats)
            self.assertIs(pp.kill_port, pp.linux_kill_port)

    def test_set_pin(self):
        with tempfile.TemporaryDirectory() as td, \
             mock.patch.object(pp, "PIN_FILE", os.path.join(td, "pin")), \
             mock.patch("getpass.getpass", side_effect=["1234", "1234"]):
            pp.set_pin()
            with open(pp.PIN_FILE) as f:
                saved = f.read().strip()
        self.assertTrue(saved.startswith("$argon2id$v=19$"))
        self.assertEqual(pp._verify_pin_record("1234", saved), (True, False))

    def test_save_pin_rejects_invalid_values(self):
        for value in (None, 1234, "123", "12345", "12x4", "１２３４"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                pp.save_pin(value)

    def test_pin_records_use_random_16_byte_salts(self):
        first = pp.make_pin_record("1234")
        second = pp.make_pin_record("1234")
        self.assertNotEqual(first, second)
        self.assertEqual(pp._parse_argon2_record(first),
                         (65536, 3, 1, 16, 32))
        self.assertEqual(pp._verify_pin_record("1234", first), (True, False))
        self.assertEqual(pp._verify_pin_record("9999", first), (False, False))

    def test_legacy_sha256_migrates_after_successful_login(self):
        legacy = hashlib.sha256(b"1234").hexdigest()
        with tempfile.TemporaryDirectory() as td, \
             mock.patch.object(pp, "PIN_FILE", os.path.join(td, "pin")), \
             mock.patch.object(pp, "_login_fails", 0), \
             mock.patch.object(pp, "_login_locked_until", 0.0):
            with open(pp.PIN_FILE, "w", encoding="ascii") as f:
                f.write(legacy + "\n")
            self.assertEqual(pp.try_login("1234"), "ok")
            migrated = pp.pin_hash()
        self.assertTrue(migrated.startswith("$argon2id$v=19$"))
        self.assertEqual(pp._verify_pin_record("1234", migrated), (True, False))

    def test_unsafe_argon2_parameters_are_rejected_before_verification(self):
        record = "$argon2id$v=19$m=999999999,t=3,p=1$MDAwMDAwMDAwMDAwMDAwMA$MDAwMDAwMDAwMDAwMDAwMA"
        fake_argon2 = mock.Mock()
        with mock.patch.object(pp, "Argon2id", fake_argon2):
            self.assertEqual(pp._verify_pin_record("1234", record),
                             (False, False))
        fake_argon2.verify_phc_encoded.assert_not_called()


class HTTPS(unittest.TestCase):
    def _tls_patches(self, directory):
        return (
            mock.patch.object(pp, "CA_KEY_FILE", os.path.join(directory, "ca.key")),
            mock.patch.object(pp, "CA_CERT_FILE", os.path.join(directory, "ca.crt")),
            mock.patch.object(pp, "TLS_KEY_FILE", os.path.join(directory, "tls.key")),
            mock.patch.object(pp, "TLS_CERT_FILE", os.path.join(directory, "tls.crt")),
        )

    def test_certificate_generation_preserves_ca_and_adds_new_sans(self):
        with tempfile.TemporaryDirectory() as td:
            patches = self._tls_patches(td)
            with patches[0], patches[1], patches[2], patches[3]:
                pp.ensure_tls_certificate()
                with open(pp.CA_CERT_FILE, "rb") as f:
                    original_ca = f.read()
                with open(pp.TLS_CERT_FILE, "rb") as f:
                    original_server = f.read()

                with mock.patch.dict(os.environ, {
                        "PINEPORT_TLS_NAMES": "pineport.test,10.23.45.67"}):
                    pp.ensure_tls_certificate()
                with open(pp.CA_CERT_FILE, "rb") as f:
                    self.assertEqual(f.read(), original_ca)
                with open(pp.TLS_CERT_FILE, "rb") as f:
                    renewed_server = f.read()
                self.assertNotEqual(renewed_server, original_server)
                certificate = pp._read_certificate(pp.TLS_CERT_FILE)
                san = certificate.extensions.get_extension_for_class(
                    pp.x509.SubjectAlternativeName).value
                self.assertIn("pineport.test",
                              san.get_values_for_type(pp.x509.DNSName))
                self.assertIn("10.23.45.67", [str(value) for value in
                              san.get_values_for_type(pp.x509.IPAddress)])

    def test_https_login_trust_and_plaintext_rejection(self):
        with tempfile.TemporaryDirectory() as td:
            patches = self._tls_patches(td)
            pin_patch = mock.patch.object(pp, "PIN_FILE", os.path.join(td, "pin"))
            with patches[0], patches[1], patches[2], patches[3], pin_patch, \
                 mock.patch.object(pp, "_login_fails", 0), \
                 mock.patch.object(pp, "_login_locked_until", 0.0):
                pp.SESSIONS.clear()
                pp.save_pin("1234")
                server = pp.create_https_server(("127.0.0.1", 0))
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                port = server.server_address[1]
                try:
                    context = ssl.create_default_context(cafile=pp.CA_CERT_FILE)
                    conn = http.client.HTTPSConnection(
                        "localhost", port, context=context, timeout=10)
                    conn.request("POST", "/api/login", body="1234")
                    response = conn.getresponse()
                    self.assertEqual(response.status, 200)
                    cookie = response.getheader("Set-Cookie")
                    self.assertIn("; Secure;", cookie)
                    response.read()
                    conn.close()

                    plaintext = http.client.HTTPConnection(
                        "127.0.0.1", port, timeout=10)
                    plaintext.request("GET", "/")
                    with self.assertRaises((ConnectionError,
                                            http.client.RemoteDisconnected,
                                            ssl.SSLError)):
                        plaintext.getresponse()
                    plaintext.close()
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=5)
                    pp.SESSIONS.clear()

    def test_ca_certificate_download_is_public(self):
        with tempfile.TemporaryDirectory() as td:
            patches = self._tls_patches(td)
            with patches[0], patches[1], patches[2], patches[3]:
                server = pp.create_https_server(("127.0.0.1", 0))
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                port = server.server_address[1]
                try:
                    context = ssl.create_default_context(cafile=pp.CA_CERT_FILE)
                    conn = http.client.HTTPSConnection(
                        "localhost", port, context=context, timeout=10)
                    # No session cookie: the route must be public like the icons.
                    conn.request("GET", "/ca.crt")
                    response = conn.getresponse()
                    body = response.read()
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.getheader("Content-Type"),
                                     "application/x-x509-ca-cert")
                    self.assertIn("attachment", response.getheader(
                        "Content-Disposition") or "")
                    with open(pp.CA_CERT_FILE, "rb") as f:
                        self.assertEqual(body, f.read())
                    conn.close()
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=5)

    def test_update_routes_require_auth_and_json(self):
        with tempfile.TemporaryDirectory() as td:
            patches = self._tls_patches(td)
            with patches[0], patches[1], patches[2], patches[3], \
                 mock.patch.object(pp, "pin_hash", return_value="current"), \
                 mock.patch.dict(pp.SESSIONS, {"session": "current"}), \
                 mock.patch.object(pp, "update_supported", return_value=True), \
                 mock.patch.object(pp, "UPDATER") as updater:
                updater.status.return_value = {"available": "0.14.0", "updating": False}
                server = pp.create_https_server(("127.0.0.1", 0))
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    context = ssl.create_default_context(cafile=pp.CA_CERT_FILE)
                    with closing(http.client.HTTPSConnection(
                            "localhost", server.server_address[1], context=context, timeout=10)) as conn:
                        def request(method, headers=None, body=None, path="/api/update"):
                            conn.request(method, path, body=body, headers=headers or {})
                            response = conn.getresponse()
                            return response.status, response.read()

                        self.assertEqual(request("GET")[0], 403)
                        self.assertEqual(request("POST")[0], 403)
                        auth = {"Cookie": "ports_auth=session"}
                        body = '{"version":"0.14.0"}'
                        self.assertEqual(request("POST", auth, body)[0], 415)
                        updater.start.assert_not_called()
                        code, data = request("GET", auth)
                        self.assertEqual(code, 200)
                        self.assertEqual(json.loads(data)["available"], "0.14.0")
                        self.assertEqual(request("POST", {
                            **auth, "Content-Type": "application/json"}, body)[0], 202)
                        updater.start.assert_called_once_with("0.14.0")

                        path = "/api/settings/auto-update"
                        toggle = '{"enabled":true}'
                        self.assertEqual(request("POST", body=toggle, path=path)[0], 403)
                        self.assertEqual(request("POST", auth, toggle, path)[0], 415)
                        headers = {**auth, "Content-Type": "application/json"}
                        self.assertEqual(request("POST", headers, '{"enabled":1}', path)[0], 400)
                        updater.set_auto_update.assert_not_called()
                        code, data = request("POST", headers, toggle, path)
                        self.assertEqual(code, 200)
                        self.assertTrue(json.loads(data)["auto_update"]["enabled"])
                        updater.set_auto_update.assert_called_once_with(True)
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=5)


class DashboardPreferences(unittest.TestCase):
    def test_button_settings_merge_by_device_and_preserve_other_preferences(self):
        with tempfile.TemporaryDirectory() as td, \
             mock.patch.object(pp, "UI_PREFERENCES_FILE", os.path.join(td, "ui.json")):
            original = {"theme": "tokyo", "service_visibility": {'["worker",[9000]]': True}}
            pp.update_ui_preferences(original)
            pp.update_ui_preferences({"service_buttons": {"mobile": {"height": 26}}})
            pp.update_ui_preferences({"service_buttons": {"desktop": {"height": 18}}})
            pp.update_ui_preferences({"service_buttons": {"mobile": {"show_kill": False}}})
            pp.update_ui_preferences({"service_buttons": {"mobile": {"show_hide": True}}})
            expected = {**original, "service_buttons": {
                "mobile": {"height": 26, "show_kill": False, "show_hide": True},
                "desktop": {"height": 18}}}
            self.assertEqual(pp.read_ui_preferences(), expected)
            pp.update_ui_preferences({"service_buttons": {"mobile": {"height": None}}})
            expected["service_buttons"]["mobile"]["height"] = None
            pp.update_ui_preferences({"theme": "paper"})
            self.assertEqual(pp.read_ui_preferences(), {**expected, "theme": "paper"})

    def test_previous_button_visibility_applies_to_both_actions(self):
        with tempfile.TemporaryDirectory() as td, \
             mock.patch.object(pp, "UI_PREFERENCES_FILE", os.path.join(td, "ui.json")):
            with open(pp.UI_PREFERENCES_FILE, "w", encoding="utf-8") as f:
                json.dump({"theme": "paper", "service_visibility": {}, "service_buttons": {
                    "mobile": {"height": 24, "hidden": True}, "desktop": {"hidden": False}}}, f)
            self.assertEqual(pp.read_ui_preferences()["service_buttons"], {
                "mobile": {"height": 24, "show_hide": False, "show_kill": False},
                "desktop": {"show_hide": True, "show_kill": True}})
            pp.update_ui_preferences({"service_buttons": {"mobile": {"show_hide": True}}})
            self.assertEqual(pp.read_ui_preferences()["service_buttons"]["mobile"],
                             {"height": 24, "show_hide": True, "show_kill": False})

    def test_invalid_button_settings_do_not_overwrite_saved_settings(self):
        with tempfile.TemporaryDirectory() as td, \
             mock.patch.object(pp, "UI_PREFERENCES_FILE", os.path.join(td, "ui.json")):
            saved = pp.update_ui_preferences({"service_buttons": {"mobile": {"height": 40}}})
            for invalid in (True, None, [], {}, {"tablet": {"hidden": True}}, {"desktop": 1},
                            {"mobile": {}}, {"desktop": {"hidden": 1}}, {"mobile": {"width": 32}},
                            {"desktop": {"show_hide": "no"}}, {"mobile": {"show_kill": 1}},
                            {"mobile": {"height": 17}}, {"mobile": {"height": 41}},
                            {"mobile": {"height": 20.5}}, {"mobile": {"height": "20px"}}):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    pp.update_ui_preferences({"service_buttons": invalid})
            self.assertEqual(pp.read_ui_preferences(), saved)

    def test_first_browser_imports_and_later_browsers_share_edits(self):
        with tempfile.TemporaryDirectory() as td, \
             mock.patch.object(pp, "UI_PREFERENCES_FILE", os.path.join(td, "ui.json")), \
             mock.patch.object(pp, "pin_hash", return_value="current"), \
             mock.patch.dict(pp.SESSIONS, {"desktop": "current", "phone": "current"}), \
             mock.patch.object(pp, "gather", return_value=[]), \
             mock.patch.object(pp, "sys_stats", return_value={}), \
             pp.ThreadingHTTPServer(("127.0.0.1", 0), pp.Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()

            def request(path, session=None, change=None):
                headers = {"Cookie": f"ports_auth={session}"} if session else {}
                body = None
                if change is not None:
                    headers["Content-Type"] = "application/json"
                    body = json.dumps(change)
                with closing(http.client.HTTPConnection(*server.server_address, timeout=10)) as conn:
                    conn.request("POST" if body is not None else "GET", path, body, headers)
                    response = conn.getresponse()
                    return response.status, response.read()

            settings = "/api/settings/ui"
            worker = '["worker",[9000]]'
            dhcp = '["svchost",[68]]'
            imported = {"theme": "tokyo", "service_visibility": {
                worker: {"name": "Worker", "ports": [9000]}, dhcp: True}}
            try:
                self.assertEqual(request(settings, change=imported)[0], 403)
                self.assertIsNone(json.loads(request("/api/services", "phone")[1])["ui_preferences"])
                self.assertEqual(request(settings, "desktop", {"theme": "constructor"})[0], 400)
                self.assertEqual(request(settings, "desktop", {**imported, "import": True})[0], 200)

                status, payload = request(settings, "phone", {"theme": "paper", "import": True})
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(payload), imported)
                login_page = request("/")[1]
                self.assertTrue(b"const savedTheme='tokyo'" in login_page,
                                "the login page should use the shared theme")

                self.assertEqual(request(settings, "phone", {"theme": "auto"})[0], 200)
                self.assertEqual(request(settings, "desktop", {"service_visibility": {worker: True}})[0], 200)
                expected = {"theme": "auto", "service_visibility": {worker: True, dhcp: True}}
                payload = request("/api/services", "phone")[1]
                self.assertEqual(json.loads(payload)["ui_preferences"], expected)
                with open(pp.UI_PREFERENCES_FILE, encoding="utf-8") as f:
                    self.assertEqual(json.load(f), expected)
            finally:
                server.shutdown()
                thread.join(timeout=5)


class WindowsStartupSettings(unittest.TestCase):
    def test_linux_snapshot_hides_startup(self):
        with mock.patch.object(pp, "IS_WIN", False), \
             mock.patch.object(pp, "update_supported", return_value=True), \
             mock.patch.object(pp, "read_hubs", return_value={"hubs": []}), \
             mock.patch.object(pp, "auto_update_enabled", return_value=False):
            self.assertEqual(pp.settings_snapshot(), {
                "windows": False, "startup": {"supported": False},
                "auto_update": {"supported": True, "enabled": False},
                "pairing": {"open": False, "expires_at": None}, "hubs": 0})

    def test_windows_startup_invokes_manager_action(self):
        completed = mock.MagicMock(returncode=0, stdout='{"enabled":true}\n',
                                   stderr="")
        with mock.patch.object(pp, "IS_WIN", True), \
             mock.patch.object(pp.os.path, "isfile", return_value=True), \
             mock.patch.object(pp.subprocess, "run", return_value=completed) as run:
            self.assertTrue(pp.windows_startup("enable"))
        command = run.call_args.args[0]
        self.assertEqual(command[-1], "startup-enable")
        self.assertIn(pp.WINDOWS_MANAGER, command)
        self.assertEqual(run.call_args.kwargs["timeout"], 10)

    def test_windows_startup_reports_manager_error(self):
        completed = mock.MagicMock(returncode=1, stdout="", stderr="shortcut failed")
        with mock.patch.object(pp, "IS_WIN", True), \
             mock.patch.object(pp.os.path, "isfile", return_value=True), \
             mock.patch.object(pp.subprocess, "run", return_value=completed), \
             self.assertRaisesRegex(pp.StartupError, "shortcut failed"):
            pp.windows_startup("disable")

    def test_windows_snapshot_preserves_error(self):
        with mock.patch.object(pp, "IS_WIN", True), \
             mock.patch.object(pp, "update_supported", return_value=True), \
             mock.patch.object(pp, "read_hubs", return_value={"hubs": []}), \
             mock.patch.object(pp, "auto_update_enabled", return_value=True), \
             mock.patch.object(pp, "windows_startup",
                               side_effect=pp.StartupError("unavailable")):
            self.assertEqual(pp.settings_snapshot(), {
                "windows": True,
                "startup": {"supported": False, "error": "unavailable"},
                "auto_update": {"supported": True, "enabled": True},
                "pairing": {"open": False, "expires_at": None}, "hubs": 0})


class NetStats(unittest.TestCase):
    def test_rate_from_delta(self):
        with mock.patch.object(pp, "_last_net", None), \
             mock.patch.object(pp.time, "monotonic", side_effect=[100.0, 102.0]):
            self.assertEqual(pp.net_rate("eth0", 1000, 500), (0, 0))  # first call
            self.assertEqual(pp.net_rate("eth0", 5000, 2500), (2000, 1000))

    def test_rate_resets_on_iface_change_and_counter_wrap(self):
        with mock.patch.object(pp, "_last_net", None), \
             mock.patch.object(pp.time, "monotonic", side_effect=[1.0, 2.0, 3.0]):
            pp.net_rate("eth0", 10**9, 10**9)
            self.assertEqual(pp.net_rate("wlan0", 10, 10), (0, 0))
            self.assertEqual(pp.net_rate("wlan0", 5, 5), (0, 0))  # never negative

    def test_hex_loopback(self):
        self.assertTrue(pp._hex_loopback("0100007F"))           # 127.0.0.1
        self.assertFalse(pp._hex_loopback("DA0A010A"))          # 10.1.10.218
        self.assertTrue(pp._hex_loopback("00000000000000000000000001000000"))  # ::1
        self.assertTrue(pp._hex_loopback("0000000000000000FFFF00000100007F"))  # ::ffff:127.0.0.1
        self.assertFalse(pp._hex_loopback("0000000000000000FFFF0000DA0A010A"))

    def test_win_net_skips_virtual_adapters(self):
        C = lambda r, t: mock.MagicMock(bytes_recv=r, bytes_sent=t)
        nics = {"Ethernet": C(100, 50), "Loopback Pseudo-Interface 1": C(9, 9),
                "vEthernet (WSL)": C(9, 9), "Tailscale": C(9, 9)}
        with mock.patch.object(pp, "_psutil") as ps, \
             mock.patch.object(pp, "net_rate", side_effect=lambda k, r, t: (r, t)):
            ps.net_io_counters.return_value = nics
            self.assertEqual(pp.win_net(), (100, 50))

    def test_win_conns_counts_established_remote(self):
        A = lambda ip: mock.MagicMock(ip=ip)
        conns = [mock.MagicMock(status="ESTABLISHED", raddr=A("8.8.8.8")),
                 mock.MagicMock(status="ESTABLISHED", raddr=A("127.0.0.1")),
                 mock.MagicMock(status="LISTEN", raddr=()),
                 mock.MagicMock(status="TIME_WAIT", raddr=A("1.1.1.1"))]
        with mock.patch.object(pp, "_psutil") as ps:
            ps.net_connections.return_value = conns
            self.assertEqual(pp.win_conns(), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
