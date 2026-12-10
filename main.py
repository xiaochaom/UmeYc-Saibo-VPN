"""Decky backend for the experimental Saibo account integration."""

import hashlib
import asyncio
import base64
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import secrets
import ssl
import struct
import time
import uuid
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlparse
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
WECHAT_QR_PATH = "/connect/qrcode/"


class WechatQrParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.source = None

    def handle_starttag(self, tag, attrs):
        if self.source or tag.lower() != "img":
            return
        attributes = dict(attrs)
        classes = set(attributes.get("class", "").split())
        if "js_qrcode_img" in classes and attributes.get("src"):
            self.source = attributes["src"]


class SaiboApi:
    def __init__(self, client_uuid):
        self.client_uuid = client_uuid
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

    def fetch_wechat_qr_image(self, page_url):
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

        parser = WechatQrParser()
        parser.feed(page)
        if not parser.source:
            raise ValueError("WeChat QR image was not found")
        image_url = urljoin(page_url, parser.source)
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
        return f"data:{content_type};base64,{base64.b64encode(image).decode('ascii')}"

    def request(self, path, fields):
        last_error = None
        for base in API_SERVERS:
            payload = dict(fields)
            payload["ts"] = str(int(time.time()))
            canonical = urlencode(sorted(payload.items()))
            payload["sign"] = hashlib.md5((canonical + SIGNING_KEY).encode()).hexdigest()
            request = Request(
                f"{base}{path}",
                data=urlencode(payload).encode(),
                headers={
                    "Accept": "application/json",
                    "Userid": "0",
                    "Clientuuid": self.client_uuid,
                    "Version": CLIENT_VERSION,
                    "Channel": "0",
                    "Systype": "3",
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
        self.api = SaiboApi(client_uuid)
        self.qr_sessions = {}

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
            "accelerating": self.state.get("accelerating") is True if token else False,
        }

    @staticmethod
    def _success(result):
        return result.get("code") in (0, 200, 100100, "0", "200", "100100")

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
        if not self._success(result):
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
        self._save()
        return {"ok": True, "message": "账号状态已刷新。", "account": await self.get_account()}

    async def set_time_paused(self, paused):
        if type(paused) is not bool:
            raise ValueError("暂停状态无效")
        token = self._token()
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
        # Do not claim success until a Linux tunnel has actually been created.
        return {
            "ok": False,
            "message": "尚未取得可用于 SteamOS 的线路配置，未启动加速隧道。请先刷新账号状态并完成线路验证。",
            "account": await self.get_account(),
        }

    @staticmethod
    def _find_token(value):
        if isinstance(value, dict):
            token = value.get("token")
            if isinstance(token, str) and token:
                return token
            for child in value.values():
                found = Plugin._find_token(child)
                if found:
                    return found
        elif isinstance(value, list):
            for child in value:
                found = Plugin._find_token(child)
                if found:
                    return found
        return None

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
            image = await asyncio.to_thread(self.api.fetch_wechat_qr_image, url)
        except (RuntimeError, ValueError):
            return {"ok": False, "message": "微信登录二维码解析失败，请刷新后重试。"}
        self.qr_sessions[session_id] = {
            "serial": serial,
            "expires": time.monotonic() + QR_SESSION_SECONDS,
        }
        return {
            "ok": True, "message": "请使用微信扫描二维码。",
            "session_id": session_id, "image": image,
        }

    async def get_qr_login_status(self, session_id):
        session = self.qr_sessions.get(session_id)
        if not session or time.monotonic() >= session["expires"]:
            self.qr_sessions.pop(session_id, None)
            return {"ok": False, "status": "expired", "message": "二维码已过期，请刷新。"}
        try:
            result = await self._api("/papi/member/queryWxlogin", {"sn": session["serial"]})
        except RuntimeError as error:
            return {"ok": False, "status": "error", "message": str(error)}
        try:
            data = self._data(result)
        except ValueError:
            return {"ok": False, "status": "error", "message": "扫码状态响应解密失败。"}
        token = self._find_token(result)
        if not token and data.get("member_id"):
            exchange = {
                "member_id": str(data.get("member_id", "")),
                "objects": str(data.get("objects") or data.get("wx_openid") or ""),
            }
            try:
                exchanged = await self._api("/papi/member/wxScanLogin", exchange)
            except RuntimeError as error:
                return {"ok": False, "status": "error", "message": str(error)}
            try:
                exchanged_data = self._data(exchanged)
            except ValueError:
                exchanged_data = {}
            token = self._find_token(exchanged_data) or self._find_token(exchanged)
            if not token and not self._success(exchanged):
                return {"ok": False, "status": "error", "message": self._message(exchanged, "扫码登录失败")}
        if token:
            account = str(data.get("objects") or data.get("member_id") or "赛博账号")
            self.state = {
                "client_uuid": self.api.client_uuid,
                "account": account,
                "token": token,
                "accelerating": False,
            }
            self._save()
            self.qr_sessions.pop(session_id, None)
            refreshed = await self.refresh_account()
            return {
                "ok": True, "status": "logged_in", "message": "扫码登录成功。",
                "account": refreshed.get("account", await self.get_account()),
            }
        login_status = data.get("login_status")
        if login_status in (1, "1", "scanned", "confirmed"):
            return {"ok": True, "status": "scanned", "message": "已扫码，请在手机上确认登录。"}
        return {"ok": True, "status": "waiting", "message": "等待扫码登录。"}

    async def cancel_qr_login(self, session_id):
        self.qr_sessions.pop(session_id, None)

    async def _clear_qr_sessions(self):
        now = time.monotonic()
        self.qr_sessions = {
            key: value for key, value in self.qr_sessions.items() if value["expires"] > now
        }

    async def logout(self):
        if self.state.get("accelerating") is True:
            return {"ok": False, "message": "请先停止加速再退出登录。", "account": await self.get_account()}
        self.state = {"client_uuid": self.api.client_uuid}
        self._save()
        return {"ok": True, "message": "已退出登录。", "account": await self.get_account()}

    async def _unload(self):
        self.qr_sessions.clear()
