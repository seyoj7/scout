"""Crosshair overlays, cached zoom redraws, and draggable price scales."""

from __future__ import annotations

import math

from matplotlib.axes import Axes
from matplotlib.backend_bases import DrawEvent, Event, MouseEvent, RendererBase
from matplotlib.backend_tools import Cursors
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.transforms import Bbox

CURSOR_INTERVAL_MS = 50
ZOOM_INTERVAL_MS = 16


def _raster_canvas(fig: Figure) -> FigureCanvasAgg | None:
    canvas = fig.canvas
    return canvas if isinstance(canvas, FigureCanvasAgg) and canvas.supports_blit else None


class Crosshair:
    """Share one cursor across panels without caching cursor pixels as chart data."""

    def __init__(self, fig: Figure, axes: list[Axes]) -> None:
        self.canvas = fig.canvas
        self.axes = axes
        self.raster = _raster_canvas(fig)
        self.background = None
        self.pending: tuple[float, float] | None = None
        self.scheduled = False
        self.visible = False
        self.lines: list[tuple[Axes, Line2D, Line2D]] = []
        for ax in axes:
            left, right = ax.get_xlim()
            bottom, top = ax.get_ylim()
            horizontal = ax.axhline(
                (bottom + top) / 2,
                visible=False, animated=self.raster is not None,
                color="#909090", linewidth=0.8, linestyle=":",
            )
            vertical = ax.axvline(
                (left + right) / 2,
                visible=False, animated=self.raster is not None,
                color="#909090", linewidth=0.8, linestyle=":",
            )
            self.lines.append((ax, horizontal, vertical))
        self.timer = self.canvas.new_timer(interval=CURSOR_INTERVAL_MS)
        self.timer.single_shot = True
        self.timer.add_callback(self._render)

    def on_draw(self, event: DrawEvent) -> None:
        for ax, horizontal, vertical in self.lines:
            horizontal.set_clip_box(ax.bbox.padded(-2))
            vertical.set_clip_box(ax.bbox.padded(-2))
        if self.raster is not None:
            self.background = self.raster.copy_from_bbox(self.canvas.figure.bbox)
            self.visible = False

    def on_move(self, event: MouseEvent) -> None:
        if (
            event.inaxes not in self.axes or event.xdata is None or event.ydata is None
            or self.canvas.widgetlock.locked()
        ):
            self.clear()
            return
        self.pending = (event.xdata, event.ydata)
        if not self.scheduled:
            self.scheduled = True
            self.timer.start()

    def _render(self) -> None:
        self.scheduled = False
        if self.pending is None:
            return
        x, y = self.pending
        self.pending = None
        if self.raster is not None and self.background is not None:
            self.raster.restore_region(self.background)
        for ax, horizontal, vertical in self.lines:
            horizontal.set_ydata((y, y))
            vertical.set_xdata((x, x))
            horizontal.set_visible(True)
            vertical.set_visible(True)
            if self.raster is not None:
                ax.draw_artist(horizontal)
                ax.draw_artist(vertical)
        self.visible = True
        if self.raster is not None:
            self.canvas.blit()
        else:
            self.canvas.draw_idle()

    def clear(self, event: Event | None = None, *, redraw: bool = True) -> None:
        self.timer.stop()
        self.scheduled = False
        self.pending = None
        for _, horizontal, vertical in self.lines:
            horizontal.set_visible(False)
            vertical.set_visible(False)
        if self.visible:
            if self.raster is not None and self.background is not None:
                self.raster.restore_region(self.background)
                if redraw:
                    self.canvas.blit()
            elif redraw:
                self.canvas.draw_idle()
        self.visible = False


