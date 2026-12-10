"""Backtest-vs-live reconciliation (回測 vs 即時 對帳).

Replays the simulator on the exact 1-minute bars the live engine recorded (data/live_1m.csv) and
compares, trade by trade, with what the live paper AIs actually did since the evaluation start.
If the two agree, the one-year backtest numbers can be trusted much more; if they diverge, the
report shows where (signals the live engine skipped, missed limit fills, different exits).

Run: python3 -m futures_ai replay   (cron: after each session). Output: data/replay_report.json
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from .calendar import TPE
from .config import ROOT
from .ledger import Ledger

LIVE_1M = ROOT / "data" / "live_1m.csv"
KBARS = ROOT / "data" / "kbars_repo" / "TMF_1min.csv"
REPORT = ROOT / "data" / "replay_report.json"
MATCH_MIN = 10  # A live and a simulated entry on the same side within 10 minutes count as the same trade.
UPGRADE_TS = "2026-11-08T00:03:52+08:00"  # Reference only: first entry of RULE_VERSIONS (consensus upgrade restart).


from .regime import NIGHT_EFF_K as _K, NIGHT_EFF_MIN as _MIN  # noqa: E402

_NIGHT_EFF = (_K, _MIN)  # Plan A (live since 2026-11-18): skip nights after choppy nights (Sigma, Nova).


def sim_specs(legacy: bool = False, with_lessons: bool = True) -> dict:
  """Simulator equivalents of the live AIs, built from the live parameters."""
  params_file = ROOT / "data" / "strategy_params.json"
  lp = json.loads(params_file.read_text(encoding="utf-8")) if params_file.exists() else {}
  a = lp.get("alpha-orb", {"range_bars": 3, "sl_frac": 0.75, "tp_mult": 3.0})
  g = lp.get("sigma-vwap", {"pull_atr": 0.5, "sl_atr": 2.0, "tp_mult": 4.0, "trail_atr": None})
  if legacy:
    from .shadows import OLD_PARAMS  # Parameters live before the 11/18 switch (weekly picks unchanged since 10/19).
    a, g = dict(OLD_PARAMS["alpha-orb"]), dict(OLD_PARAMS["sigma-vwap"])
    nova = dict(anchor="night", range_min=30, window=600, sl_frac=1.0, tp_mult=3.0, regimes=("trend", "chop"),
                flip=(), limit_atr=0.0, limit_min=5, fill_through=1,
                min_width=0, reach_r=None, min_body_atr=0, dst_skip=None)
    nova.update(OLD_PARAMS["nova-nightorb"])  # Not today's trained values (no back-fill).
    les = lp.get("lessons", {})
    specs = {
        "alpha-orb": ("alpha-orb", dict(a, regimes=("trend", "chop"), flip=(), limit_atr=0.0, limit_min=5,
                                        hours=("us_open",), fill_through=1, min_width=0, max_width=450, be_r=None)),
        "sigma-vwap": ("sigma-pullback", dict(g, regimes=("trend",), flip=(), limit_atr=0.2, limit_min=10,
                                               hours=("us_open", "night_open"), fill_through=1, max_wick=None,
                                               min_er=None, day_min_atr=None, be_r=None, max_vwap_pts=None,
                                               hours_free=("2026-10-28T12:00:00+08:00", "2026-11-07T12:30:00+08:00"))),
        "nova-nightorb": ("anchor-orb", nova),
        "nova-us": ("anchor-orb", dict(nova, hours=("us_open",), be_r=1.75)),
    }
    return specs
  nova = dict(anchor="night", range_min=30, window=600, sl_frac=1.0, tp_mult=3.0, regimes=("trend", "chop"),
              flip=(), limit_atr=-0.02, limit_min=5, fill_through=1,
              min_width=30, reach_r=2.5, min_body_atr=0.25, dst_skip=(150, 150), be_r=1.75,
              max_vwap_pts=300, max_sl=4, night_eff=_NIGHT_EFF)
  nova.update(lp.get("nova-nightorb", {}))
  # Rules adopted from the weekly losing-trade review (lessons.py); with_lessons=False = base rules only.
  les = lp.get("lessons", {}) if with_lessons else {}
  specs = {
      "alpha-orb": ("alpha-orb", dict(a, regimes=("trend", "chop"), flip=(), limit_atr=0.0, limit_min=5,
                                      hours=("us_open",), fill_through=1, min_width=40, max_width=260, be_r=2.0,
                                      sl_cap=160)),
      # Sigma: core ("us_open", "night_open") + high-vol ("day_open", "night_pre_us") when ATR5 >= 35 + extreme day ("day") when ATR5 >= 100, ER >= 0.30, max_vwap_pts = 200, limit_atr = 0.0 (5m), be_r = 1.75.
      "sigma-vwap": ("sigma-pullback", dict(g, regimes=("trend",), flip=(), limit_atr=0.0, limit_min=5,
                                             hours=("day_open", "day", "night_open", "night_pre_us", "us_open"),
                                             bonus_hours=("day_open", "night_pre_us"), bonus_min_atr=35.0,
                                             day_min_atr=100.0, min_er=0.30, max_vwap_pts=200.0, be_r=1.75,
                                             fill_through=1, max_entries=2, max_wick=0.25, night_eff=_NIGHT_EFF,
                                             hours_free=("2026-10-28T12:00:00+08:00", "2026-11-07T12:30:00+08:00"))),
      "nova-nightorb": ("anchor-orb", nova),
      # Same as live build_nova_us: dst_skip off (it is ignored whenever "hours" is set, live and simulated).
      "nova-us": ("anchor-orb", dict(nova, hours=("us_open",), be_r=1.75, dst_skip=None)),
  }
  return {ai: (sa, {**p, **les.get("nova-nightorb" if ai == "nova-us" else ai, {}), **les.get(ai, {})})
          for ai, (sa, p) in specs.items()}


# Omega simulator settings. OMEGA_LEGACY = live rules before the 11/08 upgrade (no ER / breakeven / extension /
# stop cap). The pre-11/07 live "news tightening" of the trailing stop was removed on 11/07 and is not modelled.
OMEGA_NOW = dict(lookback=10, atr_k=4.0, direction="both", entry="limit", limit_atr=0.3, tp_atr=10.0,
                 fill_through=1, min_er=0.20, be_r=0.7, max_ext_atr=3.5, max_sl_pts=None)  # cap removed 12/10
OMEGA_LEGACY = dict(OMEGA_NOW, min_er=None, be_r=None, max_ext_atr=None, max_sl_pts=None)

# Rule versions that were actually live, by engine restart time (Taipei). Each entry overrides the current
# (post-upgrade) simulator spec, so "回測（當時規則）" replays every session with the rules running at that time.
# Before the first entry the legacy specs apply. Keep this table in sync whenever a live rule change is deployed.
# - The weekly lesson rules (Alpha rev_cool=30; Sigma rev_cool=30, max_sl=2, min_er=0.30) were written to
#   strategy_params.json on 11/10 21:30-21:42 and only loaded by the 11/11 13:46 restart, so V1/V2 disable them.
# - The 11/08 00:03:52 restart happened inside the 11/07 night session; that whole session replays with the old
#   rules (no intraday trades between 00:03 and 05:00, so no effect).
# - Known limit: before fa5208f (live 11/11 13:46) live Nova used the old reach_r formula (remaining time x ATR);
#   the simulator only has the fixed formula, so Nova in V1/V2 is not an exact reproduction.
_SIGMA_V1 = dict(limit_atr=0.2, limit_min=10, hours=("us_open", "night_open"), bonus_hours=None, day_min_atr=None,
                 min_er=None, max_vwap_pts=None, be_r=None, rev_cool=None, max_sl=None)
_ALPHA_V1 = dict(rev_cool=None)
_NOVA_V1 = dict(limit_atr=0.0, be_r=None, max_vwap_pts=None, max_sl=None)
_NOVA_V3 = dict(limit_atr=0.0, max_vwap_pts=None, max_sl=None)
# Before the 11/18 switch: Alpha stop cap 120, no night filter, Sigma pull/stop as frozen in shadows.OLD_PARAMS.
_PRE_ALPHA = dict(sl_cap=120, range_bars=3, sl_frac=0.75, tp_mult=3.0)
_PRE_SIGMA = dict(night_eff=None, pull_atr=0.5, sl_atr=2.0, tp_mult=4.0, trail_atr=None)
_PRE_NOVA = dict(night_eff=None, range_min=30, window=600, sl_frac=1.0, tp_mult=3.0)
# Omega's 1,200-pt cap was live 11/11 13:46 ~ OMEGA_NOCAP_ON (user removed it 2026-12-10; OMEGA_NOW has no cap).
_OMEGA_CAP = {"max_sl_pts": 1200}
OMEGA_NOCAP_ON = "2026-12-10T14:44:42+08:00"  # Engine restart that removed the cap (updated to the actual time).
# protected_not_stop went live (engine restart; updated to the actual time). It is also a RULE_VERSIONS cut, so the
# periods starting at/after it replay with protected exits and earlier ones without (no back-fill).
from .strategies import LEGACY_ON  # noqa: E402


def legacy_live(cfg: dict, ai: str) -> tuple[dict, str, dict]:
  """(cfg, sim_ai, params) that simulate the 10/16 version exactly as the live engine runs it since LEGACY_ON:
  the engine's session entry cap and daily loss limit stay on, strategy entry caps as in legacy_strategy,
  no protected-exit rule. (c_pre, without those limits, is only for the history before 11/08.)"""
  from .strategies import legacy_strategy
  sim_ai, p = sim_specs(legacy=True)[ai]
  me = getattr(legacy_strategy(ai), "max_entries", None)
  return dict(cfg, protected_not_stop=False), sim_ai, ({**p, "max_entries": me} if me else dict(p))
PROTECTED_ON = "2026-11-28T14:49:29+08:00"

RULE_VERSIONS = [
    ("2026-11-08T00:03:52+08:00", "共識升級 f8482a5",
     {"alpha-orb": dict(_ALPHA_V1, **_PRE_ALPHA), "sigma-vwap": dict(_SIGMA_V1, **_PRE_SIGMA),
      "nova-nightorb": dict(_NOVA_V1, **_PRE_NOVA), "nova-us": dict(_NOVA_V1, be_r=1.75, **_PRE_NOVA),
      "omega-swing": dict(max_ext_atr=None, max_sl_pts=None)}),
    ("2026-11-10T13:48:12+08:00", "Sigma 高波動時段 c748809",
     {"alpha-orb": dict(_ALPHA_V1, **_PRE_ALPHA),
      "sigma-vwap": dict(_SIGMA_V1, hours=("day_open", "night_open", "night_pre_us", "us_open"),
                         bonus_hours=("day_open", "night_pre_us"), bonus_min_atr=35.0, **_PRE_SIGMA),
      "nova-nightorb": dict(_NOVA_V1, **_PRE_NOVA), "nova-us": dict(_NOVA_V1, be_r=1.75, **_PRE_NOVA),
      "omega-swing": dict(max_ext_atr=None, max_sl_pts=None)}),
    ("2026-11-11T13:46:42+08:00", "Sigma 方案3＋Omega 乖離/停損上限 95a2d13",
     {"alpha-orb": _PRE_ALPHA, "sigma-vwap": _PRE_SIGMA, "nova-nightorb": dict(_NOVA_V3, **_PRE_NOVA),
      "nova-us": dict(_NOVA_V3, **_PRE_NOVA), "omega-swing": _OMEGA_CAP}),
    ("2026-11-12T13:47:05+08:00", "Nova B+C 485129c",
     {"alpha-orb": _PRE_ALPHA, "sigma-vwap": _PRE_SIGMA, "nova-nightorb": _PRE_NOVA, "nova-us": _PRE_NOVA,
      "omega-swing": _OMEGA_CAP}),
    ("2026-11-18T13:46:55+08:00", "A2/A+B/A 夜盤盤勢過濾＋Alpha 停損上限 160", {"omega-swing": _OMEGA_CAP}),
    (PROTECTED_ON, "受保護出場不算停損上線", {"omega-swing": _OMEGA_CAP}),
    (OMEGA_NOCAP_ON, "使用者 12/10：Omega 拿掉 1,200 點停損上限", {}),
    # If an AI is ever switched to the 10/16 version live, add (LEGACY_ON, label, {ai: "legacy"}) here: replay then
    # simulates it with legacy_live() and keeps weekly parameters out of it (nova-us stays current).
]


PARAM_HISTORY = ROOT / "data" / "param_versions.json"  # Weekly automatic parameter switches (weekly.py).


def record_param_switch(ai: str, params: dict, ts: str | None = None, path=None) -> None:
  """Called by the weekly job whenever it switches an AI's trained parameters, so the replay's "當時規則"
  uses each period's real parameters instead of back-filling the newest ones."""
  f = path or PARAM_HISTORY
  hist = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
  hist.append({"ts": ts or datetime.now(TPE).isoformat(timespec="seconds"), "ai": ai, "params": params})
  f.write_text(json.dumps(hist, ensure_ascii=False, indent=2), encoding="utf-8")


