import asyncio
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch


PLUGIN_DIR = Path(__file__).resolve().parent.parent
fake_decky = types.SimpleNamespace(DECKY_PLUGIN_SETTINGS_DIR="")
sys.modules.setdefault("decky", fake_decky)
spec = importlib.util.spec_from_file_location("saibo_plugin", PLUGIN_DIR / "main.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class PluginTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        module.decky.DECKY_PLUGIN_SETTINGS_DIR = self.temp.name
        self.plugin = module.Plugin()
        asyncio.run(self.plugin._main())

    def tearDown(self):
        self.temp.cleanup()

    def test_qr_login_saves_token(self):
        def request(path, _fields):
            if path.endswith("getWxlogin"):
                return {"code": 200, "data": {"qrcode_url": "https://example.test/qr"}}
            if path.endswith("queryWxlogin"):
                return {"code": 200, "data": {"token": "session-token", "member_id": 42}}
            return {"code": 200, "data": {"vip_is_stopped": 0}}

        self.plugin.api.request = request
        started = asyncio.run(self.plugin.start_qr_login())
        self.assertTrue(started["ok"])
        result = asyncio.run(self.plugin.get_qr_login_status(started["session_id"]))
        self.assertEqual(result["status"], "logged_in")
        stored = json.loads(self.plugin.settings_path.read_text())
        self.assertEqual(stored, {
            "account": "42", "token": "session-token",
            "accelerating": False, "time_paused": False,
        })
        self.assertEqual(self.plugin.settings_path.stat().st_mode & 0o777, 0o600)

    def test_logout_removes_session(self):
        self.plugin.state = {"account": "13800138000", "token": "session-token"}
        result = asyncio.run(self.plugin.logout())
        self.assertTrue(result["ok"])
        self.assertFalse(result["account"]["logged_in"])
        self.assertEqual(json.loads(self.plugin.settings_path.read_text()), {})

    def test_pause_time_uses_product_trigger(self):
        seen = {}
        self.plugin.state = {"account": "13800138000", "token": "session-token"}

        def request(path, fields):
            seen.update({"path": path, "fields": fields})
            return {"code": 200}

        self.plugin.api.request = request
        result = asyncio.run(self.plugin.set_time_paused(True))
        self.assertTrue(result["ok"])
        self.assertEqual(seen, {
            "path": "/papi/product/trigger",
            "fields": {"action": "stop", "token": "session-token"},
        })
        self.assertTrue(result["account"]["time_paused"])

    def test_acceleration_does_not_report_success_without_tunnel(self):
        self.plugin.state = {"account": "13800138000", "token": "session-token"}
        result = asyncio.run(self.plugin.set_acceleration(True))
        self.assertFalse(result["ok"])
        self.assertFalse(result["account"]["accelerating"])

    def test_expired_qr_session_does_not_query_network(self):
        self.plugin.qr_sessions["expired"] = {"serial": "abc", "expires": 0}
        result = asyncio.run(self.plugin.get_qr_login_status("expired"))
        self.assertEqual(result["status"], "expired")


class ApiTests(unittest.TestCase):
    def test_request_adds_timestamp_and_signature(self):
        captured = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, _limit):
                return b'{"code":200}'

        def fake_open(request, timeout):
            captured["request"] = request
            captured["timeout"] = timeout
            return Response()

        with patch.object(module.time, "time", return_value=1700000000), patch.object(
            module, "urlopen", side_effect=fake_open
        ):
            result = module.SaiboApi().request("/papi/member/getWxlogin", {"sn": "test-session"})
        body = captured["request"].data.decode()
        self.assertEqual(result["code"], 200)
        self.assertIn("ts=1700000000", body)
        self.assertIn("sign=", body)
        self.assertEqual(captured["timeout"], module.REQUEST_TIMEOUT)


if __name__ == "__main__":
    unittest.main()
