"""Tests for free-tier Gemini quota failover, thought filtering, and tool calling."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import gemini as gemini_mod
from core import llm_client


class TestFreeQuotaResilience(unittest.TestCase):
    def setUp(self):
        if hasattr(llm_client.call_unified, "_gemini_model_cooldowns"):
            llm_client.call_unified._gemini_model_cooldowns.clear()
        cd_file = Path(__file__).resolve().parent.parent / "memory" / "model_cooldowns.json"
        if cd_file.exists():
            cd_file.unlink()

    def test_429_triggers_failover_to_free_gemma_and_strips_thought_parts(self):
        resp_429 = MagicMock()
        resp_429.status_code = 429
        resp_429.text = json.dumps({
            "error": {
                "code": 429,
                "status": "RESOURCE_EXHAUSTED",
                "message": "Quota exceeded limit: 20, model: gemini-3.6-flash",
                "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "55363s"}],
            }
        })

        resp_200 = MagicMock()
        resp_200.status_code = 200
        resp_200.json.return_value = {
            "candidates": [{
                "content": {
                    "parts": [
                        {"text": "Internal reasoning hidden", "thought": True},
                        {"text": "All systems operational, Boss."},
                    ]
                }
            }]
        }

        calls = []

        def fake_post(url, headers=None, json=None, timeout=None):
            calls.append((url, headers))
            # Simulate 429 on first model(s), 200 when reaching flash-lite or gemma-4
            if "gemini-3.6-flash" in url or "gemini-3.5-flash:" in url:
                return resp_429
            return resp_200

        with (
            patch("memory.config_manager.get_ai_provider", return_value="gemini"),
            patch("memory.config_manager.get_ai_model", return_value="gemini-3.6-flash"),
            patch("memory.config_manager.get_gemini_key", return_value="TEST_DUMMY_KEY_DO_NOT_LEAK"),
            patch("memory.config_manager.get_provider_key", return_value="TEST_DUMMY_KEY_DO_NOT_LEAK"),
            patch("memory.config_manager.get_provider_url", return_value=""),
            patch("requests.get", side_effect=RuntimeError("skip live discovery in unit test")),
            patch("requests.post", side_effect=fake_post),
        ):
            res = llm_client.call_unified("Status report?", provider="gemini", model="gemini-3.6-flash")

        self.assertEqual(res["content"], "All systems operational, Boss.")
        self.assertGreaterEqual(len(calls), 2)
        # Ensure API key never put in query string
        for url, hdrs in calls:
            self.assertNotIn("TEST_DUMMY_KEY_DO_NOT_LEAK", url)
            self.assertEqual(hdrs.get("x-goog-api-key"), "TEST_DUMMY_KEY_DO_NOT_LEAK")
        # Ensure 3.6-flash is cooled down so subsequent calls skip it
        self.assertIn("gemini-3.6-flash", llm_client.call_unified._gemini_model_cooldowns)

    def test_parses_native_gemini_function_call(self):
        resp_fc = MagicMock()
        resp_fc.status_code = 200
        resp_fc.json.return_value = {
            "candidates": [{
                "content": {
                    "parts": [
                        {"functionCall": {"name": "system_status", "args": {}}}
                    ]
                }
            }]
        }
        tools = [{"name": "system_status", "description": "Get CPU usage", "parameters": {"type": "OBJECT", "properties": {}}}]

        with (
            patch("memory.config_manager.get_gemini_key", return_value="DUMMY_KEY"),
            patch("memory.config_manager.get_provider_key", return_value="DUMMY_KEY"),
            patch("memory.config_manager.get_provider_url", return_value=""),
            patch("requests.get", side_effect=RuntimeError("offline")),
            patch("requests.post", return_value=resp_fc),
        ):
            res = llm_client.call_unified("Check status", tools=tools, provider="gemini", model="gemini-3.5-flash-lite")

        self.assertEqual(len(res["tool_calls"]), 1)
        self.assertEqual(res["tool_calls"][0]["function"]["name"], "system_status")

    def test_gemini_py_quota_cooldown_parses_retry_delay(self):
        cd = gemini_mod._quota_cooldown_for_error('RESOURCE_EXHAUSTED "retryDelay": "55363s" free_tier_requests')
        self.assertGreaterEqual(cd, 3600.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
