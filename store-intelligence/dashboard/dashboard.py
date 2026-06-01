"""
Live terminal dashboard — polls the Intelligence API every 5 s and renders
a Rich table showing real-time store metrics.

Usage:
    python dashboard/dashboard.py --api-url http://localhost:8000 \
                                   --store-id STORE_BLR_002

Requires: pip install rich requests
"""
import argparse
import time
from datetime import datetime

import requests
from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich.columns import Columns
from rich.live import Live
from rich.text import Text
from rich import box

API_URL  = "http://localhost:8000"
STORE_ID = "STORE_BLR_002"
REFRESH  = 5  # seconds


def fetch(url: str) -> dict:
    try:
        r = requests.get(url, timeout=6)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        return {"_error": str(e)}


def build_layout(api: str, store: str) -> Table:
    metrics   = fetch(f"{api}/stores/{store}/metrics")
    funnel    = fetch(f"{api}/stores/{store}/funnel")
    anomalies = fetch(f"{api}/stores/{store}/anomalies")
    health    = fetch(f"{api}/health")

    console_width = 110
    now = datetime.now().strftime("%H:%M:%S")

    # ── Top banner ─────────────────────────────────────────────────────
    banner = Panel(
        f"[bold cyan]🏪  Store Intelligence  |  {store}  |  🕒 {now}[/bold cyan]",
        style="on dark_blue",
        box=box.ROUNDED,
    )

    # ── Metrics card ───────────────────────────────────────────────────
    mt = Table(title="📊 Live Metrics", box=box.SIMPLE_HEAD, min_width=40)
    mt.add_column("Metric",  style="bold white")
    mt.add_column("Value",   style="green")

    if "_error" not in metrics:
        mt.add_row("Unique Visitors",  str(metrics.get("unique_visitors", "—")))
        mt.add_row("Conversion Rate",  f"{float(metrics.get('conversion_rate',0))*100:.1f}%")
        mt.add_row("Queue Depth",      str(metrics.get("queue_depth", "—")))
        mt.add_row("Abandonment Rate", f"{float(metrics.get('abandonment_rate',0))*100:.1f}%")
    else:
        mt.add_row("Status", f"[red]{metrics['_error']}[/red]")

    # ── Dwell heatmap ──────────────────────────────────────────────────
    zt = Table(title="🔥 Zone Dwell", box=box.SIMPLE_HEAD, min_width=44)
    zt.add_column("Zone",       style="cyan")
    zt.add_column("Visits",     justify="right")
    zt.add_column("Avg Dwell",  justify="right", style="yellow")

    if "_error" not in metrics:
        for z in metrics.get("avg_dwell_per_zone", []):
            zt.add_row(
                z["zone_id"],
                str(z["visit_count"]),
                f"{z['avg_dwell_ms']/1000:.1f}s",
            )

    # ── Funnel ─────────────────────────────────────────────────────────
    ft = Table(title="🔽 Conversion Funnel", box=box.SIMPLE_HEAD, min_width=50)
    ft.add_column("Stage",       style="bold white")
    ft.add_column("Sessions",    justify="right")
    ft.add_column("Drop-off %",  justify="right", style="red")

    if "_error" not in funnel:
        for s in funnel.get("stages", []):
            drop_str = f"{s['drop_off_pct']:.1f}%" if s["drop_off_pct"] > 0 else "—"
            ft.add_row(s["stage"], str(s["count"]), drop_str)

    # ── Anomalies ──────────────────────────────────────────────────────
    at = Table(title="⚠️  Anomalies", box=box.SIMPLE_HEAD, min_width=60)
    at.add_column("Type",     style="bold")
    at.add_column("Severity", justify="center")
    at.add_column("Description")

    SEV_COLOUR = {"CRITICAL": "red", "WARN": "yellow", "INFO": "blue"}
    if "_error" not in anomalies:
        anoms = anomalies.get("anomalies", [])
        if not anoms:
            at.add_row("—", "—", "[green]All clear[/green]")
        for a in anoms:
            sev   = a.get("severity", "INFO")
            color = SEV_COLOUR.get(sev, "white")
            at.add_row(
                a.get("anomaly_type", ""),
                f"[{color}]{sev}[/{color}]",
                a.get("description", "")[:60],
            )

    # ── Health ─────────────────────────────────────────────────────────
    ht = Table(title="💓 Feed Health", box=box.SIMPLE_HEAD, min_width=44)
    ht.add_column("Store",    style="cyan")
    ht.add_column("Last Event")
    ht.add_column("Lag",      justify="right")
    ht.add_column("Status",   justify="center")

    STATUS_COLOUR = {"OK": "green", "STALE_FEED": "yellow", "NO_DATA": "red"}
    if "_error" not in health:
        for s in health.get("stores", []):
            lag   = f"{s['lag_seconds']:.0f}s" if s.get("lag_seconds") is not None else "—"
            st    = s.get("status", "UNKNOWN")
            color = STATUS_COLOUR.get(st, "white")
            last  = (s.get("last_event_at") or "—")[11:19]   # HH:MM:SS
            ht.add_row(s["store_id"], last, lag, f"[{color}]{st}[/{color}]")

    # Compose final grid
    grid = Table.grid(padding=1)
    grid.add_column()
    grid.add_column()
    grid.add_row(banner, "")
    grid.add_row(mt, zt)
    grid.add_row(ft, at)
    grid.add_row(ht, "")
    return grid


def main():
    p = argparse.ArgumentParser(description="Store Intelligence Terminal Dashboard")
    p.add_argument("--api-url",  default=API_URL)
    p.add_argument("--store-id", default=STORE_ID)
    p.add_argument("--refresh",  type=int, default=REFRESH)
    args = p.parse_args()

    console = Console()
    console.print(f"[bold]Connecting to {args.api_url} …[/bold]")

    with Live(console=console, refresh_per_second=1, screen=True) as live:
        while True:
            try:
                layout = build_layout(args.api_url, args.store_id)
                live.update(layout)
            except KeyboardInterrupt:
                break
            except Exception as e:
                live.update(Panel(f"[red]Dashboard error: {e}[/red]"))
            time.sleep(args.refresh)


if __name__ == "__main__":
    main()
