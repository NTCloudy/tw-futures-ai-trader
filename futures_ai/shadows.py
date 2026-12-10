"""Background "shadow" variants: extra paper traders with different parameters, fed the same live
quotes, recorded in a separate ledger (data/shadow.db) and never shown on the dashboard. They
multiply the amount of real-time experience; the weekly job ranks them for promotion."""

from __future__ import annotations

import copy

from .brokers import LocalPaperBroker
from .config import ROOT
from .ledger import Ledger
from .strategies import NightOpenBreakout
from .trader import AiTrader

VARIANTS: list = []


def shadow_ledger() -> Ledger:
  return Ledger(str(ROOT / "data" / "shadow.db"))


TWIN_TP_MULT = 1.0  # "停利縮小對照組": same strategy, take-profit = 1.0x stop.


def build_tp_twins(cfg: dict, ledger: Ledger) -> list[AiTrader]:
  """One twin per live AI: identical rules/params, only the take-profit is shrunk to 1x the stop."""
  from .strategies import build_strategies
  out = []
  for s in build_strategies():
    if getattr(s, "fixed_bracket", False) or getattr(s, "hidden", False):
      continue  # Fixed-point brackets have no take-profit multiple to shrink.
    s.base_id, s.id, s.name = s.id, f"tp1-{s.id}", f"{s.name}（停利 {TWIN_TP_MULT:g} 倍）"
    s.tp_mult = TWIN_TP_MULT
    out.append(AiTrader(cfg, s, LocalPaperBroker(cfg), ledger))
  return out


ALLDAY_IDS = ("alpha-orb", "sigma-vwap", "nova-nightorb")  # All-day / full-night control twins.


def build_allday_twins(cfg: dict, ledger: Ledger) -> list[AiTrader]:
  """不限時段對照組: Alpha / Sigma / Nova with identical rules and parameters, but no time-of-day skip."""
  from datetime import datetime
  from .calendar import TPE
  from .strategies import build_strategies
  if not ledger.get_state("allday_since"):
    ledger.set_state("allday_since", datetime.now(TPE).isoformat(timespec="seconds"))
  out = []
  for s in build_strategies():
    if s.id not in ALLDAY_IDS:
      continue
    s.base_id, s.id, s.name = s.id, f"allday-{s.id}", f"{s.name}（不限時段）"
    s.hours = None
    s.bonus_hours = None
    s.day_min_atr = None
    s.skip_window = None
    s.dst_skip = None
    out.append(AiTrader(cfg, s, LocalPaperBroker(cfg), ledger))
  return out


# ---- Previous live version ("old-" shadows), user decision 2026-11-18 ----
# Live switched to plan A2 (Alpha stop cap 160), A+B (Sigma night filter + sl_atr 2.5/3.0 in the weekly grid) and
# A (Nova night filter). The version that was live until then keeps running as a shadow with its parameters frozen
# as they were at the switch, so the new live version can be compared forward on the same quotes.
SWITCH_TS = "2026-11-18T13:46:55+08:00"  # Engine restart that put the new version live.
OLD_PARAMS = {
    "alpha-orb": {"range_bars": 3, "sl_frac": 0.75, "tp_mult": 3.0},
    "sigma-vwap": {"pull_atr": 0.5, "sl_atr": 2.0, "tp_mult": 4.0, "trail_atr": None},
    "nova-nightorb": {"range_min": 30, "window": 600, "sl_frac": 1.0, "tp_mult": 3.0},
    "lessons": {"alpha-orb": {"rev_cool": 30},
                "sigma-vwap": {"min_er": 0.3, "max_vwap_pts": 200, "rev_cool": 30, "max_sl": 2}},
}
OLD_IDS = ("alpha-orb", "sigma-vwap", "nova-nightorb")
# Red light (weekly report): rolling live loss over the last 20 trading days (new version only) beyond the
# one-year backtest max drawdown of the new version -> "🔴 建議停用、交給使用者決定".
RED_DD = {"alpha-orb": 8622, "sigma-vwap": 18036, "nova-nightorb": 12352}
# 10/16 version (live again since 2026-12-03): one-year backtest max drawdown 12/2025 ~ 10/15, simulated with the
# live conditions (replay.legacy_live: entry caps and daily loss limit on).
RED_DD_LEGACY = {"alpha-orb": 8764, "sigma-vwap": 17322, "nova-nightorb": 15054}
RED_DAYS = 20


