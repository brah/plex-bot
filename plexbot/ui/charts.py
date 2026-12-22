"""Chart images for /plex chart, drawn with matplotlib's object API (posters with Pillow).

The object API (Figure, not pyplot) keeps no global state, so charts can be drawn in a worker
thread: call these through asyncio.to_thread so drawing never blocks the bot. Each returns an
Attachment, or None when there is nothing to draw.
"""

import io
import textwrap
from datetime import date
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.collections import PolyCollection
from matplotlib.dates import AutoDateLocator, ConciseDateFormatter, date2num
from matplotlib.figure import Figure
from matplotlib.offsetbox import AnnotationBbox, OffsetImage
from matplotlib.ticker import MaxNLocator

from plexbot.config import config
from plexbot.ui.images import Attachment, open_image
from plexbot.ui.theme import brand_colour

BACKGROUND = "#1B1B1B"
TEXT = "#DBDEE1"
MUTED = "#949BA4"
GRID = "#3F4147"
PEAK = "#F5C04A"  # the tallest bar, so the answer stands out


def _accent() -> str:
    return f"#{brand_colour():06X}"


def _figure():
    fig = Figure(
        # Discord renders embed images ~430px wide; small canvas at high dpi keeps text crisp.
        figsize=(config.get("charts", "width"), config.get("charts", "height")),
        dpi=config.get("charts", "dpi"),
        facecolor=BACKGROUND,
    )
    ax = fig.add_subplot()
    ax.set_facecolor(BACKGROUND)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.tick_params(colors=MUTED, labelsize=12, length=0, pad=8)
    ax.set_axisbelow(True)
    return fig, ax


def _save(fig: Figure, filename: str) -> Attachment:
    out = io.BytesIO()
    # bbox_inches="tight" measures the same box, but lays the whole chart out once more to do it.
    box = fig.get_tightbbox(FigureCanvasAgg(fig).get_renderer()).padded(0.3)
    fig.savefig(out, format="png", facecolor=fig.get_facecolor(), bbox_inches=box)
    return Attachment(filename, out.getvalue())


def _draw_bars(ax, boxes: Iterable[Tuple[float, float, float, float]], **style) -> None:
    """Bars from (left, bottom, right, top), as one shape: ax.bar draws the same pixels, but slowly,
    as it makes an artist per bar."""
    corners = [
        ((left, bottom), (left, top), (right, top), (right, bottom))
        for left, bottom, right, top in boxes
    ]
    ax.add_collection(PolyCollection(corners, snap=True, **style))
    ax.autoscale_view()


def bar_chart(
    labels: Sequence[str],
    values: Sequence[int],
    *,
    filename: str,
    horizontal: bool = False,
    label_every: int = 1,
    unit: str = "Plays",
) -> Optional[Attachment]:
    """Bars with the peak highlighted. label_every thins out crowded category labels."""
    if not values or not any(values):
        return None
    fig, ax = _figure()
    peak = max(values)
    colours = [PEAK if value == peak else _accent() for value in values]
    ticks, shown = range(0, len(values), label_every), labels[::label_every]
    if horizontal:
        _draw_bars(ax, [(0, y - 0.3, v, y + 0.3) for y, v in enumerate(values)], facecolors=colours)
        ax.set_xlim(left=0)
        ax.set_yticks(ticks, shown)
        ax.invert_yaxis()  # the biggest at the top
        ax.xaxis.grid(True, color=GRID, linewidth=0.8)
        ax.xaxis.set_major_locator(MaxNLocator(integer=True))
        ax.set_xlabel(unit, color=MUTED, fontsize=12)
        ax.tick_params(axis="y", colors=TEXT, labelsize=13)
    else:
        _draw_bars(ax, [(x - 0.35, 0, x + 0.35, v) for x, v in enumerate(values)], facecolors=colours)
        ax.set_ylim(bottom=0)
        ax.set_xticks(ticks, shown)
        ax.yaxis.grid(True, color=GRID, linewidth=0.8)
        ax.yaxis.set_major_locator(MaxNLocator(integer=True))
        ax.set_ylabel(unit, color=MUTED, fontsize=12)
    return _save(fig, filename)


POSTER_WIDTH = 44  # points: the poster under each bar of a poster chart
POSTER_SLOTS = 8  # bars a poster chart has room for; fewer keep the same width, from the left


