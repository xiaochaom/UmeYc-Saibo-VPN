"""Decky backend for the experimental Saibo account integration."""

import hashlib
import asyncio
import json
import os
from pathlib import Path
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import decky


API_SERVERS = (
    "https://api6.new.fnjiasu.com.cn",
    "https://api7.new.fnjiasu.com.cn",
)
# These values and endpoint paths were recovered from the supplied Saibo
# Windows installer. The request signing scheme still needs confirmation.
SIGNING_KEY = "Vldd78plZWqAqSpH"
CHANNEL = ""
REQUEST_TIMEOUT = 12
PHONE_PATTERN = re.compile(r"^[0-9+() -]{5,32}$")


class SaiboApi:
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
                    "Content-Type": "application/x-www-form-urlencoded",
                    "User-Agent": "Saibo/5.3.8 (SteamOS)",
                },
                method="POST",
            )
            try:
                with urlopen(request, timeout=REQUEST_TIMEOUT) as response:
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
        self.api = SaiboApi()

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
        return result.get("code") in (0, 200, "0", "200")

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
            raise RuntimeError(f"{error}。赛博接口签名规则尚未验证。") from error

    async def refresh_account(self):
        token = self._token()
        try:
            result = await self._api("/papi/member/getServerTime", {"token": token})
        except RuntimeError as error:
            return {"ok": False, "message": str(error), "account": await self.get_account()}
        data = result.get("data") if isinstance(result.get("data"), dict) else {}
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

    async def request_login_code(self, phone, area_code="86"):
        if not isinstance(phone, str) or not PHONE_PATTERN.fullmatch(phone.strip()):
            raise ValueError("请输入有效手机号")
        fields = {
            "areacode": str(area_code).strip().lstrip("+"),
            "channel": CHANNEL,
            "objects": phone.strip(),
            "type": "1",
        }
        try:
            result = await asyncio.to_thread(
                self.api.request, "/papi/member/sendCode", fields
            )
        except RuntimeError as error:
            return {"ok": False, "message": f"{error}。赛博接口签名规则尚未验证。"}
        if self._success(result):
            return {"ok": True, "message": "验证码请求已提交，请查看短信。"}
        return {"ok": False, "message": str(result.get("message") or "验证码请求未成功")[:240]}

    async def login(self, phone, area_code, mode, credential):
        if not isinstance(phone, str) or not PHONE_PATTERN.fullmatch(phone.strip()):
            raise ValueError("请输入有效手机号")
        if mode not in {"sms", "password"} or not isinstance(credential, str) or not credential:
            raise ValueError("请填写登录凭据")
        fields = {
            "areacode": str(area_code).strip().lstrip("+"),
            "channel": CHANNEL,
            "objects": phone.strip(),
            "type": "1" if mode == "sms" else "2",
        }
        fields["code" if mode == "sms" else "password"] = credential
        try:
            result = await asyncio.to_thread(
                self.api.request, "/papi/member/login", fields
            )
        except RuntimeError as error:
            return {"ok": False, "message": f"{error}。赛博接口签名规则尚未验证。"}
        data = result.get("data") if isinstance(result.get("data"), dict) else {}
        token = data.get("token")
        if self._success(result) and isinstance(token, str) and token:
            self.state = {"account": phone.strip(), "token": token, "accelerating": False}
            self._save()
            refreshed = await self.refresh_account()
            if refreshed["ok"]:
                return {"ok": True, "message": "登录成功。", "account": refreshed["account"]}
            return {"ok": True, "message": "登录成功，账号时长状态暂未读取。", "account": await self.get_account()}
        return {"ok": False, "message": str(result.get("message") or "登录未成功")[:240]}

    async def logout(self):
        if self.state.get("accelerating") is True:
            return {"ok": False, "message": "请先停止加速再退出登录。", "account": await self.get_account()}
        self.state = {}
        self._save()
        return {"ok": True, "message": "已退出登录。", "account": await self.get_account()}

    async def _unload(self):
        return None
