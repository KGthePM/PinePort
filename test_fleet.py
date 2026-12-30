#!/usr/bin/env python3
"""Hub-mode tests for PinePort — read-only hub keys and pairing.

Loads the pineports script from this folder (SourceFileLoader, same pattern
as test_crossplatform.py), patches every config path into a TemporaryDirectory
so the real ~/.config is never touched, starts a real HTTPS server on an
ephemeral port, and exercises the hub-key auth path end to end.

Run: python3 test_fleet.py
"""
import hashlib, hmac, http.client, importlib.machinery, importlib.util, io, json, os, re, shutil, ssl, stat, subprocess, sys, tempfile, threading, time, unittest
from contextlib import contextmanager, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "pineports")

loader = importlib.machinery.SourceFileLoader("pineports_mod", SCRIPT)
spec = importlib.util.spec_from_loader("pineports_mod", loader)
pp = importlib.util.module_from_spec(spec)
loader.exec_module(pp)

# Phase 2 loads the script a second time so the "hub" copy has its own
# globals (fleet file, locks) separate from the member copy.
hub_loader = importlib.machinery.SourceFileLoader("pineports_hub_mod", SCRIPT)
hub_spec = importlib.util.spec_from_loader("pineports_hub_mod", hub_loader)
pp_hub = importlib.util.module_from_spec(hub_spec)
hub_loader.exec_module(pp_hub)


HUB_HEADER = "Authorization"

PAIR_ALPHABET = set("ABCDEFGHJKLMNPQRSTUVWXYZ23456789")


def proof_for(code, ca_fingerprint, hub_id):
    """The HMAC the hub computes: HMAC-SHA256(code without dashes,
    ca_fingerprint + hub_id). Deliberately independent of the app code."""
    return hmac.new(code.replace("-", "").encode("ascii"),
                    (ca_fingerprint + hub_id).encode("ascii"),
                    "sha256").hexdigest()


def independent_ca_fingerprint(pem_path):
    """The test's own fingerprint computation (not the app under test)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    with open(pem_path, "rb") as f:
        cert = x509.load_pem_x509_certificate(f.read())
    return hashlib.sha256(
        cert.public_bytes(serialization.Encoding.DER)).hexdigest()


def hub_headers(hub_id, key):
    return {HUB_HEADER: f"PinePort-Hub {hub_id}:{key}"}


class FleetRig(unittest.TestCase):
    """HTTP helpers shared by the phase 1 and phase 2 rigs."""

    def _get(self, port, path, headers=None):
        context = ssl.create_default_context(cafile=pp.CA_CERT_FILE)
        conn = http.client.HTTPSConnection("localhost", port,
                                           context=context, timeout=10)
        conn.request("GET", path, headers=headers or {})
        r = conn.getresponse()
        body = r.read()
        conn.close()
        return r.status, body

    def _post(self, port, path, headers=None, body=b""):
        context = ssl.create_default_context(cafile=pp.CA_CERT_FILE)
        conn = http.client.HTTPSConnection("localhost", port,
                                           context=context, timeout=10)
        conn.request("POST", path, body=body, headers=headers or {})
        r = conn.getresponse()
        data = r.read()
        conn.close()
        return r.status, data

    def _post_json(self, port, path, obj, headers=None):
        return self._post(port, path,
                          {**(headers or {}), "Content-Type": "application/json"},
                          json.dumps(obj).encode())

    def _login(self, port, pin="1234"):
        context = ssl.create_default_context(cafile=pp.CA_CERT_FILE)
        conn = http.client.HTTPSConnection("localhost", port,
                                           context=context, timeout=10)
        conn.request("POST", "/api/login", body=pin.encode())
        r = conn.getresponse()
        cookie = r.getheader("Set-Cookie") or ""
        r.read()
        conn.close()
        return r.status, cookie


class FleetMember(FleetRig):
    """Shared rig: one member PC with its own temp config dir + TLS server."""

    def _patches(self, td):
        return [
            mock.patch.object(pp, "PIN_FILE", os.path.join(td, "pin")),
            mock.patch.object(pp, "CA_KEY_FILE", os.path.join(td, "ca.key")),
            mock.patch.object(pp, "CA_CERT_FILE", os.path.join(td, "ca.crt")),
            mock.patch.object(pp, "TLS_KEY_FILE", os.path.join(td, "tls.key")),
            mock.patch.object(pp, "TLS_CERT_FILE", os.path.join(td, "tls.crt")),
            mock.patch.object(pp, "HUBS_FILE", os.path.join(td, "hubs.json")),
            mock.patch.object(pp, "HUB_LOG_FILE", os.path.join(td, "hub-log.json")),
            # throttle/rate state is global; reset it per test
            mock.patch.object(pp, "_hubs_ok", True),
            mock.patch.object(pp, "_hub_key_fails", 0),
            mock.patch.object(pp, "_hub_locked_until", 0.0),
            mock.patch.object(pp, "_hub_last_flush", 0.0),
        ]

    def test_calls_over_the_rate_limit_are_told_to_wait(self):
        with self.member() as (port, hub_id, key):
            with mock.patch.object(pp, "HUB_RATE_LIMIT", 0):
                status, _body = self._get(port, "/api/services",
                                          hub_headers(hub_id, key))
            self.assertEqual(status, 429)

    @contextmanager
    def member(self):
        """Yield (port, hub_id, key) with everything isolated + gather mocked."""
        pp._hub_call_times.clear()
        pp.SESSIONS.clear()
        with tempfile.TemporaryDirectory() as td:
            patches = self._patches(td)
            with mock.patch.object(pp, "gather",
                                   return_value=[{"port": 3000, "pid": 412,
                                                  "rss": 1024, "name": "x"}]), \
                 mock.patch.object(pp, "sys_stats",
                                   return_value={"cpu": 3.0, "mem": 40.0}), \
                 patches[0], patches[1], patches[2], patches[3], patches[4], \
                 patches[5], patches[6], patches[7], patches[8], patches[9], \
                 patches[10]:
                pp.save_pin("1234")
                hub_id, key = pp.add_hub("testhub")
                server = pp.create_https_server(("127.0.0.1", 0))
                thread = threading.Thread(target=server.serve_forever,
                                          args=(0.02,), daemon=True)
                thread.start()
                try:
                    yield server.server_address[1], hub_id, key
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=5)
                    pp.SESSIONS.clear()

    # -- happy path ------------------------------------------------------

    def test_good_hub_key_gets_services_without_ui_preferences(self):
        with self.member() as (port, hub_id, key):
            status, body = self._get(port, "/api/services",
                                     hub_headers(hub_id, key))
            self.assertEqual(status, 200)
            data = json.loads(body)
            self.assertEqual(len(data["services"]), 1)
            self.assertIn("stats", data)
            self.assertNotIn("ui_preferences", data)
            self.assertNotIn("ui_preferences_error", data)
            self.assertEqual(data.get("hub"), {
                "allow_kill": False, "version": pp.VERSION,
                "addons": sorted(pp.ADDONS)})

    # -- refused credentials ---------------------------------------------

    def test_wrong_key_is_refused(self):
        with self.member() as (port, hub_id, key):
            status, body = self._get(port, "/api/services",
                                     hub_headers(hub_id, "00" * 32))
            self.assertEqual(status, 403)
            self.assertNotIn(b'"services"', body)

    def test_wrong_hub_id_is_refused(self):
        with self.member() as (port, hub_id, key):
            status, body = self._get(port, "/api/services",
                                     hub_headers("0" * 12, key))
            self.assertEqual(status, 403)
            self.assertNotIn(b'"services"', body)

    def test_missing_header_still_needs_pin(self):
        with self.member() as (port, hub_id, key):
            status, body = self._get(port, "/api/services")
            self.assertEqual(status, 200)
            self.assertNotIn(b'"services"', body)  # login page, not data

    def test_hub_key_sent_as_cookie_is_refused(self):
        with self.member() as (port, hub_id, key):
            status, body = self._get(
                port, "/api/services",
                {"Cookie": f"ports_auth={key}"})
            self.assertNotIn(b'"services"', body)

    def test_malformed_header_is_refused(self):
        with self.member() as (port, hub_id, key):
            status, body = self._get(port, "/api/services",
                                     {HUB_HEADER: "PinePort-Hub garbage"})
            self.assertNotIn(b'"services"', body)

    # -- hub keys reach only the read routes while kill is off ------------

    def test_hub_key_refused_on_settings_update_pin_ui_kill(self):
        # without the raised limit the later calls would be refused for their
        # rate, not for their route
        with self.member() as (port, hub_id, key), \
                mock.patch.object(pp, "HUB_RATE_LIMIT", 100):
            hdrs = hub_headers(hub_id, key)
            status, body = self._get(port, "/api/settings", hdrs)
            self.assertEqual(status, 403, body)
            self.assertNotIn(b"pin_hash", body)
            status, body = self._get(port, "/api/update", hdrs)
            self.assertEqual(status, 403, body)
            status, body = self._get(port, "/api/hubs", hdrs)
            self.assertEqual(status, 403, body)
            status, body = self._post(port, "/api/settings/pin", hdrs,
                                      json.dumps({"pin": "9999"}).encode())
            self.assertEqual(status, 403, body)
            status, body = self._post(port, "/api/settings/ui",
                                      {**hdrs, "Content-Type": "application/json"},
                                      json.dumps({}).encode())
            self.assertEqual(status, 403, body)
            status, body = self._post(port, "/api/kill", hdrs,
                                      json.dumps({"port": 3000,
                                                  "pid": 412}).encode())
            self.assertEqual(status, 403, body)

    # -- add-on with a hub key runs cached args ---------------------------

    def test_addon_live_flag_is_ignored_with_hub_key(self):
        addons = {"testgpu": {"cmd": ["fake-cmd"],
                              "live": ["--live"],
                              "cached": ["--cached"],
                              "timeout": (1, 2)}}
        fake = mock.Mock(returncode=0, stdout='{"ok": true}', stderr="")
        with self.member() as (port, hub_id, key):
            with mock.patch.object(pp, "ADDONS", addons), \
                 mock.patch.object(pp.subprocess, "run", return_value=fake) as run:
                status, body = self._get(
                    port, "/api/addon/testgpu?live=1",
                    hub_headers(hub_id, key))
                self.assertEqual(status, 200)
                self.assertEqual(run.call_args.args[0],
                                 ["fake-cmd", "--cached"])
                data = json.loads(body)
                self.assertIs(data.get("_live"), False)

    # -- lockout ----------------------------------------------------------

    def test_twenty_bad_keys_lock_out_hub_calls_but_not_pin_login(self):
        with self.member() as (port, hub_id, key):
            for _ in range(pp.HUB_KEY_MAX_FAILS):
                status, body = self._get(port, "/api/services",
                                         hub_headers(hub_id, "11" * 32))
                self.assertNotIn(b'"services"', body)
            # the real key is now locked out too
            status, body = self._get(port, "/api/services",
                                     hub_headers(hub_id, key))
            self.assertEqual(status, 429)  # not 403: the key itself is fine
            self.assertNotIn(b'"services"', body)
            # ...but the member's own PIN login is untouched
            status, cookie = self._login(port)
            self.assertEqual(status, 200)
            self.assertIn("ports_auth=", cookie)

    # -- hubs file hygiene -------------------------------------------------

    def test_hubs_file_is_mode_600_and_holds_no_raw_key(self):
        with self.member() as (port, hub_id, key):
            mode = stat.S_IMODE(os.stat(pp.HUBS_FILE).st_mode)
            self.assertEqual(mode, 0o600)
            with open(pp.HUBS_FILE, encoding="utf-8") as f:
                raw = f.read()
            self.assertNotIn(key, raw)
            self.assertIn(hashlib.sha256(key.encode()).hexdigest(), raw)
            self.assertIn("allow_kill", raw)

    def test_garbled_hubs_file_is_not_overwritten(self):
        with self.member() as (port, hub_id, key):
            with open(pp.HUBS_FILE, "w", encoding="utf-8") as f:
                f.write("{not json at all")
            with open(pp.HUBS_FILE, encoding="utf-8") as f:
                before = f.read()
            with self.assertRaises(Exception):
                pp.add_hub("another-hub")
            with open(pp.HUBS_FILE, encoding="utf-8") as f:
                after = f.read()
            self.assertEqual(before, after)


# ---------- Phase 2: pairing with a code (member side) ---------------------


class PairingRig(FleetRig):
    """Phase 2 rig: one member PC, isolated config, NO hub paired yet."""

    def _patches(self, td):
        return [
            mock.patch.object(pp, "PIN_FILE", os.path.join(td, "pin")),
            mock.patch.object(pp, "CA_KEY_FILE", os.path.join(td, "ca.key")),
            mock.patch.object(pp, "CA_CERT_FILE", os.path.join(td, "ca.crt")),
            mock.patch.object(pp, "TLS_KEY_FILE", os.path.join(td, "tls.key")),
            mock.patch.object(pp, "TLS_CERT_FILE", os.path.join(td, "tls.crt")),
            mock.patch.object(pp, "HUBS_FILE", os.path.join(td, "hubs.json")),
            mock.patch.object(pp, "HUB_LOG_FILE", os.path.join(td, "hub-log.json")),
            mock.patch.object(pp, "FLEET_FILE", os.path.join(td, "fleet.json")),
            # pairing state is global; reset it per test
            mock.patch.object(pp, "PAIRING",
                              {"code": None, "expires": 0.0, "tries": 0}),
            mock.patch.object(pp, "_hubs_ok", True),
        ]

    @contextmanager
    def member(self):
        """Yield the member's port with everything isolated + gather mocked."""
        pp.SESSIONS.clear()
        with tempfile.TemporaryDirectory() as td:
            patches = self._patches(td)
            with mock.patch.object(pp, "gather",
                                   return_value=[{"port": 3000, "pid": 412,
                                                  "rss": 1024, "name": "x"}]), \
                 mock.patch.object(pp, "sys_stats",
                                   return_value={"cpu": 3.0, "mem": 40.0}), \
                 patches[0], patches[1], patches[2], patches[3], patches[4], \
                 patches[5], patches[6], patches[7], patches[8], patches[9]:
                pp.save_pin("1234")
                server = pp.create_https_server(("127.0.0.1", 0))
                thread = threading.Thread(target=server.serve_forever,
                                          args=(0.02,), daemon=True)
                thread.start()
                try:
                    yield server.server_address[1]
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=5)
                    pp.SESSIONS.clear()


