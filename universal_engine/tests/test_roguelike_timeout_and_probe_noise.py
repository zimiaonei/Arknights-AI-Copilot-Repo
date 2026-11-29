import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from universal_engine import launcher_gui, maa_runner, master_scheduler, roguelike_ai_copilot, stage_pilot
from universal_engine.utils import env_doctor


class TestRoguelikeTimeoutAndProbeNoise(unittest.TestCase):
    def test_run_single_task_zero_timeout_means_unlimited(self):
        """timeout_sec=0 must disable total timeout instead of timing out immediately."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            logs = []
            sess = maa_runner.MaaSession(maa_dir=base, config={}, base_dir=base, log_callback=logs.append)

            class _FakeAsst:
                def __init__(self, session):
                    self.session = session
                    self.polls = 0
                    self.stopped = False

                def append_task(self, t, p):
                    return 1

                def start(self):
                    return True

                def running(self):
                    if self.stopped:
                        return False
                    self.polls += 1
                    if self.polls >= 3:
                        self.session.events.append({
                            "ts": time.time(),
                            "message": "TaskChainCompleted",
                            "details": {"taskchain": "Roguelike", "taskid": 1},
                        })
                        return False
                    return True

                def stop(self):
                    self.stopped = True

            fake_asst = _FakeAsst(sess)
            sess._asst = fake_asst

            # Simulate 10000s elapsed while timeout_sec=0
            clock = iter([1000.0, 11000.0, 11001.0, 11002.0, 11003.0, 11004.0])
            with patch("universal_engine.maa_runner.time.time", side_effect=lambda: next(clock, 11010.0)), \
                 patch("universal_engine.maa_runner.wait_interruptible", return_value=False):
                res = sess.run_single_task("Roguelike", {"theme": "Sarkaz"}, timeout_sec=0)

            self.assertFalse(fake_asst.stopped)
            self.assertFalse(res["timed_out"])
            self.assertTrue(res["ok"])
            self.assertFalse(any("超时" in ln for ln in logs))

    def test_resolve_roguelike_settings_defaults_to_unlimited_and_preserves_zero(self):
        resolved_default = maa_runner.resolve_roguelike_settings(config={}, maa_dir=None)
        self.assertEqual(resolved_default["timeout_sec"], 0)
        self.assertEqual(env_doctor.DEFAULT_LAUNCHER_CONFIG["roguelike"]["timeout_sec"], 0)

        resolved_zero = maa_runner.resolve_roguelike_settings(
            config={"roguelike": {"timeout_sec": 0}},
            maa_dir=None,
        )
        self.assertEqual(resolved_zero["timeout_sec"], 0)

        resolved_positive = maa_runner.resolve_roguelike_settings(
            config={"roguelike": {"timeout_sec": 14400}},
            maa_dir=None,
        )
        self.assertEqual(resolved_positive["timeout_sec"], 14400)

    def test_run_roguelike_task_skips_post_settlement_when_timed_out(self):
        """When Roguelike stops due to timeout mid-run, do not OCR lobby rewards/tech tree."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            logs = []
            sess = MagicMock()
            sess.maa_dir = base
            sess.base_dir = base
            sess.adb_path = "adb.exe"
            sess.adb_addr = "127.0.0.1:16384"
            sess.cancel_event = None
            holder = {"session": sess}

            timed_out_res = {
                "task_type": "Roguelike",
                "ok": False,
                "timed_out": True,
                "cancelled": False,
                "elapsed": 7200.1,
                "events": [],
                "chain_errors": [],
                "sub_errors": [],
                "log_lines": [],
            }
            cfg = {
                "roguelike": {
                    "theme": "Sarkaz",
                    "mode": "Exp",
                    "auto_claim_rewards": True,
                    "auto_upgrade_tech_tree": True,
                    "timeout_sec": 7200,
                }
            }
            with patch.object(stage_pilot, "dismiss_guide_popups", return_value={"dismissed_count": 0}), \
                 patch.object(maa_runner, "run_task_with_recovery", return_value=timed_out_res), \
                 patch.object(roguelike_ai_copilot, "run_roguelike_post_settlement") as mock_post:
                out = maa_runner.run_roguelike_task(
                    holder, cfg, maa_dir=base, base_dir=base, log_callback=logs.append
                )

            mock_post.assert_not_called()
            self.assertTrue(out["metrics"]["timed_out"])
            self.assertTrue(out["post_settlement"].get("skipped"))
            self.assertEqual(out["post_settlement"].get("skipped_reason"), "roguelike_timed_out_in_run")
            self.assertTrue(any("[RL-POST]" in ln and "超时" in ln for ln in logs))

    def test_benign_roguelike_probe_subtask_errors_are_suppressed_from_logs_and_disconnect_probe(self):
        """Benign Roguelike zero-retry UI probe SubTaskErrors must not spam error logs or trigger disconnect OCR."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            logs = []
            sess = maa_runner.MaaSession(maa_dir=base, config={}, base_dir=base, log_callback=logs.append)
            sess.adb_path = "adb.exe"
            sess.adb_addr = "127.0.0.1:16384"

            benign_payloads = [
                {"class": "asst::ProcessTask", "details": {}, "first": ["Roguelike@HpFlag"], "pre_task": "", "subtask": "ProcessTask", "taskchain": "Roguelike", "taskid": 4},
                {"class": "asst::ProcessTask", "details": {}, "first": ["Sarkaz@Roguelike@StageTraderRefresh"], "pre_task": "", "subtask": "ProcessTask", "taskchain": "Roguelike", "taskid": 4},
                {"class": "asst::ProcessTask", "details": {}, "first": ["Sarkaz@Roguelike@WaitForStartButtonClicked"], "pre_task": "", "subtask": "ProcessTask", "taskchain": "Roguelike", "taskid": 4},
                {"class": "asst::ProcessTask", "details": {}, "first": ["Roguelike@TutorialButton"], "pre_task": "", "subtask": "ProcessTask", "taskchain": "Roguelike", "taskid": 4},
            ]
            for d in benign_payloads:
                sess._handle_live_event("SubTaskError", d)

            # None of the benign probe callbacks should emit [MAA:SubTaskError]
            self.assertFalse(any("[MAA:SubTaskError]" in ln for ln in logs), f"Unexpected logs: {logs}")

            # Real Roguelike Begin SubTaskError MUST still be logged
            real_begin_err = {
                "class": "asst::ProcessTask",
                "details": {},
                "first": ["Sarkaz@Roguelike@Begin"],
                "pre_task": "",
                "subtask": "ProcessTask",
                "taskchain": "Roguelike",
                "taskid": 4,
            }
            sess._handle_live_event("SubTaskError", real_begin_err)
            self.assertTrue(any("[MAA:SubTaskError]" in ln and "Sarkaz@Roguelike@Begin" in ln for ln in logs))

            # During run_single_task, multiple benign probes must NOT trigger ADB disconnect probe or populate sub_errors
            class _FakeAsstProbes:
                def __init__(self, session):
                    self.session = session
                    self.polls = 0
                    self.stopped = False

                def append_task(self, t, p):
                    return 4

                def start(self):
                    return True

                def running(self):
                    if self.stopped:
                        return False
                    self.polls += 1
                    if self.polls == 1:
                        now = time.time()
                        for d in benign_payloads:
                            self.session.events.append({"ts": now, "message": "SubTaskError", "details": d})
                    if self.polls >= 2:
                        self.session.events.append({
                            "ts": time.time(),
                            "message": "TaskChainCompleted",
                            "details": {"taskchain": "Roguelike", "taskid": 4},
                        })
                        return False
                    return True

                def stop(self):
                    self.stopped = True

            sess._asst = _FakeAsstProbes(sess)
            with patch.object(stage_pilot, "probe_network_disconnect_via_adb") as mock_net_probe, \
                 patch("universal_engine.maa_runner.wait_interruptible", return_value=False):
                res = sess.run_single_task("Roguelike", {"theme": "Sarkaz"}, timeout_sec=0)

            mock_net_probe.assert_not_called()
            self.assertTrue(res["ok"])
            self.assertEqual(res["sub_errors"], [])

    def test_gui_settings_roundtrip_roguelike_task_timeout_sec(self):
        """GUI get_settings / save_settings must expose and persist roguelike.timeout_sec without colliding with ai timeout."""
        LauncherController = getattr(launcher_gui, "LauncherController", None)
        WebViewJsApi = getattr(launcher_gui, "WebViewJsApi", None)
        self.assertIsNotNone(LauncherController)
        self.assertIsNotNone(WebViewJsApi)

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "launcher_config.json"
            eng = master_scheduler.MaaEngine(config_path=cfg_path)
            controller = LauncherController(engine=eng, auto_start_refresh=False)
            api = WebViewJsApi(controller)

            st0 = api.get_settings()
            self.assertIn("timeout_sec", st0["roguelike"])
            self.assertEqual(st0["roguelike"]["timeout_sec"], 0)
            self.assertEqual(st0["rl_task_timeout_sec"], 0)
            self.assertEqual(st0["ai"]["timeout_sec"], 30)

            with patch.object(controller, "_refresh_snapshot_async"):
                api.save_settings({
                    "roguelike": {"timeout_sec": 14400, "ai_decision_timeout_sec": 60.0},
                    "ai": {"timeout_sec": 40},
                })
            st1 = api.get_settings()
            self.assertEqual(st1["roguelike"]["timeout_sec"], 14400)
            self.assertEqual(st1["rl_task_timeout_sec"], 14400)
            self.assertEqual(st1["roguelike"]["ai_decision_timeout_sec"], 60.0)
            self.assertEqual(st1["rl_timeout_sec"], 60.0)
            self.assertEqual(st1["ai"]["timeout_sec"], 40)
            self.assertEqual(st1["timeout_sec"], 40)

            # Set back to 0 (unlimited) via nested and flat keys
            with patch.object(controller, "_refresh_snapshot_async"):
                api.save_settings({"roguelike": {"timeout_sec": 0}})
            st2 = api.get_settings()
            self.assertEqual(st2["roguelike"]["timeout_sec"], 0)
            self.assertEqual(st2["rl_task_timeout_sec"], 0)

            # Verify HTML & JS contain the new control id
            html_text = (REPO_ROOT / "universal_engine" / "gui" / "web" / "index.html").read_text(encoding="utf-8")
            js_text = (REPO_ROOT / "universal_engine" / "gui" / "web" / "js" / "app.js").read_text(encoding="utf-8")
            self.assertIn("set-rl-task-timeout", html_text)
            self.assertIn("set-rl-task-timeout", js_text)


if __name__ == "__main__":
    unittest.main()
