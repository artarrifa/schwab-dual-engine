#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
monitor/dashboard.py

TUI Rich, proceso separado y solo-lectura. Muestra:

  ┌─────────────────────────────────────────────────────────────┐
  │  PAPER track (unfiltered lab)  |  LIVE track (adjusted)      │
  │  NAV / realized / open / stuck | NAV / realized / open / …  │
  └─────────────────────────────────────────────────────────────┘
  ┌────────── Estrellas del día ──────────┐  ┌── Observation ──┐
  │  ★ WOLF   score 45   pnl $+120        │  │  🚫 WMT (nunca) │
  │  ★ WULF   score 41   pnl $+89         │  │  🚫 O           │
  │  ★ IREN   ...                          │  │  🚫 PATH        │
  └───────────────────────────────────────┘  └─────────────────┘
  ┌───────── Cola de recalibración semanal ──────────┐
  │  DUK, HON, JNJ (obs. 3+ días → domingo se re-calibra)│
  └──────────────────────────────────────────────────┘
  Trades hoy: 240  |  Ajustes runtime: n_levels=3 buy_window=09:30
"""
from __future__ import annotations
import csv
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

from rich.console import Console
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from configs import global_config as G


def read_tail_json(path: Path):
    if not path.exists(): return None
    try: return json.loads(path.read_text())
    except: return None


def read_ledger_summary(path: Path) -> dict:
    if not path.exists():
        return {"trades": 0, "buys": 0, "sells": 0, "pnl": 0.0, "last_trade": ""}
    buys = sells = 0; pnl = 0.0; last = ""
    with open(path) as f:
        for row in csv.DictReader(f):
            last = row.get("iso_utc", "")
            if row["action"] == "BUY": buys += 1
            else:
                sells += 1
                try: pnl += float(row["pnl"])
                except: pass
    return {"trades": buys+sells, "buys": buys, "sells": sells, "pnl": pnl, "last_trade": last}


def build_dual_header():
    ps = read_ledger_summary(G.LEDGER_PAPER_CSV)
    ls = read_ledger_summary(G.LEDGER_LIVE_CSV)
    tsp = read_tail_json(G.TRADING_STATE_PAPER)
    tsl = read_tail_json(G.TRADING_STATE_LIVE)

    def open_count(ts):
        if not ts: return 0
        return sum(len(g.get("open_positions",[])) for g in ts.get("grids",{}).values())

    def nav_of(ts):
        if not ts: return 0.0
        return sum(g.get("cash",0) + sum(p["entry_price"]*p["qty"] for p in g.get("open_positions",[]))
                   for g in ts.get("grids",{}).values())

    t = Table(show_header=True, header_style="bold cyan", expand=True)
    t.add_column("Track", width=8)
    t.add_column("NAV", justify="right")
    t.add_column("Realized", justify="right")
    t.add_column("Ventas", justify="right")
    t.add_column("Compras", justify="right")
    t.add_column("Abiertas", justify="right")
    t.add_column("Última operación", justify="right", overflow="crop")

    t.add_row("PAPER",
              f"${nav_of(tsp):,.2f}",
              f"[green]${ps['pnl']:+,.2f}[/green]" if ps['pnl'] >= 0 else f"[red]${ps['pnl']:+,.2f}[/red]",
              f"{ps['sells']}",
              f"{ps['buys']}",
              f"{open_count(tsp)}",
              ps['last_trade'][:19])
    t.add_row("LIVE",
              f"[bold]${nav_of(tsl):,.2f}[/bold]",
              f"[bold green]${ls['pnl']:+,.2f}[/bold green]" if ls['pnl'] >= 0 else f"[bold red]${ls['pnl']:+,.2f}[/bold red]",
              f"[bold]{ls['sells']}[/bold]",
              f"[bold]{ls['buys']}[/bold]",
              f"[bold]{open_count(tsl)}[/bold]",
              ls['last_trade'][:19])
    return Panel(t, title="[bold]💼 PAPER (lab) vs LIVE (real)[/bold]")


def build_stars_panel():
    portfolio = read_tail_json(G.ACTIVE_PORTFOLIO_JSON)
    if not portfolio:
        return Panel("[dim]sin active_portfolio.json[/dim]", title="⭐ Stars del día")
    stars = portfolio.get("stars", [])
    scores = {t["ticker"]: t.get("score", 0) for t in portfolio.get("tickers", []) if t["tier"] == "STAR"}
    t = Table(show_header=True, header_style="bold yellow", expand=True)
    t.add_column("#", width=3)
    t.add_column("Ticker", width=8)
    t.add_column("Score", justify="right")
    t.add_column("Capital", justify="right")
    for i, tk in enumerate(stars, 1):
        t.add_row(str(i), f"[bold yellow]★ {tk}[/bold yellow]",
                  f"{scores.get(tk, 0):.2f}",
                  f"[green]${G.STAR_CAPITAL:,.0f}[/green]")
    if not stars:
        t.add_row("-", "sin stars", "-", "-")
    return Panel(t, title=f"[bold yellow]⭐ Stars ({len(stars)}) × ${G.STAR_CAPITAL:,.0f}[/bold yellow]")


def build_observation_panel():
    portfolio = read_tail_json(G.ACTIVE_PORTFOLIO_JSON)
    if not portfolio:
        return Panel("[dim]sin active_portfolio.json[/dim]", title="🔍 Observation")
    obs = sorted(portfolio.get("observations", []))
    t = Table(show_header=False, expand=True)
    t.add_column("ticker", overflow="fold")
    if obs:
        for tk in obs:
            t.add_row(f"🚫 {tk}")
    else:
        t.add_row("[dim]sin tickers en observación[/dim]")
    return Panel(t, title=f"[bold red]🔍 Observation ({len(obs)}) → paper only[/bold red]")


def build_normals_panel():
    portfolio = read_tail_json(G.ACTIVE_PORTFOLIO_JSON)
    if not portfolio:
        return Panel("[dim]—[/dim]", title="Normals")
    n_count = portfolio.get("normals_count", 0)
    per_cap = portfolio.get("normal_capital_per_ticker", 0)
    remaining = G.TOTAL_BUDGET - portfolio.get("stars_budget_used", 0)
    return Panel(Text.from_markup(
        f"[bold]{n_count}[/bold] tickers × [green]${per_cap:,.2f}[/green]\n\n"
        f"Budget restante: [cyan]${remaining:,.0f}[/cyan] de ${G.TOTAL_BUDGET:,.0f}"
    ), title="[bold cyan]💰 Normal pool[/bold cyan]")


def build_runtime_panel():
    rc = read_tail_json(G.RUNTIME_CONFIG_JSON)
    if not rc:
        return Panel("[dim]sin runtime_config.json[/dim]", title="⚙️ Runtime")
    lines = []
    lines.append(f"buy_window_start: [yellow]{rc.get('buy_window_start_hhmm','09:30')}[/yellow]")
    lines.append(f"n_levels:         [yellow]{rc.get('n_levels', G.N_LEVELS_DEFAULT)}[/yellow]")
    lines.append(f"extra_cooldown_s: [yellow]{rc.get('extra_cooldown_s', 0)}[/yellow]")
    lines.append("")
    for note in rc.get("notes", []):
        lines.append(f"• {note}")
    triggers = rc.get("triggers_today", {})
    lines.append("")
    lines.append(f"[dim]Triggers: stuck_1h={triggers.get('stuck_pct_first_hour',0)*100:.1f}%  "
                 f"max_open={triggers.get('max_concurrent_open',0)}  vix={triggers.get('vix','—')}[/dim]")
    return Panel(Text.from_markup("\n".join(lines)), title="[bold cyan]⚙️ Runtime hoy[/bold cyan]")


def build_recalib_panel():
    """Tickers en la cola de recalibración semanal."""
    hist_path = G.STATE_DIR / "classifier_history.jsonl"
    if not hist_path.exists():
        return Panel("[dim]sin historial[/dim]", title="🔧 Cola recalibración")
    lines = hist_path.read_text().splitlines()
    if len(lines) < 3:
        return Panel("[dim]necesita 3+ días de historial[/dim]", title="🔧 Cola recalibración")
    # Los observados >=3 días consecutivos
    obs_counts = defaultdict(int)
    for line in lines[-3:]:
        try:
            h = json.loads(line)
            for tk in h.get("observations", []):
                obs_counts[tk] += 1
        except: pass
    persistent_obs = sorted(tk for tk, c in obs_counts.items() if c == 3)
    if persistent_obs:
        content = Text.from_markup(
            "[bold red]" + ", ".join(persistent_obs[:25]) + "[/bold red]\n\n"
            "[dim]Estos tickers llevan 3+ días en OBSERVATION. Domingo 08:00 se "
            "les correrá recalibración completa (batch + salvage con umbrales "
            "extremos).[/dim]"
        )
    else:
        content = Text.from_markup("[dim]cero tickers persistentes en observación[/dim]")
    return Panel(content, title=f"[bold red]🔧 Cola recalibración semanal ({len(persistent_obs)})[/bold red]")


def make_layout():
    layout = Layout()
    layout.split_column(
        Layout(name="header", size=8),
        Layout(name="middle", size=13),
        Layout(name="bottom"),
    )
    layout["middle"].split_row(
        Layout(name="stars"),
        Layout(name="obs"),
    )
    layout["bottom"].split_row(
        Layout(name="normals"),
        Layout(name="runtime"),
        Layout(name="recalib"),
    )
    return layout


def render(layout):
    layout["header"].update(build_dual_header())
    layout["stars"].update(build_stars_panel())
    layout["obs"].update(build_observation_panel())
    layout["normals"].update(build_normals_panel())
    layout["runtime"].update(build_runtime_panel())
    layout["recalib"].update(build_recalib_panel())


def main():
    console = Console()
    layout = make_layout()
    with Live(layout, console=console, refresh_per_second=1, screen=True) as live:
        while True:
            try:
                render(layout)
                time.sleep(2)
            except KeyboardInterrupt:
                break
            except Exception as e:
                console.log(f"error: {e}")
                time.sleep(2)


if __name__ == "__main__":
    main()
