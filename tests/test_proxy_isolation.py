"""Unit tests for proxy_isolation privacy zone enforcement."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from sciresearch_guardrails.proxy_isolation import (
    apply_hardening,
    assert_zone_isolation,
    build_isolated_config,
    detect_key_env_names,
)


class ProxyIsolationTests(unittest.TestCase):
    def test_valid_isolated_config_and_key_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            env_path = tmp_dir / ".env"
            env_path.write_text(
                "CLOSED_ZONE_API_KEY=secret_value_1\nCLOSED_ZONE_API_KEY_2=secret_value_2\n",
                encoding="utf-8",
            )
            keys = detect_key_env_names(env_path)
            self.assertEqual(keys, ["CLOSED_ZONE_API_KEY", "CLOSED_ZONE_API_KEY_2"])

            cfg, preserved = build_isolated_config({"general_settings": {"port": 4000}}, keys)
            self.assertEqual(preserved, [])
            assert_zone_isolation(cfg)
            self.assertEqual(cfg["general_settings"]["port"], 4000)

            target_yaml = tmp_dir / "config.yaml"
            res = apply_hardening(target_yaml, keys_arg="auto", dry_run=False)
            self.assertEqual(res["keys"], ["CLOSED_ZONE_API_KEY", "CLOSED_ZONE_API_KEY_2"])
            self.assertTrue(target_yaml.is_file())
            content = target_yaml.read_text(encoding="utf-8")
            self.assertNotIn("secret_value_1", content)

    def test_cross_zone_violations_raise_assertion(self) -> None:
        bad_endpoint_cfg = {
            "model_list": [
                {
                    "model_name": "closed-research",
                    "litellm_params": {
                        "model": "openai/gpt-4o-mini",
                        "api_base": "http://127.0.0.1:4100/v1",
                    },
                }
            ],
            "router_settings": {"fallbacks": []},
        }
        with self.assertRaises(AssertionError):
            assert_zone_isolation(bad_endpoint_cfg)

        bad_fallback_cfg = {
            "model_list": [
                {
                    "model_name": "closed-research",
                    "litellm_params": {
                        "model": "anthropic/claude-sonnet-4-20250514",
                        "api_base": "https://api.example",
                    },
                }
            ],
            "router_settings": {"fallbacks": [{"closed-research": ["open-web"]}]},
        }
        with self.assertRaises(AssertionError):
            assert_zone_isolation(bad_fallback_cfg)


if __name__ == "__main__":
    unittest.main()
