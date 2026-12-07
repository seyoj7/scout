from __future__ import annotations

import argparse
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
from matplotlib import RcParams
from matplotlib.axes import Axes
from matplotlib.collections import LineCollection, PolyCollection
from matplotlib.figure import Figure

from chart_interactions import ChartInteractions
from data_fetch import fetch_candles
from indicators import simple_moving_average

IST = ZoneInfo("Asia/Kolkata")

DARK_THEME = RcParams(
    {
        "figure.facecolor": "#131722",
        "axes.facecolor": "#181c27",
        "axes.edgecolor": "#363a45",
        "text.color": "#d1d4dc",
        "xtick.color": "#d1d4dc",
        "ytick.color": "#d1d4dc",
        "grid.color": "#787b86",
        "legend.facecolor": "#181c27",
        "legend.edgecolor": "#363a45",
        "savefig.facecolor": "auto",
    }
)


def _draw_candles(
    ax: Axes,
    candles: list[dict],
    symbol: str,
    exchange: str,
    interval: str,
) -> None:
    times = [datetime.fromtimestamp(candle["time"], tz=IST) for candle in candles]
    x_values = mdates.date2num(times)
    spacing = (x_values[-1] - x_values[0]) / max(len(x_values) - 1, 1)
    candle_width = spacing * 0.7
    wick_segments: dict[str, list[list[tuple[float, float]]]] = {}
    doji_segments: dict[str, list[list[tuple[float, float]]]] = {}
    body_vertices: dict[str, list[list[tuple[float, float]]]] = {}
    for x, candle in zip(x_values, candles):
        rising = candle["close"] >= candle["open"]
        color = "#26a69a" if rising else "#ef5350"
        wick_segments.setdefault(color, []).append(
            [(x, candle["low"]), (x, candle["high"])]
        )
        body_bottom = min(candle["open"], candle["close"])
        body_height = abs(candle["close"] - candle["open"])
        if body_height == 0:
            doji_segments.setdefault(color, []).append(
                [
                    (x - candle_width / 2, body_bottom),
                    (x + candle_width / 2, body_bottom),
                ]
            )
        else:
            body_vertices.setdefault(color, []).append(
                [
                    (x - candle_width / 2, body_bottom),
                    (x + candle_width / 2, body_bottom),
                    (x + candle_width / 2, body_bottom + body_height),
                    (x - candle_width / 2, body_bottom + body_height),
                ]
            )

    # Collections keep the candle layer to a handful of artists, so interactive
    # pan and zoom do not need to redraw thousands of individual patches/lines.
    for color, segments in wick_segments.items():
        ax.add_collection(LineCollection(segments, colors=color, linewidths=1))
    for color, segments in doji_segments.items():
        ax.add_collection(LineCollection(segments, colors=color, linewidths=1.5))
    for color, vertices in body_vertices.items():
        ax.add_collection(
            PolyCollection(
                vertices,
                facecolors=color,
                edgecolors=color,
                linewidths=0.8,
            )
        )

    sma_50 = simple_moving_average(candles, 50)
    valid_values = [
        (x, value) for x, value in zip(x_values, sma_50) if value is not None
    ]
    if valid_values:
        ax.plot(
            [point[0] for point in valid_values],
            [point[1] for point in valid_values],
            color="#42a5f5",
            linewidth=1.4,
            label="SMA 50",
            zorder=3,
        )

    # Keep a small border around the candles while using more of the available
    # chart area.
    ax.margins(x=0.01, y=0.10)
    left_limit, right_limit = ax.get_xlim()
    ax.set_xlim(left=left_limit, right=right_limit + spacing * 15)

    handles, labels = ax.get_legend_handles_labels()
    unique = dict(zip(labels, handles))
    if unique:
        ax.legend(unique.values(), unique.keys(), loc="upper left")
    exchange_name = "Hyperliquid" if exchange == "hype" else "Binance"
    ax.set_title(
        f"{symbol} \u00b7 {interval} \u00b7 {len(candles)} candles", loc="left"
    )
    ax.set_title(f"Exchange: {exchange_name}", loc="right")
    ax.yaxis.tick_right()
    ax.format_xdata = lambda x: mdates.num2date(x, tz=IST).strftime("%d-%b-%y %I:%M %p")
    ax.format_ydata = lambda y: f"{y:,.2f}"
    ax.grid(True, alpha=0.2)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d-%b-%y", tz=IST))
    ax.tick_params(axis="x", labelrotation=0)


def plot_candles(
    candles: list[dict],
    symbol: str,
    exchange: str,
    interval: str,
    output: str | None = None,
) -> None:
    plot_timeframes([(interval, candles)], symbol, exchange, output)


def plot_timeframes(
    timeframes: list[tuple[str, list[dict]]],
    symbol: str,
    exchange: str,
    output: str | None = None,
) -> None:
    """Display timeframe panels or save them together as one image."""
    with plt.style.context("dark_background"), plt.rc_context(DARK_THEME):
        fig, axes = _create_figure(len(timeframes))
        for ax, (interval, candles) in zip(axes, timeframes):
            _draw_candles(ax, candles, symbol, exchange, interval)
        fig.tight_layout()
        if output:
            fig.savefig(output, dpi=160, bbox_inches="tight")
            print(f"Saved chart to {output}")
            plt.close(fig)
        else:
            ChartInteractions(fig, axes)
            plt.show()


def _create_figure(count: int) -> tuple[Figure, list[Axes]]:
    """Stack charts in pairs, letting an unpaired final chart fill its column."""
    rows, columns = min(count, 2), (count + 1) // 2
    figsize = (14, 7 if count == 1 else 10) if count <= 2 else (7 * columns, 10)
    fig = plt.figure(figsize=figsize)
    grid = fig.add_gridspec(rows, columns)
    axes: list[Axes] = []
    for index in range(count):
        # Fill each column top to bottom. An unpaired chart fills its column.
        if count % 2 and index == count - 1:
            ax = fig.add_subplot(grid[:, index // 2])
        else:
            ax = fig.add_subplot(grid[index % 2, index // 2])
        axes.append(ax)
    return fig, axes


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Fetch candles and plot them."
    )
    parser.add_argument("--exchange", choices=("binance", "hype"), default="binance")
    parser.add_argument(
        "--symbol",
        default="BTCUSDT",
        help="Market symbol, e.g. BTCUSDT, ETHUSDT, SOLUSDT",
    )
    parser.add_argument(
        "--interval", nargs="+", default=["1d"],
        help="One or more candle intervals, e.g. --interval 4h 1h",
    )
    parser.add_argument(
        "--limit", type=int, default=1000, help="Number of candles to display (default: 1000)"
    )
    parser.add_argument(
        "--output", help="Save image to a file instead of opening a window"
    )
    args = parser.parse_args()

    if args.limit < 1:
        parser.error("--limit must be at least 1")
    try:
        symbol = args.symbol.upper()
        timeframes = []
        for interval in dict.fromkeys(args.interval):
            candles = fetch_candles(args.exchange, symbol, interval, args.limit)
            if not candles:
                raise ValueError(f"No candles returned for {symbol} ({interval})")
            timeframes.append((interval, candles))
            print(
                f"Loaded {len(candles)} chart candles for {symbol} "
                f"({args.exchange}, {interval})."
            )
    except (RuntimeError, KeyError, TypeError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    plot_timeframes(
        timeframes,
        symbol,
        args.exchange,
        args.output,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