class PairingMember(PairingRig):
    # -- pair_start -------------------------------------------------------

    def test_pair_start_makes_grouped_code_with_expiry_and_fingerprint(self):
        with self.member():
            before = time.time()
            started = pp.pair_start()
            code = started["code"]
            groups = code.split("-")
            self.assertEqual(len(groups), 3)
            for group in groups:
                self.assertEqual(len(group), 4)
                self.assertTrue(set(group) <= PAIR_ALPHABET,
                                f"bad code group: {group}")
            self.assertGreaterEqual(started["expires_at"], before + 595)
            self.assertLessEqual(started["expires_at"], time.time() + 605)
            self.assertEqual(started["ca_fingerprint"],
                             independent_ca_fingerprint(pp.CA_CERT_FILE))
            # a second start replaces the open window
            second = pp.pair_start()
            self.assertNotEqual(second["code"], code)

    def test_ca_fingerprint_is_sha256_of_der_bytes(self):
        with self.member():
            with open(pp.CA_CERT_FILE, "rb") as f:
                pem = f.read()
            self.assertEqual(pp.ca_fingerprint(pem),
                             independent_ca_fingerprint(pp.CA_CERT_FILE))

    # -- pair_finish ------------------------------------------------------

    def test_pair_finish_accepts_correct_proof_and_stores_hash_only(self):
        with self.member():
            started = pp.pair_start()
            hub_id = "3f9c0a7e21bd"
            proof = proof_for(started["code"], started["ca_fingerprint"], hub_id)
            result = pp.pair_finish(hub_id, "attic-hub", proof)
            self.assertEqual(result["host"], pp.HOST)
            self.assertEqual(result["version"], pp.VERSION)
            self.assertRegex(result["key"], r"^[0-9a-f]{64}$")
            hubs = pp.read_hubs()["hubs"]
            self.assertEqual(len(hubs), 1)
            self.assertEqual(hubs[0]["hub_id"], hub_id)
            self.assertEqual(hubs[0]["name"], "attic-hub")
            self.assertNotIn(result["key"], json.dumps(hubs))
            self.assertIn(hashlib.sha256(result["key"].encode()).hexdigest(),
                          json.dumps(hubs))
            # the window closed: the same proof cannot be replayed
            with self.assertRaises(pp.PairingError) as cm:
                pp.pair_finish(hub_id, "attic-hub", proof)
            self.assertEqual(str(cm.exception), "not pairing")

    def test_pair_finish_rejects_bad_hub_id_and_name(self):
        with self.member():
            started = pp.pair_start()
            hub_id = "3f9c0a7e21bd"
            good = proof_for(started["code"], started["ca_fingerprint"], hub_id)
            for hid, name, prf in (("zzzzzzzzzzzz", "ok name", good),
                                   (hub_id, "", good),
                                   (hub_id, "x" * 41, good),
                                   (hub_id, "bad\x00name", good),
                                   (hub_id, "ok name", None)):
                with self.assertRaises(pp.PairingError) as cm:
                    pp.pair_finish(hid, name, prf)
                self.assertEqual(str(cm.exception), "invalid request")
            # a well-formed but wrong proof counts as a try, not a bad request
            with self.assertRaises(pp.PairingError) as cm:
                pp.pair_finish(hub_id, "ok name", "de" * 32)
            self.assertEqual(str(cm.exception), "wrong code")
            self.assertEqual(pp.read_hubs()["hubs"], [])

    def test_three_wrong_proofs_close_the_window(self):
        with self.member():
            started = pp.pair_start()
            hub_id = "3f9c0a7e21bd"
            for _ in range(3):
                with self.assertRaises(pp.PairingError) as cm:
                    pp.pair_finish(hub_id, "attic-hub", "0" * 64)
                self.assertEqual(str(cm.exception), "wrong code")
            good = proof_for(started["code"], started["ca_fingerprint"], hub_id)
            with self.assertRaises(pp.PairingError) as cm:
                pp.pair_finish(hub_id, "attic-hub", good)
            self.assertEqual(str(cm.exception), "not pairing")

    def test_expired_window_refuses_the_right_code(self):
        with self.member():
            started = pp.pair_start()
            hub_id = "3f9c0a7e21bd"
            good = proof_for(started["code"], started["ca_fingerprint"], hub_id)
            with mock.patch.object(pp, "time") as fake_time:
                fake_time.time.return_value = started["expires_at"] + 1
                with self.assertRaises(pp.PairingError) as cm:
                    pp.pair_finish(hub_id, "attic-hub", good)
                self.assertEqual(str(cm.exception), "not pairing")

    def test_proof_over_a_different_ca_fingerprint_is_refused(self):
        # the man-in-the-middle case: proof binds the code to OUR CA
        # fingerprint, so a middle machine's CA produces a different proof
        with self.member():
            started = pp.pair_start()
            hub_id = "3f9c0a7e21bd"
            proof = proof_for(started["code"], "aa" * 32, hub_id)
            with self.assertRaises(pp.PairingError) as cm:
                pp.pair_finish(hub_id, "attic-hub", proof)
            self.assertEqual(str(cm.exception), "wrong code")
            # only one wrong try so far: the window is still open for the hub
            good = proof_for(started["code"], started["ca_fingerprint"], hub_id)
            result = pp.pair_finish(hub_id, "attic-hub", good)
            self.assertRegex(result["key"], r"^[0-9a-f]{64}$")

    def test_pair_cancel_closes_the_window(self):
        with self.member():
            pp.pair_start()
            pp.pair_cancel()
            with self.assertRaises(pp.PairingError) as cm:
                pp.pair_finish("3f9c0a7e21bd", "attic-hub", "0" * 64)
            self.assertEqual(str(cm.exception), "not pairing")

    def test_pairing_the_same_hub_again_replaces_its_old_key(self):
        # a hub that forgot this PC pairs again under the same hub_id: the new
        # key must work, the old one must stop, and kill permission resets
        with self.member() as port:
            hub_id = "3f9c0a7e21bd"
            keys = []
            for _ in range(2):
                pp.allow_hub_kill(hub_id, True)   # no such hub the first time
                started = pp.pair_start()
                keys.append(pp.pair_finish(hub_id, "attic-hub", proof_for(
                    started["code"], started["ca_fingerprint"], hub_id))["key"])
            self.assertEqual(len(pp.read_hubs()["hubs"]), 1)
            self.assertIs(pp.list_hubs()[0]["allow_kill"], False)
            _status, body = self._get(port, "/api/services",
                                      hub_headers(hub_id, keys[0]))
            self.assertNotIn(b'"services"', body)
            _status, body = self._get(port, "/api/services",
                                      hub_headers(hub_id, keys[1]))
            self.assertIn(b'"services"', body)

    def test_non_ascii_proof_counts_as_a_wrong_code(self):
        with self.member() as port:
            pp.pair_start()
            for _ in range(3):
                status, body = self._post_json(
                    port, "/api/pair", {"hub_id": "3f9c0a7e21bd",
                                        "hub_name": "x", "proof": "\u00e9" * 64})
                self.assertEqual(status, 403, body)
            self.assertFalse(pp.settings_snapshot()["pairing"]["open"])

    def test_non_ascii_hub_id_header_is_refused_cleanly(self):
        with self.member() as port:
            pp.add_hub("some-hub")
            status, body = self._get(port, "/api/services",
                                     hub_headers("\u00e9" * 12, "0" * 64))
            self.assertNotIn(b'"services"', body)

    def test_hubs_store_recovers_once_the_file_is_fixed(self):
        with self.member():
            with open(pp.HUBS_FILE, "w", encoding="utf-8") as f:
                f.write("{broken")
            with self.assertRaises(RuntimeError):
                pp.add_hub("a")
            os.unlink(pp.HUBS_FILE)
            pp.add_hub("a")
            self.assertEqual(len(pp.read_hubs()["hubs"]), 1)

    def test_simultaneous_add_hub_calls_keep_every_hub(self):
        with self.member():
            threads = [threading.Thread(target=pp.add_hub, args=(f"hub{i}",))
                       for i in range(12)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)
            self.assertEqual(len(pp.read_hubs()["hubs"]), 12)

    # -- routes -----------------------------------------------------------

    def test_pair_start_and_cancel_routes_need_json(self):
        with self.member() as port:
            _status, cookie = self._login(port)
            for path in ("/api/pair/start", "/api/pair/cancel"):
                status, _body = self._post(port, path, {"Cookie": cookie}, b"{}")
                self.assertEqual(status, 415)

    def test_pair_route_is_404_without_a_window(self):
        with self.member() as port:
            status, body = self._post_json(
                port, "/api/pair", {"hub_id": "3f9c0a7e21bd",
                                    "hub_name": "attic-hub",
                                    "proof": "0" * 64})
            self.assertEqual(status, 404)
            self.assertEqual(json.loads(body)["error"], "not pairing")

    def test_pair_start_route_requires_pin(self):
        with self.member() as port:
            status, body = self._post_json(port, "/api/pair/start", {})
            self.assertEqual(status, 403)
            self.assertIn(b"not authorized", body)

    def test_addresses_start_with_the_one_in_use_and_skip_loopback(self):
        routes = {"100.100.100.100": "100.64.0.12", "192.0.2.1": "192.168.1.20"}
        with mock.patch.object(pp, "_source_ip", routes.get):
            for used, expected in (
                    ("192.168.1.20", ["192.168.1.20:6310", "100.64.0.12:6310"]),
                    ("127.0.0.1", ["100.64.0.12:6310", "192.168.1.20:6310"])):
                self.assertEqual(pp.pair_addresses(used, 6310), expected)
        # no Tailscale: both routes give the LAN address; offline: neither does
        with mock.patch.object(pp, "_source_ip", return_value="192.168.1.20"):
            self.assertEqual(pp.pair_addresses("127.0.0.1", 6310), ["192.168.1.20:6310"])
        with mock.patch.object(pp, "_source_ip", return_value=None):
            self.assertEqual(pp.pair_addresses("127.0.0.1", 6310), [])

    def test_pair_start_route_gives_addresses_a_hub_accepts(self):
        with self.member() as port, \
                mock.patch.object(pp, "_source_ip", return_value="192.168.1.20"):
            _status, cookie = self._login(port)
            _status, body = self._post_json(port, "/api/pair/start", {}, {"Cookie": cookie})
            address, = json.loads(body)["addresses"]
            self.assertEqual(pp.parse_member_address(address), ("192.168.1.20", port))

    def test_pair_route_end_to_end_over_https(self):
        with self.member() as port:
            status, cookie = self._login(port)
            self.assertEqual(status, 200)
            status, body = self._post_json(port, "/api/pair/start", {},
                                           {"Cookie": cookie})
            self.assertEqual(status, 200, body)
            started = json.loads(body)
            hub_id = "ab12cd34ef56"
            proof = proof_for(started["code"], started["ca_fingerprint"], hub_id)
            # the pairing POST itself is public: no cookie
            status, body = self._post_json(
                port, "/api/pair",
                {"hub_id": hub_id, "hub_name": "attic-hub", "proof": proof})
            self.assertEqual(status, 200, body)
            result = json.loads(body)
            self.assertEqual(result["host"], pp.HOST)
            self.assertRegex(result["key"], r"^[0-9a-f]{64}$")
            # replaying the used proof fails
            status, body = self._post_json(
                port, "/api/pair",
                {"hub_id": hub_id, "hub_name": "attic-hub", "proof": proof})
            self.assertEqual(status, 404)
            # and the returned key works read-only on /api/services
            status, body = self._get(port, "/api/services",
                                     hub_headers(hub_id, result["key"]))
            self.assertEqual(status, 200)
            self.assertNotIn(b"ui_preferences", body)

    def test_pair_cancel_route_closes_the_window(self):
        with self.member() as port:
            _status, cookie = self._login(port)
            status, body = self._post_json(port, "/api/pair/start", {},
                                           {"Cookie": cookie})
            self.assertEqual(status, 200)
            status, body = self._post_json(port, "/api/pair/cancel", {},
                                           {"Cookie": cookie})
            self.assertEqual(status, 200)
            status, body = self._post_json(
                port, "/api/pair", {"hub_id": "ab12cd34ef56",
                                    "hub_name": "x", "proof": "0" * 64})
            self.assertEqual(status, 404)

    def test_settings_snapshot_reports_pairing_and_hub_count(self):
        with self.member():
            snap = pp.settings_snapshot()
            self.assertEqual(snap["pairing"],
                             {"open": False, "expires_at": None})
            self.assertEqual(snap["hubs"], 0)
            started = pp.pair_start()
            snap = pp.settings_snapshot()
            self.assertTrue(snap["pairing"]["open"])
            self.assertEqual(snap["pairing"]["expires_at"],
                             started["expires_at"])
            hub_id = "ab12cd34ef56"
            pp.pair_finish(hub_id, "attic-hub",
                           proof_for(started["code"],
                                     started["ca_fingerprint"], hub_id))
            snap = pp.settings_snapshot()
            self.assertFalse(snap["pairing"]["open"])
            self.assertEqual(snap["hubs"], 1)


