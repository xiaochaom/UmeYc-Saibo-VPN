"""Decky backend for the experimental Saibo account integration."""

import hashlib
import asyncio
import base64
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import struct
import time
import uuid
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urljoin, urlparse
from urllib.request import Request, urlopen

import decky


API_SERVERS = (
    "https://api6.new.fnjiasu.com.cn",
    "https://api7.new.fnjiasu.com.cn",
)
# These values and endpoint paths were recovered from the supplied Saibo
# Windows installer and verified against the live QR-login endpoint.
SIGNING_KEY = "Vldd78plZWqAqSpH"
CLIENT_VERSION = "538"
REQUEST_TIMEOUT = 12
QR_SESSION_SECONDS = 300
SYSTEM_CA_FILE = "/etc/ssl/cert.pem"
WECHAT_QR_HOST = "open.weixin.qq.com"
WECHAT_LONG_POLL_HOST = "long.open.weixin.qq.com"
WECHAT_QR_PATH = "/connect/qrcode/"
WECHAT_LONG_POLL_PATH = "/connect/l/qrconnect"
SAIBO_WECHAT_CALLBACK_HOST = "www.saibo.com"
SAIBO_WECHAT_CALLBACK_PATH = "/nwxbind.html"


class SaiboApi:
    def __init__(self, client_uuid, user_id="0"):
        self.client_uuid = client_uuid
        self.user_id = str(user_id or "0")
        self.ssl_context = ssl.create_default_context(
            cafile=SYSTEM_CA_FILE if Path(SYSTEM_CA_FILE).is_file() else None
        )

    @staticmethod
    def decrypt_data(value):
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
        if len(plaintext) >= 11 and plaintext[:10].isdigit() and plaintext[10:11] == b"{":
            plaintext = plaintext[10:]
        try:
            result = json.loads(plaintext.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("Invalid decrypted API JSON") from error
        if not isinstance(result, dict):
            raise ValueError("Unexpected decrypted API response")
        return result

    def fetch_wechat_qr(self, page_url):
        parsed_page = urlparse(page_url)
        if parsed_page.scheme != "https" or parsed_page.hostname != WECHAT_QR_HOST:
            raise ValueError("Invalid WeChat login page URL")
        page_request = Request(page_url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urlopen(
                page_request, timeout=REQUEST_TIMEOUT, context=self.ssl_context
            ) as response:
                page = response.read(1024 * 1024).decode("utf-8", "replace")
        except (HTTPError, URLError, TimeoutError, OSError) as error:
            raise RuntimeError("无法读取微信登录页面") from error

        image_source = None
        for tag in re.findall(r"<img\b[^>]*>", page, re.IGNORECASE):
            attributes = {
                name.lower(): value
                for name, _quote, value in re.findall(
                    r'''([\w:-]+)\s*=\s*(["'])(.*?)\2''', tag, re.DOTALL
                )
            }
            if "js_qrcode_img" in attributes.get("class", "").split():
                image_source = attributes.get("src")
                if image_source:
                    break
        if not image_source:
            raise ValueError("WeChat QR image was not found")
        image_url = urljoin(page_url, image_source)
        parsed_image = urlparse(image_url)
        if (
            parsed_image.scheme != "https"
            or parsed_image.hostname != WECHAT_QR_HOST
            or not parsed_image.path.startswith(WECHAT_QR_PATH)
        ):
            raise ValueError("Unexpected WeChat QR image URL")

        image_request = Request(
            image_url,
            headers={"User-Agent": "Mozilla/5.0", "Referer": page_url},
        )
        try:
            with urlopen(
                image_request, timeout=REQUEST_TIMEOUT, context=self.ssl_context
            ) as response:
                content_type = response.headers.get_content_type()
                image = response.read(512 * 1024)
        except (HTTPError, URLError, TimeoutError, OSError) as error:
            raise RuntimeError("无法下载微信登录二维码") from error
        if content_type not in ("image/png", "image/jpeg") or not image:
            raise ValueError("Unexpected WeChat QR image response")
        wechat_uuid = parsed_image.path.removeprefix(WECHAT_QR_PATH)
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", wechat_uuid):
            raise ValueError("Invalid WeChat QR session")
        page_query = parse_qs(parsed_page.query)
        callback_values = page_query.get("redirect_uri", [])
        if len(callback_values) != 1:
            raise ValueError("Missing WeChat callback URL")
        callback_url = callback_values[0]
        parsed_callback = urlparse(callback_url)
        if (
            parsed_callback.scheme != "https"
            or parsed_callback.hostname != SAIBO_WECHAT_CALLBACK_HOST
            or parsed_callback.path != SAIBO_WECHAT_CALLBACK_PATH
        ):
            raise ValueError("Unexpected WeChat callback URL")
        return {
            "image": f"data:{content_type};base64,{base64.b64encode(image).decode('ascii')}",
            "wechat_uuid": wechat_uuid,
            "callback_url": callback_url,
        }

    def poll_wechat_login(self, wechat_uuid, callback_url, state, last=None):
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", wechat_uuid):
            raise ValueError("Invalid WeChat QR session")
        parsed_callback = urlparse(callback_url)
        if (
            parsed_callback.scheme != "https"
            or parsed_callback.hostname != SAIBO_WECHAT_CALLBACK_HOST
            or parsed_callback.path != SAIBO_WECHAT_CALLBACK_PATH
        ):
            raise ValueError("Unexpected WeChat callback URL")
        query = {"uuid": wechat_uuid}
        if last in (404, "404"):
            query["last"] = "404"
        poll_url = f"https://{WECHAT_LONG_POLL_HOST}{WECHAT_LONG_POLL_PATH}?{urlencode(query)}"
        request = Request(
            poll_url,
            headers={"User-Agent": "Mozilla/5.0", "Referer": "https://open.weixin.qq.com/"},
        )
        try:
            with urlopen(request, timeout=35, context=self.ssl_context) as response:
                body = response.read(16 * 1024).decode("utf-8", "replace")
        except (HTTPError, URLError, TimeoutError, OSError) as error:
            raise RuntimeError("微信扫码状态查询失败") from error
        status_match = re.search(r"wx_errcode\s*=\s*(\d+)", body)
        code_match = re.search(r"wx_code\s*=\s*['\"]([^'\"]*)['\"]", body)
        if not status_match:
            raise ValueError("Unexpected WeChat login status")
        status = int(status_match.group(1))
        if status != 405:
            return status
        code = code_match.group(1) if code_match else ""
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,512}", code):
            raise ValueError("Invalid WeChat authorization code")
        callback_query = parse_qs(parsed_callback.query, keep_blank_values=True)
        callback_query["code"] = [code]
        callback_query["state"] = [state]
        callback_fields = []
        for key, values in callback_query.items():
            callback_fields.extend((key, value) for value in values)
        final_callback = parsed_callback._replace(query=urlencode(callback_fields, doseq=True)).geturl()
        callback_request = Request(
            final_callback,
            headers={"User-Agent": "Mozilla/5.0", "Referer": "https://open.weixin.qq.com/"},
        )
        try:
            with urlopen(callback_request, timeout=REQUEST_TIMEOUT, context=self.ssl_context) as response:
                response.read(256 * 1024)
        except (HTTPError, URLError, TimeoutError, OSError) as error:
            raise RuntimeError("赛博微信登录回调失败") from error
        return status

    def request(self, path, fields):
        last_error = None
        for base in API_SERVERS:
            payload = dict(fields)
            authenticated = bool(payload.get("token"))
            payload["ts"] = str(int(time.time()))
            canonical = urlencode(sorted(payload.items()))
            payload["sign"] = hashlib.md5((canonical + SIGNING_KEY).encode()).hexdigest()
            request = Request(
                f"{base}{path}",
                data=urlencode(payload).encode(),
                headers={
                    "Accept": "application/json",
                    "Userid": self.user_id if authenticated else "0",
                    "Clientuuid": self.client_uuid,
                    "Version": CLIENT_VERSION,
                    "Channel": "0",
                    "Systype": "0" if authenticated else "3",
                    "Yychannelid": "0",
                    "Yychannelsign": "0",
                    "Apihost": base.removeprefix("https://"),
                    "Lang": "zh-CN",
                    "Computer": "SteamDeck",
                    "Outerip": "0.0.0.0",
                    "Innerip": "0.0.0.0",
                    "Clientapp": "0",
                    "Clienttype": "0",
                    "Content-Type": "application/x-www-form-urlencoded",
                    "User-Agent": "Mozilla/5.0 (compatible; MSIE 9.0; Windows NT 6.1; WOW64; Trident/5.0)",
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
        raise RuntimeError("无法连接赛博账号服务器") from last_error


class Plugin:
    async def _main(self):
        self.settings_path = Path(decky.DECKY_PLUGIN_SETTINGS_DIR) / "settings.json"
        try:
            state = json.loads(self.settings_path.read_text(encoding="utf-8"))
            self.state = state if isinstance(state, dict) else {}
        except (OSError, ValueError):
            self.state = {}
        client_uuid = self.state.get("client_uuid")
        if not isinstance(client_uuid, str) or not client_uuid:
            client_uuid = str(uuid.uuid4())
            self.state["client_uuid"] = client_uuid
            self._save()
        self.api = SaiboApi(client_uuid, self.state.get("account", "0"))
        self.qr_sessions = {}
        self.qr_tasks = {}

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
        account = self.state.get("account", "")
        token = self.state.get("token", "")
        return {
            "logged_in": bool(token),
            "account": account if token else "",
            "time_paused": self.state.get("time_paused") if token else None,
            "membership_status": self.state.get("membership_status", "unknown") if token else "unknown",
            "remaining_seconds": self.state.get("remaining_seconds") if token else None,
            "membership_end_time": self.state.get("membership_end_time") if token else None,
            "accelerating": self.state.get("accelerating") is True if token else False,
            "selected_game": self.state.get("selected_game") if token else None,
            "selected_zone": self.state.get("selected_zone") if token else None,
            "selected_node": self.state.get("selected_node") if token else None,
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

    async def _api(self, path, fields):
        try:
            return await asyncio.to_thread(self.api.request, path, fields)
        except RuntimeError as error:
            raise RuntimeError(str(error)) from error

    async def _exchange_qr_credential(self, member_id, objects):
        result = await self._api(
            "/papi/member/wxScanLogin",
            {"member_id": str(member_id), "objects": str(objects)},
        )
        try:
            data = self._data(result)
        except ValueError as error:
            raise RuntimeError("扫码登录凭据解析失败") from error
        token = data.get("token")
        exchanged_member_id = data.get("member_id") or member_id
        if not self._success(result) or not isinstance(token, str) or not token:
            raise RuntimeError(self._message(result, "扫码登录凭据交换失败"))
        return str(exchanged_member_id), token

    async def complete_pending_qr_login(self):
        """Upgrade the short-lived QR result stored by v0.2.7 without another scan."""
        if self.state.get("credential_source") == "token":
            return {"ok": True, "message": "登录凭据已经生效。", "account": await self.get_account()}
        member_id = self.state.get("account")
        objects = self.state.get("token")
        if not all(isinstance(value, str) and value for value in (member_id, objects)):
            return {"ok": False, "message": "没有可迁移的扫码登录状态。", "account": await self.get_account()}
        try:
            account, token = await self._exchange_qr_credential(member_id, objects)
        except RuntimeError as error:
            return {"ok": False, "message": str(error), "account": await self.get_account()}
        self.state.update({
            "account": account,
            "token": token,
            "credential_source": "token",
            "accelerating": False,
        })
        self.api.user_id = account
        self._save()
        return await self.refresh_account()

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
        keywords = keywords.strip()[:80]
        anonymous_api = SaiboApi(self.api.client_uuid, "0")
        if keywords:
            path = "/papi/game/newSearchGameList"
            fields = {"keywords": keywords}
        else:
            path = "/papi/game/getNewGameList"
            fields = {"game_tag": "0", "page_index": "1", "page_size": "100"}
        try:
            result = await asyncio.to_thread(anonymous_api.request, path, fields)
        except RuntimeError as error:
            return {"ok": False, "message": str(error), "games": []}
        if not self._success(result):
            return {
                "ok": False,
                "message": self._message(result, "游戏目录读取失败"),
                "games": [],
            }
        try:
            data = self._data(result)
        except ValueError:
            data = {}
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
            "message": "游戏目录已刷新。" if games else "官方接口当前没有返回可选游戏。",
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
            if self.state.get("accelerating") is not True:
                return {"ok": True, "message": "当前未启用加速。", "account": await self.get_account()}
            self.state["accelerating"] = False
            self._save()
            return {"ok": True, "message": "加速已停止。", "account": await self.get_account()}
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

    async def start_qr_login(self):
        await self._clear_qr_sessions()
        session_id = secrets.token_urlsafe(24)
        serial = secrets.token_hex(16)
        try:
            result = await self._api("/papi/member/getWxlogin", {"sn": serial})
        except RuntimeError as error:
            return {"ok": False, "message": str(error)}
        try:
            data = self._data(result)
        except ValueError:
            return {"ok": False, "message": "二维码响应解密失败，请更新插件后重试。"}
        url = data.get("qrcode_url")
        if not self._success(result) or not isinstance(url, str) or not url.startswith(("https://", "http://")):
            return {"ok": False, "message": self._message(result, "二维码获取失败")}
        try:
            qr = await asyncio.to_thread(self.api.fetch_wechat_qr, url)
        except (RuntimeError, ValueError):
            return {"ok": False, "message": "微信登录二维码解析失败，请刷新后重试。"}
        self.qr_sessions[session_id] = {
            "serial": serial,
            "wechat_uuid": qr["wechat_uuid"],
            "callback_url": qr["callback_url"],
            "expires": time.monotonic() + QR_SESSION_SECONDS,
        }
        return {
            "ok": True, "message": "请使用微信扫描二维码。",
            "session_id": session_id, "image": qr["image"],
        }

    async def _drive_wechat_login(self, session_id):
        last = None
        try:
            while True:
                session = self.qr_sessions.get(session_id)
                if not session or time.monotonic() >= session["expires"]:
                    return
                wechat_uuid = session.get("wechat_uuid")
                callback_url = session.get("callback_url")
                serial = session.get("serial")
                if not all(isinstance(value, str) and value for value in (
                    wechat_uuid, callback_url, serial
                )):
                    return
                status = await asyncio.to_thread(
                    self.api.poll_wechat_login,
                    wechat_uuid,
                    callback_url,
                    serial,
                    last,
                )
                if status == 405:
                    return
                if status == 404:
                    last = 404
                elif status not in (408, 403):
                    return
        except (RuntimeError, ValueError, asyncio.CancelledError):
            return
        finally:
            self.qr_tasks.pop(session_id, None)

    async def get_qr_login_status(self, session_id):
        session = self.qr_sessions.get(session_id)
        if not session or time.monotonic() >= session["expires"]:
            self.qr_sessions.pop(session_id, None)
            return {"ok": False, "status": "expired", "message": "二维码已过期，请刷新。"}
        task = self.qr_tasks.get(session_id)
        if task is None or task.done():
            self.qr_tasks[session_id] = asyncio.create_task(self._drive_wechat_login(session_id))
        try:
            result = await self._api("/papi/member/queryWxlogin", {"sn": session["serial"]})
        except RuntimeError as error:
            return {"ok": False, "status": "error", "message": str(error)}
        try:
            data = self._data(result)
        except ValueError:
            return {"ok": False, "status": "error", "message": "扫码状态响应解密失败。"}
        if not self._success(result):
            return {
                "ok": False,
                "status": "error",
                "message": self._message(result, "扫码状态查询失败"),
            }

        login_status = data.get("login_status")
        if login_status in (2, "2"):
            member_id = data.get("member_id")
            objects = data.get("objects")
            if member_id in (None, "") or not isinstance(objects, str) or not objects:
                return {
                    "ok": False,
                    "status": "error",
                    "message": "扫码登录成功，但服务器未返回完整账号凭据。请刷新二维码重试。",
                }
            try:
                account, token = await self._exchange_qr_credential(member_id, objects)
            except RuntimeError as error:
                return {"ok": False, "status": "error", "message": str(error)}
            self.state = {
                "client_uuid": self.api.client_uuid,
                "account": account,
                "token": token,
                "credential_source": "token",
                "accelerating": False,
            }
            self.api.user_id = account
            self._save()
            self.qr_sessions.pop(session_id, None)
            refreshed = await self.refresh_account()
            return {
                "ok": True, "status": "logged_in", "message": "扫码登录成功。",
                "account": refreshed.get("account", await self.get_account()),
            }
        if login_status in (1, "1"):
            return {"ok": True, "status": "scanned", "message": "已扫码，请在手机上确认登录。"}
        if login_status in (3, "3"):
            return {
                "ok": True,
                "status": "scanned",
                "message": "微信授权已完成，正在等待赛博账号确认。",
            }
        return {"ok": True, "status": "waiting", "message": "等待扫码登录。"}

    async def cancel_qr_login(self, session_id):
        self.qr_sessions.pop(session_id, None)
        task = self.qr_tasks.pop(session_id, None)
        if task:
            task.cancel()

    async def _clear_qr_sessions(self):
        now = time.monotonic()
        expired = [
            key for key, value in self.qr_sessions.items() if value["expires"] <= now
        ]
        for key in expired:
            task = self.qr_tasks.pop(key, None)
            if task:
                task.cancel()
        self.qr_sessions = {
            key: value for key, value in self.qr_sessions.items() if value["expires"] > now
        }

    async def logout(self):
        if self.state.get("accelerating") is True:
            return {"ok": False, "message": "请先停止加速再退出登录。", "account": await self.get_account()}
        self.state = {"client_uuid": self.api.client_uuid}
        self.api.user_id = "0"
        self._save()
        return {"ok": True, "message": "已退出登录。", "account": await self.get_account()}

    async def _unload(self):
        for task in self.qr_tasks.values():
            task.cancel()
        self.qr_tasks.clear()
        self.qr_sessions.clear()