def old_strategies() -> list:
  """The live Alpha / Sigma / Nova exactly as they were before SWITCH_TS (frozen parameters, old rules)."""
  import copy as _copy
  from .strategies import build_strategies
  out = []
  for s in build_strategies(_copy.deepcopy(OLD_PARAMS)):
    if s.id not in OLD_IDS:
      continue
    if s.id == "alpha-orb":
      s.sl_cap = 120
    s.night_eff = None
    out.append(s)
  return out


def build_old_twins(cfg: dict, ledger: Ledger) -> list[AiTrader]:
  out = []
  for s in old_strategies():
    if s.id in legacy_ais(cfg):
      continue  # 2026-12-03: live runs the 10/16 version; the 11/12~11/18 version is no longer compared.
    s.base_id, s.id, s.name = s.id, f"old-{s.id}", f"{s.name}（舊版對照）"
    out.append(AiTrader(cfg, s, LocalPaperBroker(cfg), ledger))
  return out


def version_compare_lines(live: Ledger, shadow: Ledger | None = None, now=None, skip=()) -> list[str]:
  """Weekly report: new live version vs the previous version (old- shadows) since SWITCH_TS."""
  from datetime import datetime
  from .calendar import TPE
  now = now or datetime.now(TPE)
  if now < datetime.fromisoformat(SWITCH_TS):
    return []
  sh = shadow or shadow_ledger()
  ids = [ai for ai in OLD_IDS if ai not in skip]
  if not ids:
    return []
  out = ["", f"🆚 新版實盤 vs 舊版影子（{SWITCH_TS[5:10].replace('-', '/')} 起，同一段行情）", "AI｜新版（實盤）｜舊版（影子）"]
  for ai in ids:
    a = live.rows("SELECT pnl_twd FROM trades WHERE ai=? AND entry_ts>=?", (ai, SWITCH_TS))
    b = sh.rows("SELECT pnl_twd FROM trades WHERE ai=? AND entry_ts>=?", (f"old-{ai}", SWITCH_TS))
    out.append(f"{ai.split('-')[0].capitalize()}｜{sum(r['pnl_twd'] for r in a):+,.0f}（{len(a)} 筆）"
               f"｜{sum(r['pnl_twd'] for r in b):+,.0f}（{len(b)} 筆）")
  out.append("註：舊版影子的參數與經驗規則凍結在改版當時；之後新版若再換參數或採用新經驗規則，兩者差異就不只 A/A2/B。"
             "不限時段版與 Nova 美股開盤影子自 11/18 起也跟著換成新規則，它們的前後比較在 11/18 斷開。")
  return out


def red_light_lines(live: Ledger, now=None, expect_hist: list | None = None, legacy=()) -> list[str]:
  """Weekly report: agreed stop criteria for the new version: rolling 20 trading days vs backtest max DD, or the
  out-of-sample expectation negative in the last two weekly reports (expect_hist: [{ai: per-20-days}, ...])."""
  from datetime import datetime, timedelta
  from .calendar import TPE, is_business_day
  now = now or datetime.now(TPE)
  d, days = now.date(), []
  while len(days) < RED_DAYS:
    if is_business_day(d):
      days.append(d)
    d -= timedelta(days=1)
  since = max(SWITCH_TS, days[-1].isoformat())
  out = ["", f"🚦 停用紅燈（新版實盤近 {RED_DAYS} 個交易日虧損超過一年回測最大回落 → 建議停用、交給你決定）"]
  for ai in OLD_IDS:
    from .strategies import LEGACY_ON
    leg = ai in legacy  # 10/16 version live: its own one-year drawdown, counted from the switch.
    red = RED_DD_LEGACY[ai] if leg else RED_DD[ai]
    rs = live.rows("SELECT pnl_twd FROM trades WHERE ai=? AND entry_ts>=?", (ai, max(since, LEGACY_ON) if leg else since))
    tot = sum(r["pnl_twd"] for r in rs)
    last2 = [h.get(ai) for h in (expect_hist or [])[-2:]]
    neg2 = not leg and len(last2) == 2 and all(v is not None and v < 0 for v in last2)
    why = []
    if tot <= -red:
      why.append("虧損超過紅線")
    if neg2:
      why.append("連續 2 週樣本外預期為負")
    flag = f"🔴 建議停用，請決定（{'、'.join(why)}）" if why else "🟢"
    note = "；10/16 版沒有連續停損上限和夜盤過濾，洗盤夜風險較高" if leg and ai == "nova-nightorb" else ""
    out.append(f"{ai.split('-')[0].capitalize()}{'（10/16 版）' if leg else ''}：{tot:+,.0f}（紅線 −{red:,}{note}）{flag}")
  return out


