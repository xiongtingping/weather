"""Unit, Fail-Closed Staleness, & Poison-Future Canary tests for NASA GISS `LOTI` Engine."""
from __future__ import annotations

from datetime import date, timedelta
import math
import pytest
import numpy as np

from bayes_basket_target.macro_giss_loti import (
    competition_rank_descending,
    parse_giss_anomaly_bracket_hundredths,
    parse_giss_loti_table,
    predict_giss_month_strict_asof,
)


def test_giss_bracket_parsing_and_tie_competition_rank() -> None:
    assert parse_giss_anomaly_bracket_hundredths("<1.60ºC") == (-9999, 159)
    assert parse_giss_anomaly_bracket_hundredths("Will global temperature increase by less than 1.40ºC in January 2027?") == (-9999, 139)
    assert parse_giss_anomaly_bracket_hundredths("1.60–1.64ºC") == (160, 164)
    assert parse_giss_anomaly_bracket_hundredths("1.45-1.49ºC") == (145, 149)
    assert parse_giss_anomaly_bracket_hundredths(">1.79ºC") == (180, 9999)

    prior = [140, 135, 135, 126]
    assert competition_rank_descending(141, prior) == 1
    assert competition_rank_descending(140, prior) == 1
    assert competition_rank_descending(135, prior) == 2
    assert competition_rank_descending(134, prior) == 4


def test_poison_future_canary_and_stale_era5_fail_closed() -> None:
    giss_txt = (
        "Year   Jan  Feb  Mar  Apr  May  Jun  Jul  Aug  Sep  Oct  Nov  Dec    J-D\n"
        "2024   125  143  139  132  115  123  120  130  121  134  130  126    128\n"
    )
    parsed = parse_giss_loti_table(giss_txt)
    assert parsed["monthly"][(2024, 12)] == 126
    assert parsed["annual_jd"][2024] == 128

    rng = np.random.default_rng(42)
    a2t: dict[date, float] = {}
    cur = date(1970, 1, 1)
    end = date(2026, 12, 31)
    val2 = 40.0
    while cur <= end:
        val2 = 0.96 * val2 + 0.04 * 120.0 + float(rng.normal(0.0, 4.0))
        a2t[cur] = val2
        cur += timedelta(days=1)

    giss_m: dict[tuple[int, int], int] = {}
    for y in range(1970, 2027):
        for m in range(1, 13):
            vals_m = [a2t[d] for d in a2t if d.year == y and d.month == m]
            giss_m[(y, m)] = int(round(float(np.mean(vals_m)) + float(rng.normal(0.0, 1.8))))

    eval_asof = date(2026, 6, 20)
    clean_post = predict_giss_month_strict_asof(
        2026, 6, as_of_date=eval_asof, giss_monthly=giss_m, anom_2t=a2t
    )

    a2t_poison = {d: (v + 5000.0 if d > eval_asof - timedelta(days=3) else v) for d, v in a2t.items()}
    giss_poison = {ym: (v + 5000 if ym >= (2026, 6) else v) for ym, v in giss_m.items()}
    poison_post = predict_giss_month_strict_asof(
        2026, 6, as_of_date=eval_asof, giss_monthly=giss_poison, anom_2t=a2t_poison
    )
    assert float(np.max(np.abs(clean_post.grid_probs - poison_post.grid_probs))) == 0.0
    assert math.isclose(float(np.sum(clean_post.grid_probs)), 1.0, rel_tol=0.0, abs_tol=1e-12)

    # Stale ERA5 cutoff (>10 days old) MUST fail closed instead of silently degrading to 0 observed days!
    a2t_stale = {d: v for d, v in a2t.items() if d <= date(2026, 5, 1)}
    with pytest.raises(RuntimeError, match="FAIL_CLOSED_STALE_ERA5"):
        predict_giss_month_strict_asof(2026, 6, as_of_date=eval_asof, giss_monthly=giss_m, anom_2t=a2t_stale)

    # Verify 15-day NWP ensemble forward trajectory shifts mean toward warm NWP surge and tightens sigma
    nwp_warm = {date(2026, 6, d): 185.0 for d in range(18, 31)}
    nwp_post = predict_giss_month_strict_asof(
        2026, 6, as_of_date=eval_asof, giss_monthly=giss_m, anom_2t=a2t,
        forecast_2t_anom_hundredths=nwp_warm,
    )
    assert nwp_post.nwp_forecast_days_in_month == 13
    assert nwp_post.mu_hundredths > clean_post.mu_hundredths
    assert nwp_post.sigma_hundredths < clean_post.sigma_hundredths
