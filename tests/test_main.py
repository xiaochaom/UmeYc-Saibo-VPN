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

    def test_code_login_saves_windows_credential_without_code_or_phone(self):
        seen = []

        def request(path, fields):
            seen.append((path, fields))
            if path == "/papi/member/login":
                return {
                    "code": 100100,
                    "data": {"token": "real-api-token", "is_password": 0},
                }
            return {
                "code": 100100,
                "data": {"vip_is_stopped": 0, "vip_lefttime_stamp": 3600},
            }

        self.plugin.api.request = request
        result = asyncio.run(self.plugin.login_with_code("13800138000", "123456", "86"))
        self.assertTrue(result["ok"])
        stored = json.loads(self.plugin.settings_path.read_text())
        self.assertEqual(stored["display_account"], "138****8000")
        self.assertEqual(stored["token"], "real-api-token")
        self.assertEqual(stored["credential_source"], "windows_code")
        self.assertFalse(stored["accelerating"])
        self.assertFalse(stored["time_paused"])
        self.assertNotIn("code", stored)
        self.assertNotIn("13800138000", self.plugin.settings_path.read_text())
        self.assertEqual(stored["client_uuid"], self.plugin.api.client_uuid)
        self.assertEqual(self.plugin.settings_path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(seen[0], (
            "/papi/member/login",
            {
                "areacode": "86",
                "channel": "官方绿色包",
                "code": "123456",
                "objects": "13800138000",
                "password": "0",
                "type": "11",
            },
        ))
        self.assertEqual(seen[1], (
            "/papi/member/getServerTime",
            {"token": "real-api-token"},
        ))

    def test_send_login_code_uses_windows_endpoint(self):
        seen = {}

        def request(path, fields):
            seen.update({"path": path, "fields": fields})
            return {"code": 100100}

        self.plugin.api.request = request
        result = asyncio.run(self.plugin.send_login_code("13800138000", "+86"))
        self.assertTrue(result["ok"])
        self.assertIn("赛博服务器返回", result["message"])
        self.assertEqual(seen, {
            "path": "/papi/member/sendCode",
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
            "path": "/papi/member/getServerTime",
            "fields": {"token": "session-token"},
        })

    def test_game_catalog_uses_official_hot_game_endpoint_without_token(self):
        self.plugin.state = {"account": "42", "token": "mac-session-token"}
        seen = {}

        def request(path, fields):
            seen.update({"path": path, "fields": fields})
            return {
                "code": 100100,
                "data": {
                    "list": [
                        {
                            "game_id": 10,
                            "game_zone_id": 20,
                            "server_id": 30,
                            "name": "Windows 游戏",
                            "server_name": "国服",
                        }
                    ]
                },
            }

        self.plugin.api.request = request
        result = asyncio.run(self.plugin.get_game_catalog(""))
        self.assertTrue(result["ok"])
        self.assertEqual(result["games"][0]["name"], "Windows 游戏")
        self.assertEqual(seen, {
            "path": "/papi/game/getNewGameList",
            "fields": {"game_tag": "推荐游戏", "page_index": "1", "page_size": "18"},
        })
        self.assertNotIn("mac-session-token", repr(seen))

    def test_game_catalog_search_uses_official_keyword_endpoint(self):
        self.plugin.state = {"account": "42", "token": "mac-session-token"}
        seen = {}

        def request(path, fields):
            seen.update({"path": path, "fields": fields})
            return {"code": 100100, "data": {"list": []}}

        self.plugin.api.request = request
        result = asyncio.run(self.plugin.get_game_catalog("  Apex  "))
        self.assertTrue(result["ok"])
        self.assertEqual(seen, {
            "path": "/papi/game/searchGameCategoryList",
            "fields": {"keywords": "Apex"},
        })

    def test_game_zones_uses_official_category_endpoint(self):
        self.plugin.state = {"account": "42", "token": "mac-session-token"}
        seen = {}

        def request(path, fields):
            seen.update({"path": path, "fields": fields})
            return {
                "code": 100100,
                "data": {
                    "list": [
                        {
                            "game_id": "549",
                            "game_zone_id": "10064",
                            "server_id": "3",
                            "name": "APEX英雄",
                            "server_name": "steam服(新加坡)",
                        }
                    ]
                },
            }

        self.plugin.api.request = request
        result = asyncio.run(self.plugin.get_game_zones("549"))
        self.assertTrue(result["ok"])
        self.assertEqual(result["games"][0]["server_name"], "steam服(新加坡)")
        self.assertEqual(seen, {
            "path": "/papi/game/gameListByCategory",
            "fields": {"game_id": "549"},
        })

    def test_game_zones_rejects_invalid_id_without_network(self):
        self.plugin.state = {"account": "42", "token": "mac-session-token"}
        self.plugin.api.request = lambda *_args: self.fail("API request must not be sent")
        with self.assertRaisesRegex(ValueError, "游戏 ID"):
            asyncio.run(self.plugin.get_game_zones("549/../../bad"))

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

    def test_get_nodes_uses_windows_line_endpoints_and_hides_credentials(self):
        self.plugin.state = {
            "token": "session-token",
            "selected_zone": {"game_zone_id": "4877", "server_id": "2", "name": "韩服"},
        }
        seen = []

        def request(path, fields):
            seen.append((path, fields))
            if path == "/papi/game/getNewGameAcceInfo":
                return {"code": 100100, "data": {"modes": "1,4,5,6"}}
            return {
                "code": 100100,
                "data": {
                    "line_list": [{
                        "line_id": "9",
                        "area_id": "3",
                        "name": "推荐线路",
                        "line_ping": "42",
                        "is_default": "1",
                        "protocol_type": "udp",
                        "entrance_ip": "192.0.2.1",
                        "port": "1234",
                        "username": "secret-user",
                        "password": "secret-password",
                    }]
                },
            }

        self.plugin.api.request = request
        result = asyncio.run(self.plugin.get_nodes())
        self.assertTrue(result["ok"])
        self.assertEqual(result["nodes"], [{
            "line_id": "9",
            "name": "推荐线路",
            "area_id": "3",
            "ping": 42,
            "is_default": True,
            "protocol_type": "udp",
        }])
        self.assertNotIn("secret", repr(result))
        self.assertNotIn("192.0.2.1", repr(result))
        self.assertEqual(seen[0], (
            "/papi/game/getNewGameAcceInfo",
            {"game_zone_id": "4877", "is_speed": "1", "token": "session-token"},
        ))
        self.assertEqual(seen[1], (
            "/papi/server/getNewLines",
            {
                "game_zone_id": "4877",
                "is_lowconf": "0",
                "is_packetcapture": "0",
                "is_vmachine": "0",
                "mode": "1",
                "ping_info": "0",
                "server_id": "2",
                "token": "session-token",
            },
        ))

    def test_get_nodes_returns_server_rate_limit_message(self):
        self.plugin.state = {
            "token": "session-token",
            "selected_zone": {"game_zone_id": "4877", "server_id": "2", "name": "韩服"},
        }
        calls = 0

        def request(_path, _fields):
            nonlocal calls
            calls += 1
            if calls == 1:
                return {"code": 100100, "data": {"modes": "1,4"}}
            return {"code": 100122, "message": "您手速太快了，请重新加速一次吧！", "data": ""}

        self.plugin.api.request = request
        result = asyncio.run(self.plugin.get_nodes())
        self.assertFalse(result["ok"])
        self.assertIn("手速太快", result["message"])

    def test_select_node_only_persists_public_fields(self):
        self.plugin.state = {
            "token": "session-token",
            "selected_zone": {"game_zone_id": "4877", "server_id": "2", "name": "韩服"},
        }
        result = asyncio.run(self.plugin.select_node({
            "line_id": "9",
            "name": "推荐线路",
            "ping": 42,
            "protocol_type": "udp",
            "username": "must-not-save",
            "password": "must-not-save",
        }))
        self.assertTrue(result["ok"])
        stored = json.loads(self.plugin.settings_path.read_text())
        self.assertEqual(stored["selected_node"], {
            "line_id": "9",
            "name": "推荐线路",
            "ping": 42,
            "protocol_type": "udp",
        })
        self.assertNotIn("must-not-save", self.plugin.settings_path.read_text())

    def test_configure_test_ss_keeps_password_out_of_settings(self):
        self.plugin.state = {"token": "session-token"}
        result = asyncio.run(self.plugin.configure_test_ss(
            "192.0.2.10", 8388, "aes-128-cfb", "test-only-password", "测试线路"
        ))
        self.assertTrue(result["ok"])
        self.assertTrue(result["account"]["test_line_ready"])
        stored = self.plugin.settings_path.read_text()
        self.assertNotIn("test-only-password", stored)
        self.assertNotIn("192.0.2.10", stored)
        self.assertEqual(json.loads(stored)["selected_node"], {
            "line_id": "test-ss",
            "name": "测试线路",
            "protocol_type": "shadowsocks",
        })

    def test_clear_test_ss_removes_public_selection(self):
        self.plugin.state = {"token": "session-token"}
        asyncio.run(self.plugin.configure_test_ss(
            "192.0.2.10", 8388, "aes-128-cfb", "test-only-password"
        ))
        result = asyncio.run(self.plugin.clear_test_ss())
        self.assertTrue(result["ok"])
        self.assertFalse(result["account"]["test_line_ready"])
        self.assertIsNone(result["account"]["selected_node"])

    def test_acceleration_does_not_report_success_without_tunnel(self):
        self.plugin.state = {"account": "13800138000", "token": "session-token"}
        result = asyncio.run(self.plugin.set_acceleration(True))
        self.assertFalse(result["ok"])
        self.assertFalse(result["account"]["accelerating"])

    def test_client_uuid_uses_official_format(self):
        self.assertRegex(self.plugin.api.client_uuid, r"^[0-9a-f]{32}$")

    def test_old_mac_credential_is_expired_on_upgrade(self):
        old_uuid = self.plugin.api.client_uuid
        self.plugin.settings_path.write_text(json.dumps({
            "client_uuid": old_uuid,
            "account": "42",
            "token": "old-mac-token",
            "credential_source": "mac_code",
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

    def test_decrypts_timestamp_prefixed_game_list_when_allowed(self):
        expected = [{"game_id": "549", "name": "APEX英雄"}]
        encrypted = self.encrypt_data(expected)
        self.assertEqual(
            module.SaiboApi.decrypt_data(encrypted, allow_list=True), expected
        )

    def test_decrypt_rejects_game_list_by_default(self):
        encrypted = self.encrypt_data([{"game_id": "549"}])
        with self.assertRaisesRegex(ValueError, "Unexpected"):
            module.SaiboApi.decrypt_data(encrypted)

    def test_windows_request_uses_captured_538_headers_and_lowercase_signature(self):
        captured = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, _limit):
                return b'{"code":100100,"data":{"list":[]}}'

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
                "/papi/game/newSearchGameList", {"keywords": "Apex Legends"}
            )

        fields = parse_qs(captured["request"].data.decode())
        canonical = urlencode(sorted({
            "keywords": "Apex Legends",
            "ts": "1700000000",
        }.items())).lower()
        expected_sign = hashlib.md5((canonical + module.SIGNING_KEY).encode()).hexdigest()
        self.assertEqual(result["code"], 100100)
        self.assertEqual(fields["sign"], [expected_sign])
        self.assertEqual(captured["request"].get_header("Version"), "538")
        self.assertEqual(captured["request"].get_header("Systype"), "1")
        self.assertEqual(captured["request"].get_header("Channel"), "1")
        self.assertEqual(captured["request"].get_header("Apihost"), "1")
        self.assertEqual(captured["request"].get_header("Clientapp"), "0")
        self.assertEqual(captured["request"].get_header("Clienttype"), "0")
        self.assertEqual(captured["request"].get_header("Userid"), "0")
        self.assertEqual(captured["timeout"], module.REQUEST_TIMEOUT)
        self.assertIs(captured["context"], api.ssl_context)

    def test_parse_sip002_uri_supports_legacy_cfb(self):
        userinfo = base64.urlsafe_b64encode(b"aes-128-cfb:test-password").decode().rstrip("=")
        parsed = module.parse_ss_uri(f"ss://{userinfo}@192.0.2.10:8388#Test")
        self.assertEqual(parsed, {
            "server": "192.0.2.10",
            "server_port": 8388,
            "method": "aes-128-cfb",
            "password": "test-password",
            "name": "Test",
        })

    def test_parse_sip002_uri_rejects_plugins(self):
        with self.assertRaisesRegex(ValueError, "带插件"):
            module.parse_ss_uri("ss://aes-128-cfb:test@192.0.2.10:8388?plugin=obfs-local")

    def test_sing_box_config_routes_private_addresses_directly(self):
        tunnel = module.SingBoxTunnel("/plugin", "/runtime")
        config = tunnel.build_config({
            "server": "192.0.2.10",
            "server_port": 8388,
            "method": "aes-128-cfb",
            "password": "test-password",
        })
        self.assertTrue(config["inbounds"][0]["auto_route"])
        self.assertTrue(config["inbounds"][0]["strict_route"])
        self.assertEqual(config["route"]["final"], "saibo-ss")
        self.assertEqual(config["outbounds"][0]["method"], "aes-128-cfb")

    def test_sing_box_rejects_unpinned_binary(self):
        with tempfile.TemporaryDirectory() as plugin_dir, tempfile.TemporaryDirectory() as runtime_dir:
            binary = Path(plugin_dir) / "bin" / "sing-box"
            binary.parent.mkdir()
            binary.write_bytes(b"not-the-pinned-binary")
            binary.chmod(0o755)
            tunnel = module.SingBoxTunnel(plugin_dir, runtime_dir)
            self.assertFalse(tunnel.available())

    def test_sing_box_stop_removes_secret_runtime_files(self):
        with tempfile.TemporaryDirectory() as plugin_dir, tempfile.TemporaryDirectory() as runtime_dir:
            tunnel = module.SingBoxTunnel(plugin_dir, runtime_dir)
            tunnel.config_path.write_text("secret config")
            tunnel.log_path.write_text("runtime log")
            asyncio.run(tunnel.stop())
            self.assertFalse(tunnel.config_path.exists())
            self.assertFalse(tunnel.log_path.exists())


if __name__ == "__main__":
    unittest.main()
