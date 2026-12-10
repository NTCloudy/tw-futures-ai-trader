"""CLI: python3 -m futures_ai <command>."""

from __future__ import annotations

import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .brokers import make_broker
from .config import ROOT, load_config
from .engine import Engine
from .ledger import Ledger
from .publisher import GitPublisher
from .state import build_state
from .strategies import live_strategies
from .trader import AiTrader


def build_traders(cfg: dict, ledger: Ledger) -> list[AiTrader]:
  """Visible AIs use the main ledger; hidden helpers (e.g. Gamma driving Delta) use the shadow ledger."""
  from .shadows import shadow_ledger
  sl = None
  out = []
  strategies = live_strategies(cfg)
  if cfg.get("run_only"):  # e.g. the Mac broker-simulation run: only the AI(s) routed to Sinopac.
    from .strategies import build_nova_us
    strategies = [x for x in strategies + [build_nova_us()] if x.id in cfg["run_only"]]
  for s in strategies:
    if getattr(s, "hidden", False):
      sl = sl or shadow_ledger()
      out.append(AiTrader(cfg, s, make_broker(dict(cfg, mode="local_paper"), s.id), sl))
    else:
      out.append(AiTrader(cfg, s, make_broker(cfg, s.id), ledger))
  return out


def serve(cfg: dict, ledger: Ledger, port: int) -> None:
  web = ROOT / "web"

  class H(BaseHTTPRequestHandler):

    def _send(self, code, body: bytes, ctype: str):
      self.send_response(code)
      self.send_header("Content-Type", ctype)
      self.send_header("Cache-Control", "no-store")
      self.end_headers()
      self.wfile.write(body)

    def do_GET(self):
      if self.path.startswith("/state.json"):
        self._send(200, json.dumps(build_state(cfg, ledger), ensure_ascii=False, default=str).encode(), "application/json")
      elif self.path in ("/", "/index.html"):
        self._send(200, (web / "index.html").read_bytes(), "text/html; charset=utf-8")
      else:
        self._send(404, b"not found", "text/plain")

    def do_POST(self):
      if self.path == "/api/kill":
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        on = bool(body.get("on"))
        ledger.set_state("kill_switch", on)
        ledger.log(f"緊急停止 {'啟動' if on else '解除'}（本機儀表板）", level="KILL" if on else "WARN")
        self._send(200, b'{"ok":true}', "application/json")
      else:
        self._send(404, b"not found", "text/plain")

    def log_message(self, *a):
      pass

  print(f"本機儀表板：http://127.0.0.1:{port}")
  ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()


def restore(cfg: dict, force: bool) -> int:
  import urllib.request
  from pathlib import Path
  db = Path(cfg["db_path"])
  if db.exists() and not force:
    print(f"{db} 已存在，加上 --force 才會覆蓋")
    return 1
  url = f"https://raw.githubusercontent.com/{cfg['publish']['repo']}/{cfg['publish']['branch']}/backup/futures.db"
  db.parent.mkdir(parents=True, exist_ok=True)
  Path(str(db) + "-wal").unlink(missing_ok=True)
  Path(str(db) + "-shm").unlink(missing_ok=True)
  with urllib.request.urlopen(url, timeout=30) as r:
    db.write_bytes(r.read())
  n = Ledger(str(db)).rows("SELECT COUNT(*) n FROM trades")[0]["n"]
  print(f"已還原 {db}（{n} 筆交易，含 AI 學習紀錄）")
  return 0


