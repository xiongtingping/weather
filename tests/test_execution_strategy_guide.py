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
const hs = {min_p_exec_mode: .32, min_pair_share_ev_roi_2b: .061, stop_local_hours:[10,11]};
const D = {seb_edge_stop_lane:{settings:hs}};
eval(src.slice(src.indexOf("function sdObsShiftPanel"), src.indexOf("function sdSky(day)")));
for(const enabled of [true,false,true,false,true]){
  hs.enable_stop_loss = hs.enable_2b_cover = enabled;
  for(const p of [.719,.72,.721,.72,.719]){
    const html = sdObsShiftPanel({
      axis:[{bucket:"a"}],
      stages:{P1:{stats:{mode:"a"},seb:{p_peak_locked:p,tau:.6}}},
      obs_vs_fc_shift:{settings:{min_seb_pair_edge_b:.043},
        reading:{available:true,evidence_hour:15,min_live_bucket:"a",seb_mode_bucket:"a",zone_a:0}}
    });
    for(const word of ["车道策略与买卖条件","4.3%","32.0%","锁胜回收","0.999",
                       "距预计峰值","全凯利底线","卖盘厚墙",
                       p >= .72 ? "预览：LOCK_CAP" : "预览：STEADY"])
      assert(html.includes(word),word);
    assert.equal(html.includes("混合线备用双桶"),enabled);
    assert.equal(html.includes("6.1%"),enabled);
    assert.equal(html.includes("FAK 止损"),enabled);
    assert.equal(html.includes("止损关闭"),!enabled);
    assert(!/NaN|undefined/.test(html));
  }
}
"""
    subprocess.run(["node", "-e", script], cwd=Path(__file__).resolve().parents[1],
                   check=True, timeout=10)