# ---------- Phase 2: pairing (hub side) -------------------------------------


class PairingHub(PairingRig):
    """Phase 2 hub-side rig: the member server from PairingRig plus a
    second module copy (pp_hub) acting as the hub with its own fleet file."""

    @contextmanager
    def hub_and_member(self):
        pp.SESSIONS.clear()
        with tempfile.TemporaryDirectory() as td:
            patches_m = self._patches(td)
            patches_h = [
                mock.patch.object(pp_hub, "FLEET_FILE",
                                  os.path.join(td, "fleet.json")),
                mock.patch.object(pp_hub, "_fleet_ok", True),
            ]
            with mock.patch.object(pp, "gather",
                                   return_value=[{"port": 3000, "pid": 412,
                                                  "rss": 1024, "name": "x"}]), \
                 mock.patch.object(pp, "sys_stats",
                                   return_value={"cpu": 3.0, "mem": 40.0}), \
                 patches_m[0], patches_m[1], patches_m[2], patches_m[3], \
                 patches_m[4], patches_m[5], patches_m[6], patches_m[7], \
                 patches_m[8], patches_m[9], patches_h[0], patches_h[1]:
                pp.save_pin("1234")
                server = pp.create_https_server(("127.0.0.1", 0))
                thread = threading.Thread(target=server.serve_forever,
                                          args=(0.02,), daemon=True)
                thread.start()
                try:
                    yield server.server_address[1]
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=5)
                    pp.SESSIONS.clear()

    # -- fleet file -------------------------------------------------------

    def test_parse_member_address_forms(self):
        f = pp_hub.parse_member_address
        self.assertEqual(f("office-pc:6310"), ("office-pc", 6310))
        self.assertEqual(f("office-pc"), ("office-pc", 6310))
        self.assertEqual(f("10.0.0.5"), ("10.0.0.5", 6310))
        self.assertEqual(f("[::1]:7000"), ("::1", 7000))
        self.assertEqual(f(" Office-PC.local:6310 "), ("Office-PC.local", 6310))
        for bad in ("https://x:6310", "x/path", "x y", "[::1]", "::1",
                    "x\ty", "x\r\ny", "a@b", "a?b", "[nope]:1", "x:0", "x:99999", "x:abc", "", "x:", ":6310"):
            with self.assertRaises(ValueError, msg=f"accepted {bad!r}"):
                f(bad)

    def test_fleet_file_roundtrip_and_garbled_protection(self):
        with self.hub_and_member():
            data = {"version": 1, "hub_id": "a" * 12, "members": []}
            pp_hub.save_fleet(data)
            self.assertEqual(pp_hub.read_fleet(), data)
            mode = stat.S_IMODE(os.stat(pp_hub.FLEET_FILE).st_mode)
            self.assertEqual(mode, 0o600)
            with open(pp_hub.FLEET_FILE, "w", encoding="utf-8") as f:
                f.write("{not json")
            with open(pp_hub.FLEET_FILE, encoding="utf-8") as f:
                before = f.read()
            self.assertEqual(pp_hub.read_fleet()["members"], [])
            with self.assertRaises(Exception):
                pp_hub.save_fleet({"version": 1, "hub_id": "b" * 12,
                                   "members": []})
            with open(pp_hub.FLEET_FILE, encoding="utf-8") as f:
                self.assertEqual(f.read(), before)

    def test_hub_id_is_created_once_and_kept(self):
        with self.hub_and_member():
            first = pp_hub.own_hub_id()
            self.assertRegex(first, r"^[0-9a-f]{12}$")
            self.assertEqual(pp_hub.own_hub_id(), first)
            with open(pp_hub.FLEET_FILE, encoding="utf-8") as f:
                self.assertEqual(json.load(f)["hub_id"], first)

    # -- fleet_add --------------------------------------------------------

    def test_end_to_end_pairing_between_the_two_copies(self):
        with self.hub_and_member() as port:
            started = pp.pair_start()
            member = pp_hub.fleet_add(f"127.0.0.1:{port}", started["code"])
            self.assertRegex(member["id"], r"^[0-9a-f]{12}$")
            self.assertEqual(member["name"], pp.HOST)
            self.assertEqual(member["address"], f"127.0.0.1:{port}")
            # the fleet file holds the member's CA pin and the raw key
            fleet = pp_hub.read_fleet()
            self.assertEqual(fleet["members"], [member])
            self.assertEqual(member["ca_pem"],
                             open(pp.CA_CERT_FILE, encoding="utf-8").read())
            self.assertRegex(member["key"], r"^[0-9a-f]{64}$")
            mode = stat.S_IMODE(os.stat(pp_hub.FLEET_FILE).st_mode)
            self.assertEqual(mode, 0o600)
            # the member stored only the hash, under the hub's own id
            hubs = pp.read_hubs()["hubs"]
            self.assertEqual(len(hubs), 1)
            self.assertEqual(hubs[0]["hub_id"], pp_hub.own_hub_id())
            self.assertNotIn(member["key"], json.dumps(hubs))
            self.assertIn(hashlib.sha256(member["key"].encode()).hexdigest(),
                          json.dumps(hubs))
            # and the key authenticates read-only calls to the member
            status, body = self._get(port, "/api/services",
                                     hub_headers(hubs[0]["hub_id"],
                                                 member["key"]))
            self.assertEqual(status, 200)
            self.assertNotIn(b"ui_preferences", body)

    def test_pairing_the_same_member_twice_is_refused(self):
        with self.hub_and_member() as port:
            started = pp.pair_start()
            pp_hub.fleet_add(f"127.0.0.1:{port}", started["code"])
            again = pp.pair_start()
            with self.assertRaises(ValueError) as cm:
                pp_hub.fleet_add(f"127.0.0.1:{port}", again["code"])
            self.assertEqual(str(cm.exception), "already added")
            self.assertEqual(len(pp_hub.read_fleet()["members"]), 1)

    def test_key_is_only_sent_to_the_pinned_member(self):
        # A middle machine relays the first contact untouched, then answers
        # the pairing POST itself with its own certificate. The hub must not
        # send it a proof the real member would accept.
        with self.hub_and_member() as port, \
                tempfile.TemporaryDirectory() as evil:
            started = pp.pair_start()
            with mock.patch.object(pp_hub, "CA_KEY_FILE", os.path.join(evil, "ca.key")), \
                 mock.patch.object(pp_hub, "CA_CERT_FILE", os.path.join(evil, "ca.crt")), \
                 mock.patch.object(pp_hub, "TLS_KEY_FILE", os.path.join(evil, "tls.key")), \
                 mock.patch.object(pp_hub, "TLS_CERT_FILE", os.path.join(evil, "tls.crt")):
                middle = pp_hub.create_https_server(("127.0.0.1", 0))
            thread = threading.Thread(target=middle.serve_forever, daemon=True)
            thread.start()
            real_connect = http.client.HTTPSConnection.connect
            made = []

            def connect(conn):
                made.append(1)
                if len(made) > 1:
                    conn.port = middle.server_address[1]
                return real_connect(conn)
            try:
                with mock.patch.object(http.client.HTTPSConnection, "connect",
                                       connect), \
                     mock.patch.object(pp_hub.Handler, "do_POST") as post, \
                     self.assertRaises(ValueError) as cm:
                    pp_hub.fleet_add(f"127.0.0.1:{port}", started["code"])
            finally:
                middle.shutdown()
                middle.server_close()
                thread.join(timeout=5)
            self.assertEqual(len(made), 2)
            self.assertEqual(str(cm.exception), "unreachable")
            post.assert_not_called()
            self.assertEqual(pp_hub.read_fleet()["members"], [])

    def test_fleet_add_accepts_a_sloppily_typed_code(self):
        with self.hub_and_member() as port:
            code = pp.pair_start()["code"].lower().replace("-", " ")
            pp_hub.fleet_add(f"127.0.0.1:{port}", f" {code} ")
            self.assertEqual(len(pp_hub.read_fleet()["members"]), 1)

    def test_fleet_add_non_ascii_code_is_a_wrong_code(self):
        with self.hub_and_member() as port:
            pp.pair_start()
            with self.assertRaises(ValueError) as cm:
                pp_hub.fleet_add(f"127.0.0.1:{port}", "\u00e9\u00e9")
            self.assertEqual(str(cm.exception), "wrong code")

    def test_stored_address_parses_back(self):
        for address in (("::1", 7000), ("office-pc", 6310)):
            text = pp_hub.format_member_address(*address)
            self.assertEqual(pp_hub.parse_member_address(text), address)

    def test_fleet_add_wrong_code_is_refused(self):
        with self.hub_and_member() as port:
            pp.pair_start()
            with self.assertRaises(ValueError) as cm:
                pp_hub.fleet_add(f"127.0.0.1:{port}", "AAAA-BBBB-CCCC")
            self.assertEqual(str(cm.exception), "wrong code")
            self.assertEqual(pp.read_hubs()["hubs"], [])

    def test_fleet_add_when_member_is_not_pairing(self):
        with self.hub_and_member() as port:
            with self.assertRaises(ValueError) as cm:
                pp_hub.fleet_add(f"127.0.0.1:{port}", "AAAA-BBBB-CCCC")
            self.assertEqual(str(cm.exception), "not pairing")

    def test_fleet_add_unreachable_address(self):
        with self.hub_and_member():
            with self.assertRaises(ValueError) as cm:
                pp_hub.fleet_add("127.0.0.1:1", "AAAA-BBBB-CCCC")
            self.assertEqual(str(cm.exception), "unreachable")

    def test_pair_cli_prints_the_result(self):
        with self.hub_and_member():
            fake = {"id": "a" * 12, "name": "office-pc",
                    "address": "office-pc:6310", "ca_pem": "PEM",
                    "key": "5" * 64, "added": "now"}
            with mock.patch.object(pp_hub, "fleet_add",
                                   return_value=fake) as fleet_add:
                buf = io.StringIO()
                with redirect_stdout(buf):
                    pp_hub.main(["pineports", "--pair", "office-pc:6310",
                                 "CODE1234"])
            fleet_add.assert_called_once_with("office-pc:6310", "CODE1234")
            self.assertEqual(json.loads(buf.getvalue()),
                             {"id": "a" * 12, "name": "office-pc",
                              "address": "office-pc:6310"})
            # the key is a secret: never leave it in terminal scrollback
            self.assertNotIn(fake["key"], buf.getvalue())

    def test_pair_cli_failure_exits_nonzero(self):
        for error in (ValueError("wrong code"), RuntimeError("file broken")):
            with mock.patch.object(pp_hub, "fleet_add", side_effect=error), \
                 self.assertRaises(SystemExit) as cm:
                pp_hub.main(["pineports", "--pair", "x", "y"])
            self.assertIn(str(error), str(cm.exception.code))


