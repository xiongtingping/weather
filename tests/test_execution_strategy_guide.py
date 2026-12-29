"""Exercise the station execution panel independently of the hourly sky table."""

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="requires node")
def test_execution_guide_round_trips():
    script = """
const fs = require("fs"), assert = require("node:assert/strict");
const src = fs.readFileSync("scripts/dashboard_assets/app_06_station_day_sky_mos.js", "utf8");
const sdEsc = String, sdN = String;
const hs = {brake_mode: "p1_entropy_brake", brake_entropy_c: 0.055, min_entry_tau: 0.30, max_entry_hours_to_peak: 0.0, steady_min_kelly_f: 0.28, falling_knife_low_px_k: 0.35, require_bayes_product_dominance_1b: true, min_pair_share_ev_roi_2b: .061, stop_policy: "p1_bid_net", stop_local_hours:[10,11]};
const D = {seb_edge_stop_lane:{settings:hs}};
eval(src.slice(src.indexOf("const SD_REFUSAL_ZH = {"), src.indexOf("function sdSky(day)")));
for(const enabled of [true,false,true,false,true]){
  hs.enable_stop_loss = hs.enable_2b_cover = enabled;
  for(const p of [.719,.72,.721,.72,.719]){
    const html = sdObsShiftPanel({
      axis:[{bucket:"a"}],
      stages:{P1:{stats:{mode:"a"},seb:{p_peak_locked:p,tau:.6}}},
      obs_vs_fc_shift:{settings:{min_seb_pair_edge_b:.043, use_pure_p1_b:true, dedup_mode:"decouple_a_yield_b"},
        reading:{available:true,evidence_hour:15,min_live_bucket:"a",seb_mode_bucket:"a",zone_a:0}}
    });
    for(const word of ["车道策略与买卖条件","4.3%","28.0%","锁胜回收","0.999",
                       "早盘偏移A","双桶兜底车道","众数桶车道 · 1B","纯P1熵刹车","单一 τ≥30.0%","0参贝叶斯乘积占优门",
                       "零魔数连续凯利与结构护栏"])
      assert(html.includes(word),word);
    assert.equal(html.includes("众数桶车道 · 2B"),enabled);
    assert.equal(html.includes("6.1%"),enabled);
    assert.equal(html.includes("FAK 止损"),enabled);
    assert.equal(html.includes("P1 < 实得卖价（0参现值止损）"),enabled);
    assert.equal(html.includes("止损关闭"),!enabled);
    assert(!/NaN|undefined/.test(html));
  }
}

// Regression: wide outer frames entry_local_hours_a=[7..17] & entry_local_hours_b=[9..20]
// must derive OBS_A window from solar_tau (& optional max_h2p_*_a), never collapsing to empty -> fake "10–12h".
const skyRows = [
  {hour: 7, solar_tau: 0.00},
  {hour: 8, solar_tau: 0.03},
  {hour: 9, solar_tau: 0.12},
  {hour: 10, solar_tau: 0.26},
  {hour: 11, solar_tau: 0.44},
  {hour: 12, solar_tau: 0.62},
  {hour: 13, solar_tau: 0.78},
  {hour: 14, solar_tau: 0.90},
  {hour: 15, solar_tau: 0.98},
];
const wideSettings = {
  enabled: true,
  enable_sub_lane_a: true,
  enable_sub_lane_b: true,
  allowed_units_a: ["C"],
  entry_local_hours_a: [7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17],
  entry_local_hours_b: [9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20],
  min_tau_pos_a: 0.35,
  min_tau_neg_a: 0.35,
  max_tau_a: 0.50,
  min_tau_b: 0.45,
  min_seb_pair_edge_b: 0.04,
  use_pure_p1_b: true,
  dedup_mode: "decouple_a_yield_b",
};
// tau crosses 0.35 at 10 + (0.35-0.26)/(0.44-0.26) = 10.50 (10:30),
// and crosses 0.50 at 11 + (0.50-0.44)/(0.62-0.44) = 11.333 (11:20).
const htmlMorningC = sdObsShiftPanel({
  axis: [{bucket: "12°C"}],
  hourly_sky: {rows: skyRows},
  stages: {P1: {stats: {mode: "12°C"}, seb: {p_peak_locked: 0.2, tau: 0.44, hours_to_peak: 3.5}}},
  obs_vs_fc_shift: {
    settings: wideSettings,
    reading: {available: true, evidence_hour: 11, min_live_bucket: "11°C", seb_mode_bucket: "12°C", zone_a: 1},
  },
});
assert(htmlMorningC.includes("10:30–11:20"), "expected dynamic solar_tau window 10:30–11:20");
assert(!htmlMorningC.includes("10–12h"), "must not fall back to fake hardcoded 10–12h");
assert(/sd-os-brow lane-a active[^>]*>[\\s\\S]*?<b>早盘偏移A<\\/b><i class="sd-os-act">生效中<\\/i>/.test(htmlMorningC));

// Optional h2p cap on OBS_A: tPeakEst = 11 + 3.5 = 14.5, max_h2p_pos_a = 3.5 -> tH2pStart = 11:00 > 10:30 -> 11:00–11:20
const htmlMorningH2p = sdObsShiftPanel({
  axis: [{bucket: "12°C"}],
  hourly_sky: {rows: skyRows},
  stages: {P1: {stats: {mode: "12°C"}, seb: {p_peak_locked: 0.2, tau: 0.44, hours_to_peak: 3.5}}},
  obs_vs_fc_shift: {
    settings: {...wideSettings, max_h2p_pos_a: 3.5, max_h2p_neg_a: 3.5},
    reading: {available: true, evidence_hour: 11, min_live_bucket: "11°C", seb_mode_bucket: "12°C", zone_a: 1},
  },
});
assert(htmlMorningH2p.includes("11:00–11:20"), "expected tau x h2p joint window 11:00–11:20");

// US °F station must not mark OBS_A active even during morning tau window
const htmlMorningF = sdObsShiftPanel({
  axis: [{bucket: "54°F"}],
  hourly_sky: {rows: skyRows},
  stages: {P1: {stats: {mode: "54°F"}, seb: {p_peak_locked: 0.2, tau: 0.44, hours_to_peak: 3.5}}},
  obs_vs_fc_shift: {
    settings: wideSettings,
    reading: {available: true, evidence_hour: 11, min_live_bucket: "52°F", seb_mode_bucket: "54°F", zone_a: 1},
  },
});
assert(htmlMorningF.includes("°F 站不启用"), "°F station badge should explicitly state °F 站不启用");
assert(!/sd-os-brow lane-a active/.test(htmlMorningF), "°F station must not light up OBS_A active");

// Verify top nav summary in app_04_calibration_charts.js stays consistent with wide hrsB=[9..20]
const src4 = fs.readFileSync("scripts/dashboard_assets/app_04_calibration_charts.js", "utf8");
let curDayRef = null;
const sdCurrentDayObj = () => curDayRef;
eval(src4.slice(src4.indexOf("function sdCurrentExecLanesSummary"), src4.indexOf("function sdNavStation")));
hs.enabled = true;
curDayRef = {
  event_date: "2026-12-24",
  axis: [{bucket: "12°C"}],
  hourly_sky: {rows: skyRows},
  stages: {P1: {evidence_hour: 11, seb: {tau: 0.44, hours_to_peak: 3.5}}},
  obs_vs_fc_shift: {settings: wideSettings, reading: {evidence_hour: 11}},
};
assert.equal(sdCurrentExecLanesSummary().text, "早盘A·众数桶");
curDayRef = {
  ...curDayRef,
  stages: {P1: {evidence_hour: 12, seb: {tau: 0.62, hours_to_peak: 2.5}}},
  obs_vs_fc_shift: {settings: wideSettings, reading: {evidence_hour: 12}},
};
assert.equal(sdCurrentExecLanesSummary().text, "众数桶·双桶兜底");
curDayRef = {
  ...curDayRef,
  axis: [{bucket: "54°F"}],
  stages: {P1: {evidence_hour: 11, seb: {tau: 0.44, hours_to_peak: 3.5}}},
  obs_vs_fc_shift: {settings: wideSettings, reading: {evidence_hour: 11}},
};
assert.equal(sdCurrentExecLanesSummary().text, "众数桶");

// Regression: execution detail table and snapshot fold must show station local time (with UTC in title)
const htmlLemdExec = sdObsShiftPanel({
  timezone: "Europe/Madrid",
  axis: [{bucket: "13°C"}],
  hourly_sky: {rows: skyRows},
  stages: {P1: {stats: {mode: "13°C"}, seb: {p_peak_locked: 0.001, tau: 0.3891, hours_to_peak: 3.22}}},
  obs_vs_fc_shift: {
    settings: wideSettings,
    reading: {available: true, evidence_hour: 12, min_live_bucket: "8°C", seb_mode_bucket: "13°C", zone_a: -1},
    order_snapshots: [{
      sub_lane: "A_morning_1b",
      local_time: "12:50",
      evidence_hour: 12,
      evaluated_at_utc: "2026-12-24T11:50:21.624Z",
      bucket: "13°C",
      zone: -1,
      zone_label: "中度偏冷",
      seb_target_prob: 0.4003,
      yes_ask: 0.24,
      price: 0.24,
      filled_shares: 5.0,
      sent: true,
      implied_tmax_c: 13.46,
    }],
  },
});
assert(htmlLemdExec.includes(">当地</th>"), "execution table header should label local time");
assert(htmlLemdExec.includes(">12-24 12:50</td>"), "LEMD 11:50Z must display as 12-24 12:50 local");
assert(htmlLemdExec.includes("UTC: 2026-12-24T11:50:21.624Z"), "UTC timestamp must remain in tooltip");
assert(htmlLemdExec.includes("早盘偏移A</b> <span class=\\"mono muted\\">12:50</span>"), "snapshot fold must render HH:MM local_time verbatim");
assert(htmlLemdExec.includes(">早盘偏移A</td>"), "execution detail table must show full lane name 早盘偏移A");

// Regression: v2 Plan B flags (0.062 entropy brake, mode inversion veto, min5 post-rounding net EV)
const prevHsEnt = hs.brake_entropy_c;
hs.brake_entropy_c = 0.062;
hs.mode_inversion_1b_veto_to_2b = true;
hs.min5_post_rounding_net_ev_filter = true;
hs.enable_2b_cover = true;
const htmlV2 = sdObsShiftPanel({
  axis: [{bucket: "12°C"}],
  stages: {P1: {stats: {mode: "12°C"}, seb: {p_peak_locked: 0.2, tau: 0.6}}},
  obs_vs_fc_shift: {
    settings: wideSettings,
    reading: {available: true, evidence_hour: 15, min_live_bucket: "11°C", seb_mode_bucket: "12°C", zone_a: 0},
  },
});
assert(htmlV2.includes("0.062"), "expected active v2 brake_entropy_c 0.062");
assert(htmlV2.includes("众数倒挂否决"), "expected mode_inversion_1b_veto_to_2b badge");
assert(htmlV2.includes("5股取整净EV护栏"), "expected min5_post_rounding_net_ev_filter badge");
hs.enable_zero_magic_2b_v_bracket = true;
hs.mode_inversion_1b_bayes_kelly_bypass = true;
const htmlV2ZeroMagic2B = sdObsShiftPanel({
  axis: [{bucket: "12°C"}],
  stages: {P1: {stats: {mode: "12°C"}, seb: {p_peak_locked: 0.2, tau: 0.6}}},
  obs_vs_fc_shift: {
    settings: {...wideSettings, min_tau_pos_a: 0.25, min_tau_neg_a: 0.35, max_tau_a: 0.55, enable_sub_lane_b: false, enable_p0_variance_precision_ratio_a: true},
    reading: {available: true, evidence_hour: 15, min_live_bucket: "11°C", seb_mode_bucket: "12°C", zone_a: 0},
  },
});
assert(htmlV2ZeroMagic2B.includes("V型均衡"), "expected 0-magic 2B V-bracket pill");
assert(htmlV2ZeroMagic2B.includes("注水等赔"), "expected Scheme P1 Water-Filling equal-payout pill/risk text");
assert(htmlV2ZeroMagic2B.includes("C_tot/min(q)≤0.900"), "expected dynamic per-share cost bound 4.5/5=0.900");
assert(htmlV2ZeroMagic2B.includes("0参贝叶斯并集后验"), "expected 0-magic 2B Bayes union posterior text");
assert.equal(sdRefusalZh("post_round_2b_min_share_cost_high:0.9980>0.9000"), "双桶保底单股成本超限 (0.9980>0.9000)");
assert(htmlV2ZeroMagic2B.includes("π_Bayes≥1−f_K且60m未跌直通"), "expected C2 B2d Bayes-Kelly bypass text");
assert(htmlV2ZeroMagic2B.includes("25.0%,55.0%"), "expected C2 warm tau [25.0%,55.0%) pill");
assert(htmlV2ZeroMagic2B.includes("≥35.0%"), "expected C2 cold tau >=35.0% pill");
assert(htmlV2ZeroMagic2B.includes("0参方差精度比门"), "expected I-1a P0 variance precision ratio gate");
assert(htmlV2ZeroMagic2B.includes("双桶兜底已关停"), "expected closed OBS_B chip");
assert(!htmlV2ZeroMagic2B.includes("三态 Edge 门槛"), "must not render retired 3-state Edge card in zero-magic mode");
assert(!htmlV2ZeroMagic2B.includes("双桶兜底车道"), "must hide active OBS_B card and row when enable_sub_lane_b=false");
assert(!/NaN|undefined/.test(htmlV2ZeroMagic2B));

// Regression: max_entry_hours_to_peak=0.0 (disabled) must NEVER clamp 1B/2B start time to tPeakEst!
// With skyRows (10:00 tau=0.26, 11:00 tau=0.44, 12:00 tau=0.62) and tPeakEst=14:30:
//   - OBS_A [0.25, 0.55): crosses 0.25 at 09:56, 0.55 at 11:37 -> 09:56–11:37
//   - SEB_1B (tau>=0.30, h2p=0 disabled): crosses 0.30 at 10:13 -> 10:13–20:59 (zero gap!)
//   - SEB_2B (tau>=0.45, h2p=0 disabled): crosses 0.45 at 11:03 -> 11:03–20:59 (zero gap!)
hs.entry_local_hours = [7,8,9,10,11,12,13,14,15,16,17,18,19,20];
hs.min_entry_tau = 0.30;
hs.min_tau_2b = 0.45;
hs.max_entry_hours_to_peak = 0.0;
const htmlNoGap = sdObsShiftPanel({
  axis: [{bucket: "12°C"}],
  hourly_sky: {rows: skyRows},
  stages: {P1: {stats: {mode: "12°C"}, seb: {p_peak_locked: 0.1, tau: 0.44, hours_to_peak: 3.5}}},
  obs_vs_fc_shift: {
    settings: {...wideSettings, min_tau_pos_a: 0.25, min_tau_neg_a: 0.35, max_tau_a: 0.55, enable_sub_lane_b: false},
    reading: {available: true, evidence_hour: 11, min_live_bucket: "11°C", seb_mode_bucket: "12°C", zone_a: 1},
  },
});
assert(htmlNoGap.includes("10:13–20:59"), "1B with max_entry_hours_to_peak=0 must start at tau=0.30 (10:13), not peak 14:30");
assert(htmlNoGap.includes("11:03–20:59"), "2B with max_entry_hours_to_peak=0 must start at tau=0.45 (11:03), not peak 14:30");
assert(!htmlNoGap.includes("14:30–20:59"), "must not falsely clamp 1B/2B start time to predicted peak when max_entry_hours_to_peak=0");
assert(!htmlNoGap.includes("距峰≤0h"), "must not print fake h2p<=0h tooltip");

// Regression: Scheme 2 cold_upper_cushion_sigma_k_a=0.45 dynamic pill, risk rule & Chinese refusal mapping
const htmlColdCush = sdObsShiftPanel({
  axis: [{bucket: "12°C"}],
  hourly_sky: {rows: skyRows},
  stages: {P1: {stats: {mode: "12°C"}, seb: {p_peak_locked: 0.1, tau: 0.44, hours_to_peak: 3.5}}},
  obs_vs_fc_shift: {
    settings: {...wideSettings, allowed_units_a: ["C", "F"], min_tau_pos_a: 0.25, min_tau_neg_a: 0.25, max_tau_a: 0.55, enable_sub_lane_b: false, enable_p0_variance_precision_ratio_a: true, cold_upper_cushion_sigma_k_a: 0.45},
    reading: {available: true, evidence_hour: 11, min_live_bucket: "11°C", seb_mode_bucket: "12°C", zone_a: -1},
  },
});
assert(htmlColdCush.includes("冷上界垫"), "expected Scheme 2 cold upper cushion pill title");
assert(htmlColdCush.includes("≥0.45·σ_fut"), "expected dynamic 0.45·σ_fut pill value");
assert(htmlColdCush.includes("冷偏移上界安全垫"), "expected Scheme 2 risk formula label");
assert(htmlColdCush.includes("hi−μ_fut ≥ 0.45·σ_fut"), "expected Scheme 2 untruncated risk formula");
assert(htmlColdCush.includes("min(1,σ²_P0/σ²_fut)"), "expected exact I-1a precision ratio pill formula");
assert(htmlColdCush.includes("g = min(1, σ²_P0 / σ²_fut)"), "expected exact I-1a risk formula");
assert(!htmlColdCush.includes("Med_s") && !htmlColdCush.includes("站点中位方差"), "must not render misleading Med_s text");
assert(!/NaN|undefined/.test(htmlColdCush));
assert.equal(sdRefusalZh("cold_upper_cushion_thin:+0.24sig<0.45sig"), "冷偏移距上界安全垫不足 (+0.24sig<0.45sig)");

// Regression: C6 full zero-magic mode (I-1b bucket-cap + Sheppard, forbid_open_tail_bucket_a, native >=5 shares)
const htmlC6 = sdObsShiftPanel({
  axis: [{bucket: "12°C"}],
  hourly_sky: {rows: skyRows},
  stages: {P1: {stats: {mode: "12°C"}, seb: {p_peak_locked: 0.1, tau: 0.44, hours_to_peak: 3.5}}},
  obs_vs_fc_shift: {
    settings: {
      ...wideSettings,
      allowed_units_a: ["C", "F"],
      min_tau_pos_a: 0.25,
      min_tau_neg_a: 0.25,
      max_tau_a: 0.55,
      enable_sub_lane_b: false,
      enable_p0_variance_precision_ratio_a: true,
      p0_variance_cap_at_bucket_width_a: true,
      cold_upper_cushion_sigma_k_a: 0.45,
      forbid_open_tail_bucket_a: true,
      taker_require_min_order_shares_a: true,
      stake_usdc_a: 1.5,
    },
    reading: {available: true, evidence_hour: 11, min_live_bucket: "11°C", seb_mode_bucket: "12°C", zone_a: -1},
  },
});
assert(htmlC6.includes("0参 min(1,min(σ²_P0+w²/12,w²)/σ²_fut) (I-1b)"), "expected exact I-1b pill formula");
assert(htmlC6.includes("g = min(1, min(σ²_P0 + w²/12, w²) / σ²_fut)"), "expected exact I-1b risk formula");
assert(htmlC6.includes("双边有界桶(禁开口)"), "expected finite bounded bucket pill");
assert(htmlC6.includes("仅双边有界中间桶"), "expected finite bounded bucket signal description");
assert(htmlC6.includes("≥5股可0.999回收"), "expected native >=5 share 0.999 recycle pill");
assert(!htmlC6.includes("免5股"), "must not render 免5股 when taker_require_min_order_shares_a=true");
assert(!/NaN|undefined/.test(htmlC6));
assert.equal(sdRefusalZh("target_is_open_tail_bucket:>=24°C"), "目标桶为两端无界开口桶 (>=24°C)");

hs.brake_entropy_c = prevHsEnt;
delete hs.entry_local_hours;
delete hs.min_tau_2b;
delete hs.mode_inversion_1b_veto_to_2b;
delete hs.mode_inversion_1b_bayes_kelly_bypass;
delete hs.min5_post_rounding_net_ev_filter;
delete hs.enable_zero_magic_2b_v_bracket;
"""
    subprocess.run(["node", "-e", script], cwd=Path(__file__).resolve().parents[1],
                   check=True, timeout=10)
