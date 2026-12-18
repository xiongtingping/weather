"""Unit tests for unconditional optional cloud_pct decoding in mos_prefix_acceptance.py.

Verifies the P0 engineering fix at mos_prefix_acceptance.py:362:
  1. At H=7 and H=17 (hours outside p0_mos_bayes_v10's sky_by_hour 8..16 window where
     CLOUD_FORECAST_FEATURES is absent), accept_prefix() still decodes cloud_cover_previous_day1
     into fc[h]['cloud_pct'] so seb_bayes_p1 phi[2] (cloud_surplus_sw) and phi[3]
     (obsc_mid_haze) do not silently collapse to 0.0 / hardcoded 0.5.
  2. Backward compatibility: at H=7 / H=17 when a legacy synthetic D1 forecast fixture omits
     cloud_cover_previous_day1, accept_prefix() still succeeds with cloud_pct=None.
  3. Fail-closed preservation: at H=10 (where CLOUD_FORECAST_FEATURES IS active), omitting
     cloud_cover_previous_day1 still fails closed with MOS_FORECAST_FIELD_UNITS_OR_AXIS_INVALID.
"""
from __future__ import annotations

import hashlib
import json

import pytest

from bayes_basket_target import mos_base_model_reference as B
from bayes_basket_target import mos_model_snapshots as MS
from bayes_basket_target import mos_native_shape as N
from bayes_basket_target import mos_prefix_acceptance as P
from bayes_basket_target import physical_source_receipts as PR
from bayes_basket_target.awc_observation_contract import AWC_ORIGIN_URL, RAW_OBJECT_KIND
from bayes_basket_target.contracts import ProbabilityEnvelope, content_sha256
from bayes_basket_target.physical_increment_evidence import freeze_p0_reference, sealed

DAY = "2026-10-10"
# seb_bayes_p1.py:3608-3612 -> phi[2]=cloud_surplus_sw*act, phi[3]=obsc_mid_haze*act
PHI_IDX_CLOUD_SURPLUS = 2
PHI_IDX_OBSC_HAZE = 3


def _make_base_doc() -> dict:
    """Mirror production p0_mos_bayes_v10: sky_by_hour covers 8..16, omitting 0..7 and 17..23."""
    base_feats = ["rh", "dew", "wind", "tdev", "rain"]
    sky_feats = ["cloud_surplus_sw", "obsc_clear"]
    return {
        "schema": "tmax_composite_shift_v1",
        "version": "test-cloud-pct-v1",
        "fitted_at_utc": "2026-10-08T00:00:00Z",
        "window": ["2024-01-01", "2026-10-07"],
        "temperature_reference_mode": N.TEMPERATURE_REFERENCE_MODE_NATIVE,
        "rmax_observation_scope": B.RMAX_SCOPE_ALL_SETTLING,
        "shape_aggregation_mode": N.SHAPE_AGGREGATION_SKILL_AGE,
        "yday_err_scale": 0.5,
        "allow_sat_lag_hours": 0,
        "features": base_feats,
        "phys": {"peak_hour": 15, "fleet_c": 0.4, "c": {"ZUUU": 0.5}},
        "by_hour": {
            str(h): {
                "features": base_feats,
                "fleet_coef": [0.01, 0.02, 0.03, 0.4, -0.2],
                "stations": {
                    "ZUUU": {
                        "coef": [0.01, 0.02, 0.03, 0.4, -0.2],
                        "icpt_c": 0.0,
                        "resid_sd_c": 1.0,
                    }
                },
                "t_df": 5.0,
                "target_mode": "delta_tmax",
            }
            for h in range(24)
        },
        "sky_by_hour": {
            str(h): {
                "features": sky_feats,
                "fleet_coef": [-0.5, -0.3],
                "stations": {"ZUUU": {"coef": [-0.5, -0.3]}},
            }
            for h in range(8, 17)
        },
    }


