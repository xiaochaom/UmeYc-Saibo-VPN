"""Decky controller for the installed SteamOS Saibo daemon."""
import asyncio
import contextlib
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time

import decky


class ServiceError(Exception):
    pass


def rpc(method, **params):
    request = json.dumps({"id": 1, "method": method, "params": params}) + "\n"
    try:
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(2 if method == "user.duration" else 18)
            sock.connect("/run/acceld.sock")
            sock.sendall(request.encode())
            with sock.makefile("rb") as reader:
                response = json.loads(reader.readline(4 * 1024 * 1024))
    except (ValueError, OSError) as exc:
        raise ServiceError("无法连接赛博后台，请检查 acceld 服务") from exc
    if response.get("error"):
        error = response["error"]
        if error.get("code") == "E_AUTH":
            raise ServiceError("赛博登录已失效，请重新登录")
        raise ServiceError(str(error.get("message") or "赛博请求失败")[:160])
    result = response.get("result")
    if not isinstance(result, dict):
        raise ServiceError("赛博后台返回格式异常")
    return result


def catalog():
    games = []
    seen = set()
    for page in range(1, 51):
        data = rpc("game.list", page_index=page, page_size=100)
        rows = data.get("games", [])
        before = len(games)
        for row in rows:
            game = {k: str(row.get(k) or "") for k in (
                "game_id", "game_zone_id", "server_id", "name", "server_name", "en_name")}
            key = (game["game_id"], game["game_zone_id"], game["server_id"])
            if all(key) and key not in seen:
                games.append(game)
                seen.add(key)
        if len(rows) < 100 or len(games) == before:
            break
    return games


def ids(game):
    return {k: game[k] for k in ("game_id", "game_zone_id", "server_id")}


def lines(game):
    data = rpc("line.list", **ids(game))
    options = [{k: row.get(k) for k in ("line_id", "name", "is_default", "ping")}
               for row in data.get("lines", []) if row.get("line_id")]
    if not options:
        raise ServiceError("该区服暂无可用线路")
    return str(data["mode"]), options


def conflicting_tunnel():
    return any(Path("/sys/class/net", name).exists() for name in ("Meta", "clash0", "saibo0"))


def stopped_by_user(started):
    # acceld 1.0.2 exposes the stop reason in its journal, not accel.status.
    if not started:
        return False
    try:
        result = subprocess.run([
            "/usr/bin/journalctl", "-b", "-u", "acceld.service", "-q", "--no-pager",
            "--since", f"@{started:.6f}", "-n", "1", "-o", "cat", "-g", "停止加速.*user_stop",
        ], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=1)
        return b"user_stop" in result.stdout
    except (OSError, subprocess.TimeoutExpired):
        return False


def steam_game(game):
    return game["name"].lower() == "steam" or game["game_id"] == "1199"


def read_duration():
    data = rpc("user.duration")
    values = [data.get("vip_lefttime_stamp"), data.get("lefttime_stamp")]
    if any(not str(value).isdigit() for value in values):
        raise ServiceError("赛博返回的时长不完整")
    return dict(pausable=int(values[0]), fixed=int(values[1]), updated=int(time.time()))


