#!/usr/bin/env python3
"""Live terminal dashboard (Part E, no-browser variant).

Polls the Intelligence API and redraws a rich layout every 2s. Run it while
`scripts/replay.py --speed N` streams events into the API to watch the metrics
move in real time.

  python dashboard/terminal.py --api http://localhost:8000 --store ST1008
"""
from __future__ import annotations

import argparse
import time
import urllib.request
import json

from rich.console import Console
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

SEV_STYLE = {"INFO": "cyan", "WARN": "yellow", "CRITICAL": "bold red"}


def get(api, path):
    with urllib.request.urlopen(api.rstrip("/") + path, timeout=5) as r:
        return json.loads(r.read())


def render(api, store):
    m = get(api, f"/stores/{store}/metrics")
    f = get(api, f"/stores/{store}/funnel")
    h = get(api, f"/stores/{store}/heatmap")
    a = get(api, f"/stores/{store}/anomalies")

    kpi = Table.expand = True
    kpi = Table(show_header=False, box=None, expand=True)
    kpi.add_row("Unique visitors", f"[bold]{m['unique_visitors']}[/]")
    kpi.add_row("Conversion rate", f"[bold green]{m['conversion_rate']*100:.1f}%[/]")
    kpi.add_row("Converted / baskets", f"{m['converted_visitors']} / {m['total_baskets']}")
    kpi.add_row("GMV", f"₹{m['total_gmv_inr']:,.0f}")
    kpi.add_row("Queue depth", f"{m['current_queue_depth']}")
    kpi.add_row("Abandonment", f"{m['abandonment_rate']*100:.1f}%")
    kpi.add_row("Store", f"{'OPEN' if m['is_open'] else 'CLOSED'} · {m['date']}")

    fun = Table(show_header=True, box=None, expand=True)
    fun.add_column("Stage"); fun.add_column("Sessions", justify="right")
    fun.add_column("Drop", justify="right")
    top = f["stages"][0]["sessions"] or 1
    for s in f["stages"]:
        bar = "█" * int((s["sessions"] / top) * 18)
        drop = f"[red]-{s['drop_off_pct']}%[/]" if s["drop_off_pct"] else ""
        fun.add_row(s["stage"], f"[magenta]{bar}[/] {s['sessions']}", drop)

    heat = Table(show_header=True, box=None, expand=True)
    heat.add_column("Zone"); heat.add_column("Visits", justify="right")
    heat.add_column("Dwell", justify="right"); heat.add_column("Intensity", justify="right")
    for c in h["cells"]:
        heat.add_row(c["zone_id"], str(c["visits"]), f"{c['avg_dwell_s']}s",
                     f"{c['intensity']:.0f}")

    anom = Table(show_header=False, box=None, expand=True)
    if a["anomalies"]:
        for x in a["anomalies"]:
            st = SEV_STYLE.get(x["severity"], "white")
            anom.add_row(f"[{st}]{x['severity']}[/]",
                         f"{x['type']}  [dim]{x['detail']}[/]")
    else:
        anom.add_row("[green]OK[/]", "no active anomalies")

    layout = Layout()
    layout.split_column(Layout(name="top", size=11), Layout(name="bottom"))
    layout["top"].split_row(
        Layout(Panel(kpi, title="KPIs", border_style="blue")),
        Layout(Panel(fun, title="Funnel", border_style="magenta")))
    layout["bottom"].split_row(
        Layout(Panel(heat, title="Zone heatmap", border_style="green")),
        Layout(Panel(anom, title="Anomalies", border_style="yellow")))
    return Panel(layout, title=f"🛍  Store Intelligence — {store}  ({time.strftime('%H:%M:%S')})",
                 border_style="bright_black")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8000")
    ap.add_argument("--store", default="ST1008")
    ap.add_argument("--interval", type=float, default=2.0)
    args = ap.parse_args()
    console = Console()
    with Live(console=console, refresh_per_second=4, screen=True) as live:
        while True:
            try:
                live.update(render(args.api, args.store))
            except Exception as e:
                live.update(Panel(Text(f"API unreachable: {e}", style="red")))
            time.sleep(args.interval)


if __name__ == "__main__":
    main()