# ---------- Phase 3: the hub reads its members ------------------------------


SERVICES = [{"port": 3000, "pid": 412, "rss": 1024, "name": "x", "new": [3000]},
            {"port": 22, "pid": 1, "rss": None, "name": "sshd", "new": []}]


class FleetHub(PairingRig):
    """A paired hub (pp_hub) and member (pp), each a real HTTPS server."""

    def _serve(self, module, port=0):
        server = module.create_https_server(("127.0.0.1", port))
        thread = threading.Thread(target=server.serve_forever, args=(0.02,),
                                  daemon=True)
        thread.start()

        def stop():
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        return server.server_address[1], stop

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        os.mkdir(os.path.join(td.name, "hub"))
        patches = self._patches(td.name) + [
            mock.patch.object(pp, "_hub_call_times", {}),
            mock.patch.object(pp, "_hub_seen", {}),
            mock.patch.object(pp, "_hub_key_fails", 0),
            mock.patch.object(pp, "_hub_locked_until", 0.0),
            mock.patch.object(pp, "_hub_last_flush", 0.0),
            mock.patch.object(pp, "HOST", "member-pc"),
            # never the real preferences or first-seen times of this PC
            mock.patch.object(pp, "UI_PREFERENCES_FILE", os.path.join(td.name, "ui.json")),
            mock.patch.object(pp, "SEEN_FILE", os.path.join(td.name, "seen.json")),
            mock.patch.object(pp_hub, "SEEN_FILE", os.path.join(td.name, "hub-seen.json")),
            mock.patch.object(pp_hub, "_member_cache", {}),
            mock.patch.object(pp_hub, "_member_seen", {}),
            mock.patch.object(pp_hub, "_local_card", {"until": 0.0, "card": None}),
            mock.patch.object(pp_hub, "SESSIONS", {}),
        ]
        for name in ("PIN_FILE", "CA_KEY_FILE", "CA_CERT_FILE", "TLS_KEY_FILE",
                     "TLS_CERT_FILE", "HUBS_FILE", "HUB_LOG_FILE", "FLEET_FILE",
                     "UI_PREFERENCES_FILE"):
            patches.append(mock.patch.object(
                pp_hub, name, os.path.join(td.name, "hub", name)))
        for module in (pp, pp_hub):
            patches += [
                # never the real one, whatever a test sends
                mock.patch.object(module, "kill_port", return_value="stopped x"),
                mock.patch.object(module, "gather", return_value=SERVICES),
                mock.patch.object(module, "sys_stats", return_value={"cpu": 3.5}),
                mock.patch.object(module, "_stats_sample",
                                  {"until": 0.0, "stats": None}),
                mock.patch.object(module, "ADDONS", {"gpu": {
                    "cmd": ["fake"], "cached": ["--cached"], "live": ["--live"],
                    "timeout": (1, 1)}})]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        pp.save_pin("1234")
        pp_hub.save_pin("1234")
        self.member_port, self.stop_member = self._serve(pp)
        self.addCleanup(lambda: self.stop_member())
        self.hub_port, stop_hub = self._serve(pp_hub)
        self.addCleanup(stop_hub)
        code = pp.pair_start()["code"]
        self.address = f"127.0.0.1:{self.member_port}"
        self.id = pp_hub.fleet_add(self.address, code)["id"]
        self.cookie = {"Cookie": self.hub("POST", "/api/login", raw=b"1234")[2]}

    def hub(self, method, path, obj=None, raw=None, headers=None):
        """Call the hub like a logged-in browser -> (status, data, cookie)."""
        conn = http.client.HTTPSConnection(
            "localhost", self.hub_port, timeout=10,
            context=ssl.create_default_context(cafile=pp_hub.CA_CERT_FILE))
        if headers is None:
            headers = dict(getattr(self, "cookie", {}))
            headers["Content-Type"] = "application/json"
        conn.request(method, path, headers=headers,
                     body=raw if raw is not None else
                     json.dumps(obj).encode() if obj is not None else None)
        reply = conn.getresponse()
        body = reply.read()
        conn.close()
        try:
            data = json.loads(body)
        except ValueError:
            data = body
        return reply.status, data, reply.getheader("Set-Cookie")

    def card(self):
        status, data, _ = self.hub("GET", "/api/fleet")
        self.assertEqual(status, 200)
        self.assertEqual([c["local"] for c in data["pcs"]], [True, False])
        return data["pcs"][1]

    def expire(self):
        """Let every cached member read run out."""
        for entry in pp_hub._member_cache.values():
            entry["until"] = 0.0

    @contextmanager
    def member_says(self, body, status=200):
        def reply(handler, hub=None):
            handler._send(status, body, "application/json")
        with mock.patch.object(pp.Handler, "_serve_services", reply):
            yield

    # -- the strip --------------------------------------------------------

    def test_card_says_where_port_links_go(self):
        self.assertEqual(self.card()["host"], "127.0.0.1")
        for address, host in (("[fd7a::1]:6310", "[fd7a::1]"), ("a b", None)):
            card = pp_hub._member_card(
                {"id": self.id, "name": "x", "address": address},
                lambda: {"hub": {}, "stats": {}, "services": []})
            self.assertEqual(card["host"], host)

    def test_fleet_shows_both_pcs_online(self):
        _status, data, _ = self.hub("GET", "/api/fleet")
        own, member = data["pcs"]
        self.assertEqual((own["id"], own["name"]), ("local", pp_hub.HOST))
        self.assertEqual((member["id"], member["name"]), (self.id, "member-pc"))
        for card in (own, member):
            self.assertEqual(card["status"], "online")
            self.assertEqual(card["stats"], {"cpu": 3.5})
            self.assertEqual(card["new_ports"], 1)
            self.assertEqual(card["addons"], ["gpu"])
            self.assertEqual(card["version"], pp.VERSION)
            self.assertTrue(card["last_seen"])
        self.assertFalse(member["allow_kill"])
        key = pp_hub.read_fleet()["members"][0]["key"]
        self.assertNotIn(key, json.dumps(data))

    def test_fleet_is_empty_and_idle_without_members(self):
        self.hub("POST", "/api/fleet/remove", {"id": self.id})
        with mock.patch.object(pp_hub, "gather") as gather:
            self.assertEqual(self.hub("GET", "/api/fleet")[1], {"pcs": []})
        gather.assert_not_called()

    def test_stopped_member_goes_offline_quickly(self):
        seen = self.card()["last_seen"]
        self.stop_member()
        self.stop_member = lambda: None
        self.expire()
        start = time.monotonic()
        card = self.card()
        self.assertLess(time.monotonic() - start, 4)
        self.assertEqual(card["status"], "offline")
        self.assertEqual(card["last_seen"], seen)
        self.assertIsNone(card["stats"])

    def test_silent_member_does_not_stall_the_page(self):
        def hang(handler, hub=None):
            time.sleep(6)
        with mock.patch.object(pp.Handler, "_serve_services", hang):
            start = time.monotonic()
            self.assertEqual(self.card()["status"], "offline")
            self.assertLess(time.monotonic() - start, 4)

    def test_new_ca_shows_cert_changed_and_never_gets_the_key(self):
        self.stop_member()
        for path in (pp.CA_KEY_FILE, pp.CA_CERT_FILE, pp.TLS_KEY_FILE,
                     pp.TLS_CERT_FILE):
            os.unlink(path)
        _port, self.stop_member = self._serve(pp, self.member_port)
        with mock.patch.object(pp.Handler, "do_GET") as get, \
                mock.patch.object(pp.Handler, "do_POST") as post:
            self.assertEqual(self.card()["status"], "cert_changed")
            self.hub("POST", "/api/fleet/remove", {"id": self.id})
        get.assert_not_called()
        post.assert_not_called()

    def test_removed_hub_shows_key_refused_and_backs_off(self):
        hub_id = pp.list_hubs()[0]["hub_id"]
        self.assertTrue(pp.remove_hub(hub_id))
        self.assertEqual(self.card()["status"], "key_refused")
        # Polling on would lock the member's other hubs out.
        later = time.monotonic() + pp_hub.MEMBER_CACHE + 1
        with mock.patch.object(pp_hub.time, "monotonic", return_value=later), \
                mock.patch.object(pp_hub, "member_request") as request:
            with self.assertRaises(pp_hub.MemberError):
                pp_hub.member_services(pp_hub.find_member(self.id))
        request.assert_not_called()

    def test_bad_replies_become_an_error_card(self):
        good = {"services": [], "stats": {}, "hub": {}}
        for body in (json.dumps({**good, "x": "y" * 3_000_000}),
                     "<html>", "[]", "{}", "[" * 100_000,
                     json.dumps({**good, "services": [1]}),
                     json.dumps({**good, "stats": {"cpu": float("nan")}}),
                     json.dumps(good).replace("{}", '{"cpu": 1e999}', 1)):
            self.expire()
            with self.member_says(body):
                card = self.card()
            self.assertEqual(card["status"], "error", body[:60])
            self.assertIsNone(card["stats"])

    def test_locked_out_member_is_not_reported_as_key_refused(self):
        with mock.patch.object(pp, "_hub_locked_until", time.time() + 60):
            self.assertEqual(self.card()["status"], "error")

    # -- the shared cache -------------------------------------------------

    def test_browsers_share_one_member_read(self):
        real = pp_hub.member_request
        with mock.patch.object(pp_hub, "member_request", side_effect=real) as request:
            threads = [threading.Thread(target=self.card) for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)
            self.hub("GET", f"/api/fleet/{self.id}/services")
            self.assertEqual(request.call_count, 1)
            self.expire()
            self.card()
            self.assertEqual(request.call_count, 2)

    def test_simultaneous_readers_share_one_stats_sample(self):
        with mock.patch.object(pp_hub, "sys_stats", return_value={"cpu": 1}) as stats:
            self.hub("GET", "/api/services")
            self.hub("GET", "/api/fleet")
        self.assertEqual(stats.call_count, 1)

    # -- one member -------------------------------------------------------

    def test_member_services_pass_through_without_preferences(self):
        with self.member_says(json.dumps({
                "services": SERVICES, "total": 1024, "stats": {"cpu": 1},
                "ui_preferences": {"theme": "x"}, "hub": {"allow_kill": "yes"}})):
            status, data, _ = self.hub("GET", f"/api/fleet/{self.id}/services")
        self.assertEqual(status, 200)
        self.assertEqual(data["services"], SERVICES)
        self.assertNotIn("ui_preferences", data)
        self.assertIs(data["hub"]["allow_kill"], False)  # only true counts

    def test_member_addon_runs_its_cached_command(self):
        done = mock.Mock(returncode=0, stdout='{"gpus": []}', stderr="")
        with mock.patch.object(pp.subprocess, "run", return_value=done) as run:
            status, data, _ = self.hub("GET", f"/api/fleet/{self.id}/addon/gpu")
        self.assertEqual((status, data), (200, {"gpus": [], "_live": False}))
        self.assertEqual(run.call_args.args[0], ["fake", "--cached"])

    def test_unknown_ids_and_path_tricks_are_404(self):
        for path in ("0" * 12 + "/services", f"{self.id}/addon/../settings",
                     f"{self.id}/addon/%2e%2e%2fsettings", f"{self.id}/settings",
                     f"{self.id}/addon/needle", f"{self.id}/addon/gpu?live=1",
                     f"{self.id}", "../settings/services"):
            status, _data, _ = self.hub("GET", "/api/fleet/" + path)
            self.assertEqual(status, 404, path)

    def test_member_route_says_why_a_pc_cannot_be_read(self):
        self.stop_member()
        self.stop_member = lambda: None
        status, data, _ = self.hub("GET", f"/api/fleet/{self.id}/services")
        self.assertEqual((status, data["kind"]), (502, "offline"))

    # -- add, rename, remove ----------------------------------------------

    def test_remove_clears_both_sides_and_adding_again_works(self):
        self.card()
        status, data, _ = self.hub("POST", "/api/fleet/remove", {"id": self.id})
        self.assertEqual((status, data), (200, {"ok": True, "member_told": True}))
        self.assertEqual(pp.read_hubs()["hubs"], [])
        self.assertEqual(pp_hub.read_fleet()["members"], [])
        code = pp.pair_start()["code"]
        status, data, _ = self.hub("POST", "/api/fleet/add",
                                   {"address": self.address, "code": code})
        self.assertEqual(status, 200, data)
        self.assertEqual(set(data), {"id", "name", "address"})
        self.assertEqual(self.card()["status"], "online")

    def test_remove_works_while_the_member_is_off(self):
        self.stop_member()
        self.stop_member = lambda: None
        status, data, _ = self.hub("POST", "/api/fleet/remove", {"id": self.id})
        self.assertEqual((status, data["member_told"]), (200, False))
        self.assertEqual(pp_hub.read_fleet()["members"], [])
        status, _data, _ = self.hub("POST", "/api/fleet/remove", {"id": self.id})
        self.assertEqual(status, 404)

    def test_add_reports_pairing_errors(self):
        status, data, _ = self.hub("POST", "/api/fleet/add",
                                   {"address": self.address, "code": "AAAA"})
        self.assertEqual((status, data), (400, {"error": "already added"}))
        for bad in ({}, {"address": 5, "code": "A"}, {"address": "x/y", "code": "A"}):
            self.assertEqual(self.hub("POST", "/api/fleet/add", bad)[0], 400)

    def test_rename_is_local_and_checked(self):
        self.card()
        status, _data, _ = self.hub("POST", "/api/fleet/rename",
                                    {"id": self.id, "name": " Office <b> "})
        self.assertEqual(status, 200)
        self.assertEqual(self.card()["name"], "Office <b>")
        for name in ("", "  ", "x" * 41, "a\nb", None):
            self.assertEqual(self.hub("POST", "/api/fleet/rename",
                                      {"id": self.id, "name": name})[0], 400)
        self.assertEqual(self.hub("POST", "/api/fleet/rename",
                                  {"id": "0" * 12, "name": "x"})[0], 404)

    # -- member side ------------------------------------------------------

    def test_member_lists_and_removes_hubs(self):
        self.card()
        _status, cookie = self._login(self.member_port)
        status, body = self._get(self.member_port, "/api/hubs", {"Cookie": cookie})
        self.assertEqual(status, 200)
        hub, = json.loads(body)["hubs"]
        self.assertEqual(set(hub), {"hub_id", "name", "added", "last_seen",
                                    "allow_kill"})
        self.assertTrue(hub["last_seen"])
        for expected in (200, 404):
            status, _body = self._post_json(
                self.member_port, "/api/hubs/remove",
                {"hub_id": hub["hub_id"]}, {"Cookie": cookie})
            self.assertEqual(status, expected)

    def test_hubs_route_says_whether_a_code_is_open_but_never_the_code(self):
        _status, cookie = self._login(self.member_port)
        for expected in (False, True):
            _status, body = self._get(self.member_port, "/api/hubs", {"Cookie": cookie})
            self.assertIs(json.loads(body)["pairing"]["open"], expected)
            started = pp.pair_start()
            self.assertEqual(started["expires_in"], pp.PAIR_WINDOW)
        self.assertNotIn(started["code"].encode(), body)

    def test_last_seen_is_live_between_file_writes(self):
        self.card()
        with mock.patch.object(pp, "_utcnow", return_value="later"):
            self.expire()
            self.card()
        self.assertEqual(pp.list_hubs()[0]["last_seen"], "later")
        self.assertNotEqual(pp.read_hubs()["hubs"][0]["last_seen"], "later")

    @mock.patch.object(pp, "HUB_RATE_LIMIT", 100)
    def test_new_routes_need_the_pin(self):
        plain = {"Content-Type": "application/json"}
        key = hub_headers(pp.list_hubs()[0]["hub_id"],
                          pp_hub.read_fleet()["members"][0]["key"])
        for path in ("/api/fleet", f"/api/fleet/{self.id}/services", "/api/hubs"):
            _status, data, _ = self.hub("GET", path, headers={})
            self.assertIsInstance(data, bytes, path)  # the login page
            self.assertEqual(self._get(self.member_port, path, key)[0], 403)
        for path in ("/api/fleet/add", "/api/fleet/remove", "/api/fleet/rename",
                     f"/api/fleet/{self.id}/kill", "/api/hubs/kill",
                     "/api/hubs/remove", "/api/hubs/forget"):
            self.assertEqual(self.hub("POST", path, {}, headers=plain)[0], 403)
            if path != "/api/hubs/forget":
                self.assertEqual(self._post_json(
                    self.member_port, path, {}, key)[0], 403)
        for path in ("/api/fleet/add", "/api/fleet/remove", "/api/hubs/remove",
                     "/api/hubs/kill", f"/api/fleet/{self.id}/kill"):
            self.assertEqual(self.hub("POST", path, {}, headers=self.cookie)[0], 415)


