# bsc-sandwichers

Machine-readable, proof-backed registry of active sandwich contracts on **BNB Smart Chain (chain ID `56`)**, maintained by **[statediff-labs](https://github.com/statediff-labs)** for BSC block builders, Good Will Alliance (GWA) participants, and independent researchers.

Every cluster in [`sandwichers.toml`](sandwichers.toml) (and its deterministic JSON mirror [`sandwichers.json`](sandwichers.json)) is backed by **verifiable on-chain proof triplets** `(block, pool, front_tx, victim_tx, back_tx)` that anyone can verify against a standard BSC JSON-RPC node with zero external dependencies.

> **Scope note:** This repository publishes **verified on-chain addresses and reproducible proofs only**. It deliberately does not document builder filter internals or execution/evasion blueprints.

---

## Active Registry Summary

*Snapshot updated `2026-12-26` at block `141,679,141` (`12` active clusters, `21` `tx.to` contracts/accounts, `4` `log/trace` contracts, `9` vaults, `41` verified proof triplets).*

| Cluster ID | Category | Status | Filter Layer | Active Addresses | Observed Builders | Last Seen Block |
| :--- | :--- | :--- | :--- | :--- | :--- | ---: |
| `cluster-0x620b88dd` | `atomic_v2_v3` | `active` | `tx.to` + `vault` | 4 contracts, 1 vault | 48Club, BlockRazor, Jetbldr, NodeReal | `141,676,706` |
| `cluster-0x52cc91cb` | `atomic_v2` | `active` | `log / trace` + `vault` | 3 internal contracts, 1 vault | 48Club | `141,674,509` |
| `cluster-0xbbcccf3d` | `atomic_v3` | `active` | `tx.to` + `vault` | 2 contracts, 1 vault | 48Club, BlockRazor, NodeReal | `141,678,887` |
| `cluster-0x78ce84d4` | `atomic_v3` | `active` | `tx.to` | 1 contract *(1 retired)* | 48Club, BlockRazor, Jetbldr, NodeReal | `141,677,666` |
| `cluster-0x19f3ece0` | `atomic_v3` | `active` | `tx.to` + `vault` | 1 contract, 1 vault | 48Club, BlockRazor | `141,678,352` |
| `cluster-0x51da2d95` | `atomic_v3` | `active` | `tx.to` | 1 contract | 48Club, BlockRazor | `141,670,926` |
| `cluster-0x07d9fe3e` | `non_atomic_v2` | `active` | `tx.to` + `vault` | 3 contracts, 1 vault | 48Club, BlockRazor, NodeReal | `141,678,104` |
| `cluster-0xf98de191` | `atomic_cl` | `active` | `tx.to` + `vault` | 1 contract, 1 vault | 48Club, BlockRazor, Jetbldr, NodeReal | `141,678,752` |
| `cluster-0x37b33490` | `atomic_cl` | `active` | `tx.to` + `vault` | 1 contract, 1 vault | 48Club, Jetbldr | `141,675,870` |
| `cluster-0xadd20dec` | `atomic_cl` | `active` | `tx.to` + `log / trace` | 4 contracts/7702 EOAs, 1 shared impl | 48Club, BlockRazor, NodeReal | `141,677,791` |
| `cluster-0x060e3b65` | `atomic_v3` | `active` | `tx.to` + `vault` | 2 contracts, 1 vault | 48Club, BlockRazor, Jetbldr, NodeReal | `141,573,341` |
| `cluster-0x5cf7b61d` | `atomic_cl` | `active` | `tx.to` + `vault` | 1 contract *(3 retired)*, 1 funder EOA | 48Club, BlockRazor, Jetbldr, NodeReal | `141,678,211` |

---

## Builder Integration & False-Positive Safety

The registry separates addresses strictly by **where it is safe to match them** so builders never accidentally block public DEX routers or legitimate arbitrageurs:

1. **`tx_to_addresses`** — Dedicated private sandwich contracts safe to match directly on top-level `tx.to`.
2. **`log_or_trace_addresses`** — Internal contracts invoked behind public routers (such as PancakeSwap `UniversalRouter`). **Never block `tx.to` for these clusters**; match these addresses against execution call traces or receipt logs during simulation.
3. **`vault_addresses`** — Capital-holding vaults observed in ERC-20 `Transfer` logs of confirmed sandwich legs. Useful for trace/log attribution and detecting contract rotations.
4. **`retired_addresses`** — Previously active contracts that have rotated to newer deployments, kept for historical reference.
5. **Router safety guard (`[safety].never_block_routers`)** — Both `scripts/sync_json.py` and `scripts/verify.py` hard-fail if any canonical DEX router or quote token appears in any filter field.
6. **Zero-false-positive policy** — Contracts observed executing standalone non-sandwich arbitrage alongside sandwich activity are intentionally excluded from `tx_to_addresses`.

### Quick Builder Consumption

[`sandwichers.json`](sandwichers.json) includes a pre-flattened `active_filters` object generated directly from `sandwichers.toml`:

```json
{
  "active_filters": {
    "tx_to_addresses": ["0x80a4db53...", "..."],
    "log_or_trace_addresses": ["0x6f307a1b...", "..."],
    "vault_addresses": ["0x620b88dd...", "..."]
  }
}
```

#### Go

```go
type Registry struct {
    ActiveFilters struct {
        TxTo       []string `json:"tx_to_addresses"`
        LogOrTrace []string `json:"log_or_trace_addresses"`
        Vaults     []string `json:"vault_addresses"`
    } `json:"active_filters"`
}
```

#### Rust

```rust
#[derive(serde::Deserialize)]
struct Registry {
    active_filters: ActiveFilters,
}

#[derive(serde::Deserialize)]
struct ActiveFilters {
    tx_to_addresses: Vec<String>,
    log_or_trace_addresses: Vec<String>,
    vault_addresses: Vec<String>,
}
```

#### Python

```python
import json, pathlib

reg = json.loads(pathlib.Path("sandwichers.json").read_text())
tx_to_deny = set(reg["active_filters"]["tx_to_addresses"])
trace_deny = set(reg["active_filters"]["log_or_trace_addresses"])
vault_watch = set(reg["active_filters"]["vault_addresses"])
```

---

## Independent Verification

Requires **Python 3.11+** (standard library only, zero `pip` packages).

### Verify all on-chain proofs against any BSC RPC

```bash
python3 scripts/verify.py --rpc https://bsc-dataseed.binance.org
```

Or point to a local node via `--rpc http://127.0.0.1:8545` or `BSC_RPC_URL`.

Using only standard `eth_getBlockByNumber` and `eth_getTransactionReceipt`, `scripts/verify.py` checks every proof triplet for:
- Exact block inclusion, `status == 0x1`, and ordering (`front_idx < victim_idx < back_idx`).
- Attribution of `front_tx` and `back_tx` to the cluster's listed addresses (and non-attribution of `victim_tx`).
- Pool-level sandwich verification on `proof.pool` across V2, V3, and PancakeSwap InfinityCL / Uniswap V4 singleton pools (either directional opposite `Swap` legs bracketing a same-direction victim `Swap`, or concentrated-liquidity `Mint`/`Burn` or `ModifyLiquidity` bracketing a victim `Swap`).
- Observed block builder fingerprint match.
- Schema validity, `[safety].never_block_routers` enforcement, and exact `sandwichers.toml` ↔ `sandwichers.json` parity.

### Offline schema & parity check

```bash
python3 scripts/verify.py --offline
```

### Regenerate `sandwichers.json` after editing `sandwichers.toml`

```bash
python3 scripts/sync_json.py
```

---

## Submissions & Delisting

- **Adding a cluster or rotation:** Open a PR modifying `sandwichers.toml`, regenerate `sandwichers.json` with `python3 scripts/sync_json.py`, and include at least **2 recent, verified proof triplets** that pass `python3 scripts/verify.py`. Never submit public routers, aggregators, or unverified addresses.
- **Status lifecycle:**
  - `active` — Confirmed sandwich activity within recent blocks.
  - `inactive` — No observed sandwich activity for 7+ days.
  - `retired` — Superseded by a rotated contract (moved to `retired_addresses` on the active cluster).
- **Disputes / Delisting:** Open an Issue citing the address and on-chain evidence showing non-sandwich/public usage; verified false positives are removed immediately.

---

## Support

Independent on-chain MEV & security research by **statediff-labs**.

Donations (BSC / EVM): `0x00000F7eeA52e28364049935637a809bD0400000`

---

## License

[MIT](LICENSE) — maintained by **statediff-labs**.
