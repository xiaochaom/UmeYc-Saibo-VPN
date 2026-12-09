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
        return {"logged_in": bool(token), "account": account if token else ""}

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
        if result.get("code") in (0, 200, "0", "200"):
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
        if result.get("code") in (0, 200, "0", "200") and isinstance(token, str) and token:
            self.state = {"account": phone.strip(), "token": token}
            self._save()
            return {"ok": True, "message": "登录成功。", "account": await self.get_account()}
        return {"ok": False, "message": str(result.get("message") or "登录未成功")[:240]}

    async def logout(self):
        self.state = {}
        self._save()
        return {"ok": True, "message": "已退出登录。", "account": await self.get_account()}

    async def _unload(self):
        return None
