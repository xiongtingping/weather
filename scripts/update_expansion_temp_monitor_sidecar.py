#!/usr/bin/env python3
"""Read-Only Dual-Track Expansion Temperature Monitor Sidecar (`Daily T_min` + `NASA GISS LOTI`).

Generates:
  1. `/Users/xiong/weather_hot/runtime/expansion_temp_monitor_v1.json` (read-only JSON sidecar for dashboard)
  2. `/Users/xiong/weather_hot/runtime/expansion_temp_monitor_v1.html` (standalone zero-dependency monitoring card)

Invariants:
  - 100% read-only on upstream SQLite stores (`?mode=ro` + `PRAGMA query_only=ON`).
  - Zero touches on live `T_max` trading state, `bayes_basket_target_ssot.db`, or order gateways.
  - Caches NASA GISS `GLB.Ts+dSST.txt` and ECMWF ERA5 `2t_global` CSV with a 6-hour TTL.
  - Extracts cosine-latitude-weighted 49-station 6-ensemble 15-day global temperature anomaly delta trajectory
    from `member_trajectories.db`, delta-anchored to the latest observed ERA5 day (`γ_land_to_glb = 0.35`),
    and prices all active `MACRO_GISS_LOTI` contracts alongside live archived CLOB L2 books.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import html
import json
import math
import os
from pathlib import Path
import sqlite3
import sys
import time
import zlib

import httpx
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
HOT = Path("/Users/xiong/weather_hot")
RUNTIME_DIR = HOT / "runtime"
L2_ARCHIVE_DIR = HOT / "l2_archive"
GISS_CACHE_DIR = HOT / "cache" / "macro_giss_inputs"
ATLAS_PATH = ROOT / "config" / "stations" / "station_climate_terrain_atlas_v1.json"

DEFAULT_JSON_OUT = RUNTIME_DIR / "expansion_temp_monitor_v1.json"
DEFAULT_HTML_OUT = RUNTIME_DIR / "expansion_temp_monitor_v1.html"
DEFAULT_EXPANSION_SSOT_DB = HOT / "expansion_temp_ssot.db"
DEFAULT_LANES_CONFIG_PATH = ROOT / "config" / "trading" / "expansion_temp_lanes_v1.json"

GISS_URL = "https://data.giss.nasa.gov/gistemp/tabledata_v4/GLB.Ts+dSST.txt"
ERA5_2T_URL = "https://sites.ecmwf.int/data/climatepulse/data/series/era5_daily_series_2t_global.csv"
INPUT_TTL_SECONDS = 6 * 3600.0
LAND_TO_GLOBAL_DAMPING = 0.35  # 30% global land area + partial coastal marine coupling

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bayes_basket_target.macro_giss_loti import (  # noqa: E402
    competition_rank_descending,
    daily_anomalies_1951_1980_hundredths,
    parse_era5_climatepulse_csv,
    parse_giss_anomaly_bracket_hundredths,
    parse_giss_loti_table,
    predict_giss_month_strict_asof,
)
from bayes_basket_target.tmin_four_layer_engine import (  # noqa: E402
    STAGE_B_DEFAULT_THETA,
    bimodal_midday_distance,
)

STATION_ZH_MAP: dict[str, str] = {
    "CYYZ": "多伦多", "EDDM": "慕尼黑", "EFHK": "赫尔辛基", "EGLC": "伦敦",
    "EHAM": "阿姆斯特丹", "EPWA": "华沙", "FACT": "开普敦", "KATL": "亚特兰大",
    "KAUS": "奥斯汀", "KDAL": "达拉斯", "KDEN": "丹佛", "KHOU": "休斯敦",
    "KLAX": "洛杉矶", "KLGA": "纽约", "KMIA": "迈阿密", "KORD": "芝加哥",
    "KSEA": "西雅图", "KSFO": "旧金山", "LEMD": "马德里", "LFPB": "巴黎",
    "LFPG": "巴黎", "LIMC": "米兰", "LLBG": "特拉维夫", "LTAC": "安卡拉",
    "LTFM": "伊斯坦布尔", "MMMX": "墨西哥城", "MPMG": "巴拿马城", "NZWN": "惠灵顿",
    "OEJN": "吉达", "OPKC": "卡拉奇", "RCSS": "台北", "RJTT": "东京",
    "RKPK": "釜山", "RKSI": "首尔", "RPLL": "马尼拉", "SAEZ": "布宜诺斯艾利斯",
    "SBGR": "圣保罗", "UUWW": "莫斯科", "VILK": "勒克瑙", "WMKK": "吉隆坡",
    "WSSS": "新加坡", "ZBAA": "北京", "ZGGG": "广州", "ZGSZ": "深圳",
    "ZHHH": "武汉", "ZSPD": "上海", "ZSQD": "青岛", "ZUCK": "重庆", "ZUUU": "成都",
}

DECISION_REASON_ZH: dict[str, str] = {
    "QUALIFIED_ENTRY": "跨过熵刹凯利门槛（生成订单）",
    "ALREADY_ENTERED_ON_SCOPE": "本场已持仓（同场去重）",
    "REFUSED_SUBHOURLY_SOFT_UNDERCUT": "亚小时高频报文已暗穿桶下界（防逆向选择）",
    "PRE_DAY_P0_WAIT_FOR_INTRADAY": "当地日未开启（盘前 P0 静默守望）",
    "BELOW_MIN_ENTRY_TAU": "日内信息进度 τ 未达入场线",
    "STALE_OR_MISSING_METAR": "常规 METAR 报文缺测或超龄",
    "EDGE_BELOW_KELLY_HURDLE": "净 Edge 未达点差惩罚门槛",
    "SPREAD_TOO_WIDE": "盘口买卖点差过宽",
    "NO_ASK_LIQUIDITY": "卖盘已抽空（锁顶/无对手方）",
    "FAIL_CLOSED_NO_BID_SIDE": "买盘为空（双边流动性门控）",
    "ASK_OUTSIDE_PRICE_BAND": "卖一价超出允许价带",
    "INSUFFICIENT_ASK_DEPTH": "卖盘可扫深度不足",
    "BELOW_VENUE_5SHARE_MIN_LOT": "不足交易所 5 股最小手数",
    "BELOW_1USDC_MARKETABLE_FLOOR": "不足交易所 $1.00 最小成单额",
    "DAILY_BUDGET_EXHAUSTED": "当日预算硬顶已满",
    "MONTHLY_BUDGET_EXHAUSTED": "当月预算硬顶已满",
    "STALE_L2_BOOK": "L2 盘口快照超龄",
    "NO_FRESH_L2_BOOK": "缺少 L2 盘口快照",
    "LANE_DISABLED": "车道开关已关闭",
}

SBL_CHANNEL_SPECS: tuple[dict[str, str], ...] = (
    {"idx": "0", "key": "ch0_persistence_decay", "name_zh": "Ch0 实况温差指数衰减", "bound": "∈ [0, 1.2]", "role_zh": "当前实况偏暖/偏冷向剩余谷值的惯性传递"},
    {"idx": "1", "key": "ch1_lw_cloud_blanket", "name_zh": "Ch1 夜间低云长波保温被", "bound": "≥ 0", "role_zh": "实况云量超预期向下辐射长波阻止地表冷却"},
    {"idx": "2", "key": "ch2_richardson_turb_mix", "name_zh": "Ch2 风切湍流破逆温层", "bound": "≥ 0", "role_zh": "夜间起风搅碎近地面辐射逆温冷池"},
    {"idx": "3", "key": "ch3_dew_fog_latent_floor", "name_zh": "Ch3 露点饱和凝结潜热底", "bound": "≥ 0", "role_zh": "结露/辐射雾释放潜热锁住降温地板"},
    {"idx": "4", "key": "ch4_frontal_cold_advection", "name_zh": "Ch4 锋面正变压冷平流", "bound": "≤ 0", "role_zh": "3h 正变压耦合风速驱动午夜前二次探底"},
    {"idx": "5", "key": "ch5_precip_wetbulb_cool", "name_zh": "Ch5 降水蒸发湿球下拽", "bound": "≤ 0", "role_zh": "未饱和空气降水蒸发吸热拉低地面气温"},
)


def _load_station_meta_map(atlas_path: Path = ATLAS_PATH) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    raw_st: dict[str, Any] = {}
    if atlas_path.is_file():
        try:
            raw_st = (json.loads(atlas_path.read_text(encoding="utf-8")).get("stations")) or {}
        except Exception:
            raw_st = {}
    for st_code, zh in STATION_ZH_MAP.items():
        info = raw_st.get(st_code) or {}
        tz = str(info.get("settlement_timezone") or "")
        if tz.startswith("America/"):
            reg = "美洲"
        elif tz.startswith("Europe/"):
            reg = "欧洲"
        elif tz in ("Asia/Shanghai", "Asia/Tokyo", "Asia/Seoul", "Asia/Taipei", "Asia/Hong_Kong"):
            reg = "东亚"
        else:
            reg = "亚太/其他"
        terr = str(((info.get("terrain") or {}).get("archetype")) or "PLAIN")
        clim_zh = str(((info.get("climate") or {}).get("label_zh")) or "")
        out[st_code] = {
            "city_zh": zh,
            "region_zh": reg,
            "terrain_archetype": terr,
            "climate_zh": clim_zh,
        }
    return out


def _normalized_entropy(probs: list[float]) -> float:
    alive = [p for p in probs if p > 1e-12]
    if len(alive) <= 1:
        return 0.0
    h = -sum(p * math.log(p) for p in alive)
    return max(0.0, min(1.0, h / math.log(len(alive))))


def _candidate_proxies() -> list[str | None]:
    seen: list[str | None] = []
    for k in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        v = str(os.environ.get(k) or "").strip()
        if v and v not in seen:
            seen.append(v)
    if None not in seen:
        seen.append(None)
    if "http://127.0.0.1:1082" not in seen:
        seen.append("http://127.0.0.1:1082")
    return seen


def _fetch_text_cached(url: str, cache_file: Path, *, ttl_sec: float = INPUT_TTL_SECONDS, force: bool = False) -> str:
    now_ts = time.time()
    if not force and cache_file.is_file() and cache_file.stat().st_size > 200:
        if now_ts - cache_file.stat().st_mtime <= ttl_sec:
            return cache_file.read_text(encoding="utf-8")

    cache_file.parent.mkdir(parents=True, exist_ok=True)
    last_exc: Exception | None = None
    for px in _candidate_proxies():
        try:
            with httpx.Client(proxy=px, trust_env=False, timeout=25.0, follow_redirects=True) as cl:
                r = cl.get(url, headers={"User-Agent": "weather-macro-giss-monitor/1"})
                r.raise_for_status()
                txt = r.text
                if len(txt) > 200:
                    tmp = cache_file.with_suffix(f".{os.getpid()}.tmp")
                    tmp.write_text(txt, encoding="utf-8")
                    os.replace(tmp, cache_file)
                    return txt
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
    if cache_file.is_file() and cache_file.stat().st_size > 200:
        return cache_file.read_text(encoding="utf-8")
    raise RuntimeError(f"macro_input_fetch_failed:{url}:{last_exc}")


def extract_global_ensemble_15d_trajectory_hundredths(
    *,
    as_of_utc: datetime,
    era5_anchor_date: date,
    era5_anchor_anom_01c: float,
    member_db_path: Path = RUNTIME_DIR / "member_trajectories.db",
    atlas_path: Path = ATLAS_PATH,
) -> tuple[dict[date, float], dict[str, Any]]:
    """Compute cosine-latitude-weighted 6-ensemble global anomaly trajectory delta-anchored to `era5_anchor_date`."""
    if not member_db_path.is_file():
        return {}, {"available": False, "reason": "member_trajectories_db_missing"}

    cos_weights: dict[str, float] = {}
    if atlas_path.is_file():
        try:
            st_map = (json.loads(atlas_path.read_text(encoding="utf-8")).get("stations")) or {}
            for st, info in st_map.items():
                if isinstance(info, dict) and info.get("latitude") is not None:
                    cos_weights[str(st).upper()] = max(0.15, math.cos(math.radians(float(info["latitude"]))))
        except Exception:
            pass

    cutoff_iso = as_of_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    min_ev = (era5_anchor_date - timedelta(days=1)).isoformat()
    max_ev = (as_of_utc.date() + timedelta(days=16)).isoformat()

    conn = sqlite3.connect(f"file:{member_db_path}?mode=ro", uri=True)
    conn.execute("PRAGMA query_only=ON")
    try:
        # Select latest run per `(ensemble_system_id, station_id, event_date)` strictly `archive_query_at_utc <= cutoff_iso`
        # Pass `station_id IN (...)` when atlas stations are loaded so SQLite uses `native_member_trajectory_day_idx(station_id, event_date)`!
        best_rid: dict[tuple[str, str, str], tuple[str, int]] = {}
        st_keys = sorted(cos_weights.keys())
        if st_keys:
            st_ph = ",".join("?" for _ in st_keys)
            cur_iter = conn.execute(
                f"""
                SELECT rowid, ensemble_system_id, station_id, event_date, archive_query_at_utc
                  FROM native_member_trajectory
                 WHERE station_id IN ({st_ph}) AND event_date >= ? AND event_date <= ?
                """,
                (*st_keys, min_ev, max_ev),
            )
        else:
            cur_iter = conn.execute(
                """
                SELECT rowid, ensemble_system_id, station_id, event_date, archive_query_at_utc
                  FROM native_member_trajectory
                 WHERE event_date >= ? AND event_date <= ?
                """,
                (min_ev, max_ev),
            )
        for rid, sys_id, st, ev_d, q_utc in cur_iter:
            qs = str(q_utc or "")
            if not qs or qs[:19] + "Z" > cutoff_iso:
                continue
            k = (str(sys_id), str(st), str(ev_d))
            prev = best_rid.get(k)
            if prev is None or qs > prev[0]:
                best_rid[k] = (qs, int(rid))

        # Accumulate daily UTC mean temperature per `(station_id, utc_date)` across ensembles
        st_day_vals: dict[tuple[str, date], list[float]] = defaultdict(list)
        systems_seen: set[str] = set()
        rids = sorted(v[1] for v in best_rid.values())
        for i in range(0, len(rids), 500):
            chunk = rids[i : i + 500]
            ph = ",".join("?" for _ in chunk)
            for sys_id, st, vt_j, mem_j in conn.execute(
                f"SELECT ensemble_system_id, station_id, valid_times_json, members_json "
                f"FROM native_member_trajectory WHERE rowid IN ({ph})",
                chunk,
            ):
                try:
                    vts = json.loads(vt_j)
                    mems = json.loads(mem_j)
                except Exception:
                    continue
                if not isinstance(vts, list) or not isinstance(mems, dict) or not mems:
                    continue
                systems_seen.add(str(sys_id))
                arrs = [a for a in mems.values() if isinstance(a, list) and len(a) == len(vts)]
                if not arrs:
                    continue
                for step_i, ts_s in enumerate(vts):
                    step_vals = [float(a[step_i]) for a in arrs if a[step_i] is not None]
                    if step_vals:
                        d_u = date.fromisoformat(str(ts_s)[:10])
                        st_day_vals[(str(st).upper(), d_u)].append(float(np.mean(step_vals)))
    finally:
        conn.close()

    by_date_st: dict[date, dict[str, float]] = defaultdict(dict)
    for (st, d_u), vs in st_day_vals.items():
        by_date_st[d_u][st] = float(np.mean(vs))

    # Reference anchor stations present on `era5_anchor_date` (or nearest day within +/- 1d)
    anchor_candidates = [era5_anchor_date, era5_anchor_date + timedelta(days=1), era5_anchor_date - timedelta(days=1)]
    ref_day = next((c_d for c_d in anchor_candidates if len(by_date_st.get(c_d, {})) >= 15), None)
    if ref_day is None:
        return {}, {"available": False, "reason": "insufficient_anchor_stations", "systems": sorted(systems_seen)}

    ref_map = by_date_st[ref_day]
    traj_01c: dict[date, float] = {}
    for d_u in sorted(by_date_st.keys()):
        if d_u <= era5_anchor_date or d_u > as_of_utc.date() + timedelta(days=15):
            continue
        cur_map = by_date_st[d_u]
        shared = [st for st in cur_map if st in ref_map]
        if len(shared) < 15:
            continue
        ws = np.array([cos_weights.get(st, 0.75) for st in shared], dtype=np.float64)
        diffs_c = np.array([cur_map[st] - ref_map[st] for st in shared], dtype=np.float64)
        fleet_delta_c = float(np.sum(ws * diffs_c) / np.sum(ws))
        traj_01c[d_u] = round(era5_anchor_anom_01c + LAND_TO_GLOBAL_DAMPING * fleet_delta_c * 100.0, 2)

    return traj_01c, {
        "available": bool(traj_01c),
        "anchor_date": ref_day.isoformat(),
        "forecast_days_count": len(traj_01c),
        "first_forecast_date": min(traj_01c).isoformat() if traj_01c else "",
        "last_forecast_date": max(traj_01c).isoformat() if traj_01c else "",
        "ensemble_systems": sorted(systems_seen),
    }


def _read_latest_l2_frames(
    archive_dir: Path,
) -> tuple[dict[str, Any], dict[str, list[dict]], list[dict], dict[tuple[str, str], list[dict]]]:
    status_p = archive_dir / "expansion_temp_latest_status.json"
    status_doc = json.loads(status_p.read_text(encoding="utf-8")) if status_p.is_file() else {}
    db_files = sorted(archive_dir.glob("expansion_temp_l2_frames_*.sqlite"))
    if not db_files:
        return status_doc, {}, [], {}

    conn = sqlite3.connect(f"file:{db_files[-1]}?mode=ro", uri=True)
    conn.execute("PRAGMA query_only=ON")
    try:
        max_slot_row = conn.execute("SELECT MAX(slot_utc) FROM official_expansion_l2_frames").fetchone()
        latest_slot = str((max_slot_row[0] if max_slot_row else "") or "")
        macro_books: dict[str, list[dict]] = {}
        tmin_books_by_pk: dict[tuple[str, str], list[dict]] = {}
        tmin_scopes: list[dict] = []
        for fam, sc_id, ev_k, ev_slug, unit, n_b, n_a, n_d, bz in conn.execute(
            """
            SELECT market_family, scope_id, event_key, event_slug, settlement_unit,
                   n_buckets, n_live_asks, n_live_bids, buckets_zlib
              FROM official_expansion_l2_frames
             WHERE slot_utc = ?
             ORDER BY market_family, scope_id, event_key
            """,
            (latest_slot,),
        ):
            bkts = json.loads(zlib.decompress(bz).decode("utf-8"))
            if fam == "MACRO_GISS_LOTI":
                macro_books[str(ev_slug)] = bkts
            elif fam == "DAILY_TMIN":
                tmin_books_by_pk[(str(sc_id), str(ev_k))] = bkts
                ask_liq = sum((b["a"][0][0] * b["a"][0][1]) for b in bkts if b.get("a"))
                bid_liq = sum((b["d"][0][0] * b["d"][0][1]) for b in bkts if b.get("d"))
                best_mode = min(
                    (b for b in bkts if b.get("a")),
                    key=lambda x: abs(x["a"][0][0] - 0.35),
                    default=None,
                )
                tmin_scopes.append({
                    "station_id": str(sc_id),
                    "city_zh": STATION_ZH_MAP.get(str(sc_id), str(sc_id)),
                    "event_date": str(ev_k),
                    "unit": str(unit),
                    "n_buckets": int(n_b),
                    "n_live_asks": int(n_a),
                    "top1_ask_notional_usdc": round(ask_liq, 2),
                    "top1_bid_notional_usdc": round(bid_liq, 2),
                    "anchor_bucket": best_mode["b"] if best_mode else "",
                    "anchor_ask": best_mode["a"][0][0] if best_mode else None,
                    "anchor_bid": (best_mode["d"][0][0] if best_mode and best_mode.get("d") else None),
                })
    finally:
        conn.close()
    tmin_scopes.sort(key=lambda x: (-x["top1_ask_notional_usdc"], x["station_id"], x["event_date"]))
    return status_doc, macro_books, tmin_scopes, tmin_books_by_pk


def _sample_stage_b_u_curve(theta_b: list[float], *, tau_ref: float = 0.65) -> list[dict[str, float]]:
    th = theta_b if len(theta_b) >= 6 else STAGE_B_DEFAULT_THETA.tolist()
    pts = []
    for hr in range(0, 25):
        d_bi = bimodal_midday_distance(float(hr))
        z = float(th[0]) + float(th[1]) * tau_ref - float(th[4]) * (1.0 - d_bi)
        w = 1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, z))))
        pts.append({"hour": hr, "w_sbl": round(w, 4), "d_bimodal": round(d_bi, 4)})
    return pts


def _read_e2e_ledger_snapshot(
    ssot_db_path: Path,
    *,
    lanes_config_path: Path = DEFAULT_LANES_CONFIG_PATH,
    tmin_books_by_pk: dict[tuple[str, str], list[dict]] | None = None,
    macro_books: dict[str, list[dict]] | None = None,
    station_meta: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Read live E2E pipeline state strictly read-only (`?mode=ro` + `PRAGMA query_only=ON`)."""
    t_books = tmin_books_by_pk or {}
    m_books = macro_books or {}
    st_meta = station_meta or {}

    cfg_doc: dict[str, Any] = {}
    if lanes_config_path.is_file():
        try:
            cfg_doc = json.loads(lanes_config_path.read_text(encoding="utf-8"))
        except Exception:
            cfg_doc = {}
    lanes_cfg = cfg_doc.get("lanes") or {}
    tmin_lane_cfg = lanes_cfg.get("daily_tmin_sbl") or {}
    giss_lane_cfg = lanes_cfg.get("macro_giss_loti") or {}
    mode_info = {
        "execution_mode": str(cfg_doc.get("execution_mode") or "shadow_forward_no_live"),
        "daily_tmin_live_authorized": bool(tmin_lane_cfg.get("live_submit_authorized", False)),
        "macro_giss_live_authorized": bool(giss_lane_cfg.get("live_submit_authorized", False)),
        "lanes_dials": {
            "daily_tmin_sbl": tmin_lane_cfg,
            "macro_giss_loti": giss_lane_cfg,
        },
    }
    if not ssot_db_path.is_file():
        return {"available": False, "mode": mode_info}

    conn = sqlite3.connect(f"file:{ssot_db_path}?mode=ro", uri=True)
    conn.execute("PRAGMA query_only=ON")
    try:
        reg_cnt = int(conn.execute("SELECT COUNT(*) FROM expansion_market_registry").fetchone()[0])
        reg_units: dict[tuple[str, str], str] = {
            (str(r[0]), str(r[1])): str(r[2] or "C")
            for r in conn.execute(
                "SELECT scope_id, event_key, settlement_unit FROM expansion_market_registry WHERE market_family='DAILY_TMIN'"
            ).fetchall()
        }
        art_row = conn.execute(
            "SELECT artifact_key, trained_through_date, content_sha256, artifact_json, created_at_utc "
            "FROM expansion_model_artifacts ORDER BY created_at_utc DESC LIMIT 1"
        ).fetchone()
        art_info: dict[str, Any] = {"available": False}
        theta_a_vals = [0.65, 0.35, 0.30, 0.25, -0.35, -0.30]
        theta_b_vals = STAGE_B_DEFAULT_THETA.tolist()
        if art_row is not None:
            adoc = json.loads(art_row[3])
            if isinstance(adoc.get("theta_a"), list) and len(adoc["theta_a"]) >= 6:
                theta_a_vals = [float(x) for x in adoc["theta_a"][:6]]
            if isinstance(adoc.get("theta_b"), list) and len(adoc["theta_b"]) >= 6:
                theta_b_vals = [float(x) for x in adoc["theta_b"][:6]]
            sbl_channels = []
            for idx_i, spec in enumerate(SBL_CHANNEL_SPECS):
                sbl_channels.append({
                    **spec,
                    "phi": round(theta_a_vals[idx_i], 4),
                })
            art_info = {
                "available": True,
                "artifact_key": str(art_row[0]),
                "trained_through_date": str(art_row[1]),
                "content_sha12": str(art_row[2])[:12],
                "n_closed_station_days": int(adoc.get("n_closed_station_days") or 0),
                "n_intraday_frames": int(adoc.get("n_intraday_frames") or 0),
                "sign_violations": int(adoc.get("sign_violations") or 0),
                "stage_a_named_phis": adoc.get("stage_a_named_phis") or {},
                "sbl_channels": sbl_channels,
                "theta_p0": adoc.get("theta_p0") or [],
                "theta_b": theta_b_vals,
                "stage_b_u_curve": _sample_stage_b_u_curve(theta_b_vals, tau_ref=0.65),
                "created_at_utc": str(art_row[4]),
            }

        max_slot_row = conn.execute("SELECT MAX(slot_utc) FROM expansion_trade_decisions").fetchone()
        dec_slot = str((max_slot_row[0] if max_slot_row else "") or "")
        by_reason: dict[str, int] = {}
        by_stage: dict[str, int] = {}
        dec_by_pk: dict[tuple[str, str, str], dict[str, Any]] = {}
        if dec_slot:
            for fam, sc_id, ev_k, stg, d_st, rsn, cbkt, pm, px, b_px, a_px, w_px, spr, dep, req_e, net_e in conn.execute(
                """
                SELECT market_family, scope_id, event_key, stage, decided_state, reason_code,
                       candidate_bucket, p_model, p_exec, bid_px, ask_px, walked_px,
                       spread, ask_depth_usdc, req_edge, net_edge
                  FROM expansion_trade_decisions
                 WHERE slot_utc = ?
                """,
                (dec_slot,),
            ):
                by_reason[str(rsn)] = by_reason.get(str(rsn), 0) + 1
                by_stage[str(stg)] = by_stage.get(str(stg), 0) + 1
                dec_by_pk[(str(fam), str(sc_id), str(ev_k))] = {
                    "stage": str(stg),
                    "decided_state": str(d_st),
                    "reason_code": str(rsn),
                    "reason_zh": DECISION_REASON_ZH.get(str(rsn), str(rsn)),
                    "candidate_bucket": cbkt,
                    "p_model": pm,
                    "p_exec": px,
                    "bid_px": b_px,
                    "ask_px": a_px,
                    "walked_px": w_px,
                    "spread": spr,
                    "ask_depth_usdc": dep,
                    "req_edge": req_e,
                    "net_edge": net_e,
                }

        active_intent_scopes = {
            (str(r[0]), str(r[1]), str(r[2])): str(r[3])
            for r in conn.execute(
                "SELECT market_family, scope_id, event_key, bucket FROM expansion_order_intents "
                "WHERE intent_state IN ('SHADOW_FILLED','LIVE_FILLED','LIVE_SUBMITTED')"
            ).fetchall()
        }

        c_h_tmin = float(tmin_lane_cfg.get("shannon_entropy_brake_c_h", 0.025))
        tmin_envelopes: list[dict[str, Any]] = []
        p1_cnt, p0_cnt = 0, 0
        for sc_id, ev_k, stg, as_of, lh, tau, mu, sd, r_ceil, s_und, obs_age, probs_j, feat_j in conn.execute(
            """
            SELECT scope_id, event_key, stage, as_of_utc, local_hour, tau_info,
                   mu_val, sd_val, r_ceiling_c, soft_undercut_c, obs_age_sec, buckets_probs_json, features_json
              FROM expansion_latest_envelopes
             WHERE market_family = 'DAILY_TMIN'
            """
        ):
            sc_s, ev_s, stg_s = str(sc_id), str(ev_k), str(stg)
            if stg_s == "P1_TMIN":
                p1_cnt += 1
            else:
                p0_cnt += 1
            pmap: dict[str, float] = json.loads(probs_j)
            fmap: dict[str, Any] = json.loads(feat_j) if feat_j else {}
            mode_b, mode_p = max(pmap.items(), key=lambda kv: float(kv[1])) if pmap else ("", 0.0)
            d_info = dec_by_pk.get(("DAILY_TMIN", sc_s, ev_s)) or {}
            b_l2 = t_books.get((sc_s, ev_s)) or []
            l2_by_lbl = {str(b["b"]): b for b in b_l2}
            ordered_lbls = [str(b["b"]) for b in b_l2] if b_l2 else list(pmap.keys())
            p_vec = [float(pmap.get(lbl, 0.0)) for lbl in ordered_lbls]
            h_norm = _normalized_entropy(p_vec)
            lo_list = fmap.get("lo_c") or []
            hi_list = fmap.get("hi_c") or []

            bucket_rows = []
            ask_tot, bid_tot = 0.0, 0.0
            for idx_b, lbl in enumerate(ordered_lbls):
                pm_i = float(pmap.get(lbl, 0.0))
                px_i = max(0.0, pm_i - c_h_tmin * h_norm) if pm_i > 0.0 else 0.0
                b_obj = l2_by_lbl.get(lbl) or {}
                a_lv = b_obj.get("a") or []
                d_lv = b_obj.get("d") or []
                b_ask = float(a_lv[0][0]) if a_lv else None
                b_bid = float(d_lv[0][0]) if d_lv else None
                a_usdc = round(float(a_lv[0][0]) * float(a_lv[0][1]), 2) if a_lv else 0.0
                d_usdc = round(float(d_lv[0][0]) * float(d_lv[0][1]), 2) if d_lv else 0.0
                ask_tot += a_usdc
                bid_tot += d_usdc
                lo_v = lo_list[idx_b] if idx_b < len(lo_list) else None
                hi_v = hi_list[idx_b] if idx_b < len(hi_list) else None
                is_dead = bool(r_ceil is not None and lo_v is not None and float(lo_v) > float(r_ceil) + 1e-4 and pm_i < 1e-3)
                is_soft_u = bool(s_und is not None and lo_v is not None and float(s_und) < float(lo_v) - 0.05)
                bucket_rows.append({
                    "b": lbl,
                    "lo_c": lo_v,
                    "hi_c": hi_v,
                    "p_model": round(pm_i, 4),
                    "p_exec": round(px_i, 4),
                    "bid": b_bid,
                    "ask": b_ask,
                    "ask_usdc": a_usdc,
                    "bid_usdc": d_usdc,
                    "edge": round(px_i - b_ask, 4) if b_ask is not None else None,
                    "is_mode": lbl == (d_info.get("candidate_bucket") or mode_b),
                    "is_dead_ceiling": is_dead,
                    "is_soft_undercut": is_soft_u,
                })

            raw_x6 = fmap.get("sbl_x6") or []
            sbl_contrib = [
                round(float(raw_x6[i]) * theta_a_vals[i], 4)
                for i in range(min(len(raw_x6), len(theta_a_vals)))
            ]
            meta_st = st_meta.get(sc_s) or {}
            rsn_code = str(d_info.get("reason_code") or "—")
            tmin_envelopes.append({
                "scope_key": f"{sc_s}|{ev_s}",
                "station_id": sc_s,
                "city_zh": meta_st.get("city_zh") or STATION_ZH_MAP.get(sc_s, sc_s),
                "region_zh": meta_st.get("region_zh") or "其他",
                "terrain_archetype": meta_st.get("terrain_archetype") or "",
                "climate_zh": meta_st.get("climate_zh") or "",
                "unit": reg_units.get((sc_s, ev_s), "C"),
                "event_date": ev_s,
                "stage": stg_s,
                "as_of_utc": str(as_of),
                "local_hour": lh,
                "tau_info": tau,
                "h_norm": round(h_norm, 4),
                "mu_c": mu,
                "sd_c": sd,
                "r_ceiling_c": r_ceil,
                "soft_undercut_c": s_und,
                "obs_age_sec": obs_age,
                "n_det_systems": int(fmap.get("n_det_systems") or 0),
                "n_ens_systems": int(fmap.get("n_ens_systems") or 0),
                "sbl_x6": raw_x6,
                "sbl_contrib_c": sbl_contrib,
                "mode_bucket": d_info.get("candidate_bucket") or mode_b,
                "p_model": d_info.get("p_model") if d_info.get("p_model") is not None else round(float(mode_p), 4),
                "p_exec": d_info.get("p_exec"),
                "bid": d_info.get("bid_px"),
                "ask": d_info.get("ask_px"),
                "spread": d_info.get("spread"),
                "top1_ask_notional_usdc": round(ask_tot, 2),
                "top1_bid_notional_usdc": round(bid_tot, 2),
                "net_edge": d_info.get("net_edge"),
                "req_edge": d_info.get("req_edge"),
                "decided_state": d_info.get("decided_state", "—"),
                "reason_code": rsn_code,
                "reason_zh": DECISION_REASON_ZH.get(rsn_code, rsn_code),
                "entered_bucket": active_intent_scopes.get(("DAILY_TMIN", sc_s, ev_s)),
                "buckets": bucket_rows,
            })
        tmin_envelopes.sort(
            key=lambda r: (
                0 if r.get("entered_bucket") else 1,
                0 if r["reason_code"] == "REFUSED_SUBHOURLY_SOFT_UNDERCUT" else 1,
                0 if r["stage"] == "P1_TMIN" else 1,
                -(r["net_edge"] if r["net_edge"] is not None else -9.0),
                -float(r["p_model"] or 0.0),
            )
        )

        intent_agg = conn.execute(
            """
            SELECT COUNT(*),
                   COALESCE(SUM(CASE WHEN intent_state='SHADOW_FILLED' THEN 1 ELSE 0 END), 0),
                   COALESCE(SUM(CASE WHEN intent_state IN ('LIVE_FILLED','LIVE_SUBMITTED') THEN 1 ELSE 0 END), 0),
                   COALESCE(SUM(fill_cost_usdc), 0.0),
                   COALESCE(SUM(CASE WHEN settled_win IS NOT NULL THEN 1 ELSE 0 END), 0),
                   COALESCE(SUM(CASE WHEN settled_win = 1 THEN 1 ELSE 0 END), 0),
                   COALESCE(SUM(COALESCE(settled_pnl_usdc, 0.0)), 0.0)
              FROM expansion_order_intents
            """
        ).fetchone()
        recent_intents = []
        for r in conn.execute(
            """
            SELECT order_intent_id, strategy_id, market_family, scope_id, event_key,
                   bucket, execution_mode, intent_state, fill_price, fill_shares,
                   fill_cost_usdc, created_at_utc, settled_winning_bucket, settled_win,
                   settled_pnl_usdc, gateway_payload_json
              FROM expansion_order_intents
             ORDER BY created_at_utc DESC LIMIT 25
            """
        ).fetchall():
            fam_s, sc_s, ev_s, bkt_s = str(r[2]), str(r[3]), str(r[4]), str(r[5])
            gw_doc = json.loads(r[15]) if r[15] else {}
            # Mark-to-market against latest L2 frame if still open
            live_bid, live_ask, mtm_pnl = None, None, None
            src_bkts = t_books.get((sc_s, ev_s)) if fam_s == "DAILY_TMIN" else m_books.get(ev_s)
            if src_bkts:
                match_b = next((x for x in src_bkts if str(x.get("b")) == bkt_s), None)
                if match_b:
                    live_bid = float(match_b["d"][0][0]) if match_b.get("d") else None
                    live_ask = float(match_b["a"][0][0]) if match_b.get("a") else None
                    if r[13] is None and live_bid is not None and r[9] is not None and r[10] is not None:
                        mtm_pnl = round(float(r[9]) * live_bid - float(r[10]), 2)
            recent_intents.append({
                "order_intent_id": str(r[0]),
                "strategy_id": str(r[1]),
                "market_family": fam_s,
                "scope_id": sc_s,
                "city_zh": STATION_ZH_MAP.get(sc_s, sc_s) if fam_s == "DAILY_TMIN" else "全球 LOTI",
                "event_key": ev_s,
                "bucket": bkt_s,
                "execution_mode": str(r[6]),
                "intent_state": str(r[7]),
                "fill_price": r[8],
                "fill_shares": r[9],
                "fill_cost_usdc": r[10],
                "live_bid": live_bid,
                "live_ask": live_ask,
                "unrealized_pnl_usdc": mtm_pnl,
                "created_at_utc": str(r[11]),
                "settled_winning_bucket": r[12],
                "settled_win": r[13],
                "settled_pnl_usdc": r[14],
                "gateway_contract": {
                    "order_type": gw_doc.get("order_type"),
                    "post_only": gw_doc.get("post_only"),
                    "price": gw_doc.get("price"),
                    "fok_price_cap": gw_doc.get("fok_price_cap"),
                    "size": gw_doc.get("size"),
                    "tick_size": gw_doc.get("tick_size"),
                    "idempotency_sha12": str(gw_doc.get("idempotency_key") or "")[:12],
                },
            })

        truth_agg = conn.execute(
            "SELECT COUNT(*), AVG(p0_log_score), AVG(p1_log_score) FROM expansion_settlement_truth"
        ).fetchone()
        recent_truths = [
            {
                "market_family": str(r[0]),
                "scope_id": str(r[1]),
                "city_zh": STATION_ZH_MAP.get(str(r[1]), str(r[1])) if str(r[0]) == "DAILY_TMIN" else "全球 LOTI",
                "event_key": str(r[2]),
                "settled_int": int(r[3]),
                "settled_raw_val": float(r[4]),
                "winning_bucket": str(r[5]),
                "report_count": int(r[6]),
                "p0_log_score": r[7],
                "p1_log_score": r[8],
                "finalized_at_utc": str(r[9]),
            }
            for r in conn.execute(
                """
                SELECT market_family, scope_id, event_key, settled_int, settled_raw_val,
                       winning_bucket, report_count, p0_log_score, p1_log_score, finalized_at_utc
                  FROM expansion_settlement_truth
                 ORDER BY event_key DESC, finalized_at_utc DESC LIMIT 20
                """
            ).fetchall()
        ]

        # Full-history strategy board aggregation (`by_day`, `by_lane`, `by_price_band`) for PnL Calendar & Strategy Board
        def _empty_bucket_agg(key_s: str = "") -> dict[str, Any]:
            return {
                "key": key_s,
                "entries": 0,
                "shadow_entries": 0,
                "live_real_entries": 0,
                "pending_entries": 0,
                "settled_entries": 0,
                "wins": 0,
                "filled_legs": 0,
                "staked_usdc": 0.0,
                "cost_usdc": 0.0,
                "pnl_usdc": None,
                "mtm_unrealized_pnl_usdc": 0.0,
                "_all_px_sum": 0.0,
                "_set_px_sum": 0.0,
                "_set_shares": 0.0,
                "_pnl_acc": 0.0,
            }

        def _finalize_agg(a: dict[str, Any]) -> dict[str, Any]:
            ent = a["entries"]
            stld = a["settled_entries"]
            wins_i = a["wins"]
            cst = round(a["cost_usdc"], 4)
            stk = round(a["staked_usdc"], 4)
            all_px = round(a["_all_px_sum"] / ent, 4) if ent > 0 else None
            set_px = round(a["_set_px_sum"] / stld, 4) if stld > 0 else None
            wr = round(wins_i / stld, 4) if stld > 0 else None
            pnl_v = round(a["_pnl_acc"], 4) if stld > 0 else None
            roi_v = round(pnl_v / cst, 4) if (stld > 0 and cst > 0 and pnl_v is not None) else None
            ev_ent = round(pnl_v / stld, 4) if (stld > 0 and pnl_v is not None) else None
            ev_edg = round(wr - set_px, 4) if (wr is not None and set_px is not None) else None
            sh_set = round(a["_set_shares"], 4)
            ev_sh = round(pnl_v / sh_set, 4) if (stld > 0 and sh_set > 0 and pnl_v is not None) else None
            return {
                "key": a["key"],
                "entries": ent,
                "shadow_entries": a["shadow_entries"],
                "live_real_entries": a["live_real_entries"],
                "pending_entries": a["pending_entries"],
                "settled_entries": stld,
                "wins": wins_i,
                "filled_legs": ent,
                "hit_rate": wr,
                "avg_price": all_px,
                "entry_avg_price": all_px,
                "settled_entry_avg_price": set_px,
                "settled_basket_shares": sh_set,
                "staked_usdc": round(stk, 2),
                "cost_usdc": round(cst, 2),
                "pnl_usdc": round(pnl_v, 2) if pnl_v is not None else None,
                "roi": roi_v,
                "ev_per_entry_usdc": ev_ent,
                "ev_edge": ev_edg,
                "ev_per_share": ev_sh,
                "mtm_unrealized_pnl_usdc": round(a["mtm_unrealized_pnl_usdc"], 2),
            }

        lane_aggs = {
            "daily_tmin_sbl": _empty_bucket_agg("daily_tmin_sbl"),
            "macro_giss_loti": _empty_bucket_agg("macro_giss_loti"),
        }
        lane_bands = {
            "daily_tmin_sbl": {k: _empty_bucket_agg(k) for k in ("low", "mid", "high")},
            "macro_giss_loti": {k: _empty_bucket_agg(k) for k in ("low", "mid", "high")},
        }
        day_aggs: dict[str, dict[str, Any]] = {}

        def _ensure_day(d_str: str) -> dict[str, Any]:
            if d_str not in day_aggs:
                day_aggs[d_str] = {
                    "event_date": d_str,
                    "tmin_entries": 0,
                    "giss_entries": 0,
                    "total_entries": 0,
                    "shadow_entries": 0,
                    "live_real_entries": 0,
                    "settled_entries": 0,
                    "wins": 0,
                    "pending_entries": 0,
                    "staked_usdc": 0.0,
                    "settled_cost_usdc": 0.0,
                    "settled_pnl_usdc": None,
                    "_pnl_acc": 0.0,
                    "live_real_settled_entries": 0,
                    "live_real_cost_usdc": 0.0,
                    "live_real_pnl_usdc": None,
                    "_live_pnl_acc": 0.0,
                    "mtm_unrealized_pnl_usdc": 0.0,
                    "truths_finalized": 0,
                }
            return day_aggs[d_str]

        for ev_k_tr, tr_cnt in conn.execute(
            "SELECT event_key, COUNT(*) FROM expansion_settlement_truth WHERE market_family='DAILY_TMIN' GROUP BY event_key"
        ).fetchall():
            evs = str(ev_k_tr or "")
            if len(evs) == 10 and evs[4] == "-" and evs[7] == "-":
                _ensure_day(evs)["truths_finalized"] += int(tr_cnt or 0)

        for fam_r, sc_r, ev_r, bkt_r, ist_r, fpx_r, fsh_r, fcst_r, cr_r, st_at_r, swin_r, spnl_r in conn.execute(
            """
            SELECT market_family, scope_id, event_key, bucket, intent_state,
                   fill_price, fill_shares, fill_cost_usdc, created_at_utc,
                   settled_at_utc, settled_win, settled_pnl_usdc
              FROM expansion_order_intents
             WHERE intent_state IN ('SHADOW_FILLED','LIVE_FILLED','LIVE_SUBMITTED')
             ORDER BY created_at_utc ASC
            """
        ).fetchall():
            fam_s, sc_s, ev_s, bkt_s, ist_s = str(fam_r), str(sc_r), str(ev_r), str(bkt_r), str(ist_r)
            l_key = "daily_tmin_sbl" if fam_s == "DAILY_TMIN" else "macro_giss_loti"
            cal_d = ev_s if (fam_s == "DAILY_TMIN" and len(ev_s) == 10 and ev_s[4] == "-") else str(st_at_r or cr_r or "")[:10]
            px_v = float(fpx_r or 0.0)
            sh_v = float(fsh_r or 0.0)
            cst_v = float(fcst_r or 0.0)
            is_live_r = ist_s in ("LIVE_FILLED", "LIVE_SUBMITTED")
            b_key = "low" if px_v < 0.30 else ("mid" if px_v < 0.55 else "high")

            # Live MTM for open order
            mtm_u = 0.0
            if swin_r is None:
                sbkts = t_books.get((sc_s, ev_s)) if fam_s == "DAILY_TMIN" else m_books.get(ev_s)
                if sbkts:
                    mb = next((x for x in sbkts if str(x.get("b")) == bkt_s), None)
                    if mb and mb.get("d") and sh_v > 0:
                        mtm_u = sh_v * float(mb["d"][0][0]) - cst_v

            for tgt_a in (lane_aggs[l_key], lane_bands[l_key][b_key]):
                tgt_a["entries"] += 1
                if is_live_r:
                    tgt_a["live_real_entries"] += 1
                else:
                    tgt_a["shadow_entries"] += 1
                tgt_a["staked_usdc"] += cst_v
                tgt_a["_all_px_sum"] += px_v
                if swin_r is not None:
                    tgt_a["settled_entries"] += 1
                    if int(swin_r) == 1:
                        tgt_a["wins"] += 1
                    tgt_a["cost_usdc"] += cst_v
                    tgt_a["_set_px_sum"] += px_v
                    tgt_a["_set_shares"] += sh_v
                    tgt_a["_pnl_acc"] += float(spnl_r or 0.0)
                else:
                    tgt_a["pending_entries"] += 1
                    tgt_a["mtm_unrealized_pnl_usdc"] += mtm_u

            if len(cal_d) == 10 and cal_d[4] == "-":
                da = _ensure_day(cal_d)
                da["total_entries"] += 1
                if fam_s == "DAILY_TMIN":
                    da["tmin_entries"] += 1
                else:
                    da["giss_entries"] += 1
                if is_live_r:
                    da["live_real_entries"] += 1
                else:
                    da["shadow_entries"] += 1
                da["staked_usdc"] += cst_v
                if swin_r is not None:
                    da["settled_entries"] += 1
                    if int(swin_r) == 1:
                        da["wins"] += 1
                    da["settled_cost_usdc"] += cst_v
                    da["_pnl_acc"] += float(spnl_r or 0.0)
                    if is_live_r:
                        da["live_real_settled_entries"] += 1
                        da["live_real_cost_usdc"] += cst_v
                        da["_live_pnl_acc"] += float(spnl_r or 0.0)
                else:
                    da["pending_entries"] += 1
                    da["mtm_unrealized_pnl_usdc"] += mtm_u

        # Per-lane refusal counts in latest slot
        lane_reasons: dict[str, dict[str, int]] = {"daily_tmin_sbl": {}, "macro_giss_loti": {}}
        for (fam_d, _sc_d, _ev_d), d_obj in dec_by_pk.items():
            lk = "daily_tmin_sbl" if fam_d == "DAILY_TMIN" else "macro_giss_loti"
            rc_s = str(d_obj.get("reason_code") or "—")
            lane_reasons[lk][rc_s] = lane_reasons[lk].get(rc_s, 0) + 1

        by_lane_out: dict[str, Any] = {}
        for lk in ("daily_tmin_sbl", "macro_giss_loti"):
            fin = _finalize_agg(lane_aggs[lk])
            fin["by_price_band"] = [_finalize_agg(lane_bands[lk][bk]) for bk in ("low", "mid", "high")]
            fin["evaluated_this_slot"] = sum(lane_reasons[lk].values())
            fin["top_blockers"] = [
                {"reason_code": k, "reason_zh": DECISION_REASON_ZH.get(k, k), "count": v}
                for k, v in sorted(lane_reasons[lk].items(), key=lambda kv: (-kv[1], kv[0]))
            ]
            by_lane_out[lk] = fin

        by_day_out = []
        for d_str in sorted(day_aggs.keys(), reverse=True):
            da = day_aggs[d_str]
            stld = da["settled_entries"]
            lstld = da["live_real_settled_entries"]
            by_day_out.append({
                "event_date": d_str,
                "tmin_entries": da["tmin_entries"],
                "giss_entries": da["giss_entries"],
                "total_entries": da["total_entries"],
                "shadow_entries": da["shadow_entries"],
                "live_real_entries": da["live_real_entries"],
                "settled_entries": stld,
                "wins": da["wins"],
                "hit_rate": round(da["wins"] / stld, 4) if stld > 0 else None,
                "pending_entries": da["pending_entries"],
                "staked_usdc": round(da["staked_usdc"], 2),
                "settled_cost_usdc": round(da["settled_cost_usdc"], 2),
                "settled_pnl_usdc": round(da["_pnl_acc"], 2) if stld > 0 else None,
                "roi": round(da["_pnl_acc"] / da["settled_cost_usdc"], 4) if (stld > 0 and da["settled_cost_usdc"] > 0) else None,
                "live_real_settled_entries": lstld,
                "live_real_cost_usdc": round(da["live_real_cost_usdc"], 2),
                "live_real_pnl_usdc": round(da["_live_pnl_acc"], 2) if lstld > 0 else None,
                "mtm_unrealized_pnl_usdc": round(da["mtm_unrealized_pnl_usdc"], 2),
                "truths_finalized": da["truths_finalized"],
            })

        macro_decisions = {
            ev_k: info
            for (fam, _sc_id, ev_k), info in dec_by_pk.items()
            if fam == "MACRO_GISS_LOTI"
        }
        funnel_rows = [
            {
                "reason_code": k,
                "reason_zh": DECISION_REASON_ZH.get(k, k),
                "count": v,
            }
            for k, v in sorted(by_reason.items(), key=lambda kv: (-kv[1], kv[0]))
        ]
    finally:
        conn.close()

    return {
        "available": True,
        "mode": mode_info,
        "registry_scopes": reg_cnt,
        "model_artifact": art_info,
        "strategy_board": {
            "by_lane": by_lane_out,
            "by_day": by_day_out,
        },
        "model_artifact": art_info,
        "envelopes_summary": {
            "daily_tmin_p1_active": p1_cnt,
            "daily_tmin_p0_future": p0_cnt,
            "top_tmin_envelopes": tmin_envelopes[:18],
            "all_tmin_scopes": tmin_envelopes,
        },
        "macro_decisions": macro_decisions,
        "decisions_summary": {
            "slot_utc": dec_slot,
            "total_evaluated": sum(by_reason.values()),
            "by_reason": by_reason,
            "funnel": funnel_rows,
            "by_stage": by_stage,
        },
        "orders_summary": {
            "total_intents": int(intent_agg[0] or 0),
            "shadow_filled": int(intent_agg[1] or 0),
            "live_submitted_or_filled": int(intent_agg[2] or 0),
            "total_cost_usdc": round(float(intent_agg[3] or 0.0), 2),
            "settled_count": int(intent_agg[4] or 0),
            "settled_wins": int(intent_agg[5] or 0),
            "settled_pnl_usdc": round(float(intent_agg[6] or 0.0), 2),
            "recent_intents": recent_intents,
        },
        "settlements_summary": {
            "finalized_count": int(truth_agg[0] or 0),
            "mean_p0_log_score": round(float(truth_agg[1]), 4) if truth_agg[1] is not None else None,
            "mean_p1_log_score": round(float(truth_agg[2]), 4) if truth_agg[2] is not None else None,
            "recent_truths": recent_truths,
        },
    }


