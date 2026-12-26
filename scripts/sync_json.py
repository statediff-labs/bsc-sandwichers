#!/usr/bin/env python3
"""
Convert canonical sandwichers.toml -> sandwichers.json and validate schema + safety invariants.
Requires Python 3.11+ (uses stdlib tomllib; zero external dependencies).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

ADDR_RE = re.compile(r"^0x[0-9a-f]{40}$")
HASH_RE = re.compile(r"^0x[0-9a-f]{64}$")
VALID_STATUSES = {"active", "inactive", "retired"}
VALID_CATEGORIES = {"atomic_v2", "atomic_v3", "atomic_cl", "atomic_v2_v3", "non_atomic_v2", "non_atomic_v3"}


def validate_registry(data: dict) -> list[str]:
    errors: list[str] = []

    meta = data.get("meta")
    if not isinstance(meta, dict):
        errors.append("Missing [meta] table.")
    else:
        for field in ("schema_version", "chain", "chain_id", "updated_at", "updated_block"):
            if field not in meta:
                errors.append(f"Missing meta.{field}")

    safety = data.get("safety") or {}
    routers = safety.get("never_block_routers") or []
    if not routers:
        errors.append("Missing [safety].never_block_routers list.")

    never_block: set[str] = set()
    for addr in routers:
        if not isinstance(addr, str) or not ADDR_RE.match(addr):
            errors.append(f"Invalid lowercase EVM address in safety.never_block_routers: {addr!r}")
        else:
            never_block.add(addr)

    clusters = data.get("cluster")
    if not isinstance(clusters, list) or not clusters:
        errors.append("Missing or empty [[cluster]] array.")
        return errors

    seen_ids: set[str] = set()
    seen_active_tx_to: dict[str, str] = {}

    for c in clusters:
        cid = c.get("id", "<missing>")
        if cid in seen_ids:
            errors.append(f"Duplicate cluster id: {cid}")
        seen_ids.add(cid)

        status = c.get("status")
        if status not in VALID_STATUSES:
            errors.append(f"{cid}: invalid status {status!r}")

        category = c.get("category")
        if category not in VALID_CATEGORIES:
            errors.append(f"{cid}: invalid category {category!r}")

        addr_fields = ("tx_to_addresses", "log_or_trace_addresses", "vault_addresses", "retired_addresses")
        total_active_addrs = 0
        for field in addr_fields:
            vals = c.get(field)
            if not isinstance(vals, list):
                errors.append(f"{cid}: {field} must be a list")
                continue
            if len(vals) != len(set(vals)):
                errors.append(f"{cid}: duplicate entries in {field}")
            for a in vals:
                if not isinstance(a, str) or not ADDR_RE.match(a):
                    errors.append(f"{cid}: invalid lowercase EVM address in {field}: {a!r}")
                elif a in never_block:
                    errors.append(f"{cid}: SAFETY VIOLATION — public router/token {a} found in {field}!")
            if field in ("tx_to_addresses", "log_or_trace_addresses"):
                total_active_addrs += len(vals)

        if status == "active" and total_active_addrs == 0:
            errors.append(f"{cid}: active cluster must list at least one tx_to_addresses or log_or_trace_addresses")

        if status == "active":
            for a in c.get("tx_to_addresses", []):
                if a in seen_active_tx_to:
                    errors.append(f"{cid}: tx_to address {a} also listed in {seen_active_tx_to[a]}")
                seen_active_tx_to[a] = cid

        proofs = c.get("proofs")
        if not isinstance(proofs, list) or len(proofs) < 2:
            errors.append(f"{cid}: must include at least 2 verified [[cluster.proofs]] entries")
            continue

        for i, p in enumerate(proofs):
            pfx = f"{cid}.proofs[{i}]"
            for req in ("block", "builder", "pool", "front_idx", "victim_idx", "back_idx", "front_tx", "victim_tx", "back_tx"):
                if req not in p:
                    errors.append(f"{pfx}: missing field {req}")
            pool_val = str(p.get("pool", ""))
            if not (ADDR_RE.match(pool_val) or HASH_RE.match(pool_val)):
                errors.append(f"{pfx}: invalid pool address or bytes32 poolId {p.get('pool')!r}")
            for hfield in ("front_tx", "victim_tx", "back_tx"):
                if not HASH_RE.match(str(p.get(hfield, ""))):
                    errors.append(f"{pfx}: invalid tx hash in {hfield}: {p.get(hfield)!r}")
            fi, vi, bi = p.get("front_idx", -1), p.get("victim_idx", -1), p.get("back_idx", -1)
            if not (isinstance(fi, int) and isinstance(vi, int) and isinstance(bi, int) and 0 <= fi < vi < bi):
                errors.append(f"{pfx}: invalid index order front={fi} victim={vi} back={bi}")

    return errors


def build_json_payload(data: dict) -> dict:
    """Build deterministic JSON representation including flat active filter sets for builders."""
    clusters = data["cluster"]
    active_tx_to: list[str] = []
    active_log_or_trace: list[str] = []
    active_vaults: list[str] = []

    for c in clusters:
        if c["status"] != "active":
            continue
        for a in c["tx_to_addresses"]:
            if a not in active_tx_to:
                active_tx_to.append(a)
        for a in c["log_or_trace_addresses"]:
            if a not in active_log_or_trace:
                active_log_or_trace.append(a)
        for a in c["vault_addresses"]:
            if a not in active_vaults:
                active_vaults.append(a)

    return {
        "meta": data["meta"],
        "safety": data["safety"],
        "active_filters": {
            "tx_to_addresses": active_tx_to,
            "log_or_trace_addresses": active_log_or_trace,
            "vault_addresses": active_vaults,
        },
        "clusters": clusters,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate sandwichers.toml and sync sandwichers.json.")
    parser.add_argument("--toml", type=Path, default=Path("sandwichers.toml"), help="Path to sandwichers.toml")
    parser.add_argument("--json", type=Path, default=Path("sandwichers.json"), help="Path to sandwichers.json")
    parser.add_argument("--check", action="store_true", help="Exit non-zero if sandwichers.json is out of sync")
    args = parser.parse_args()

    with args.toml.open("rb") as f:
        data = tomllib.load(f)

    errors = validate_registry(data)
    if errors:
        print("Schema / safety validation FAILED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    payload = build_json_payload(data)
    rendered = json.dumps(payload, indent=2) + "\n"

    if args.check:
        if not args.json.exists():
            print(f"ERROR: {args.json} does not exist. Run scripts/sync_json.py first.", file=sys.stderr)
            return 1
        current = args.json.read_text(encoding="utf-8")
        if current != rendered:
            print(f"ERROR: {args.json} is out of sync with {args.toml}. Run scripts/sync_json.py.", file=sys.stderr)
            return 1
        print(f"OK: {args.toml} valid and {args.json} is in sync ({len(payload['clusters'])} clusters).")
        return 0

    args.json.write_text(rendered, encoding="utf-8")
    af = payload["active_filters"]
    print(
        f"Wrote {args.json}: {len(payload['clusters'])} clusters, "
        f"{len(af['tx_to_addresses'])} tx_to, "
        f"{len(af['log_or_trace_addresses'])} log_or_trace, "
        f"{len(af['vault_addresses'])} vaults."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
