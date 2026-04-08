import time
import unittest

from fastapi.testclient import TestClient

from debug_panel import (
    build_runtime_event,
    build_summary_event,
    configure_debug_hub,
    get_debug_hub,
    publish_runtime_event,
    publish_summary_event,
)
from debug_panel.server import create_debug_app


class DebugHubTests(unittest.TestCase):
    def setUp(self):
        self.hub = get_debug_hub()
        self.hub.reset()
        configure_debug_hub(enabled=True, buffer_events=3, end_ttl_s=0.1)

    def tearDown(self):
        self.hub.reset()

    def test_event_builders_normalize_shape(self):
        summary = build_summary_event(
            1,
            "call-a",
            "CALL_START",
            {"state": "saludo", "text": "Hola"},
            ts_iso="2026-03-30T00:00:00+00:00",
        ).as_dict()
        runtime = build_runtime_event(
            2,
            "call-a",
            "think_done",
            {"think_ms": 123},
            ts_iso="2026-03-30T00:00:01+00:00",
            phase="THINK",
            agent_state="conversacion",
            turn_id=4,
            epoch=7,
        ).as_dict()

        self.assertEqual(summary["stream"], "summary")
        self.assertEqual(summary["kind"], "call_start")
        self.assertEqual(summary["agent_state"], "saludo")
        self.assertEqual(runtime["stream"], "runtime")
        self.assertEqual(runtime["kind"], "think_done")
        self.assertEqual(runtime["phase"], "THINK")
        self.assertEqual(runtime["turn_id"], 4)
        self.assertEqual(runtime["epoch"], 7)

    def test_buffer_limit_and_snapshot_updates(self):
        publish_summary_event("CALL_START", "call-a", {"from_number": "111", "to_number": "222"})
        publish_summary_event("USER", "call-a", {"state": "conversacion", "text": "hola"})
        publish_runtime_event(
            "call-a",
            "think_done",
            {"think_ms": 120},
            phase="THINK",
            agent_state="conversacion",
            turn_id=2,
            epoch=3,
        )
        publish_runtime_event(
            "call-a",
            "tts_ready",
            {"tts_ms": 40},
            phase="SPEAK",
            agent_state="conversacion",
            turn_id=2,
            epoch=3,
        )

        payload = self.hub.get_call("call-a")
        self.assertIsNotNone(payload)
        self.assertEqual(payload["call"]["from_number"], "111")
        self.assertEqual(payload["call"]["to_number"], "222")
        self.assertEqual(payload["call"]["last_user_text"], "hola")
        self.assertEqual(len(payload["events"]), 3)
        self.assertEqual(payload["events"][-1]["kind"], "tts_ready")

    def test_register_call_accepts_explicit_status_without_crashing(self):
        self.hub.register_call("call-a", status="active", from_number="111", to_number="222")

        payload = self.hub.get_call("call-a")
        self.assertIsNotNone(payload)
        self.assertEqual(payload["call"]["status"], "active")
        self.assertEqual(payload["call"]["from_number"], "111")

    def test_call_is_purged_after_ttl(self):
        publish_summary_event("CALL_START", "call-a", {"from_number": "111", "to_number": "222"})
        publish_summary_event("CALL_END", "call-a", {"duration_s": 12.3})

        time.sleep(0.15)
        purged = self.hub.cleanup_expired_calls()

        self.assertIn("call-a", purged)
        self.assertIsNone(self.hub.get_call("call-a"))


class DebugApiTests(unittest.TestCase):
    def setUp(self):
        self.hub = get_debug_hub()
        self.hub.reset()
        configure_debug_hub(enabled=True, buffer_events=10, end_ttl_s=1)
        self.app = create_debug_app()

    def tearDown(self):
        self.hub.reset()

    def test_http_endpoints_and_websocket_bootstrap(self):
        publish_summary_event("CALL_START", "call-a", {"from_number": "111", "to_number": "222"})
        publish_runtime_event(
            "call-a",
            "think_done",
            {"think_ms": 200},
            phase="THINK",
            agent_state="conversacion",
            turn_id=1,
            epoch=1,
        )

        with TestClient(self.app) as client:
            calls_response = client.get("/debug/api/calls")
            self.assertEqual(calls_response.status_code, 200)
            self.assertEqual(calls_response.json()["calls"][0]["call_id"], "call-a")

            detail_response = client.get("/debug/api/calls/call-a")
            self.assertEqual(detail_response.status_code, 200)
            self.assertEqual(detail_response.json()["call"]["from_number"], "111")
            self.assertEqual(detail_response.json()["events"][-1]["kind"], "think_done")

            with client.websocket_connect("/debug/ws?call_id=call-a") as websocket:
                bootstrap = websocket.receive_json()
                self.assertEqual(bootstrap["type"], "bootstrap")
                self.assertEqual(bootstrap["call"]["call_id"], "call-a")
                self.assertEqual(bootstrap["events"][-1]["kind"], "think_done")

                publish_runtime_event(
                    "call-b",
                    "think_done",
                    {"think_ms": 999},
                    phase="THINK",
                    agent_state="conversacion",
                    turn_id=9,
                    epoch=9,
                )
                publish_runtime_event(
                    "call-a",
                    "tts_ready",
                    {"tts_ms": 33},
                    phase="SPEAK",
                    agent_state="conversacion",
                    turn_id=1,
                    epoch=1,
                )

                message = websocket.receive_json()
                self.assertEqual(message["type"], "event")
                self.assertEqual(message["event"]["call_id"], "call-a")
                self.assertEqual(message["event"]["kind"], "tts_ready")


if __name__ == "__main__":
    unittest.main()