class _PanelRedraw:
    """Coalesce viewport changes and repaint only the affected chart regions."""

    def __init__(self, fig: Figure, axes: list[Axes], crosshair: Crosshair) -> None:
        self.fig = fig
        self.axes = axes
        self.crosshair = crosshair
        self.canvas = fig.canvas
        self.original_draw_idle = self.canvas.draw_idle
        self.raster = _raster_canvas(fig)
        self.background = None
        self.background_size = None
        self.renderer: RendererBase | None = None
        self.panel_bounds: dict[Axes, Bbox] = {}
        self.rendered_views = {}
        self.pending_axes: set[Axes] = set()
        self.refreshing: set[Axes] | None = None
        self.scheduled = False
        self.timer = self.canvas.new_timer(interval=ZOOM_INTERVAL_MS)
        self.timer.single_shot = True
        self.timer.add_callback(self.flush)

    def request(self, ax: Axes) -> None:
        self.pending_axes.add(ax)
        if not self.scheduled:
            self.scheduled = True
            self.timer.start()

    def draw_idle(self, *args, **kwargs) -> None:
        changed = [
            ax for ax in self.axes
            if self.rendered_views.get(ax) != (ax.get_xlim(), ax.get_ylim())
        ]
        can_repaint = (
            self.raster is not None and self.background is not None
            and self.background_size == tuple(self.fig.bbox.bounds)
        )
        if can_repaint and (changed or self.canvas.widgetlock.locked()):
            for ax in changed:
                self.request(ax)
        else:
            self.original_draw_idle(*args, **kwargs)

    def flush(self) -> None:
        self.scheduled = False
        changed = set(self.pending_axes)
        self.pending_axes.clear()
        if not changed:
            return
        # An overlay must never become part of another panel's cached background.
        self.crosshair.clear(redraw=False)
        if self.raster is None or self.background is None or self.renderer is None:
            self.original_draw_idle()
            return
        dirty, repaint = self._dirty_region(changed)
        if dirty is not None:
            self._repaint(dirty, repaint)
        self.refreshing = repaint
        try:
            event = DrawEvent("draw_event", self.canvas, self.renderer)
            self.canvas.callbacks.process("draw_event", event)
        finally:
            self.refreshing = None

    def _dirty_region(self, changed: set[Axes]) -> tuple[Bbox | None, set[Axes]]:
        bounds_to_clear = []
        for ax in changed:
            time_changed = self.rendered_views.get(ax, (None, None))[0] != ax.get_xlim()
            bounds = (
                ax.get_tightbbox(self.renderer) if time_changed
                else ax.yaxis.get_tightbbox(self.renderer)
            )
            if bounds is not None:
                previous = self.panel_bounds.get(ax, bounds)
                bounds_to_clear.extend([previous, bounds])
                self.panel_bounds[ax] = Bbox.union([previous, bounds])
        if not bounds_to_clear:
            return None, changed
        dirty = Bbox.union(bounds_to_clear).padded(3)
        repaint = set(changed)
        # A narrower window can make neighbouring labels overlap the dirty region.
        while True:
            neighbours = [
                ax for ax in self.axes if ax not in repaint
                and ax in self.panel_bounds and self.panel_bounds[ax].overlaps(dirty)
            ]
            if not neighbours:
                break
            repaint.update(neighbours)
            dirty = Bbox.union(
                [dirty] + [self.panel_bounds[ax] for ax in neighbours]
            ).padded(3)
        return Bbox.intersection(dirty, self.fig.bbox), repaint

    def _repaint(self, dirty: Bbox, repaint: set[Axes]) -> None:
        if self.raster is None or self.background is None:
            return
        # Agg buffers use a top-left origin; Matplotlib axes use a bottom-left origin.
        self.raster.restore_region(
            self.background,
            bbox=(
                math.floor(dirty.x0), math.floor(self.fig.bbox.y1 - dirty.y1),
                math.ceil(dirty.x1), math.ceil(self.fig.bbox.y1 - dirty.y0),
            ),
            xy=(0, 0),
        )
        for ax in self.axes:
            if ax in repaint:
                self.fig.draw_artist(ax)
        self.canvas.blit(dirty)

    def on_draw(self, event: DrawEvent) -> None:
        self.renderer = event.renderer
        size = tuple(self.fig.bbox.bounds)
        if self.raster is not None and size != self.background_size:
            current = self.raster.copy_from_bbox(self.fig.bbox)
            self.fig.patch.draw(self.renderer)
            self.background = self.raster.copy_from_bbox(self.fig.bbox)
            self.raster.restore_region(current)
            self.background_size = size
        for ax in self.axes if self.refreshing is None else self.refreshing:
            self.rendered_views[ax] = (ax.get_xlim(), ax.get_ylim())
            if self.refreshing is None:
                bounds = ax.get_tightbbox(self.renderer)
                if bounds is not None:
                    self.panel_bounds[ax] = bounds

    def close(self) -> None:
        self.timer.stop()
        self.pending_axes.clear()


