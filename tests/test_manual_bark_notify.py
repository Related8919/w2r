import json
import tempfile
import unittest
from pathlib import Path

from scripts.manual_version_monitor import build_region_targets, send_bark


class RecordingSession:
    def __init__(self, status=200):
        self.calls = []
        self.status = status

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return self

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return self

    @property
    def status_code(self):
        return self.status

    def json(self):
        return {"code": 200}


class BarkPayloadTests(unittest.TestCase):
    def send(self, body):
        session = RecordingSession()
        mode = send_bark(
            session, "https://api.day.app", "test-token", "Model 3 大陆版 2026.40",
            body, "https://github.com/example/repo/actions/runs/12/artifacts/34",
            "车主手册", 30,
        )
        self.assertEqual(session.calls[0][0], "POST")
        self.assertEqual(session.calls[0][1], "https://api.day.app/push")
        payload = json.loads(session.calls[0][2]["data"].decode("utf-8"))
        self.assertEqual(payload["device_key"], "test-token")
        self.assertNotIn("test-token", session.calls[0][1])
        return mode, payload, session

    def test_short_summary_is_sent_as_utf8_json_without_truncation(self):
        mode, payload, session = self.send("短摘要：新增一项功能。")
        self.assertEqual(mode, "full")
        self.assertEqual(payload["body"], "短摘要：新增一项功能。")
        self.assertLessEqual(len(session.calls[0][2]["data"]), 2048)

    def test_long_summary_uses_only_title_and_artifact_link(self):
        mode, payload, session = self.send("完整摘要" * 1000)
        self.assertEqual(mode, "link")
        self.assertNotIn("完整摘要", payload["body"])
        self.assertIn("Artifact", payload["body"])
        self.assertEqual(payload["title"], "Model 3 大陆版 2026.40")
        self.assertTrue(payload["url"].endswith("/artifacts/34"))
        self.assertEqual(len(session.calls), 1)
        self.assertLessEqual(len(session.calls[0][2]["data"]), 2048)

    def test_switch_uses_utf8_bytes_not_character_count(self):
        self.assertEqual(self.send("a" * 600)[0], "full")
        self.assertEqual(self.send("🚗" * 600)[0], "link")


class NotificationBundleTests(unittest.TestCase):
    def notifier(self):
        try:
            from scripts import manual_bark_notify
        except ImportError:
            self.fail("Artifact notification preparation is not implemented")
        return manual_bark_notify

    def event(self, key="model3_cn"):
        return {
            "target_key": key, "title": "Model 3 大陆版 软件版本：2026.40",
            "body": "完整摘要" * 1000, "description": "完整摘要\n\n* 新增功能",
            "pdf_url": "https://manual.example.cn/Owners_Manual.pdf",
            "version": "软件版本：2026.40",
        }

    def test_artifact_keeps_full_details_and_rejects_unsafe_names(self):
        notifier = self.notifier()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            notifier.prepare_bundle([self.event()], root)
            data = json.loads((root / "notifications.json").read_text())
            self.assertEqual(data["notifications"][0]["body"], "完整摘要" * 1000)
            detail = (root / "model3_cn.md").read_text()
            self.assertIn("完整摘要", detail)
            self.assertIn("* 新增功能", detail)
            self.assertIn("https://manual.example.cn/Owners_Manual.pdf", detail)
            with self.assertRaises(ValueError):
                notifier.prepare_bundle([self.event("../escape")], root)

    def test_replay_selects_only_targets_from_latest_source_run(self):
        notifier = self.notifier()
        targets = []
        for model in ("model3", "modely"):
            targets.extend(build_region_targets(
                model, model, f"https://manual.example.cn/{model}/zh_cn/",
                Path(f"{model}.xml"), f"{model}.pdf", f"{model}-hk.pdf",
            ))
        state = {"schema_version": 2, "targets": {}}
        for target in targets:
            latest = target.region_code == "cn"
            state["targets"][target.key] = {
                "version": "版本：1", "rss_description": "完整摘要",
                "pdf_url": "https://manual.example.cn/Owners_Manual.pdf",
                "source_run": {"id": 20 if latest else 19,
                               "number": 15 if latest else 14, "attempt": 1},
            }
        original = json.dumps(state, sort_keys=True)
        events = notifier.notifications_from_state(state, targets, "手册更新")
        self.assertEqual([e["target_key"] for e in events], ["model3_cn", "modely_cn"])
        self.assertEqual(json.dumps(state, sort_keys=True), original)

    def test_bark_failure_warns_once_per_target_without_retry(self):
        notifier = self.notifier()
        session = RecordingSession(status=431)
        results = notifier.send_notifications(
            [self.event(), self.event("modely_cn")], session,
            "https://api.day.app", "test-token", "手册",
            "https://github.com/example/repo/actions/runs/12/artifacts/34", 30, 2048,
        )
        self.assertEqual(results, {"model3_cn": "failed", "modely_cn": "failed"})
        self.assertEqual(len(session.calls), 2)

    def test_dry_run_never_sends_notifications(self):
        notifier = self.notifier()
        session = RecordingSession()
        results = notifier.send_notifications(
            [self.event()], session, "https://api.day.app", "test-token", "手册",
            "https://github.com/example/repo/actions/runs/12/artifacts/34", 30, 2048,
            dry_run=True,
        )
        self.assertEqual(results, {"model3_cn": "dry_run"})
        self.assertEqual(session.calls, [])


if __name__ == "__main__":
    unittest.main()