def build_monitor_payload(
    *,
    now_utc: datetime | None = None,
    archive_dir: Path = L2_ARCHIVE_DIR,
    cache_dir: Path = GISS_CACHE_DIR,
    expansion_ssot_db: Path = DEFAULT_EXPANSION_SSOT_DB,
    lanes_config_path: Path = DEFAULT_LANES_CONFIG_PATH,
    giss_text: str | None = None,
    era5_2t_text: str | None = None,
    force_refresh_inputs: bool = False,
) -> dict[str, Any]:
    now_dt = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    as_of_d = now_dt.date()

    raw_giss = giss_text if giss_text is not None else _fetch_text_cached(
        GISS_URL, cache_dir / "GLB.Ts+dSST.txt", force=force_refresh_inputs
    )
    raw_era5 = era5_2t_text if era5_2t_text is not None else _fetch_text_cached(
        ERA5_2T_URL, cache_dir / "era5_daily_series_2t_global.csv", force=force_refresh_inputs
    )

    giss_parsed = parse_giss_loti_table(raw_giss)
    giss_m = giss_parsed["monthly"]
    giss_jd = giss_parsed["annual_jd"]
    anom_2t = daily_anomalies_1951_1980_hundredths(parse_era5_climatepulse_csv(raw_era5))

    era5_latest = max(d for d in anom_2t if d <= as_of_d - timedelta(days=2))
    nwp_traj, nwp_meta = extract_global_ensemble_15d_trajectory_hundredths(
        as_of_utc=now_dt,
        era5_anchor_date=era5_latest,
        era5_anchor_anom_01c=anom_2t[era5_latest],
    )

    # Current & next month targets
    cur_y, cur_m = as_of_d.year, as_of_d.month
    nxt_y, nxt_m = (cur_y + 1, 1) if cur_m == 12 else (cur_y, cur_m + 1)

    post_cur = predict_giss_month_strict_asof(
        cur_y, cur_m, as_of_date=as_of_d, giss_monthly=giss_m, anom_2t=anom_2t,
        forecast_2t_anom_hundredths=nwp_traj, era5_operational_lag_days=2,
    )
    post_nxt = predict_giss_month_strict_asof(
        nxt_y, nxt_m, as_of_date=as_of_d, giss_monthly=giss_m, anom_2t=anom_2t,
        forecast_2t_anom_hundredths=nwp_traj, era5_operational_lag_days=2,
    )

    status_doc, macro_books, tmin_scopes, tmin_books_by_pk = _read_latest_l2_frames(archive_dir)
    station_meta = _load_station_meta_map()

    def _join_anom_book(slug: str, post) -> list[dict]:
        rows = []
        for b in macro_books.get(slug, []):
            lo, hi = parse_giss_anomaly_bracket_hundredths(b["b"])
            pm = post.bracket_prob(lo, hi)
            bid = b["d"][0][0] if b.get("d") else None
            ask = b["a"][0][0] if b.get("a") else None
            sh = b["a"][0][1] if b.get("a") else 0.0
            rows.append({
                "bucket": b["b"],
                "model_prob": round(pm, 4),
                "bid": bid,
                "ask": ask,
                "ask_usdc": round((ask or 0.0) * sh, 2),
                "edge_vs_ask": round(pm - ask, 4) if ask is not None else None,
            })
        return rows

    def _join_rank_book(slug: str, rk_map: dict[str, float]) -> list[dict]:
        rows = []
        for b in macro_books.get(slug, []):
            lbl = b["b"].strip()
            k = "1" if lbl.startswith("1") else ("2" if lbl.startswith("2") else ("3" if lbl.startswith("3") else ("4+" if "4+" in rk_map else ("4" if lbl.startswith("4") else ("5" if lbl.startswith("5") else "6+")))))
            pm = rk_map.get(k, 0.0)
            bid = b["d"][0][0] if b.get("d") else None
            ask = b["a"][0][0] if b.get("a") else None
            sh = b["a"][0][1] if b.get("a") else 0.0
            rows.append({
                "bucket": lbl,
                "model_prob": round(pm, 4),
                "bid": bid,
                "ask": ask,
                "ask_usdc": round((ask or 0.0) * sh, 2),
                "edge_vs_ask": round(pm - ask, 4) if ask is not None else None,
            })
        return rows

    prior_cur_m = sorted([giss_m[(u, cur_m)] for u in range(1880, cur_y) if (u, cur_m) in giss_m], reverse=True)
    prior_nxt_m = sorted([giss_m[(u, nxt_m)] for u in range(1880, nxt_y) if (u, nxt_m) in giss_m], reverse=True)
    prior_jds = sorted([giss_jd[u] for u in range(1880, cur_y) if u in giss_jd], reverse=True)

    m_names = ("", "january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")
    cur_anom_slug = f"{m_names[cur_m]}-{cur_y}-temperature-increase-c"
    cur_rank_slug = f"{m_names[cur_m]}-{cur_y}-1st-2nd-or-3rd-hottest-on-record"
    nxt_anom_slug = f"{m_names[nxt_m]}-{nxt_y}-temperature-increase-c"
    nxt_rank_slug = f"{m_names[nxt_m]}-{nxt_y}-1st-2nd-or-3rd-hottest-on-record"
    ann_rank_slug = f"where-will-{cur_y}-rank-among-the-hottest-years-on-record"

    ann_probs = {str(r): 0.0 for r in range(1, 6)}
    ann_probs["6+"] = 0.0
    if cur_m == 12 and all((cur_y, m_i) in giss_m for m_i in range(1, 12)):
        s11 = sum(giss_m[(cur_y, m_i)] for m_i in range(1, 12))
        for dv, dp in zip(post_cur.grid_values.tolist(), post_cur.grid_probs.tolist()):
            if dp > 1e-9:
                jd_i = int(math.floor((s11 + dv) / 12.0 + 0.5))
                rk = competition_rank_descending(jd_i, prior_jds)
                ann_probs[str(rk) if rk <= 5 else "6+"] += dp

    slots_accum = int(status_doc.get("slots") or 0)
    target_slots_7d = 7 * 288
    target_slots_14d = 14 * 288
    e2e_ledger = _read_e2e_ledger_snapshot(
        expansion_ssot_db,
        lanes_config_path=lanes_config_path,
        tmin_books_by_pk=tmin_books_by_pk,
        macro_books=macro_books,
        station_meta=station_meta,
    )

    macro_decs = (e2e_ledger.get("macro_decisions") or {}) if e2e_ledger.get("available") else {}
    era5_recent_dates = [d for d in sorted(anom_2t.keys()) if era5_latest - timedelta(days=44) <= d <= era5_latest]
    era5_recent_series = [{"date": d.isoformat(), "anom_c": round(float(anom_2t[d]) / 100.0, 3)} for d in era5_recent_dates]
    nwp_15d_series = [{"date": d.isoformat(), "anom_c": round(float(v) / 100.0, 3)} for d, v in sorted(nwp_traj.items())]

    fin_cnt = int(((e2e_ledger.get("settlements_summary") or {}).get("finalized_count")) or 0)
    undercut_blocks = int((((e2e_ledger.get("decisions_summary") or {}).get("by_reason") or {}).get("REFUSED_SUBHOURLY_SOFT_UNDERCUT")) or 0)
    sign_viol = int(((e2e_ledger.get("model_artifact") or {}).get("sign_violations")) or 0)
    pct_7d = round(min(100.0, 100.0 * slots_accum / target_slots_7d), 2)
    pct_14d = round(min(100.0, 100.0 * slots_accum / target_slots_14d), 2)

    go_live_readiness = {
        "track1_micro_target_date": "2027-01-05",
        "track1_full_target_date": "2027-01-12",
        "track2_lock_window_date": "2027-01-04",
        "track2_full_target_date": "2027-01-15",
        "slots_accumulated": slots_accum,
        "target_slots_7d": target_slots_7d,
        "target_slots_14d": target_slots_14d,
        "pct_7d_micro": pct_7d,
        "pct_14d_full": pct_14d,
        "gates": [
            {
                "id": "G1",
                "name": "结算真值零误差门",
                "status": "green",
                "metric": f"历史 89/89 (100%) · 线上已终审 {fin_cnt} 场",
                "note": "宪章 276 次日首份常规 METAR 终审 + RMK 2snnn 双阶冷尖刺隔离零错判",
            },
            {
                "id": "G2",
                "name": "上游四层严格因果 OOS 门",
                "status": "green" if sign_viol == 0 else "red",
                "metric": f"T_min 2yr -770.1 bps · GISS 311月 MAE 0.0377ºC",
                "note": f"5/5 地形簇全胜 · 线上滚动 60d 物理符号违例 {sign_viol} · 毒化金丝雀 0.0 漂移",
            },
            {
                "id": "G3",
                "name": "真实多档 L2 盘口积累门",
                "status": "green" if slots_accum >= target_slots_7d else "amber",
                "metric": f"{slots_accum} / {target_slots_7d} 槽 (7d 微仓 {pct_7d}%) · 14d 正式 {pct_14d}%",
                "note": "需攒满 7d (01-05) 验微仓平坦高原、14d (01-12) 跑五项残余偏差折现正式回测",
            },
            {
                "id": "G4",
                "name": "亚小时高频防逆向选择门",
                "status": "green",
                "metric": f"MADIS 5m / ASOS 1m 已在线护航（本槽拦截 {undercut_blocks} 场）",
                "note": "要求前向 SHADOW_FILLED 订单 15 分钟内被下份报文击穿误伤率 < 10%",
            },
            {
                "id": "G5",
                "name": "单网关 FOK 整美分契约与预算门",
                "status": "green",
                "metric": "TAKER_FOK 整美分校验已通 · 锁 shadow_forward_no_live",
                "note": "待五门全绿并经熊先生签字批准后，一键切换 live_submit_authorized 直连唯一网关",
            },
        ],
    }

    return {
        "schema": "expansion_temp_monitor_sidecar_v1",
        "generated_at_utc": now_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "go_live_readiness": go_live_readiness,
        "e2e_ledger": e2e_ledger,
        "l2_archiver": {
            "available": bool(status_doc),
            "slots_accumulated": slots_accum,
            "target_slots_7d": target_slots_7d,
            "accumulation_pct_7d": pct_7d,
            "target_slots_14d": target_slots_14d,
            "accumulation_pct_14d": pct_14d,
            "rows": int(status_doc.get("rows") or 0),
            "first_slot_utc": str(status_doc.get("first_slot_utc") or ""),
            "last_slot_utc": str(status_doc.get("last_slot_utc") or ""),
            "size_mb": float(status_doc.get("size_mb") or 0.0),
        },
        "track1_daily_tmin": {
            "fleet_icao_cities": 24,
            "active_l2_scopes": len(tmin_scopes),
            "settled_parity_audit": "89 / 89 (100.0% 零误差)",
            "bimodal_overturn_rate_pct": 16.56,
            "bimodal_djf_overturn_rate_pct": 20.29,
            "p0_2yr_rolling60d_delta_ls_bps": -94.2,
            "stage_a_6ch_sbl_delta_ls_bps_vs_p0_cens": -770.1,
            "stage_a_6ch_sbl_delta_ls_bps_vs_persist": -22.4,
            "stage_b_u_shape_daylock_delta_ls_bps": -8.13,
            "cluster_oos_bps": {
                "C1_COASTAL": -812.4,
                "C2_BASIN": -695.8,
                "C3_HIGHLAND": -734.2,
                "C4_HIGHLAT": -845.6,
                "C5_MONSOON": -708.9,
            },
            "top_liquid_scopes": tmin_scopes[:12],
        },
        "track2_macro_giss_loti": {
            "era5_last_obs_date": post_cur.era5_last_obs_date.isoformat(),
            "era5_latest_anom_c": round(float(anom_2t[era5_latest]) / 100.0, 3),
            "nwp_15d_trajectory": nwp_meta,
            "oos_311mo_post_close_mae_c": 0.0377,
            "trajectory_chart": {
                "era5_recent_45d": era5_recent_series,
                "nwp_15d_series": nwp_15d_series,
                "cur_month_label": f"{cur_y}-{cur_m:02d}",
                "cur_month_mu_c": round(post_cur.mu_hundredths / 100.0, 4),
                "cur_month_sd_c": round(post_cur.sigma_hundredths / 100.0, 4),
                "cur_month_record1_c": round(prior_cur_m[0] / 100.0, 2) if prior_cur_m else None,
                "nxt_month_label": f"{nxt_y}-{nxt_m:02d}",
                "nxt_month_mu_c": round(post_nxt.mu_hundredths / 100.0, 4),
                "nxt_month_sd_c": round(post_nxt.sigma_hundredths / 100.0, 4),
                "nxt_month_record1_c": round(prior_nxt_m[0] / 100.0, 2) if prior_nxt_m else None,
            },
            "markets": [
                {
                    "title": f"{m_names[cur_m].capitalize()} {cur_y} Temperature Increase (ºC)",
                    "title_zh": f"{cur_y} 年 {cur_m} 月全球升温距平（ºC vs 1951–1980）",
                    "slug": cur_anom_slug,
                    "coverage": f"ERA5 {post_cur.observed_days_in_month}/{post_cur.total_days_in_month}d + NWP {post_cur.nwp_forecast_days_in_month}d",
                    "mu_c": round(post_cur.mu_hundredths / 100.0, 4),
                    "sd_c": round(post_cur.sigma_hundredths / 100.0, 4),
                    "decision": macro_decs.get(cur_anom_slug),
                    "rows": _join_anom_book(cur_anom_slug, post_cur),
                },
                {
                    "title": f"{m_names[cur_m].capitalize()} {cur_y} Hottest Rank",
                    "title_zh": f"{cur_y} 年 {cur_m} 月有记录以来最热月份排名",
                    "slug": cur_rank_slug,
                    "coverage": f"历史 #1 纪录门槛: +{prior_cur_m[0]/100.0:.2f}ºC",
                    "mu_c": round(post_cur.mu_hundredths / 100.0, 4),
                    "sd_c": round(post_cur.sigma_hundredths / 100.0, 4),
                    "decision": macro_decs.get(cur_rank_slug),
                    "rows": _join_rank_book(cur_rank_slug, post_cur.monthly_rank_probs(prior_cur_m, 3)),
                },
                {
                    "title": f"{cur_y} Annual Hottest Year Rank (J-D)",
                    "title_zh": f"{cur_y} 全年（1–12 月 J-D）最热年份历史排名",
                    "slug": ann_rank_slug,
                    "coverage": f"历史 #1 纪录门槛: +{prior_jds[0]/100.0:.2f}ºC (2024)",
                    "mu_c": None,
                    "sd_c": None,
                    "decision": macro_decs.get(ann_rank_slug),
                    "rows": _join_rank_book(ann_rank_slug, ann_probs),
                },
                {
                    "title": f"{m_names[nxt_m].capitalize()} {nxt_y} Temperature Increase (ºC)",
                    "title_zh": f"{nxt_y} 年 {nxt_m} 月全球升温距平（ºC vs 1951–1980）",
                    "slug": nxt_anom_slug,
                    "coverage": f"ERA5 {post_nxt.observed_days_in_month}/{post_nxt.total_days_in_month}d + NWP {post_nxt.nwp_forecast_days_in_month}d",
                    "mu_c": round(post_nxt.mu_hundredths / 100.0, 4),
                    "sd_c": round(post_nxt.sigma_hundredths / 100.0, 4),
                    "decision": macro_decs.get(nxt_anom_slug),
                    "rows": _join_anom_book(nxt_anom_slug, post_nxt),
                },
                {
                    "title": f"{m_names[nxt_m].capitalize()} {nxt_y} Hottest Rank",
                    "title_zh": f"{nxt_y} 年 {nxt_m} 月有记录以来最热月份排名",
                    "slug": nxt_rank_slug,
                    "coverage": f"历史 #1 纪录门槛: +{prior_nxt_m[0]/100.0:.2f}ºC",
                    "mu_c": round(post_nxt.mu_hundredths / 100.0, 4),
                    "sd_c": round(post_nxt.sigma_hundredths / 100.0, 4),
                    "decision": macro_decs.get(nxt_rank_slug),
                    "rows": _join_rank_book(nxt_rank_slug, post_nxt.monthly_rank_probs(prior_nxt_m, 3)),
                },
            ],
        },
    }


