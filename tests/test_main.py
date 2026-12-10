import asyncio
import base64
import hashlib
import importlib.util
import json
from pathlib import Path
import struct
import sys
import tempfile
import types
import unittest
from urllib.parse import parse_qs, urlencode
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

    def test_code_login_saves_mac_credential_without_code(self):
        seen = []

        def request(path, fields):
            seen.append((path, fields))
            if path == "/mac/member/login":
                return {
                    "code": 100100,
                    "data": {"member_id": "42", "token": "real-api-token"},
                }
            return {
                "code": 100100,
                "data": {"vip_is_stopped": 0, "vip_lefttime_stamp": 3600},
            }

        self.plugin.api.request = request
        result = asyncio.run(self.plugin.login_with_code("13800138000", "123456", "86"))
        self.assertTrue(result["ok"])
        stored = json.loads(self.plugin.settings_path.read_text())
        self.assertEqual(stored["account"], "42")
        self.assertEqual(stored["display_account"], "138****8000")
        self.assertEqual(stored["token"], "real-api-token")
        self.assertEqual(stored["credential_source"], "mac_code")
        self.assertFalse(stored["accelerating"])
        self.assertFalse(stored["time_paused"])
        self.assertNotIn("code", stored)
        self.assertNotIn("13800138000", self.plugin.settings_path.read_text())
        self.assertEqual(stored["client_uuid"], self.plugin.api.client_uuid)
        self.assertEqual(self.plugin.settings_path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(seen[0], (
            "/mac/member/login",
            {
                "channel": "mac_official",
                "code": "123456",
                "objects": "13800138000",
                "password": "0",
                "type": "11",
            },
        ))
        self.assertEqual(seen[1], (
            "/mac/member/getServerTime",
            {"member_id": "42", "token": "real-api-token"},
        ))

    def test_send_login_code_uses_mac_endpoint(self):
        seen = {}

        def request(path, fields):
            seen.update({"path": path, "fields": fields})
            return {"code": 100100}

        self.plugin.api.request = request
        result = asyncio.run(self.plugin.send_login_code("13800138000", "+86"))
        self.assertTrue(result["ok"])
        self.assertIn("赛博服务器返回", result["message"])
        self.assertEqual(seen, {
            "path": "/mac/member/sendCode",
            "fields": {"areacode": "86", "objects": "13800138000", "type": "11"},
        })

    def test_code_login_rejects_invalid_input_without_network(self):
        self.plugin.api.request = lambda *_args: self.fail("API request must not be sent")
        with self.assertRaisesRegex(ValueError, "手机号"):
            asyncio.run(self.plugin.login_with_code("bad", "123456", "86"))
        with self.assertRaisesRegex(ValueError, "验证码"):
            asyncio.run(self.plugin.login_with_code("13800138000", "bad", "86"))

    def test_code_login_does_not_save_incomplete_response(self):
        self.plugin.api.request = lambda *_args: {"code": 100100, "data": {"member_id": 42}}
        result = asyncio.run(self.plugin.login_with_code("13800138000", "123456", "86"))
        self.assertFalse(result["ok"])
        self.assertFalse(asyncio.run(self.plugin.get_account())["logged_in"])

    def test_logout_removes_session(self):
        self.plugin.state = {"account": "13800138000", "token": "session-token"}
        result = asyncio.run(self.plugin.logout())
        self.assertTrue(result["ok"])
        self.assertFalse(result["account"]["logged_in"])
        self.assertEqual(
            json.loads(self.plugin.settings_path.read_text()),
            {"client_uuid": self.plugin.api.client_uuid},
        )

    def test_pause_time_uses_product_trigger(self):
        seen = {}
        self.plugin.state = {
            "account": "13800138000",
            "token": "session-token",
            "membership_status": "available",
            "time_paused": False,
        }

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

    def test_pause_time_is_blocked_when_membership_status_is_unknown(self):
        self.plugin.state = {"account": "42", "token": "session-token"}
        self.plugin.api.request = lambda *_args: self.fail("API request must not be sent")
        result = asyncio.run(self.plugin.set_time_paused(True))
        self.assertFalse(result["ok"])
        self.assertIn("尚未可靠读取", result["message"])

    def test_php_warning_is_not_treated_as_account_refresh_success(self):
        self.plugin.state = {
            "account": "42",
            "token": "session-token",
            "time_paused": False,
        }
        self.plugin.api.request = lambda *_args: {
            "code": 0,
            "message": "count(): Argument #1 must be Countable|array, null given",
            "data": "",
        }
        result = asyncio.run(self.plugin.refresh_account())
        self.assertFalse(result["ok"])
        self.assertEqual(result["account"]["membership_status"], "error")
        self.assertIsNone(result["account"]["time_paused"])

    def test_refresh_account_reads_remaining_time(self):
        self.plugin.state = {"account": "42", "token": "session-token"}
        seen = {}

        def request(path, fields):
            seen.update({"path": path, "fields": fields})
            return {
                "code": 100100,
                "data": {
                    "vip_is_stopped": 1,
                    "vip_lefttime_stamp": "90061",
                    "vip_end_time": "2027-01-01 00:00:00",
                },
            }

        self.plugin.api.request = request
        result = asyncio.run(self.plugin.refresh_account())
        self.assertTrue(result["ok"])
        self.assertTrue(result["account"]["time_paused"])
        self.assertEqual(result["account"]["remaining_seconds"], 90061)
        self.assertEqual(result["account"]["membership_status"], "available")
        self.assertEqual(seen, {
            "path": "/mac/member/getServerTime",
            "fields": {"member_id": "42", "token": "session-token"},
        })

    def test_select_game_saves_game_and_zone_but_not_a_fake_node(self):
        self.plugin.state = {"account": "42", "token": "session-token"}
        result = asyncio.run(self.plugin.select_game({
            "game_id": "10",
            "game_zone_id": "20",
            "server_id": "30",
            "name": "测试游戏",
            "server_name": "测试区服",
        }))
        self.assertTrue(result["ok"])
        self.assertEqual(result["account"]["selected_game"]["name"], "测试游戏")
        self.assertEqual(result["account"]["selected_zone"]["name"], "测试区服")
        self.assertIsNone(result["account"]["selected_node"])

    def test_acceleration_does_not_report_success_without_tunnel(self):
        self.plugin.state = {"account": "13800138000", "token": "session-token"}
        result = asyncio.run(self.plugin.set_acceleration(True))
        self.assertFalse(result["ok"])
        self.assertFalse(result["account"]["accelerating"])

    def test_client_uuid_uses_mac_format(self):
        self.assertRegex(self.plugin.api.client_uuid, r"^[0-9a-f]{32}$")

    def test_old_qr_credential_is_expired_on_upgrade(self):
        old_uuid = self.plugin.api.client_uuid
        self.plugin.settings_path.write_text(json.dumps({
            "client_uuid": old_uuid,
            "account": "42",
            "token": "old-windows-token",
            "credential_source": "token",
        }))
        upgraded = module.Plugin()
        asyncio.run(upgraded._main())
        self.assertEqual(upgraded.state, {"client_uuid": old_uuid})
        self.assertFalse(asyncio.run(upgraded.get_account())["logged_in"])


class ApiTests(unittest.TestCase):
    @staticmethod
    def encrypt_data(value, timestamp_prefix=True):
        raw = json.dumps(value, separators=(",", ":")).encode()
        if timestamp_prefix:
            raw = b"1796874393" + raw
        count = (len(raw) + 3) // 4
        padded = raw + b"\0" * (count * 4 - len(raw)) + struct.pack("<I", len(raw))
        values = list(struct.unpack(f"<{count + 1}I", padded))
        key = struct.unpack("<4I", module.SIGNING_KEY.encode())
        rounds = 6 + 52 // len(values)
        total = 0
        last = values[-1]
        for _ in range(rounds):
            total = (total + 0x9E3779B9) & 0xFFFFFFFF
            selector = (total >> 2) & 3
            for index in range(len(values) - 1):
                following = values[index + 1]
                mixed = (
                    (((last >> 5) ^ (following << 2)) + ((following >> 3) ^ (last << 4)))
                    ^ ((total ^ following) + (key[(index & 3) ^ selector] ^ last))
                ) & 0xFFFFFFFF
                values[index] = (values[index] + mixed) & 0xFFFFFFFF
                last = values[index]
            following = values[0]
            index = len(values) - 1
            mixed = (
                (((last >> 5) ^ (following << 2)) + ((following >> 3) ^ (last << 4)))
                ^ ((total ^ following) + (key[(index & 3) ^ selector] ^ last))
            ) & 0xFFFFFFFF
            values[index] = (values[index] + mixed) & 0xFFFFFFFF
            last = values[index]
        encrypted = struct.pack(f"<{len(values)}I", *values)
        return base64.b64encode(encrypted).decode()

    def test_decrypts_saibo_xxtea_response(self):
        expected = {"qrcode_url": "https://example.test/qr", "login_status": 0}
        encrypted = self.encrypt_data(expected)
        self.assertEqual(module.SaiboApi.decrypt_data(encrypted), expected)

    def test_decrypts_response_without_timestamp_prefix(self):
        expected = {"token": "session-token"}
        encrypted = self.encrypt_data(expected, timestamp_prefix=False)
        self.assertEqual(module.SaiboApi.decrypt_data(encrypted), expected)

    def test_request_adds_timestamp_and_signature(self):
        captured = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, _limit):
                return b'{"code":200}'

        def fake_open(request, timeout, context):
            captured["request"] = request
            captured["timeout"] = timeout
            captured["context"] = context
            return Response()

        api = module.SaiboApi("0123456789abcdef0123456789abcdef")
        with patch.object(module.time, "time", return_value=1700000000), patch.object(
            module, "urlopen", side_effect=fake_open
        ):
            result = api.request(
                "/mac/member/login",
                {
                    "channel": "mac_official",
                    "code": "ABC123",
                    "objects": "13800138000",
                    "password": "0",
                    "type": "11",
                },
            )
        body = captured["request"].data.decode()
        fields = parse_qs(body)
        unsigned = {
            key: values[0] for key, values in fields.items() if key != "sign"
        }
        canonical = urlencode(sorted(unsigned.items())).lower()
        expected_sign = hashlib.md5((canonical + module.SIGNING_KEY).encode()).hexdigest()
        self.assertEqual(result["code"], 200)
        self.assertEqual(fields["ts"], ["1700000000"])
        self.assertEqual(fields["sign"], [expected_sign])
        self.assertEqual(captured["timeout"], module.REQUEST_TIMEOUT)
        self.assertIs(captured["context"], api.ssl_context)
        self.assertEqual(
            captured["request"].get_header("Clientuuid"),
            "0123456789abcdef0123456789abcdef",
        )
        self.assertEqual(captured["request"].get_header("Version"), module.CLIENT_VERSION)
        self.assertEqual(captured["request"].get_header("Agentid"), "mac_official")
        self.assertEqual(captured["request"].get_header("Channel"), "mac_official")
        self.assertEqual(captured["request"].get_header("Systype"), "1")
        self.assertEqual(captured["request"].get_header("Clientapp"), "3")
        self.assertEqual(captured["request"].get_header("Apihost"), "1")
        self.assertEqual(captured["request"].get_header("Userid"), "0")

    def test_authenticated_request_uses_mac_headers_and_lowercase_signature(self):
        captured = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, _limit):
                return b'{"code":100100}'

        def fake_open(request, timeout, context):
            captured["request"] = request
            return Response()

        api = module.SaiboApi("0123456789abcdef0123456789abcdef", "42")
        with patch.object(module.time, "time", return_value=1700000000), patch.object(
            module, "urlopen", side_effect=fake_open
        ):
            api.request(
                "/mac/member/getServerTime",
                {"member_id": "42", "token": "Token-With-UPPERCASE"},
            )

        fields = parse_qs(captured["request"].data.decode())
        canonical = urlencode(sorted({
            "member_id": "42",
            "token": "Token-With-UPPERCASE",
            "ts": "1700000000",
        }.items())).lower()
        expected_sign = hashlib.md5((canonical + module.SIGNING_KEY).encode()).hexdigest()
        self.assertEqual(fields["sign"], [expected_sign])
        self.assertEqual(captured["request"].get_header("Systype"), "1")
        self.assertEqual(captured["request"].get_header("Userid"), "0")


if __name__ == "__main__":
    unittest.main()
