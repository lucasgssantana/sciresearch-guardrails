"""Privacy zone isolation and healthcheck utilities for local LiteLLM proxies."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import yaml

MANAGED_CLOSED_ALIASES = {
    "closed-research",
    "closed-tools",
    "closed-reasoning",
    "closed-fast",
}

MANAGED_OPEN_ALIASES = {
    "open-web",
}

MANAGED_ALL_ALIASES = MANAGED_CLOSED_ALIASES | MANAGED_OPEN_ALIASES
FORBIDDEN_CLOSED_MARKERS = ("open-", "free-", "open_zone", "public-router", ":4100", ":8085")
KEY_CANDIDATES = ("CLOSED_ZONE_API_KEY", "CLOSED_ZONE_API_KEY_2", "CLOSED_ZONE_API_KEY_3")


def detect_key_env_names(env_path: Path) -> list[str]:
    """Read declared CLOSED_ZONE_API_KEY* variable names from .env without reading values."""
    default_keys = ["CLOSED_ZONE_API_KEY"]
    if not env_path.is_file():
        return default_keys

    found: set[str] = set()
    try:
        for line in env_path.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            var_name, val_part = stripped.split("=", 1)
            var_name = var_name.strip()
            if var_name in KEY_CANDIDATES and val_part.strip():
                found.add(var_name)
    except OSError:
        return default_keys

    ordered = [k for k in KEY_CANDIDATES if k in found]
    return ordered if ordered else default_keys


def _build_key_names(keys_arg: str, env_path: Path) -> list[str]:
    if keys_arg == "auto":
        return detect_key_env_names(env_path)
    n = int(keys_arg)
    return list(KEY_CANDIDATES[: max(1, min(3, n))])


def build_isolated_config(
    existing_cfg: dict[str, Any] | None,
    key_names: list[str],
) -> tuple[dict[str, Any], list[str]]:
    """Construct a LiteLLM config with strict Closed Zone vs. Open Zone isolation."""
    base_cfg = existing_cfg or {}
    preserved_models: list[dict[str, Any]] = []
    preserved_names: list[str] = []

    for entry in base_cfg.get("model_list") or []:
        mname = str(entry.get("model_name", ""))
        if mname and mname not in MANAGED_ALL_ALIASES:
            preserved_models.append(entry)
            if mname not in preserved_names:
                preserved_names.append(mname)

    managed_models: list[dict[str, Any]] = []
    for alias in ("closed-research", "closed-tools"):
        for kname in key_names:
            managed_models.append(
                {
                    "model_name": alias,
                    "litellm_params": {
                        "model": "anthropic/claude-sonnet-4-20250514",
                        "api_base": "os.environ/CLOSED_ZONE_API_BASE",
                        "api_key": f"os.environ/{kname}",
                        "timeout": 300,
                        "stream_timeout": 180,
                    },
                }
            )

    managed_models.extend(
        [
            {
                "model_name": "closed-reasoning",
                "litellm_params": {
                    "model": "anthropic/claude-sonnet-4-20250514",
                    "api_base": "os.environ/CLOSED_ZONE_API_BASE",
                    "api_key": f"os.environ/{key_names[0]}",
                    "timeout": 300,
                    "stream_timeout": 180,
                },
            },
            {
                "model_name": "closed-fast",
                "litellm_params": {
                    "model": "anthropic/claude-haiku-4-20250514",
                    "api_base": "os.environ/CLOSED_ZONE_API_BASE",
                    "api_key": f"os.environ/{key_names[0]}",
                    "timeout": 180,
                    "stream_timeout": 120,
                },
            },
            {
                "model_name": "open-web",
                "litellm_params": {
                    "model": "openai/gpt-4o-mini",
                    "api_base": "os.environ/OPEN_ZONE_API_BASE",
                    "api_key": "os.environ/OPEN_ZONE_API_KEY",
                    "timeout": 60,
                },
            },
        ]
    )

    final_cfg: dict[str, Any] = {}
    for k, v in base_cfg.items():
        if k not in {"litellm_settings", "model_list", "router_settings"}:
            final_cfg[k] = v

    existing_litellm = dict(base_cfg.get("litellm_settings") or {})
    existing_litellm.update(
        {"drop_params": True, "cache": False, "set_verbose": False, "request_timeout": 360}
    )
    final_cfg["litellm_settings"] = existing_litellm
    final_cfg["model_list"] = managed_models + preserved_models

    existing_fbs = (base_cfg.get("router_settings") or {}).get("fallbacks") or []
    custom_fbs: list[dict[str, Any]] = []
    for fb in existing_fbs:
        if isinstance(fb, dict):
            filtered = {k: v for k, v in fb.items() if k not in MANAGED_ALL_ALIASES}
            if filtered:
                custom_fbs.append(filtered)

    managed_fbs: list[dict[str, list[str]]] = [
        {"closed-research": ["closed-fast"]},
        {"closed-tools": ["closed-fast"]},
        {"closed-reasoning": ["closed-research"]},
    ]
    open_fb_targets: list[str] = [a for a in ("free-auto", "free-fast") if a in preserved_names]
    if open_fb_targets:
        managed_fbs.append({"open-web": open_fb_targets})

    final_cfg["router_settings"] = {
        "routing_strategy": "least-busy",
        "num_retries": 1,
        "allowed_fails": 2,
        "cooldown_time": 30,
        "retry_after": 8,
        "fallbacks": managed_fbs + custom_fbs,
    }

    assert_zone_isolation(final_cfg)
    return final_cfg, preserved_names


def assert_zone_isolation(cfg: dict[str, Any]) -> None:
    """Enforce fail-closed isolation so Closed Zone aliases never route to Open Zone targets."""
    model_list = cfg.get("model_list") or []
    for entry in model_list:
        name = str(entry.get("model_name", ""))
        if name in MANAGED_CLOSED_ALIASES or name.startswith("closed-"):
            params = entry.get("litellm_params") or {}
            serialized = (
                f"{params.get('model', '')} {params.get('api_base', '')} {params.get('api_key', '')}".lower()
            )
            for bad in FORBIDDEN_CLOSED_MARKERS:
                if bad in serialized:
                    raise AssertionError(
                        f"Privacy zone violation in model_list['{name}']: forbidden marker '{bad}'."
                    )

    fallbacks = (cfg.get("router_settings") or {}).get("fallbacks") or []
    for fb_map in fallbacks:
        if not isinstance(fb_map, dict):
            continue
        for src_alias, targets in fb_map.items():
            if src_alias in MANAGED_CLOSED_ALIASES or str(src_alias).startswith("closed-"):
                for tgt in targets:
                    tgt_l = str(tgt).lower()
                    is_forbidden_prefix = any(tgt_l.startswith(p) for p in ("free-", "open-"))
                    is_closed = tgt_l in MANAGED_CLOSED_ALIASES or tgt_l.startswith("closed-")
                    if is_forbidden_prefix or not is_closed:
                        raise AssertionError(
                            f"Privacy zone violation in fallback of '{src_alias}': "
                            f"target '{tgt}' is outside Closed Zone."
                        )


def apply_hardening(
    target_path: Path,
    keys_arg: str = "auto",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Generate, validate, and optionally write an isolated LiteLLM YAML configuration."""
    env_path = target_path.parent / ".env"
    key_names = _build_key_names(keys_arg, env_path)

    existing_cfg: dict[str, Any] = {}
    if target_path.is_file():
        loaded = yaml.safe_load(target_path.read_text(encoding="utf-8-sig"))
        if isinstance(loaded, dict):
            existing_cfg = loaded

    final_cfg, preserved_names = build_isolated_config(existing_cfg, key_names)
    yaml_text = yaml.safe_dump(final_cfg, sort_keys=False, allow_unicode=True, default_flow_style=False)
    reparsed = yaml.safe_load(yaml_text)
    if not isinstance(reparsed, dict):
        raise ValueError("Serialized YAML config did not parse back into a dictionary.")
    assert_zone_isolation(reparsed)

    backup_path: Path | None = None
    if not dry_run:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        if target_path.is_file():
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup_path = target_path.with_name(f"config.yaml.bak_{ts}")
            shutil.copy2(target_path, backup_path)
        target_path.write_text(yaml_text, encoding="utf-8", newline="\n")

    return {
        "target": str(target_path),
        "keys": key_names,
        "preserved_aliases": preserved_names,
        "dry_run": dry_run,
        "backup": str(backup_path) if backup_path else "",
    }


