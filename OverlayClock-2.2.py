#!/usr/bin/python3
"""Overlay Clock 2.2 for Cinnamon on X11. Run with --install, --settings or --restore."""
import argparse
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time

# Keep GTK's own font and color dialogs in English as well.
os.environ["LANGUAGE"] = "en"
os.environ["LC_MESSAGES"] = "C"
if os.environ.get("DISPLAY"):
    os.environ.setdefault("GDK_BACKEND", "x11")

import gi
try:
    import cairo
except ImportError:
    sys.exit("Cairo is missing. To install it, run sudo apt install python3-cairo python3-gi-cairo")
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango, PangoCairo

HOME = Path.home()
SCRIPT = HOME / "overlay-clock.py"
FOLDER = Path(GLib.get_user_config_dir()) / "overlay-clock"
CONFIG = FOLDER / "settings.json"
LAUNCHER = Path(GLib.get_user_data_dir()) / "applications" / "overlay-clock-settings.desktop"
DEFAULT = dict(font="Noto Sans", size=32, color="#ffffff", opacity=100,
               seconds=False, anchor=8, x=5, y=18, monitor=-1, mode="above",
               edge="bottom", delay=800, passthrough=False, locked=False, trim_vertical=False)
EDGES = {"bottom": "Bottom", "right": "Right", "top": "Top", "left": "Left"}
MODES = {"above": "Always on top", "below": "Below other windows",
         "slide": "Auto-hide"}
ANCHORS = ["Top left", "Top center", "Top right", "Center left", "Center",
           "Center right", "Bottom left", "Bottom center", "Bottom right"]