def param_history(path=None) -> list[tuple[str, str, dict]]:
  """[(ts, ai, params)] sorted: the parameters live at the 11/18 switch (shadows.OLD_PARAMS) + weekly switches."""
  from .shadows import OLD_PARAMS, SWITCH_TS
  out = [(SWITCH_TS, ai, dict(OLD_PARAMS[ai])) for ai in ("alpha-orb", "sigma-vwap", "nova-nightorb")]
  f = path or PARAM_HISTORY
  if f.exists():
    out += [(h["ts"], h["ai"], h["params"]) for h in json.loads(f.read_text(encoding="utf-8"))]
  return sorted(out, key=lambda t: t[0])


def rule_periods(since: datetime, path=None) -> list[tuple[datetime, datetime | None, str, dict | None]]:
  """[(start, end, label, overrides)] covering since..now; overrides None = legacy specs. Periods after the
  11/18 switch are split at every weekly parameter switch and carry the parameters live in that period."""
  static = _static_periods(since)
  hist = param_history(path)
  cuts = sorted({datetime.fromisoformat(ts) for ts, _ai, _p in hist})
  out = []
  for a, b, lab, ov in static:
    bounds = [a] + [c for c in cuts if a < c and (b is None or c < b)] + [b]
    for k in range(len(bounds) - 1):
      sa, sb = bounds[k], bounds[k + 1]
      o = ov
      live = {}
      for ts, ai, prm in hist:
        if datetime.fromisoformat(ts) <= sa:
          live[ai] = prm
      if o is not None and live:
        o = {key: (dict(val) if isinstance(val, dict) else val) for key, val in o.items()}
        for ai, prm in live.items():
          for tgt in ((ai, "nova-us") if ai == "nova-nightorb" else (ai,)):
            if o.get(tgt) != "legacy":  # The 10/16 version is frozen: weekly parameters do not apply.
              o[tgt] = {**o.get(tgt, {}), **prm}
      out.append((sa, sb, lab if k == 0 else f"{lab}＋參數 {sa:%m/%d}", o))
  return out


