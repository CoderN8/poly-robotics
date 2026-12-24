"""The CCP connector against a small synthetic host. No CCP, robot or outside network is used."""

import asyncio
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from poly_robotics.ccp.client import ConnectorClient, ConnectorError, Credential, http_channel, load_credential
from poly_robotics.ccp.demo import OBSERVER, ROBOT, TRACK, registrations, run_demo
from poly_robotics.ccp.device import SimulatedDeviceConnector
from poly_robotics.drivers.lego_boost import LegoBoostDriver
from poly_robotics.drivers.simulated import SimulatedDriver
from poly_robotics.mobility import CAPABILITIES


class SyntheticHost:
    """The session and discovery rules of protocol 0.3, as a channel."""

    def __init__(self, mode="mock"):
        self.mode, self.sessions, self.received = mode, {}, []
        self.secrets = {name: f"synthetic-secret-{name}" for name in (ROBOT, TRACK, OBSERVER)}

    def credentials(self):
        return {name: Credential(name, secret) for name, secret in self.secrets.items()}

    def client(self, name):
        return ConnectorClient(self, self.credentials()[name])

    def __call__(self, raw):
        message = json.loads(raw)
        self.received.append(message)
        outcome = self.answer(message["kind"], message.get("body", {}), message.get("sessionToken"))
        reply = {"protocolVersion": "0.3", "requestId": message["requestId"], "kind": message["kind"]}
        if isinstance(outcome, str):
            reply |= {"status": "error", "error": {"code": outcome, "message": "synthetic", "retryable": False}}
        else:
            reply |= {"status": "ok", "result": outcome}
        return json.dumps(reply).encode()

    def answer(self, kind, body, token):
        if kind == "host.health":
            return {"mode": self.mode}
        if kind == "session.open":
            name = body["clientId"]
            if self.secrets.get(name) != body["credential"]:
                return "authentication_failed"
            self.sessions = {t: s for t, s in self.sessions.items() if s[0] != name}
            new = f"token-{len(self.received)}"
            self.sessions[new] = (name, body.get("declaredCapabilities", []))
            return {"sessionToken": new}
        if token not in self.sessions:
            return "session_invalid"
        if kind == "session.close":
            del self.sessions[token]
        if kind == "capability.discover":
            return {"capabilities": [c for _, declared in self.sessions.values() for c in declared]}
        return "outside_session_scope" if kind == "capability.invoke" else {}

    def opened(self):
        return sum(m["kind"] == "session.open" for m in self.received)


class ConnectorTests(unittest.IsolatedAsyncioTestCase):
    def refused(self, code):
        return self.assertRaisesRegex(ConnectorError, f"^{code}$")

    async def test_demo_shows_parts_coming_and_going(self):
        host = SyntheticHost()
        report = await run_demo(host, host.credentials())
        self.assertEqual([len(s["ccp_sees"]) for s in report["steps"]], [0, 10, 8, 10, 1, 4, 0])
        self.assertEqual(report["steps"][2]["gone"], ["sense-distance-ahead", "sense-surface-color"])
        self.assertEqual((report["request_to_drive_without_permission"], report["simulated_movements"]),
                         ("outside_session_scope", 0))
        self.assertEqual(host.sessions, {})
        self.assertFalse([s for s in (*host.secrets.values(), "token-") if s in json.dumps(report)])

    async def test_only_a_denial_counts_as_refused(self):
        class Host(SyntheticHost):
            reply = None

            def answer(self, kind, body, token):
                return self.reply if kind == "capability.invoke" else super().answer(kind, body, token)

        for code in ("internal_error", "timeout", "capability_unavailable", "malformed_request"):
            host = Host()
            host.reply = code
            with self.subTest(code=code), self.refused(code):
                await run_demo(host, host.credentials())
            self.assertEqual(host.sessions, {})
        host = Host()
        host.reply = {"outputs": {}}
        self.assertEqual((await run_demo(host, host.credentials()))["status"], "failed")

    async def test_only_exact_simulated_drivers(self):
        class LookAlike(SimulatedDriver):
            pass
        host = SyntheticHost()
        for driver in (LegoBoostDriver("hub", None), LookAlike()):
            with self.refused("only_simulated_robots_are_allowed"):
                SimulatedDeviceConnector(driver, host.client(ROBOT))
        self.assertEqual(host.received, [])

    async def test_credential_is_never_sent_to_a_standard_host(self):
        host = SyntheticHost("standard")
        with self.refused("host_is_not_in_mock_mode"):
            host.client(ROBOT).open_session()
        self.assertEqual([m["kind"] for m in host.received], ["host.health"])

    async def test_new_session_only_on_change_or_when_ended(self):
        host, driver = SyntheticHost(), SimulatedDriver()
        await driver.connect()
        link = SimulatedDeviceConnector(driver, host.client(ROBOT))
        self.assertEqual([await link.sync(), await link.sync()], [True, False])
        host.sessions.clear()
        self.assertTrue(await link.sync())
        driver.detached = {"pitch"}
        self.assertTrue(await link.sync())
        self.assertEqual(host.opened(), 3)

    async def test_revoked_credential_ends_everything(self):
        host, driver = SyntheticHost(), SimulatedDriver()
        client = host.client(ROBOT)
        link = SimulatedDeviceConnector(driver, client)
        await link.sync()
        host.sessions.clear()
        host.secrets[ROBOT] = "changed"
        with self.refused("authentication_failed"):
            await link.sync()
        self.assertFalse(client.has_session)

    def test_wrong_answers_are_not_trusted(self):
        for answer in (b"not json", b"[]", b'{"requestId":"other","status":"ok","kind":"host.health","result":{}}'):
            with self.subTest(answer=answer), self.refused("unexpected_response"):
                ConnectorClient(lambda _: answer, Credential("a", "b")).mode()

    def test_registrations_cover_exactly_the_vocabulary(self):
        for spec in registrations():
            ids = dict(pair.split("=") for pair in spec.split(","))
            self.assertEqual(ids.get("declarable", ids.get("discoverable")).split(";"), [c.id for c in CAPABILITIES])

    def test_credential_files(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "c.json"
            for text in ("", "[]", '{"clientId":"a"}', '{"clientId":"a","credential":""}'):
                path.write_text(text, encoding="utf-8")
                with self.subTest(text=text), self.refused("credential_file_not_usable"):
                    load_credential(path)
            path.write_text('{"clientId":"a","credential":"hidden"}', encoding="utf-8")
            self.assertNotIn("hidden", repr(load_credential(path)))


class HttpTests(unittest.TestCase):
    def test_other_addresses_are_refused(self):
        for url in ("http://192.0.2.1:7340/x", "https://127.0.0.1/x", "http://localhost/x", "http://127.0.0.1@192.0.2.1/x",
                    "http://a@127.0.0.1/x", "file:///x"):
            with self.subTest(url=url), self.assertRaises(ConnectorError):
                http_channel(url)

    def test_round_trip_and_redirect_refused(self):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(302 if self.path == "/moved" else 200)
                if self.path == "/moved":
                    self.send_header("Location", "/ok")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass
        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            self.assertEqual(http_channel(base + "/ok")(b"{}"), b"{}")
            with self.assertRaisesRegex(ConnectorError, "transport_refused"):
                http_channel(base + "/moved")(b"{}")
        finally:
            server.shutdown()
            thread.join()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
