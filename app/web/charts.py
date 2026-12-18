"""Small server-drawn charts for the restaurant and admin dashboards.

The figures are whole numbers (RWF or order counts). This module only turns them into SVG coordinates and short axis
labels, so templates draw without doing any arithmetic. Labels use integer arithmetic only. No JavaScript, no library.
"""
from datetime import timedelta

WIDTH, HEIGHT = 560, 220          # the drawing's own units; the SVG scales to its box
TIP_HALF = 38                     # half the peak label's width, plus a little air
LEFT, RIGHT, TOP, BOTTOM = 44, 12, 14, 30


def by_local_day(rows, utc_offset_minutes):
    """{local date: total} from (aware UTC moment, whole number) rows."""
    offset = timedelta(minutes=utc_offset_minutes)
    totals = {}
    for moment, value in rows:
        day = (moment + offset).date()
        totals[day] = totals.get(day, 0) + int(value)
    return totals


def days(totals, today, count=7):
    """The last `count` days ending today, oldest first: [{'day', 'label', 'value'}], zero where nothing happened."""
    out = []
    for back in range(count - 1, -1, -1):
        day = today - timedelta(days=back)
        out.append({'day': day, 'label': day.strftime('%a'), 'value': int(totals.get(day, 0))})
    return out


def short(value):
    """950, 1.5K, 120K, 1.2M: one decimal at most, rounded down, whole-number arithmetic."""
    value = int(value)
    for size, suffix in ((1_000_000, 'M'), (1_000, 'K')):
        if value >= size:
            tenths = value * 10 // size
            whole, part = divmod(tenths, 10)
            return f'{whole}.{part}{suffix}' if part and whole < 100 else f'{whole}{suffix}'
    return str(value)


def _nice_top(peak, steps=4):
    """The smallest 1, 2, 2.5 or 5 x 10^k step that lets `steps` ticks cover the peak."""
    if peak <= 0:
        return steps, 1
    magnitude = 1
    while magnitude * 10 <= peak:
        magnitude *= 10
    for mult in (1, 2, 5, 10, 20, 50):  # in units of magnitude / 10, so 2.5 stays a whole number below
        step = magnitude * mult // 10 or 1
        if step * steps >= peak:
            return step * steps, step
    step = magnitude * 10
    return step * steps, step


def _frame(series, steps=4):
    peak = max((d['value'] for d in series), default=0)
    top, step = _nice_top(peak, steps)
    plot_h = HEIGHT - TOP - BOTTOM
    ticks = [{'value': step * i, 'label': short(step * i), 'y': round(TOP + plot_h - plot_h * step * i / top, 1)}
             for i in range(steps + 1)]
    return peak, top, plot_h, ticks


def line(series):
    """A line with a soft area under it. Returns points, path, area, ticks, peak and whether anything happened."""
    peak, top, plot_h, ticks = _frame(series)
    plot_w = WIDTH - LEFT - RIGHT
    gap = plot_w / max(len(series) - 1, 1)
    points = []
    for i, d in enumerate(series):
        x = round(LEFT + gap * i, 1)
        y = round(TOP + plot_h - plot_h * d['value'] / top, 1)
        points.append({**d, 'x': x, 'y': y, 'text': short(d['value'])})
    path = 'M' + ' L'.join(f"{p['x']} {p['y']}" for p in points) if points else ''
    base = TOP + plot_h
    area = f"{path} L{points[-1]['x']} {base} L{points[0]['x']} {base} Z" if points else ''
    best = max(points, key=lambda p: (p['value'], p['x'])) if points else None
    if best:  # the label above the peak stays inside the drawing, even on the first or last day
        best = {**best, 'tip_x': min(max(best['x'], TIP_HALF), WIDTH - TIP_HALF)}
    return {'points': points, 'path': path, 'area': area, 'ticks': ticks, 'peak': best, 'has_data': peak > 0,
            'width': WIDTH, 'height': HEIGHT, 'left': LEFT, 'right': WIDTH - RIGHT, 'base': base}


def bars(series):
    """One bar a day. The busiest day is marked so it can stand out."""
    peak, top, plot_h, ticks = _frame(series)
    plot_w = WIDTH - LEFT - RIGHT
    slot = plot_w / max(len(series), 1)
    width = round(slot * .52, 1)
    base = TOP + plot_h
    out, marked = [], False
    for i, d in enumerate(series):
        h = round(plot_h * d['value'] / top, 1)
        is_top = bool(peak) and d['value'] == peak and not marked
        marked = marked or is_top
        out.append({**d, 'x': round(LEFT + slot * i + (slot - width) / 2, 1), 'w': width, 'h': h, 'y': round(base - h, 1),
                    'cx': round(LEFT + slot * i + slot / 2, 1), 'top': is_top, 'text': short(d['value'])})
    return {'bars': out, 'ticks': ticks, 'has_data': peak > 0, 'width': WIDTH, 'height': HEIGHT, 'left': LEFT,
            'right': WIDTH - RIGHT, 'base': base}