class Controller:
    def __init__(self, folder):
        self.path = Path(folder) / "profiles.json"
        boot_id = Path("/proc/sys/kernel/random/boot_id")
        self.boot = boot_id.read_text().strip() if boot_id.exists() else "local"
        self.profiles = {}
        self.recent = []
        self.manual = None
        self.manual_seen = False
        self.owner = None
        self.steam = False
        self.running = []
        self.pending = {}
        self.paused = set()
        self.last_failure = None
        self.retry_at = 0
        self.notice = ""
        self.pause_on_lock = False
        self.auto_recover = True
        self.recovering = None
        self.locked = False
        self.sleeping = False
        self.resume_after = 0
        self.balance = None
        self.balance_error = False
        self.last_stop = None
        self.external_pid = None
        if self.path.exists():
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            self.profiles = saved["profiles"]
            self.recent = [k for k in saved.get("recent", []) if k in self.profiles and k != "steam"]
            self.pause_on_lock = saved.get("pause_on_lock", self.pause_on_lock)
            self.auto_recover = saved.get("auto_recover", self.auto_recover)
            if saved.get("boot") == self.boot:
                self.owner = saved.get("owner")
                if self.owner and self.owner.get("manual"):
                    self.manual = self.owner["key"]
                    self.manual_seen = self.owner.get("seen", False)
                self.steam = bool(saved.get("steam") and "steam" in self.profiles and (
                    saved.get("resume_steam") or (self.owner and self.owner["key"] == "steam")))
                self.paused = set(saved.get("paused", []))

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        state = dict(profiles=self.profiles, recent=self.recent, steam=self.steam, owner=self.owner, boot=self.boot,
                     pause_on_lock=self.pause_on_lock, auto_recover=self.auto_recover, paused=sorted(self.paused),
                     resume_steam=self.steam and self.blocked())
        with tempfile.NamedTemporaryFile(dir=self.path.parent, mode="w", encoding="utf-8", delete=False) as f:
            json.dump(state, f, ensure_ascii=False)
        os.replace(f.name, self.path)

    def configure(self, key, profile):
        if key == "steam" and self.game_active():
            raise ServiceError("游戏加速已包含 Steam，请在游戏加速结束后操作")
        if key != "steam" and not (key.isdigit() and 0 < int(key) <= 0xffffffff):
            raise ServiceError("请选择本地游戏")
        if profile is None:
            if key == "steam":
                self.steam = False
            self.profiles.pop(key, None)
            if key in self.recent:
                self.recent.remove(key)
            if self.manual == key:
                self.clear_manual()
        else:
            game = profile["game"]
            if steam_game(game) != (key == "steam") or not all(ids(game).values()):
                raise ServiceError("请选择对应的赛博游戏和区服")
            self.profiles[key] = {
                "name": str(profile["name"])[:128],
                "game": {k: str(game[k])[:128] for k in (
                    "game_id", "game_zone_id", "server_id", "name", "server_name", "en_name")},
                "line_id": str(profile.get("line_id") or ""),
                "line_name": str(profile.get("line_name") or "")[:100],
                "enabled": bool(profile.get("enabled", True)),
            }
        if profile is None or (not self.profiles[key]["enabled"] and self.manual != key):
            self.paused.discard(key)
            if self.recovering == key:
                self.cancel_recovery()
        self.save()

    def clear_manual(self):
        if self.owner and self.owner["key"] == self.manual:
            self.owner["manual"] = False
        self.manual = None
        self.manual_seen = False

    def observe(self, running, launch=None):
        now = time.monotonic()
        live = list(dict.fromkeys(str(i) for i in running if i))
        self.pending = {k: until for k, until in self.pending.items() if until > now and k not in live}
        if launch and launch not in live and self.profiles.get(launch, {}).get("enabled"):
            self.pending[launch] = now + 45
        self.running = live + list(self.pending)
        # Pre-acceleration has no launch timeout. Only an observed game can exit.
        if self.manual in live and not self.manual_seen:
            self.manual_seen = True
            if self.owner and self.owner["key"] == self.manual:
                self.owner["seen"] = True
                self.save()
        if self.manual_seen and self.manual not in live and not self.blocked():
            self.clear_manual()
        if self.recovering and self.recovering not in self.running:
            self.cancel_recovery()
        if not self.blocked() and self.paused.difference(self.running):
            self.paused.intersection_update(self.running)
            self.save()

    def blocked(self):
        return self.pause_on_lock and (self.locked or self.sleeping or time.monotonic() < self.resume_after)

    def screen_changed(self, locked):
        if self.locked != locked:
            self.locked = locked
            if not self.recovering:
                self.retry_at = 0
            if not locked:
                self.resume_after = max(self.resume_after, time.monotonic() + 1)

    def refresh_balance(self):
        try:
            self.balance = read_duration()
            self.balance_error = False
            return self.balance
        except ServiceError:
            self.balance_error = True
            return None

    def finish_session(self):
        previous = self.owner
        self.owner = None
        self.save()
        before = previous.get("initial_seconds")
        # A switch can start a different tunnel before the UI reads this receipt.
        after = self.refresh_balance()
        self.last_stop = dict(pid=previous["pid"], seconds=None, locked=self.blocked(), balance=after)
        if after is None and self.blocked() and before is not None:
            self.last_stop["pending"] = before
        if before is not None and after and before >= after["pausable"]:
            self.last_stop["seconds"] = before - after["pausable"]

    def desired(self):
        if self.manual and self.manual in self.profiles:
            return self.manual
        games = [k for k in self.running if self.profiles.get(k, {}).get("enabled") and k not in self.paused]
        if games:
            if self.owner and self.owner["key"] in games:
                return self.owner["key"]
            if self.recovering in games:
                return self.recovering
            return games[0]
        if self.steam:
            return "steam"
        return None

    def game_active(self):
        return self.desired() not in (None, "steam") or bool(self.owner and self.owner["key"] != "steam")

    def cancel_recovery(self, pause=False):
        key = self.recovering
        self.recovering = None
        self.last_failure = None
        self.retry_at = 0
        self.notice = ""
        if pause and key in self.running:
            if self.manual == key:
                self.clear_manual()
            self.paused.add(key)
            self.save()

    def inspect(self):
        status = rpc("accel.status")
        idle = status.get("state") == "idle"
        if self.recovering and not self.owner and status.get("state") == "accelerating":
            self.cancel_recovery(pause=True)
        active_pid = status.get("pid") if status.get("state") == "accelerating" else None
        if self.owner and (idle or (active_pid and self.owner["pid"] != active_pid)):
            key = self.owner["key"]
            if key == "steam":
                self.steam = False
            elif key in self.running and key not in self.paused and (
                    key == self.manual or self.profiles.get(key, {}).get("enabled")):
                if idle and self.auto_recover and not stopped_by_user(self.owner.get("started")):
                    self.recovering = key
                    self.retry_at = time.monotonic() + 3
                    self.last_failure = key
                else:
                    if key == self.manual:
                        self.clear_manual()
                    self.paused.add(key)
            elif key == self.manual:
                self.clear_manual()
            self.finish_session()
        if self.owner and active_pid == self.owner["pid"]:
            key = self.owner["key"]
            if key != "steam" and key in self.profiles and self.recent[:1] != [key]:
                self.recent = [key] + [k for k in self.recent if k != key]
                self.save()
        return status

    def start_params(self, profile):
        if not rpc("auth.state").get("logged_in"):
            raise ServiceError("请在插件中登录赛博账号")
        game = profile["game"]
        mode, options = lines(game)
        if profile["line_id"]:
            line = next((x for x in options if x["line_id"] == profile["line_id"]), None)
            if not line:
                raise ServiceError("已选线路不可用，请重新选择或使用自动推荐")
        else:
            line = next((x for x in options if x["is_default"]), options[0])
        return dict(**ids(game), game_name=game["name"], server_name=game["server_name"],
                    mode=mode, line_id=line["line_id"])

    def stop_owned(self):
        if not self.owner:
            return
        state = self.inspect()
        if not self.owner or state.get("pid") != self.owner["pid"]:
            return
        rpc("accel.stop")
        if rpc("accel.status").get("state") != "idle":
            raise ServiceError("赛博尚未完成停止，请稍后重试")
        self.finish_session()

    def switch(self, key):
        status = self.inspect()
        if self.desired() != key:
            return
        if self.recovering and (self.sleeping or time.monotonic() < max(self.retry_at, self.resume_after)):
            return
        if status.get("state") != "idle" and not self.owner:
            if key:
                raise ServiceError("已有外部加速会话，请先在原客户端停止")
            return
        if not key:
            self.stop_owned()
            return
        profile = self.profiles[key]
        if self.owner and self.owner["key"] == key and self.owner["profile"] == profile:
            if status.get("state") == "accelerating" and status.get("pid") == self.owner["pid"]:
                self.recovering = None
            return
        # A game takes over permanently. Drop Steam before requesting a game route.
        if key != "steam" and self.steam:
            self.steam = False
            self.save()
        if self.owner and self.owner["key"] != key:
            self.stop_owned()
        if conflicting_tunnel():
            raise ServiceError("检测到 Clash 等隧道，请先关闭其 TUN 模式")
        params = self.start_params(profile)
        self.stop_owned()
        balance = self.refresh_balance()
        if self.inspect().get("state") != "idle":
            raise ServiceError("赛博正在使用中")
        started = time.time()
        result = rpc("accel.start", **params)
        if not result.get("pid"):
            raise ServiceError("赛博未返回隧道进程")
        self.owner = dict(key=key, pid=result["pid"], profile=profile, started=started,
                          manual=key == self.manual, seen=self.manual_seen,
                          initial_seconds=balance["pausable"] if balance else None)
        self.save()
        current = self.inspect()
        if not self.owner or current.get("state") != "accelerating":
            raise ServiceError("启动加速失败，请检查会员状态和线路")
        self.recovering = None

    def sync(self, force=False):
        blocked = self.blocked()
        if not blocked and self.last_stop and "pending" in self.last_stop:
            before = self.last_stop["pending"]
            balance = self.refresh_balance()
            self.last_stop["balance"] = balance
            if balance and before >= balance["pausable"]:
                self.last_stop["seconds"] = before - balance["pausable"]
            if balance or time.monotonic() > self.resume_after + 30:
                self.last_stop.pop("pending")
        key = None if blocked else self.desired()
        if not key and not self.owner:
            self.last_failure = None
            self.notice = ""
            return ""
        now = time.monotonic()
        if not force and not self.recovering and self.last_failure == key and now < self.retry_at:
            return ""
        previous = self.owner
        try:
            if blocked:
                self.stop_owned()
            else:
                self.switch(key)
        except ServiceError as exc:
            message = str(exc)
            changed = self.notice != message
            self.last_failure, self.notice = key, message
            self.retry_at = time.monotonic() + (4 if blocked or self.recovering or now < self.resume_after + 35 else 25)
            return message if changed or force else ""
        if self.recovering:
            return ""
        self.last_failure = None
        self.retry_at = 0
        self.notice = ""
        if self.owner and self.owner != previous:
            return self.owner["profile"]["name"] + " 已开启加速"
        if previous and not self.owner:
            return previous["profile"]["name"] + " 加速已暂停"
        return ""

    def panel(self, refresh_duration=False):
        result = dict(profiles=self.profiles, online=False, logged_in=False, steam=self.steam,
                      active="", line="", game="", notice=self.notice, paused=list(self.paused),
                      game_active=self.game_active(), pid=0, pause_on_lock=self.pause_on_lock,
                      locked=self.blocked(), auto_recover=self.auto_recover, recovering=self.recovering,
                      balance=None, balance_error=False, last_stop=None)
        try:
            logged = rpc("auth.state").get("logged_in", False)
            state = self.inspect()
            external = state.get("pid") if logged and not self.owner and state.get("state") == "accelerating" else None
            if not logged:
                self.balance = None
            elif refresh_duration or external != self.external_pid:
                self.refresh_balance()
            self.external_pid = external
            result.update(online=True, logged_in=logged, steam=self.steam, paused=list(self.paused),
                          game_active=self.game_active(), recovering=self.recovering, balance=self.balance,
                          balance_error=self.balance_error, last_stop=self.last_stop)
            if state.get("state") == "accelerating":
                result.update(active=self.owner["key"] if self.owner else "external",
                              line=state.get("line_name", ""), game=state.get("game_name", ""),
                              pid=state.get("pid", 0))
        except ServiceError as exc:
            result["notice"] = str(exc)
        result.update(manual=self.manual, manual_seen=self.manual_seen, recent=self.recent)
        return result


