import asyncio
import base64
import importlib.util
import json
from pathlib import Path
import struct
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

    def test_qr_login_status_two_saves_official_credential(self):
        def request(path, _fields):
            if path.endswith("getWxlogin"):
                return {"code": 200, "data": {"qrcode_url": "https://example.test/qr"}}
            if path.endswith("queryWxlogin"):
                return {
                    "code": 100100,
                    "data": {
                        "login_status": 2,
                        "member_id": 42,
                        "objects": "session-token",
                    },
                }
            if path.endswith("wxScanLogin"):
                return {
                    "code": 100100,
                    "data": {"member_id": "42", "token": "real-api-token"},
                }
            return {"code": 200, "data": {"vip_is_stopped": 0}}

        self.plugin.api.request = request
        self.plugin.api.fetch_wechat_qr = lambda _url: {
            "image": "data:image/png;base64,cXJjb2Rl",
            "wechat_uuid": "wechat-test-uuid",
            "callback_url": "https://www.saibo.com/nwxbind.html",
        }
        started = asyncio.run(self.plugin.start_qr_login())
        self.assertTrue(started["ok"])
        self.assertEqual(started["image"], "data:image/png;base64,cXJjb2Rl")
        self.assertNotIn("url", started)
        result = asyncio.run(self.plugin.get_qr_login_status(started["session_id"]))
        self.assertEqual(result["status"], "logged_in")
        stored = json.loads(self.plugin.settings_path.read_text())
        self.assertEqual(stored["account"], "42")
        self.assertEqual(stored["token"], "real-api-token")
        self.assertEqual(stored["credential_source"], "token")
        self.assertFalse(stored["accelerating"])
        self.assertFalse(stored["time_paused"])
        self.assertEqual(stored["client_uuid"], self.plugin.api.client_uuid)
        self.assertEqual(self.plugin.settings_path.stat().st_mode & 0o777, 0o600)

    def test_migrates_v027_qr_result_without_rescanning(self):
        self.plugin.state = {
            "client_uuid": self.plugin.api.client_uuid,
            "account": "42",
            "token": "short-objects",
            "accelerating": False,
        }

        def request(path, fields):
            if path.endswith("wxScanLogin"):
                self.assertEqual(fields, {"member_id": "42", "objects": "short-objects"})
                return {
                    "code": 100100,
                    "data": {"member_id": "42", "token": "real-api-token"},
                }
            return {"code": 100100, "data": {"vip_is_stopped": 0}}

        self.plugin.api.request = request
        result = asyncio.run(self.plugin.complete_pending_qr_login())
        self.assertTrue(result["ok"])
        stored = json.loads(self.plugin.settings_path.read_text())
        self.assertEqual(stored["token"], "real-api-token")
        self.assertEqual(stored["credential_source"], "token")
        self.assertFalse(stored["time_paused"])

    def test_qr_login_status_zero_waits(self):
        self.plugin.qr_sessions["waiting"] = {"serial": "abc", "expires": float("inf")}
        self.plugin.api.request = lambda _path, _fields: {
            "code": 100100,
            "data": {"login_status": 0},
        }
        result = asyncio.run(self.plugin.get_qr_login_status("waiting"))
        self.assertEqual(result["status"], "waiting")
        self.assertFalse(asyncio.run(self.plugin.get_account())["logged_in"])

    def test_qr_login_status_one_reports_scanned(self):
        self.plugin.qr_sessions["scanned"] = {"serial": "abc", "expires": float("inf")}
        self.plugin.api.request = lambda _path, _fields: {
            "code": 100100,
            "data": {"login_status": 1},
        }
        result = asyncio.run(self.plugin.get_qr_login_status("scanned"))
        self.assertEqual(result["status"], "scanned")
        self.assertIn("确认", result["message"])

    def test_qr_login_status_three_does_not_store_wechat_identifiers(self):
        self.plugin.qr_sessions["authorized"] = {"serial": "abc", "expires": float("inf")}
        self.plugin.api.request = lambda _path, _fields: {
            "code": 100100,
            "data": {
                "login_status": 3,
                "wx_openid": "private-openid",
                "unionid": "private-unionid",
            },
        }
        result = asyncio.run(self.plugin.get_qr_login_status("authorized"))
        self.assertEqual(result["status"], "scanned")
        stored = json.loads(self.plugin.settings_path.read_text())
        self.assertNotIn("wx_openid", stored)
        self.assertNotIn("unionid", stored)
        self.assertNotIn("token", stored)

    def test_qr_login_status_two_rejects_missing_credential(self):
        self.plugin.qr_sessions["incomplete"] = {"serial": "abc", "expires": float("inf")}
        self.plugin.api.request = lambda _path, _fields: {
            "code": 100100,
            "data": {"login_status": 2, "member_id": 42},
        }
        result = asyncio.run(self.plugin.get_qr_login_status("incomplete"))
        self.assertEqual(result["status"], "error")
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
        self.plugin.api.request = lambda *_args: {
            "code": 100100,
            "data": {
                "vip_is_stopped": 1,
                "vip_lefttime_stamp": "90061",
                "vip_end_time": "2027-01-01 00:00:00",
            },
        }
        result = asyncio.run(self.plugin.refresh_account())
        self.assertTrue(result["ok"])
        self.assertTrue(result["account"]["time_paused"])
        self.assertEqual(result["account"]["remaining_seconds"], 90061)
        self.assertEqual(result["account"]["membership_status"], "available")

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

    def test_expired_qr_session_does_not_query_network(self):
        self.plugin.qr_sessions["expired"] = {"serial": "abc", "expires": 0}
        result = asyncio.run(self.plugin.get_qr_login_status("expired"))
        self.assertEqual(result["status"], "expired")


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

    def test_extracts_real_wechat_qr_image_instead_of_encoding_page_url(self):
        captured = []

        class Headers:
            @staticmethod
            def get_content_type():
                return "image/png"

        class Response:
            def __init__(self, body, content_type=None):
                self.body = body
                self.headers = Headers() if content_type else None

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, _limit):
                return self.body

        page = b'''<html><body><img class="js_qrcode_img web_qrcode_img"
            src="/connect/qrcode/test-wechat-uuid"></body></html>'''

        def fake_open(request, timeout, context):
            captured.append(request)
            if len(captured) == 1:
                return Response(page)
            return Response(b"png-image-bytes", "image/png")

        api = module.SaiboApi("device-test-uuid")
        with patch.object(module, "urlopen", side_effect=fake_open):
            qr = api.fetch_wechat_qr(
                "https://open.weixin.qq.com/connect/qrconnect?appid=test&redirect_uri=https%3A%2F%2Fwww.saibo.com%2Fnwxbind.html"
            )

        self.assertEqual(qr["image"], "data:image/png;base64,cG5nLWltYWdlLWJ5dGVz")
        self.assertEqual(qr["wechat_uuid"], "test-wechat-uuid")
        self.assertEqual(qr["callback_url"], "https://www.saibo.com/nwxbind.html")
        self.assertEqual(captured[1].full_url, "https://open.weixin.qq.com/connect/qrcode/test-wechat-uuid")
        self.assertEqual(captured[1].get_header("Referer"), captured[0].full_url)

    def test_rejects_qr_image_from_unexpected_host(self):
        class Response:
            headers = None

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, _limit):
                return b'<img class="js_qrcode_img" src="https://evil.test/qr.png">'

        api = module.SaiboApi("device-test-uuid")
        with patch.object(module, "urlopen", return_value=Response()):
            with self.assertRaisesRegex(ValueError, "Unexpected WeChat QR image URL"):
                api.fetch_wechat_qr("https://open.weixin.qq.com/connect/qrconnect")

    def test_rejects_unexpected_wechat_login_page_host(self):
        api = module.SaiboApi("device-test-uuid")
        with self.assertRaisesRegex(ValueError, "Invalid WeChat login page URL"):
            api.fetch_wechat_qr("https://example.test/connect/qrconnect")

    def test_wechat_poll_completes_saibo_callback(self):
        captured = []

        class Response:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, _limit):
                return self.body

        def fake_open(request, timeout, context):
            captured.append(request.full_url)
            if len(captured) == 1:
                return Response(b"window.wx_errcode=405;window.wx_code='temporary-code-123';")
            return Response(b"ok")

        api = module.SaiboApi("device-test-uuid")
        with patch.object(module, "urlopen", side_effect=fake_open):
            status = api.poll_wechat_login(
                "wechat-test-uuid",
                "https://www.saibo.com/nwxbind.html",
                "state-test-123",
            )

        self.assertEqual(status, 405)
        self.assertTrue(captured[0].startswith("https://long.open.weixin.qq.com/connect/l/qrconnect?"))
        self.assertIn("uuid=wechat-test-uuid", captured[0])
        self.assertTrue(captured[1].startswith("https://www.saibo.com/nwxbind.html?"))
        self.assertIn("code=temporary-code-123", captured[1])
        self.assertIn("state=state-test-123", captured[1])

    def test_wechat_poll_reports_scanned_without_callback(self):
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, _limit):
                return b"window.wx_errcode=404;window.wx_code='';"

        api = module.SaiboApi("device-test-uuid")
        with patch.object(module, "urlopen", return_value=Response()) as mocked:
            status = api.poll_wechat_login(
                "wechat-test-uuid",
                "https://www.saibo.com/nwxbind.html",
                "state-test-123",
            )
        self.assertEqual(status, 404)
        self.assertEqual(mocked.call_count, 1)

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

        api = module.SaiboApi("device-test-uuid")
        with patch.object(module.time, "time", return_value=1700000000), patch.object(
            module, "urlopen", side_effect=fake_open
        ):
            result = api.request(
                "/papi/member/getWxlogin", {"sn": "test-session"}
            )
        body = captured["request"].data.decode()
        self.assertEqual(result["code"], 200)
        self.assertIn("ts=1700000000", body)
        self.assertIn("sign=", body)
        self.assertEqual(captured["timeout"], module.REQUEST_TIMEOUT)
        self.assertIs(captured["context"], api.ssl_context)
        self.assertEqual(captured["request"].get_header("Clientuuid"), "device-test-uuid")
        self.assertEqual(captured["request"].get_header("Version"), module.CLIENT_VERSION)
        self.assertEqual(captured["request"].get_header("Clienttype"), "0")
        self.assertEqual(captured["request"].get_header("Systype"), "3")
        self.assertEqual(captured["request"].get_header("Userid"), "0")

    def test_authenticated_request_uses_windows_account_headers(self):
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

        api = module.SaiboApi("device-test-uuid", "42")
        with patch.object(module, "urlopen", side_effect=fake_open):
            api.request("/papi/member/getServerTime", {"token": "real-api-token"})

        self.assertEqual(captured["request"].get_header("Systype"), "0")
        self.assertEqual(captured["request"].get_header("Userid"), "42")


if __name__ == "__main__":
    unittest.main()
