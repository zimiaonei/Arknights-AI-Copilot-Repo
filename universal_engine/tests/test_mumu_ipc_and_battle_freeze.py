import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from universal_engine import launcher_gui, maa_runner, master_scheduler, roguelike_ai_copilot, stage_pilot
from universal_engine.utils import env_doctor


def _make_frame(seed: int) -> Image.Image:
    img = Image.new("RGB", (320, 180), (20, 30, 40))
    draw = ImageDraw.Draw(img)
    x = (seed * 37) % 240
    y = (seed * 23) % 120
    draw.rectangle((x, y, x + 60, y + 40), fill=((seed * 53) % 255, (seed * 97) % 255, 200))
    return img


class TestMuMuIpcAndBattleFreeze(unittest.TestCase):
    def test_discover_mumu_root_finds_external_renderer_ipc_from_adb_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            mumu_root = Path(tmp) / "MuMuPlayer"
            adb_exe = mumu_root / "nx_main" / "adb.exe"
            ipc_dll = mumu_root / "nx_device" / "12.0" / "shell" / "sdk" / "external_renderer_ipc.dll"
            adb_exe.parent.mkdir(parents=True, exist_ok=True)
            ipc_dll.parent.mkdir(parents=True, exist_ok=True)
            adb_exe.write_bytes(b"")
            ipc_dll.write_bytes(b"")

            found = env_doctor.discover_mumu_root(config={}, adb_path=str(adb_exe), maa_dir=None)
            self.assertEqual(Path(found).resolve(), mumu_root.resolve())

            # Removing the IPC DLL should cause discovery to return None
            ipc_dll.unlink()
            self.assertIsNone(env_doctor.discover_mumu_root(config={}, adb_path=str(adb_exe), maa_dir=None))

    def test_build_mumu_connection_extras_enabled_disabled_and_index_inference(self):
        with tempfile.TemporaryDirectory() as tmp:
            mumu_root = Path(tmp) / "MuMuPlayer"
            adb_exe = mumu_root / "nx_main" / "adb.exe"
            ipc_dll = mumu_root / "nx_device" / "12.0" / "shell" / "sdk" / "external_renderer_ipc.dll"
            adb_exe.parent.mkdir(parents=True, exist_ok=True)
            ipc_dll.parent.mkdir(parents=True, exist_ok=True)
            adb_exe.write_bytes(b"")
            ipc_dll.write_bytes(b"")

            # Default enabled, Bilibili server, instance 0 on 16384
            cfg = {"server": "Bilibili", "emulator": {"touch_type": "minitouch"}}
            extras = maa_runner.build_mumu_connection_extras(
                cfg, adb_path=str(adb_exe), adb_addr="127.0.0.1:16384", maa_dir=None
            )
            self.assertIsNotNone(extras)
            self.assertEqual(Path(extras["path"]).resolve(), mumu_root.resolve())
            self.assertEqual(extras["index"], 0)
            self.assertFalse(extras["touch"])
            self.assertEqual(extras["client_type"], "Bilibili")

            # Multi-instance port 16448 -> index 2, MumuExtras touch -> touch=True
            cfg_multi = {"server": "Official", "emulator": {"touch_type": "MumuExtras"}}
            extras_multi = maa_runner.build_mumu_connection_extras(
                cfg_multi, adb_path=str(adb_exe), adb_addr="127.0.0.1:16448", maa_dir=None
            )
            self.assertEqual(extras_multi["index"], 2)
            self.assertTrue(extras_multi["touch"])
            self.assertEqual(extras_multi["client_type"], "Official")

            # Explicitly disabled -> None
            cfg_off = {"server": "Bilibili", "emulator": {"mumu_ipc_screencap": False}}
            self.assertIsNone(
                maa_runner.build_mumu_connection_extras(
                    cfg_off, adb_path=str(adb_exe), adb_addr="127.0.0.1:16384", maa_dir=None
                )
            )

    def test_maa_session_connect_applies_mumu_extras_and_falls_back_on_connect_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            mumu_root = base / "MuMuPlayer"
            adb_exe = mumu_root / "nx_main" / "adb.exe"
            ipc_dll = mumu_root / "nx_device" / "12.0" / "shell" / "sdk" / "external_renderer_ipc.dll"
            adb_exe.parent.mkdir(parents=True, exist_ok=True)
            ipc_dll.parent.mkdir(parents=True, exist_ok=True)
            adb_exe.write_bytes(b"")
            ipc_dll.write_bytes(b"")

            extras_calls = []
            connect_calls = []

            class _FakeOption:
                touch_type = 2
                deployment_with_pause = 3

            class _FakeMessage:
                def __init__(self, v):
                    self.name = str(v)

            class _FakeAsst:
                CallBackType = staticmethod(lambda fn: fn)

                def __init__(self, callback=None):
                    self.callback = callback

                def set_connection_extras(name, extras):  # intentionally matches Python/asst/asst.py (no @staticmethod)
                    extras_calls.append((name, dict(extras) if isinstance(extras, dict) else extras))

                def set_instance_option(self, opt, val):
                    return True

                def connect(self, adb_path, adb_addr, conn_cfg):
                    connect_calls.append((adb_path, adb_addr, conn_cfg, dict(extras_calls[-1][1]) if extras_calls else None))
                    # Fail first connect when MumuExtras is active; succeed after fallback clears extras
                    if len(connect_calls) == 1:
                        return False
                    return True

            env_info = {
                "adb_path": str(adb_exe),
                "adb_addr": "127.0.0.1:16384",
                "connection_config": "MuMuEmulator12",
            }
            logs = []
            cfg = {"server": "Bilibili", "emulator": {"mumu_ipc_screencap": True, "touch_type": "minitouch"}}
            sess = maa_runner.MaaSession(maa_dir=base, config=cfg, base_dir=base, log_callback=logs.append)

            with patch.object(maa_runner, "_import_asst_classes", return_value=(_FakeAsst, _FakeOption, _FakeMessage)), \
                 patch.object(maa_runner, "_run_cmd"):
                ok = sess.connect(env_info=env_info)

            self.assertTrue(ok)
            self.assertGreaterEqual(len(extras_calls), 2)
            # First call enabled MumuExtras with verified keys
            self.assertEqual(extras_calls[0][0], "MuMuEmulator12")
            self.assertEqual(Path(extras_calls[0][1]["path"]).resolve(), mumu_root.resolve())
            self.assertEqual(extras_calls[0][1]["index"], 0)
            self.assertEqual(extras_calls[0][1]["client_type"], "Bilibili")
            self.assertFalse(extras_calls[0][1]["touch"])
            # Fallback cleared MumuExtras to {} before retrying connect
            self.assertEqual(extras_calls[1], ("MuMuEmulator12", {}))

            # When explicitly disabled, connect clears extras to {} immediately
            extras_calls.clear()
            connect_calls.clear()
            cfg_off = {"server": "Bilibili", "emulator": {"mumu_ipc_screencap": False}}
            sess_off = maa_runner.MaaSession(maa_dir=base, config=cfg_off, base_dir=base, log_callback=logs.append)
            with patch.object(maa_runner, "_import_asst_classes", return_value=(_FakeAsst, _FakeOption, _FakeMessage)), \
                 patch.object(maa_runner, "_run_cmd"):
                ok_off = sess_off.connect(env_info=env_info)
            self.assertTrue(ok_off)
            self.assertEqual(extras_calls[0], ("MuMuEmulator12", {}))

    def test_battle_freeze_watchdog_distinguishes_active_vs_frozen_frames(self):
        wd = maa_runner.BattleFreezeWatchdog(
            freeze_timeout_sec=60.0,
            probe_interval_sec=20.0,
            quiet_before_probe_sec=20.0,
            min_static_samples=3,
            start_ts=1000.0,
        )
        # During normal navigation (SubTaskCompleted arrives), should NOT probe
        wd.observe_events([{"message": "SubTaskCompleted", "details": {}}], now_ts=1015.0)
        self.assertFalse(wd.should_probe(1030.0))

        # ConnectionInfo (ScreencapCost / EmulatorFPS) must NOT reset quiet timer
        wd.observe_events([{"message": "ConnectionInfo", "details": {"what": "ScreencapCost"}}], now_ts=1036.0)
        self.assertTrue(wd.should_probe(1036.0))

        # Changing frames in active battle must NOT trigger freeze
        f1 = _make_frame(1)
        f2 = _make_frame(2)
        st1 = wd.record_frame(f1, now_ts=1036.0)
        self.assertFalse(st1["frozen"])
        st2 = wd.record_frame(f2, now_ts=1060.0)
        self.assertFalse(st2["frozen"])
        self.assertGreater(st2["diff"], 0.5)

        # Identical static frames spanning >= 60s with >= 3 samples MUST trigger freeze
        st3 = wd.record_frame(f2.copy(), now_ts=1080.0)
        self.assertFalse(st3["frozen"])
        st4 = wd.record_frame(f2.copy(), now_ts=1100.0)
        self.assertFalse(st4["frozen"])
        st5 = wd.record_frame(f2.copy(), now_ts=1120.0)
        self.assertTrue(st5["frozen"])
        self.assertGreaterEqual(st5["static_duration"], 60.0)

    def test_run_single_task_detects_battle_freeze_and_saves_screenshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            logs = []
            sess = maa_runner.MaaSession(maa_dir=base, config={"server": "Bilibili"}, base_dir=base, log_callback=logs.append)
            sess.adb_path = "adb.exe"
            sess.adb_addr = "127.0.0.1:16384"

            class _FrozenAsst:
                def __init__(self, session):
                    self.session = session
                    self.stopped = False
                    self.ticks = 0

                def append_task(self, t, p):
                    return 9

                def start(self):
                    return True

                def running(self):
                    if self.stopped:
                        return False
                    self.ticks += 1
                    # Emit ConnectionInfo noise only (just like real frozen battle)
                    self.session.events.append({
                        "ts": 2000.0 + self.ticks * 20.0,
                        "message": "ConnectionInfo",
                        "details": {"what": "ScreencapCost"},
                    })
                    return self.ticks <= 10

                def stop(self):
                    self.stopped = True

            fake_asst = _FrozenAsst(sess)
            sess._asst = fake_asst
            static_img = _make_frame(7)

            # Advance time by 20s per loop iteration so watchdog samples at t=2020, 2040, 2060, 2080
            now_box = {"t": 2000.0}

            def _fake_time():
                return now_box["t"]

            def _advance_wait(_dur, **_kw):
                now_box["t"] += 20.0
                return False

            with patch("universal_engine.maa_runner.time.time", side_effect=_fake_time), \
                 patch("universal_engine.maa_runner.wait_interruptible", side_effect=_advance_wait), \
                 patch.object(stage_pilot, "adb_screencap_image", return_value=static_img), \
                 patch.object(stage_pilot, "detect_network_disconnect_popup", return_value={"detected": False}):
                res = sess.run_single_task(
                    "Roguelike",
                    {"theme": "JieGarden"},
                    timeout_sec=0,
                    detect_battle_freeze=True,
                    battle_freeze_timeout_sec=60.0,
                    battle_freeze_probe_interval_sec=20.0,
                )

            self.assertTrue(fake_asst.stopped)
            self.assertFalse(res["ok"])
            self.assertTrue(res["battle_freeze_detected"])
            self.assertEqual(res["early_stop_reason"], "battle_freeze")
            shot = res["battle_freeze_info"].get("screenshot", "")
            self.assertTrue(shot and Path(shot).is_file(), f"Expected freeze screenshot, got: {shot}")
            self.assertTrue(any("[FREEZE]" in ln for ln in logs))

    def test_run_single_task_static_disconnect_popup_routes_to_network_disconnect_not_freeze(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            logs = []
            sess = maa_runner.MaaSession(maa_dir=base, config={"server": "Bilibili"}, base_dir=base, log_callback=logs.append)
            sess.adb_path = "adb.exe"
            sess.adb_addr = "127.0.0.1:16384"

            class _StaticAsst:
                def __init__(self):
                    self.stopped = False
                    self.ticks = 0

                def append_task(self, t, p):
                    return 10

                def start(self):
                    return True

                def running(self):
                    if self.stopped:
                        return False
                    self.ticks += 1
                    return self.ticks <= 10

                def stop(self):
                    self.stopped = True

            fake_asst = _StaticAsst()
            sess._asst = fake_asst
            static_img = _make_frame(9)
            now_box = {"t": 3000.0}

            def _advance_wait(_dur, **_kw):
                now_box["t"] += 20.0
                return False

            with patch("universal_engine.maa_runner.time.time", side_effect=lambda: now_box["t"]), \
                 patch("universal_engine.maa_runner.wait_interruptible", side_effect=_advance_wait), \
                 patch.object(stage_pilot, "adb_screencap_image", return_value=static_img), \
                 patch.object(
                     stage_pilot,
                     "detect_network_disconnect_popup",
                     return_value={"detected": True, "matched_keywords": ["网络连接已断开"]},
                 ):
                res = sess.run_single_task(
                    "Roguelike",
                    {"theme": "JieGarden"},
                    timeout_sec=0,
                    detect_battle_freeze=True,
                    battle_freeze_timeout_sec=60.0,
                    battle_freeze_probe_interval_sec=20.0,
                )

            self.assertTrue(fake_asst.stopped)
            self.assertFalse(res["battle_freeze_detected"])
            self.assertTrue(res["network_disconnect_detected"])
            self.assertEqual(res["early_stop_reason"], "network_disconnect")

    def test_run_task_with_recovery_recovers_from_battle_freeze_and_resumes_roguelike(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            logs = []
            cfg = {"server": "Bilibili", "emulator": {"adb_address": "127.0.0.1:16384"}}

            first_sess = MagicMock()
            first_sess.maa_dir = base
            first_sess.base_dir = base
            first_sess.adb_path = "adb.exe"
            first_sess.adb_addr = "127.0.0.1:16384"
            first_sess.cancel_event = None
            first_sess.log_callback = logs.append
            first_sess.event_callback = None
            first_sess.run_single_task.return_value = {
                "task_type": "Roguelike",
                "ok": False,
                "timed_out": False,
                "cancelled": False,
                "early_stopped": True,
                "early_stop_reason": "battle_freeze",
                "battle_freeze_detected": True,
                "battle_freeze_info": {"static_duration": 122.0, "screenshot": ""},
                "network_disconnect_detected": False,
                "events": [],
                "chain_errors": [],
                "sub_errors": [],
                "log_lines": [],
            }

            recovered_sess = MagicMock()
            recovered_sess.maa_dir = base
            recovered_sess.base_dir = base
            recovered_sess.adb_path = "adb.exe"
            recovered_sess.adb_addr = "127.0.0.1:16384"
            recovered_sess.cancel_event = None
            recovered_sess.log_callback = logs.append
            recovered_sess.connect.return_value = True

            def _recovered_run(task_type, params, **_kw):
                if task_type == "StartUp":
                    return {"task_type": "StartUp", "ok": True, "cancelled": False, "events": [], "log_lines": []}
                return {
                    "task_type": task_type,
                    "ok": True,
                    "timed_out": False,
                    "cancelled": False,
                    "early_stopped": False,
                    "early_stop_reason": "",
                    "battle_freeze_detected": False,
                    "network_disconnect_detected": False,
                    "events": [{"message": "TaskChainCompleted", "details": {"taskchain": "Roguelike"}}],
                    "chain_errors": [],
                    "sub_errors": [],
                    "log_lines": [],
                }

            recovered_sess.run_single_task.side_effect = _recovered_run
            holder = {"session": first_sess}

            with patch.object(maa_runner, "_force_restart_game_client", return_value=True) as mock_restart, \
                 patch.object(maa_runner, "MaaSession", return_value=recovered_sess), \
                 patch("universal_engine.maa_runner.wait_interruptible", return_value=False):
                out = maa_runner.run_task_with_recovery(
                    holder,
                    "Roguelike",
                    {"theme": "JieGarden"},
                    cfg,
                    timeout_sec=0,
                    detect_battle_freeze=True,
                    battle_freeze_timeout_sec=120.0,
                )

            mock_restart.assert_called_once()
            first_sess.close.assert_called_once()
            self.assertIs(holder["session"], recovered_sess)
            self.assertTrue(out["ok"])
            self.assertTrue(out.get("battle_freeze_recovered"))
            self.assertEqual(out.get("battle_freeze_recoveries"), 1)
            self.assertTrue(any("[FREEZE]" in ln for ln in logs))

    def test_run_roguelike_task_skips_post_settlement_on_freeze_failure_or_recheck_abort(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cfg = {
                "roguelike": {
                    "theme": "JieGarden",
                    "mode": "Exp",
                    "auto_claim_rewards": True,
                    "auto_upgrade_tech_tree": True,
                    "battle_freeze_timeout_sec": 120,
                }
            }

            # Case A: Freeze recovery failed -> abort & skip post-settlement
            sess_a = MagicMock()
            sess_a.maa_dir = base
            sess_a.base_dir = base
            sess_a.adb_path = "adb.exe"
            sess_a.adb_addr = "127.0.0.1:16384"
            sess_a.cancel_event = None
            holder_a = {"session": sess_a}
            fail_res = {
                "task_type": "Roguelike",
                "ok": False,
                "timed_out": False,
                "cancelled": False,
                "freeze_recovery_failed": True,
                "error": "[FREEZE][自愈失败] 画面卡死重启恢复失败",
                "events": [],
                "chain_errors": [],
                "sub_errors": [],
                "log_lines": [],
            }
            with patch.object(stage_pilot, "dismiss_guide_popups", return_value={"dismissed_count": 0}), \
                 patch.object(maa_runner, "run_task_with_recovery", return_value=fail_res) as mock_run, \
                 patch.object(roguelike_ai_copilot, "run_roguelike_post_settlement") as mock_post:
                out_a = maa_runner.run_roguelike_task(holder_a, cfg, maa_dir=base, base_dir=base)
            mock_post.assert_not_called()
            self.assertFalse(out_a["ok"])
            self.assertTrue(out_a.get("freeze_recovery_failed"))
            # Confirm run_roguelike_task forwarded detect_battle_freeze & battle_freeze_timeout_sec
            _, kwargs = mock_run.call_args
            self.assertTrue(kwargs.get("detect_battle_freeze"))
            self.assertEqual(kwargs.get("battle_freeze_timeout_sec"), 120)

            # Case B: StartActionReCheck hit exec_times == max_times (manual restart kicked to home) -> skip post-settlement
            sess_b = MagicMock()
            sess_b.maa_dir = base
            sess_b.base_dir = base
            sess_b.adb_path = "adb.exe"
            sess_b.adb_addr = "127.0.0.1:16384"
            sess_b.cancel_event = None
            holder_b = {"session": sess_b}
            recheck_abort_res = {
                "task_type": "Roguelike",
                "ok": True,
                "timed_out": False,
                "cancelled": False,
                "events": [
                    {
                        "message": "SubTaskExtraInfo",
                        "details": {
                            "details": {"exec_times": 20, "max_times": 20, "task": "StartActionReCheck"},
                            "taskchain": "Roguelike",
                        },
                    },
                    {"message": "TaskChainCompleted", "details": {"taskchain": "Roguelike"}},
                ],
                "chain_errors": [],
                "sub_errors": [],
                "log_lines": [],
            }
            with patch.object(stage_pilot, "dismiss_guide_popups", return_value={"dismissed_count": 0}), \
                 patch.object(maa_runner, "run_task_with_recovery", return_value=recheck_abort_res), \
                 patch.object(roguelike_ai_copilot, "run_roguelike_post_settlement") as mock_post_b:
                out_b = maa_runner.run_roguelike_task(holder_b, cfg, maa_dir=base, base_dir=base)
            mock_post_b.assert_not_called()
            self.assertTrue(out_b["post_settlement"].get("skipped"))
            self.assertEqual(out_b["post_settlement"].get("skipped_reason"), "roguelike_aborted_on_recheck_limit")

    def test_gui_settings_roundtrip_mumu_ipc_and_battle_freeze_timeout(self):
        self.assertTrue(env_doctor.DEFAULT_LAUNCHER_CONFIG["emulator"]["mumu_ipc_screencap"])
        self.assertEqual(env_doctor.DEFAULT_LAUNCHER_CONFIG["roguelike"]["battle_freeze_timeout_sec"], 120)
        resolved = maa_runner.resolve_roguelike_settings(config={}, maa_dir=None)
        self.assertEqual(resolved["battle_freeze_timeout_sec"], 120)

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "launcher_config.json"
            eng = master_scheduler.MaaEngine(config_path=cfg_path)
            controller = launcher_gui.LauncherController(engine=eng, auto_start_refresh=False)
            api = launcher_gui.WebViewJsApi(controller)

            st0 = api.get_settings()
            self.assertTrue(st0["emulator"]["mumu_ipc_screencap"])
            self.assertTrue(st0["mumu_ipc_screencap"])
            self.assertEqual(st0["roguelike"]["battle_freeze_timeout_sec"], 120)
            self.assertEqual(st0["rl_battle_freeze_timeout_sec"], 120)

            with patch.object(controller, "_refresh_snapshot_async"):
                api.save_settings({
                    "emulator": {"mumu_ipc_screencap": False},
                    "roguelike": {"battle_freeze_timeout_sec": 90},
                })
            st1 = api.get_settings()
            self.assertFalse(st1["emulator"]["mumu_ipc_screencap"])
            self.assertFalse(st1["mumu_ipc_screencap"])
            self.assertEqual(st1["roguelike"]["battle_freeze_timeout_sec"], 90)
            self.assertEqual(st1["rl_battle_freeze_timeout_sec"], 90)

            html_text = (REPO_ROOT / "universal_engine" / "gui" / "web" / "index.html").read_text(encoding="utf-8")
            js_text = (REPO_ROOT / "universal_engine" / "gui" / "web" / "js" / "app.js").read_text(encoding="utf-8")
            self.assertIn("set-sw-mumu-ipc", html_text)
            self.assertIn("set-sw-mumu-ipc", js_text)
            self.assertIn("set-rl-freeze-timeout", html_text)
            self.assertIn("set-rl-freeze-timeout", js_text)


if __name__ == "__main__":
    unittest.main()