# ---- Omega early-breakeven shadow (user decision 2026-11-20, not recommended by the backtest) ----
# Same live Omega, but the stop moves to breakeven (+6) once the open profit reaches 0.5 x the initial stop
# (~600 pts) instead of 0.7 x (~840 pts). One-year backtest: wins 49->46, breakeven 8->20, losses 26->20,
# -34k/year, DD 18.6k->25.3k. Paper only. The two versions differ only when a trade's open profit reaches 600-840 pts
# and then turns back (rare), so the comparison runs until BE05_MIN_DIFF trades differ or BE05_DAYS trading days.
BE05_ID = "be05-omega-swing"
BE05_START = "2026-11-20T13:47:19+08:00"  # Engine restart that added the shadow (updated to the actual time).
BE05_DAYS = 40
BE05_MIN_DIFF = 5


def build_be05_omega(cfg: dict, ledger: Ledger) -> list[AiTrader]:
  from .strategies import build_strategies
  s = [x for x in build_strategies() if x.id == "omega-swing"][0]
  s.base_id, s.id, s.name = s.id, BE05_ID, f"{s.name}（提早保本 0.5 影子）"
  s.be_r = 0.5
  return [AiTrader(cfg, s, LocalPaperBroker(cfg), ledger)]


def be05_lines(live: Ledger, shadow: Ledger | None = None, now=None) -> list[str]:
  """Weekly report: live Omega vs the early-breakeven shadow since BE05_START (win / breakeven / loss)."""
  from datetime import datetime
  from .calendar import TPE, is_business_day
  now = now or datetime.now(TPE)
  start = datetime.fromisoformat(BE05_START)
  if now < start:
    return []
  sh = shadow or shadow_ledger()
  d, n_days = start.date(), 0
  while d <= now.date():
    n_days += is_business_day(d)
    d = d.fromordinal(d.toordinal() + 1)

  def row(rows):
    pts = [r["points"] for r in rows]
    w = sum(p > 10 for p in pts); b = sum(-10 <= p <= 10 for p in pts); l = sum(p < -10 for p in pts)
    return f"{sum(r['pnl_twd'] for r in rows):+,.0f}（賺 {w}／打平 {b}／賠 {l}）"
  a = live.rows("SELECT entry_ts, points, pnl_twd FROM trades WHERE ai='omega-swing' AND entry_ts>=?", (BE05_START,))
  b = sh.rows("SELECT entry_ts, points, pnl_twd FROM trades WHERE ai=? AND entry_ts>=?", (BE05_ID, BE05_START))
  # A differing outcome: same entry minute with a different result, or a trade only one side has.
  ka = {r["entry_ts"][:16]: r["points"] for r in a}
  kb = {r["entry_ts"][:16]: r["points"] for r in b}
  n_diff = sum(1 for k in set(ka) | set(kb) if ka.get(k) != kb.get(k))
  # Root differences: same entry minute, different exit. After one, later re-entries may drift apart and be
  # counted in n_diff too, so the decision uses the root count.
  n_root = sum(1 for k in set(ka) & set(kb) if ka[k] != kb[k])
  out = ["", f"🧪 Omega 提早保本影子（{BE05_START[5:10].replace('-', '/')} 起，第 {n_days} 個交易日，"
             f"源頭差異 {n_root}/{BE05_MIN_DIFF} 次、結果不同共 {n_diff} 筆）",
         f"實盤（保本 0.7）：{row(a)}", f"影子（保本 0.5）：{row(b)}",
         "註：兩版只在浮盈 600～840 點後回頭時才不同；只比較起始日之後的新進場單。"]
  if n_root >= BE05_MIN_DIFF or n_days >= BE05_DAYS:
    out.append("→ 比較已足夠（差異滿 5 筆或滿 40 個交易日），請決定是否改用（回測不建議：一年約少賺 34k、回撤較大）")
  elif n_days >= 10 and n_root == 0:
    out.append("→ 已 10 個交易日但兩版尚無差異，繼續觀察")
  return out