def atomic(path, data, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        tmp = Path(out.name)
        try:
            out.write(data)
            out.flush()
            os.fchmod(out.fileno(), mode)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def read_config():
    cfg = DEFAULT.copy()
    try:
        raw = json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return cfg
    if not isinstance(raw, dict):
        return cfg
    for key, default in DEFAULT.items():
        if type(raw.get(key)) is type(default):
            cfg[key] = raw[key]
    for key, low, high in (("opacity", 0, 100), ("size", 6, 200), ("anchor", 0, 8),
                           ("delay", 0, 5000), ("monitor", -1, 99),
                           ("x", -32768, 32768), ("y", -32768, 32768)):
        cfg[key] = max(low, min(cfg[key], high))
    if cfg["edge"] not in EDGES:
        cfg["edge"] = DEFAULT["edge"]
    if cfg["mode"] not in MODES:
        cfg["mode"] = DEFAULT["mode"]
    if not re.fullmatch(r"#[a-fA-F0-9]{6}", cfg["color"]):
        cfg["color"] = DEFAULT["color"]
    if not cfg["font"].strip() or len(cfg["font"]) > 256 or "\0" in cfg["font"]:
        cfg["font"] = DEFAULT["font"]
    return cfg


def monitor_rect(display, index):
    m = display.get_monitor(index) if 0 <= index < display.get_n_monitors() else None
    m = m or display.get_primary_monitor() or display.get_monitor(0)
    g = m.get_geometry()
    return g.x, g.y, g.width, g.height


def position(rect, size, anchor, dx, dy):
    def axis(origin, room, side, gap):
        room = max(0, room)
        offset = (gap, room // 2 + gap, room - gap)[side]
        return origin + max(0, min(room, offset))
    x, y, w, h = rect
    return (axis(x, w - size[0], anchor % 3, dx),
            axis(y, h - size[1], anchor // 3, dy))


def drag_offsets(rect, size, anchor, x, y):
    def gap(pos, room, side):
        room = max(0, room)
        pos = max(0, min(room, pos))
        return (pos, pos - room // 2, room - pos)[side]
    return (gap(x - rect[0], rect[2] - size[0], anchor % 3),
            gap(y - rect[1], rect[3] - size[1], anchor // 3))


def in_zone(rect, box, edge, px, py, hidden):
    # Only the strip in line with the clock triggers reveal. Never grab edge clicks.
    x, y, w, h = rect
    a, b, cw, ch = box
    if not (x <= px < x+w and y <= py < y+h):
        return False
    if edge in ("top", "bottom"):
        if not a-6 <= px < a+cw+6:
            return False
        return (py < (y+5 if hidden else b+ch+6) if edge == "top" else
                py >= (y+h-5 if hidden else b-6))
    if not b-6 <= py < b+ch+6:
        return False
    return (px < (x+5 if hidden else a+cw+6) if edge == "left" else
            px >= (x+w-5 if hidden else a-6))


def slide_frame(rect, box, edge, fraction):
    # Keep the window inside the selected monitor and clip the last part in Cairo.
    x, y, w, h = rect
    a, b, cw, ch = box
    t = fraction*fraction*(3-2*fraction)
    dx, dy = {"top": (0, y-b-ch), "bottom": (0, y+h-b),
              "left": (x-a-cw, 0), "right": (x+w-a, 0)}[edge]
    u, v = a+round(t*dx), b+round(t*dy)
    left, top = position(rect, (cw, ch), 0, u-x, v-y)
    return left, top, u-left, v-top


def font_desc(cfg):
    font = Pango.FontDescription.from_string(cfg["font"])
    font.set_size(cfg["size"]*Pango.SCALE)
    return font


def layout_bounds(layout, trim_vertical=False):
    ink, logical = layout.get_pixel_extents()
    x = min(ink.x, logical.x)
    w = max(ink.x + ink.width, logical.x + logical.width) - x
    if trim_vertical and ink.height > 0:
        # Measure actual digits, keeping the font's horizontal side bearings.
        return x, ink.y, w, ink.height
    y = min(ink.y, logical.y)
    return x, y, w, max(ink.y + ink.height, logical.y + logical.height) - y


def clock_size(layout, cfg, rect):
    trim = cfg["trim_vertical"]
    _, _, w, h = layout_bounds(layout, trim)
    return min(w + 8, rect[2]), min(h + (0 if trim else 4), rect[3])


def draw_text(cr, layout, cfg, w, h):
    trim = cfg["trim_vertical"]
    x, y, lw, lh = layout_bounds(layout, trim)
    available = h if trim else h - 4
    scale = min(1.0, max(1, w-8)/max(1,lw), max(1, available)/max(1,lh))
    cr.save()
    cr.translate(round((w-lw*scale)/2), round((h-lh*scale)/2))
    cr.scale(scale, scale)
    cr.move_to(-x, -y)
    color = Gdk.RGBA()
    color.parse(cfg["color"])
    cr.set_source_rgba(color.red, color.green, color.blue, cfg["opacity"]/100)
    PangoCairo.show_layout(cr, layout)
    cr.restore()


def settings_gesture(box, px, py, mask):
    """Check only pointer position and modifiers. Never grab keys or buttons."""
    m = Gdk.ModifierType
    keys = m.CONTROL_MASK | m.SHIFT_MASK
    buttons = m.BUTTON1_MASK | m.BUTTON2_MASK | m.BUTTON3_MASK
    x, y, w, h = box
    return (x <= px < x+w and y <= py < y+h and (mask & keys) == keys
            and not (mask & buttons))


class Clock(Gtk.Window):
    def __init__(self, app):
        super().__init__(title="OverlayClock")
        self.app = app
        app.add_window(self)
        self.cfg = read_config()
        self.editor = None
        self.last_shape = None
        self.layer_below = None
        self.gesture_start = None
        self.drag = None
        self.poll_id = self.anim_id = self.tick_id = 0
        self.offset = (0, 0)
        self.progress = 0.0
        self.target = 0
        self.shown_at = time.monotonic()
        self.last_hover = self.shown_at
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_accept_focus(False)
        self.set_focus_on_map(False)
        self.set_type_hint(Gdk.WindowTypeHint.UTILITY)
        self.set_app_paintable(True)
        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual:
            self.set_visual(visual)
        self.stick()
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK |
                        Gdk.EventMask.BUTTON1_MOTION_MASK)
        self.connect("draw", self.paint)
        self.connect("button-press-event", self.press)
        self.connect("button-release-event", self.release)
        self.connect("motion-notify-event", self.motion)
        self.connect("delete-event", self.close_clock)
        self.connect("map", self.mapped)
        screen.connect("monitors-changed", self.monitors_changed)
        screen.connect("size-changed", self.monitors_changed)
        self.layout = self.create_pango_layout("")
        self.apply()

    def close_clock(self, *_):
        self.app.quit()
        return True

    def mapped(self, *_):
        self.last_xy = self.last_shape = None
        self.input_region()
        GLib.idle_add(self.place)

    def input_region(self):
        if not self.get_realized():
            return
        disabled = bool(self.cfg["passthrough"] or not self.cfg["opacity"] or self.anim_id or self.progress)
        # The top edge must remain accessible to a hidden Cinnamon panel.
        # Limit only the pointer region, not the clock's visible coordinates.
        skip = max(0, self.rect[1] + 5 - self.box[1])
        shape = ("none",) if disabled else (skip, self.size if skip else None)
        if shape == self.last_shape:
            return
        if disabled:
            self.input_shape_combine_region(cairo.Region())
        elif skip:
            region = cairo.Region()
            if skip < self.size[1]:
                region.union(cairo.RectangleInt(0, skip, self.size[0], self.size[1]-skip))
            self.input_shape_combine_region(region)
        else:
            self.input_shape_combine_region(None)
        self.last_shape = shape

    def monitors_changed(self, *_):
        GLib.idle_add(self.refresh_monitor)

    def refresh_monitor(self):
        if self.editor:
            self.editor.monitor_list()
        self.apply()
        return False

    def apply(self):
        self.drag = None
        self.stop_animation()
        c = self.cfg
        self.rect = monitor_rect(self.get_display(), c["monitor"])
        below = c["mode"] == "below"
        if below != self.layer_below:
            if below:
                self.set_keep_above(False)
                self.set_keep_below(True)
            else:
                self.set_keep_below(False)
                self.set_keep_above(True)
            self.layer_below = below
        self.layout.set_font_description(font_desc(c))
        if self.tick_id:
            GLib.source_remove(self.tick_id)
        self.tick()
        self.input_region()
        self.show_all()
        self.place()
        if self.poll_id:
            GLib.source_remove(self.poll_id)
            self.poll_id = 0
        self.gesture_start = None
        if not self.editor and (c["mode"] == "slide" or c["passthrough"]):
            self.shown_at = self.last_hover = time.monotonic()
            interval = 90 if c["mode"] == "slide" else 160
            self.poll_id = GLib.timeout_add(interval, self.pointer_check)

    def tick(self):
        now = time.time()
        self.layout.set_text(time.strftime("%H:%M:%S" if self.cfg["seconds"] else "%H:%M",
                                           time.localtime(now)), -1)
        new_size = clock_size(self.layout, self.cfg, self.rect)
        if getattr(self, "size", None) != new_size:
            self.size = new_size
            self.set_size_request(*self.size)
            self.resize(*self.size)
        self.place()
        self.input_region()
        self.queue_draw()
        if self.editor:
            self.editor.preview.queue_draw()
        step = 1 if self.cfg["seconds"] else 60
        self.tick_id = GLib.timeout_add(int((step - now % step)*1000)+20, self.tick)
        return False

    def place(self):
        c = self.cfg
        self.box = position(self.rect, self.size, c["anchor"], c["x"], c["y"]) + self.size
        x, y, u, v = slide_frame(self.rect, self.box, c["edge"], self.progress)
        self.offset = u, v
        if not self.get_mapped() or getattr(self, "last_xy", None) != (x, y):
            self.move(x, y)
            self.last_xy = x, y
        return False

    def paint(self, _widget, cr):
        cr.save()
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)
        cr.translate(*self.offset)
        draw_text(cr, self.layout, self.cfg, *self.size)
        cr.restore()
        return True

    def press(self, _widget, event):
        if event.button == 3:
            self.settings()
            return True
        if event.button == 1 and not self.cfg["locked"]:
            self.stop_animation()
            self.place()
            self.queue_draw()
            self.drag = (round(event.x_root)-self.box[0], round(event.y_root)-self.box[1])
            return True
        return False

    def motion(self, _widget, event):
        if not self.drag:
            return False
        self.cfg["x"], self.cfg["y"] = drag_offsets(
            self.rect, self.size, self.cfg["anchor"],
            round(event.x_root)-self.drag[0], round(event.y_root)-self.drag[1])
        self.place()
        return True

    def release(self, _widget, event):
        if event.button == 1 and self.drag:
            self.motion(self, event)
            self.drag = None
            self.input_region()
            self.last_hover = time.monotonic()
            if self.editor:
                self.editor.sync()
            else:
                self.save()
            return True
        return False

    def pointer_check(self):
        if self.drag:
            return True
        seat = self.get_display().get_default_seat()
        mouse = seat.get_pointer() if seat else None
        if not mouse:
            return True
        root = self.get_screen().get_root_window()
        _, px, py, mask = root.get_device_position(mouse)
        now = time.monotonic()
        if (self.cfg["passthrough"] and not self.progress and self.get_mapped()
                and settings_gesture(self.box, px, py, mask)):
            if self.gesture_start is None:
                self.gesture_start = now
            elif now - self.gesture_start >= .65:
                self.poll_id = 0
                self.settings()
                return False
        else:
            self.gesture_start = None
        if self.cfg["mode"] != "slide":
            return True
        near = in_zone(self.rect, self.box, self.cfg["edge"], px, py, self.progress == 1)
        if near:
            self.last_hover = now
            self.animate(0)
        elif now - self.shown_at > 1.4 and now-self.last_hover >= self.cfg["delay"]/1000:
            self.animate(1)
        return True

    def stop_animation(self):
        if self.anim_id:
            GLib.source_remove(self.anim_id)
            self.anim_id = 0
        self.progress = 0.0
        self.target = 0
        self.offset = (0, 0)

    def animate(self, target):
        if target == self.target:
            return
        self.target = target
        self.frame_time = time.monotonic()
        if not self.anim_id:
            self.anim_id = GLib.timeout_add(16, self.frame)
            self.input_region()
        if not target:
            self.show_all()

    def frame(self):
        now = time.monotonic()
        delta = (now-self.frame_time) / .22
        self.frame_time = now
        self.progress = (min(1.0, self.progress+delta) if self.target else
                         max(0.0, self.progress-delta))
        self.place()
        self.queue_draw()
        if self.progress == self.target:
            self.anim_id = 0
            if self.target:
                self.hide()
            self.input_region()
            return False
        return True

    def save(self):
        try:
            atomic(CONFIG, (json.dumps(self.cfg, indent=2)+"\n").encode())
            return True
        except OSError as exc:
            dlg = Gtk.MessageDialog(transient_for=self.editor, modal=True,
                                    message_type=Gtk.MessageType.ERROR, buttons=Gtk.ButtonsType.OK,
                                    text="Could not save your settings.")
            dlg.format_secondary_text(str(exc))
            dlg.run()
            dlg.destroy()
            return False

    def settings(self):
        if not self.editor:
            self.editor = Settings(self)
            self.apply()
            self.editor.show_all()
        self.editor.present()


def label(text):
    return Gtk.Label(label=text, xalign=0)


def button(text, callback):
    widget = Gtk.Button.new_with_label(text)
    widget.connect("clicked", callback)
    return widget


class Settings(Gtk.Window):
    def __init__(self, clock):
        super().__init__(title="Overlay Clock Settings")
        clock.app.add_window(self)
        self.clock = clock
        self.original = clock.cfg.copy()
        self.busy = True
        self.set_icon_name("preferences-system-time")
        self.set_position(Gtk.WindowPosition.CENTER)
        self.set_resizable(False)
        self.connect("delete-event", self.cancel)
        self.connect("key-press-event", self.key)
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, border_width=12)
        root.set_size_request(442, -1)
        self.add(root)
        stack = Gtk.Stack()
        switch = Gtk.StackSwitcher(stack=stack, halign=Gtk.Align.CENTER)
        root.pack_start(switch, False, False, 0)
        root.pack_start(stack, False, False, 0)

        def page(title):
            pane = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
            stack.add_titled(pane, title, title)
            return pane

        def row(pane, text, control):
            strip = Gtk.Box(spacing=14)
            strip.pack_start(label(text), False, False, 0)
            strip.pack_end(control, True, True, 0)
            pane.pack_start(strip, False, False, 0)
            return strip

        def note(pane):
            hint = label("")
            hint.set_line_wrap(True)
            hint.set_max_width_chars(54)
            hint.get_style_context().add_class("dim-label")
            pane.pack_start(hint, False, False, 0)
            return hint

        def combo(items):
            field = Gtk.ComboBoxText()
            for key, text in items.items():
                field.append(key, text)
            return field

        def spin(lo, hi, step=1):
            field = Gtk.SpinButton.new_with_range(lo, hi, step)
            field.set_numeric(True)
            field.set_halign(Gtk.Align.END)
            return field

        def check(pane, text):
            field = Gtk.CheckButton.new_with_label(text)
            pane.pack_start(field, False, False, 0)
            return field

        look = page("Appearance")
        self.preview = Gtk.DrawingArea()
        self.preview.set_size_request(300, 56)
        self.preview.set_tooltip_text("Live preview scaled to fit. The clock uses the selected point size.")
        self.preview.connect("draw", self.sample)
        look.pack_start(self.preview, False, False, 0)
        self.font = Gtk.FontButton()
        self.font.set_title("Choose a font")
        self.font.set_use_font(False)
        self.font.set_show_style(True)
        self.font.set_show_size(False)
        self.size_pt = spin(6, 200)
        self.size_pt.set_tooltip_text("Font size in points")
        typography = Gtk.Box(spacing=8)
        typography.pack_start(self.font, True, True, 0)
        typography.pack_start(self.size_pt, False, False, 0)
        typography.pack_start(label("pt"), False, False, 0)
        row(look, "Font", typography)
        self.color = Gtk.ColorButton()
        self.color.set_title("Choose a text color")
        self.color.set_use_alpha(False)
        self.color.set_tooltip_text("Text color")
        self.transparency = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.transparency.set_digits(0)
        self.transparency.set_value_pos(Gtk.PositionType.RIGHT)
        paint = Gtk.Box(spacing=9)
        paint.pack_start(self.color, False, False, 0)
        paint.pack_start(label("Transparency (%)"), False, False, 0)
        paint.pack_start(self.transparency, True, True, 0)
        row(look, "Color", paint)
        foot = Gtk.Box(spacing=10)
        look.pack_start(foot, False, False, 0)
        self.seconds = check(foot, "Show seconds")
        self.look_note = note(foot)

        pos = page("Position")
        self.monitor = Gtk.ComboBoxText()
        row(pos, "Display", self.monitor)
        matrix = Gtk.Grid(column_spacing=3, row_spacing=3, column_homogeneous=True,
                          valign=Gtk.Align.CENTER)
        self.anchors = []
        for i, glyph in enumerate("↖↑↗←•→↙↓↘"):
            tile = Gtk.ToggleButton.new_with_label(glyph)
            tile.set_tooltip_text(ANCHORS[i])
            tile.get_accessible().set_name(ANCHORS[i])
            tile.connect("clicked", self.anchor_changed, i)
            matrix.attach(tile, i%3, i//3, 1, 1)
            self.anchors.append(tile)
        controls = Gtk.Box(spacing=16)
        controls.pack_start(matrix, False, False, 0)
        options = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                          valign=Gtk.Align.CENTER)
        controls.pack_start(options, True, True, 0)
        pos.pack_start(controls, False, False, 0)
        distances = Gtk.Box(spacing=6)
        self.dx, self.dy = spin(-32768, 32768), spin(-32768, 32768)
        for obj in [label("X"), self.dx, label("Y"), self.dy, label("px")]:
            distances.pack_start(obj, False, False, 0)
        options.pack_start(distances, False, False, 0)
        self.trim_vertical = check(options, "Trim vertical padding")
        self.trim_vertical.set_tooltip_text("Measure Y from the visible digits. Set Y to 0 at the top or bottom edge.")
        self.locked = check(options, "Lock position")
        self.locked.set_tooltip_text("Prevent moving the clock by dragging it.")
        self.pos_note = note(pos)

        behavior = page("Behavior")
        self.mode = combo(MODES)
        row(behavior, "Visibility", self.mode)
        self.edge = combo(EDGES)
        self.edge.set_tooltip_text("Move the pointer to this edge in line with the clock to reveal it.")
        self.delay = spin(0, 5000, 50)
        self.delay.set_tooltip_text("Delay before hiding the clock, in milliseconds")
        auto_controls = Gtk.Box(spacing=8)
        auto_controls.pack_start(self.edge, True, True, 0)
        auto_controls.pack_start(label("Delay"), False, False, 0)
        auto_controls.pack_start(self.delay, False, False, 0)
        auto_controls.pack_start(label("ms"), False, False, 0)
        self.edge_row = row(behavior, "Hide at", auto_controls)
        self.passthrough = check(behavior, "Pass clicks through to windows underneath")
        self.access_note = note(behavior)
        root.pack_start(Gtk.Separator(), False, False, 0)
        actions = Gtk.Box(spacing=8)
        actions.pack_start(button("Reset to Defaults", self.reset), False, False, 0)
        save = button("Save", self.commit)
        save.get_style_context().add_class("suggested-action")
        actions.pack_end(save, False, False, 0)
        actions.pack_end(button("Cancel", self.cancel), False, False, 0)
        root.pack_end(actions, False, False, 0)

        self.font.connect("font-set", self.set_font)
        self.color.connect("color-set", self.changed)
        for control in (self.size_pt, self.transparency, self.dx, self.dy, self.delay):
            control.connect("value-changed", self.changed)
        for control in (self.seconds, self.passthrough, self.locked, self.trim_vertical):
            control.connect("toggled", self.changed)
        for control in (self.monitor, self.mode, self.edge):
            control.connect("changed", self.changed)
        self.sync()

    def sample(self, widget, cr):
        w, h = widget.get_allocated_width(), widget.get_allocated_height()
        grad = cairo.LinearGradient(0, h, w, 0)
        grad.add_color_stop_rgb(0, .08, .13, .20)
        grad.add_color_stop_rgb(.62, .14, .25, .31)
        grad.add_color_stop_rgb(1, .32, .44, .47)
        cr.set_source(grad)
        cr.paint()
        draw_text(cr, self.clock.layout, self.clock.cfg, w, h)
        return True

    def monitor_list(self):
        old = self.busy
        self.busy = True
        self.monitor.remove_all()
        self.monitor.append("-1", "Primary display")
        display = self.get_display()
        for i in range(display.get_n_monitors()):
            m = display.get_monitor(i)
            g = m.get_geometry()
            name = (m.get_model() or "Display")[:25]
            self.monitor.append(str(i), f"{i+1} · {name} ({g.width} × {g.height})")
        idx = self.clock.cfg["monitor"]
        if idx >= display.get_n_monitors():
            self.monitor.append(str(idx), f"{idx+1} · using primary display temporarily")
        self.monitor.set_active_id(str(idx))
        self.busy = old

    def sync(self):
        self.busy = True
        c = self.clock.cfg
        self.monitor_list()
        self.font.set_font(font_desc(c).to_string())
        self.size_pt.set_value(c["size"])
        rgba = Gdk.RGBA()
        rgba.parse(c["color"])
        self.color.set_rgba(rgba)
        self.transparency.set_value(100-c["opacity"])
        self.seconds.set_active(c["seconds"])
        for i, tile in enumerate(self.anchors):
            tile.set_active(c["anchor"] == i)
        self.dx.set_value(c["x"])
        self.dy.set_value(c["y"])
        self.trim_vertical.set_active(c["trim_vertical"])
        self.locked.set_active(c["locked"])
        self.mode.set_active_id(c["mode"])
        self.edge.set_active_id(c["edge"])
        self.delay.set_value(c["delay"])
        self.passthrough.set_active(c["passthrough"])
        self.busy = False
        self.hints()

    def hints(self):
        c = self.clock.cfg
        self.look_note.set_text("Clock is invisible at 100%." if not c["opacity"] else "")
        horizontal = ("right", "right", "left")[c["anchor"]%3]
        vertical = ("down", "down", "up")[c["anchor"]//3]
        self.pos_note.set_text(f"Positive X moves {horizontal}. Positive Y moves {vertical}.")
        self.edge_row.set_sensitive(c["mode"] == "slide")
        if c["passthrough"]:
            self.access_note.set_text("To open settings, point at the clock and hold Ctrl + Shift for one second without clicking.")
        else:
            self.access_note.set_text("Right-click the clock or open Overlay Clock from the Mint menu to change settings.")

    def set_font(self, field):
        if self.busy:
            return
        desc = Pango.FontDescription.from_string(field.get_font())
        size = round(desc.get_size()/Pango.SCALE)
        desc.unset_fields(Pango.FontMask.SIZE)
        self.clock.cfg["font"] = desc.to_string()
        if size:
            self.size_pt.set_value(size)
        self.changed()

    def anchor_changed(self, _tile, index):
        if self.busy:
            return
        c = self.clock.cfg
        if c["anchor"] != index:
            c.update(anchor=index, x=0 if index%3 == 1 else 12,
                     y=0 if index//3 == 1 or c["trim_vertical"] else 18)
        self.sync()
        self.clock.apply()

    def changed(self, *_):
        if self.busy:
            return
        rgba = self.color.get_rgba()
        color = "#" + "".join(f"{round(255*v):02x}" for v in (rgba.red, rgba.green, rgba.blue))
        c = self.clock.cfg
        c.update(size=self.size_pt.get_value_as_int(), color=color,
                 opacity=100-round(self.transparency.get_value()), seconds=self.seconds.get_active(),
                 monitor=int(self.monitor.get_active_id()), x=self.dx.get_value_as_int(),
                 y=self.dy.get_value_as_int(), locked=self.locked.get_active(),
                 trim_vertical=self.trim_vertical.get_active(),
                 mode=self.mode.get_active_id(), edge=self.edge.get_active_id(),
                 delay=self.delay.get_value_as_int(), passthrough=self.passthrough.get_active())
        self.font.set_font(font_desc(c).to_string())
        self.hints()
        self.clock.apply()

    def reset(self, *_):
        self.clock.cfg = DEFAULT.copy()
        self.sync()
        self.clock.apply()

    def key(self, _widget, event):
        if event.keyval == Gdk.KEY_Escape:
            return self.cancel()
        return False

    def cancel(self, *_):
        self.clock.cfg = self.original
        self.finish()
        return True

    def commit(self, *_):
        for spin in (self.dx, self.dy, self.delay, self.size_pt):
            spin.update()
        if self.clock.save():
            self.finish()

    def finish(self):
        self.clock.editor = None
        self.destroy()
        self.clock.apply()


def run_clock(open_settings):
    GLib.set_application_name("Overlay Clock")
    app = Gtk.Application(application_id="nl.overlayclock.Clock",
                          flags=Gio.ApplicationFlags.FLAGS_NONE)
    clock = None

    def activate(application):
        nonlocal clock
        first = clock is None
        if first:
            clock = Clock(application)
        if open_settings or not first:
            clock.settings()
        if first and os.environ.pop("OVERLAY_CLOCK_WAIT_FOR_UI", None) == "1":
            def ready():
                if clock.get_mapped() and clock.editor and clock.editor.get_mapped():
                    (FOLDER / f"ready-{os.getpid()}").touch()
                return False
            GLib.timeout_add(350, ready)

    app.connect("activate", activate)
    return app.run([str(SCRIPT)])


def matches_clock(pid):
    # Only the exact script in this user's home. Never stop other clocks or Python apps.
    if pid == os.getpid():
        return False
    try:
        proc = Path("/proc") / str(pid)
        if proc.stat().st_uid != os.getuid():
            return False
        argv = (proc / "cmdline").read_bytes().split(b"\0")
        return (len(argv) >= 2 and Path(os.fsdecode(argv[0])).name.startswith("python3")
                and os.fsdecode(argv[1]) == str(SCRIPT)
                and argv[2:] in ([b""], [b"--settings", b""]))
    except OSError:
        return False


def stop_running():
    for path in Path("/proc").iterdir():
        if path.name.isdigit() and matches_clock(int(path.name)):
            pid = int(path.name)
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                continue
            for _ in range(40):
                if not matches_clock(pid):
                    break
                time.sleep(.05)
            if matches_clock(pid):
                raise RuntimeError("Could not stop the running clock.")


def start_copy(wait_for_ui):
    args = ["/usr/bin/python3", str(SCRIPT)]
    env = os.environ.copy()
    if wait_for_ui:
        args.append("--settings")
        env["OVERLAY_CLOCK_WAIT_FOR_UI"] = "1"
    with (FOLDER / "start.log").open("ab") as log:
        proc = subprocess.Popen(args, start_new_session=True, env=env, cwd=HOME,
                                stdin=subprocess.DEVNULL, stdout=log, stderr=log)
    if not wait_for_ui:
        return
    marker = FOLDER / f"ready-{proc.pid}"
    try:
        for _ in range(120):
            if proc.poll() is not None:
                break
            if marker.exists():
                return
            time.sleep(.1)
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=3)
        raise RuntimeError(f"The settings window did not open. See {FOLDER / 'start.log'}")
    finally:
        marker.unlink(missing_ok=True)


def launcher():
    return f"""[Desktop Entry]
Type=Application
Name=Overlay Clock
Comment=Customize and position the overlay clock
Keywords=Clock;Time;Settings;Overlay;
Exec=/usr/bin/python3 "{SCRIPT}" --settings
Icon=preferences-system-time
Categories=Settings;
Terminal=false
StartupNotify=false
""".encode()


def install(restore=False):
    if os.getuid() == 0:
        raise RuntimeError("Run this as your regular user without sudo.")
    if not SCRIPT.is_file() or SCRIPT.is_symlink():
        raise RuntimeError(f"Expected the existing clock as a regular file at {SCRIPT}.")
    if any(ch in str(SCRIPT) for ch in ('"', '\\', '$', '`', '%', '\n')):
        raise RuntimeError("This path cannot be used in the menu launcher.")
    FOLDER.mkdir(mode=0o700, parents=True, exist_ok=True)
    backup = FOLDER / "original.py"
    previous = SCRIPT.read_bytes()
    old_launcher = LAUNCHER.read_bytes() if LAUNCHER.exists() else None
    # Match the exact launcher shipped with 2.0 and 2.1 during migration.
    legacy = launcher().replace(b"Customize and position the overlay clock",
                                b"Klok instellen en verplaatsen").replace(
        b"Clock;Time;Settings;Overlay;", b"Klok;Tijd;Instellingen;Clock;")
    if old_launcher not in (None, launcher(), legacy):
        raise RuntimeError(f"A different menu launcher already exists at {LAUNCHER}.")
    if restore:
        if not backup.is_file():
            raise RuntimeError("Could not find the original clock backup.")
        replacement = backup.read_bytes()
    else:
        replacement = Path(__file__).read_bytes()
        if previous != replacement:
            if not backup.exists():
                atomic(backup, previous, 0o700)
            elif previous != backup.read_bytes():
                atomic(FOLDER / f"previous-{time.time_ns()}.py", previous, 0o700)
        if backup.exists():
            print(f"Backup saved at {backup}", flush=True)
    compile(replacement, str(SCRIPT), "exec")
    stop_running()
    try:
        atomic(SCRIPT, replacement, 0o755)
        if restore:
            LAUNCHER.unlink(missing_ok=True)
        else:
            atomic(LAUNCHER, launcher(), 0o644)
        start_copy(not restore)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        atomic(SCRIPT, previous, 0o755)
        if old_launcher is None:
            LAUNCHER.unlink(missing_ok=True)
        else:
            atomic(LAUNCHER, old_launcher, 0o644)
        start_copy(False)
        raise RuntimeError(f"{exc}\nThe previous version has been restored.") from exc
    print("The original clock has been restored." if restore else
          "Overlay Clock 2.2 installed. Open settings from the Mint menu.\n"
          "With click-through enabled, point at the clock and hold Ctrl + Shift for one second.")


def panel_test():
    """Report panel preferences without changing them. Briefly stop just this clock."""
    for args in (["cinnamon", "--version"], *(
            ["gsettings", "get", "org.cinnamon", key] for key in
            ("panels-enabled", "panels-autohide", "panel-edit-mode", "panels-hide-delay"))):
        try:
            result = subprocess.run(args, capture_output=True, text=True, timeout=4)
            print(args[-1] if args[0] == "gsettings" else "Version",
                  result.stdout.strip() if result.returncode == 0 else "unknown")
        except (OSError, subprocess.TimeoutExpired):
            print(args[-1], "unknown")
    current = read_config()
    print("Clock", MODES[current["mode"]], ANCHORS[current["anchor"]],
          "click-through", "on" if current["passthrough"] else "off")
    if (not SCRIPT.is_file() or SCRIPT.is_symlink() or not os.access(SCRIPT, os.R_OK)
            or not any(p.name.isdigit() and matches_clock(int(p.name))
                       for p in Path("/proc").iterdir())):
        print("No running overlay clock found. Nothing was stopped.")
        return
    FOLDER.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (FOLDER / "start.log").open("ab"):
        pass
    stop_running()
    try:
        print("Clock paused for 15 seconds. Move the pointer over the top panel, then back to the center.", flush=True)
        time.sleep(15)
    except KeyboardInterrupt:
        pass
    finally:
        start_copy(False)
    print("Clock restarted. Repeat the same pointer movement.")


def main():
    parser = argparse.ArgumentParser(description="Overlay Clock 2.2 • Linux Mint Cinnamon / X11")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--settings", action="store_true", help="Open settings")
    action.add_argument("--install", action="store_true", help="Update the installed clock")
    action.add_argument("--restore", action="store_true", help="Restore the original clock")
    action.add_argument("--panel-test", action="store_true", help="Read panel settings and pause the clock for 15 seconds")
    args = parser.parse_args()
    if not args.restore:
        try:
            gi.require_foreign("cairo")
        except ImportError:
            sys.exit("The GTK Cairo bindings are missing. Run sudo apt install python3-gi-cairo")
    if not Gdk.Display.get_default():
        sys.exit("Run this command from a terminal in your desktop session.")
    if args.install or args.restore or args.panel_test:
        try:
            if args.panel_test:
                panel_test()
            else:
                install(args.restore)
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            sys.exit(str(exc))
        return 0
    return run_clock(args.settings)


if __name__ == "__main__":
    sys.exit(main())