def poster_chart(
    values: Sequence[float],
    posters: Sequence[Optional[bytes]],
    names: Sequence[str],
    bar_labels: Sequence[str],
    *,
    filename: str,
    unit: str = "Plays",
) -> Optional[Attachment]:
    """A bar per title with its poster beneath (or name without one) and its value on top."""
    if not values or not any(values):
        return None
    fig, ax = _figure()
    peak = max(values)
    positions = list(range(len(values)))
    colours = [PEAK if value == peak else _accent() for value in values]
    bars = ax.bar(positions, values, color=colours, width=0.7)
    ax.bar_label(bars, labels=bar_labels, color=TEXT, fontsize=12, padding=3)
    ax.set_xticks(positions, [""] * len(values))
    ax.set_xlim(-0.5, max(len(values), POSTER_SLOTS) - 0.5)
    ax.set_ylim(0, peak * 1.15)  # room for the top bar's label
    ax.yaxis.grid(True, color=GRID, linewidth=0.8)
    ax.yaxis.set_major_locator(MaxNLocator(integer=True))
    ax.set_ylabel(unit, color=MUTED, fontsize=12)
    under = {"xycoords": ("data", "axes fraction"), "boxcoords": "offset points"}
    for x, (data, name) in enumerate(zip(posters, names, strict=True)):
        poster = open_image(data)
        if poster:
            # OffsetImage draws one image pixel per point, so zoom sets the width in points.
            box = OffsetImage(poster, zoom=POSTER_WIDTH / poster.width)
            ax.add_artist(
                AnnotationBbox(
                    box,
                    (x, 0),
                    xybox=(0, -6),
                    box_alignment=(0.5, 1),
                    frameon=False,
                    pad=0,
                    **under,
                )
            )
        else:
            ax.annotate(
                textwrap.fill(name, 10, max_lines=4),
                (x, 0),
                xycoords=under["xycoords"],
                xytext=(0, -6),
                textcoords="offset points",
                ha="center",
                va="top",
                color=MUTED,
                fontsize=9,
            )
    return _save(fig, filename)


def stacked_day_chart(
    days: Sequence[date],
    series: Dict[str, List[int]],
    colours: Dict[str, str],
    *,
    filename: str,
    width: float = 0.8,
    unit: str = "Plays",
) -> Optional[Attachment]:
    """One stacked bar per date (a segment per series), with a legend; empty series are left out.
    width is in days: 0.8 for daily bars, 5.6 for weekly ones."""
    drawn = {name: values for name, values in series.items() if any(values)}
    if not days or not drawn:
        return None
    fig, ax = _figure()
    ax.xaxis_date()
    lefts, bottoms = date2num(days) - width / 2, [0] * len(days)
    for name, values in drawn.items():
        tops = [b + v for b, v in zip(bottoms, values, strict=True)]
        boxes = zip(lefts, bottoms, lefts + width, tops, strict=True)
        _draw_bars(ax, boxes, label=name, facecolors=colours.get(name, TEXT))
        bottoms = tops
    ax.set_ylim(bottom=0)
    _date_axis(ax, unit, len(drawn))
    return _save(fig, filename)


def line_chart(
    days: Sequence[date],
    series: Dict[str, List[int]],
    colours: Dict[str, str],
    *,
    filename: str,
    unit: str,
) -> Optional[Attachment]:
    """A line per series over dates, from zero, with a legend; empty series are left out."""
    drawn = {name: values for name, values in series.items() if any(values)}
    if not days or not drawn:
        return None
    fig, ax = _figure()
    for name, values in drawn.items():
        # Steps, not slopes: a count changes on the day something is added, not gradually.
        ax.plot(
            days,
            values,
            label=name,
            color=colours.get(name, TEXT),
            linewidth=2.5,
            drawstyle="steps-post",
        )
    ax.set_ylim(bottom=0)
    _date_axis(ax, unit, len(drawn))
    return _save(fig, filename)


def _date_axis(ax, unit: str, series: int) -> None:
    """Dates along the bottom, a gridded count up the side, and the legend above the plot."""
    locator = AutoDateLocator()
    ax.xaxis.set_major_locator(locator)
    ax.xaxis.set_major_formatter(ConciseDateFormatter(locator))
    ax.xaxis.get_offset_text().set_visible(False)  # "2026-Oct" in the corner; embed names window
    ax.yaxis.grid(True, color=GRID, linewidth=0.8)
    ax.yaxis.set_major_locator(MaxNLocator(integer=True))
    ax.set_ylabel(unit, color=MUTED, fontsize=12)
    # Above the plot, so it never sits on a bar or a line.
    ax.legend(
        frameon=False,
        labelcolor=TEXT,
        fontsize=12,
        loc="lower left",
        bbox_to_anchor=(0, 1),
        ncols=series,
        borderaxespad=0.2,
    )