class Plugin:
    async def _main(self):
        self.lock = asyncio.Lock()
        self.controller = Controller(decky.DECKY_PLUGIN_SETTINGS_DIR)
        self.monitor = None
        self.delay = None
        if all(Path(p).exists() for p in ("/usr/bin/gdbus", "/usr/bin/stdbuf",
                                         "/usr/bin/systemd-inhibit", "/run/systemd/system")):
            self.monitor = asyncio.create_task(self._monitor_sleep())

    async def _locked(self, fn, *args, **kwargs):
        async with self.lock:
            try:
                return await asyncio.to_thread(fn, *args, **kwargs)
            finally:
                if self.monitor:
                    await self._update_delay()

    async def _update_delay(self):
        ctrl = self.controller
        needed = ctrl.pause_on_lock and ctrl.owner and not ctrl.sleeping
        if not needed and self.delay:
            self.delay.stdin.close()
            await self.delay.wait()
            self.delay = None
        elif needed and not self.delay:
            # logind waits at most InhibitDelayMaxUSec. EOF releases our delay.
            self.delay = await asyncio.create_subprocess_exec(
                "/usr/bin/systemd-inhibit", "--what=sleep", "--mode=delay",
                "--who=UmeYc-Saibo-VPN", "--why=Pause acceleration", "/usr/bin/cat",
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL)

    async def _sleep_event(self, sleeping):
        def change():
            ctrl = self.controller
            ctrl.sleeping = sleeping
            decky.logger.info("系统休眠准备=%s，锁屏暂停=%s", sleeping, ctrl.pause_on_lock)
            if sleeping:
                if ctrl.pause_on_lock:
                    ctrl.sync(force=True)
            else:
                # Wait for Steam to report the PIN screen and the current game list.
                ctrl.resume_after = time.monotonic() + 3
                ctrl.retry_at = 0
        await self._locked(change)

    async def _monitor_sleep(self):
        while True:
            proc = await asyncio.create_subprocess_exec(
                "/usr/bin/stdbuf", "-oL", "/usr/bin/gdbus", "monitor", "--system",
                "--dest", "org.freedesktop.login1",
                "--object-path", "/org/freedesktop/login1", stdout=asyncio.subprocess.PIPE)
            try:
                async for raw in proc.stdout:
                    if b"org.freedesktop.login1.Manager.PrepareForSleep (" in raw:
                        await self._sleep_event(b"(true," in raw)
            finally:
                if proc.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        proc.terminate()
                await proc.wait()
            if self.controller.sleeping:
                await self._sleep_event(False)
            await asyncio.sleep(3)

    async def panel(self, refresh_duration=False):
        return await self._locked(self.controller.panel, refresh_duration)

    async def set_pause_on_lock(self, enabled):
        def change():
            self.controller.pause_on_lock = bool(enabled)
            self.controller.save()
            return self.controller.sync(force=True)
        return await self._locked(change)

    async def set_auto_recover(self, enabled):
        def change():
            self.controller.auto_recover = bool(enabled)
            if not enabled and self.controller.recovering:
                self.controller.cancel_recovery(pause=True)
            self.controller.save()
            return ""
        return await self._locked(change)

    async def games(self):
        return await asyncio.to_thread(catalog)

    async def routes(self, game):
        _, options = await asyncio.to_thread(lines, game)
        return options

    async def send_code(self, account):
        if not account.isdigit() or len(account) != 11:
            raise ServiceError("请输入 11 位手机号")
        await self._locked(rpc, "auth.sendCode", account=account)

    async def login(self, account, code):
        if not account.isdigit() or len(account) != 11 or not code.isdigit() or not 4 <= len(code) <= 6:
            raise ServiceError("请检查手机号和短信验证码")
        await self._locked(rpc, "auth.login", account=account, code=code, type="code", password="")

    async def sync_games(self, running, launch=None, locked=False):
        def sync():
            self.controller.screen_changed(locked)
            self.controller.observe(running, str(launch) if launch else None)
            message = self.controller.sync()
            if message:
                decky.logger.info("自动加速 %s", message)
            return message
        return await self._locked(sync)

    async def configure(self, key, profile):
        def save():
            self.controller.configure(key, profile)
            return self.controller.sync(force=True)
        return await self._locked(save)

    async def set_steam(self, enabled):
        def change():
            ctrl = self.controller
            state = ctrl.inspect()
            if enabled and ctrl.blocked():
                raise ServiceError("请在解锁后开启 Steam 加速")
            if ctrl.game_active() or (state.get("state") != "idle" and not ctrl.owner):
                raise ServiceError("已有游戏或外部加速会话，无法操作 Steam 加速")
            if enabled and "steam" not in ctrl.profiles:
                game = next((g for g in catalog() if steam_game(g)), None)
                if not game:
                    raise ServiceError("官方目录没有 Steam 加速目标")
                ctrl.configure("steam", dict(name="Steam", game=game))
            if enabled and conflicting_tunnel():
                raise ServiceError("请先关闭 Clash 等其他 TUN 隧道")
            ctrl.steam = bool(enabled)
            ctrl.save()
            result = ctrl.sync(force=True)
            if enabled and ctrl.notice and not ctrl.owner:
                ctrl.steam = False
                ctrl.save()
            return result
        return await self._locked(change)

    async def start_game(self, key, profile=None):
        return await self._locked(self._start_game, key, profile)

    def _start_game(self, key, profile=None, resume=False):
        # Validate against the latest synced running list under the plugin lock.
        ctrl = self.controller
        if resume and (key not in ctrl.running or key not in ctrl.paused):
            raise ServiceError("本局已结束或已恢复")
        if key == "steam" or (profile is None and key not in ctrl.profiles):
            raise ServiceError("请先选择游戏和区服")
        if ctrl.blocked() or ctrl.sleeping:
            raise ServiceError("请在解锁后开启加速")
        state = ctrl.inspect()
        if state.get("state") != "idle" and not ctrl.owner:
            raise ServiceError("已有外部加速会话，请先在原客户端停止")
        if ctrl.game_active() and (ctrl.desired() != key or (ctrl.owner and ctrl.owner["key"] != key)):
            raise ServiceError("请先暂停当前游戏加速")
        if ctrl.owner and ctrl.owner["key"] == key and key not in ctrl.paused:
            if profile is not None:
                raise ServiceError("游戏已在加速，请使用保存配置修改线路")
            return ""
        if profile is not None:
            ctrl.configure(key, profile)
        if ctrl.recovering == key:
            ctrl.cancel_recovery()
        ctrl.paused.discard(key)
        ctrl.manual = key
        ctrl.manual_seen = key in ctrl.running and key not in ctrl.pending
        result = ctrl.sync(force=True)
        if not ctrl.owner or ctrl.owner["key"] != key:
            ctrl.clear_manual()
            if ctrl.recovering == key:
                ctrl.cancel_recovery()
            if key in ctrl.running:
                ctrl.paused.add(key)
            ctrl.save()
            raise ServiceError(result or "启动加速失败，请重试")
        return result

    async def pause_game(self, key, paused):
        if not paused:
            return await self._locked(self._start_game, key, None, True)

        def change():
            ctrl = self.controller
            if key not in ctrl.running and key != ctrl.manual and not (ctrl.owner and ctrl.owner["key"] == key):
                raise ServiceError("游戏已退出")
            if key == ctrl.manual:
                ctrl.clear_manual()
            if ctrl.recovering == key:
                ctrl.cancel_recovery()
            if key in ctrl.running:
                ctrl.paused.add(key)
            ctrl.save()
            return ctrl.sync(force=True)
        return await self._locked(change)

    async def _unload(self):
        if self.monitor:
            self.monitor.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.monitor
            self.monitor = None
        if self.delay:
            self.delay.stdin.close()
            await self.delay.wait()
        await self._locked(self.controller.stop_owned)