def _root_p0_ref() -> dict:
    env = ProbabilityEnvelope.from_mapping({
        "stage": "P0",
        "checkpoint_id": "p0-cloudpct-test",
        "station_id": "ZUUU",
        "event_date": DAY,
        "settlement_timezone": "UTC",
        "decision_at_utc": "2026-10-09T22:00:00Z",
        "fresh_until_utc": DAY + "T23:59:00Z",
        "posterior_version": "p0_ngr_v14",
        "posterior_sha256": "1" * 64,
        "bridge_sha256": "2" * 64,
        "bucket_ordinals": {"18": 0, "19": 1, "20": 2, "21": 3, "22": 4},
        "probabilities": {"18": 0.05, "19": 0.20, "20": 0.50, "21": 0.20, "22": 0.05},
        "lineage": {
            "station_id": "ZUUU",
            "event_date": DAY,
            "settlement_timezone": "UTC",
            "bucket_intervals_c_json": json.dumps({
                "18": [None, 18.5],
                "19": [18.5, 19.5],
                "20": [19.5, 20.5],
                "21": [20.5, 21.5],
                "22": [21.5, None],
            }),
        },
    })
    return freeze_p0_reference({
        **env.to_dict(),
        "state": "COMMITTED",
        "bucket_ordinals_json": json.dumps(env.bucket_ordinals),
        "probabilities_json": json.dumps(env.probabilities),
        "lineage_json": json.dumps(env.lineage),
        "content_sha256": env.content_sha256,
        "created_at": "2026-10-09T22:05:00Z",
    })