def main(argv=None) -> int:
  ap = argparse.ArgumentParser(prog="futures_ai", description="TW Futures AI Trader（微台指 AI 自動交易）")
  ap.add_argument("--config")
  sub = ap.add_subparsers(dest="cmd", required=True)
  run = sub.add_parser("run", help="啟動交易引擎（依 config 的 mode）")
  run.add_argument("--publish", action="store_true", help="每分鐘把狀態推到 GitHub live-state 分支")
  sub.add_parser("status", help="印出今日狀態")
  db = sub.add_parser("dashboard", help="本機儀表板")
  db.add_argument("--port", type=int)
  k = sub.add_parser("kill", help="緊急停止：平掉所有部位並停止新單")
  k.add_argument("state", choices=["on", "off"])
  sub.add_parser("sinopac-status", help="查詢永豐模擬帳戶的持倉與今日委託（唯讀）")
  sub.add_parser("sinopac-test", help="永豐模擬環境：登入 + 期貨下單測試（開通正式環境用）")
  pt = sub.add_parser("pretrain", help="背景學習：用期交所過去 N 個交易日的真實逐筆資料預先累積 AI 經驗（不顯示在儀表板）")
  pt.add_argument("--days", type=int, default=20)
  tr = sub.add_parser("train", help="滾動前進測試 + 參數搜尋（練習期挑參數 → 沒看過的考試期驗證）")
  tr.add_argument("--train-days", type=int, default=10)
  tr.add_argument("--test-days", type=int, default=5)
  sub.add_parser("replay", help="回測 vs 即時 對帳：用即時錄下的 K 棒重跑回測，逐筆比對")
  sub.add_parser("weekly", help="每週自動訓練：滾動前進測試、比較參數、影子排名、LINE 報告")
  sub.add_parser("watchdog", help="引擎監控：盤中引擎沒跑／卡住／磁碟不足時 LINE 告警（cron 每 5 分鐘）")
  pr = sub.add_parser("propose", help="手動改規則的關卡：回測＋近期實盤檢查，通過後登記 10 個交易日實戰驗證（不直接上線）")
  pr.add_argument("ai", choices=["alpha-orb", "sigma-vwap", "nova-nightorb"])
  pr.add_argument("rule", help='JSON，例如 \'{"max_vwap_pts": 200}\'')
  ex = sub.add_parser("export-history", help="（Mac 上執行）唯讀下載永豐期貨（TMF/TXF）1 分K 歷史資料，上傳到私人資料庫")
  ex.add_argument("--symbol", choices=["TMF", "TXF"], default="TMF", help="合約代號：TMF（微台）或 TXF（大台，可抓 2020 起）")
  ex.add_argument("--days", type=int, default=365)
  ex.add_argument("--start", default=None, help="起始日 YYYY-MM-DD（有指定時取代 --days）")
  ex.add_argument("--end", default=None, help="結束日 YYYY-MM-DD（預設今天）")
  ex.add_argument("--production", action="store_true", help="改用正式環境行情（API Key 需勾選正式環境＋行情/資料）")
  ex.add_argument("--no-push", action="store_true", help="只存本機，不上傳")
  sub.add_parser("line-setup", help="設定 LINE 通知（Channel access token + 你的 User ID）")
  sub.add_parser("line-test", help="傳一則 LINE 測試訊息")
  rs = sub.add_parser("restore", help="從 GitHub 備份還原交易紀錄與 AI 學習資料（換電腦用）")
  rs.add_argument("--force", action="store_true", help="覆蓋本機現有資料")
  args = ap.parse_args(argv)

  cfg = load_config(args.config)
  if args.cmd == "watchdog":  # Must work even when the DB is unwritable (disk full): no Ledger here.
    from .watchdog import run as run_watchdog
    for m in run_watchdog(cfg):
      print(m)
    return 0
  if args.cmd == "export-history":  # Data-only: never creates traders, brokers or orders.
    from .export_history import export_history
    export_history(args.days, args.production, not args.no_push,
                   symbol=args.symbol, start_date=args.start, end_date=args.end)
    return 0
  if args.cmd == "restore":
    return restore(cfg, args.force)
  if args.cmd in ("line-setup", "line-test"):
    from .notify import load_cred, push, save_cred
    if args.cmd == "line-setup":
      import getpass
      token = getpass.getpass("LINE Channel access token（輸入時不會顯示）：")
      to = input("你的 LINE User ID（U 開頭）：")
      save_cred(token, to)
    cred = load_cred()
    if not cred:
      print("尚未設定，請先執行 line-setup")
      return 1
    push(cred, "【微台 AI】LINE 通知設定成功 ✅ 之後會收到交易摘要、收盤摘要與緊急停止通知。")
    print("已送出測試訊息，請查看 LINE")
    return 0
  ledger = Ledger(cfg["db_path"])
  if args.cmd == "run":
    if args.publish:
      cfg["publish"]["enabled"] = True
    pub = GitPublisher(cfg, ledger) if cfg["publish"]["enabled"] else None
    from .shadows import build_shadows
    Engine(cfg, ledger, build_traders(cfg, ledger), publisher=pub,
           shadows=build_shadows(cfg) if cfg.get("shadows_enabled", True) else []).run_forever()
  elif args.cmd == "status":
    st = build_state(cfg, ledger)
    print(f"{st['mode_label']}｜合約 {st['rollover']['contract']}（結算 {st['rollover']['settlement_date']}）｜最新價 {st['market'].get('last')}")
    for a in st["ais"]:
      pos = a["position"]
      ptxt = f"{'多' if pos['side'] == 'B' else '空'}單 @ {pos['entry_price']:.0f} 停利 {pos['tp']:.0f} 停損 {pos['sl']:.0f}" if pos else "空手"
      print(f"  {a['name']}: 今日 {a['today_pnl']:+,} ｜ 累計 {a['total_pnl']:+,} ｜ 近1h {a['pnl_1h']:+,} ｜ {ptxt}")
    print(f"  合計：今日 {st['combined']['today_pnl']:+,} ｜ 累計 {st['combined']['total_pnl']:+,}")
  elif args.cmd == "dashboard":
    serve(cfg, ledger, args.port or cfg["dashboard_port"])
  elif args.cmd == "kill":
    on = args.state == "on"
    ledger.set_state("kill_switch", on)
    ledger.log(f"緊急停止 {'啟動' if on else '解除'}（CLI）", level="KILL" if on else "WARN")
    print(f"kill_switch = {args.state}")
  elif args.cmd == "replay":
    from .replay import run_replay, summary_lines
    print("\n".join(summary_lines(run_replay(cfg))))
  elif args.cmd == "weekly":
    from .weekly import run_weekly
    run_weekly(cfg)
  elif args.cmd == "propose":
    import json as _json
    from .lessons import propose
    print("\n".join(propose(cfg, args.ai, _json.loads(args.rule))["lines"]))
  elif args.cmd == "train":
    from .wfo import save_report, walk_forward
    rep = walk_forward(cfg, args.train_days, args.test_days)
    print(f"報告：{save_report(rep)}")
  elif args.cmd == "pretrain":
    print("此舊版 1 分K 預訓練工具已停用（請使用 weekly 5 分K 滾動前進訓練與自動驗證機制）。")
    return 0
  elif args.cmd == "sinopac-status":
    from .sinopac_setup import sinopac_status
    return 0 if sinopac_status(cfg) else 1
  elif args.cmd == "sinopac-test":
    from .sinopac_setup import sinopac_test
    return 0 if sinopac_test(cfg) else 1
  return 0


if __name__ == "__main__":
  sys.exit(main())
