import asyncio
import logging
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.modules.setdefault("decky", types.SimpleNamespace(logger=logging.getLogger("decky")))
import main


class FakeDaemon:
    def __init__(self):
        self.pid = 0
        self.calls = []
        self.targets = [dict(game_id=gid, game_zone_id="1", server_id="1", name=name,
                             en_name=name, server_name="港服")
                        for gid, name in [("30", "Warframe"), ("1199", "Steam"), ("5196", "ZZZ")]]
        self.online = True
        self.seconds = 6500

    def rpc(self, method, **params):
        self.calls.append((method, params))
        if method == "accel.status":
            return dict(state="accelerating" if self.pid else "idle", pid=self.pid)
        if method == "auth.state":
            return dict(logged_in=True)
        if method == "user.duration":
            if self.seconds is None:
                raise main.ServiceError("离线")
            return dict(vip_lefttime_stamp=self.seconds, lefttime_stamp=91)
        if method == "game.list":
            return dict(games=self.targets)
        if method == "line.list":
            if not self.online:
                raise main.ServiceError("线路暂时不可用")
            return dict(mode="7", lines=[dict(line_id="1", name="手动"),
                                         dict(line_id="2", name="推荐", is_default=True)])
        if method == "accel.start":
            if self.pid:
                raise AssertionError("重复启动")
            self.pid = 100 + len(self.calls)
            return dict(state="accelerating", pid=self.pid)
        if method == "accel.stop":
            self.pid = 0
            return dict(state="idle")
        raise AssertionError(method)

    @property
    def starts(self):
        return [params for method, params in self.calls if method == "accel.start"]


class DeckyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.path = tempfile.TemporaryDirectory()
        self.addCleanup(self.path.cleanup)
        main.decky.DECKY_PLUGIN_SETTINGS_DIR = self.path.name
        self.daemon = FakeDaemon()
        for mock in (patch.object(main, "rpc", self.daemon.rpc),
                     patch.object(main, "stopped_by_user", return_value=False),
                     patch.object(main, "conflicting_tunnel", return_value=False)):
            mock.start()
            self.addCleanup(mock.stop)
        self.plugin = main.Plugin()
        await self.plugin._main()
        self.profile = dict(name="Warframe", game=self.daemon.targets[0])
        await self.plugin.configure("230410", self.profile)

    async def test_manual_before_launch_then_exit(self):
        await self.plugin.start_game("230410", dict(self.profile, enabled=False, line_id="1"))
        pid = self.daemon.pid
        self.assertTrue(pid)
        self.assertEqual(self.daemon.starts[0]["line_id"], "1")
        await self.plugin.sync_games([])
        self.assertEqual(self.daemon.pid, pid)
        self.assertFalse((await self.plugin.panel())["manual_seen"])
        await self.plugin.sync_games([230410])
        self.assertTrue((await self.plugin.panel())["manual_seen"])
        self.assertEqual(self.daemon.pid, pid)
        await self.plugin.sync_games([])
        await self.plugin.sync_games([230410])
        self.assertFalse(self.daemon.pid)
        self.assertFalse((await self.plugin.panel())["profiles"]["230410"]["enabled"])

    async def test_manual_prestart_pause_and_steam_exclusion(self):
        await self.plugin.set_steam(True)
        await self.plugin.start_game("230410")
        self.assertEqual([s["game_id"] for s in self.daemon.starts], ["1199", "30"])
        with self.assertRaises(main.ServiceError):
            await self.plugin.set_steam(True)
        await self.plugin.pause_game("230410", True)
        await self.plugin.sync_games([])
        self.assertFalse(self.daemon.pid)
        self.assertFalse((await self.plugin.panel())["steam"])
        self.assertFalse((await self.plugin.panel())["paused"])
        await self.plugin.sync_games([230410])
        self.assertTrue(self.daemon.pid)

    async def test_manual_running_pause_resume_and_stale_resume(self):
        await self.plugin.configure("230410", dict(self.profile, enabled=False))
        await self.plugin.sync_games([230410])
        await self.plugin.start_game("230410")
        await self.plugin.pause_game("230410", True)
        await self.plugin.sync_games([230410])
        self.assertFalse(self.daemon.pid)
        await self.plugin.pause_game("230410", False)
        self.assertTrue(self.daemon.pid)
        await self.plugin.sync_games([])
        with self.assertRaises(main.ServiceError):
            await self.plugin.pause_game("230410", False)
        self.assertFalse(self.daemon.pid)

    async def test_manual_does_not_override_external_or_another_game(self):
        self.daemon.pid = 123
        with self.assertRaises(main.ServiceError):
            await self.plugin.start_game("230410")
        self.assertEqual(self.daemon.pid, 123)
        self.daemon.pid = 0
        await self.plugin.sync_games([230410])
        with self.assertRaises(main.ServiceError):
            await self.plugin.start_game("5", dict(name="ZZZ", game=self.daemon.targets[2]))
        self.assertEqual(len(self.daemon.starts), 1)
        self.assertNotIn("5", (await self.plugin.panel())["profiles"])

    async def test_recent_success_order_persists_and_removes(self):
        await self.plugin.configure("5", dict(name="ZZZ", game=self.daemon.targets[2]))
        self.assertEqual((await self.plugin.panel())["recent"], [])
        await self.plugin.sync_games([230410])
        await self.plugin.sync_games([])
        await self.plugin.start_game("5")
        await self.plugin.pause_game("5", True)
        await self.plugin.configure("230410", dict(self.profile, line_id="1"))
        await self.plugin.set_steam(True)
        await self.plugin.set_steam(False)
        self.assertEqual((await self.plugin.panel())["recent"], ["5", "230410"])
        await self.plugin.start_game("230410")
        await self.plugin.sync_games([230410])
        await self.plugin._main()
        await self.plugin.sync_games([230410])
        self.assertEqual((await self.plugin.panel())["recent"], ["230410", "5"])
        await self.plugin.sync_games([])
        self.assertFalse(self.daemon.pid)
        await self.plugin.configure("230410", None)
        self.assertEqual((await self.plugin.panel())["recent"], ["5"])

    async def test_manual_failure_does_not_reorder_or_retry(self):
        self.daemon.online = False
        with self.assertRaises(main.ServiceError):
            await self.plugin.start_game("230410")
        self.daemon.online = True
        await self.plugin.sync_games([])
        snap = await self.plugin.panel()
        self.assertFalse(snap["manual"])
        self.assertFalse(snap["recent"])
        self.assertFalse(self.daemon.pid)

    async def test_manual_lock_and_recovery_while_running(self):
        await self.plugin.set_pause_on_lock(True)
        await self.plugin.start_game("230410", dict(self.profile, enabled=False))
        await self.plugin.sync_games([230410])
        await self.plugin.sync_games([230410], locked=True)
        self.assertFalse(self.daemon.pid)
        await self.plugin.sync_games([230410])
        self.plugin.controller.resume_after = 0
        await self.plugin.sync_games([230410])
        self.assertTrue(self.daemon.pid)
        self.daemon.pid = 0
        await self.plugin.sync_games([230410])
        self.assertEqual((await self.plugin.panel())["recovering"], "230410")
        self.plugin.controller.retry_at = 0
        await self.plugin.sync_games([230410])
        self.assertTrue(self.daemon.pid)
        await self.plugin.configure("230410", None)
        self.assertFalse(self.daemon.pid)

    async def test_manual_external_stop_before_launch_stays_idle(self):
        await self.plugin.start_game("230410")
        self.daemon.pid = 0
        await self.plugin.sync_games([])
        self.assertIsNone((await self.plugin.panel())["manual"])
        self.assertEqual(len(self.daemon.starts), 1)

    async def drop_game(self):
        await self.plugin.sync_games([230410])
        self.assertTrue(self.daemon.pid)
        self.daemon.pid = 0
        self.daemon.seconds -= 35
        await self.plugin.sync_games([230410])
        self.assertEqual((await self.plugin.panel())["recovering"], "230410")
        self.assertEqual(len(self.daemon.starts), 1)

    async def test_recovery_defaults_and_disabled_persist(self):
        self.assertTrue((await self.plugin.panel())["auto_recover"])
        self.plugin.controller.path.write_text('{"profiles": {}, "pause_on_lock": true}')
        await self.plugin._main()
        self.assertTrue((await self.plugin.panel())["auto_recover"])
        await self.plugin.set_auto_recover(False)
        await self.plugin._main()
        self.assertFalse((await self.plugin.panel())["auto_recover"])
        self.assertTrue((await self.plugin.panel())["pause_on_lock"])
        await self.plugin.configure("230410", self.profile)
        await self.plugin.sync_games([230410])
        self.daemon.pid = 0
        await self.plugin.sync_games([230410])
        self.assertEqual((await self.plugin.panel())["paused"], ["230410"])
        self.assertFalse(self.daemon.pid)

    async def test_drop_retry_and_preserve_route_and_deduction(self):
        await self.plugin.configure("230410", dict(self.profile, line_id="1"))
        await self.drop_game()
        self.daemon.online = False
        self.plugin.controller.retry_at = 0
        self.assertIn("线路", await self.plugin.sync_games([230410]))
        self.daemon.online = True
        await self.plugin.sync_games([230410])
        self.assertFalse(self.daemon.pid)
        self.plugin.controller.retry_at = 0
        await asyncio.gather(*(self.plugin.sync_games([230410]) for _ in range(3)))
        snap = await self.plugin.panel()
        self.assertIsNone(snap["recovering"])
        self.assertEqual(snap["active"], "230410")
        self.assertEqual([x["line_id"] for x in self.daemon.starts], ["1", "1"])
        self.assertEqual(snap["last_stop"]["seconds"], 35)
        self.daemon.seconds -= 7
        await self.plugin.sync_games([])
        self.assertEqual((await self.plugin.panel())["last_stop"]["seconds"], 7)

    async def test_drop_observed_by_panel_while_sleeping(self):
        await self.plugin.sync_games([230410])
        await self.plugin._sleep_event(True)
        self.daemon.pid = 0
        self.assertEqual((await self.plugin.panel())["recovering"], "230410")
        self.plugin.controller.retry_at = 0
        await self.plugin.sync_games([230410], locked=True)
        self.assertFalse(self.daemon.pid)
        await self.plugin._sleep_event(False)
        await self.plugin.sync_games([230410])
        self.assertFalse(self.daemon.pid)
        self.plugin.controller.resume_after = 0
        await self.plugin.sync_games([230410])
        self.assertTrue(self.daemon.pid)

    async def test_recovery_respects_lock_pause(self):
        await self.plugin.set_pause_on_lock(True)
        await self.drop_game()
        self.plugin.controller.retry_at = 0
        await self.plugin.sync_games([230410], locked=True)
        self.assertFalse(self.daemon.pid)
        await self.plugin.sync_games([230410])
        self.plugin.controller.resume_after = 0
        await self.plugin.sync_games([230410])
        self.assertTrue(self.daemon.pid)

    async def test_pause_cancels_retry_until_next_launch(self):
        await self.drop_game()
        await self.plugin.pause_game("230410", True)
        await self.plugin.configure("230410", dict(self.profile, line_id="1"))
        await self.plugin.sync_games([230410])
        self.assertFalse(self.daemon.pid)
        self.assertIsNone((await self.plugin.panel())["recovering"])
        await self.plugin.sync_games([])
        await self.plugin.sync_games([230410])
        self.assertTrue(self.daemon.pid)

    async def test_recovery_toggle_cancels_pending(self):
        await self.drop_game()
        await self.plugin.set_auto_recover(False)
        await self.plugin.sync_games([230410])
        self.assertFalse(self.daemon.pid)
        self.assertEqual((await self.plugin.panel())["paused"], ["230410"])
        await self.plugin.pause_game("230410", False)
        self.assertTrue(self.daemon.pid)

    async def test_exit_cancels_retry(self):
        await self.drop_game()
        await self.plugin.sync_games([])
        self.assertIsNone((await self.plugin.panel())["recovering"])
        self.assertFalse(self.daemon.pid)

    async def test_disabled_profile_cancels_retry(self):
        await self.drop_game()
        await self.plugin.configure("230410", dict(self.profile, enabled=False))
        await self.plugin.sync_games([230410])
        self.assertIsNone((await self.plugin.panel())["recovering"])
        self.assertFalse(self.daemon.pid)

    async def test_external_session_during_retry_is_not_taken_over(self):
        await self.drop_game()
        self.daemon.pid = 555
        await self.plugin.sync_games([230410])
        self.assertEqual(self.daemon.pid, 555)
        self.daemon.pid = 0
        await self.plugin.sync_games([230410])
        self.assertEqual((await self.plugin.panel())["paused"], ["230410"])
        self.assertFalse(self.daemon.pid)

    async def test_official_stop_or_replacement_is_not_retried(self):
        await self.plugin.sync_games([230410])
        self.daemon.pid = 0
        with patch.object(main, "stopped_by_user", return_value=True):
            await self.plugin.sync_games([230410])
        self.assertEqual((await self.plugin.panel())["paused"], ["230410"])
        await self.plugin.pause_game("230410", False)
        self.daemon.pid = 9876
        await self.plugin.sync_games([230410])
        self.assertEqual(self.daemon.pid, 9876)
        self.assertEqual((await self.plugin.panel())["paused"], ["230410"])

    async def test_steam_is_not_auto_restarted(self):
        await self.plugin.set_steam(True)
        self.daemon.pid = 0
        await self.plugin.sync_games([])
        self.assertFalse((await self.plugin.panel())["steam"])
        self.assertEqual(len(self.daemon.starts), 1)

    async def test_prelaunch_and_exit(self):
        await self.plugin.sync_games([], "230410")
        await self.plugin.sync_games([])
        await asyncio.gather(*(self.plugin.sync_games([230410]) for _ in range(3)))
        self.assertEqual([a["line_id"] for a in self.daemon.starts], ["2"])
        self.assertEqual((await self.plugin.panel())["active"], "230410")
        await self.plugin.sync_games([1234])
        self.assertFalse(self.daemon.pid)

    async def test_cancelled_launch(self):
        await self.plugin.sync_games([], "230410")
        self.plugin.controller.pending["230410"] = 0
        await self.plugin.sync_games([])
        self.assertFalse(self.daemon.pid)

    async def test_game_replaces_steam_without_restore(self):
        await self.plugin.set_steam(True)
        self.daemon.calls.clear()
        await self.plugin.sync_games([230410])
        methods = [method for method, _ in self.daemon.calls]
        self.assertLess(methods.index("accel.stop"), methods.index("line.list"))
        self.assertFalse((await self.plugin.panel())["steam"])
        await self.plugin.sync_games([])
        self.assertEqual([a["game_id"] for a in self.daemon.starts], ["30"])
        self.assertFalse(self.daemon.pid)

    async def test_game_blocks_both_steam_controls(self):
        await self.plugin.sync_games([230410])
        for enabled in (True, False):
            with self.assertRaises(main.ServiceError):
                await self.plugin.set_steam(enabled)
        with self.assertRaises(main.ServiceError):
            await self.plugin.configure("steam", dict(name="Steam", game=self.daemon.targets[1]))
        self.assertEqual((await self.plugin.panel())["active"], "230410")
        await self.plugin.sync_games([])
        self.assertFalse(self.daemon.pid)
        self.assertIn("开启", await self.plugin.set_steam(True))
        self.assertIn("暂停", await self.plugin.set_steam(False))

    async def test_external_session_and_replaced_session(self):
        self.daemon.pid = 123
        await self.plugin.sync_games([230410])
        await self.plugin.sync_games([])
        self.assertEqual(self.daemon.pid, 123)
        self.daemon.pid = 0
        await self.plugin.sync_games([230410])
        self.daemon.pid = 456
        await self.plugin.sync_games([])
        self.assertEqual(self.daemon.pid, 456)

    async def test_game_failure_never_restores_steam(self):
        await self.plugin.set_steam(True)
        self.daemon.online = False
        await self.plugin.sync_games([230410])
        self.assertFalse(self.daemon.pid)
        self.assertIn("线路", (await self.plugin.panel())["notice"])
        await self.plugin.sync_games([])
        self.assertFalse(self.daemon.pid)

    async def test_pause_and_remove(self):
        await self.plugin.sync_games([230410])
        await self.plugin.pause_game("230410", True)
        await self.plugin.sync_games([230410])
        self.assertFalse(self.daemon.pid)
        await self.plugin.sync_games([])
        await self.plugin.sync_games([230410])
        self.assertTrue(self.daemon.pid)
        await self.plugin.configure("230410", None)
        self.assertFalse(self.daemon.pid)

    async def test_shortcut_manual_line_reload_and_disable(self):
        old = Path(self.path.name) / "settings.json"
        old.write_text('{}')
        shortcut = dict(name="ZZZ", game=self.daemon.targets[2], line_id="1")
        await self.plugin.configure("4029510098", shortcut)
        await self.plugin.sync_games([4029510098])
        self.assertEqual(self.daemon.starts[0]["line_id"], "1")
        await self.plugin._main()
        await self.plugin.sync_games([4029510098])
        self.assertEqual(len(self.daemon.starts), 1)
        await self.plugin.configure("4029510098", dict(shortcut, enabled=False))
        self.assertFalse(self.daemon.pid)
        self.assertEqual(old.read_text(), '{}')

    async def test_conflict_blocks_start(self):
        with patch.object(main, "conflicting_tunnel", return_value=True):
            self.assertIn("Clash", await self.plugin.sync_games([230410]))
            self.assertFalse(self.daemon.starts)

    async def test_unavailable_pinned_line(self):
        await self.plugin.configure("230410", dict(self.profile, line_id="gone"))
        self.assertIn("不可用", await self.plugin.sync_games([230410]))
        self.assertFalse(self.daemon.pid)

    async def test_lock_pause_defaults_off_for_new_and_legacy_profiles(self):
        self.assertFalse((await self.plugin.panel())["pause_on_lock"])
        self.plugin.controller.path.write_text('{"profiles": {}}')
        await self.plugin._main()
        self.assertFalse((await self.plugin.panel())["pause_on_lock"])

    async def test_enabled_lock_pause_and_steam_resume(self):
        await self.plugin.set_pause_on_lock(True)
        await self.plugin._main()
        self.assertTrue((await self.plugin.panel())["pause_on_lock"])
        await self.plugin.set_steam(True)
        pid = self.daemon.pid
        self.daemon.seconds -= 123
        await self.plugin.sync_games([], locked=True)
        await self.plugin.sync_games([], locked=True)
        self.assertFalse(self.daemon.pid)
        stopped = await self.plugin.panel()
        self.assertEqual(stopped["last_stop"],
                         dict(pid=pid, seconds=123, locked=True, balance=stopped["balance"]))
        self.assertEqual(stopped["last_stop"]["balance"]["pausable"], 6377)
        await self.plugin.sync_games([])
        self.plugin.controller.resume_after = 0
        await self.plugin.sync_games([])
        self.assertEqual((await self.plugin.panel())["active"], "steam")
        self.assertEqual(len(self.daemon.starts), 2)

    async def test_disabled_persists_and_ignores_suspend(self):
        await self.plugin.set_pause_on_lock(False)
        await self.plugin._main()
        self.assertFalse((await self.plugin.panel())["pause_on_lock"])
        await self.plugin.sync_games([230410])
        pid = self.daemon.pid
        await self.plugin.sync_games([230410], locked=True)
        await self.plugin._sleep_event(True)
        await self.plugin._sleep_event(False)
        await self.plugin.sync_games([230410])
        self.assertEqual(pid, self.daemon.pid)
        self.assertTrue(pid)

    async def test_sleep_and_pin_screen_then_game_exits(self):
        await self.plugin.set_pause_on_lock(True)
        await self.plugin.sync_games([230410])
        await self.plugin._sleep_event(True)
        self.assertFalse(self.daemon.pid)
        await self.plugin.sync_games([230410])
        await self.plugin._sleep_event(False)
        await self.plugin.sync_games([230410], locked=True)
        self.assertFalse(self.daemon.pid)
        await self.plugin.sync_games([])
        self.plugin.controller.resume_after = 0
        await self.plugin.sync_games([])
        self.assertFalse(self.daemon.pid)
        self.assertEqual(len(self.daemon.starts), 1)

    async def test_manually_paused_game_survives_lock(self):
        await self.plugin.set_pause_on_lock(True)
        await self.plugin.sync_games([230410])
        await self.plugin.pause_game("230410", True)
        await self.plugin.sync_games([], locked=True)
        await self.plugin.sync_games([230410])
        self.plugin.controller.resume_after = 0
        await self.plugin.sync_games([230410])
        self.assertFalse(self.daemon.pid)
        self.assertEqual((await self.plugin.panel())["paused"], ["230410"])

    async def test_switch_keeps_separate_stop_and_start_balances(self):
        await self.plugin.set_steam(True)
        with patch.object(main, "read_duration", side_effect=[
            dict(pausable=6375, fixed=91, updated=1), dict(pausable=6374, fixed=90, updated=2),
        ]) as read:
            await self.plugin.sync_games([230410])
            snap = await self.plugin.panel()
            self.assertEqual(read.call_count, 2)
        self.assertEqual(snap["last_stop"]["seconds"], 125)
        self.assertEqual(snap["last_stop"]["balance"]["pausable"], 6375)
        self.assertEqual(snap["balance"]["pausable"], 6374)
        self.assertEqual(snap["balance"]["fixed"], 90)

    async def test_external_balance_only_refreshed_on_transitions(self):
        self.daemon.pid = 555
        self.assertEqual((await self.plugin.panel())["balance"]["pausable"], 6500)
        await self.plugin.panel()
        self.daemon.seconds = 6300
        self.daemon.pid = 0
        self.assertEqual((await self.plugin.panel())["balance"]["pausable"], 6300)
        await self.plugin.panel()
        self.assertEqual(sum(m == "user.duration" for m, _ in self.daemon.calls), 2)

    async def test_failed_stop_balance_does_not_reuse_previous_value(self):
        await self.plugin.set_steam(True)
        self.daemon.seconds = None
        await self.plugin.set_steam(False)
        snap = await self.plugin.panel()
        self.assertTrue(snap["balance_error"])
        self.assertIsNone(snap["last_stop"]["balance"])
        self.assertIsNone(snap["last_stop"]["seconds"])

    async def test_manual_balance_refresh_preserves_start_baseline(self):
        await self.plugin.sync_games([230410])
        self.daemon.seconds -= 65
        snap = await self.plugin.panel(True)
        self.assertEqual(snap["balance"]["pausable"], 6435)
        self.assertEqual(snap["balance"]["fixed"], 91)
        self.daemon.seconds -= 61
        await self.plugin.sync_games([])
        self.assertEqual((await self.plugin.panel())["last_stop"]["seconds"], 126)
        self.assertEqual(sum(m == "user.duration" for m, _ in self.daemon.calls), 3)

    async def test_balance_failure_never_blocks_acceleration(self):
        self.daemon.seconds = None
        await self.plugin.set_steam(True)
        self.assertTrue(self.daemon.pid)
        await self.plugin.set_steam(False)
        result = await self.plugin.panel()
        self.assertFalse(self.daemon.pid)
        self.assertIsNone(result["last_stop"]["seconds"])
        self.assertTrue(result["balance_error"])

    async def test_lock_offline_refresh_after_unlock(self):
        await self.plugin.set_pause_on_lock(True)
        await self.plugin.sync_games([230410])
        self.daemon.seconds = None
        await self.plugin.sync_games([230410], locked=True)
        self.assertFalse(self.daemon.pid)
        await self.plugin.sync_games([230410])
        self.daemon.seconds = 6425
        self.plugin.controller.resume_after = 0
        await self.plugin.sync_games([230410])
        receipt = (await self.plugin.panel())["last_stop"]
        self.assertEqual(receipt["seconds"], 75)
        self.assertEqual(receipt["balance"]["pausable"], 6425)
        self.assertTrue(self.daemon.pid)

    async def test_increased_balance_is_not_charged_as_zero(self):
        await self.plugin.set_steam(True)
        self.daemon.seconds += 3600
        await self.plugin.set_steam(False)
        self.assertIsNone((await self.plugin.panel())["last_stop"]["seconds"])