def _run_accept(
    tmp_path,
    monkeypatch,
    *,
    hour: int,
    include_cloud_cover: bool,
    cloud_cover_pct: float = 10.0,
) -> dict:
    cut = f"{DAY}T{hour:02d}:15:00Z"
    comp = f"{DAY}T{hour:02d}:16:00Z"
    awc_at = f"{DAY}T{hour:02d}:15:05Z"

    monkeypatch.setattr(MS, "now_utc", lambda: "2026-10-09T20:00:00Z")
    monkeypatch.setattr(PR, "now_utc", lambda: "2026-10-09T21:00:00Z")

    tmp_path.mkdir(parents=True, exist_ok=True)
    ws = PR.PhysicalSourceStore(tmp_path / "phys", min_free_bytes=0)
    ms = MS.ModelSnapshotStore(tmp_path / "models", min_free_bytes=0)

    base_p = tmp_path / "base.json"
    night_p = tmp_path / "night.json"
    base_p.write_text(json.dumps(_make_base_doc()))
    night_p.write_text(json.dumps({"schema": "tmax_composite_night_icpt_v1", "entries": {}}))
    cap = ms.capture(base_p, night_p)
    model_key = cap["snapshot"]["pair_sha256"]
    base_ref = B.freeze_base_model_reference(ms, model_key, as_of_utc=cut, computed_at_utc=comp)

    times = [f"{DAY}T{h:02d}:00" for h in range(24)]
    hourly_units = {
        "temperature_2m_previous_day1": "°C",
        "dew_point_2m_previous_day1": "°C",
        "relative_humidity_2m_previous_day1": "%",
        "wind_speed_10m_previous_day1": "m/s",
        "shortwave_radiation_previous_day1": "W/m²",
    }
    hourly = {
        "time": times,
        "temperature_2m_previous_day1": [15.0 + 0.4 * h for h in range(24)],
        "dew_point_2m_previous_day1": [10.0] * 24,
        "relative_humidity_2m_previous_day1": [65.0] * 24,
        "wind_speed_10m_previous_day1": [3.0] * 24,
        "shortwave_radiation_previous_day1": [300.0 if 6 <= h <= 17 else 0.0 for h in range(24)],
    }
    if include_cloud_cover:
        hourly_units["cloud_cover_previous_day1"] = "%"
        hourly["cloud_cover_previous_day1"] = [cloud_cover_pct] * 24

    fc_p = tmp_path / "fc.json"
    fc_p.write_text(json.dumps({
        "utc_offset_seconds": 0,
        "timezone": "UTC",
        "hourly_units": hourly_units,
        "hourly": hourly,
    }))
    fc_rec = ws.commit(
        fc_p,
        source_id="OPEN_METEO_PREVIOUS_RUNS_BEST_MATCH_D1",
        source_role="mos_hourly_forecast_reference",
        lineage_class="aggregator_republisher",
        decoder_version="mos_swr_d1_hourly_interval_mean_v1",
        remote_object_id="https://previous-runs-api.open-meteo.com/v1/forecast?test=cloud_pct",
        request_started_at_utc="2026-10-09T20:00:00Z",
        response_completed_at_utc="2026-10-09T20:30:00Z",
        decoded_at_utc="2026-10-09T20:30:01Z",
        stations={"ZUUU": {"latitude": 30.58, "longitude": 103.95}},
        quantity={
            "time_kind": "hourly_series",
            "sample_time_kind": "interval_mean",
            "step_seconds": 3600,
            "valid_start_utc": DAY + "T00:00:00Z",
            "valid_end_utc": DAY + "T23:00:00Z",
            "forecast_vintage": "previous_day1",
            "target_local_date": DAY,
            "settlement_timezone": "UTC",
        },
        decoded_values={"ZUUU": {"swr_count": 24}},
    )
    fc_key = fc_rec["fact"]["fact_key_sha256"]

    # Overcast low cloud + low visibility/mist METARs so cloud_surplus_sw & obsc_mid_haze are sensitive to cloud_pct
    awc_rows = []
    for h in range(0, hour + 1):
        raw = f"METAR ZUUU 10{h:02d}00Z 09003MPS 2000 BR OVC008 16/15 Q1013"
        stamp = f"{DAY}T{h:02d}:00:00Z"
        seen = f"{DAY}T{h:02d}:02:00Z"
        awc_rows.append({
            "station_id": "ZUUU",
            "event_date": DAY,
            "settlement_timezone": "UTC",
            "source_lane": "AWC",
            "report_type": "METAR",
            "observation_id": f"obs-{h}",
            "observed_at_utc": stamp,
            "first_seen_at_utc": seen,
            "fetch_started_at_utc": stamp,
            "fetch_completed_at_utc": seen,
            "parsed_at_utc": seen,
            "canonical_committed_at_utc": seen,
            "origin_committed_at_utc": seen,
            "raw_text": raw,
            "raw_object_sha256": hashlib.sha256(raw.encode()).hexdigest(),
            "raw_object_kind": RAW_OBJECT_KIND,
            "origin_source_id": "global_noaa_awc_relay",
            "origin_authority": "NOAA/NWS Aviation Weather Center worldwide relay",
            "origin_url": AWC_ORIGIN_URL,
            "origin_transport": "official_awc_raw_metar_batch_direct",
            "source_poll_payload_sha256": "1" * 64,
            "awc_source_receipt_sha256": "2" * 64,
            "origin_record_sha256": "3" * 64,
            "origin_registry_sha256": "4" * 64,
            "origin_lineage_ok": True,
            "correction_kind": "NONE",
            "correction_suspected": 0,
        })
    awc_ev = {
        "schema": "bayes_basket_target_pr12_awc_ingress_evidence_v4",
        "as_of_utc": awc_at,
        "source_read_only": True,
        "source_query_only": True,
        "station_timezones": {"ZUUU": "UTC"},
        "rows": awc_rows,
        "station_day_halts": [],
        "station_day_reviews": [],
        "extraction_gaps": [],
    }
    awc_ev = {**awc_ev, "receipt_sha256": content_sha256(awc_ev)}

    peak_h = 18 if hour >= 16 else 15
    raw_shape = [-5.0 + 0.3 * h if h <= peak_h else -0.5 * (h - peak_h) for h in range(24)]
    max_sh = max(raw_shape)
    shape_ev = sealed({
        "schema": N.SCHEMA_V2,
        "station_id": "ZUUU",
        "event_date": DAY,
        "settlement_timezone": "UTC",
        "as_of_utc": cut,
        "computed_at_utc": comp,
        "temperature_reference_mode": N.TEMPERATURE_REFERENCE_MODE_NATIVE,
        "shape_aggregation_mode": N.SHAPE_AGGREGATION_SKILL_AGE,
        "systems_used": ["GFS_HOURLY", "IFS_HRES"],
        "weights_by_system": {"GFS_HOURLY": 0.5, "IFS_HRES": 0.5},
        "run_inits_by_system": {"GFS_HOURLY": "2026-10-09T18:00:00Z", "IFS_HRES": "2026-10-09T12:00:00Z"},
        "knowable_at_by_system": {"GFS_HOURLY": "2026-10-09T21:00:00Z", "IFS_HRES": "2026-10-09T18:00:00Z"},
        "row_content_sha256s": ["a" * 64, "b" * 64],
        "shape_c_24": [round(v - max_sh, 6) for v in raw_shape],
        "shape_spread_c_24": [0.25] * 24,
        "collection_class": "observational_candidate_not_oos",
        "serving_eligible": False,
        "formal_oos_eligible": False,
    })

    return P.accept_prefix(
        weather_store=ws,
        model_store=ms,
        reference=_root_p0_ref(),
        model_key=model_key,
        base_model_reference=base_ref,
        forecast_key=fc_key,
        swr_keys=[],
        awc_evidence=awc_ev,
        hour=hour,
        as_of_utc=cut,
        computed_at_utc=comp,
        native_shape_evidence=shape_ev,
        yday_err_c=0.0,
    )