def check_proxy_health(base_url: str = "http://127.0.0.1:4000") -> int:
    """Check liveliness, latency, and active Closed/Open Zone aliases on a LiteLLM proxy."""
    base = base_url.rstrip("/")
    master_key = os.environ.get("LITELLM_MASTER_KEY", "")
    headers = {"Authorization": f"Bearer {master_key}"} if master_key else {}

    with httpx.Client(timeout=5.0) as client:
        try:
            t0 = time.perf_counter()
            r_live = client.get(f"{base}/health/liveliness")
            lat_ms = (time.perf_counter() - t0) * 1000.0
            print(f"[Proxy Health] {base}/health/liveliness -> HTTP {r_live.status_code} ({lat_ms:.1f} ms)")
        except httpx.HTTPError as exc:
            print(f"[Proxy Offline] Connection failed for {base}: {exc}", file=sys.stderr)
            return 1

        try:
            t0 = time.perf_counter()
            r_mod = client.get(f"{base}/v1/models", headers=headers)
            lat_mod = (time.perf_counter() - t0) * 1000.0
            if r_mod.status_code == 200:
                ids = {str(m.get("id")) for m in r_mod.json().get("data", [])}
                closed_ok = [a for a in sorted(MANAGED_CLOSED_ALIASES) if a in ids]
                open_ok = [a for a in sorted(MANAGED_OPEN_ALIASES) if a in ids]
                print(f"[Active Models] HTTP 200 ({lat_mod:.1f} ms) | Total: {len(ids)}")
                print(f"  Closed Zone: {closed_ok}")
                print(f"  Open Zone:   {open_ok}")
            else:
                print(
                    f"[Models] HTTP {r_mod.status_code} ({lat_mod:.1f} ms). "
                    "Set LITELLM_MASTER_KEY if authentication is enabled."
                )
        except httpx.HTTPError as exc:
            print(f"[Warning /v1/models] {exc}", file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="LiteLLM privacy zone isolation and healthcheck tool.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_harden = sub.add_parser("harden", help="Apply fail-closed Closed/Open zone isolation to config.yaml.")
    p_harden.add_argument("--target", required=True, help="Target LiteLLM config.yaml path")
    p_harden.add_argument(
        "--keys", choices=["auto", "1", "2", "3"], default="auto", help="Number of Closed Zone keys"
    )
    p_harden.add_argument("--dry-run", action="store_true", help="Validate without writing config.yaml")

    p_health = sub.add_parser("healthcheck", help="Check local proxy liveliness and zone aliases.")
    p_health.add_argument("--base-url", default="http://127.0.0.1:4000", help="Proxy base URL")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "harden":
        result = apply_hardening(Path(args.target), keys_arg=args.keys, dry_run=args.dry_run)
        mode = "DRY-RUN OK" if result["dry_run"] else "HARDENING OK"
        print(
            f"[{mode}] target={result['target']} | keys={result['keys']} | "
            f"preserved={result['preserved_aliases']} | zone_isolation=PASS"
        )
        return 0
    if args.command == "healthcheck":
        return check_proxy_health(base_url=args.base_url)
    return 1


if __name__ == "__main__":
    sys.exit(main())