# ---- Omega stop cap (user 2026-12-10: removed) ----
# The 1,200-pt trailing-stop cap went live on 11/10 without passing the adoption bar. A forward no-cap shadow ran
# from 11/28; on 2026-12-10 the user chose to remove the cap from live Omega (back to the validated pure 4 x ATR
# trail). The capped version now runs as the cap1200- shadow so the choice stays measurable.
#   legacy-omega-swing  : rules before the 11/08 upgrade (replay.OMEGA_LEGACY: no ER / breakeven / extension / cap)
#   cap1200-omega-swing : live Omega with the old 1,200-pt cap
# Pre-registered (report only, the user decides): once live Omega and the cap shadow each have >= OMEGA_CAP_MIN_N
# trades since OMEGA_NOCAP_ON, or on OMEGA_CAP_END (first one wins), suggest going back to the cap only if it beat
# live by >= max(10% x |live|, 2,000) over the same period, or if live's worst single trade is beyond the user's
# limit (config omega_max_loss_twd, None = no limit check).
LEGACY_OMEGA_ID = "legacy-omega-swing"
CAP_OMEGA_ID = "cap1200-omega-swing"
OMEGA_CAP_START = "2026-11-28T10:31:10+08:00"  # Start of the legacy-omega shadow.
OMEGA_CAP_END = "2027-01-29"
OMEGA_CAP_MIN_N = 10


def build_omega_cap_shadows(cfg: dict, ledger: Ledger) -> list[AiTrader]:
  from .strategies import build_strategies
  out = []
  for sid, label, over in ((LEGACY_OMEGA_ID, "11/08 前舊規則影子",
                            dict(min_er=None, be_r=None, max_ext_atr=None, max_sl_pts=None)),
                           (CAP_OMEGA_ID, "停損上限 1,200 影子", dict(max_sl_pts=1200))):
    if sid == LEGACY_OMEGA_ID and "omega-swing" in legacy_ais(cfg):
      continue  # Omega itself trades the 10/16 version: this shadow would duplicate it (cur-omega instead).
    s = [x for x in build_strategies() if x.id == "omega-swing"][0]
    s.base_id, s.id, s.name = s.id, sid, f"{s.name}（{label}）"
    for k, v in over.items():
      setattr(s, k, v)
    if s.max_sl_pts:
      s.style = s.style.replace("（不設上限）", f"（上限 {s.max_sl_pts:.0f} 點）")
    out.append(AiTrader(cfg, s, LocalPaperBroker(cfg), ledger))
  return out


def omega_cap_lines(live: Ledger, shadow: Ledger | None = None, now=None, max_loss: float | None = None) -> list[str]:
  """Weekly report: live Omega (no cap since 12/10) vs the cap1200 shadow, with the pre-registered rule."""
  from datetime import date, datetime
  from .calendar import TPE
  from .replay import OMEGA_NOCAP_ON
  now = now or datetime.now(TPE)
  if now < datetime.fromisoformat(OMEGA_NOCAP_ON):
    return []
  sh = shadow or shadow_ledger()
  q = "SELECT pnl_twd FROM trades WHERE ai=? AND entry_ts>=?"
  rows = {"live": [r["pnl_twd"] for r in live.rows(q, ("omega-swing", OMEGA_NOCAP_ON))],
          "cap": [r["pnl_twd"] for r in sh.rows(q, (CAP_OMEGA_ID, OMEGA_NOCAP_ON))],
          "legacy": [r["pnl_twd"] for r in sh.rows(q, (LEGACY_OMEGA_ID, OMEGA_NOCAP_ON))]}

  def row(v):
    return f"{sum(v):+,.0f}（{len(v)} 筆，最大單筆虧損 {min(v + [0]):+,.0f}）"
  out = ["", f"🧪 Omega 停損上限（{OMEGA_NOCAP_ON[5:10].replace('-', '/')} 起實盤拿掉上限；"
             f"兩邊各滿 {OMEGA_CAP_MIN_N} 筆或到 {OMEGA_CAP_END[5:].replace('-', '/')} 給你看結果）",
         f"實盤（不設上限）：{row(rows['live'])}", f"上限 1,200 影子：{row(rows['cap'])}",
         f"11/08 前舊規則影子：{row(rows['legacy'])}"]
  done = min(len(rows["live"]), len(rows["cap"])) >= OMEGA_CAP_MIN_N or now.date() >= date.fromisoformat(OMEGA_CAP_END)
  if not done:
    return out
  cur, alt = sum(rows["live"]), sum(rows["cap"])
  need = max(0.10 * abs(cur), 2000)
  worst = min(rows["live"] + [0])
  if max_loss is not None and worst < -abs(max_loss):
    out.append(f"→ 不設上限的最大單筆虧損 {worst:+,.0f} 超過你核准的 {-abs(max_loss):,.0f}：建議改回上限 1,200，請拍板")
  elif alt - cur >= need:
    out.append(f"→ 上限 1,200 影子多賺 {alt - cur:+,.0f}（門檻 {need:,.0f}）：建議改回上限，請拍板")
  else:
    out.append(f"→ 上限 1,200 沒有多賺 {need:,.0f} 以上（差 {alt - cur:+,.0f}），維持不設上限")
  return out


