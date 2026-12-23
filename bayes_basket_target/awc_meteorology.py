"""Bounded current-body METAR physics for independent AWC references.

This decoder neither chooses the canonical observation winner nor infers an
observation date. Cloud and precipitation fields are reported-code proxies.
It grants no serving or OOS authority and never borrows a missing field from
another report, including the high-precision temperature in RMK.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import math
import re
from typing import Any, Mapping, Sequence

from .contracts import ContractError
from .physical_increment_evidence import sealed

SCHEMA = "awc_body_meteorology_decode_v1"
FULL_METAR_16CAT_SCHEMA = "awc_full_metar_16cat_decode_v1"
MAX_RAW_BYTES = 16 * 1024
MAX_TOKENS = 512
_COVER = {"FEW": 1.5 / 8, "SCT": 3.5 / 8, "BKN": 6 / 8,
          "OVC": 1.0, "VV": 1.0}
_WEATHER = re.compile(
    r"^[+-]?(?:VC)?(?:MI|PR|BC|DR|BL|SH|TS|FZ)?"
    r"(?:DZ|RA|SN|SG|IC|PL|GR|GS|UP|BR|FG|FU|VA|DU|SA|HZ|PY|PO|SQ|FC|SS|DS){1,3}$"
)
_PAIR = re.compile(r"^(?!/{3,4}$)(M?\d{2}|/{1,2})/(M?\d{2}|/{1,2})$")
_WIND = re.compile(r"^(VRB|\d{3}|///)(\d{2,3}|//)(?:G(\d{2,3}|//))?(KT|MPS)$")
_LAYER = re.compile(r"^(FEW|SCT|BKN|OVC|VV)(\d{3}|///)(?:CB|TCU|///)?$")
_AUTO_CLOUD_UNKNOWN = re.compile(r"^/{6}(?:CB|TCU|///)?$")
_STOP = frozenset({"RMK", "TREND", "BECMG", "TEMPO", "NOSIG", "PROB30", "PROB40"})
_CLEAR = frozenset({"CAVOK", "NSC", "NCD", "SKC", "CLR"})
_VIS_METRIC = re.compile(r"^(\d{4})(?:NDV)?$")
_VIS_SM = re.compile(r"^([MP])?(?:(\d+)/(\d+)|(\d+))SM$")


def _parse_visibility_m(body: list[str]) -> float | None:
    for i, token in enumerate(body):
        if token == "CAVOK":
            return 10000.0
        if m := _VIS_METRIC.fullmatch(token):
            return float(int(m[1]))
        if m := _VIS_SM.fullmatch(token):
            if m[2] is not None and m[3] is not None:
                den = int(m[3])
                if den <= 0:
                    continue
                miles = int(m[2]) / den
                if i > 0 and re.fullmatch(r"\d{1,2}", body[i - 1]):
                    miles += float(int(body[i - 1]))
            else:
                miles = float(int(m[4]))
            return round(miles * 1609.344, 1)
    return None


def _optical_obscuration_proxy(weather: list[str], vis_m: float | None, *, complete: bool, unknown_weather: bool) -> float | None:
    toks = [t.strip().upper() for t in weather if t and t.strip()]
    has_fg = any("FG" in t and not t.startswith("VC") and not t.startswith("MI") and not t.startswith("BC") for t in toks)
    has_patchy_fg = any("FG" in t for t in toks)
    has_br_hz = any(any(code in t for code in ("BR", "HZ", "FU", "DU", "SA", "VA")) and not t.startswith("VC") for t in toks)
    if has_fg:
        return 1.0
    if has_br_hz:
        if vis_m is not None:
            if vis_m < 3000.0:
                return 0.80
            if vis_m < 5000.0:
                return 0.60
            if vis_m < 8000.0:
                return 0.40
            return 0.25
        return 0.45
    if has_patchy_fg:
        return 0.50
    if vis_m is not None and vis_m < 5000.0:
        return 0.40
    if unknown_weather or not complete:
        return None
    return 0.0


def _eff_cloud_weight(base_ft: int) -> float:
    if base_ft <= 6500:
        return 1.0
    if base_ft <= 15000:
        return 0.75
    return 0.35


def _temperature(value: str) -> float | None:
    if value.startswith("/"):
        return None
    return -float(value[1:]) if value.startswith("M") else float(value)


def decode_metar_physics(raw_text: str) -> dict:
    """Decode one bounded raw report, retaining missingness and raw identity.

    The DDHHMMZ stamp is left uninterpreted: the receipt adapter must bind its
    full UTC date and station before admitting it to a historical prefix.
    """
    if not isinstance(raw_text, str) or not 0 < len(raw_text) <= MAX_RAW_BYTES:
        raise ContractError("mos_metar_raw_size_invalid")
    try:
        raw = raw_text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ContractError("mos_metar_raw_encoding_invalid") from exc
    if not 0 < len(raw) <= MAX_RAW_BYTES:
        raise ContractError("mos_metar_raw_size_invalid")
    normalized = raw_text.strip().removesuffix("=")
    if "=" in normalized:
        raise ContractError("mos_metar_multiple_reports")
    tokens = normalized.split()
    if len(tokens) > MAX_TOKENS:
        raise ContractError("mos_metar_token_cap")
    offset = 1 if tokens and tokens[0] in {"METAR", "SPECI"} else 0
    if len(tokens) > offset and tokens[offset] in {"COR", "AMD"}:
        offset += 1
    if (len(tokens) < offset + 2
            or not re.fullmatch(r"[A-Z0-9]{4}", tokens[offset])
            or not re.fullmatch(r"\d{6}Z", tokens[offset + 1])):
        raise ContractError("mos_metar_header_invalid")
    station, stamp = tokens[offset:offset + 2]
    dd, hh, mm = int(stamp[:2]), int(stamp[2:4]), int(stamp[4:6])
    if not 1 <= dd <= 31 or hh > 23 or mm > 59:
        raise ContractError("mos_metar_stamp_invalid")
    start = offset + 2
    end = next((i for i in range(start, len(tokens))
                if tokens[i] in _STOP
                or re.fullmatch(r"(?:FM|TL|AT)\d{4,6}", tokens[i])), len(tokens))
    body = tokens[start:end]
    if any(re.fullmatch(r"[A-Z0-9]{4}", left) and re.fullmatch(r"\d{6}Z", right)
           for left, right in zip(body, body[1:])):
        raise ContractError("mos_metar_multiple_reports")
    correction = any(t in {"COR", "AMD"} for t in tokens[:end])
    nil = "NIL" in body

    pairs = [m for token in body if (m := _PAIR.fullmatch(token))]
    if len(pairs) > 1:
        raise ContractError("mos_metar_multiple_temperature_pairs")
    tc, dc = (map(_temperature, pairs[0].groups()) if pairs else (None, None))
    if tc is not None and dc is not None and dc > tc:
        dc = tc
    # Preserve the original MOS Magnus constants and operation/rounding order.
    def vapour_pressure(t):
        return 6.112 * math.exp(17.62 * t / (243.12 + t))
    rh = (None if tc is None or dc is None else
          round(min(100.0, 100.0 * vapour_pressure(dc) / vapour_pressure(tc)), 1))

    winds = [m for token in body if (m := _WIND.fullmatch(token))]
    if len(winds) > 1:
        raise ContractError("mos_metar_multiple_wind_groups")
    sustained = gust = direction = wind_unit = wind_token = None
    if winds:
        direction_text, speed, gust_text, wind_unit = winds[0].groups()
        wind_token = winds[0][0]
        if direction_text not in {"VRB", "///"}:
            direction = int(direction_text)
            if direction > 360:
                raise ContractError("mos_metar_direction_invalid")
        factor = 1852.0 / 3600 if wind_unit == "KT" else 1.0
        sustained = None if speed == "//" else float(speed) * factor
        gust = None if gust_text in {None, "//"} else float(gust_text) * factor

    layers = []
    clear = [token for token in body if token in _CLEAR]
    conventions = []
    for token in body:
        if m := _LAYER.fullmatch(token):
            # Vertical visibility (VV///) is always a surface/low-level sky
            # obscuration (e.g. dense fog/freezing fog), never a high cloud.
            base_ft = 0 if (m[1] == "VV" and m[2] == "///") else (None if m[2] == "///" else int(m[2]) * 100)
            layers.append({"token": token, "cover": _COVER[m[1]], "base_ft": base_ft})
        elif _AUTO_CLOUD_UNKNOWN.fullmatch(token):
            conventions.append("AUTO_CLOUD_GROUP_UNRESOLVED_PRESERVED_AS_NONE")
        elif any(token.startswith(cover) for cover in _COVER):
            raise ContractError("mos_metar_cloud_group_invalid")
    if layers and clear:
        raise ContractError("mos_metar_conflicting_cloud_groups")
    low = low_bounds = eff_cloud = None
    if layers:
        floor = max([a["cover"] for a in layers
                     if a["base_ft"] is not None and a["base_ft"] <= 6500] + [0.0])
        ceiling = max([floor] + [a["cover"] for a in layers if a["base_ft"] is None])
        low_bounds = [floor, ceiling]
        if floor == ceiling:
            low = floor
        eff_floor = max([a["cover"] * _eff_cloud_weight(a["base_ft"]) for a in layers
                         if a["base_ft"] is not None] + [0.0])
        eff_ceiling = max([eff_floor] + [a["cover"] for a in layers if a["base_ft"] is None])
        if eff_floor == eff_ceiling:
            eff_cloud = round(eff_floor, 4)
    elif clear:
        low, low_bounds, eff_cloud = 0.0, [0.0, 0.0], 0.0
        if any(token in {"CAVOK", "NSC", "NCD"} for token in clear):
            conventions.append("CLEAR_CODE_AS_ZERO_LEGACY_REPORTED_CLOUD_PROXY_NOT_FULL_SKY")

    weather = [token for token in body
               if _WEATHER.fullmatch(token) or token in {"VCSH", "TS", "VCTS", "NSW"}]
    positive = any(any(code in token for code in ("DZ", "RA", "SN", "SG", "IC", "PL", "GR", "GS", "UP"))
                   or "SH" in token for token in weather)
    unknown_weather = any(re.fullmatch(r"[+-]?(?:VC)?/{2,}", token) for token in body)
    # A truncated body cannot establish syntactic absence of weather codes.
    vis_m = _parse_visibility_m(body)
    visibility = vis_m is not None
    pressure = any(re.fullmatch(r"(?:Q\d{4}|A\d{4})", token) for token in body)
    complete = tc is not None and dc is not None and visibility and pressure
    precip = True if positive else None if unknown_weather or not complete else False
    obsc = _optical_obscuration_proxy(weather, vis_m, complete=complete, unknown_weather=unknown_weather)

    if nil:
        tc = dc = rh = sustained = gust = direction = low = eff_cloud = precip = vis_m = obsc = None
        low_bounds = None
    values = {"temp_c": tc, "dew_c": dc, "rh_pct": rh, "wind_mps": sustained,
              "wind_gust_mps": gust, "wind_direction_deg": direction,
              "mos_low_cloud_proxy": low, "mos_eff_cloud_proxy": eff_cloud,
              "visibility_m": vis_m, "optical_obscuration_proxy": obsc,
              "precip_reported_in_body": precip}
    required = ("temp_c", "dew_c", "rh_pct", "wind_mps", "mos_low_cloud_proxy", "precip_reported_in_body")
    return sealed({
        "schema": SCHEMA, "station_id": station, "raw_observation_stamp": stamp,
        "raw_sha256": hashlib.sha256(raw).hexdigest(), "body_tokens": body,
        "report_is_nil": nil, "correction_in_body": correction,
        "values": values, "temperature_resolution_c": 1.0, "dewpoint_resolution_c": 1.0,
        "rh_pair_definition": "SAME_RAW_BODY_INTEGER_TEMP_AND_DEW",
        "rh_formula": "MOS_MAGNUS_WATER_6.112_17.62_243.12_ROUND_1DP",
        "wind_token": wind_token, "wind_source_unit": wind_unit,
        "cloud_layers": layers, "low_cloud_proxy_bounds": low_bounds,
        "weather_tokens": weather, "body_complete_for_precip_absence": bool(complete and not nil),
        "precipitation_definition": "presence_of_reported_precipitation_in_current_body_not_amount_or_actual_dryness",
        "cloud_definition": "legacy_midpoint_octas_max_reported_layers_at_or_below_6500_ft",
        "strict_missing_cloud_policy": "MISSING_OR_UNRESOLVED_CLOUD_IS_NONE_NOT_LEGACY_ZERO",
        "legacy_conventions": conventions,
        "missing": [key for key in required if values[key] is None],
        "canonical_observation_winner": False,
        "collection_class": "observational_candidate_not_oos",
        "serving_eligible": False, "formal_oos_eligible": False,
    })


# =============================================================================
# Lossless 16-Category Full METAR/SPECI Decoder & SEB Orthogonal Channel Helper
# Shared identically by offline training (`fit_seb_bayes_p1.py`), live ingress
# (`mos_prefix_acceptance.py`), inference (`seb_bayes_p1.py`), and board.
# =============================================================================

_FULL_COVER_OCTAS = {
    "NSC": 0.0, "NCD": 0.0, "CLR": 0.0, "SKC": 0.0, "CAVOK": 0.0,
    "FEW": 1.5 / 8.0, "SCT": 3.5 / 8.0, "BKN": 6.0 / 8.0, "OVC": 1.0, "VV": 1.0,
}
_FULL_TREND_STARTERS = frozenset({"NOSIG", "BECMG", "TEMPO"})
_FULL_WVAR_RE = re.compile(r"^(\d{3})V(\d{3})$")
_FULL_VIS_M_RE = re.compile(r"^(\d{4})([NESW]{1,2}|NDV)?$")
_FULL_VIS_SM_RE = re.compile(r"^([PM])?(?:(\d+)/(\d+)|(\d+))SM$")
_FULL_RVR_RE = re.compile(r"^R\d{2}[LRC]?/[PM]?(\d{4})(?:V[PM]?(\d{4}))?([UDN])?(?:FT)?$")
_FULL_RWY_STATE_RE = re.compile(r"^R(?:\d{2}[LRC]?|88|99)/([0-9/])([0-9/])([0-9/]{2})([0-9/]{2})$")
_FULL_CLOUD_RE = re.compile(r"^(FEW|SCT|BKN|OVC|VV)(\d{3}|///)(CB|TCU|///)?$")
_FULL_AUTO_CLOUD_UNKNOWN_RE = re.compile(r"^/{6}(CB|TCU|///)?$")
_FULL_TD_RE = re.compile(r"^(M?\d{2}|/{1,2})/(M?\d{2}|/{1,2})$")
_FULL_QNH_RE = re.compile(r"^Q(\d{4})$")
_FULL_ALT_RE = re.compile(r"^A(\d{4})$")
_FULL_RECENT_WX_RE = re.compile(r"^RE(?:FZ|SH|TS|BL)?(?:DZ|RA|SN|SG|PL|GR|GS|UP|SS|DS|VA)+$")
_FULL_WX_RE = re.compile(
    r"^([+-]|VC)?(MI|PR|BC|DR|BL|SH|TS|FZ)?"
    r"(DZ|RA|SN|SG|IC|PL|GR|GS|UP|BR|FG|FU|VA|DU|SA|HZ|PY|PO|SQ|FC|SS|DS){1,3}$"
)

_RMK_T_EXACT_RE = re.compile(r"\bT([01])(\d{3})(?:([01])(\d{3})|/{4})\b")
_RMK_1MAX_RE = re.compile(r"(?:^|\s)1([01])(\d{3})(?=\s|$)")
_RMK_2MIN_RE = re.compile(r"(?:^|\s)2([01])(\d{3})(?=\s|$)")
_RMK_4EXT_RE = re.compile(r"(?:^|\s)4([01])(\d{3})([01])(\d{3})(?=\s|$)")
_RMK_SLP_RE = re.compile(r"\bSLP(\d{3})\b")
_RMK_5TEND_RE = re.compile(r"(?:^|\s)5([0-8])(\d{3})(?=\s|$)")
_RMK_P01_RE = re.compile(r"(?:^|\s)P(\d{4})(?=\s|$)")
_RMK_RA_AMT_RE = re.compile(r"\bRA\s+AMT\s+(\d+(?:\.\d+)?)MM\b")
_RMK_PRECIP_BE_RE = re.compile(r"\b(?:RA|DZ|SN|SH|TS)+B\d{2,4}(E\d{2,4})?\b")
_RMK_PKWND_RE = re.compile(r"\bPK\s+WND\s+(\d{3})(\d{2,3})/\d{2,4}\b")
_RMK_CIG_VAR_RE = re.compile(r"\bCIG\s+(\d{3})V(\d{3})\b")
_RMK_CONV_DSNT_RE = re.compile(r"\b(?:LTG[A-Z]*|CB\s+DSNT|TS\s+DSNT|SHRA\s+DSNT|TCU\s+DSNT|VIRGA)\b")


def _magnus_rh_16cat(tc: float | None, dc: float | None) -> float | None:
    if tc is None or dc is None:
        return None
    vp_t = 6.112 * math.exp(17.62 * tc / (243.12 + tc))
    vp_d = 6.112 * math.exp(17.62 * dc / (243.12 + dc))
    return round(max(1.0, min(100.0, 100.0 * vp_d / max(vp_t, 1e-6))), 1)


def _angle_span_deg(d1: float, d2: float) -> float:
    span = (d2 - d1) % 360.0
    if span == 0.0:
        return 0.0
    return span if span <= 240.0 else (360.0 - span)


def _ceiling_optical_weight(base_ft: int | None) -> float:
    if base_ft is None:
        return 1.0
    if base_ft <= 1000:
        return 1.12
    if base_ft <= 6500:
        return 1.12 - 0.27 * ((base_ft - 1000.0) / 5500.0)
    if base_ft <= 15000:
        return 0.65 - 0.30 * ((base_ft - 6500.0) / 8500.0)
    return 0.28


def _parse_trend_segment(
    trend_tokens: list[str],
    *,
    body_vis_m: float,
    body_low_cloud: float,
    body_has_precip_or_fog: bool,
) -> tuple[float, float]:
    if not trend_tokens or (trend_tokens[0] == "NOSIG" and len(trend_tokens) == 1):
        return 0.0, 0.0
    mode_w = 0.0
    forcing = 0.0
    uncert = 0.0
    for tok in trend_tokens:
        if tok == "NOSIG":
            continue
        if tok == "BECMG":
            mode_w = 1.0
            uncert = max(uncert, 0.20)
            continue
        if tok == "TEMPO":
            mode_w = 0.65
            uncert = max(uncert, 0.45)
            continue
        if re.fullmatch(r"(?:FM|TL|AT)\d{4,6}", tok) or tok in ("PROB30", "PROB40"):
            if tok.startswith("PROB"):
                mode_w *= 0.5
                uncert = max(uncert, 0.35)
            continue
        if mode_w <= 0.0:
            mode_w = 0.7

        if tok in ("NSW", "CAVOK", "NSC", "SKC", "CLR"):
            if tok == "NSW" and body_has_precip_or_fog:
                forcing += 0.65 * mode_w
            elif tok in ("CAVOK", "NSC", "SKC", "CLR") and body_low_cloud >= 0.5:
                forcing += 0.70 * mode_w
            continue

        if m_vm := _FULL_VIS_M_RE.fullmatch(tok):
            tv = 10000.0 if int(m_vm.group(1)) == 9999 else float(int(m_vm.group(1)))
            if tv >= body_vis_m + 1200.0 and body_vis_m <= 5000.0:
                forcing += min(0.65, ((tv - body_vis_m) / 4000.0) * 0.65) * mode_w
            elif tv <= body_vis_m - 1500.0 and tv <= 4000.0:
                forcing -= min(0.65, ((body_vis_m - tv) / 4000.0) * 0.65) * mode_w
            continue

        if m_cl := _FULL_CLOUD_RE.fullmatch(tok):
            cc, hs, ctag = m_cl.groups()
            t_cov = _FULL_COVER_OCTAS[cc]
            if ctag in ("CB", "TCU"):
                forcing -= (0.75 if ctag == "CB" else 0.45) * mode_w
                uncert = max(uncert, 0.75)
            if t_cov <= 0.45 and body_low_cloud >= 0.70:
                forcing += 0.50 * mode_w
            elif t_cov >= 0.75 and body_low_cloud <= 0.45:
                b_ft = int(hs) * 100 if hs.isdigit() else 3000
                if b_ft <= 6500:
                    forcing -= 0.45 * mode_w
            continue

        if _FULL_WX_RE.fullmatch(tok):
            if any(c in tok for c in ("TS", "SQ", "GR", "GS")):
                forcing -= 0.90 * mode_w
                uncert = max(uncert, 0.85)
            elif any(c in tok for c in ("RA", "DZ", "SN", "PL", "SH")):
                inten = 1.25 if tok.startswith("+") else (0.65 if tok.startswith("-") else 0.95)
                forcing -= 0.60 * inten * mode_w
                uncert = max(uncert, 0.50)
            elif any(c in tok for c in ("FG", "BR")):
                forcing -= (0.60 if "FG" in tok else 0.30) * mode_w

    return round(max(-1.5, min(1.5, forcing)), 4), round(min(1.0, uncert), 4)


def decode_full_metar_16cat(raw_text: str) -> dict[str, Any]:
    """Losslessly decode all 16 meteorological categories from a raw METAR/SPECI report.

    Bounded to MAX_RAW_BYTES and MAX_TOKENS. Never raises on malformed extra tokens:
    returns ``{"schema": FULL_METAR_16CAT_SCHEMA, "valid": False}`` on invalid/oversized input.
    """
    if not raw_text or not isinstance(raw_text, str):
        return {"schema": FULL_METAR_16CAT_SCHEMA, "valid": False}
    clean = raw_text.strip().removesuffix("=").strip()
    if not clean or len(clean) > MAX_RAW_BYTES or len(clean.encode("utf-8", errors="ignore")) > MAX_RAW_BYTES:
        return {"schema": FULL_METAR_16CAT_SCHEMA, "valid": False}

    sensor_maint = clean.endswith("$") or " $ " in f" {clean} "
    rmk_split = re.split(r"\bRMK\b", clean, maxsplit=1)
    pre_rmk = rmk_split[0].strip()
    rmk_text = rmk_split[1].strip() if len(rmk_split) > 1 else ""

    tokens = pre_rmk.split()
    if not tokens or len(tokens) > MAX_TOKENS:
        return {"schema": FULL_METAR_16CAT_SCHEMA, "valid": False}

    is_speci = tokens[0] == "SPECI"
    idx = 1 if tokens[0] in ("METAR", "SPECI") else 0
    is_cor = False
    if idx < len(tokens) and tokens[idx] in ("COR", "AMD"):
        is_cor = True
        idx += 1
    if idx < len(tokens) and re.fullmatch(r"[A-Z0-9]{4}", tokens[idx]):
        idx += 1
    if idx < len(tokens) and re.fullmatch(r"\d{6}Z", tokens[idx]):
        idx += 1
    is_auto = False
    if idx < len(tokens) and tokens[idx] in ("AUTO", "COR", "CCA", "CCB"):
        if tokens[idx] == "AUTO":
            is_auto = True
        else:
            is_cor = True
        idx += 1

    trend_start = len(tokens)
    for k in range(idx, len(tokens)):
        if tokens[k] in _FULL_TREND_STARTERS:
            trend_start = k
            break
    body = tokens[idx:trend_start]
    trend_tokens = tokens[trend_start:]

    wind_dir: float | None = None
    wind_is_vrb = False
    wind_mps: float | None = None
    gust_mps: float | None = None
    wind_var_deg = 0.0
    vis_list: list[float] = []
    rvr_trend = 0.0
    runway_snow_ice = False
    wx_tokens: list[str] = []
    recent_precip = False
    has_wind_shear = False
    cloud_layers: list[list[Any]] = []
    has_clear_code = False
    has_cb = False
    has_tcu = False
    temp_body_c: float | None = None
    dew_body_c: float | None = None
    qnh_hpa: float | None = None

    i = 0
    while i < len(body):
        tok = body[i]
        i += 1
        if tok == "WS" or tok.startswith("WS"):
            has_wind_shear = True
            continue
        if m_w := _WIND.fullmatch(tok):
            wd, ws, wg, unit = m_w.groups()
            fac = 1852.0 / 3600.0 if unit == "KT" else 1.0
            if wd == "VRB":
                wind_is_vrb = True
            elif wd != "///":
                d_int = int(wd)
                if 0 <= d_int <= 360:
                    wind_dir = float(d_int)
            if ws != "//":
                wind_mps = round(float(ws) * fac, 2)
            if wg not in (None, "//"):
                gust_mps = round(float(wg) * fac, 2)
            continue
        if m_wv := _FULL_WVAR_RE.fullmatch(tok):
            wind_var_deg = round(_angle_span_deg(float(m_wv.group(1)), float(m_wv.group(2))), 1)
            continue
        if tok == "CAVOK":
            vis_list.append(10000.0)
            has_clear_code = True
            continue
        if re.fullmatch(r"\d{1,2}", tok) and i < len(body):
            m_next = re.fullmatch(r"(\d+)/(\d+)SM", body[i])
            if m_next and int(m_next.group(2)) > 0:
                miles = float(tok) + float(m_next.group(1)) / float(m_next.group(2))
                vis_list.append(min(10000.0, round(miles * 1609.344, 1)))
                i += 1
                continue
        if m_sm := _FULL_VIS_SM_RE.fullmatch(tok):
            pm, n_s, d_s, w_s = m_sm.groups()
            if n_s is not None and d_s is not None and int(d_s) > 0:
                miles = float(n_s) / float(d_s)
            elif w_s is not None:
                miles = float(w_s)
            else:
                miles = 10.0
            vis_list.append(10000.0 if (pm == "P" and miles >= 6.0) else min(10000.0, round(miles * 1609.344, 1)))
            continue
        if m_vm := _FULL_VIS_M_RE.fullmatch(tok):
            v_int = int(m_vm.group(1))
            vis_list.append(10000.0 if v_int == 9999 else float(v_int))
            continue
        if m_rvr := _FULL_RVR_RE.fullmatch(tok):
            tr = m_rvr.group(3)
            if tr == "U":
                rvr_trend = max(rvr_trend, 1.0)
            elif tr == "D" and rvr_trend <= 0.0:
                rvr_trend = -1.0
            continue
        if tok == "SNOCLO":
            runway_snow_ice = True
            continue
        if m_rwy := _FULL_RWY_STATE_RE.fullmatch(tok):
            if m_rwy.group(1) in ("3", "4", "5", "6", "7", "8", "9"):
                runway_snow_ice = True
            continue
        if _FULL_RECENT_WX_RE.fullmatch(tok):
            recent_precip = True
            if "TS" in tok:
                has_cb = True
            continue
        if tok in ("NSC", "NCD", "SKC", "CLR"):
            has_clear_code = True
            continue
        if m_cl := _FULL_CLOUD_RE.fullmatch(tok):
            cc, hs, ctag = m_cl.groups()
            cov = _FULL_COVER_OCTAS[cc]
            b_ft = 0 if (cc == "VV" and hs == "///") else (int(hs) * 100 if hs.isdigit() else None)
            if ctag == "CB":
                has_cb = True
            elif ctag == "TCU":
                has_tcu = True
            cloud_layers.append([cov, b_ft])
            continue
        if m_acu := _FULL_AUTO_CLOUD_UNKNOWN_RE.fullmatch(tok):
            ctag = m_acu.group(1)
            if ctag == "CB":
                has_cb = True
            elif ctag == "TCU":
                has_tcu = True
            continue
        if m_td := _FULL_TD_RE.fullmatch(tok):
            if tok != "////" and temp_body_c is None:
                temp_body_c = _temperature(m_td.group(1))
                dew_body_c = _temperature(m_td.group(2))
            continue
        if m_q := _FULL_QNH_RE.fullmatch(tok):
            qv = float(m_q.group(1))
            if 870.0 <= qv <= 1085.0:
                qnh_hpa = qv
            continue
        if m_a := _FULL_ALT_RE.fullmatch(tok):
            av = round(float(m_a.group(1)) / 100.0 * 33.8639, 2)
            if 870.0 <= av <= 1085.0:
                qnh_hpa = av
            continue
        if _FULL_WX_RE.fullmatch(tok) or tok in ("VCSH", "VCTS", "TS", "SQ", "FC"):
            wx_tokens.append(tok)
            if any(c in tok for c in ("TS", "SQ", "FC")):
                has_cb = True
            continue

    vis_m = min(vis_list) if vis_list else None
    wet_fog_score = 0.0
    dry_haze_score = 0.0
    precip_rate = 0.0
    has_frozen = runway_snow_ice
    has_thunder = False

    for w in wx_tokens:
        is_vc = w.startswith("VC") or "VC" in w[:3]
        if any(c in w for c in ("TS", "SQ", "FC")):
            has_thunder = True
        if (not is_vc) and any(c in w for c in ("SN", "SG", "PL", "IC", "FZ")):
            has_frozen = True
        if any(c in w for c in ("DZ", "RA", "SN", "SG", "IC", "PL", "GR", "GS", "UP")) or "SH" in w:
            if is_vc:
                precip_rate = max(precip_rate, 0.25)
            elif w.startswith("+") or any(c in w for c in ("TS", "GR", "GS")):
                precip_rate = max(precip_rate, 1.50)
            elif w.startswith("-") or ("DZ" in w and "RA" not in w):
                precip_rate = max(precip_rate, 0.55)
            else:
                precip_rate = max(precip_rate, 1.00)
        if "FG" in w and not is_vc:
            if any(p in w for p in ("MI", "BC", "PR")):
                wet_fog_score = max(wet_fog_score, 0.55)
            else:
                wet_fog_score = max(wet_fog_score, 1.00)
        elif "BR" in w and not is_vc:
            v_eff = vis_m if vis_m is not None else 4000.0
            br_s = max(0.25, min(0.85, 1.0 - (v_eff - 1000.0) / 7000.0))
            wet_fog_score = max(wet_fog_score, round(br_s, 3))
        if (not is_vc) and any(c in w for c in ("HZ", "FU", "DU", "SA", "SS", "DS", "VA")):
            v_eff = vis_m if vis_m is not None else 5000.0
            hz_s = max(0.15, min(0.85, 0.90 - (v_eff - 1000.0) / 8500.0))
            dry_haze_score = max(dry_haze_score, round(hz_s, 3))

    low_cloud_cov: float | None = None
    eff_low_cloud: float | None = None
    ceiling_ft: int | None = None
    lowest_base_ft: int | None = None
    if cloud_layers:
        low_cands = [cov for (cov, b_ft) in cloud_layers if b_ft is None or b_ft <= 6500]
        low_cloud_cov = max(low_cands) if low_cands else 0.0
        eff_low_cloud = round(min(1.15, max(cov * _ceiling_optical_weight(b_ft) for (cov, b_ft) in cloud_layers)), 4)
        bases = [b_ft for (_, b_ft) in cloud_layers if b_ft is not None]
        if bases:
            lowest_base_ft = min(bases)
        ceils = [b_ft for (cov, b_ft) in cloud_layers if cov >= 0.70 and b_ft is not None]
        if ceils:
            ceiling_ft = min(ceils)
    elif has_clear_code:
        low_cloud_cov = 0.0
        eff_low_cloud = 0.0
        ceiling_ft = 25000
        lowest_base_ft = 25000

    rmk_temp_c: float | None = None
    rmk_dew_c: float | None = None
    rmk_slp_hpa: float | None = None
    rmk_dp3h_hpa: float | None = None
    rmk_tmax_6h_c: float | None = None
    rmk_tmin_6h_c: float | None = None
    rmk_p01_mm: float | None = None
    rmk_precip_ended = False
    rmk_peak_wind_mps: float | None = None
    rmk_cig_var = False
    rmk_distant_conv = False

    if rmk_text:
        if m_t := _RMK_T_EXACT_RE.search(rmk_text):
            s_t, v_t, s_d, v_d = m_t.groups()
            tv_exact = (-1.0 if s_t == "1" else 1.0) * (int(v_t) / 10.0)
            if temp_body_c is None or abs(tv_exact - temp_body_c) <= 1.6:
                rmk_temp_c = round(tv_exact, 1)
            if s_d is not None and v_d is not None:
                dv_exact = (-1.0 if s_d == "1" else 1.0) * (int(v_d) / 10.0)
                if dew_body_c is None or abs(dv_exact - dew_body_c) <= 1.6:
                    rmk_dew_c = round(dv_exact, 1)
        if m_slp := _RMK_SLP_RE.search(rmk_text):
            sv = int(m_slp.group(1))
            cand_slp = (1000.0 + sv / 10.0) if sv < 550 else (900.0 + sv / 10.0)
            if qnh_hpa is None or abs(cand_slp - qnh_hpa) <= 35.0:
                rmk_slp_hpa = round(cand_slp, 1)
        if m_5 := _RMK_5TEND_RE.search(rmk_text):
            a_code = int(m_5.group(1))
            mag_hpa = int(m_5.group(2)) / 10.0
            if mag_hpa <= 25.0:
                if a_code in (0, 1, 2, 3):
                    rmk_dp3h_hpa = round(+mag_hpa, 1)
                elif a_code == 4:
                    rmk_dp3h_hpa = 0.0
                else:
                    rmk_dp3h_hpa = round(-mag_hpa, 1)
        if m_1 := _RMK_1MAX_RE.search(rmk_text):
            rmk_tmax_6h_c = round((-1.0 if m_1.group(1) == "1" else 1.0) * (int(m_1.group(2)) / 10.0), 1)
        if m_2 := _RMK_2MIN_RE.search(rmk_text):
            rmk_tmin_6h_c = round((-1.0 if m_2.group(1) == "1" else 1.0) * (int(m_2.group(2)) / 10.0), 1)
        if m_4 := _RMK_4EXT_RE.search(rmk_text):
            tx24 = round((-1.0 if m_4.group(1) == "1" else 1.0) * (int(m_4.group(2)) / 10.0), 1)
            tn24 = round((-1.0 if m_4.group(3) == "1" else 1.0) * (int(m_4.group(4)) / 10.0), 1)
            if rmk_tmax_6h_c is None:
                rmk_tmax_6h_c = tx24
            if rmk_tmin_6h_c is None:
                rmk_tmin_6h_c = tn24
        if m_p := _RMK_P01_RE.search(rmk_text):
            rmk_p01_mm = round((int(m_p.group(1)) / 100.0) * 25.4, 2)
        elif m_ra := _RMK_RA_AMT_RE.search(rmk_text):
            rmk_p01_mm = round(float(m_ra.group(1)), 2)
        if m_be := _RMK_PRECIP_BE_RE.search(rmk_text):
            if m_be.group(1) is not None and precip_rate == 0.0:
                rmk_precip_ended = True
                recent_precip = True
        if m_pk := _RMK_PKWND_RE.search(rmk_text):
            rmk_peak_wind_mps = round(float(m_pk.group(2)) * (1852.0 / 3600.0), 2)
        if _RMK_CIG_VAR_RE.search(rmk_text):
            rmk_cig_var = True
        if _RMK_CONV_DSNT_RE.search(rmk_text):
            rmk_distant_conv = True

    temp_c = rmk_temp_c if rmk_temp_c is not None else temp_body_c
    dew_c = rmk_dew_c if rmk_dew_c is not None else dew_body_c
    if temp_c is not None and dew_c is not None and dew_c > temp_c:
        dew_c = temp_c
    rh_pct = _magnus_rh_16cat(temp_c, dew_c)
    pressure_hpa = rmk_slp_hpa if rmk_slp_hpa is not None else qnh_hpa
    eff_gust = max([v for v in (gust_mps, rmk_peak_wind_mps) if v is not None], default=None)
    gust_excess_mps = round(max(0.0, eff_gust - (wind_mps or 0.0)), 2) if eff_gust is not None else 0.0
    trend_forcing, trend_uncert = _parse_trend_segment(
        trend_tokens,
        body_vis_m=vis_m if vis_m is not None else 10000.0,
        body_low_cloud=low_cloud_cov if low_cloud_cov is not None else 0.0,
        body_has_precip_or_fog=(precip_rate >= 0.5 or wet_fog_score >= 0.35),
    )
    convective_score = (
        (1.0 if (has_cb or has_thunder) else (0.55 if has_tcu else 0.0))
        + (0.25 if rmk_distant_conv else 0.0)
    )
    return {
        "schema": FULL_METAR_16CAT_SCHEMA,
        "valid": True,
        "is_speci": is_speci,
        "is_auto": is_auto,
        "is_cor": is_cor,
        "sensor_maint_dollar": sensor_maint,
        "temp_c": temp_c,
        "dew_c": dew_c,
        "temp_body_c": temp_body_c,
        "dew_body_c": dew_body_c,
        "is_subdegree": rmk_temp_c is not None,
        "rh_pct": rh_pct,
        "pressure_hpa": pressure_hpa,
        "qnh_hpa": qnh_hpa,
        "rmk_slp_hpa": rmk_slp_hpa,
        "rmk_dp3h_hpa": rmk_dp3h_hpa,
        "rmk_tmax_6h_c": rmk_tmax_6h_c,
        "rmk_tmin_6h_c": rmk_tmin_6h_c,
        "wind_dir_deg": wind_dir,
        "wind_is_vrb": wind_is_vrb,
        "wind_mps": wind_mps,
        "gust_mps": eff_gust,
        "gust_excess_mps": gust_excess_mps,
        "wind_var_deg": wind_var_deg,
        "has_wind_shear": has_wind_shear,
        "vis_m": vis_m,
        "rvr_trend": rvr_trend,
        "runway_snow_ice": runway_snow_ice,
        "wet_fog_score": wet_fog_score,
        "dry_haze_score": dry_haze_score,
        "precip_rate": precip_rate,
        "recent_precip": recent_precip,
        "rmk_p01_mm": rmk_p01_mm,
        "rmk_precip_ended": rmk_precip_ended,
        "has_frozen": has_frozen,
        "has_thunder": has_thunder,
        "low_cloud_cov": low_cloud_cov,
        "eff_low_cloud": eff_low_cloud,
        "cloud_layers": cloud_layers,
        "ceiling_ft": ceiling_ft,
        "lowest_base_ft": lowest_base_ft,
        "has_cb": has_cb,
        "has_tcu": has_tcu,
        "convective_score": round(convective_score, 3),
        "rmk_cig_var": rmk_cig_var,
        "rmk_distant_conv": rmk_distant_conv,
        "trend_forcing": trend_forcing,
        "trend_uncert": trend_uncert,
    }


def analytical_tide_dp_dt(lat_deg: float, local_solar_hour: float) -> float:
    """Climatological semi-diurnal atmospheric pressure tide dP_tide/dt (hPa/h, 0 fitted params)."""
    c = math.cos(math.radians(lat_deg))
    amp = 1.15 * (c * c * c)
    omega = 2.0 * math.pi / 12.0
    return -amp * omega * math.sin(omega * (local_solar_hour - 10.0))


def ols_slope_per_hour(xs: Sequence[float], ys: Sequence[float], *, min_span_h: float = 0.40) -> float | None:
    if len(xs) < 2 or (max(xs) - min(xs)) < min_span_h:
        return None
    mx = sum(xs) / len(xs)
    my = sum(ys) / len(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den = sum((x - mx) ** 2 for x in xs)
    return (num / den) if den > 1e-9 else None


def extract_seb_16cat_channels(
    *,
    reports_16cat: Sequence[Mapping[str, Any]],
    tau: float,
    hour: int,
    lat_deg: float,
    lon_deg: float,
    c_now_c: float,
    phi_24: Sequence[float],
    as_of_ts: float | None = None,
    ua_adv_raw: float | None = None,
    include_late_wf: bool = False,
) -> dict[str, Any]:
    """Compute the 3 orthogonal 16-category SEB channels (`phi_entrain`, `phi_adv_syn`, `phi_now`)
    and 0.1°C `tdev_01` identically for offline training and live inference.

    Each element of ``reports_16cat`` must provide ``valid_ts`` (UTC epoch float) and the decoded
    fields of ``decode_full_metar_16cat`` (either directly or nested under ``full_metar_16cat``).
    """
    tv = max(0.0, min(1.0, float(tau)))
    rem = 1.0 - tv
    act = (0.15 + 0.85 * min(1.0, tv / 0.18)) * rem
    zero = {
        "matched": False, "tdev_01": None,
        "phi_entrain": 0.0, "phi_adv_syn": 0.0, "phi_now": 0.0,
        "pure_lift": 0.0,
        "dP_syn_dt": 0.0, "dTd_dt": None, "v_storm": 0.0, "sensor_maint": 0.0,
    }
    norm_recs: list[dict[str, Any]] = []
    for r in reports_16cat:
        vt = r.get("valid_ts")
        if vt is None:
            va = r.get("valid_at")
            if isinstance(va, datetime):
                vt = va.timestamp()
        if vt is None or not math.isfinite(float(vt)):
            continue
        f16 = r.get("full_metar_16cat") if isinstance(r.get("full_metar_16cat"), Mapping) else r
        if not isinstance(f16, Mapping) or f16.get("valid") is not True:
            raw_t = r.get("raw_text")
            if isinstance(raw_t, str) and raw_t.strip():
                f16 = decode_full_metar_16cat(raw_t)
        if not isinstance(f16, Mapping) or f16.get("valid") is not True:
            continue
        rec_d = dict(f16)
        rec_d["valid_ts"] = float(vt)
        if "raw_text" in r and "raw_text" not in rec_d:
            rec_d["raw_text"] = r["raw_text"]
        norm_recs.append(rec_d)
    if not norm_recs:
        return zero

    norm_recs.sort(key=lambda x: x["valid_ts"])
    curr = norm_recs[-1]
    ref_ts = float(as_of_ts) if (as_of_ts is not None and math.isfinite(float(as_of_ts))) else float(curr["valid_ts"])
    win_2h = [r for r in norm_recs if (curr["valid_ts"] - r["valid_ts"]) <= 2.35 * 3600.0]
    win_3h = [r for r in norm_recs if (curr["valid_ts"] - r["valid_ts"]) <= 3.35 * 3600.0]
    win_90m = [r for r in norm_recs if (ref_ts - r["valid_ts"]) <= 95.0 * 60.0]

    t_cur = curr.get("temp_c")
    tdev_01 = (
        max(-12.0, min(12.0, float(t_cur) - float(c_now_c)))
        if (bool(curr.get("is_subdegree")) and t_cur is not None)
        else None
    )

    td_xs, td_ys, rh_xs, rh_ys, vis_xs, vis_ys, base_xs, base_ys = [], [], [], [], [], [], [], []
    t0_2h = win_2h[0]["valid_ts"]
    for r in win_2h:
        tr = (r["valid_ts"] - t0_2h) / 3600.0
        if r.get("dew_c") is not None:
            td_xs.append(tr); td_ys.append(float(r["dew_c"]))
        if r.get("rh_pct") is not None:
            rh_xs.append(tr); rh_ys.append(float(r["rh_pct"]))
        if r.get("vis_m") is not None and math.isfinite(float(r["vis_m"])) and float(r["vis_m"]) >= 0.0:
            vis_xs.append(tr); vis_ys.append(math.log(max(100.0, min(10000.0, float(r["vis_m"])))))
        bf = r.get("ceiling_ft") if r.get("ceiling_ft") is not None else r.get("lowest_base_ft")
        if bf is not None and math.isfinite(float(bf)) and float(bf) >= 0.0:
            base_xs.append(tr); base_ys.append(math.log(max(100.0, min(12000.0, float(bf)))))
    dTd_dt = ols_slope_per_hour(td_xs, td_ys)
    dRH_dt = ols_slope_per_hour(rh_xs, rh_ys)
    d_ln_vis_dt = ols_slope_per_hour(vis_xs, vis_ys)
    d_ln_base_dt = ols_slope_per_hour(base_xs, base_ys)

    dt_utc_cur = datetime.fromtimestamp(curr["valid_ts"], tz=timezone.utc)
    solar_h = (dt_utc_cur.hour + dt_utc_cur.minute / 60.0 + float(lon_deg) / 15.0) % 24.0
    dp_tide = analytical_tide_dp_dt(float(lat_deg), solar_h)
    if curr.get("rmk_dp3h_hpa") is not None:
        dp_obs_dt: float | None = float(curr["rmk_dp3h_hpa"]) / 3.0
    else:
        t0_3h = win_3h[0]["valid_ts"]
        p_rows = [r for r in win_3h if r.get("pressure_hpa") is not None]
        if p_rows and all(r.get("rmk_slp_hpa") is not None for r in p_rows):
            p_xs = [(r["valid_ts"] - t0_3h) / 3600.0 for r in p_rows]
            p_ys = [float(r["rmk_slp_hpa"]) for r in p_rows]
        else:
            qnh_rows = [r for r in win_3h if r.get("qnh_hpa") is not None]
            if len(qnh_rows) >= 2:
                p_xs = [(r["valid_ts"] - t0_3h) / 3600.0 for r in qnh_rows]
                p_ys = [float(r["qnh_hpa"]) for r in qnh_rows]
            else:
                p_xs = [(r["valid_ts"] - t0_3h) / 3600.0 for r in p_rows]
                p_ys = [float(r["pressure_hpa"]) for r in p_rows]
        dp_obs_dt = ols_slope_per_hour(p_xs, p_ys, min_span_h=0.85)
    dP_syn_dt = (dp_obs_dt - dp_tide) if dp_obs_dt is not None else 0.0

    # Channel 1: phi_entrain (v19 atomic: pure ceiling-lift / fog-clearing rate x continuous cap-existence gate;
    # zero on clear sky without inversion/fog/low-cloud; strips dTd/dRH/u_turb/rvr hand-crafted composites)
    z_vis = (
        max(-0.8, min(1.2, d_ln_vis_dt))
        if (
            d_ln_vis_dt is not None
            and any((float(r["vis_m"]) if r.get("vis_m") is not None else 10000.0) <= 6500.0 for r in win_2h)
        )
        else 0.0
    )
    z_base = (
        max(-0.8, min(1.2, d_ln_base_dt))
        if (
            d_ln_base_dt is not None
            and any(
                (
                    float(r["ceiling_ft"])
                    if r.get("ceiling_ft") is not None
                    else (float(r["lowest_base_ft"]) if r.get("lowest_base_ft") is not None else 99999.0)
                )
                <= 5000.0
                for r in win_2h
            )
        )
        else 0.0
    )
    prev_fog = max([float(r.get("wet_fog_score") or 0.0) for r in win_90m[:-1]], default=float(curr.get("wet_fog_score") or 0.0))
    wet_fog_now = max(0.0, min(1.0, float(curr.get("wet_fog_score") or 0.0)))
    fog_clr = max(0.0, prev_fog - wet_fog_now)
    ge_mps = max([float(r.get("gust_excess_mps") or 0.0) for r in win_90m], default=0.0)
    pure_lift = z_base if abs(z_base) >= abs(z_vis) else z_vis
    pure_lift = max(pure_lift, fog_clr)
    inv_proxy = (float(phi_24[18]) / max(act, 1e-5)) if (len(phi_24) > 18 and act > 1e-4) else 0.0
    low_proxy = (float(phi_24[16]) / max(act, 1e-5)) if (len(phi_24) > 16 and act > 1e-4) else 0.0
    low_c = max(0.0, min(1.0, low_proxy))
    cap_gate = max(0.0, min(2.0, 0.65 * max(0.0, inv_proxy) + 0.75 * max(low_c, wet_fog_now, fog_clr)))
    phi_entrain = max(-0.8, min(1.5, pure_lift)) * cap_gate * act if 6 <= int(hour) <= 20 else 0.0

    # Channel 2: phi_adv_syn (tide-corrected synoptic pressure tendency + upper-air advection)
    p_term = max(-1.5, min(1.5, -dP_syn_dt / 1.5)) if 6 <= int(hour) <= 20 else 0.0
    if ua_adv_raw is not None:
        ua_adv = float(ua_adv_raw)
    else:
        ua_adv = (float(phi_24[20]) / max(act, 1e-5)) if (len(phi_24) > 20 and act > 1e-4) else 0.0
    late_wf = (float(phi_24[23]) if len(phi_24) > 23 else 0.0) if include_late_wf else 0.0
    phi_adv_syn = max(-2.0, min(2.2, p_term + 0.45 * ua_adv + 0.55 * late_wf)) * (0.25 + 0.75 * rem)

    # Channel 3: phi_now (v19 atomic: pure convective CB/TCU / SPECI heavy-rain cold-pool intensity >=0,
    # paired with theta[26] <= 0; unbinds forecaster TREND which showed zero OOS gain)
    conv_s = max([float(r.get("convective_score") or 0.0) for r in win_90m], default=0.0)
    speci_rain = any(bool(r.get("is_speci")) and float(r.get("precip_rate") or 0.0) >= 0.5 for r in win_90m)
    phi_now = (
        min(1.5, max(conv_s, 0.55 if speci_rain else 0.0)) * (0.25 + 0.75 * rem)
        if 6 <= int(hour) <= 20
        else 0.0
    )
    any_maint = any(bool(r.get("sensor_maint_dollar")) or ("///" in str(r.get("raw_text") or "")) for r in win_90m)
    v_storm = min(
        2.0,
        (
            0.50 * conv_s
            + 0.35 * float(curr.get("trend_uncert") or 0.0)
            + (0.30 if any(bool(r.get("is_speci")) for r in win_90m) else 0.0)
            + (0.25 if any(bool(r.get("rmk_cig_var")) or bool(r.get("has_wind_shear")) for r in win_90m) else 0.0)
            + (0.25 * min(1.0, ge_mps / 6.0))
            + (0.55 if any_maint else 0.0)
        )
        * (0.25 + 0.75 * rem),
    )

    return {
        "matched": True,
        "tdev_01": tdev_01,
        "phi_entrain": float(phi_entrain),
        "phi_adv_syn": float(phi_adv_syn),
        "phi_now": float(phi_now),
        "pure_lift": float(max(-0.8, min(1.5, pure_lift))) if 6 <= int(hour) <= 20 else 0.0,
        "dP_syn_dt": round(float(dP_syn_dt), 4),
        "dTd_dt": round(float(dTd_dt), 4) if dTd_dt is not None else None,
        "v_storm": float(v_storm),
        "sensor_maint": 1.0 if any_maint else 0.0,
    }


def extract_canonical_report_temperature(report: Mapping[str, Any] | None) -> tuple[float | None, bool]:
    """Return ``(temp_c, is_subdegree)`` using the single canonical 16-cat decoder.

    Eliminates integer-body vs RMK sub-degree split across live and training paths:
    - If RMK ``T``-group is present, returns the exact 0.1°C sub-degree reading with ``is_subdegree=True``.
    - If only integer body temperature is present, returns the integer °C reading with ``is_subdegree=False``.
    - Falls back to ``report['values']['temp_c']`` only for synthetic mocks lacking ``full_metar_16cat``/``raw_text``.
    """
    if not isinstance(report, Mapping):
        return None, False
    f16 = report.get("full_metar_16cat")
    if isinstance(f16, Mapping) and f16.get("valid") and f16.get("temp_c") is not None:
        tv = float(f16["temp_c"])
        if math.isfinite(tv):
            return tv, bool(f16.get("is_subdegree", False))
    raw_text = report.get("raw_text")
    if isinstance(raw_text, str) and raw_text.strip():
        dec = decode_full_metar_16cat(raw_text)
        if dec.get("valid") and dec.get("temp_c") is not None:
            tv = float(dec["temp_c"])
            if math.isfinite(tv):
                return tv, bool(dec.get("is_subdegree", False))
    vals = report.get("values")
    if isinstance(vals, Mapping) and vals.get("temp_c") is not None:
        tv = float(vals["temp_c"])
        if math.isfinite(tv):
            if "is_subdegree" in vals and vals["is_subdegree"] is not None:
                return tv, bool(vals["is_subdegree"])
            return tv, abs(tv - round(tv)) > 1e-6
    return None, False


def extract_canonical_report_dew(report: Mapping[str, Any] | None) -> float | None:
    """Return canonical dewpoint °C (RMK sub-degree when present, else integer body)."""
    if not isinstance(report, Mapping):
        return None
    f16 = report.get("full_metar_16cat")
    if isinstance(f16, Mapping) and f16.get("valid") and f16.get("dew_c") is not None:
        dv = float(f16["dew_c"])
        if math.isfinite(dv):
            return dv
    raw_text = report.get("raw_text")
    if isinstance(raw_text, str) and raw_text.strip():
        dec = decode_full_metar_16cat(raw_text)
        if dec.get("valid") and dec.get("dew_c") is not None:
            dv = float(dec["dew_c"])
            if math.isfinite(dv):
                return dv
    vals = report.get("values")
    if isinstance(vals, Mapping):
        for key in ("dew_c", "dewpoint_c"):
            v = vals.get(key)
            if v is not None:
                dv = float(v)
                if math.isfinite(dv):
                    return dv
    return None


def extract_canonical_report_rh(report: Mapping[str, Any] | None) -> float | None:
    """Return canonical relative humidity % derived from canonical temp/dew."""
    if not isinstance(report, Mapping):
        return None
    f16 = report.get("full_metar_16cat")
    if isinstance(f16, Mapping) and f16.get("valid") and f16.get("rh_pct") is not None:
        rv = float(f16["rh_pct"])
        if math.isfinite(rv):
            return rv
    raw_text = report.get("raw_text")
    if isinstance(raw_text, str) and raw_text.strip():
        dec = decode_full_metar_16cat(raw_text)
        if dec.get("valid") and dec.get("rh_pct") is not None:
            rv = float(dec["rh_pct"])
            if math.isfinite(rv):
                return rv
    vals = report.get("values")
    if isinstance(vals, Mapping) and vals.get("rh_pct") is not None:
        rv = float(vals["rh_pct"])
        if math.isfinite(rv):
            return rv
    return None


def cooling_rounding_uncertainty_c(peak_is_subdegree: bool, latest_is_subdegree: bool) -> float:
    """Worst-case integer-rounding half-width (°C) for ``T_peak - T_latest``.

    - Both RMK sub-degree (0.1°C): ``0.0`` (negligible vs threshold scales).
    - One integer (±0.5°C), one sub-degree: ``0.5``.
    - Both integer (±0.5°C each): ``1.0`` (e.g. a 2°C integer difference spans ~1–3°C true difference
      and cannot alone confirm crossing a 1.5°C hard threshold).
    """
    return (0.0 if peak_is_subdegree else 0.5) + (0.0 if latest_is_subdegree else 0.5)


def summarize_settling_temperature_trajectory(
    reports: Sequence[Mapping[str, Any]],
    *,
    ref_time: Any = None,
) -> dict[str, Any]:
    """Compute running max, peak, latest temperature, cooling, and rounding uncertainty from one settling sequence."""
    temp_rows: list[tuple[Mapping[str, Any], float, bool]] = []
    for r in reports:
        tv, is_sub = extract_canonical_report_temperature(r)
        if tv is not None:
            temp_rows.append((r, tv, is_sub))
    if not temp_rows:
        return {
            "running_max_c": None,
            "peak_report": None,
            "peak_temp_c": None,
            "peak_is_subdegree": False,
            "latest_report": None,
            "latest_temp_c": None,
            "latest_is_subdegree": False,
            "cooling_from_peak_c": 0.0,
            "cooling_is_subdegree": False,
            "cooling_uncertainty_c": 0.0,
            "hours_since_peak": 0.0,
            "report_count": 0,
        }
    running_max_c = max(t for _, t, _ in temp_rows)
    peak_report, peak_temp_c, peak_is_sub = max(
        ((r, t, sub) for r, t, sub in temp_rows if t >= running_max_c - 1e-9),
        key=lambda item: (item[0].get("valid_at"), str(item[0].get("observation_id") or "")),
    )
    latest_report, latest_temp_c, latest_is_sub = temp_rows[-1]
    cooling_from_peak_c = max(0.0, running_max_c - latest_temp_c)
    eff_ref = latest_report.get("valid_at")
    if ref_time is not None and eff_ref is not None:
        eff_ref = max(ref_time, eff_ref)
    elif ref_time is not None:
        eff_ref = ref_time
    peak_valid = peak_report.get("valid_at")
    if eff_ref is not None and peak_valid is not None:
        hours_since_peak = float(max(0.0, (eff_ref - peak_valid).total_seconds() / 3600.0))
    else:
        hours_since_peak = 0.0
    return {
        "running_max_c": float(running_max_c),
        "peak_report": peak_report,
        "peak_temp_c": float(peak_temp_c),
        "peak_is_subdegree": bool(peak_is_sub),
        "latest_report": latest_report,
        "latest_temp_c": float(latest_temp_c),
        "latest_is_subdegree": bool(latest_is_sub),
        "cooling_from_peak_c": float(cooling_from_peak_c),
        "cooling_is_subdegree": bool(peak_is_sub and latest_is_sub),
        "cooling_uncertainty_c": float(cooling_rounding_uncertainty_c(peak_is_sub, latest_is_sub)),
        "hours_since_peak": float(hours_since_peak),
        "report_count": len(temp_rows),
    }