# ---------- Phase 5: remote kill --------------------------------------------


@mock.patch.object(pp, "HUB_RATE_LIMIT", 1000)
class FleetKill(FleetRig):
    """Kills through the hub. kill_port is a mock on both PCs (see setUp)."""

    _patches = PairingRig._patches
    _serve, setUp = FleetHub._serve, FleetHub.setUp
    hub, card, expire = FleetHub.hub, FleetHub.card, FleetHub.expire

    def allow(self, allow=True):
        """Flip the switch like the member's own settings page."""
        _status, cookie = self._login(self.member_port)
        status, body = self._post_json(
            self.member_port, "/api/hubs/kill",
            {"hub_id": pp.list_hubs()[0]["hub_id"], "allow": allow},
            {"Cookie": cookie})
        self.assertEqual((status, json.loads(body)), (200, {"allow_kill": allow}))

    def kill(self, port="3000", pid="412"):
        status, data, _ = self.hub("POST", f"/api/fleet/{self.id}/kill",
                                   {"port": port, "pid": pid})
        return status, data

    def log(self):
        with open(pp.HUB_LOG_FILE, encoding="utf-8") as f:
            return json.load(f)["kills"]

    # -- the switch -------------------------------------------------------

    def test_kill_is_off_until_allowed_and_off_again_at_once(self):
        off = (403, {"error": "remote kill is off on member-pc", "kind": "kill_off"})
        self.assertEqual(self.kill(), off)
        pp.kill_port.assert_not_called()
        self.assertEqual(self.card()["status"], "online")   # not a refused key
        self.allow()
        self.assertEqual(self.kill(), (200, {"result": "stopped x"}))
        pp.kill_port.assert_called_once_with("3000", 412)
        self.allow(False)
        self.assertEqual(self.kill(), off)
        pp.kill_port.assert_called_once()
        pp_hub.kill_port.assert_not_called()
        self.assertEqual(len(self.log()), 1)

    def test_switch_shows_in_the_card_and_the_hub_list(self):
        for allow in (True, False):
            self.allow(allow)
            self.expire()
            self.assertIs(self.card()["allow_kill"], allow)
            self.assertIs(pp.list_hubs()[0]["allow_kill"], allow)

    def test_switch_needs_a_real_boolean_and_a_known_hub(self):
        _status, cookie = self._login(self.member_port)
        hub_id = pp.list_hubs()[0]["hub_id"]
        for body, expected in (({"hub_id": hub_id, "allow": "true"}, 400),
                               ({"hub_id": hub_id, "allow": 1}, 400),
                               ({"hub_id": hub_id}, 400),
                               ({"hub_id": "0" * 12, "allow": True}, 404)):
            status, _body = self._post_json(self.member_port, "/api/hubs/kill",
                                            body, {"Cookie": cookie})
            self.assertEqual(status, expected, body)
        self.assertIs(pp.list_hubs()[0]["allow_kill"], False)

    def test_only_true_in_the_file_allows_a_kill(self):
        data = pp.read_hubs()
        data["hubs"][0]["allow_kill"] = "false"
        pp.save_hubs(data)
        self.assertEqual(self.kill()[0], 403)
        self.assertIs(self.card()["allow_kill"], False)
        pp.kill_port.assert_not_called()

    def test_switch_applies_to_a_request_still_being_sent(self):
        self.allow()
        real = pp.Handler._read_json

        def slow(handler, *args):
            req = real(handler, *args)
            pp.allow_hub_kill(pp.list_hubs()[0]["hub_id"], False)
            return req
        with mock.patch.object(pp.Handler, "_read_json", slow):
            self.assertEqual(self.kill()[1]["kind"], "kill_off")
        pp.kill_port.assert_not_called()

    def test_one_hub_being_allowed_does_not_allow_another(self):
        self.allow()
        other = hub_headers(*pp.add_hub("other"))
        status, _body = self._post_json(self.member_port, "/api/kill",
                                        {"port": "3000", "pid": "412"}, other)
        self.assertEqual(status, 403)
        pp.kill_port.assert_not_called()

    # -- what is sent -----------------------------------------------------

    def test_changed_pid_is_refused_like_a_local_kill(self):
        self.allow()
        changed = "listener on :3000 changed; refresh and try again"
        pp.kill_port.side_effect = lambda port, pid: (
            "stopped x" if pid == 412 else changed)
        self.assertEqual(self.kill(pid="999"), (200, {"result": changed}))
        self.assertEqual(self.log()[0]["result"], changed)

    def test_only_digits_and_known_pcs(self):
        self.allow()
        key = hub_headers(pp.list_hubs()[0]["hub_id"],
                          pp_hub.read_fleet()["members"][0]["key"])
        _status, cookie = self._login(self.member_port)
        for port, pid in (("3000; x", "412"), ("3000", "-1"), ("\u00b2", "412"),
                          ("\u0663", "412"), ("3000", ""), (None, None),
                          ("3000\n", "412"), ([3000], "412")):
            body = {"port": port, "pid": pid}
            self.assertEqual(self.kill(port, pid)[0], 400, body)
            for headers in (key, {"Cookie": cookie}):
                self.assertEqual(self._post_json(
                    self.member_port, "/api/kill", body, headers)[0], 400, body)
        for path in ("0" * 12 + "/kill", f"{self.id}/kill/x", f"{self.id}/services",
                     f"../{self.id}/kill"):
            self.assertEqual(self.hub("POST", "/api/fleet/" + path,
                                      {"port": "3000", "pid": "412"})[0], 404, path)
        pp.kill_port.assert_not_called()
        self.assertFalse(os.path.exists(pp.HUB_LOG_FILE))

    def test_local_kill_stays_plain_text_and_is_not_logged(self):
        _status, cookie = self._login(self.member_port)
        self.assertEqual(self._post_json(
            self.member_port, "/api/kill", {"port": "3000", "pid": "412"},
            {"Cookie": cookie}), (200, b"stopped x"))
        self.assertFalse(os.path.exists(pp.HUB_LOG_FILE))

    # -- the log ----------------------------------------------------------

    def test_log_keeps_the_last_200_kills(self):
        self.allow()
        hub = pp.list_hubs()[0]
        for port in range(1, 201):
            pp.log_hub_kill(hub, port, 5, "old")
        self.kill()
        kills = self.log()
        self.assertEqual(len(kills), 200)
        self.assertEqual(kills[0]["port"], 2)
        self.assertEqual({k: kills[-1][k] for k in ("hub", "hub_id", "port", "pid", "result")},
                         {"hub": hub["name"], "hub_id": hub["hub_id"], "port": 3000,
                          "pid": 412, "result": "stopped x"})
        self.assertTrue(kills[-1]["time"])
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.stat(pp.HUB_LOG_FILE).st_mode), 0o600)

    def test_a_broken_or_unwritable_log_does_not_hide_the_result(self):
        self.allow()
        with open(pp.HUB_LOG_FILE, "w", encoding="utf-8") as f:
            f.write("{broken")
        self.assertEqual(self.kill()[0], 200)
        self.assertEqual(len(self.log()), 1)
        with mock.patch.object(pp, "_atomic_write", side_effect=OSError("disk full")):
            self.assertEqual(self.kill(), (200, {"result": "stopped x"}))

    def test_a_crash_while_killing_is_logged_and_answered(self):
        self.allow()
        pp.kill_port.side_effect = OSError("no ss here")
        status, data = self.kill()
        self.assertEqual((status, data["error"]),
                         (502, "member-pc: kill failed: no ss here"))
        self.assertEqual(self.log()[0]["result"], "kill failed: no ss here")

    # -- what the page is told --------------------------------------------

    def test_killed_row_is_not_served_from_the_cache(self):
        self.allow()
        path = f"/api/fleet/{self.id}/services"
        self.assertEqual(len(self.hub("GET", path)[1]["services"]), 2)
        with mock.patch.object(pp, "gather", return_value=SERVICES[1:]):
            self.assertEqual(len(self.hub("GET", path)[1]["services"]), 2)  # cached
            self.kill()
            self.assertEqual(len(self.hub("GET", path)[1]["services"]), 1)

    def test_a_slow_kill_is_waited_for(self):
        self.allow()

        def slow(port, pid):
            time.sleep(1)
            return "stopped docker container x"
        pp.kill_port.side_effect = slow
        # the usual limit is far below the kill's one second
        with mock.patch.object(pp_hub, "MEMBER_TIMEOUT", 0.5):
            self.assertEqual(self.kill(), (200, {"result": "stopped docker container x"}))
        self.assertGreaterEqual(pp_hub.MEMBER_KILL_TIMEOUT, 25)

    def test_a_lost_answer_is_not_called_offline(self):
        self.allow()
        done = threading.Event()

        def slow(port, pid):
            time.sleep(1)
            done.set()
            return "stopped x"
        pp.kill_port.side_effect = slow
        with mock.patch.object(pp_hub, "MEMBER_KILL_TIMEOUT", 0.4):
            status, data = self.kill()
        self.assertEqual((status, data["kind"]), (504, "unsure"))
        self.assertIn("may have been stopped", data["error"])
        self.assertTrue(done.wait(5))

    def test_unreadable_answers_are_unsure_too(self):
        for body in ("<html>", "[]", "{}", '{"result": 5}'):
            with mock.patch.object(pp.Handler, "_hub_kill", lambda handler, hub: (
                    handler._drain_body(), handler._send(200, body))), \
                    self.subTest(body):
                self.assertEqual(self.kill()[0], 504)

    def test_a_kill_that_never_left_says_so(self):
        self.stop_member()
        self.stop_member = lambda: None
        status, data = self.kill()
        self.assertEqual((status, data["kind"]), (502, "offline"))
        self.assertIn("nothing was stopped", data["error"])

    def test_refused_key_and_busy_member_are_told_apart(self):
        with mock.patch.object(pp, "_hub_locked_until", time.time() + 60):
            self.assertEqual(self.kill()[1]["kind"], "busy")
        pp.remove_hub(pp.list_hubs()[0]["hub_id"])
        status, data = self.kill()
        self.assertEqual((status, data["kind"]), (502, "key_refused"))