# ---- User 2026-12-03: live AIs back on the 10/16 version; the current version runs as cur- shadows. ----
# Pre-registered: after LEGACY_REVIEW_DAYS trading days the weekly report compares legacy (live) and current
# (shadow) on the same quotes; report only, never an automatic switch (the user decides).
LEGACY_REVIEW_DAYS = 20


def legacy_ais(cfg: dict) -> list[str]:
  return [ai for ai, v in (cfg.get("live_version") or {}).items() if v == "legacy"]


def build_current_twins(cfg: dict, ledger: Ledger) -> list[AiTrader]:
  """cur-<ai>: the current version of every AI that trades the 10/16 version live (keeps weekly learning)."""
  from .strategies import build_strategies
  out = []
  for s in build_strategies():
    if s.id in legacy_ais(cfg):
      s.base_id, s.id, s.name = s.id, f"cur-{s.id}", f"{s.name}（現行版影子）"
      out.append(AiTrader(cfg, s, LocalPaperBroker(cfg), ledger))
  return out


V1016_IDS = ("alpha-orb", "sigma-vwap", "nova-nightorb")  # Omega's 10/16 version is legacy-omega-swing (11/28).


def build_v1016_twins(cfg: dict, ledger: Ledger) -> list[AiTrader]:
  """v1016-<ai>: the 10/16 version of every intraday AI that trades the current version live (user 2026-12-03)."""
  from .strategies import legacy_strategy
  out = []
  for ai in V1016_IDS:
    if ai not in legacy_ais(cfg):
      s = legacy_strategy(ai)
      s.base_id, s.id, s.name = ai, f"v1016-{ai}", f"{s.name}（影子）"
      out.append(AiTrader(cfg, s, LocalPaperBroker(cfg), ledger))
  return out


def legacy_compare_lines(cfg: dict, live: Ledger, shadow: Ledger | None = None, now=None) -> list[str]:
  """Weekly report: current version vs 10/16 version on the same quotes (whichever is live, the other is the
  shadow: v1016-<ai> / legacy-omega-swing, or cur-<ai> if an AI was switched to the 10/16 version)."""
  from datetime import datetime
  from .calendar import TPE, is_business_day
  from .strategies import LEGACY_ON
  now = now or datetime.now(TPE)
  if now < datetime.fromisoformat(LEGACY_ON):
    return []
  sh = shadow or shadow_ledger()
  leg = legacy_ais(cfg)
  d, n_days = datetime.fromisoformat(LEGACY_ON).date(), 0
  while d <= now.date():
    n_days += is_business_day(d)
    d = d.fromordinal(d.toordinal() + 1)

  def row(v):
    w = sum(1 for x in v if x > 0)
    return f"{sum(v):+,.0f}（{len(v)} 筆，勝 {w}）"
  out = ["", f"🔁 現行版 vs 10/16 舊版（同一段行情；{LEGACY_ON[5:10].replace('-', '/')} 起，第 {n_days} 個交易日；"
             f"滿 {LEGACY_REVIEW_DAYS} 個交易日給你看結果，不會自動切換）", "AI｜現行版｜10/16 版"]
  q = "SELECT pnl_twd FROM trades WHERE ai=? AND entry_ts>=?"
  for ai in V1016_IDS + ("omega-swing",):
    if ai in leg:
      cur = [r["pnl_twd"] for r in sh.rows(q, (f"cur-{ai}", LEGACY_ON))]
      old = [r["pnl_twd"] for r in live.rows(q, (ai, LEGACY_ON))]
      tag = "（10/16 版在實盤）"
    else:
      sid = LEGACY_OMEGA_ID if ai == "omega-swing" else f"v1016-{ai}"
      cur = [r["pnl_twd"] for r in live.rows(q, (ai, LEGACY_ON))]
      old = [r["pnl_twd"] for r in sh.rows(q, (sid, LEGACY_ON))]
      tag = ""
    out.append(f"{ai.split('-')[0].capitalize()}{tag}｜{row(cur)}｜{row(old)}")
  if n_days >= LEGACY_REVIEW_DAYS:
    out.append(f"→ 已滿 {LEGACY_REVIEW_DAYS} 個交易日：請看每個 AI 要用現行版還是 10/16 版（config live_version）")
  return out


