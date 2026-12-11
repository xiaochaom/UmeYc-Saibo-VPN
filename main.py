"""Decky backend for the experimental Saibo account integration."""

import hashlib
import asyncio
import base64
import json
import os
from pathlib import Path
import re
import signal
import ssl
import struct
import subprocess
import time
import uuid
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, unquote, urlencode, urlsplit
from urllib.request import Request, urlopen

import decky


API_SERVERS = (
    "https://api6.new.fnjiasu.com.cn",
    "https://api7.new.fnjiasu.com.cn",
)
# These values and endpoint paths were recovered from the supplied official
# Windows 5.3.8 client.
SIGNING_KEY = "Vldd78plZWqAqSpH"
WINDOWS_CLIENT_VERSION = "538"
REQUEST_TIMEOUT = 12
SYSTEM_CA_FILE = "/etc/ssl/cert.pem"
SING_BOX_BINARY_SHA256 = "82b7f19e7e5b381d317d4396c1e5d7849ac123ba2719ca4feb9cf1a627befc0f"
TUN_INTERFACE = "saibo0"
TUN_ADDRESS = "172.19.0.1/30"
SUPPORTED_SS_METHODS = {
    "2022-blake3-aes-128-gcm",
    "2022-blake3-aes-256-gcm",
    "2022-blake3-chacha20-poly1305",
    "aes-128-cfb",
    "aes-128-gcm",
    "aes-192-gcm",
    "aes-256-gcm",
    "chacha20-ietf-poly1305",
    "xchacha20-ietf-poly1305",
}


def _decode_sip002_userinfo(value):
    value = unquote(str(value or "")).strip()
    if ":" in value:
        return value
    padding = "=" * (-len(value) % 4)
    try:
        decoded = base64.urlsafe_b64decode(value + padding).decode("utf-8")
    except (ValueError, UnicodeDecodeError) as error:
        raise ValueError("SS 链接认证信息无效") from error
    if ":" not in decoded:
        raise ValueError("SS 链接缺少加密方法或密码")
    return decoded


def parse_ss_uri(uri):
    """Parse a standard SIP002 URI without retaining the original URI."""
    uri = str(uri or "").strip()
    if not uri.startswith("ss://") or len(uri) > 4096:
        raise ValueError("请输入标准 ss:// 链接")
    parsed = urlsplit(uri)
    if parsed.scheme != "ss" or not parsed.hostname or parsed.port is None:
        raise ValueError("SS 链接缺少服务器地址或端口")
    userinfo = parsed.netloc.rsplit("@", 1)[0] if "@" in parsed.netloc else parsed.username
    method, password = _decode_sip002_userinfo(userinfo).split(":", 1)
    method = method.strip().lower()
    if method not in SUPPORTED_SS_METHODS:
        raise ValueError(f"暂不支持 SS 加密方法：{method[:80]}")
    if not password or len(password) > 1024:
        raise ValueError("SS 密码无效")
    query = parse_qs(parsed.query, keep_blank_values=True)
    if query.get("plugin", [""])[0]:
        raise ValueError("测试版暂不支持带插件的 Shadowsocks 线路")
    name = unquote(parsed.fragment or "标准 Shadowsocks 测试线路").strip()[:120]
    return {
        "server": parsed.hostname,
        "server_port": parsed.port,
        "method": method,
        "password": password,
        "name": name or "标准 Shadowsocks 测试线路",
    }