@pytest.mark.parametrize("hour", [0, 7, 17])
def test_non_sky_hours_decode_cloud_pct_without_cloud_forecast_features(tmp_path, monkeypatch, hour):
    """Outside sky_by_hour (8..16), cloud_pct is decoded via optional_fields for all 24h;
    at daytime H=7 (act > 0), seb_bayes_p1 phi[2] (cloud_surplus_sw) & phi[3] (obsc_mid_haze) stay active."""
    from bayes_basket_target import seb_bayes_p1 as SEB

    captured_fc: list[list[dict]] = []
    orig_build = SEB.build_live_seb_state

    def _spy_build(*args, **kwargs):
        captured_fc.append(list(kwargs["forecast_by_hour"]))
        return orig_build(*args, **kwargs)

    monkeypatch.setattr(SEB, "build_live_seb_state", _spy_build)

    px_low = _run_accept(tmp_path / f"h{hour}_low", monkeypatch, hour=hour, include_cloud_cover=True, cloud_cover_pct=10.0)
    px_high = _run_accept(tmp_path / f"h{hour}_high", monkeypatch, hour=hour, include_cloud_cover=True, cloud_cover_pct=90.0)
    assert px_low["state"] == "READY_CANDIDATE", px_low.get("reasons")
    assert px_high["state"] == "READY_CANDIDATE", px_high.get("reasons")
    assert not (
        (set(px_low["effective_model"]["features"]) | set(px_low["effective_model"].get("sky_features") or ()))
        & P.CLOUD_FORECAST_FEATURES
    )

    assert len(captured_fc) == 2
    assert len(captured_fc[0]) == 24 and all(r.get("cloud_pct") == pytest.approx(10.0) for r in captured_fc[0])
    assert len(captured_fc[1]) == 24 and all(r.get("cloud_pct") == pytest.approx(90.0) for r in captured_fc[1])

    if hour == 7:
        phi_low = px_low["seb_physical_state"]["phi_24"]
        phi_high = px_high["seb_physical_state"]["phi_24"]
        # OVC obs (~1.0) vs forecast 10% -> strong positive cloud_surplus_sw; vs 90% -> much smaller
        assert phi_low[PHI_IDX_CLOUD_SURPLUS] > 0.05, f"H={hour} phi[2] collapsed to {phi_low[PHI_IDX_CLOUD_SURPLUS]}"
        assert phi_low[PHI_IDX_CLOUD_SURPLUS] > phi_high[PHI_IDX_CLOUD_SURPLUS] + 0.05
        # obsc_mid_haze scales with (1 - 0.6 * cf_f): 10% forecast cloud gives strictly higher obscuration than 90%
        assert phi_low[PHI_IDX_OBSC_HAZE] > phi_high[PHI_IDX_OBSC_HAZE] + 0.01


def test_h7_legacy_fixture_without_cloud_cover_remains_backward_compatible(tmp_path, monkeypatch):
    """Synthetic fixtures omitting cloud_cover_previous_day1 must not break at non-cloud hours."""
    px = _run_accept(tmp_path / "h7_legacy", monkeypatch, hour=7, include_cloud_cover=False)
    assert px["state"] == "READY_CANDIDATE", px.get("reasons")
    assert px["seb_physical_state"]["phi_24"][PHI_IDX_CLOUD_SURPLUS] == 0.0


def test_h10_with_cloud_forecast_features_stays_strict_fail_closed(tmp_path, monkeypatch):
    """Inside sky_by_hour (8..16), cloud_pct stays in required_fields and fails closed when missing."""
    px = _run_accept(tmp_path / "h10_missing", monkeypatch, hour=10, include_cloud_cover=False)
    assert px["state"] == "WAITING_EVIDENCE"
    assert "MOS_FORECAST_FIELD_UNITS_OR_AXIS_INVALID" in px["reasons"]