# ---- Observation-only shadows (user + v2, 2026-12-03) ----
# Night filter with the median of the previous 5 nights instead of the mean (one event night cannot unlock it).
# NOT validated: one-year backtest H1 / H2 both worse by about 5-14k for Sigma and Nova; better only since 11/08,
# the period that suggested the idea. Shown for the user to judge on forward data; it can only be proposed for live
# after a fresh one-year backtest at that time shows no regression in both halves and bootstrap >= 80%.
OBS_IDS = ("sigma-vwap", "nova-nightorb")
OBS_NOTE = ("只供觀察：這組在一年回測沒有通過（前後半年各退步約 5～14k），20 天結果再好也不會直接上實盤；"
            "要轉正，必須屆時重跑一年回測、前後半年都不退步且 bootstrap ≥ 80%")


def build_obs_twins(cfg: dict, ledger: Ledger) -> list[AiTrader]:
  from .strategies import build_strategies
  out = []
  for s in build_strategies():
    if s.id in OBS_IDS:
      s.base_id, s.id, s.name = s.id, f"obs-{s.id}", f"{s.name}（夜盤過濾用中位數・只供觀察）"
      s.night_mode = "median"
      out.append(AiTrader(cfg, s, LocalPaperBroker(cfg), ledger))
  return out


def obs_lines(live: Ledger, shadow: Ledger | None = None, now=None) -> list[str]:
  from datetime import datetime
  from .calendar import TPE
  from .strategies import LEGACY_ON
  now = now or datetime.now(TPE)
  if now < datetime.fromisoformat(LEGACY_ON):
    return []
  sh = shadow or shadow_ledger()
  q = "SELECT pnl_twd FROM trades WHERE ai=? AND entry_ts>=?"
  out = ["", f"👀 觀察影子：夜盤過濾用中位數（{LEGACY_ON[5:10].replace('-', '/')} 起）", OBS_NOTE, "AI｜實盤｜觀察影子"]
  for ai in OBS_IDS:
    a = [r["pnl_twd"] for r in live.rows(q, (ai, LEGACY_ON))]
    b = [r["pnl_twd"] for r in sh.rows(q, (f"obs-{ai}", LEGACY_ON))]
    out.append(f"{ai.split('-')[0].capitalize()}｜{sum(a):+,.0f}（{len(a)} 筆）｜{sum(b):+,.0f}（{len(b)} 筆）")
  return out


MDR_ID = "mdr-reversal"
MDR_NOTE = ("只供觀察：改用實盤進場時間後回測只是勉強通過（前半年 +8.3k、後半年 +30.4k），相鄰參數在前半年轉負，"
            "11/08 後 0/4；原本的優勢大多來自開盤 5 分鐘的跳空回補，引擎拿不到。開這個影子是為了看它能不能跟現有投組互補"
            "（一年日損益相關 −0.08）。20 天結果再好也不會直接上實盤；要轉正必須屆時重跑一年回測、相鄰參數也通過、"
            "bootstrap ≥ 80%")


def build_mdr_shadow(cfg: dict, ledger: Ledger) -> list[AiTrader]:
  from .strategies import MultiDayReversal
  return [AiTrader(cfg, MultiDayReversal(), LocalPaperBroker(cfg), ledger)]


def mdr_lines(live: Ledger, shadow: Ledger | None = None, now=None) -> list[str]:
  """Weekly: MDR P&L and, on the days the four live AIs lost money, MDR's total (the complement we watch)."""
  from collections import defaultdict
  from datetime import datetime
  from .calendar import TPE
  from .strategies import LEGACY_ON
  now = now or datetime.now(TPE)
  if now < datetime.fromisoformat(LEGACY_ON):
    return []
  sh = shadow or shadow_ledger()
  m = sh.rows("SELECT exit_ts, pnl_twd, entry_reason FROM trades WHERE ai=? AND entry_ts>=?", (MDR_ID, LEGACY_ON))
  import re
  stops = [int(x.group(1)) for x in (re.search(r"停損停利 (\d+) 點", r["entry_reason"] or "") for r in m) if x]
  p = live.rows("SELECT exit_ts, pnl_twd FROM trades WHERE ai IN ('alpha-orb','sigma-vwap','nova-nightorb',"
                "'omega-swing') AND entry_ts>=?", (LEGACY_ON,))
  pd, md = defaultdict(float), defaultdict(float)
  for r in p:
    pd[r["exit_ts"][:10]] += r["pnl_twd"]
  for r in m:
    md[r["exit_ts"][:10]] += r["pnl_twd"]
  loss = [d for d, v in pd.items() if v < 0]
  return ["", f"👀 觀察影子：MDR 多日反轉（{LEGACY_ON[5:10].replace('-', '/')} 起）", MDR_NOTE,
          f"MDR：{sum(r['pnl_twd'] for r in m):+,.0f}（{len(m)} 筆" +
          (f"，平均每筆停損 {sum(stops) / len(stops):.0f} 點，約 {sum(stops) / len(stops) * 10:,.0f} 元" if stops else "") +
          f"）｜四個 AI 虧錢的 {len(loss)} 天裡，MDR 合計 {sum(md.get(d, 0.0) for d in loss):+,.0f}"]