def _static_periods(since: datetime) -> list[tuple[datetime, datetime | None, str, dict | None]]:
  out = []
  start, label, ov = since, "升級前（舊規則）", None
  for ts_iso, lab, o in RULE_VERSIONS:
    ts = datetime.fromisoformat(ts_iso)
    if ts <= since:
      label, ov = lab, o
      continue
    out.append((start, ts, label, ov))
    start, label, ov = ts, lab, o
  out.append((start, None, label, ov))
  return out


def _match(live: list[dict], sim: list[dict], match_min: int = MATCH_MIN) -> tuple[list, list, list]:
  both, used = [], set()
  live_only = []
  for lt in live:
    hit = None
    for j, st in enumerate(sim):
      if j in used or st["side"] != lt["side"]:
        continue
      if abs((st["entry"] - lt["entry"]).total_seconds()) <= match_min * 60:
        hit = j
        break
    if hit is None:
      live_only.append(lt)
    else:
      used.add(hit)
      both.append((lt, sim[hit]))
  sim_only = [st for j, st in enumerate(sim) if j not in used]
  return both, live_only, sim_only


SKIP_SINCE = "2026-11-28T10:37:49+08:00"  # SKIP log went live (engine restart; updated to the actual time).


def skip_reason(led, ai: str, entry: datetime, match_min: int = MATCH_MIN, before_min: int = 70) -> str | None:
  """Why the live engine did not take a backtest trade, from the SKIP log: a raw signal near the entry that was
  blocked (or ordered but not filled), else the engine-wide or AI pause in force at that time, else no raw signal."""
  if entry.isoformat() < SKIP_SINCE:
    return None
  lo = (entry - timedelta(minutes=before_min)).isoformat(timespec="seconds")
  hi = (entry + timedelta(minutes=match_min)).isoformat(timespec="seconds")
  at = entry.isoformat(timespec="seconds")
  sig = led.rows("SELECT message FROM events WHERE ai=? AND level='SKIP' AND message LIKE '🔎%' AND ts>=? AND ts<=? "
                 "ORDER BY id DESC LIMIT 1", (ai, lo, hi))
  if sig:
    return sig[0]["message"]
  skipped = led.rows("SELECT message FROM events WHERE ai IS NULL AND level='SKIP' AND message LIKE '⏭%' AND ts>=? "
                     "AND ts<=? ORDER BY id DESC LIMIT 1", (lo, hi))
  if skipped:
    return skipped[0]["message"]
  for who in (None, ai):  # engine-wide pause first, then this AI's
    g = led.rows("SELECT message FROM events WHERE " + ("ai IS NULL" if who is None else "ai=?") +
                 " AND level='SKIP' AND (message LIKE '⏸%' OR message LIKE '▶%') AND ts<=? ORDER BY id DESC LIMIT 1",
                 (at,) if who is None else (who, at))
    if g and g[0]["message"].startswith("⏸"):
      return g[0]["message"]
  return "實盤沒有產生原始訊號（K 棒或計算與回測不同）"


