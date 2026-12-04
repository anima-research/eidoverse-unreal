#!/usr/bin/env python3
"""Standalone conformance verification for Eidoverse Unreal.

Checks three layers without requiring Unreal Editor:
1. World-log protocol & JSON-fold conformance against
   `eidoverse-worlds/spec/conformance/` (`expected.json` + `reader.py`):
   verifies every fixture log produces the exact expected `status`,
   RFC 8785 JCS SHA-256 `digest`, and diagnostic `codes`.
2. Bundled Unreal conformance vector files under
   `Plugins/Eidoverse/Resources/Conformance/{flight,motion,ragdoll,water}.json`:
   verifies strict finite-number JSON validity and non-empty vector suites.
3. Key C++ client wire-protocol and safety invariants in
   `Plugins/Eidoverse/Source/EidoverseClient/Private/`.

Usage:
    python3 Tools/check_world_conformance.py [--conformance-dir PATH]
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFORMANCE_DIR = REPO_ROOT.parent / "eidoverse-worlds" / "spec" / "conformance"
UNREAL_CONFORMANCE_DIR = REPO_ROOT / "Plugins" / "Eidoverse" / "Resources" / "Conformance"
CLIENT_PRIVATE_DIR = REPO_ROOT / "Plugins" / "Eidoverse" / "Source" / "EidoverseClient" / "Private"


def _load_reader_module(conformance_dir: Path):
    reader_path = conformance_dir / "reader.py"
    if not reader_path.is_file():
        raise FileNotFoundError(f"reader.py not found in {conformance_dir}")
    spec = importlib.util.spec_from_file_location("eidoverse_spec_reader", reader_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def check_world_log_vectors(conformance_dir: Path) -> tuple[int, list[str]]:
    """Replay every vector in expected.json and verify status, digest, and codes."""
    expected_path = conformance_dir / "expected.json"
    if not expected_path.is_file():
        return 0, [f"expected.json not found at {expected_path}"]

    reader_mod = _load_reader_module(conformance_dir)
    expected = json.loads(expected_path.read_text(encoding="utf-8"))
    failures: list[str] = []
    checked = 0

    for rel_path, spec in sorted(expected.items()):
        log_path = conformance_dir / rel_path
        if not log_path.is_file():
            failures.append(f"{rel_path}: fixture file missing")
            continue

        r = reader_mod.Reader()
        r.read(log_path.read_bytes())
        got_status = r.status
        got_digest = r.digest() if got_status == "ok" else None
        got_codes = [f"{seq}:{code}" for seq, code, _ in r.diag]

        if got_status != spec.get("status"):
            failures.append(f"{rel_path}: status {got_status!r} != expected {spec.get('status')!r}")
        if got_digest != spec.get("digest"):
            failures.append(f"{rel_path}: digest {got_digest!r} != expected {spec.get('digest')!r}")
        if got_codes != spec.get("codes"):
            failures.append(f"{rel_path}: codes {got_codes!r} != expected {spec.get('codes')!r}")
        checked += 1

    return checked, failures


def _assert_finite_json(obj, path: str, failures: list[str]) -> None:
    if isinstance(obj, float):
        if not math.isfinite(obj):
            failures.append(f"{path}: non-finite float {obj!r}")
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            _assert_finite_json(item, f"{path}[{i}]", failures)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            _assert_finite_json(v, f"{path}.{k}", failures)


def check_unreal_conformance_bundles() -> tuple[int, list[str]]:
    """Verify Unreal's bundled physics/flight/motion/water conformance vector JSON files."""
    expected_keys = {
        "flight.json": ("source", "dt", "scenarios", "defaultConfig"),
        "motion.json": ("source", "tolerance", "cases"),
        "ragdoll.json": ("source", "dt", "tuning", "cases"),
        "water.json": ("source", "tolerance", "params", "heights", "swims"),
    }
    failures: list[str] = []
    checked = 0

    for fname, req_keys in expected_keys.items():
        fpath = UNREAL_CONFORMANCE_DIR / fname
        if not fpath.is_file():
            failures.append(f"{fname}: missing in {UNREAL_CONFORMANCE_DIR}")
            continue
        try:
            data = json.loads(fpath.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            failures.append(f"{fname}: invalid JSON: {exc}")
            continue
        if not isinstance(data, dict):
            failures.append(f"{fname}: expected top-level JSON object")
            continue
        for key in req_keys:
            if key not in data:
                failures.append(f"{fname}: missing required key {key!r}")
            elif isinstance(data[key], list) and len(data[key]) == 0:
                failures.append(f"{fname}: vector list {key!r} is empty")
        _assert_finite_json(data, fname, failures)
        checked += 1

    return checked, failures


def check_client_protocol_invariants() -> tuple[int, list[str]]:
    """Static verification of expected wire-protocol & audio-ring invariants in C++ sources."""
    checks = [
        (
            CLIENT_PRIVATE_DIR / "EidoverseProtocol.cpp",
            [
                'Type == TEXT("error")',
                'Type == TEXT("history")',
                'Type == TEXT("world-reset")',
                'PStr(J, TEXT("you"))',
            ],
        ),
        (
            CLIENT_PRIVATE_DIR / "EidoverseBridge.cpp",
            [
                'TEXT("inspect")',
                'TEXT("typing")',
                "NameRefusal",
            ],
        ),
        (
            CLIENT_PRIVATE_DIR / "EidoverseWorlds.cpp",
            [
                "AEidoverseBridge::IsWorldName",
            ],
        ),
        (
            CLIENT_PRIVATE_DIR / "EidoverseVoice.cpp",
            [
                "!FMath::IsFinite(Ratio) || Ratio <= 0.0",
                "const uint64 Used = W >= R ?",
            ],
        ),
        (
            CLIENT_PRIVATE_DIR / "EidoverseFlight.cpp",
            [
                "Boost > 0.0",
            ],
        ),
    ]
    failures: list[str] = []
    checked = 0
    for path, needles in checks:
        if not path.is_file():
            failures.append(f"{path.name}: missing")
            continue
        text = path.read_text(encoding="utf-8")
        for needle in needles:
            checked += 1
            if needle not in text:
                failures.append(f"{path.name}: expected invariant snippet missing: {needle}")
    return checked, failures


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Verify Eidoverse world & client conformance.")
    ap.add_argument(
        "--conformance-dir",
        default=os.environ.get("EIDOVERSE_CONFORMANCE_DIR", str(DEFAULT_CONFORMANCE_DIR)),
        help="Path to eidoverse-worlds/spec/conformance directory",
    )
    args = ap.parse_args(argv)
    conf_dir = Path(args.conformance_dir).resolve()

    all_failures: list[str] = []

    n_logs, f_logs = check_world_log_vectors(conf_dir)
    print(f"[{'ok' if not f_logs else 'FAIL'}] world-log conformance vectors: {n_logs} checked ({len(f_logs)} failed)")
    all_failures.extend(f_logs)

    n_bundles, f_bundles = check_unreal_conformance_bundles()
    print(f"[{'ok' if not f_bundles else 'FAIL'}] Unreal conformance bundles: {n_bundles} checked ({len(f_bundles)} failed)")
    all_failures.extend(f_bundles)

    n_invariants, f_invariants = check_client_protocol_invariants()
    print(f"[{'ok' if not f_invariants else 'FAIL'}] C++ protocol & ring invariants: {n_invariants} checked ({len(f_invariants)} failed)")
    all_failures.extend(f_invariants)

    if all_failures:
        for msg in all_failures:
            print(f"  - {msg}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
