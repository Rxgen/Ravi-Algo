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
        if b.get("ema9") is not None:
            prices.append(b["ema9"])
        if b.get("ema20") is not None:
            prices.append(b["ema20"])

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
        polyline("ema20", "#f59e0b", "1.5")
        polyline("ema9", "#0ea5e9", "1.5")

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
        if last_bar.get("ema20") is not None:
            axis_tags.append({"raw_y": y_of(last_bar["ema20"]), "bg": "#d97706", "label": f"E20 {float(last_bar['ema20']):.1f}"})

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


def _build_spot_smc_svg(market_map: dict) -> str:
    bars = market_map.get("spot_bars") or []
    if not bars:
        return ""

    w, h = 900, 235
    pad_l, pad_r, pad_t, pad_b = 18, 94, 18, 22
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b

    pdh = market_map.get("pdh")
    pdl = market_map.get("pdl")
    orh = market_map.get("orh")
    orl = market_map.get("orl")
    fib = market_map.get("fib") or {}
    r50 = fib.get("r500")
    r618 = fib.get("r618")

    prices = [b["high"] for b in bars] + [b["low"] for b in bars]
    for lv in (pdh, pdl, orh, orl):
        if lv is not None:
            prices.append(float(lv))
    min_p = min(prices)
    max_p = max(prices)
    span = max(max_p - min_p, 10.0)
    min_p -= span * 0.08
    max_p += span * 0.08
    span = max_p - min_p

    def y_of(p):
        return pad_t + plot_h - ((float(p) - min_p) / span) * plot_h

    svg = [f'<svg viewBox="0 0 {w} {h}" class="eq-svg" xmlns="http://www.w3.org/2000/svg">']
    svg.append(f'<rect x="0" y="0" width="{w}" height="{h}" rx="10" fill="#ffffff"/>')

    grid_ticks = []
    for i in range(5):
        p = min_p + (span * i / 4.0)
        y = y_of(p)
        svg.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{w - pad_r}" y2="{y:.1f}" stroke="#f1f5f9" stroke-width="1"/>')
        grid_ticks.append((p, y))
    svg.append(f'<line x1="{w - pad_r}" y1="{pad_t}" x2="{w - pad_r}" y2="{pad_t + plot_h}" stroke="#e2e8f0" stroke-width="1"/>')

    axis_tags = []
    for lv, lbl, col, dash in [
        (pdh, "PDH", "#dc2626", "5,4"),
        (pdl, "PDL", "#16a34a", "5,4"),
        (orh, "ORH", "#d97706", "3,3"),
        (orl, "ORL", "#0284c7", "3,3"),
        (r50, "F.5", "#7c3aed", "2,4"),
        (r618, "F.62", "#9333ea", "2,4"),
    ]:
        if lv is not None and min_p <= float(lv) <= max_p:
            y = y_of(lv)
            svg.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{w - pad_r}" y2="{y:.1f}" stroke="{col}" stroke-width="1.1" stroke-dasharray="{dash}"/>')
            axis_tags.append({"raw_y": y, "bg": col, "label": f"{lbl} {float(lv):.0f}"})

    n = len(bars)
    step = plot_w / max(n, 1)
    cw = max(2.2, min(7.0, step * 0.62))

    def x_of(idx):
        return pad_l + step * (idx + 0.5)

    lbl_step = max(1, n // 8)
    last_lx = -999.0
    for idx, b in enumerate(bars):
        if idx == 0 or idx == n - 1 or idx % lbl_step == 0:
            x = x_of(idx)
            if idx != 0 and (x - last_lx) < 48:
                continue
            last_lx = x
            svg.append(f'<text x="{x:.1f}" y="{h - 6}" fill="#64748b" font-size="9.5" text-anchor="middle" font-family="monospace">{html.escape(b["time"])}</text>')

    for idx, b in enumerate(bars):
        x = x_of(idx)
        yo, yc, yh, yl = y_of(b["open"]), y_of(b["close"]), y_of(b["high"]), y_of(b["low"])
        col = "#16a34a" if b["close"] >= b["open"] else "#dc2626"
        svg.append(f'<line x1="{x:.1f}" y1="{yh:.1f}" x2="{x:.1f}" y2="{yl:.1f}" stroke="{col}" stroke-width="1"/>')
        svg.append(f'<rect x="{x - cw / 2:.1f}" y="{min(yo, yc):.1f}" width="{cw:.1f}" height="{max(1.5, abs(yc - yo)):.1f}" fill="{col}"/>')
        if b.get("sweep") == "HIGH":
            svg.append(f'<circle cx="{x:.1f}" cy="{max(pad_t + 4, yh - 5):.1f}" r="3" fill="#dc2626"/>')
        elif b.get("sweep") == "LOW":
            svg.append(f'<circle cx="{x:.1f}" cy="{min(pad_t + plot_h - 4, yl + 5):.1f}" r="3" fill="#16a34a"/>')

    resolved_tags = _resolve_axis_slots(axis_tags, 16.5, pad_t + 9, pad_t + plot_h - 9)
    for p, gy in grid_ticks:
        if not any(abs(tag["y"] - gy) < 14.0 for tag in resolved_tags):
            svg.append(f'<text x="{w - pad_r + 7}" y="{gy + 3.5:.1f}" fill="#64748b" font-size="9.5" font-family="monospace">{p:.0f}</text>')
    for tag in resolved_tags:
        ty = tag["y"]
        svg.append(f'<rect x="{w - pad_r + 3}" y="{ty - 7.5:.1f}" width="86" height="15" rx="3" fill="{tag["bg"]}"/>')
        svg.append(f'<text x="{w - pad_r + 7}" y="{ty + 3.5:.1f}" fill="#ffffff" font-size="9" font-weight="bold" font-family="monospace">{tag["label"]}</text>')

    svg.append("</svg>")
    return "\n".join(svg)


def generate_html_report(trades: list, config: dict, market_map: dict | None = None) -> str:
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

        autopsy = t.get("autopsy") or {}
        autopsy_html = ""
        if autopsy.get("tag"):
            atag = autopsy["tag"]
            acls = "regime-trend" if atag in ("GOOD CAPITAL SAVE", "CLEAN CAPTURE") else "regime-scalp"
            autopsy_html = f"""
            <div class="autopsy-bar">
              <span class="{acls}">{html.escape(atag)}</span>
              <span class="autopsy-note">{html.escape(autopsy.get('note', ''))}</span>
              <span class="mode-tag">{html.escape(autopsy.get('spot_note', ''))}</span>
            </div>
            """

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
          {autopsy_html}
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

    mm = market_map or {}
    spot_block = ""
    if mm.get("spot_bars"):
        spot_svg = _build_spot_smc_svg(mm)
        fib = mm.get("fib") or {}
        smc = mm.get("smc_stats") or {}
        spot_block = f"""
        <section class="trade-card">
          <div class="trade-head">
            <div>
              <span class="trade-id">NIFTY 50 Spot SMC &amp; Levels ({html.escape(str(mm.get('date', '')))})</span>
              <span class="regime-trend">{html.escape(str(mm.get('regime_label', 'SESSION')))}</span>
              <span class="mode-tag">BOS ↑{smc.get('bos_up', 0)} / ↓{smc.get('bos_dn', 0)} · Sweeps {smc.get('sweeps', 0)} · FVGs {smc.get('fvg_count', 0)}</span>
            </div>
            <div class="mode-tag">Fib 0.5: {fib.get('r500', '-')} · 0.618: {fib.get('r618', '-')}</div>
          </div>
          <div class="sub" style="margin-bottom:10px;">{html.escape(str(mm.get('diagnosis', '')))}</div>
          {spot_svg}
        </section>
        """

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
    .autopsy-bar {{ display: flex; flex-wrap: wrap; align-items: center; gap: 8px; background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 7px 10px; margin-bottom: 10px; font-size: 11.5px; }}
    .autopsy-note {{ color: #334155; font-weight: 500; }}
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
    {spot_block}
    {"".join(cards_html)}
  </div>
</body>
</html>
"""


def _find_entry_bar(trade: dict) -> dict | None:
    bars = trade.get("chart_bars") or []
    entry_time = str(trade.get("entry_time") or "")
    entry_hm = entry_time.split(" ")[1][:5] if " " in entry_time else entry_time[:5]
    for b in bars:
        bt = str(b.get("time") or "")
        if bt == entry_hm or entry_time.endswith(bt) or (entry_hm and entry_hm in bt):
            return b
    return None


def _classify_mode(entry_reason: str) -> tuple[str, str, str]:
    r = str(entry_reason or "")
    ru = r.upper()
    if "SQUEEZE" in ru:
        return "SCALP · SQUEEZE IGNITION", "#d97706", "#fffbeb"
    if "[SCALP]" in ru or "SCALP" in ru:
        return "SCALP MODE (25/15)", "#7c3aed", "#f5f3ff"
    if "[TREND]" in ru or "TREND" in ru:
        return "TREND MODE (60pt + EMA9)", "#2563eb", "#eff6ff"
    return "VWAP BREAKOUT", "#0f766e", "#f0fdfa"


def generate_decision_journal_html(trades: list, config: dict, market_map: dict | None = None) -> str:
    """
    Generates a clean, print-ready A4 HTML journal focused exclusively on
    HOW the algo made each trade decision (entry logic, Spot BOS, candle metrics,
    risk sizing, exit management, and post-exit autopsy) for day-to-day study.
    """
    ordered = sorted(trades or [], key=lambda t: (str(t.get("entry_time") or ""), int(t.get("id") or 0)))
    total_pnl = sum(float(t.get("pnl_rupees") or 0.0) for t in ordered)
    total_pts = sum(float(t.get("pnl_points") or 0.0) for t in ordered)
    wins = [t for t in ordered if float(t.get("pnl_rupees") or 0.0) > 0]
    losses = [t for t in ordered if float(t.get("pnl_rupees") or 0.0) <= 0]
    win_rate = (len(wins) / len(ordered) * 100.0) if ordered else 0.0

    dates = sorted({str(t.get("entry_time") or "")[:10] for t in ordered if str(t.get("entry_time") or "")[:10]})
    if len(dates) == 1:
        date_span = dates[0]
    elif len(dates) > 1:
        date_span = f"{dates[0]} to {dates[-1]} ({len(dates)} days)"
    else:
        date_span = (market_map or {}).get("date") or datetime.now().strftime("%Y-%m-%d")

    mm = market_map or {}
    regime_html = ""
    if mm:
        levels = []
        if mm.get("pdh") is not None:
            levels.append(f"PDH: <strong>{float(mm['pdh']):,.1f}</strong>")
        if mm.get("pdl") is not None:
            levels.append(f"PDL: <strong>{float(mm['pdl']):,.1f}</strong>")
        if mm.get("orh") is not None:
            levels.append(f"ORH: <strong>{float(mm['orh']):,.1f}</strong>")
        if mm.get("orl") is not None:
            levels.append(f"ORL: <strong>{float(mm['orl']):,.1f}</strong>")
        if mm.get("day_range") is not None:
            levels.append(f"Spot Range: <strong>{float(mm['day_range']):.1f} pts</strong>")
        regime_html = f"""
        <div class="regime-bar">
          <div class="regime-title">Market Context ({html.escape(str(mm.get('date') or date_span))}) · <span class="regime-pill">{html.escape(str(mm.get('regime_label') or 'SESSION'))}</span></div>
          <div class="regime-levels">{' &nbsp;|&nbsp; '.join(levels)}</div>
          <div class="regime-note">{html.escape(str(mm.get('summary') or mm.get('diagnosis') or ''))}</div>
        </div>
        """

    trade_blocks = []
    if not ordered:
        trade_blocks.append("""
        <div class="empty-box">
          <strong>No trades recorded for this session.</strong><br/>
          The algo stayed flat because no candle passed all entry filters (09:27–15:00 IST, Strong Green above VWAP, Spot 5-Bar BOS, ADX/Volume or Squeeze Ignition, and risk caps).
        </div>
        """)
    else:
        # Group by trading day so multi-day studies are cleanly separated
        current_day = None
        for idx, t in enumerate(ordered, 1):
            et = str(t.get("entry_time") or "")
            xt = str(t.get("exit_time") or "")
            day_str = et[:10] if len(et) >= 10 else date_span
            et_hm = et.split(" ")[1][:5] if " " in et else et
            xt_hm = xt.split(" ")[1][:5] if " " in xt else xt

            if day_str != current_day:
                current_day = day_str
                day_trades = [x for x in ordered if str(x.get("entry_time") or "")[:10] == day_str]
                day_pnl = sum(float(x.get("pnl_rupees") or 0.0) for x in day_trades)
                day_pts = sum(float(x.get("pnl_points") or 0.0) for x in day_trades)
                day_cls = "pos" if day_pnl >= 0 else "neg"
                trade_blocks.append(f"""
                <div class="day-divider">
                  <span>Session: {html.escape(day_str)} ({len(day_trades)} trade{'s' if len(day_trades) != 1 else ''})</span>
                  <span class="mono {day_cls}">Day P&amp;L: {'+' if day_pts >= 0 else ''}{day_pts:.2f} pts ({'+' if day_pnl >= 0 else ''}₹{day_pnl:,.2f})</span>
                </div>
                """)

            ep = float(t.get("entry_price") or 0.0)
            xp = float(t.get("exit_price") or 0.0)
            sl = t.get("sl")
            tgt = t.get("target")
            qty = int(t.get("quantity") or 65)
            pts = float(t.get("pnl_points") or 0.0)
            rupees = float(t.get("pnl_rupees") or 0.0)
            is_win = rupees > 0
            risk_pts = round(ep - float(sl), 2) if sl is not None else 0.0
            reward_pts = round(float(tgt) - ep, 2) if tgt is not None else 0.0
            rr_str = f"1:{(reward_pts / risk_pts):.2f}" if risk_pts > 0 and reward_pts > 0 else "—"

            mode_label, mode_col, mode_bg = _classify_mode(t.get("entry_reason", ""))
            spot_ctx = t.get("spot_context") or {}
            autopsy = t.get("autopsy") or {}
            entry_bar = _find_entry_bar(t)

            # Entry candle telemetry
            candle_facts = []
            if entry_bar:
                o = float(entry_bar.get("open") or 0)
                h = float(entry_bar.get("high") or 0)
                l = float(entry_bar.get("low") or 0)
                c = float(entry_bar.get("close") or 0)
                vw = entry_bar.get("vwap")
                e3 = entry_bar.get("ema3")
                e9 = entry_bar.get("ema9")
                e20 = entry_bar.get("ema20")
                rng = max(h - l, 0.01)
                body_pct = abs(c - o) / rng * 100.0
                upper_wick_pct = max(0.0, h - max(o, c)) / rng * 100.0
                candle_facts.append(f"3m Candle OHLC: <strong>{o:.2f} / {h:.2f} / {l:.2f} / {c:.2f}</strong> (Body {body_pct:.0f}%, Upper Wick {upper_wick_pct:.0f}%)")
                if vw is not None:
                    vw_diff = c - float(vw)
                    candle_facts.append(f"VWAP: <strong>₹{float(vw):.2f}</strong> (Entry <strong>{vw_diff:+.2f} pts</strong> above VWAP)")
                if e3 is not None and e9 is not None and e20 is not None:
                    aligned = "Aligned (3 > 9 > 20)" if (float(e3) > float(e9) > float(e20)) else "Mixed"
                    candle_facts.append(f"EMAs: 3=<strong>{float(e3):.1f}</strong>, 9=<strong>{float(e9):.1f}</strong>, 20=<strong>{float(e20):.1f}</strong> ({aligned})")
                if entry_bar.get("volume") is not None:
                    candle_facts.append(f"Bar Volume: <strong>{int(float(entry_bar['volume'])):,}</strong>")
            if not candle_facts:
                candle_facts.append(f"Filled at <strong>₹{ep:.2f}</strong> (Qty {qty}) — SL ₹{sl} / Target ₹{tgt}")

            # Spot confirmation summary
            bos_ok = spot_ctx.get("bos_ok", True)
            bos_badge = '<span class="pill-ok">Spot 5-Bar BOS: CONFIRMED</span>' if bos_ok else '<span class="pill-warn">Spot BOS: Not Required / Bypassed</span>'
            near_lvl = spot_ctx.get("near_level")
            near_txt = f" · Spot Structure: <strong>{html.escape(str(near_lvl))}</strong>" if near_lvl else " · Clean Spot space (no immediate PDH/PDL/ORH/ORL rejection)"

            # Autopsy summary
            aut_tag = str(autopsy.get("tag") or ("CLEAN CAPTURE" if is_win else "STOPPED OUT"))
            aut_note = str(autopsy.get("note") or "")
            aut_cls = "pill-ok" if aut_tag in ("CLEAN CAPTURE", "GOOD CAPITAL SAVE") else "pill-warn"

            # Plain-English study lesson
            if aut_tag == "GOOD CAPITAL SAVE":
                lesson = "SL did its job — price continued falling after exit. Keep respecting this stop without widening."
            elif aut_tag == "TIGHT-SL WHIPSAW":
                lesson = "Option reversed higher after SL hit — check if entry was slightly chased above VWAP or if Spot had a liquidity sweep."
            elif aut_tag == "EARLY EXIT / LEFT MONEY":
                lesson = "Strong momentum continued after fixed target — ideal candidate for 2-Lot Partial Booking (Lot 1 at +25, Lot 2 trailing EMA 9)."
            else:
                lesson = "Clean rule-based execution — entry trigger, Spot BOS confirmation, and exit timing aligned well."

            trade_blocks.append(f"""
            <div class="trade-card {'win-card' if is_win else 'loss-card'}">
              <div class="trade-head">
                <div class="th-left">
                  <span class="trade-num">#{idx}</span>
                  <span class="trade-sym">{html.escape(str(t.get('instrument') or 'NIFTY OPT'))}</span>
                  <span class="mode-pill" style="color:{mode_col};background:{mode_bg};border-color:{mode_col}44;">{mode_label}</span>
                  <span class="time-pill mono">{html.escape(et_hm)} &rarr; {html.escape(xt_hm)} IST</span>
                </div>
                <div class="th-right mono {'pos' if is_win else 'neg'}">
                  {'+' if pts >= 0 else ''}{pts:.2f} pts &nbsp;|&nbsp; {'+' if rupees >= 0 else ''}₹{rupees:,.2f}
                </div>
              </div>

              <div class="grid-2">
                <div class="step-box">
                  <div class="step-title">1. WHY THE ALGO ENTERED</div>
                  <div class="trigger-line"><strong>Trigger:</strong> {html.escape(str(t.get('entry_reason') or 'VWAP Breakout'))}</div>
                  <ul>
                    {''.join(f'<li>{item}</li>' for item in candle_facts)}
                    <li>{bos_badge}{near_txt}</li>
                  </ul>
                </div>

                <div class="step-box">
                  <div class="step-title">2. RISK SIZING &amp; EXIT DECISION</div>
                  <div class="kv-row mono">
                    <span>Entry: <strong>₹{ep:.2f}</strong></span>
                    <span>SL: <strong class="neg">₹{sl if sl is not None else '—'}</strong> (-{risk_pts:.1f} pt)</span>
                    <span>Target: <strong class="pos">₹{tgt if tgt is not None else '—'}</strong> (+{reward_pts:.1f} pt · {rr_str})</span>
                  </div>
                  <ul>
                    <li><strong>Exit Action:</strong> Closed @ <strong>₹{xp:.2f}</strong> ({html.escape(xt_hm)}) via <strong>{html.escape(str(t.get('exit_reason') or 'Exit'))}</strong></li>
                    <li><strong>Post-Exit Autopsy:</strong> <span class="{aut_cls}">{html.escape(aut_tag)}</span> {html.escape(aut_note)}</li>
                  </ul>
                </div>
              </div>

              <div class="lesson-bar">
                <strong>Study Takeaway:</strong> {html.escape(lesson)}
              </div>
            </div>
            """)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <title>Algo Trade Decision Journal — {html.escape(date_span)}</title>
  <style>
    @page {{ size: A4; margin: 10mm 11mm 10mm 11mm; }}
    * {{ box-sizing: border-box; }}
    body {{ font-family: 'Segoe UI', system-ui, -apple-system, sans-serif; color: #0f172a; margin: 0; font-size: 9.8px; line-height: 1.4; }}
    .mono {{ font-family: Consolas, 'JetBrains Mono', monospace; }}
    .pos {{ color: #15803d; font-weight: 700; }}
    .neg {{ color: #be123c; font-weight: 700; }}

    .header {{ background: linear-gradient(135deg, #0f172a 0%, #1e293b 100%); color: #f8fafc; padding: 12px 16px; border-radius: 8px; margin-bottom: 10px; display: flex; justify-content: space-between; align-items: center; gap: 12px; }}
    .header h1 {{ margin: 0; font-size: 16px; letter-spacing: -0.2px; }}
    .header .sub {{ margin-top: 3px; color: #94a3b8; font-size: 9.5px; }}
    .header .meta-right {{ text-align: right; font-size: 9.2px; color: #cbd5e1; }}

    .kpi-grid {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 7px; margin-bottom: 9px; }}
    .kpi {{ border: 1px solid #cbd5e1; border-radius: 6px; padding: 7px 9px; background: #f8fafc; }}
    .kpi span {{ display: block; font-size: 8.4px; text-transform: uppercase; color: #64748b; font-weight: 700; }}
    .kpi strong {{ display: block; font-size: 13.5px; margin-top: 1px; font-family: Consolas, monospace; color: #0f172a; }}

    .regime-bar {{ border: 1px solid #cbd5e1; border-left: 4px solid #2563eb; background: #f8fafc; border-radius: 6px; padding: 7px 10px; margin-bottom: 10px; }}
    .regime-title {{ font-weight: 700; font-size: 10.2px; color: #0f172a; }}
    .regime-pill {{ display: inline-block; padding: 1px 7px; border-radius: 999px; background: #dbeafe; color: #1d4ed8; font-size: 8.8px; font-weight: 700; }}
    .regime-levels {{ margin-top: 3px; font-size: 9.3px; color: #334155; }}
    .regime-note {{ margin-top: 2px; font-size: 9px; color: #475569; }}

    .day-divider {{ display: flex; justify-content: space-between; align-items: center; background: #e2e8f0; color: #0f172a; font-weight: 700; font-size: 10px; padding: 5px 10px; border-radius: 5px; margin: 10px 0 7px 0; page-break-after: avoid; }}

    .trade-card {{ border: 1px solid #cbd5e1; border-radius: 7px; padding: 9px 11px; margin-bottom: 9px; background: #ffffff; page-break-inside: avoid; }}
    .win-card {{ border-left: 4px solid #16a34a; }}
    .loss-card {{ border-left: 4px solid #e11d48; }}

    .trade-head {{ display: flex; justify-content: space-between; align-items: center; padding-bottom: 6px; border-bottom: 1px solid #e2e8f0; margin-bottom: 7px; gap: 8px; flex-wrap: wrap; }}
    .th-left {{ display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }}
    .trade-num {{ background: #0f172a; color: #ffffff; font-weight: 700; font-size: 9px; padding: 1px 6px; border-radius: 4px; }}
    .trade-sym {{ font-weight: 800; font-size: 11px; color: #0f172a; }}
    .mode-pill {{ font-size: 8.5px; font-weight: 700; padding: 1px 7px; border-radius: 999px; border: 1px solid; }}
    .time-pill {{ font-size: 9px; color: #475569; background: #f1f5f9; padding: 1px 6px; border-radius: 4px; }}
    .th-right {{ font-size: 11px; }}

    .grid-2 {{ display: grid; grid-template-columns: 1.15fr 1fr; gap: 8px; }}
    .step-box {{ background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 5px; padding: 7px 9px; }}
    .step-title {{ font-size: 8.6px; font-weight: 800; color: #1e3a8a; letter-spacing: 0.3px; margin-bottom: 4px; }}
    .trigger-line {{ font-size: 9.3px; color: #0f172a; margin-bottom: 4px; }}
    .kv-row {{ display: flex; flex-wrap: wrap; gap: 8px; font-size: 9.2px; background: #ffffff; border: 1px solid #e2e8f0; border-radius: 4px; padding: 4px 6px; margin-bottom: 5px; }}
    ul {{ margin: 0 0 0 14px; padding: 0; }}
    li {{ margin-bottom: 2.5px; font-size: 9.2px; color: #1e293b; }}

    .pill-ok {{ display: inline-block; padding: 1px 6px; border-radius: 4px; background: #dcfce7; color: #166534; font-weight: 700; font-size: 8.4px; }}
    .pill-warn {{ display: inline-block; padding: 1px 6px; border-radius: 4px; background: #fef3c7; color: #92400e; font-weight: 700; font-size: 8.4px; }}

    .lesson-bar {{ margin-top: 6px; padding: 5px 8px; border-radius: 4px; background: #f0fdf4; border: 1px solid #bbf7d0; font-size: 9.1px; color: #14532d; }}
    .loss-card .lesson-bar {{ background: #fff1f2; border-color: #fecdd3; color: #881337; }}

    .empty-box {{ border: 1px dashed #94a3b8; border-radius: 8px; padding: 18px; text-align: center; color: #475569; background: #f8fafc; margin: 14px 0; }}
    .footer {{ margin-top: 12px; padding-top: 6px; border-top: 1px solid #cbd5e1; font-size: 8.6px; color: #64748b; text-align: center; }}
  </style>
</head>
<body>
  <div class="header">
    <div>
      <h1>Algo Trade Decision Journal</h1>
      <div class="sub">How the Engine Decided Every Entry, Risk Cap &amp; Exit &middot; {html.escape(str(config.get('exit_mode', 'Combined')))}</div>
    </div>
    <div class="meta-right mono">
      <div><strong>Session:</strong> {html.escape(date_span)}</div>
      <div>Generated: {datetime.now().strftime('%d %b %Y %H:%M IST')}</div>
    </div>
  </div>

  <div class="kpi-grid">
    <div class="kpi"><span>Trades Studied</span><strong>{len(ordered)} ({len(wins)}W / {len(losses)}L)</strong></div>
    <div class="kpi"><span>Accuracy</span><strong>{win_rate:.1f}%</strong></div>
    <div class="kpi"><span>Net Points</span><strong class="{'pos' if total_pts >= 0 else 'neg'}">{'+' if total_pts >= 0 else ''}{total_pts:.2f} pts</strong></div>
    <div class="kpi"><span>Gross P&amp;L</span><strong class="{'pos' if total_pnl >= 0 else 'neg'}">{'+' if total_pnl >= 0 else ''}₹{total_pnl:,.2f}</strong></div>
  </div>

  {regime_html}
  {''.join(trade_blocks)}

  <div class="footer">
    Ravi VWAP Quant Terminal (v3.4) &middot; Day-to-Day Algo Decision Study Journal &middot; Spot 5-Bar BOS + Squeeze Ignition + 2-SL Lockout
  </div>
</body>
</html>
"""


def render_signal_chart_png(
    bars: list,
    instrument: str,
    entry_price: float,
    sl: float | None,
    target: float | None,
    entry_time: str,
    title: str,
    subtitle: str,
    out_png_path: str,
    exit_price: float | None = None,
    exit_time: str = "",
    pnl_points: float = 0.0,
) -> bool:
    """
    Renders a crisp 900x480 TradingView-style candlestick PNG snapshot with
    VWAP, EMA 3/9/20, BUY marker, and Swing Low SL line for instant Telegram delivery.
    """
    import os
    import subprocess
    import tempfile

    if not bars:
        return False

    browser = None
    for c in [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]:
        if os.path.isfile(c):
            browser = c
            break
    if not browser:
        return False

    trade_obj = {
        "instrument": instrument,
        "entry_price": float(entry_price),
        "exit_price": float(exit_price) if exit_price is not None else float(bars[-1]["close"]),
        "sl": sl,
        "target": target,
        "entry_time": entry_time,
        "exit_time": exit_time,
        "pnl_points": pnl_points,
        "chart_bars": bars[-40:],
    }
    svg_chart = _build_trade_svg(trade_obj)
    sl_txt = f"₹{float(sl):.2f}" if sl is not None else "—"
    tgt_txt = f"₹{float(target):.2f}" if target is not None else "EMA 20 Runner"

    snap_html = f"""<!DOCTYPE html>
<html>
<head>
<meta charset="UTF-8" />
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ width: 900px; height: 465px; overflow: hidden; background: #0f172a; font-family: 'Segoe UI', system-ui, sans-serif; padding: 12px; }}
  .card {{ background: #ffffff; border-radius: 10px; overflow: hidden; height: 441px; display: flex; flex-direction: column; }}
  .hdr {{ background: #0f172a; color: #f8fafc; padding: 9px 14px; display: flex; justify-content: space-between; align-items: center; }}
  .hdr h2 {{ font-size: 14px; font-weight: 800; }}
  .hdr .sub {{ font-size: 10.5px; color: #94a3b8; margin-top: 2px; }}
  .pills {{ display: flex; gap: 8px; font-family: Consolas, monospace; font-size: 11px; font-weight: 700; }}
  .p-buy {{ background: #2563eb; color: #fff; padding: 3px 8px; border-radius: 5px; }}
  .p-sl {{ background: #e11d48; color: #fff; padding: 3px 8px; border-radius: 5px; }}
  .p-tgt {{ background: #16a34a; color: #fff; padding: 3px 8px; border-radius: 5px; }}
  .chart-wrap {{ flex: 1; padding: 6px 10px 4px 10px; background: #ffffff; }}
  svg {{ width: 100%; height: 350px; display: block; }}
  .legend {{ padding: 4px 14px 7px 14px; font-size: 10px; color: #475569; display: flex; gap: 14px; border-top: 1px solid #e2e8f0; }}
  .sw {{ display: inline-block; width: 10px; height: 3px; vertical-align: middle; margin-right: 4px; }}
</style>
</head>
<body>
  <div class="card">
    <div class="hdr">
      <div>
        <h2>{html.escape(title)} &middot; {html.escape(instrument)}</h2>
        <div class="sub">{html.escape(subtitle)}</div>
      </div>
      <div class="pills">
        <span class="p-buy">BUY ₹{float(entry_price):.2f}</span>
        <span class="p-sl">SL {sl_txt}</span>
        <span class="p-tgt">TGT {tgt_txt}</span>
      </div>
    </div>
    <div class="chart-wrap">{svg_chart}</div>
    <div class="legend">
      <span><i class="sw" style="background:#0f172a"></i>VWAP</span>
      <span><i class="sw" style="background:#0ea5e9"></i>EMA 9</span>
      <span><i class="sw" style="background:#f59e0b"></i>EMA 20</span>
      <span><i class="sw" style="background:#e11d48"></i>Swing Low SL</span>
      <span><i class="sw" style="background:#16a34a"></i>Target</span>
    </div>
  </div>
</body>
</html>"""

    os.makedirs(os.path.dirname(out_png_path), exist_ok=True)
    tmp_html = out_png_path.replace(".png", ".html")
    with open(tmp_html, "w", encoding="utf-8") as f:
        f.write(snap_html)

    profile_dir = os.path.join(tempfile.gettempdir(), "ravi_vwap_tg_snap_profile")
    os.makedirs(profile_dir, exist_ok=True)
    file_url = "file:///" + tmp_html.replace("\\", "/")

    try:
        subprocess.run(
            [
                browser,
                "--headless=new",
                "--disable-gpu",
                "--hide-scrollbars",
                "--window-size=900,465",
                f"--user-data-dir={profile_dir}",
                f"--screenshot={out_png_path}",
                file_url,
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=20,
        )
        return os.path.isfile(out_png_path) and os.path.getsize(out_png_path) > 5000
    except Exception:
        return False


