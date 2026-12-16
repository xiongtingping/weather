"""Canonical 4-field frame synchronization guard for offline CLOB lane replay.

Prevents silent divergence between vector fields (`p1_vec`, `pseb_vec`, read by
`obs_vs_fc_shift` and `SELL_STOP`) and bucket-keyed dict fields (`p1_map`,
`pseb_map`, read by `seb_edge_stop` `compute_seb_bsm_p1_joint_belief` entry).
"""
from __future__ import annotations

import math
from typing import Any, Mapping, Sequence


def sync_clob_replay_frame(
    orig_frame: Mapping[str, Any],
    *,
    ordered_buckets: Sequence[str],
    p1_vec: Sequence[float],
    pseb_vec: Sequence[float],
    extra_fields: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a copied CLOB replay frame with all four probability views atomically synced."""
    ordered = [str(b) for b in ordered_buckets]
    p1_list = [float(v) for v in p1_vec]
    ps_list = [float(v) for v in pseb_vec]
    if not ordered or len(p1_list) != len(ordered) or len(ps_list) != len(ordered):
        raise ValueError(
            f"clob_replay_frame_sync_dim_mismatch: buckets={len(ordered)} p1={len(p1_list)} pseb={len(ps_list)}"
        )
    for label, vec in (("p1_vec", p1_list), ("pseb_vec", ps_list)):
        if any((not math.isfinite(v)) or v < -1e-12 for v in vec):
            raise ValueError(f"clob_replay_frame_sync_nonfinite_or_neg:{label}")
        s = sum(vec)
        if abs(s - 1.0) > 1e-4:
            raise ValueError(f"clob_replay_frame_sync_sum_invalid:{label}={s:.6f}")

    out = dict(orig_frame)
    out["p1_vec"] = p1_list
    out["pseb_vec"] = ps_list
    out["p1_map"] = {b: p1_list[i] for i, b in enumerate(ordered)}
    out["pseb_map"] = {b: ps_list[i] for i, b in enumerate(ordered)}
    if extra_fields:
        for k, v in extra_fields.items():
            if k in {"p1_vec", "pseb_vec", "p1_map", "pseb_map"}:
                raise ValueError(f"clob_replay_frame_sync_forbidden_override:{k}")
            out[k] = v
    assert_clob_replay_frame_synced(out, ordered_buckets=ordered)
    return out


def assert_clob_replay_frame_synced(
    frame: Mapping[str, Any],
    *,
    ordered_buckets: Sequence[str],
    tol: float = 1e-9,
) -> None:
    """Fail closed if p1_map/pseb_map diverge from p1_vec/pseb_vec beyond `tol`."""
    ordered = [str(b) for b in ordered_buckets]
    for vec_k, map_k in (("p1_vec", "p1_map"), ("pseb_vec", "pseb_map")):
        vec = frame.get(vec_k)
        mp = frame.get(map_k)
        if vec is None or not isinstance(mp, Mapping):
            raise ValueError(f"clob_replay_frame_missing:{vec_k}/{map_k}")
        if len(vec) != len(ordered):
            raise ValueError(f"clob_replay_frame_len_mismatch:{vec_k}={len(vec)} vs buckets={len(ordered)}")
        for i, b in enumerate(ordered):
            if b not in mp:
                raise ValueError(f"clob_replay_frame_missing_bucket:{map_k}[{b!r}]")
            diff = abs(float(mp[b]) - float(vec[i]))
            if (not math.isfinite(diff)) or diff > tol:
                raise ValueError(
                    f"clob_replay_frame_desync:{map_k}[{b!r}]={mp[b]} vs {vec_k}[{i}]={vec[i]} (diff={diff:.3e})"
                )
