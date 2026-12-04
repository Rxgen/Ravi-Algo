"""
Generates a self-contained HTML visual trade report with TradingView-style SVG candlestick charts
(Reward/Risk zone shading, holding window highlight, Volume pane, VWAP, EMAs, de-overlapped
right-axis price tags, cumulative equity curve, and Entry/SL/Target/Exit markers).
"""

import html
from datetime import datetime


def _resolve_axis_slots(items: list[dict], min_gap: float, top_bound: float, bottom_bound: float) -> list[dict]:
    sorted_items = sorted(items, key=lambda x: x["raw_y"])
    for i, item in enumerate(sorted_items):
        y = max(top_bound, min(bottom_bound, item["raw_y"]))
        if i > 0 and y - sorted_items[i - 1]["y"] < min_gap:
            y = sorted_items[i - 1]["y"] + min_gap
        item["y"] = y
    for i in range(len(sorted_items) - 1, -1, -1):
        if sorted_items[i]["y"] > bottom_bound:
            sorted_items[i]["y"] = bottom_bound
        if i < len(sorted_items) - 1 and sorted_items[i + 1]["y"] - sorted_items[i]["y"] < min_gap:
            sorted_items[i]["y"] = sorted_items[i + 1]["y"] - min_gap
        if sorted_items[i]["y"] < top_bound:
            sorted_items[i]["y"] = top_bound
    return sorted_items


def _build_equity_svg(trades: list) -> str:
    ordered = sorted(trades, key=lambda t: (str(t.get("entry_time") or ""), int(t.get("id") or 0)))
    running = 0.0
    pts = [("Start", 0.0)]
    for i, t in enumerate(ordered, 1):
        running += float(t.get("pnl_rupees") or 0.0)
        pts.append((f"#{t.get('id') or i}", running))

    w, h = 900, 185
    pad_l, pad_r, pad_t, pad_b = 32, 88, 22, 26
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b

    vals = [p[1] for p in pts]
    min_v = min(0.0, *vals)
    max_v = max(0.0, *vals)
    span = max(max_v - min_v, 500.0)
    min_v -= span * 0.16
    max_v += span * 0.18
    span = max_v - min_v

    def y_of(v):
        return pad_t + plot_h - ((v - min_v) / span) * plot_h

    def x_of(idx):
        return pad_l + (plot_w * idx / max(len(pts) - 1, 1)) if len(pts) > 1 else pad_l + plot_w / 2

    y0 = y_of(0.0)
    line_col = "#16a34a" if running >= 0 else "#e11d48"
    fill_col = "rgba(22, 163, 74, 0.12)" if running >= 0 else "rgba(225, 29, 72, 0.12)"

    svg = [f'<svg viewBox="0 0 {w} {h}" class="eq-svg" xmlns="http://www.w3.org/2000/svg">']
    svg.append(f'<rect x="0" y="0" width="{w}" height="{h}" rx="10" fill="#ffffff"/>')
    svg.append(f'<line x1="{w - pad_r + 12}" y1="{pad_t}" x2="{w - pad_r + 12}" y2="{pad_t + plot_h}" stroke="#e2e8f0" stroke-width="1"/>')
    svg.append(f'<line x1="{pad_l}" y1="{y0:.1f}" x2="{w - pad_r + 10}" y2="{y0:.1f}" stroke="#94a3b8" stroke-width="1" stroke-dasharray="4,3"/>')
    svg.append(f'<text x="{w - pad_r + 18}" y="{y0 + 3:.1f}" fill="#64748b" font-size="10" font-family="monospace">₹0</text>')
    svg.append(f'<text x="{w - pad_r + 18}" y="{y_of(max_v - span * 0.12) + 3:.1f}" fill="#64748b" font-size="10" font-family="monospace">₹{max_v - span * 0.12:,.0f}</text>')

    coords = [(x_of(i), y_of(v), lbl, v) for i, (lbl, v) in enumerate(pts)]
    poly_pts = " ".join(f"{x:.1f},{y:.1f}" for x, y, _, _ in coords)
    area_pts = f"{coords[0][0]:.1f},{y0:.1f} {poly_pts} {coords[-1][0]:.1f},{y0:.1f}"
    svg.append(f'<polygon points="{area_pts}" fill="{fill_col}"/>')
    svg.append(f'<polyline fill="none" stroke="{line_col}" stroke-width="2.5" points="{poly_pts}"/>')

    for i, (x, y, lbl, v) in enumerate(coords):
        dot_col = "#16a34a" if v >= 0 else "#e11d48"
        svg.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{3.5 if i == 0 else 4.5}" fill="{dot_col}" stroke="#ffffff" stroke-width="1.5"/>')
        svg.append(f'<text x="{x:.1f}" y="{h - 7}" fill="#64748b" font-size="10" text-anchor="middle" font-family="monospace">{lbl}</text>')
        if i > 0:
            svg.append(f'<text x="{x:.1f}" y="{max(pad_t + 10, y - 9):.1f}" fill="{dot_col}" font-size="9.5" font-weight="bold" text-anchor="middle" font-family="monospace">₹{v:+,.0f}</text>')

    svg.append("</svg>")
    return "\n".join(svg)