class _PriceScale:
    """Handle price-label hit testing, vertical dragging, and wheel scaling."""

    def __init__(self, fig: Figure, axes: list[Axes], redraw: _PanelRedraw) -> None:
        self.canvas = fig.canvas
        self.axes = axes
        self.redraw = redraw
        self.hit_areas: dict[Axes, Bbox] = {}
        self.drag: tuple[Axes, float, tuple[float, float]] | None = None
        self.hovering = False
        self.owner = object()

    def on_draw(self, event: DrawEvent) -> None:
        if self.redraw.refreshing is None:
            self.hit_areas.clear()
        for ax in self.axes if self.redraw.refreshing is None else self.redraw.refreshing:
            labels = ax.yaxis.get_tightbbox(event.renderer)
            if labels is not None:
                self.hit_areas[ax] = Bbox.from_extents(
                    ax.bbox.x1, ax.bbox.y0, labels.x1 + 8, ax.bbox.y1
                )

    def _axis_at(self, event: MouseEvent) -> Axes | None:
        if event.x is not None and event.y is not None:
            for ax, bounds in self.hit_areas.items():
                if bounds.contains(event.x, event.y):
                    return ax
        return None

    def _set_hover(self, active: bool) -> None:
        if active != self.hovering:
            self.canvas.set_cursor(Cursors.RESIZE_VERTICAL if active else Cursors.POINTER)
            self.hovering = active

    def _scale(self, ax: Axes, limits: tuple[float, float], exponent: float) -> None:
        low, high = limits
        factor = math.exp(max(-10, min(10, exponent)))
        center = low / 2 + high / 2
        half_range = (high - low) / 2 * factor
        bottom, top = center - half_range, center + half_range
        if math.isfinite(bottom) and math.isfinite(top) and bottom != top:
            ax.set_ylim(bottom, top)
            self.redraw.request(ax)

    def on_press(self, event: MouseEvent) -> None:
        if event.button != 1 or not self.canvas.widgetlock.available(self.owner):
            return
        ax = self._axis_at(event)
        if ax is not None:
            self.canvas.widgetlock(self.owner)
            self.drag = (ax, event.y, ax.get_ylim())
            self._set_hover(True)

    def on_move(self, event: MouseEvent) -> None:
        if self.drag is not None and event.y is not None:
            ax, start_y, limits = self.drag
            distance = (event.y - start_y) / max(ax.bbox.height, 1)
            self._scale(ax, limits, -distance * 2)
        elif self.canvas.widgetlock.available(self.owner):
            self._set_hover(self._axis_at(event) is not None)

    def on_release(self, event: Event) -> None:
        if self.drag is not None:
            self.redraw.timer.stop()
            self.redraw.flush()
            self.drag = None
            self.canvas.widgetlock.release(self.owner)
        self._set_hover(False)

    def on_scroll(self, event: MouseEvent) -> None:
        if self.drag is not None or not self.canvas.widgetlock.available(self.owner):
            return
        ax = self._axis_at(event)
        if ax is not None:
            self._scale(ax, ax.get_ylim(), -event.step * 0.15)

    def close(self) -> None:
        if self.canvas.widgetlock.isowner(self.owner):
            self.canvas.widgetlock.release(self.owner)
        self.drag = None


class ChartInteractions:
    """Own interaction state and its event connections for one chart window."""

    def __init__(self, fig: Figure, axes: list[Axes]) -> None:
        self.canvas = fig.canvas
        self.crosshair = Crosshair(fig, axes)
        self.redraw = _PanelRedraw(fig, axes, self.crosshair)
        self.price_scale = _PriceScale(fig, axes, self.redraw)
        connect = self.canvas.mpl_connect
        self.connections = [
            connect("draw_event", self.crosshair.on_draw),
            connect("draw_event", self.redraw.on_draw),
            connect("draw_event", self.price_scale.on_draw),
            connect("motion_notify_event", self.crosshair.on_move),
            connect("motion_notify_event", self.price_scale.on_move),
            connect("button_press_event", self.price_scale.on_press),
            connect("button_release_event", self.price_scale.on_release),
            connect("figure_leave_event", self.crosshair.clear),
            connect("figure_leave_event", self.price_scale.on_release),
            connect("scroll_event", self.price_scale.on_scroll),
            connect("close_event", self.close),
        ]
        self.canvas.draw()
        # This bound method also keeps the interaction owner alive with the canvas.
        self.canvas.draw_idle = self._draw_idle

    def _draw_idle(self, *args, **kwargs) -> None:
        self.redraw.draw_idle(*args, **kwargs)

    def close(self, event: Event | None = None) -> None:
        self.canvas.draw_idle = self.redraw.original_draw_idle
        self.crosshair.clear(redraw=False)
        self.redraw.close()
        self.price_scale.close()
        for connection in self.connections:
            self.canvas.mpl_disconnect(connection)
        self.connections.clear()