PROT_IDS = ("alpha-orb", "sigma-vwap", "nova-nightorb")
PROT_START = "2026-11-16T08:45:00+08:00"  # 10-trading-day comparison: 11/16 day session .. 11/27 night session.
PROT_DAYS = 10


def build_protected_twins(cfg: dict, ledger: Ledger) -> list[AiTrader]:
  """受保護出場對照組: the rules that were live when the comparison started (since SWITCH_TS = the old version,
  so the comparison is not disturbed by the 11/18 switch), but protected stop exits (stop at/beyond entry, fill
  within 30 pts) are not counted as stop-losses (max_sl / rev_cool / Sigma stop-block). Compared with the live
  AIs before SWITCH_TS and with the old- shadows after it."""
  out = []
  for s in old_strategies():
    if s.id not in PROT_IDS:
      continue
    s.base_id, s.id, s.name = s.id, f"prot-{s.id}", f"{s.name}（受保護出場不算停損）"
    s.protected_not_stop = True
    out.append(AiTrader(cfg, s, LocalPaperBroker(cfg), ledger))
  return out


def protected_shadow_lines(live: Ledger, shadow: Ledger | None = None, now=None) -> list[str]:
  """Weekly report: live AI vs its prot- twin since PROT_START (same quotes, only the stop classification differs)."""
  from datetime import datetime
  from .calendar import TPE, is_business_day
  now = now or datetime.now(TPE)
  start = datetime.fromisoformat(PROT_START)
  if now < start:
    return []
  sh = shadow or shadow_ledger()
  d, n_days = start.date(), 0
  while d <= now.date():
    n_days += is_business_day(d)
    d = d.fromordinal(d.toordinal() + 1)
  out = ["", f"🧪 受保護出場影子比對（{PROT_START[5:10].replace('-', '/')} 起，第 {min(n_days, PROT_DAYS)}/{PROT_DAYS} 個交易日）",
         "AI｜原版（11/18 改版前＝實盤，之後＝舊版影子）｜影子（受保護出場不算停損）｜受保護出場次數"]
  for ai in PROT_IDS:
    a = live.rows("SELECT pnl_twd FROM trades WHERE ai=? AND entry_ts>=? AND entry_ts<?", (ai, PROT_START, SWITCH_TS))
    a += sh.rows("SELECT pnl_twd FROM trades WHERE ai=? AND entry_ts>=?", (f"old-{ai}", SWITCH_TS))
    b = sh.rows("SELECT pnl_twd FROM trades WHERE ai=? AND entry_ts>=?", (f"prot-{ai}", PROT_START))
    n_prot = sum(1 for t in (sh.get_state(f"protected_exits:prot-{ai}") or []) if t >= PROT_START)
    out.append(f"{ai.split('-')[0].capitalize()}｜{sum(r['pnl_twd'] for r in a):+,.0f}（{len(a)} 筆）"
               f"｜{sum(r['pnl_twd'] for r in b):+,.0f}（{len(b)} 筆）｜{n_prot}")
  kills = live.rows("SELECT COUNT(*) n FROM events WHERE level='KILL' AND ts>=?", (PROT_START,))[0]["n"]
  if kills:  # Shadows keep trading during an emergency stop, so that period is not a fair comparison.
    out.append(f"⚠️ 期間曾啟動緊急停止 {kills} 次（實盤停單、影子照跑），該段比較不公平，判讀時請扣除")
  if n_days >= PROT_DAYS:
    out.append("→ 已滿 10 個交易日，請決定是否把「受保護出場不算停損」正式上線（config protected_not_stop）；"
               "注意：這是在改版前的規則上比出來的，上線前需在新版規則上再回測確認")
  return out


