"""Configuration. Broker secrets come from environment variables only."""

from __future__ import annotations

import copy
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

DEFAULTS: dict = {
    # local_paper : real-time TAIFEX quotes + local simulated fills (no account needed)
    # sinopac_sim : 永豐 Shioaji simulation account (simulation=True)
    # sinopac_live: 永豐 Shioaji real account (real money)
    "mode": "local_paper",
    "broker_ai": "nova-nightorb",  # In sinopac modes only this AI routes orders to the broker account.
    "learn_per_trade": False,  # No per-trade parameter changes; strategies change at most once a week.
    "params_frozen_until": "2026-10-31",  # Evaluation period: the weekly job reports but does not switch params.
    "i_understand_real_money": False,
    "product": "TMF",
    "point_value": 10,  # NT$ per index point (微型臺指)
    "tick": 1,
    "initial_margin_twd": 35050,
    "maintenance_margin_twd": 26900,  # TAIFEX 維持保證金 for TMF  # TAIFEX 原始保證金 for TMF; update when TAIFEX changes it.
    "capital_multiple": 1.5,  # Capital per AI = 1.5 x initial margin.
    "qty": 1,
    "max_entries_per_session": 12,
    "max_daily_loss_twd": 10000,
    "enforce_daily_loss": True,  # Daily realized-loss circuit breaker for intraday AIs (blocks new entries).
    "auto_adopt_lessons": True,  # Weekly job adopts validated rules automatically when not frozen.
    "learning_mode": False,
    "commission_per_side_twd": 12,  # 永豐微台電子單優惠價估計；拿到第一張對帳單後請更新。
    "tax_rate": 0.00002,  # 期交稅 十萬分之二 per side
    "paper_slippage_ticks": 1,
    # Backtest stop-fill slippage (points beyond the stop / gapped open) per simulator AI; others default to 1.
    # Rule (agreed with the user 11/14): measured live mean rounded to an integer, only with n >= 30 live stops.
    # Measured 10/19~11/13 (trigger price -> fill): Sigma n=35 mean 4.6 -> 5; Nova n=34 mean 2.4 -> 2. The
    # simulator already fills gapped bars at min(stop, open) and the gap part averaged 0, so these equal the mean.
    # Alpha (n=6, mean 1.2) and Omega (n=8, median 2; two outliers were engine/latency issues, not slippage) stay 1.
    # The monthly report shows the live statistics and flags "建議調整" when n >= 30 and |mean - setting| >= 1.
    "sim_sl_slip_pts": {"sigma-pullback": 5, "anchor-orb": 2},
    # Protected stop exits (stop at/beyond entry, fill within 30 pts) not counted as stop-losses (max_sl, rev_cool,
    # Sigma stop-block, weekly loss tags). On since 2026-11-28 (user: "效益最高就改", v2 agreed): the 10-day shadow
    # comparison was identical (4 protected exits), and on today's rules the one-year backtest does not regress
    # (Sigma +8.7k in both halves, Nova +2.2k, Alpha 0; drawdown unchanged). Switches live, simulator and weekly review.
    "protected_not_stop": True,
    # Omega largest acceptable single-trade loss (user 2026-11-28: 「維持現在」). "same_as_live" = the no-cap shadow
    # can only be proposed if its worst trade over the same period is no worse than live Omega's (1,200-pt cap)
    # worst x 1.1 (at least 12,000 x 1.1). A fixed NT$ amount can be set later for real money.
    "omega_max_loss_twd": "same_as_live",
    # Which version each AI trades: "current" or "legacy" (the 10/16 version, strategies.legacy_strategy); the
    # other version runs as a shadow. User 2026-12-03 (clarified): keep live on the current version and only run
    # the 10/16 version as shadows to see whether it does better. Switch an AI only when it is flat.
    "live_version": {"alpha-orb": "current", "sigma-vwap": "current", "nova-nightorb": "current",
                     "omega-swing": "current"},
    "roll_days_before": 1,
    "trade_night_session": True,
    "no_entry_minutes_before_close": 20,
    "flatten_minutes_before_close": 5,
    "poll_seconds": 3,
    "stale_seconds": 90,
    "sinopac": {
        "api_key_env": "SINOPAC_API_KEY",
        "secret_key_env": "SINOPAC_SECRET_KEY",
        "ca_path": "certs/Sinopac.pfx",
        "ca_password_env": "SINOPAC_CA_PASSWORD",
        "person_id_env": "SINOPAC_PERSON_ID",
        "require_futures_only": True,  # Refuse to start if the API key can see a stock account.
    },
    "control_poll_seconds": 10,
    # digest_minutes 0 = no intraday digests; day report at 13:45, night report next morning.
    "notify": {"line_enabled": True, "digest_minutes": 0, "night_report_time": "08:30",
               # Instant LINE alert on entry signals only (with stop and take-profit). User's choice 11/17: Omega only.
               "alert_ais": ["omega-swing"],
               "alert_windows": {},
               # News on LINE (high-risk spike pushes + headlines in session reports). Off since 2026-11-18 (user:
               # 「股市新聞不要再傳到賴了」); the news radar still runs for the dashboard and the FOMC entry pause.
               "news_line": False},
    "publish": {
        "enabled": False,
        "repo": "NTCloudy/tw-futures-ai-trader",
        "branch": "live-state",
        "interval_seconds": 60,
    },
    "db_path": "data/futures.db",
    # Options used by the Mac broker-simulation run (config/mac_sim.json); defaults keep Cloudtop as is.
    "run_only": None,  # List of AI ids to run (None = all front-stage AIs).
    "control_enabled": True,  # Dashboard / GitHub emergency-stop polling.
    "archive_history": True,  # Nightly TAIFEX tick-file archive.
    "stop_at": None,  # "HH:MM" (evening): flatten every position, cancel orders and exit.
    "console_events": False,  # Print trade / signal events to the terminal.
    "dashboard_port": 8766,
}


def _merge(base: dict, override: dict) -> dict:
  out = copy.deepcopy(base)
  for k, v in override.items():
    out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
  return out


def load_config(path: str | Path | None = None) -> dict:
  path = Path(path) if path else ROOT / "config" / "local.json"
  cfg = copy.deepcopy(DEFAULTS)
  if path.exists():
    cfg = _merge(cfg, json.loads(path.read_text(encoding="utf-8")))
  db = Path(cfg["db_path"])
  cfg["db_path"] = str(db if db.is_absolute() or cfg["db_path"] == ":memory:" else ROOT / db)
  cfg["capital_per_ai_twd"] = round(cfg["initial_margin_twd"] * cfg["capital_multiple"])
  return cfg