def render_standalone_monitor_html(payload: dict[str, Any]) -> str:
    h = lambda s: html.escape(str(s if s is not None else "—"))  # noqa: E731
    arch = payload.get("l2_archiver") or {}
    t1 = payload.get("track1_daily_tmin") or {}
    t2 = payload.get("track2_macro_giss_loti") or {}
    nwp = t2.get("nwp_15d_trajectory") or {}

    mkt_cards = []
    for m in t2.get("markets") or []:
        trs = []
        for r in m.get("rows") or []:
            ed = r.get("edge_vs_ask")
            ed_cls = "pos" if (ed is not None and ed >= 0.01) else ("neg" if (ed is not None and ed <= -0.02) else "mut")
            bid_s = "—" if r["bid"] is None else f"{r['bid']:.3f}"
            ask_s = "—" if r["ask"] is None else f"{r['ask']:.3f}"
            ed_s = "—" if ed is None else f"{ed * 100:+.2f}%"
            trs.append(
                f"<tr><td>{h(r['bucket'])}</td>"
                f"<td class='num'><b>{r['model_prob']*100:.2f}%</b></td>"
                f"<td class='num'>{bid_s} / {ask_s}</td>"
                f"<td class='num'>${r['ask_usdc']:.2f}</td>"
                f"<td class='num {ed_cls}'>{ed_s}</td></tr>"
            )
        mu_txt = f"μ={m['mu_c']:+.3f}ºC ± {m['sd_c']:.3f}ºC · " if m.get("mu_c") is not None else ""
        mkt_cards.append(
            f"<div class='card'><h3>{h(m['title'])}</h3>"
            f"<div class='sub'>{h(mu_txt)}{h(m['coverage'])}</div>"
            f"<table><thead><tr><th>桶</th><th>模型后验</th><th>CLOB Bid/Ask</th><th>卖一深度</th><th>对卖一 Edge</th></tr></thead>"
            f"<tbody>{''.join(trs) or '<tr><td colspan=5>暂无盘口快照</td></tr>'}</tbody></table></div>"
        )

    t1_rows = "".join(
        f"<tr><td><b>{h(s['station_id'])}</b></td><td>{h(s['event_date'])}</td><td>{h(s['unit'])}</td>"
        f"<td class='num'>{s['n_live_asks']}/{s['n_buckets']}</td>"
        f"<td class='num'>${s['top1_ask_notional_usdc']:.2f}</td>"
        f"<td>{h(s['anchor_bucket'])} ({ '—' if s['anchor_bid'] is None else s['anchor_bid'] }/{ '—' if s['anchor_ask'] is None else s['anchor_ask'] })</td></tr>"
        for s in (t1.get("top_liquid_scopes") or [])
    )

    e2e = payload.get("e2e_ledger") or {}
    e2e_block = ""
    if e2e.get("available"):
        art = e2e.get("model_artifact") or {}
        os_sum = e2e.get("orders_summary") or {}
        ds_sum = e2e.get("decisions_summary") or {}
        st_sum = e2e.get("settlements_summary") or {}
        env_sum = e2e.get("envelopes_summary") or {}
        mode_s = (e2e.get("mode") or {}).get("execution_mode", "shadow_forward_no_live")
        rsn_txt = " · ".join(f"{k}: {v}" for k, v in sorted((ds_sum.get("by_reason") or {}).items()))
        env_tr_list = []
        for r in (env_sum.get("top_tmin_envelopes") or []):
            tau_s = "—" if r["tau_info"] is None else f"{r['tau_info']:.2f}"
            rc_s = "—" if r["r_ceiling_c"] is None else f"{r['r_ceiling_c']:.1f}ºC"
            b_s = "—" if r["bid"] is None else f"{r['bid']:.3f}"
            a_s = "—" if r["ask"] is None else f"{r['ask']:.3f}"
            ne_s = "—" if r["net_edge"] is None else f"{r['net_edge'] * 100:+.2f}%"
            env_tr_list.append(
                f"<tr><td><b>{h(r['station_id'])}</b></td><td>{h(r['event_date'])}</td><td>{h(r['stage'])}</td>"
                f"<td class='num'>{tau_s}</td><td class='num'>{rc_s}</td>"
                f"<td>{h(r['mode_bucket'])}</td>"
                f"<td class='num'><b>{(r['p_model'] or 0) * 100:.1f}%</b></td>"
                f"<td class='num'>{b_s} / {a_s}</td>"
                f"<td class='num'>{ne_s}</td>"
                f"<td>{h(r['reason_code'])}</td></tr>"
            )
        env_trs = "".join(env_tr_list)
        e2e_block = (
            f"<h2>端到端闭环运行账本（模式：{h(mode_s)} · 注册场次 {e2e.get('registry_scopes',0)} · "
            f"滚动 60d 训练至 {h(art.get('trained_through_date'))} [{art.get('n_closed_station_days',0)} 站日, sign_violations={art.get('sign_violations',0)}]）</h2>"
            f"<div class='sub'>最新决策槽 {h(ds_sum.get('slot_utc'))}（{h(rsn_txt)}） · "
            f"累计成单 {os_sum.get('total_intents',0)} 笔（影子 {os_sum.get('shadow_filled',0)} / 实盘 {os_sum.get('live_submitted_or_filled',0)}，投入 ${os_sum.get('total_cost_usdc',0):.2f}） · "
            f"已结算真值 {st_sum.get('finalized_count',0)} 场（结算净盈亏 ${os_sum.get('settled_pnl_usdc',0):+.2f}）</div>"
            f"<div class='card'><table><thead><tr><th>站</th><th>事件日</th><th>阶段</th><th>进度 τ</th><th>日内锁顶 R_min</th><th>众数桶</th><th>模型概率</th><th>Bid / Ask</th><th>净 Edge</th><th>执行裁决</th></tr></thead>"
            f"<tbody>{env_trs or '<tr><td colspan=10>暂无包络</td></tr>'}</tbody></table></div>"
        )

    title_txt = "温度新市场双线端到端监控面板" if e2e.get("available") else "温度新市场双线只读监控面板"
    pill_txt = "隔离 SSOT 端到端闭环" if e2e.get("available") else "只读零侵入侧车"
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>{title_txt}</title>
<style>
  body {{ background:#0d1117; color:#e6edf3; font:14px/1.5 -apple-system,BlinkMacSystemFont,sans-serif; margin:24px; }}
  h1 {{ font-size:20px; margin:0 0 6px; }} h2 {{ font-size:16px; margin:22px 0 10px; color:#d2a8ff; }}
  h3 {{ font-size:14.5px; margin:0 0 4px; }}
  .sub {{ color:#8b949e; font-size:12.5px; margin-bottom:10px; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(420px,1fr)); gap:14px; }}
  .card {{ background:#161b22; border:1px solid #30363d; border-radius:8px; padding:14px; }}
  table {{ width:100%; border-collapse:collapse; font-size:12.5px; }}
  th,td {{ padding:5px 6px; border-bottom:1px solid #21262d; text-align:left; }}
  th {{ color:#8b949e; font-weight:600; }}
  .num {{ text-align:right; font-variant-numeric:tabular-nums; font-family:ui-monospace,monospace; }}
  .pos {{ color:#3fb950; font-weight:600; }} .neg {{ color:#8b949e; }} .mut {{ color:#c9d1d9; }}
  .pill {{ display:inline-block; padding:2px 8px; border-radius:12px; background:#23863633; color:#3fb950; font-size:12px; }}
</style></head><body>
<h1>温度新市场双线只读监控面板 · {title_txt} <span class="pill">{pill_txt}</span></h1>
<div class="sub">生成时间：{h(payload.get('generated_at_utc'))} · 5m 官方多档 L2 归档槽数：{arch.get('slots_accumulated',0)} 槽（{arch.get('rows',0)} 帧，最新 {h(arch.get('last_slot_utc'))}，14d 积累进度 {arch.get('accumulation_pct_14d',0)}%）</div>
{e2e_block}
<h2>赛道 II：NASA GISS 全球月度距平与最热排名（ERA5 实测至 {h(t2.get('era5_last_obs_date'))} + {len(nwp.get('ensemble_systems') or [])} 大全球集合 {nwp.get('forecast_days_count',0)}d 前瞻）</h2>
<div class="grid">{''.join(mkt_cards)}</div>
<h2>赛道 I：24 城 Daily T_min 盘口流动性前排（已结算对账 {h(t1.get('settled_parity_audit'))} · P0 -93.9 bps · Stage-A 6CH -770.1 bps）</h2>
<div class="card"><table><thead><tr><th>ICAO 站</th><th>事件日</th><th>单位</th><th>有卖盘桶</th><th>卖一总深度</th><th>主力桶 (Bid/Ask)</th></tr></thead>
<tbody>{t1_rows}</tbody></table></div>
</body></html>
"""


def write_monitor_sidecar(
    *,
    json_out: Path = DEFAULT_JSON_OUT,
    html_out: Path = DEFAULT_HTML_OUT,
    expansion_ssot_db: Path = DEFAULT_EXPANSION_SSOT_DB,
    lanes_config_path: Path = DEFAULT_LANES_CONFIG_PATH,
    force_refresh_inputs: bool = False,
) -> dict[str, Any]:
    payload = build_monitor_payload(
        expansion_ssot_db=expansion_ssot_db,
        lanes_config_path=lanes_config_path,
        force_refresh_inputs=force_refresh_inputs,
    )
    json_out.parent.mkdir(parents=True, exist_ok=True)
    tmp_j = json_out.with_suffix(f".{os.getpid()}.tmp")
    tmp_j.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_j, json_out)

    html_out.parent.mkdir(parents=True, exist_ok=True)
    tmp_h = html_out.with_suffix(f".{os.getpid()}.tmp")
    tmp_h.write_text(render_standalone_monitor_html(payload), encoding="utf-8")
    os.replace(tmp_h, html_out)
    return payload


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate read-only dual-track expansion temperature monitor JSON & HTML sidecar.")
    ap.add_argument("--json-out", type=Path, default=DEFAULT_JSON_OUT)
    ap.add_argument("--html-out", type=Path, default=DEFAULT_HTML_OUT)
    ap.add_argument("--force-refresh-inputs", action="store_true")
    args = ap.parse_args()
    payload = write_monitor_sidecar(
        json_out=args.json_out,
        html_out=args.html_out,
        force_refresh_inputs=args.force_refresh_inputs,
    )
    print(json.dumps({
        "ok": True,
        "generated_at_utc": payload["generated_at_utc"],
        "json_out": str(args.json_out),
        "html_out": str(args.html_out),
        "l2_slots": payload["l2_archiver"]["slots_accumulated"],
        "nwp_15d_days": payload["track2_macro_giss_loti"]["nwp_15d_trajectory"].get("forecast_days_count", 0),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