def build_nova_us_shadow(cfg: dict, ledger: Ledger) -> list[AiTrader]:
  """Nova US (entries only in the first hour after the US cash open) as a background shadow."""
  from .strategies import build_nova_us
  s = build_nova_us()
  s.base_id = "nova-nightorb"
  return [AiTrader(cfg, s, LocalPaperBroker(cfg), ledger)]


NODAY_SIGMA_ID = "noday-sigma-vwap"
# Updated to the actual engine restart timestamp when deployed (see DECISIONS.md 1.2).
NODAY_SIGMA_ON = "2026-12-11T08:45:00+08:00"


def build_noday_sigma_shadow(cfg: dict, ledger: Ledger) -> list[AiTrader]:
  """C2 observation shadow: live Sigma rules/params without day_open / day sessions."""
  from datetime import datetime
  from .calendar import TPE
  from .strategies import build_strategies
  if not ledger.get_state("noday_sigma_since"):
    ledger.set_state("noday_sigma_since", datetime.now(TPE).isoformat(timespec="seconds"))
  out = []
  for s in build_strategies():
    if s.id != "sigma-vwap":
      continue
    s.base_id, s.id, s.name = s.id, NODAY_SIGMA_ID, f"{s.name}（無日盤觀察）"
    s.hours = ("night_open", "night_pre_us", "us_open")
    s.bonus_hours = ("night_pre_us",)
    s.day_min_atr = None
    out.append(AiTrader(cfg, s, LocalPaperBroker(cfg), ledger))
  return out


def _trade_stats(rows) -> tuple[float, int, int, float, float]:
  """Returns (total_pnl, n, wins, max_dd, worst_trade)."""
  eq = peak = dd = worst = 0.0
  wins = 0
  for r in rows:
    v = float(r["pnl_twd"])
    eq += v
    if v > 0:
      wins += 1
    if v < worst:
      worst = v
    if eq > peak:
      peak = eq
    if peak - eq > dd:
      dd = peak - eq
  return eq, len(rows), wins, dd, worst


def noday_sigma_lines(live: Ledger, shadow: Ledger | None = None, now=None) -> list[str]:
  """Weekly report: observation-only comparison of live Sigma vs noday-sigma-vwap (C2)."""
  from datetime import datetime
  from .calendar import TPE
  now = now or datetime.now(TPE)
  sh = shadow or shadow_ledger()
  since = sh.get_state("noday_sigma_since") or NODAY_SIGMA_ON
  if now < datetime.fromisoformat(since):
    return []
  a = live.rows("SELECT pnl_twd FROM trades WHERE ai='sigma-vwap' AND entry_ts>=? ORDER BY id", (since,))
  b = sh.rows("SELECT pnl_twd FROM trades WHERE ai=? AND entry_ts>=? ORDER BY id", (NODAY_SIGMA_ID, since))
  pa, na, wa, dda, wsa = _trade_stats(a)
  pb, nb, wb, ddb, wsb = _trade_stats(b)
  out = [
      "",
      f"👀 觀察影子：Sigma 移除日盤（{since[5:10].replace('-', '/')} 起，只供觀察）",
      f"實盤（含日盤）：{pa:+,.0f}（{na} 筆 {wa} 勝，DD {dda:,.0f}，最大單筆虧 {wsa:,.0f}）",
      f"無日盤影子：{pb:+,.0f}（{nb} 筆 {wb} 勝，DD {ddb:,.0f}，最大單筆虧 {wsb:,.0f}）",
  ]
  if now.date().isoformat() >= "2026-12-31":
    out.append("→ 已達 12/31 判定日：請依 DECISIONS.md 標準（多賺 max(10%,2k)、DD 不變差、TXF 多年日盤正年份<1/2）決定")
  return out


def build_shadows(cfg: dict, ledger: Ledger | None = None) -> list[AiTrader]:
  ledger = ledger or shadow_ledger()
  cfg = copy.deepcopy(cfg)
  cfg["mode"] = "local_paper"
  # prot-* twins ended 2026-11-28: protected_not_stop is live (the old- twins follow the config, so the new vs
  # old comparison stays like for like).
  return (build_allday_twins(cfg, ledger) + build_nova_us_shadow(cfg, ledger) + build_current_twins(cfg, ledger)
          + build_v1016_twins(cfg, ledger) + build_obs_twins(cfg, ledger) + build_mdr_shadow(cfg, ledger)
          + build_noday_sigma_shadow(cfg, ledger) + build_old_twins(cfg, ledger)
          + build_be05_omega(cfg, ledger) + build_omega_cap_shadows(cfg, ledger))