def _build_trade_svg(trade: dict) -> str:
    bars = trade.get("chart_bars") or []
    entry_price = float(trade.get("entry_price") or 0)
    exit_price = float(trade.get("exit_price") or 0)
    sl = trade.get("sl")
    target = trade.get("target")
    entry_time = str(trade.get("entry_time") or "")
    exit_time = str(trade.get("exit_time") or "")
    entry_hm = entry_time.split(" ")[1][:5] if " " in entry_time else entry_time[:5]
    exit_hm = exit_time.split(" ")[1][:5] if " " in exit_time else exit_time[:5]
    pts = float(trade.get("pnl_points") or 0)
    win = pts >= 0

    w, h = 840, 350
    pad_l, pad_r, pad_t = 16, 94, 20
    price_h = 226
    vol_top = pad_t + price_h + 14
    vol_h = 58
    plot_w = w - pad_l - pad_r

    prices = [entry_price, exit_price]
    if sl is not None:
        prices.append(float(sl))
    if target is not None:
        prices.append(float(target))
    for b in bars:
        prices.extend([b["high"], b["low"]])
        if b.get("vwap") is not None:
            prices.append(b["vwap"])

    if not prices:
        return ""

    min_p = min(prices)
    max_p = max(prices)
    span = max(max_p - min_p, 1.0)
    min_p -= span * 0.09
    max_p += span * 0.09
    span = max_p - min_p

    def y_of(p):
        return pad_t + price_h - ((float(p) - min_p) / span) * price_h

    svg = [f'<svg viewBox="0 0 {w} {h}" class="chart-svg" xmlns="http://www.w3.org/2000/svg">']
    svg.append(f'<rect x="0" y="0" width="{w}" height="{h}" rx="10" fill="#ffffff"/>')

    # Shaded Reward & Risk Zones
    yent = y_of(entry_price)
    if target is not None and float(target) > entry_price:
        ytgt = max(pad_t, y_of(target))
        svg.append(f'<rect x="{pad_l}" y="{ytgt:.1f}" width="{plot_w}" height="{max(0.0, yent - ytgt):.1f}" fill="rgba(22, 163, 74, 0.06)"/>')
    if sl is not None and float(sl) < entry_price:
        ysl = min(pad_t + price_h, y_of(sl))
        svg.append(f'<rect x="{pad_l}" y="{yent:.1f}" width="{plot_w}" height="{max(0.0, ysl - yent):.1f}" fill="rgba(225, 29, 72, 0.05)"/>')

    # Grid lines (defer Y-tick labels until right-axis pills are resolved)
    grid_ticks = []
    for i in range(6):
        p = min_p + (span * i / 5.0)
        y = y_of(p)
        svg.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{w - pad_r}" y2="{y:.1f}" stroke="#f1f5f9" stroke-width="1"/>')
        grid_ticks.append((p, y))

    svg.append(f'<line x1="{w - pad_r}" y1="{pad_t}" x2="{w - pad_r}" y2="{vol_top + vol_h}" stroke="#e2e8f0" stroke-width="1"/>')
    svg.append(f'<line x1="{pad_l}" y1="{vol_top - 4}" x2="{w - pad_r}" y2="{vol_top - 4}" stroke="#e2e8f0" stroke-width="1"/>')
    svg.append(f'<text x="{pad_l + 4}" y="{vol_top + 9}" fill="#64748b" font-size="9" font-weight="bold" font-family="sans-serif">VOLUME</text>')

    axis_tags = []
    if sl is not None:
        ysl = y_of(sl)
        svg.append(f'<line x1="{pad_l}" y1="{ysl:.1f}" x2="{w - pad_r}" y2="{ysl:.1f}" stroke="#e11d48" stroke-width="1.3" stroke-dasharray="5,4"/>')
        axis_tags.append({"raw_y": ysl, "bg": "#e11d48", "label": f"SL {float(sl):.2f}"})

    if target is not None:
        ytgt = y_of(target)
        svg.append(f'<line x1="{pad_l}" y1="{ytgt:.1f}" x2="{w - pad_r}" y2="{ytgt:.1f}" stroke="#16a34a" stroke-width="1.3" stroke-dasharray="5,4"/>')
        axis_tags.append({"raw_y": ytgt, "bg": "#16a34a", "label": f"TGT {float(target):.2f}"})

    svg.append(f'<line x1="{pad_l}" y1="{yent:.1f}" x2="{w - pad_r}" y2="{yent:.1f}" stroke="#2563eb" stroke-width="1.2" stroke-dasharray="3,3"/>')

    if bars:
        n = len(bars)
        step = plot_w / max(n, 1)
        candle_w = max(3.0, min(11.0, step * 0.65))
        max_vol = max((b.get("volume") or 0) for b in bars) or 1

        def x_of(idx):
            return pad_l + step * (idx + 0.5)

        entry_idx = next((i for i, b in enumerate(bars) if b["time"] == entry_hm), None)
        exit_idx = next((i for i in range(len(bars) - 1, -1, -1) if bars[i]["time"] == exit_hm), None)

        if entry_idx is not None and exit_idx is not None and exit_idx >= entry_idx:
            hx1 = x_of(entry_idx) - step * 0.4
            hx2 = x_of(exit_idx) + step * 0.4
            svg.append(f'<rect x="{hx1:.1f}" y="{pad_t}" width="{hx2 - hx1:.1f}" height="{price_h}" fill="rgba(37, 99, 235, 0.05)"/>')

        label_step = max(1, n // 7)
        last_lbl_x = -999.0
        for idx, b in enumerate(bars):
            if idx == 0 or idx == n - 1 or idx % label_step == 0:
                x = x_of(idx)
                if idx != 0 and (x - last_lbl_x) < 46:
                    continue
                last_lbl_x = x
                svg.append(f'<line x1="{x:.1f}" y1="{pad_t}" x2="{x:.1f}" y2="{vol_top + vol_h}" stroke="#f1f5f9" stroke-width="1"/>')
                svg.append(f'<text x="{x:.1f}" y="{h - 8}" fill="#64748b" font-size="10" text-anchor="middle" font-family="monospace">{html.escape(b["time"])}</text>')

        for idx, b in enumerate(bars):
            vol = float(b.get("volume") or 0)
            if vol > 0:
                vh = (vol / max_vol) * max(8.0, vol_h - 15)
                vx = x_of(idx) - candle_w / 2
                vy = vol_top + vol_h - vh
                vcol = "rgba(22, 163, 74, 0.68)" if b["close"] >= b["open"] else "rgba(220, 38, 38, 0.68)"
                svg.append(f'<rect x="{vx:.1f}" y="{vy:.1f}" width="{candle_w:.1f}" height="{vh:.1f}" fill="{vcol}"/>')

        def polyline(field, color, width):
            p_list = []
            for idx, b in enumerate(bars):
                val = b.get(field)
                if val is not None:
                    p_list.append(f"{x_of(idx):.1f},{y_of(val):.1f}")
            if len(p_list) >= 2:
                svg.append(f'<polyline fill="none" stroke="{color}" stroke-width="{width}" points="{" ".join(p_list)}"/>')

        polyline("vwap", "#0f172a", "2.0")
        polyline("ema20", "#f59e0b", "1.3")
        polyline("ema9", "#0ea5e9", "1.3")
        polyline("ema3", "#ef4444", "1.3")

        for idx, b in enumerate(bars):
            x = x_of(idx)
            yo, yc, yh, yl = y_of(b["open"]), y_of(b["close"]), y_of(b["high"]), y_of(b["low"])
            col = "#16a34a" if b["close"] >= b["open"] else "#dc2626"
            svg.append(f'<line x1="{x:.1f}" y1="{yh:.1f}" x2="{x:.1f}" y2="{yl:.1f}" stroke="{col}" stroke-width="1.2"/>')
            top = min(yo, yc)
            bh = max(1.8, abs(yc - yo))
            svg.append(f'<rect x="{x - candle_w / 2:.1f}" y="{top:.1f}" width="{candle_w:.1f}" height="{bh:.1f}" fill="{col}"/>')

        if entry_idx is not None and exit_idx is not None:
            vec_col = "#16a34a" if win else "#e11d48"
            svg.append(f'<line x1="{x_of(entry_idx):.1f}" y1="{y_of(entry_price):.1f}" x2="{x_of(exit_idx):.1f}" y2="{y_of(exit_price):.1f}" stroke="{vec_col}" stroke-width="1.7" stroke-dasharray="4,3"/>')

        last_bar = bars[-1]
        if last_bar.get("vwap") is not None:
            axis_tags.append({"raw_y": y_of(last_bar["vwap"]), "bg": "#0f172a", "label": f"VW {float(last_bar['vwap']):.1f}"})
        if last_bar.get("ema9") is not None:
            axis_tags.append({"raw_y": y_of(last_bar["ema9"]), "bg": "#0284c7", "label": f"E9 {float(last_bar['ema9']):.1f}"})
        if last_bar.get("ema3") is not None:
            axis_tags.append({"raw_y": y_of(last_bar["ema3"]), "bg": "#dc2626", "label": f"E3 {float(last_bar['ema3']):.1f}"})

        if entry_idx is not None:
            ex, ey = x_of(entry_idx), y_of(entry_price)
            bx = max(pad_l + 40, min(w - pad_r - 42, ex))
            by = max(pad_t + 2, ey - 26)
            svg.append(f'<circle cx="{ex:.1f}" cy="{ey:.1f}" r="5.5" fill="#2563eb" stroke="#ffffff" stroke-width="1.5"/>')
            svg.append(f'<rect x="{bx - 38:.1f}" y="{by:.1f}" width="76" height="17" rx="4" fill="#2563eb"/>')
            svg.append(f'<text x="{bx:.1f}" y="{by + 11.5:.1f}" fill="#ffffff" font-size="9.5" font-weight="bold" text-anchor="middle" font-family="sans-serif">BUY {entry_hm}</text>')

        if exit_idx is not None:
            xx, xy = x_of(exit_idx), y_of(exit_price)
            xcol = "#16a34a" if win else "#e11d48"
            bx = max(pad_l + 48, min(w - pad_r - 50, xx))
            ly = min(pad_t + price_h - 20, xy + 10)
            svg.append(f'<circle cx="{xx:.1f}" cy="{xy:.1f}" r="5.5" fill="{xcol}" stroke="#ffffff" stroke-width="1.5"/>')
            svg.append(f'<rect x="{bx - 48:.1f}" y="{ly:.1f}" width="96" height="17" rx="4" fill="{xcol}"/>')
            svg.append(f'<text x="{bx:.1f}" y="{ly + 11.5:.1f}" fill="#ffffff" font-size="9.5" font-weight="bold" text-anchor="middle" font-family="sans-serif">EXIT {exit_hm} ({pts:+.0f})</text>')

    resolved_tags = _resolve_axis_slots(axis_tags, 17.5, pad_t + 9, pad_t + price_h - 9)
    for p, gy in grid_ticks:
        if not any(abs(tag["y"] - gy) < 15.0 for tag in resolved_tags):
            svg.append(f'<text x="{w - pad_r + 8}" y="{gy + 3.5:.1f}" fill="#64748b" font-size="10" text-anchor="start" font-family="monospace">{p:.2f}</text>')
    for tag in resolved_tags:
        ty = tag["y"]
        svg.append(f'<rect x="{w - pad_r + 3}" y="{ty - 8:.1f}" width="86" height="16" rx="3" fill="{tag["bg"]}"/>')
        svg.append(f'<text x="{w - pad_r + 7}" y="{ty + 3.5:.1f}" fill="#ffffff" font-size="9.5" font-weight="bold" font-family="monospace">{tag["label"]}</text>')

    svg.append("</svg>")
    return "\n".join(svg)


def generate_html_report(trades: list, config: dict) -> str:
    total_pnl = sum(float(t.get("pnl_rupees") or 0) for t in trades)
    wins = [t for t in trades if float(t.get("pnl_rupees") or 0) > 0]
    losses = [t for t in trades if float(t.get("pnl_rupees") or 0) < 0]
    win_rate = (len(wins) / len(trades) * 100.0) if trades else 0.0
    gross_win = sum(float(t.get("pnl_rupees") or 0) for t in wins)
    gross_loss = abs(sum(float(t.get("pnl_rupees") or 0) for t in losses))
    profit_factor = (gross_win / gross_loss) if gross_loss > 0 else (gross_win if gross_win > 0 else 0.0)
    equity_svg = _build_equity_svg(trades) if trades else ""

    cards_html = []
    for t in trades:
        pnl = float(t.get("pnl_rupees") or 0)
        pts = float(t.get("pnl_points") or 0)
        is_win = pnl >= 0
        badge_cls = "win" if is_win else "loss"
        svg_chart = _build_trade_svg(t)
        er = str(t.get("entry_reason") or "ENTRY")
        if "[TREND]" in er:
            regime_cls = "regime-trend"
        elif "[SCALP]" in er:
            regime_cls = "regime-scalp"
        else:
            regime_cls = "reason-tag"

        cards_html.append(f"""
        <section class="trade-card">
          <div class="trade-head">
            <div>
              <span class="trade-id">Trade #{html.escape(str(t.get('id', '-')))}</span>
              <span class="inst">{html.escape(str(t.get('instrument', '')))}</span>
              <span class="mode-tag">{html.escape(str(t.get('mode', 'PAPER')))}</span>
              <span class="{regime_cls}">{html.escape(er)}</span>
            </div>
            <div class="pnl {badge_cls}">
              {'+' if pnl >= 0 else ''}₹{pnl:,.2f} ({'+' if pts >= 0 else ''}{pts:.2f} pts)
            </div>
          </div>
          <div class="meta-grid">
            <div><span>Entry Time</span><strong>{html.escape(str(t.get('entry_time', '-')))}</strong></div>
            <div><span>Exit Time</span><strong>{html.escape(str(t.get('exit_time', '-')))}</strong></div>
            <div><span>Entry Price</span><strong>₹{float(t.get('entry_price') or 0):.2f}</strong></div>
            <div><span>Exit Price</span><strong>₹{float(t.get('exit_price') or 0):.2f}</strong></div>
            <div><span>Stop Loss</span><strong>{'₹' + format(float(t['sl']), '.2f') if t.get('sl') is not None else 'N/A'}</strong></div>
            <div><span>Target</span><strong>{'₹' + format(float(t['target']), '.2f') if t.get('target') is not None else 'N/A'}</strong></div>
            <div><span>Quantity</span><strong>{html.escape(str(t.get('quantity', '-')))}</strong></div>
            <div><span>Exit Reason</span><strong>{html.escape(str(t.get('exit_reason', '-')))}</strong></div>
          </div>
          <div class="chart-wrap">
            {svg_chart}
            <div class="legend">
              <span><i style="background:#0f172a"></i>VWAP</span>
              <span><i style="background:#ef4444"></i>EMA 3</span>
              <span><i style="background:#0ea5e9"></i>EMA 9</span>
              <span><i style="background:#f59e0b"></i>EMA 20</span>
              <span><i style="background:#16a34a"></i>Target</span>
              <span><i style="background:#e11d48"></i>Stop Loss</span>
            </div>
          </div>
        </section>
        """)

    if not cards_html:
        cards_html.append('<div class="empty">No trades recorded yet. Run a test to generate charts.</div>')

    eq_block = f"""
    <section class="trade-card">
      <div class="trade-head">
        <div>
          <span class="trade-id">Cumulative Equity Curve</span>
          <span class="mode-tag">{len(trades)} Trades</span>
        </div>
        <div class="pnl {'win' if total_pnl >= 0 else 'loss'}">{'+' if total_pnl >= 0 else ''}₹{total_pnl:,.2f}</div>
      </div>
      {equity_svg}
    </section>
    """ if trades else ""

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <title>Ravi VWAP Strategy - Entry &amp; Exit Chart Report</title>
  <style>
    body {{ font-family: system-ui, -apple-system, sans-serif; background: #f1f5f9; color: #0f172a; margin: 0; padding: 24px; }}
    .container {{ max-width: 1020px; margin: 0 auto; }}
    .top {{ display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid #cbd5e1; padding-bottom: 16px; margin-bottom: 20px; }}
    h1 {{ margin: 0; font-size: 21px; color: #0f172a; }}
    .sub {{ color: #475569; font-size: 13px; margin-top: 4px; }}
    .btn {{ background: #2563eb; color: #fff; border: none; padding: 9px 16px; border-radius: 8px; font-weight: 700; cursor: pointer; font-size: 13px; }}
    .summary {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-bottom: 20px; }}
    .stat {{ background: #ffffff; border: 1px solid #e2e8f0; border-radius: 12px; padding: 14px; box-shadow: 0 2px 6px rgba(15, 23, 42, 0.04); }}
    .stat span {{ font-size: 11px; color: #64748b; text-transform: uppercase; display: block; font-weight: 600; }}
    .stat strong {{ font-size: 20px; font-family: monospace; display: block; margin-top: 4px; }}
    .win {{ color: #16a34a; }}
    .loss {{ color: #e11d48; }}
    .trade-card {{ background: #ffffff; border: 1px solid #e2e8f0; border-radius: 14px; padding: 16px; margin-bottom: 18px; page-break-inside: avoid; box-shadow: 0 4px 12px rgba(15, 23, 42, 0.04); }}
    .trade-head {{ display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }}
    .trade-id {{ font-weight: 800; font-size: 15px; margin-right: 8px; }}
    .inst {{ color: #2563eb; font-weight: 700; margin-right: 8px; }}
    .mode-tag, .reason-tag {{ font-size: 11px; padding: 2px 9px; border-radius: 999px; background: #f1f5f9; color: #334155; margin-right: 4px; border: 1px solid #e2e8f0; font-weight: 600; }}
    .regime-trend {{ font-size: 11px; padding: 2px 9px; border-radius: 999px; background: #dcfce7; color: #166534; border: 1px solid #86efac; font-weight: 700; }}
    .regime-scalp {{ font-size: 11px; padding: 2px 9px; border-radius: 999px; background: #fef3c7; color: #92400e; border: 1px solid #fcd34d; font-weight: 700; }}
    .pnl {{ font-family: monospace; font-weight: 800; font-size: 16px; }}
    .meta-grid {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 10px; padding: 10px 12px; margin-bottom: 12px; font-size: 12px; }}
    .meta-grid span {{ display: block; color: #64748b; font-size: 10px; text-transform: uppercase; }}
    .meta-grid strong {{ font-family: monospace; color: #0f172a; }}
    .chart-svg, .eq-svg {{ width: 100%; height: auto; display: block; border: 1px solid #cbd5e1; border-radius: 10px; }}
    .legend {{ display: flex; gap: 14px; flex-wrap: wrap; margin-top: 8px; font-size: 11px; color: #475569; }}
    .legend i {{ display: inline-block; width: 10px; height: 3px; vertical-align: middle; margin-right: 5px; }}
    .empty {{ text-align: center; padding: 40px; color: #64748b; }}
    @media print {{ .btn {{ display: none; }} body {{ padding: 0; background: #fff; }} }}
  </style>
</head>
<body>
  <div class="container">
    <div class="top">
      <div>
        <h1>Ravi VWAP 3m Strategy — Trade Entry &amp; Exit Chart Report</h1>
        <div class="sub">Generated {datetime.now().strftime('%d %b %Y %H:%M IST')} | Vol &ge; {config.get('min_vol_ratio', 1.3)}x, ADX &ge; {config.get('min_adx', 20)} | Max Risk: {config.get('max_risk', 40)} | Target: {html.escape(str(config.get('exit_mode', '')))}</div>
      </div>
      <button class="btn" onclick="window.print()">🖨️ Print / Save PDF</button>
    </div>

    <div class="summary">
      <div class="stat"><span>Total Net P&amp;L</span><strong class="{'win' if total_pnl >= 0 else 'loss'}">{'+' if total_pnl >= 0 else ''}₹{total_pnl:,.2f}</strong></div>
      <div class="stat"><span>Win Rate</span><strong>{win_rate:.1f}% ({len(wins)}W / {len(losses)}L)</strong></div>
      <div class="stat"><span>Total Trades</span><strong>{len(trades)}</strong></div>
      <div class="stat"><span>Profit Factor</span><strong>{profit_factor:.2f}</strong></div>
    </div>

    {eq_block}
    {"".join(cards_html)}
  </div>
</body>
</html>
"""
