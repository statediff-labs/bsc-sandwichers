#!/usr/bin/env python3
"""
Zero-dependency on-chain verifier for the BSC Active Sandwicher Registry.

Uses only standard Ethereum JSON-RPC calls (eth_getBlockByNumber + eth_getTransactionReceipt)
so every proof can be verified independently against any BSC RPC endpoint.

Usage:
    python3 scripts/verify.py --rpc https://bsc-dataseed.binance.org
    python3 scripts/verify.py --offline
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import tomllib
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path

from sync_json import build_json_payload, validate_registry

V2_SWAP_TOPIC = "0xd78ad95fa46c994b6551d0da85fc275fe613ce37657fb8d5e3d130840159d822"
V3_SWAP_TOPIC = "0xc42079f94a6350d7e6235f29174924f928cc2ac818eb64fed8004e115fbcca67"
PCS_V3_SWAP_TOPIC = "0x19b47279256b2a23a1665c810c8d55a1758940ee09377d4f8d26497a3577dc83"
V3_MINT_TOPIC = "0x7a53080ba414158be7ec69b987b5fb7d07dee101fe85488f0853ae16239d0bde"
V3_BURN_TOPIC = "0x0c396cd989a39f4459b5fa1aed6a9a8dcdbc45908acfd67e028cd568da98982c"
INF_CL_SWAP_TOPIC = "0x04206ad2b7c0f463bff3dd4f33c5735b0f2957a351e4f79763a4fa9e775dd237"
UNIV4_SWAP_TOPIC = "0x40e9cecb9f5f1f1c5b9c97dec2917b7ee92e57ba5563708daca94dd84ad7112f"
SINGLETON_MOD_LIQ_TOPIC = "0xf208f4912782fd25c7f114ca3723a2d5dd6f3bcc3ac8db5af63baa85f711d5ec"

USER_AGENT = "bsc-sandwichers-verifier/1.0"


class RpcClient:
    def __init__(self, url: str, timeout: int = 30, retries: int = 4):
        self.url = url
        self.timeout = timeout
        self.retries = retries
        self._block_cache: dict[int, dict] = {}
        self._rcpt_cache: dict[str, dict] = {}

    def call(self, method: str, params: list) -> dict:
        payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode("utf-8")
        last_err: Exception | None = None
        for attempt in range(self.retries):
            req = urllib.request.Request(
                self.url,
                data=payload,
                headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                if "error" in body:
                    raise RuntimeError(f"RPC error ({method}): {body['error']}")
                return body["result"]
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, RuntimeError) as exc:
                last_err = exc
                if attempt + 1 < self.retries:
                    time.sleep(0.6 * (attempt + 1))
        raise RuntimeError(f"RPC call failed after {self.retries} attempts: {last_err}")

    def get_block(self, block_number: int) -> dict:
        if block_number not in self._block_cache:
            blk = self.call("eth_getBlockByNumber", [hex(block_number), True])
            if not blk:
                raise RuntimeError(f"Block {block_number} not found on RPC")
            self._block_cache[block_number] = blk
        return self._block_cache[block_number]

    def get_receipt(self, tx_hash: str) -> dict:
        key = tx_hash.lower()
        if key not in self._rcpt_cache:
            rcpt = self.call("eth_getTransactionReceipt", [key])
            if not rcpt:
                raise RuntimeError(f"Receipt for {key} not found on RPC")
            self._rcpt_cache[key] = rcpt
        return self._rcpt_cache[key]


def signed_int256(hex_word: str) -> int:
    val = int(hex_word, 16)
    return val - (1 << 256) if val >= (1 << 255) else val


def parse_pool_events(receipt: dict, target_pool: str) -> dict[str, list]:
    """Extract directional Swap events and concentrated-liquidity Mint/Burn events on target_pool.

    Supports both 20-byte pool addresses (V2 / UniV3 / PCS V3) and 32-byte singleton poolIds
    (PancakeSwap InfinityCL / Uniswap V4).
    """
    swaps: list[int] = []
    has_mint = False
    has_burn = False
    is_singleton = len(target_pool) == 66

    for lg in receipt.get("logs", []):
        topics = lg.get("topics") or []
        if not topics:
            continue
        t0 = topics[0].lower()
        data = (lg.get("data") or "0x").replace("0x", "")

        if is_singleton:
            if len(topics) < 2 or topics[1].lower() != target_pool:
                continue
            if t0 in (INF_CL_SWAP_TOPIC, UNIV4_SWAP_TOPIC) and len(data) >= 128:
                d0 = signed_int256(data[0:64])
                d1 = signed_int256(data[64:128])
                if d0 > 0 and d1 < 0:
                    swaps.append(+1)
                elif d0 < 0 and d1 > 0:
                    swaps.append(-1)
            elif t0 == SINGLETON_MOD_LIQ_TOPIC and len(data) >= 192:
                liq_delta = signed_int256(data[128:192])
                if liq_delta > 0:
                    has_mint = True
                elif liq_delta < 0:
                    has_burn = True
            continue

        if (lg.get("address") or "").lower() != target_pool:
            continue

        if t0 == V2_SWAP_TOPIC and len(data) >= 256:
            a0_in = int(data[0:64], 16)
            a1_in = int(data[64:128], 16)
            a0_out = int(data[128:192], 16)
            a1_out = int(data[192:256], 16)
            net0 = a0_in - a0_out
            net1 = a1_in - a1_out
            if net0 > 0 and net1 < 0:
                swaps.append(+1)
            elif net0 < 0 and net1 > 0:
                swaps.append(-1)
        elif t0 in (V3_SWAP_TOPIC, PCS_V3_SWAP_TOPIC) and len(data) >= 128:
            d0 = signed_int256(data[0:64])
            d1 = signed_int256(data[64:128])
            if d0 > 0 and d1 < 0:
                swaps.append(+1)
            elif d0 < 0 and d1 > 0:
                swaps.append(-1)
        elif t0 == V3_MINT_TOPIC:
            has_mint = True
        elif t0 == V3_BURN_TOPIC:
            has_burn = True

    return {"swaps": swaps, "mint": has_mint, "burn": has_burn}


def tx_attributes_to_cluster(tx: dict, receipt: dict, cluster_addrs: set[str]) -> tuple[bool, str]:
    to_addr = (tx.get("to") or "").lower()
    if to_addr in cluster_addrs:
        return True, f"tx.to={to_addr[:10]}"

    for lg in receipt.get("logs", []):
        emit_addr = (lg.get("address") or "").lower()
        if emit_addr in cluster_addrs:
            return True, f"log.addr={emit_addr[:10]}"
        for tp in (lg.get("topics") or [])[1:]:
            if isinstance(tp, str) and len(tp) == 66:
                cand = "0x" + tp[-40:].lower()
                if cand in cluster_addrs:
                    return True, f"log.topic={cand[:10]}"
    return False, ""


def classify_builder(blk: dict) -> str:
    txs = blk.get("transactions") or []
    if not txs:
        return "other"
    t0 = txs[0]
    t0_from = (t0.get("from") or "").lower()
    t0_to = (t0.get("to") or "").lower()
    if t0_from == "0x4848489f0b2bedd788c696e2d79b6b69d7484848":
        return "48club"
    if t0_to == "0xc7d4187cbda07f4b5be04418b9723b5faf65db5c":
        return "blockrazor"
    if t0_to.startswith("0xe8447019"):
        return "jetbldr"
    for tx in txs[-5:]:
        tf = (tx.get("from") or "").lower()
        if tf == "0x1266c6be60392a8ff346e8d5eccd3e69dd9c5f20":
            return "blockrazor"
        if tf == "0x216dfead2298b9044847073206b0671a360e67b7":
            return "nodereal"
        if tf == "0xe89c42bc188c993273ab34231e12ae60c73042e4":
            return "jetbldr"
    return "other"


def verify_proof(rpc: RpcClient, cluster: dict, proof: dict) -> tuple[bool, str]:
    bn = proof["block"]
    pool = proof["pool"].lower()
    blk = rpc.get_block(bn)
    txs = blk.get("transactions") or []

    by_hash = {tx["hash"].lower(): tx for tx in txs}
    for label, h_key, idx_key in (
        ("front", "front_tx", "front_idx"),
        ("victim", "victim_tx", "victim_idx"),
        ("back", "back_tx", "back_idx"),
    ):
        txh = proof[h_key].lower()
        if txh not in by_hash:
            return False, f"{label}_tx {txh} not in block {bn}"
        actual_idx = int(by_hash[txh]["transactionIndex"], 16)
        if actual_idx != proof[idx_key]:
            return False, f"{label}_idx mismatch: expected {proof[idx_key]}, got {actual_idx}"

    f_tx = by_hash[proof["front_tx"].lower()]
    v_tx = by_hash[proof["victim_tx"].lower()]
    b_tx = by_hash[proof["back_tx"].lower()]

    f_rcpt = rpc.get_receipt(f_tx["hash"])
    v_rcpt = rpc.get_receipt(v_tx["hash"])
    b_rcpt = rpc.get_receipt(b_tx["hash"])

    for label, r in (("front", f_rcpt), ("victim", v_rcpt), ("back", b_rcpt)):
        if r.get("status") != "0x1":
            return False, f"{label}_tx reverted (status={r.get('status')})"

    cluster_addrs = set(
        cluster["tx_to_addresses"]
        + cluster["log_or_trace_addresses"]
        + cluster["vault_addresses"]
        + cluster["retired_addresses"]
    )
    f_ok, f_how = tx_attributes_to_cluster(f_tx, f_rcpt, cluster_addrs)
    b_ok, b_how = tx_attributes_to_cluster(b_tx, b_rcpt, cluster_addrs)
    v_is_cluster, _ = tx_attributes_to_cluster(v_tx, v_rcpt, cluster_addrs)

    if not f_ok:
        return False, "front_tx does not attribute to any listed cluster address"
    if not b_ok:
        return False, "back_tx does not attribute to any listed cluster address"
    if v_is_cluster:
        return False, "victim_tx unexpectedly attributes to cluster address"

    f_ev = parse_pool_events(f_rcpt, pool)
    v_ev = parse_pool_events(v_rcpt, pool)
    b_ev = parse_pool_events(b_rcpt, pool)

    if not v_ev["swaps"]:
        return False, f"victim_tx has no Swap event on pool {pool}"

    opp_swap = any(d in v_ev["swaps"] and (-d) in b_ev["swaps"] for d in f_ev["swaps"])
    v3_bracket = f_ev["mint"] and b_ev["burn"]

    if not (opp_swap or v3_bracket):
        return False, f"pool {pool} events do not match directional sandwich or V3 liquidity bracket"

    observed_builder = classify_builder(blk)
    if observed_builder != proof["builder"]:
        return False, f"builder mismatch: expected {proof['builder']}, observed {observed_builder}"

    mode = "swap+v3_lp" if (opp_swap and v3_bracket) else ("swap" if opp_swap else "v3_lp")
    return True, f"mode={mode} builder={observed_builder} [{proof['front_idx']},{proof['victim_idx']},{proof['back_idx']}] ({f_how} -> {b_how})"


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify BSC sandwicher registry proofs against a live BSC RPC.")
    parser.add_argument("--toml", type=Path, default=Path("sandwichers.toml"), help="Path to sandwichers.toml")
    parser.add_argument("--json", type=Path, default=Path("sandwichers.json"), help="Path to sandwichers.json")
    parser.add_argument(
        "--rpc",
        default=os.environ.get("BSC_RPC_URL", "https://bsc-dataseed.binance.org"),
        help="BSC JSON-RPC URL (or set BSC_RPC_URL)",
    )
    parser.add_argument("--offline", action="store_true", help="Run schema, router-safety, and JSON-sync checks only")
    args = parser.parse_args()

    with args.toml.open("rb") as f:
        data = tomllib.load(f)

    errors = validate_registry(data)
    if errors:
        print("FAIL: Schema / router safety validation failed:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    if args.json.exists():
        expected = json.dumps(build_json_payload(data), indent=2) + "\n"
        if args.json.read_text(encoding="utf-8") != expected:
            print(f"FAIL: {args.json} is out of sync with {args.toml}. Run scripts/sync_json.py.", file=sys.stderr)
            return 1
        print(f"[OK] Schema, router safety, and {args.json} parity passed.")
    else:
        print("[OK] Schema and router safety passed.")

    if args.offline:
        return 0

    rpc = RpcClient(args.rpc)
    total = 0
    passed = 0
    failed = 0

    print(f"Verifying on-chain proofs against {args.rpc} ...\n")
    for cluster in data["cluster"]:
        cid = cluster["id"]
        for i, proof in enumerate(cluster["proofs"]):
            total += 1
            try:
                ok, detail = verify_proof(rpc, cluster, proof)
            except Exception as exc:
                ok, detail = False, f"exception: {exc}"
            tag = "PASS" if ok else "FAIL"
            print(f"  [{tag}] {cid} #{i + 1} blk={proof['block']} — {detail}")
            if ok:
                passed += 1
            else:
                failed += 1

    print(f"\nSummary: {passed}/{total} proofs passed, {failed} failed.")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