# ---------- Phase 4: the page -----------------------------------------------


class FleetPage(unittest.TestCase):
    def test_page_has_the_strip_and_login_page_does_not(self):
        self.assertIn("<section id=fleet hidden>", pp.PAGE)
        self.assertLess(pp.PAGE.index("id=fleet hidden"), pp.PAGE.index("<div id=stats>"))
        self.assertIn("My PCs", pp.PAGE)
        for route in ("/api/fleet", "/api/fleet/add", "/api/fleet/rename",
                      "/api/fleet/remove", "/api/pair/start", "/api/pair/cancel",
                      "/api/hubs", "/api/hubs/remove", "/api/hubs/kill"):
            self.assertIn(f"'{route}'", pp.PAGE)
        self.assertNotIn("id=fleet", pp.LOGIN_PAGE)
        self.assertNotIn("/api/fleet", pp.LOGIN_PAGE)

    def test_kill_on_another_pc_never_goes_to_this_one(self):
        self.assertIn("fetch(base?base+'/kill':'/api/kill'", pp.PAGE)
        self.assertIn("where=base?' on '+name:''", pp.PAGE)
        self.assertIn("confirm('kill '+b.dataset.n+' on port '+b.dataset.p+where+'?')",
                      pp.PAGE)

    @unittest.skipUnless(shutil.which("node"), "Page script test requires Node.js")
    def test_switching_pcs_never_keeps_the_other_pcs_addon_cards(self):
        """Both PCs often have the same add-ons, so the names alone can't tell."""
        def cut(start, end):
            at = pp.PAGE.index(start)
            return pp.PAGE[at:pp.PAGE.index(end, at)]
        script = """
const assert=require('node:assert/strict');
const boxes={'#addons-top':[],'#addons':[]},loads=[];
const make=()=>({hidden:false,querySelector(q){return this[q]??={}} });
const document={createElement:make,querySelector:q=>({
 set innerHTML(v){boxes[q].length=0},appendChild(el){boxes[q].push(el)}})};
const ADDONS=['docker','needle'],foldable=()=>{},markPc=()=>{},clearPc=()=>{},refresh=()=>{},
 pcById=id=>({name:id}),loadAddon=name=>loads.push(selectedPc+':'+name);
let selectedPc='local',pcTurn=0,refreshAbort,pendingRefresh,gpuData,gpuHtml;
""" + cut("const TOP_ORDER=", "/* the same card reads") + cut("function selectPc(", "pcsBox.add") + """
showAddons(ADDONS);
const own=[...boxes['#addons-top']];
selectPc('b');showAddons(['docker','needle']);   // its reply names the same add-ons
const theirs=[...boxes['#addons-top']];
assert.equal(theirs.length,2);assert.ok(!theirs.includes(own[0]));
assert.equal(theirs[0].button.hidden,true);
selectPc('local');
const back=boxes['#addons-top'];
assert.equal(back.length,2);assert.ok(!back.includes(theirs[0]));
assert.equal(back[0].button.hidden,false);
assert.deepEqual(loads.slice(-2),['local:needle','local:docker']);
"""
        subprocess.run([shutil.which("node"), "-"], input=script.encode(),
                       check=True, timeout=10)

    def test_connecting_pcs_is_one_flow_without_the_word_hub(self):
        section = pp.PAGE[pp.PAGE.index("<section id=connect>"):]
        section = section[:section.index("</section>")]
        for step in ("home", "choose", "share", "shared", "add", "added"):
            self.assertEqual(len(re.findall(rf"data-step={step}\b", section)), 1)
        words = re.sub(r"<[^>]*>", " ", section).lower()
        self.assertNotIn("hub", words)
        # Looking only is the first answer; stopping services takes a second one.
        self.assertLess(section.index("id=kill-no"), section.index("id=kill-yes"))

    @unittest.skipUnless(shutil.which("node"), "Card rendering test requires Node.js")
    def test_cards_escape_and_hide_meters(self):
        def cut(start, end):
            at = pp.PAGE.index(start)
            return pp.PAGE[at:pp.PAGE.index(end, at)]
        source = (cut("const esc=", "\n") + "\n" + cut("function meter(", " let cells=")
                  + cut("const PC_TROUBLE=", "/* end of the card code"))
        subprocess.run([shutil.which("node"), os.path.join(HERE, "test_fleet_cards.cjs")],
                       input=source.encode(), check=True, timeout=10)


if __name__ == "__main__":
    unittest.main(verbosity=2)
