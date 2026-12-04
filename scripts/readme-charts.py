#!/usr/bin/env python3
"""Draw the README's charts as SVG from the measured data in docs/assets/data/ (Python 3 standard library only).

    python3 scripts/readme-charts.py        # writes docs/assets/chart-*.svg

- chart-forecast-exact.svg: the 12 helper harvests of 4 Dec 2026 where wheat, wood and stone came out exactly as
  forecast; per harvest the forecast (bar; gold: its p10 to p90 range) and the game (marker).
- chart-forecast-all.svg: all 31 helper harvests of that day at a fixed frame time: game minus forecast.
- chart-harvest-time.svg: harvest jobs of the helper .exe, normal frame time against the fast harvest.
- chart-search-speed.svg: layouts tried a second on one core, hand aim against helper aim, browser against native.

Every number is read from docs/assets/data/*.json; nothing is typed in here.
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / 'docs/assets/data'
OUT = ROOT / 'docs/assets'

# the site's own colours (web/app/src/styles/tokens.css)
BG, PANEL, LINE, GRID = '#17110c', '#201811', '#3a2c20', '#2a2017'
INK, INK2, INK3 = '#f1e6cc', '#cdbd9c', '#a3927a'
RES = {'wheat': '#cfa53d', 'wood': '#4f8d46', 'stone': '#8d887f', 'gold': '#e9b84b'}
EMBER, SKY, SEAM2 = '#ff7c48', '#8ec5ff', '#6f5442'
FONT = "font-family=\"'Segoe UI', Helvetica, Arial, sans-serif\""


def esc(s):
    return str(s).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def text(x, y, s, size=13.0, fill=INK, anchor='start', weight='normal'):
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}" text-anchor="{anchor}" '
            f'font-weight="{weight}">{esc(s)}</text>')


def svg(w, h, body, title):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" {FONT} '
            f'role="img" aria-label="{esc(title)}">\n<title>{esc(title)}</title>\n'
            f'<rect width="{w}" height="{h}" rx="12" fill="{BG}"/>\n' + '\n'.join(body) + '\n</svg>\n')


def bar(x, y, w, h, fill, r=3, extra=''):
    """A bar whose top corners are rounded, anchored square on its baseline."""
    h = max(h, 0.0)
    r = min(r, w / 2, h)
    if h <= 0:
        return ''
    return (f'<path d="M{x:.1f},{y + h:.1f} V{y + r:.1f} Q{x:.1f},{y:.1f} {x + r:.1f},{y:.1f} H{x + w - r:.1f} '
            f'Q{x + w:.1f},{y:.1f} {x + w:.1f},{y + r:.1f} V{y + h:.1f} Z" fill="{fill}" {extra}/>')


def hbar(x, y, w, h, fill, r=3, extra=''):
    """A horizontal bar whose right corners are rounded."""
    r = min(r, h / 2, w)
    if w <= 0:
        return ''
    return (f'<path d="M{x:.1f},{y:.1f} H{x + w - r:.1f} Q{x + w:.1f},{y:.1f} {x + w:.1f},{y + r:.1f} V{y + h - r:.1f} '
            f'Q{x + w:.1f},{y + h:.1f} {x + w - r:.1f},{y + h:.1f} H{x:.1f} Z" fill="{fill}" {extra}/>')


def nice_max(v):
    for step in (10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 2500, 5000):
        if v <= step * 4:
            return step * -(-v // step), step
    return v, v


def forecast_exact():
    d = json.loads((DATA / 'forecast-4dec.json').read_text())
    hs = [h for h in d['harvests'] if h['exact']]
    W, left, right, top = 920, 120, 24, 96
    ph, gap = 112, 22
    cols = len(hs)
    cw = (W - left - right) / cols
    H = top + 4 * (ph + gap) + 34
    title = (f'Forecast against the game: the {cols} helper harvests of 4 Dec 2026 that came out exact on wheat, '
             'wood and stone')
    b = [text(24, 34, 'Forecast vs game, 4 Dec 2026', 20, INK, weight='bold'),
         text(24, 58, f'The {cols} helper harvests (of 31) where wheat, wood and stone matched the forecast exactly. '
              'Gold is a range: the game rolls each Gold Mine hit.', 13, INK3)]
    # legend
    lx = 24
    for q, res in enumerate(('wheat', 'wood', 'stone')):
        b.append(f'<rect x="{lx + q * 5}" y="70" width="5" height="10" fill="{RES[res]}"/>')
    b.append(text(lx + 20, 80, 'forecast', 12, INK2))
    b.append(f'<line x1="{lx + 90}" y1="75" x2="{lx + 110}" y2="75" stroke="{INK}" stroke-width="3"/>')
    b.append(text(lx + 116, 80, 'game', 12, INK2))
    b.append(f'<rect x="{lx + 170}" y="70" width="14" height="10" rx="2" fill="{RES["gold"]}" opacity="0.35"/>')
    b.append(text(lx + 190, 80, 'gold forecast, p10 to p90', 12, INK2))
    b.append(f'<circle cx="{lx + 360}" cy="75" r="4.5" fill="{INK}" stroke="{BG}" stroke-width="2"/>')
    b.append(text(lx + 370, 80, 'gold in the game', 12, INK2))
    for i, res in enumerate(d['resources']):
        y0 = top + i * (ph + gap)
        vmax = max(max(h['forecast'][res]['p90'], h['game'][res]) for h in hs)
        top_v, _ = nice_max(vmax)
        sc = (ph - 6) / top_v
        b.append(f'<rect x="{left - 8}" y="{y0 - 6}" width="{W - left - right + 16}" height="{ph + 12}" rx="8" fill="{PANEL}"/>')
        b.append(text(24, y0 + ph / 2 + 5, res.capitalize(), 15, RES[res], weight='bold'))
        b.append(text(left - 14, y0 + 10, f'{top_v:,.0f}', 11, INK3, 'end'))
        b.append(text(left - 14, y0 + ph + 3, '0', 11, INK3, 'end'))
        b.append(f'<line x1="{left}" y1="{y0 + ph:.1f}" x2="{W - right}" y2="{y0 + ph:.1f}" stroke="{LINE}"/>')
        b.append(f'<line x1="{left}" y1="{y0 + ph - top_v * sc:.1f}" x2="{W - right}" y2="{y0 + ph - top_v * sc:.1f}" '
                 f'stroke="{GRID}" stroke-dasharray="3 4"/>')
        for k, h in enumerate(hs):
            cx = left + cw * k + cw / 2
            bw = min(34, cw * 0.55)
            f, g = h['forecast'][res], h['game'][res]
            tip = f"{h['time']} {res}: forecast {f['median']:g}"
            if res == 'gold':
                ya, yb = y0 + ph - f['p90'] * sc, y0 + ph - f['p10'] * sc
                tip = f"{h['time']} gold: forecast {f['median']:.0f} ({f['p10']:.0f} to {f['p90']:.0f}), game {g}"
                b.append(f'<g><title>{esc(tip)}</title>'
                         f'<rect x="{cx - bw / 2:.1f}" y="{ya:.1f}" width="{bw:.1f}" height="{yb - ya:.1f}" rx="3" '
                         f'fill="{RES[res]}" opacity="0.35"/>'
                         f'<line x1="{cx - bw / 2:.1f}" y1="{y0 + ph - f["median"] * sc:.1f}" x2="{cx + bw / 2:.1f}" '
                         f'y2="{y0 + ph - f["median"] * sc:.1f}" stroke="{RES[res]}" stroke-width="2"/>'
                         f'<circle cx="{cx:.1f}" cy="{y0 + ph - g * sc:.1f}" r="4.5" fill="{INK}" stroke="{BG}" '
                         f'stroke-width="2"/></g>')
            else:
                tip += f', game {g}'
                yt = y0 + ph - f['median'] * sc
                b.append(f'<g><title>{esc(tip)}</title>' + bar(cx - bw / 2, yt, bw, f['median'] * sc, RES[res]) +
                         f'<line x1="{cx - bw / 2 - 4:.1f}" y1="{y0 + ph - g * sc:.1f}" x2="{cx + bw / 2 + 4:.1f}" '
                         f'y2="{y0 + ph - g * sc:.1f}" stroke="{INK}" stroke-width="3" stroke-linecap="round"/></g>')
                if g == max(x['game'][res] for x in hs):
                    b.append(text(cx, yt - 6, f'{g:,}', 11, INK2, 'middle'))
    ya = top + 4 * (ph + gap) - gap + 22
    for k, h in enumerate(hs):
        b.append(text(left + cw * k + cw / 2, ya, h['time'], 11, INK3, 'middle'))
    return svg(W, H, b, title)


def forecast_all():
    d = json.loads((DATA / 'forecast-4dec.json').read_text())
    hs = d['harvests']
    res3 = ['wheat', 'wood', 'stone']
    W, left, right, top = 920, 120, 24, 96
    ph, gap = 70, 14
    cw = (W - left - right) / len(hs)
    lim = 25
    H = top + 3 * (ph + gap) + 30
    exact = sum(h['exact'] for h in hs)
    title = f'Game minus forecast for all {len(hs)} helper harvests of 4 Dec 2026: {exact} exact on wheat, wood and stone'
    b = [text(24, 34, f'Every helper harvest that day: {exact} of {len(hs)} exact', 20, INK, weight='bold'),
         text(24, 58, 'Game minus forecast, per harvest. A dot on the line is a resource forecast to the unit.', 13, INK3)]
    b.append(f'<circle cx="31" cy="76" r="4.5" fill="{INK2}"/>')
    b.append(text(42, 80, 'exact on all three', 12, INK2))
    b.append(f'<circle cx="171" cy="76" r="4" fill="none" stroke="{INK2}" stroke-width="1.6"/>')
    b.append(text(182, 80, 'not', 12, INK2))
    for i, res in enumerate(res3):
        y0 = top + i * (ph + gap)
        mid = y0 + ph / 2
        sc = (ph / 2 - 6) / lim
        b.append(f'<rect x="{left - 8}" y="{y0}" width="{W - left - right + 16}" height="{ph}" rx="8" fill="{PANEL}"/>')
        b.append(text(24, mid + 5, res.capitalize(), 15, RES[res], weight='bold'))
        b.append(text(left - 14, mid + 4, '0', 11, INK3, 'end'))
        b.append(text(left - 14, y0 + 14, f'+{lim}', 11, INK3, 'end'))
        b.append(text(left - 14, y0 + ph - 4, f'-{lim}', 11, INK3, 'end'))
        b.append(f'<line x1="{left}" y1="{mid}" x2="{W - right}" y2="{mid}" stroke="{LINE}"/>')
        for k, h in enumerate(hs):
            cx = left + cw * k + cw / 2
            e = h['game'][res] - h['forecast'][res]['median']
            y = mid - max(-lim, min(lim, e)) * sc
            tip = f"{h['time']} {res}: forecast {h['forecast'][res]['median']:g}, game {h['game'][res]} ({e:+g})"
            if h['exact']:
                dot = f'<circle cx="{cx:.1f}" cy="{y:.1f}" r="4.5" fill="{RES[res]}"/>'
            else:
                dot = f'<circle cx="{cx:.1f}" cy="{y:.1f}" r="4" fill="{PANEL}" stroke="{RES[res]}" stroke-width="1.8"/>'
            b.append(f'<g><title>{esc(tip)}</title>{dot}</g>')
    ya = top + 3 * (ph + gap) + 6
    for k, h in enumerate(hs):
        if k % 3 == 0:
            b.append(text(left + cw * k + cw / 2, ya, h['time'], 10, INK3, 'middle'))
    return svg(W, H, b, title)


def harvest_time():
    d = json.loads((DATA / 'harvest-time-4dec.json').read_text())
    js = d['jobs']
    W, left, right, top = 920, 210, 70, 96
    rh, gap = 30, 16
    H = top + len(js) * (rh + gap) + 46
    tmax = 70
    sc = (W - left - right) / tmax
    title = 'Harvest job time, from the helper\'s own step log: normal frame time against the fast harvest'
    b = [text(24, 34, 'A harvest, start to finish', 20, INK, weight='bold'),
         text(24, 58, 'Live jobs of the helper .exe on 4 Dec 2026, seconds from its start. '
              'The fast harvest runs the flight at 1/25 s of game time a frame.', 13, INK3)]
    lx = 24
    for lbl, col in (('save, start the game, aim', SEAM2), ('the harvest flight', EMBER), ('read the result', SKY)):
        b.append(f'<rect x="{lx}" y="70" width="14" height="10" rx="2" fill="{col}"/>')
        b.append(text(lx + 20, 80, lbl, 12, INK2))
        lx += 34 + len(lbl) * 6.6
    for t in range(0, tmax + 1, 10):
        x = left + t * sc
        b.append(f'<line x1="{x:.1f}" y1="{top - 6}" x2="{x:.1f}" y2="{top + len(js) * (rh + gap) - gap + 6}" '
                 f'stroke="{GRID}"/>')
        b.append(text(x, top + len(js) * (rh + gap) + 14, f'{t} s', 11, INK3, 'middle'))
    for i, j in enumerate(js):
        y = top + i * (rh + gap)
        name = f"{j['time']} · {'fast harvest' if j['fast'] else 'normal'}"
        sub = ('new layout, game restarted' if j['restart'] else 'same layout') + f" · {j['frame']}"
        b.append(text(left - 12, y + 13, name, 13, INK if j['fast'] else INK2, 'end', 'bold' if j['fast'] else 'normal'))
        b.append(text(left - 12, y + 27, sub, 10.5, INK3, 'end'))
        x0 = left
        segs = [(j['launch'], SEAM2, 'until the launch'), (j['summary'] - j['launch'], EMBER, 'flight'),
                (j['end'] - j['summary'], SKY, 'result read')]
        for k, (s, col, what) in enumerate(segs):
            w = s * sc
            last = k == len(segs) - 1
            shape = (hbar(x0, y, w, rh, col) if last else
                     f'<rect x="{x0:.1f}" y="{y}" width="{max(w - 2, 0):.1f}" height="{rh}" fill="{col}"/>')
            b.append(f'<g><title>{esc(f"{j["time"]} {what}: {s:.1f} s")}</title>{shape}</g>')
            if what == 'flight':
                b.append(text(x0 + w / 2, y + rh / 2 + 4.5, f'{s:.1f} s', 12, BG, 'middle', 'bold'))
            x0 += w
        b.append(text(x0 + 8, y + rh / 2 + 5, f"{j['end']:.0f} s", 13, INK, weight='bold'))
    return svg(W, H, b, title)


def search_speed():
    d = json.loads((DATA / 'search-speed.json').read_text())
    rows = d['rows']
    W, left, right, top = 920, 120, 90, 96
    rh, gap, head, ggap = 24, 6, 26, 14
    vmax = max(r['layouts_per_sec'] for r in rows)
    top_v, step = nice_max(vmax)
    sc = (W - left - right) / top_v
    groups = []
    for r in rows:
        if not groups or groups[-1][0] != r['engine']:
            groups.append((r['engine'], []))
        groups[-1][1].append(r)
    yb = top + sum(head + len(g) * (rh + gap) for _, g in groups) + ggap * (len(groups) - 1)
    H = yb + 34
    title = 'Layouts tried a second on one core: hand aim against helper aim, in the browser and on the helper'
    b = [text(24, 34, 'Search speed, one core', 20, INK, weight='bold'),
         text(24, 58, d['note'], 13, INK3)]
    b.append(f'<rect x="24" y="70" width="14" height="10" rx="2" fill="{INK3}"/>')
    b.append(text(44, 80, 'hand aim: a spread of runs per layout', 12, INK2))
    b.append(f'<rect x="290" y="70" width="14" height="10" rx="2" fill="{RES["gold"]}"/>')
    b.append(text(310, 80, 'helper aim: one exact run per layout', 12, INK2))
    t = 0
    while t <= top_v:
        x = left + t * sc
        b.append(f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{yb}" stroke="{GRID}"/>')
        b.append(text(x, yb + 16, f'{t:,.0f}', 11, INK3, 'middle'))
        t += step
    y = top
    for eng, rs in groups:
        b.append(text(24, y + 17, eng, 14, INK, weight='bold'))
        y += head
        for r in rs:
            col = RES['gold'] if r['aim'] == 'helper' else INK3
            w = r['layouts_per_sec'] * sc
            tip = f"{eng}, {r['aim']} aim: {r['layouts_per_sec']:,} layouts a second (runs: {', '.join(map(str, r['runs']))})"
            b.append(f'<g><title>{esc(tip)}</title>' + hbar(left, y, w, rh, col) + '</g>')
            b.append(text(left + w + 8, y + rh / 2 + 4.5, f"{r['layouts_per_sec']:,}", 13, INK, weight='bold'))
            b.append(text(left - 12, y + rh / 2 + 4.5, f"{r['aim']} aim", 12, INK2, 'end'))
            y += rh + gap
        y += ggap
    return svg(W, H, b, title)


def main():
    out = {'chart-forecast-exact.svg': forecast_exact, 'chart-forecast-all.svg': forecast_all,
           'chart-harvest-time.svg': harvest_time}
    if (DATA / 'search-speed.json').exists():
        out['chart-search-speed.svg'] = search_speed
    for name, fn in out.items():
        (OUT / name).write_text(fn())
        print('wrote', OUT / name)


if __name__ == '__main__':
    main()