class SaiboApi:
    def __init__(self, client_uuid, user_id="0"):
        self.client_uuid = client_uuid
        self.user_id = str(user_id or "0")
        self.ssl_context = ssl.create_default_context(
            cafile=SYSTEM_CA_FILE if Path(SYSTEM_CA_FILE).is_file() else None
        )

    @staticmethod
    def decrypt_data(value, allow_list=False):
        """Decode the Base64 + XXTEA response format used by Saibo 5.3.8."""
        if not isinstance(value, str) or not value:
            raise ValueError("Missing encrypted API data")
        try:
            encrypted = base64.b64decode(value, validate=True)
        except (ValueError, TypeError) as error:
            raise ValueError("Invalid encrypted API data") from error
        if len(encrypted) < 8 or len(encrypted) % 4:
            raise ValueError("Invalid encrypted API data length")

        values = list(struct.unpack(f"<{len(encrypted) // 4}I", encrypted))
        key_bytes = SIGNING_KEY.encode("ascii")
        key = struct.unpack("<4I", key_bytes)
        count = len(values)
        rounds = 6 + 52 // count
        total = (rounds * 0x9E3779B9) & 0xFFFFFFFF
        first = values[0]
        while total:
            selector = (total >> 2) & 3
            for index in range(count - 1, 0, -1):
                previous = values[index - 1]
                mixed = (
                    (((previous >> 5) ^ (first << 2)) + ((first >> 3) ^ (previous << 4)))
                    ^ ((total ^ first) + (key[(index & 3) ^ selector] ^ previous))
                ) & 0xFFFFFFFF
                values[index] = (values[index] - mixed) & 0xFFFFFFFF
                first = values[index]
            previous = values[-1]
            mixed = (
                (((previous >> 5) ^ (first << 2)) + ((first >> 3) ^ (previous << 4)))
                ^ ((total ^ first) + (key[selector] ^ previous))
            ) & 0xFFFFFFFF
            values[0] = (values[0] - mixed) & 0xFFFFFFFF
            first = values[0]
            total = (total - 0x9E3779B9) & 0xFFFFFFFF

        decoded = struct.pack(f"<{count}I", *values)
        length = values[-1]
        if length > len(decoded) - 4 or length < len(decoded) - 7:
            raise ValueError("Invalid decrypted API data length")
        plaintext = decoded[:length]
        if len(plaintext) >= 11 and plaintext[:10].isdigit() and plaintext[10:11] in (b"{", b"["):
            plaintext = plaintext[10:]
        try:
            result = json.loads(plaintext.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("Invalid decrypted API JSON") from error
        if not isinstance(result, dict) and not (allow_list and isinstance(result, list)):
            raise ValueError("Unexpected decrypted API response")
        return result

    def request(self, path, fields, user_id="0"):
        """Call the Windows 5.3.8 API."""
        last_error = None
        for base in API_SERVERS:
            payload = dict(fields)
            payload["ts"] = str(int(time.time()))
            canonical = urlencode(sorted(payload.items())).lower()
            payload["sign"] = hashlib.md5((canonical + SIGNING_KEY).encode()).hexdigest()
            request = Request(
                f"{base}{path}",
                data=urlencode(payload).encode(),
                headers={
                    "Accept": "application/json",
                    "Userid": str(user_id or "0"),
                    "Clientuuid": self.client_uuid,
                    "Version": WINDOWS_CLIENT_VERSION,
                    "Channel": "1",
                    "Systype": "1",
                    "Yychannelid": "0",
                    "Yychannelsign": "0",
                    "Apihost": "1",
                    "Lang": "zh-cn",
                    "Computer": "SteamDeck",
                    "Outerip": "0.0.0.0",
                    "Innerip": "0.0.0.0",
                    "Clientapp": "0",
                    "Clienttype": "0",
                    "Content-Type": "application/x-www-form-urlencoded",
                    "User-Agent": (
                        "Mozilla/5.0 (compatible; MSIE 9.0; Windows NT 6.1; "
                        "WOW64; Trident/5.0)"
                    ),
                },
                method="POST",
            )
            try:
                with urlopen(
                    request, timeout=REQUEST_TIMEOUT, context=self.ssl_context
                ) as response:
                    result = json.loads(response.read(2 * 1024 * 1024).decode("utf-8"))
                if not isinstance(result, dict):
                    raise ValueError("Unexpected API response")
                return result
            except (HTTPError, URLError, TimeoutError, OSError, ValueError) as error:
                last_error = error
        raise RuntimeError("无法连接赛博 Windows 服务器") from last_error


class SingBoxTunnel:
    """Manage one root-owned sing-box TUN process and its secret files."""

    def __init__(self, plugin_dir, runtime_dir):
        self.plugin_dir = Path(plugin_dir)
        self.runtime_dir = Path(runtime_dir)
        self.binary = self.plugin_dir / "bin" / "sing-box"
        self.config_path = self.runtime_dir / "sing-box.json"
        self.log_path = self.runtime_dir / "sing-box.log"
        self.process = None
        self.binary_verified = False
        if self.binary.is_file():
            self.binary.chmod(0o755)

    def available(self):
        if not self.binary.is_file() or not os.access(self.binary, os.X_OK):
            return False
        if not self.binary_verified:
            digest = hashlib.sha256(self.binary.read_bytes()).hexdigest()
            if digest != SING_BOX_BINARY_SHA256:
                return False
            self.binary_verified = True
        return True

    def running(self):
        return self.process is not None and self.process.poll() is None

    def build_config(self, line):
        return {
            "log": {
                "level": "info",
                "output": str(self.log_path),
                "timestamp": True,
            },
            "inbounds": [{
                "type": "tun",
                "tag": "saibo-tun",
                "interface_name": TUN_INTERFACE,
                "address": [TUN_ADDRESS],
                "mtu": 1500,
                "auto_route": True,
                "strict_route": True,
                "stack": "system",
            }],
            "outbounds": [
                {
                    "type": "shadowsocks",
                    "tag": "saibo-ss",
                    "server": line["server"],
                    "server_port": line["server_port"],
                    "method": line["method"],
                    "password": line["password"],
                },
                {"type": "direct", "tag": "direct"},
            ],
            "route": {
                "rules": [{
                    "ip_is_private": True,
                    "action": "route",
                    "outbound": "direct",
                }],
                "final": "saibo-ss",
                "auto_detect_interface": True,
            },
        }

    def _cleanup_files(self):
        for path in (self.config_path, self.log_path):
            try:
                path.unlink()
            except FileNotFoundError:
                pass

    async def start(self, line):
        if self.running():
            raise RuntimeError("加速隧道已经在运行")
        if os.geteuid() != 0:
            raise RuntimeError("插件后端没有 root 权限，无法创建 SteamOS TUN")
        if not Path("/dev/net/tun").exists():
            raise RuntimeError("SteamOS 未提供 /dev/net/tun")
        if not self.available():
            raise RuntimeError("插件缺少 sing-box Linux 运行组件")

        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.runtime_dir.chmod(0o700)
        self._cleanup_files()
        old_umask = os.umask(0o077)
        try:
            self.config_path.write_text(
                json.dumps(self.build_config(line), ensure_ascii=False),
                encoding="utf-8",
            )
            self.config_path.chmod(0o600)
        finally:
            os.umask(old_umask)

        try:
            check = await asyncio.to_thread(
                subprocess.run,
                [str(self.binary), "check", "-c", str(self.config_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                timeout=10,
                check=False,
            )
            if check.returncode != 0:
                raise RuntimeError("sing-box 拒绝了 Shadowsocks 配置")
            self.process = subprocess.Popen(
                [str(self.binary), "run", "-c", str(self.config_path)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            for _ in range(40):
                await asyncio.sleep(0.1)
                if self.process.poll() is not None:
                    raise RuntimeError("sing-box 启动后立即退出")
                if Path(f"/sys/class/net/{TUN_INTERFACE}").exists():
                    self.config_path.unlink(missing_ok=True)
                    return
            raise RuntimeError("SteamOS TUN 接口未在预期时间内创建")
        except Exception:
            await self.stop()
            raise

    async def stop(self):
        process = self.process
        self.process = None
        if process is not None and process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                await asyncio.to_thread(process.wait, 5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await asyncio.to_thread(process.wait)
        self._cleanup_files()


class Plugin:
    async def _main(self):
        self.settings_path = Path(decky.DECKY_PLUGIN_SETTINGS_DIR) / "settings.json"
        try:
            state = json.loads(self.settings_path.read_text(encoding="utf-8"))
            self.state = state if isinstance(state, dict) else {}
        except (OSError, ValueError):
            self.state = {}
        client_uuid = self.state.get("client_uuid")
        if not isinstance(client_uuid, str) or not re.fullmatch(r"[0-9a-f]{32}", client_uuid):
            client_uuid = uuid.uuid4().hex
            self.state["client_uuid"] = client_uuid
            self._save()
        # v0.6 and earlier used a macOS token as the primary session. It is not
        # accepted by the Windows account/line APIs, so expire it on upgrade.
        if self.state.get("token") and self.state.get("credential_source") != "windows_code":
            preserved = {"client_uuid": client_uuid}
            for key in ("selected_game", "selected_zone"):
                if isinstance(self.state.get(key), dict):
                    preserved[key] = self.state[key]
            self.state = preserved
            self._save()
        self.api = SaiboApi(client_uuid, self.state.get("account", "0"))
        plugin_dir = getattr(decky, "DECKY_PLUGIN_DIR", "") or Path(__file__).resolve().parent
        runtime_dir = (
            getattr(decky, "DECKY_PLUGIN_RUNTIME_DIR", "")
            or self.settings_path.parent / "runtime"
        )
        self.tunnel = SingBoxTunnel(plugin_dir, runtime_dir)
        self.test_ss_line = None
        if self.state.pop("accelerating", None) is not None:
            self._save()

    def _save(self):
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        pending = self.settings_path.with_suffix(".tmp")
        old_umask = os.umask(0o077)
        try:
            pending.write_text(json.dumps(self.state, ensure_ascii=False) + "\n", encoding="utf-8")
            pending.chmod(0o600)
            pending.replace(self.settings_path)
            self.settings_path.chmod(0o600)
        finally:
            os.umask(old_umask)

    async def get_account(self):
        account = self.state.get("display_account", "")
        token = self.state.get("token", "")
        return {
            "logged_in": bool(token),
            "account": account if token else "",
            "time_paused": self.state.get("time_paused") if token else None,
            "membership_status": self.state.get("membership_status", "unknown") if token else "unknown",
            "remaining_seconds": self.state.get("remaining_seconds") if token else None,
            "membership_end_time": self.state.get("membership_end_time") if token else None,
            "accelerating": self.tunnel.running() if token else False,
            "selected_game": self.state.get("selected_game") if token else None,
            "selected_zone": self.state.get("selected_zone") if token else None,
            "selected_node": self.state.get("selected_node") if token else None,
            "tunnel_ready": self.tunnel.available(),
            "test_line_ready": self.test_ss_line is not None,
        }

    @staticmethod
    def _success(result):
        # Saibo sometimes returns code 0 together with a PHP warning and empty
        # data. That is a server-side failure, not a successful business reply.
        return result.get("code") in (200, 100100, "200", "100100")

    @staticmethod
    def _data(result):
        data = result.get("data")
        if isinstance(data, dict):
            return data
        if isinstance(data, str):
            return SaiboApi.decrypt_data(data)
        return {}

    @staticmethod
    def _message(result, fallback):
        return str(result.get("message") or fallback)[:240]

    def _token(self):
        token = self.state.get("token")
        if not isinstance(token, str) or not token:
            raise ValueError("请先登录赛博账号")
        return token

    async def _api(self, path, fields, user_id="0"):
        try:
            if str(user_id or "0") == "0":
                return await asyncio.to_thread(self.api.request, path, fields)
            return await asyncio.to_thread(self.api.request, path, fields, user_id)
        except RuntimeError as error:
            raise RuntimeError(str(error)) from error

    @staticmethod
    def _validate_login(account, area_code="86"):
        account = str(account or "").strip()
        area_code = str(area_code or "").strip().removeprefix("+")
        if not re.fullmatch(r"\d{5,20}", account):
            raise ValueError("请输入正确的手机号")
        if not re.fullmatch(r"\d{1,4}", area_code):
            raise ValueError("请输入正确的国际区号")
        return account, area_code

    @staticmethod
    def _masked_account(account):
        if len(account) <= 7:
            return account[:2] + "***" + account[-2:]
        return account[:3] + "****" + account[-4:]

    async def send_login_code(self, account, area_code="86"):
        account, area_code = self._validate_login(account, area_code)
        try:
            result = await self._api(
                "/papi/member/sendCode",
                {"areacode": area_code, "objects": account, "type": "11"},
            )
        except RuntimeError as error:
            return {"ok": False, "message": str(error)}
        if not self._success(result):
            return {"ok": False, "message": self._message(result, "验证码发送失败")}
        server_message = self._message(result, "验证码已经发送成功")
        return {
            "ok": True,
            "message": f"赛博服务器返回：{server_message}。若未收到，请检查号码和短信拦截后再重试。",
        }

    async def login_with_code(self, account, code, area_code="86"):
        account, area_code = self._validate_login(account, area_code)
        code = str(code or "").strip()
        if not re.fullmatch(r"\d{4,8}", code):
            raise ValueError("请输入正确的短信验证码")
        try:
            result = await self._api(
                "/papi/member/login",
                {
                    "areacode": area_code,
                    "channel": "官方绿色包",
                    "code": code,
                    "objects": account,
                    "password": "0",
                    "type": "11",
                },
            )
        except RuntimeError as error:
            return {"ok": False, "message": str(error)}
        try:
            data = self._data(result)
        except ValueError:
            data = {}
        token = data.get("token")
        if not self._success(result) or not isinstance(token, str) or not token:
            return {"ok": False, "message": self._message(result, "验证码登录失败")}
        self.state = {
            "client_uuid": self.api.client_uuid,
            "display_account": self._masked_account(account),
            "token": token,
            "credential_source": "windows_code",
            "accelerating": False,
        }
        self._save()
        refreshed = await self.refresh_account()
        if refreshed.get("ok"):
            refreshed["message"] = "验证码登录成功，账号状态已刷新。"
        else:
            refreshed["message"] = "验证码登录成功，但账号状态暂时读取失败。"
        return refreshed

    async def refresh_account(self):
        token = self._token()
        try:
            result = await self._api("/papi/member/getServerTime", {"token": token})
        except RuntimeError as error:
            return {"ok": False, "message": str(error), "account": await self.get_account()}
        try:
            data = self._data(result)
        except ValueError:
            data = {}
        if not self._success(result) or not data:
            self.state["membership_status"] = "error"
            self.state.pop("time_paused", None)
            self.state.pop("remaining_seconds", None)
            self.state.pop("membership_end_time", None)
            self._save()
            return {
                "ok": False,
                "message": self._message(result, "账号状态读取失败"),
                "account": await self.get_account(),
            }
        stopped = data.get("vip_is_stopped")
        if stopped in (True, 1, "1", "true"):
            self.state["time_paused"] = True
        elif stopped in (False, 0, "0", "false"):
            self.state["time_paused"] = False
        remaining = data.get("vip_lefttime_stamp")
        if remaining in (None, ""):
            remaining = data.get("lefttime_stamp")
        try:
            remaining = int(remaining)
        except (TypeError, ValueError):
            remaining = None
        if remaining is not None and remaining >= 0:
            self.state["remaining_seconds"] = remaining
        else:
            self.state.pop("remaining_seconds", None)
        end_time = data.get("vip_end_time") or data.get("end_time")
        if end_time not in (None, ""):
            self.state["membership_end_time"] = str(end_time)[:64]
        else:
            self.state.pop("membership_end_time", None)
        self.state["membership_status"] = "available"
        self._save()
        return {"ok": True, "message": "账号状态已刷新。", "account": await self.get_account()}

    @staticmethod
    def _list_data(data):
        if isinstance(data, list):
            return data
        if not isinstance(data, dict):
            return []
        for key in ("list", "games", "data", "rows", "items"):
            value = data.get(key)
            if isinstance(value, list):
                return value
        return []

    async def get_game_catalog(self, keywords=""):
        if not isinstance(keywords, str):
            raise ValueError("游戏搜索词无效")
        self._token()
        keywords = keywords.strip()[:80]
        if keywords:
            path = "/papi/game/searchGameCategoryList"
            fields = {"keywords": keywords}
        else:
            path = "/papi/game/getNewGameList"
            fields = {"game_tag": "推荐游戏", "page_index": "1", "page_size": "18"}
        result = await self._load_games(path, fields)
        if not result["ok"]:
            return result
        games = {}
        for game in result["games"]:
            games.setdefault(game["game_id"], {
                **game, "game_zone_id": "", "server_id": "", "server_name": "",
            })
        result["games"] = list(games.values())
        result["message"] = f"找到 {len(games)} 个游戏，请选择游戏查看区服。" if games else "官方游戏库没有匹配结果。"
        return result

    async def get_game_zones(self, game_id):
        self._token()
        if not isinstance(game_id, str) or not re.fullmatch(r"[0-9]{1,16}", game_id):
            raise ValueError("游戏 ID 无效")
        result = await self._load_games("/papi/game/gameListByCategory", {"game_id": game_id})
        if result["ok"]:
            result["games"] = [game for game in result["games"] if game["game_id"] == game_id and game["game_zone_id"]]
            result["message"] = f"读取到 {len(result['games'])} 个区服，请选择。" if result["games"] else "官方接口没有返回该游戏的区服。"
        return result

    async def _load_games(self, path, fields):
        try:
            result = await self._api(path, fields)
        except RuntimeError as error:
            return {"ok": False, "message": str(error), "games": []}
        if not self._success(result):
            return {
                "ok": False,
                "message": self._message(result, "游戏目录读取失败"),
                "games": [],
            }
        try:
            data = result.get("data")
            if isinstance(data, str):
                data = SaiboApi.decrypt_data(data, allow_list=True)
            if not isinstance(data, (dict, list)):
                raise ValueError("Unexpected game catalog")
        except ValueError:
            return {"ok": False, "message": "官方游戏目录响应解析失败，请稍后重试。", "games": []}
        games = []
        seen = set()
        for item in self._list_data(data):
            if not isinstance(item, dict):
                continue
            game_id = item.get("game_id")
            zone_id = item.get("game_zone_id")
            server_id = item.get("server_id")
            name = item.get("name") or item.get("game_name") or item.get("en_name")
            server_name = item.get("server_name") or item.get("alias_name") or ""
            if game_id in (None, "") or not isinstance(name, str) or not name.strip():
                continue
            key = (str(game_id), str(zone_id or ""), str(server_id or ""))
            if key in seen:
                continue
            seen.add(key)
            games.append({
                "game_id": key[0],
                "game_zone_id": key[1],
                "server_id": key[2],
                "name": name.strip()[:120],
                "server_name": str(server_name).strip()[:120],
            })
        return {
            "ok": True,
            "message": (
                f"官方游戏库返回 {len(games)} 个结果。"
                if games
                else "官方游戏库没有返回匹配结果。"
            ),
            "games": games,
        }

    async def select_game(self, game):
        if not isinstance(game, dict):
            raise ValueError("游戏选择无效")
        game_id = str(game.get("game_id") or "")[:32]
        name = str(game.get("name") or "").strip()[:120]
        if not game_id or not name:
            raise ValueError("游戏选择不完整")
        self.state["selected_game"] = {"game_id": game_id, "name": name}
        zone_id = str(game.get("game_zone_id") or "")[:32]
        server_id = str(game.get("server_id") or "")[:32]
        server_name = str(game.get("server_name") or "").strip()[:120]
        if zone_id:
            self.state["selected_zone"] = {
                "game_zone_id": zone_id,
                "server_id": server_id,
                "name": server_name or "默认区服",
            }
        else:
            self.state.pop("selected_zone", None)
        self.state.pop("selected_node", None)
        self._save()
        return {"ok": True, "message": f"已选择 {name}。", "account": await self.get_account()}

    async def clear_game_selection(self):
        self.state.pop("selected_game", None)
        self.state.pop("selected_zone", None)
        self.state.pop("selected_node", None)
        self._save()
        return {"ok": True, "message": "已清除游戏和节点选择。", "account": await self.get_account()}

    async def get_nodes(self):
        token = self._token()
        selected_zone = self.state.get("selected_zone")
        if not isinstance(selected_zone, dict):
            return {"ok": False, "message": "请先选择游戏区服。", "nodes": []}
        zone_id = str(selected_zone.get("game_zone_id") or "")
        server_id = str(selected_zone.get("server_id") or "")
        if not re.fullmatch(r"[0-9]{1,16}", zone_id) or not re.fullmatch(r"[0-9]{1,16}", server_id):
            return {"ok": False, "message": "当前区服缺少有效的线路参数，请重新选择区服。", "nodes": []}

        try:
            info_result = await self._api(
                "/papi/game/getNewGameAcceInfo",
                {"game_zone_id": zone_id, "is_speed": "1", "token": token},
            )
        except RuntimeError as error:
            return {"ok": False, "message": str(error), "nodes": []}
        try:
            info = self._data(info_result)
        except ValueError:
            info = {}
        if not self._success(info_result) or not info:
            return {
                "ok": False,
                "message": self._message(info_result, "游戏加速配置读取失败"),
                "nodes": [],
            }

        modes = [item for item in str(info.get("modes") or "").split(",") if item.isdigit()]
        mode = "1" if "1" in modes else modes[0] if modes else "1"
        try:
            lines_result = await self._api(
                "/papi/server/getNewLines",
                {
                    "game_zone_id": zone_id,
                    "is_lowconf": "0",
                    "is_packetcapture": "0",
                    "is_vmachine": "0",
                    "mode": mode,
                    "ping_info": "0",
                    "server_id": server_id,
                    "token": token,
                },
            )
        except RuntimeError as error:
            return {"ok": False, "message": str(error), "nodes": []}
        try:
            lines_data = self._data(lines_result)
        except ValueError:
            lines_data = {}
        if not self._success(lines_result):
            return {
                "ok": False,
                "message": self._message(lines_result, "节点列表读取失败"),
                "nodes": [],
            }
        raw_lines = lines_data.get("line_list") if isinstance(lines_data, dict) else None
        if not isinstance(raw_lines, list):
            raw_lines = []
        nodes = []
        seen = set()
        for line in raw_lines:
            if not isinstance(line, dict):
                continue
            line_id = str(line.get("line_id") or "")
            if not re.fullmatch(r"[0-9]{1,16}", line_id) or line_id in seen:
                continue
            seen.add(line_id)
            name = str(line.get("name") or f"线路 {line_id}").strip()[:120]
            ping_value = line.get("line_ping")
            if ping_value in (None, ""):
                ping_value = line.get("ping")
            try:
                ping = int(ping_value)
            except (TypeError, ValueError):
                ping = None
            if ping is not None and (ping < 0 or ping > 60000):
                ping = None
            nodes.append({
                "line_id": line_id,
                "name": name,
                "area_id": str(line.get("area_id") or "")[:32],
                "ping": ping,
                "is_default": line.get("is_default") in (True, 1, "1", "true"),
                "protocol_type": str(line.get("protocol_type") or "")[:32],
            })
        nodes.sort(key=lambda node: (not node["is_default"], node["ping"] is None, node["ping"] or 0, node["name"]))
        return {
            "ok": True,
            "message": f"读取到 {len(nodes)} 个可用节点，请选择线路。" if nodes else "官方接口没有返回可用节点。",
            "nodes": nodes,
        }

    async def select_node(self, node):
        self._token()
        if not isinstance(self.state.get("selected_zone"), dict):
            raise ValueError("请先选择游戏区服")
        if not isinstance(node, dict):
            raise ValueError("节点选择无效")
        line_id = str(node.get("line_id") or "")
        name = str(node.get("name") or "").strip()[:120]
        if not re.fullmatch(r"[0-9]{1,16}", line_id) or not name:
            raise ValueError("节点选择不完整")
        selected = {"line_id": line_id, "name": name}
        ping = node.get("ping")
        if type(ping) is int and 0 <= ping <= 60000:
            selected["ping"] = ping
        protocol_type = str(node.get("protocol_type") or "")[:32]
        if protocol_type:
            selected["protocol_type"] = protocol_type
        self.state["selected_node"] = selected
        self._save()
        return {"ok": True, "message": f"已选择节点 {name}。", "account": await self.get_account()}

    async def configure_test_ss(self, server, port, method, password, name="标准 Shadowsocks 测试线路"):
        self._token()
        if self.tunnel.running():
            return {"ok": False, "message": "请先停止当前加速。", "account": await self.get_account()}
        server = str(server or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9.-]{1,253}|[0-9A-Fa-f:]{2,45}", server):
            raise ValueError("SS 服务器地址无效")
        try:
            port = int(port)
        except (TypeError, ValueError) as error:
            raise ValueError("SS 端口无效") from error
        method = str(method or "").strip().lower()
        password = str(password or "")
        if not 1 <= port <= 65535:
            raise ValueError("SS 端口无效")
        if method not in SUPPORTED_SS_METHODS:
            raise ValueError(f"暂不支持 SS 加密方法：{method[:80]}")
        if not password or len(password) > 1024:
            raise ValueError("SS 密码无效")
        name = str(name or "标准 Shadowsocks 测试线路").strip()[:120]
        self.test_ss_line = {
            "server": server,
            "server_port": port,
            "method": method,
            "password": password,
            "name": name or "标准 Shadowsocks 测试线路",
        }
        self.state["selected_node"] = {
            "line_id": "test-ss",
            "name": self.test_ss_line["name"],
            "protocol_type": "shadowsocks",
        }
        self._save()
        return {
            "ok": True,
            "message": "标准 Shadowsocks 测试线路已载入内存，密码不会写入设置或返回前端。",
            "account": await self.get_account(),
        }

    async def configure_test_ss_uri(self, uri):
        line = parse_ss_uri(uri)
        return await self.configure_test_ss(
            line["server"],
            line["server_port"],
            line["method"],
            line["password"],
            line["name"],
        )

    async def clear_test_ss(self):
        if self.tunnel.running():
            return {"ok": False, "message": "请先停止当前加速。", "account": await self.get_account()}
        self.test_ss_line = None
        selected = self.state.get("selected_node")
        if isinstance(selected, dict) and selected.get("line_id") == "test-ss":
            self.state.pop("selected_node", None)
            self._save()
        return {"ok": True, "message": "测试线路已从内存清除。", "account": await self.get_account()}

    async def set_time_paused(self, paused):
        if type(paused) is not bool:
            raise ValueError("暂停状态无效")
        token = self._token()
        if self.state.get("membership_status") != "available" or type(self.state.get("time_paused")) is not bool:
            return {
                "ok": False,
                "message": "会员状态尚未可靠读取，未执行暂停或恢复操作。请先刷新账号状态。",
                "account": await self.get_account(),
            }
        try:
            result = await self._api(
                "/papi/product/trigger", {"action": "stop" if paused else "open", "token": token}
            )
        except RuntimeError as error:
            return {"ok": False, "message": str(error), "account": await self.get_account()}
        if not self._success(result):
            return {
                "ok": False,
                "message": self._message(result, "时长状态切换失败"),
                "account": await self.get_account(),
            }
        self.state["time_paused"] = paused
        self._save()
        return {
            "ok": True,
            "message": "会员时长已暂停。" if paused else "会员时长已恢复。",
            "account": await self.get_account(),
        }

    async def set_acceleration(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("加速状态无效")
        self._token()
        if not enabled:
            if not self.tunnel.running():
                return {"ok": True, "message": "当前未启用加速。", "account": await self.get_account()}
            await self.tunnel.stop()
            return {"ok": True, "message": "加速已停止。", "account": await self.get_account()}
        if self.test_ss_line is not None:
            try:
                await self.tunnel.start(self.test_ss_line)
            except RuntimeError as error:
                return {"ok": False, "message": str(error), "account": await self.get_account()}
            return {
                "ok": True,
                "message": "标准 Shadowsocks TUN 已建立，TCP/UDP 流量已交由 sing-box 转发。",
                "account": await self.get_account(),
            }
        selected_game = self.state.get("selected_game")
        selected_zone = self.state.get("selected_zone")
        selected_node = self.state.get("selected_node")
        if not selected_game:
            message = "请先选择要加速的游戏。"
        elif not selected_zone:
            message = "请先选择游戏区服。"
        elif not selected_node:
            message = "请先选择加速节点。官方接口尚未返回 SteamOS 可用线路。"
        else:
            message = "尚未取得可用于 SteamOS 的完整隧道配置，未启动加速。"
        # Do not claim success until a Linux tunnel has actually been created.
        return {
            "ok": False,
            "message": message,
            "account": await self.get_account(),
        }

    async def logout(self):
        if self.tunnel.running():
            return {"ok": False, "message": "请先停止加速再退出登录。", "account": await self.get_account()}
        self.state = {"client_uuid": self.api.client_uuid}
        self.api.user_id = "0"
        self._save()
        return {"ok": True, "message": "已退出登录。", "account": await self.get_account()}

    async def _unload(self):
        await self.tunnel.stop()
        self.test_ss_line = None