def _fmt(t: dict) -> dict:
  d = {"entry": t["entry"].strftime("%m/%d %H:%M"), "side": t["side"], "pnl": round(t["pnl"]), "kind": t["kind"]}
  if t.get("note"):
    d["note"] = t["note"]
  if t.get("why"):
    d["why"] = t["why"]
  return d


EVAL_START = "2026-10-19T08:45:00+08:00"  # Evaluation period start (Monday day session).


def run_replay(cfg: dict, since: str = EVAL_START) -> dict:
  from . import wfo
  from .swing import simulate_swing
  t0 = datetime.fromisoformat(since)
  allsess = wfo.load_sessions(cfg)
  live_sessions = [s for s in allsess if s.bars and s.bars[0].end >= t0]
  ledger = Ledger(cfg["db_path"])
  shadow = Ledger(str(ROOT / "data" / "shadow.db")) if (ROOT / "data" / "shadow.db").exists() else None
  try:
    c_pre = dict(cfg, max_entries_per_session=999, enforce_daily_loss=False, protected_not_stop=False)
    c_post = dict(cfg)
    out = {"generated_at": datetime.now(TPE).isoformat(timespec="seconds"), "since": t0.strftime("%m/%d %H:%M"),
           "sessions": len(live_sessions), "ais": []}
    names = {}
    from .strategies import build_strategies
    for s in build_strategies():
      names[s.id] = s.name
    names["nova-us"] = "Nova 美股開盤（影子）"

    eq_rows = ledger.rows("SELECT DISTINCT substr(ts, 1, 16) m FROM equity WHERE ts>=? ORDER BY m", (since,))
    eq_times = []
    for r in eq_rows:
      try:
        dt = datetime.fromisoformat(r["m"] + ":00")
        eq_times.append(dt if dt.tzinfo else dt.replace(tzinfo=TPE))
      except Exception:
        pass

    def is_offline(ts: datetime) -> bool:
      if not eq_times:
        return False
      import bisect
      idx = bisect.bisect_left(eq_times, ts)
      candidates = []
      if idx < len(eq_times):
        candidates.append(abs((eq_times[idx] - ts).total_seconds()))
      if idx > 0:
        candidates.append(abs((eq_times[idx - 1] - ts).total_seconds()))
      return min(candidates) > 600 if candidates else False

    def live_trades(ai: str) -> list[dict]:
      rows = ledger.rows("SELECT * FROM trades WHERE ai=? AND entry_ts>=? ORDER BY id", (ai, since))
      if ai == "nova-us" and shadow is not None:  # Front-stage until 10/22, a background shadow since then.
        rows += shadow.rows("SELECT * FROM trades WHERE ai=? AND entry_ts>=? ORDER BY id", (ai, since))
      return [{"entry": datetime.fromisoformat(r["entry_ts"]), "side": r["side"], "pnl": r["pnl_twd"],
               "kind": r["exit_kind"]} for r in rows]

    pre_specs = sim_specs(legacy=True)
    post_specs = sim_specs(legacy=False)
    periods = rule_periods(t0)
    out["rule_versions"] = [{"from": a.strftime("%m/%d %H:%M"), "to": b.strftime("%m/%d %H:%M") if b else "now",
                             "label": lab} for a, b, lab, _ov in periods]

    def in_period(s, a, b) -> bool:
      return s.bars[0].end >= a and (b is None or s.bars[0].end < b)

    for ai, (sim_ai, p_post) in post_specs.items():
      _, p_pre = pre_specs[ai]
      # 回測（當時規則）: each period is replayed with the rules that were live in it (fair comparison).
      logs = []
      for a, b, _lab, ov in periods:
        sess = [s for s in live_sessions if in_period(s, a, b)]
        if not sess:
          continue
        if ov is None:
          logs += wfo.simulate(c_pre, sim_ai, p_pre, sess, record=True).get("log", [])
        elif ov.get(ai) == "legacy":  # nova-us is never "legacy": its shadow is built from the current Nova.
          c_l, _sa, p_l = legacy_live(c_post, ai)
          logs += wfo.simulate(c_l, sim_ai, p_l, sess, record=True).get("log", [])
        else:
          prot = bool(c_post.get("protected_not_stop")) and a.isoformat() >= PROTECTED_ON
          c_per = dict(c_post, protected_not_stop=prot)
          logs += wfo.simulate(c_per, sim_ai, {**p_post, **ov.get(ai, {})}, sess, record=True).get("log", [])
      sim = [{"entry": e, "side": side, "pnl": net, "kind": kind} for e, _x, side, net, kind in logs if e and e >= t0]
      # 回測（現行規則·事後套用）: today's rules over the whole period, including rules written after the losses.
      r_now = wfo.simulate(c_post, sim_ai, p_post, live_sessions, record=True) if live_sessions else {"log": []}
      sim_now = [t for t in r_now.get("log", []) if t[0] and t[0] >= t0]
      lt = live_trades(ai)
      both, lo, so = _match(lt, sim)
      for st in so:
        if is_offline(st["entry"]):
          st["note"] = "engine_offline"
        else:
          st["why"] = skip_reason(shadow if ai == "nova-us" and shadow else ledger, ai, st["entry"])
      open_p = (shadow if ai == "nova-us" and shadow else ledger).get_state(f"pos:{ai}")
      out["ais"].append({"id": ai, "name": names.get(ai, ai), "live_n": len(lt), "sim_n": len(sim),
                         "sim_now_n": len(sim_now), "sim_now_pnl": round(sum(t[3] for t in sim_now)),
                         "live_pnl": round(sum(t["pnl"] for t in lt)), "sim_pnl": round(sum(t["pnl"] for t in sim)),
                         "matched": len(both), "live_only": [_fmt(t) for t in lo], "sim_only": [_fmt(t) for t in so],
                         "open_live": {"side": open_p["side"], "entry_price": open_p["entry_price"],
                                       "entry_ts": open_p["entry_ts"][5:16].replace("T", " ")} if open_p else None,
                         "pairs": [{"live": _fmt(a), "sim": _fmt(b)} for a, b in both]})

    # Omega (swing, multi-day): needs the EMA60 history, so replay the year of K-bars plus the live bars.
    try:
      # 當時規則: legacy rules until the first version, then each version's rules (positions carry over).
      sched = [(a, OMEGA_LEGACY if ov is None or ov.get("omega-swing") == "legacy"
                else {**OMEGA_NOW, **ov.get("omega-swing", {})})
               for a, _b, _lab, ov in periods]
      rs = simulate_swing(c_post, OMEGA_LEGACY, allsess, record=True, schedule=sched)
      sim = [{"entry": e, "side": side, "pnl": net, "kind": why} for e, _x, side, _ep, _xp, net, why in rs["log"]
             if e >= t0]
      rs_now = simulate_swing(c_post, OMEGA_NOW, allsess, record=True)  # 現行規則·事後套用
      sim_now = [t for t in rs_now["log"] if t[0] >= t0]
      lt = live_trades("omega-swing")
      both, lo, so = _match(lt, sim, match_min=60)
      for st in so:
        if is_offline(st["entry"]):
          st["note"] = "engine_offline"
        else:
          st["why"] = skip_reason(ledger, "omega-swing", st["entry"], match_min=60)
      open_p = ledger.get_state("pos:omega-swing")
      open_s = rs.get("open_pos")
      out["ais"].append({"id": "omega-swing", "name": names.get("omega-swing", "Omega"), "live_n": len(lt),
                         "sim_n": len(sim), "live_pnl": round(sum(t["pnl"] for t in lt)),
                         "sim_pnl": round(sum(t["pnl"] for t in sim)), "matched": len(both),
                         "sim_now_n": len(sim_now), "sim_now_pnl": round(sum(t[5] for t in sim_now)),
                         "live_only": [_fmt(t) for t in lo], "sim_only": [_fmt(t) for t in so],
                         "open_live": {"side": open_p["side"], "entry_price": open_p["entry_price"],
                                       "entry_ts": open_p["entry_ts"][5:16].replace("T", " ")} if open_p else None,
                         "open_sim": {"side": open_s["side"], "entry_price": open_s["entry"],
                                      "entry_ts": open_s["ts"].strftime("%m/%d %H:%M")} if open_s else None,
                         "pairs": [{"live": _fmt(a), "sim": _fmt(b)} for a, b in both]})
    except Exception as exc:  # The swing replay is best-effort.
      out["omega_error"] = str(exc)

    REPORT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return out
  finally:
    ledger.conn.close()
    if shadow is not None:
      shadow.conn.close()


def summary_lines(rep: dict) -> list[str]:
  lines = ["🔁 回測 vs 即時（同一段行情重跑回測，NT$）", "AI｜即時｜回測（當時規則）｜回測（現行規則·事後套用）"]
  for a in rep["ais"]:
    now = f"{a['sim_now_pnl']:+,}" if "sim_now_pnl" in a else "–"
    lines.append(f"{a['name'].split(' ')[0]}{' 美股' if a['id'] == 'nova-us' else ''}｜{a['live_pnl']:+,}"
                 f"｜{a['sim_pnl']:+,}｜{now}")
  lines.append("說明：「當時規則」= 每一盤用當時實際在跑的規則重跑，跟即時比才公平；"
               "「現行規則」= 把今天的規則（含看過虧損才加的）套回整段，屬事後諸葛，只供參考、不代表預期。")
  return lines
