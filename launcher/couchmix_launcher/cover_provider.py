"""Shared Qt Quick image providers for rounded game covers and stroke icons.

Procedural covers are fast (~0.2 ms) and rasterized synchronously on first use,
then cached across Home, Library, Game info and Launching by Qt Quick's C++
pixmap/texture cache. Local file covers (which can be 512 px+ PNGs/JPEGs) are
decoded, scaled and corner-clipped on a dedicated Python daemon thread that
never touches QQuickPixmapCache — avoiding the PySide6 GIL vs QQuickPixmapReader
deadlock while keeping the GUI thread free of image decode stalls.

Stroke icons (Icon.qml) are rasterized from their 24x24 SVG paths via QPainter
and cached once per (color, stroke, path, size) in Qt Quick's pixmap cache so
Settings rows, keyboard keys, tiles and bars share textures with zero Canvas
items.
"""

from collections import OrderedDict
import functools
import math
import queue
import threading
from urllib.parse import unquote

from PySide6.QtCore import QObject, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen
from PySide6.QtQuick import QQuickImageProvider

from . import covers


def _draw_shape(painter, shape):
    painter.save()
    painter.translate(shape["x"], shape["y"])
    if shape["clip"]:
        painter.setClipRect(QRectF(0, 0, shape["w"], shape["h"]))
    painter.translate(shape["rx"] + shape["rw"] / 2, shape["ry"] + shape["rh"] / 2)
    if shape["rot"]:
        painter.rotate(shape["rot"])
    border = shape["border"]
    inset = border / 2
    rw = shape["rw"] - 2 * inset
    rh = shape["rh"] - 2 * inset
    rad = max(0.0, shape["radius"] - inset)
    path = QPainterPath()
    path.addRoundedRect(QRectF(-rw / 2, -rh / 2, rw, rh), rad, rad)
    color = QColor(shape["color"])
    if shape["fill"]:
        painter.fillPath(path, color)
    else:
        pen = QPen(color, border)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.strokePath(path, pen)
    painter.restore()


def _clip_rounded_corners(painter, w, h):
    """Erase the four corners outside the 8% rounded jacket using OddEvenFill."""
    painter.resetTransform()
    painter.setClipping(False)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationOut)
    mask = QPainterPath()
    mask.setFillRule(Qt.FillRule.OddEvenFill)
    mask.addRect(QRectF(-2, -2, w + 4, h + 4))
    mask.addRoundedRect(QRectF(0, 0, w, h), w * 0.08, h * 0.08)
    painter.fillPath(mask, Qt.GlobalColor.black)


def render_procedural_cover(gid, width, height):
    """Render a rounded procedural cover QImage."""
    w = max(1, int(width))
    h = max(1, int(height))
    spec = covers.cover(gid)
    img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.fillRect(0, 0, w, h, QColor(spec["bg"]))
    painter.save()
    # The overview uses just the three illustrated rows of the square tile.
    painter.scale(w / 400.0, h / (300.0 if h < w else 400.0))
    for shape in spec["shapes"]:
        _draw_shape(painter, shape)
    painter.restore()
    _clip_rounded_corners(painter, w, h)
    painter.end()
    return img


def sample_corners(src):
    """Opposite corner colors from a 2x2 downsample, matching WallpaperArt."""
    tiny = src.scaled(2, 2, Qt.AspectRatioMode.IgnoreAspectRatio,
                      Qt.TransformationMode.SmoothTransformation)
    return tiny.pixelColor(0, 0).name(), tiny.pixelColor(1, 1).name()


def render_file_cover(path, width, height, *, jacket=False):
    """Load, scale, and round a local cover file. Returns (QImage, corners) or (None, None)."""
    src = QImage(path)
    if src.isNull():
        return None, None
    corners = sample_corners(src)
    w = max(1, int(width))
    h = max(1, int(height))
    aspect = Qt.AspectRatioMode.KeepAspectRatio if jacket else Qt.AspectRatioMode.IgnoreAspectRatio
    scaled = src.scaled(w, h, aspect, Qt.TransformationMode.SmoothTransformation)
    w, h = scaled.width(), scaled.height()
    img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    painter.fillRect(0, 0, w, h, QColor("#161820"))
    painter.drawImage(0, 0, scaled)
    _clip_rounded_corners(painter, w, h)
    painter.end()
    return img, corners


class CoverLoader(QObject):
    """Background worker that decodes local cover files off the GUI thread."""

    coverReady = Signal()

    def __init__(self, parent=None, max_cached=24):
        super().__init__(parent)
        self._max_cached = max_cached
        self._lock = threading.Lock()
        self._ready = OrderedDict()  # (path, mtime_ns, side, jacket) -> QImage
        self._corners = OrderedDict()  # (path, mtime_ns) -> (first_hex, second_hex)
        self._failed = set()  # (path, mtime_ns)
        self._pending = set()  # (path, mtime_ns, side, jacket)
        self._queue = queue.Queue()
        self._closed = False
        self._worker = None

    def _ensure_worker(self):
        if self._worker is None and not self._closed:
            self._worker = threading.Thread(target=self._run, name="cover-loader", daemon=True)
            self._worker.start()

    def _run(self):
        while True:
            job = self._queue.get()
            if job is None:
                return
            path, mtime_ns, side, jacket = job
            if side == 0:
                src = QImage(path)
                img = None
                corners = sample_corners(src) if not src.isNull() else None
            else:
                img, corners = render_file_cover(path, side, side, jacket=jacket)
            notify = False
            with self._lock:
                self._pending.discard(job)
                if corners is not None:
                    self._corners[(path, mtime_ns)] = corners
                    self._corners.move_to_end((path, mtime_ns))
                    while len(self._corners) > 256:
                        self._corners.popitem(last=False)
                if img is not None:
                    self._ready[job] = img
                    self._ready.move_to_end(job)
                    while len(self._ready) > self._max_cached:
                        self._ready.popitem(last=False)
                    notify = True
                elif corners is not None:
                    notify = True
                else:
                    self._failed.add((path, mtime_ns))
            if notify and not self._closed:
                try:
                    self.coverReady.emit()
                except RuntimeError:
                    return

    def resolve_source(self, source, side):
        """Return source if ready (or procedural); otherwise enqueue decode and return fallback."""
        if not source or not source.startswith(("image://cover/file/", "image://cover/jacket/")):
            return source
        img_id = source[len("image://cover/"):]
        kind, gid, path, mtime_ns = covers.parse_cover_id(img_id)
        if not path:
            return covers.gen_cover_uri(gid)
        key = (path, mtime_ns, int(side), kind == "jacket")
        with self._lock:
            if key in self._ready:
                self._ready.move_to_end(key)
                return source
            if (path, mtime_ns) in self._failed:
                return covers.gen_cover_uri(gid)
            if key not in self._pending and not self._closed:
                self._pending.add(key)
                self._ensure_worker()
                self._queue.put(key)
        return covers.gen_cover_uri(gid)

    def get_ready(self, path, mtime_ns, side, *, jacket=False):
        key = (path, mtime_ns, int(side), jacket)
        with self._lock:
            img = self._ready.get(key)
            if img is not None:
                self._ready.move_to_end(key)
            return img

    def get_corners(self, path, mtime_ns):
        ckey = (path, mtime_ns)
        job = (path, mtime_ns, 0, False)
        with self._lock:
            hit = self._corners.get(ckey)
            if hit is not None:
                self._corners.move_to_end(ckey)
                return list(hit)
            if ckey in self._failed:
                return []
            if job not in self._pending and not self._closed:
                self._pending.add(job)
                self._ensure_worker()
                self._queue.put(job)
        return []

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            worker = self._worker
            self._worker = None
        if worker is not None:
            self._queue.put(None)
            worker.join(timeout=1.0)


class CoverImageProvider(QQuickImageProvider):
    """Serves image://cover/... synchronously on the GUI thread (deadlock-free)."""

    def __init__(self, loader=None):
        super().__init__(QQuickImageProvider.ImageType.Image)
        self.loader = loader
        self.requests = 0

    def requestImage(self, img_id, size, requestedSize):
        self.requests += 1
        w = requestedSize.width() if requestedSize.width() > 0 else 266
        h = requestedSize.height() if requestedSize.height() > 0 else w
        kind, gid, path, mtime_ns = covers.parse_cover_id(img_id)
        img = None
        if kind in ("file", "jacket") and path:
            if self.loader is not None and w == h:
                img = self.loader.get_ready(path, mtime_ns, w, jacket=kind == "jacket")
            if img is None:
                img, _ = render_file_cover(path, w, h, jacket=kind == "jacket")
        if img is None:
            img = render_procedural_cover(gid, w, h)
        if size is not None:
            size.setWidth(img.width())
            size.setHeight(img.height())
        return img


def _svg_arc_to_cubics(qpath, x1, y1, rx, ry, phi_deg, fa, fs, x2, y2):
    """Append an SVG elliptical arc (W3C SVG 1.1 F.6.5) as cubic Bézier segments."""
    if x1 == x2 and y1 == y2:
        return
    rx, ry = abs(rx), abs(ry)
    if rx == 0.0 or ry == 0.0:
        qpath.lineTo(x2, y2)
        return
    phi = math.radians(phi_deg)
    c_phi, s_phi = math.cos(phi), math.sin(phi)
    dx2, dy2 = (x1 - x2) * 0.5, (y1 - y2) * 0.5
    x1p = c_phi * dx2 + s_phi * dy2
    y1p = -s_phi * dx2 + c_phi * dy2
    rx2, ry2 = rx * rx, ry * ry
    x1p2, y1p2 = x1p * x1p, y1p * y1p
    lam = x1p2 / rx2 + y1p2 / ry2
    if lam > 1.0:
        s = math.sqrt(lam)
        rx *= s
        ry *= s
        rx2, ry2 = rx * rx, ry * ry
    den = rx2 * y1p2 + ry2 * x1p2
    num = max(0.0, rx2 * ry2 - den)
    coef = math.sqrt(num / den) if den > 0.0 else 0.0
    if fa == fs:
        coef = -coef
    cxp = coef * (rx * y1p / ry)
    cyp = coef * (-ry * x1p / rx)
    cx = c_phi * cxp - s_phi * cyp + (x1 + x2) * 0.5
    cy = s_phi * cxp + c_phi * cyp + (y1 + y2) * 0.5

    def vec_angle(ux, uy, vx, vy):
        return math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)

    ux, uy = (x1p - cxp) / rx, (y1p - cyp) / ry
    vx, vy = (-x1p - cxp) / rx, (-y1p - cyp) / ry
    theta1 = vec_angle(1.0, 0.0, ux, uy)
    dtheta = vec_angle(ux, uy, vx, vy)
    if not fs and dtheta > 0.0:
        dtheta -= 2.0 * math.pi
    elif fs and dtheta < 0.0:
        dtheta += 2.0 * math.pi

    segs = max(1, math.ceil(abs(dtheta) / (math.pi * 0.5)))
    delta = dtheta / segs
    alpha = (4.0 / 3.0) * math.tan(delta * 0.25)

    def to_pt(u, v):
        return cx + c_phi * rx * u - s_phi * ry * v, cy + s_phi * rx * u + c_phi * ry * v

    t = theta1
    for _ in range(segs):
        t2 = t + delta
        ct1, st1 = math.cos(t), math.sin(t)
        ct2, st2 = math.cos(t2), math.sin(t2)
        c1x, c1y = to_pt(ct1 - alpha * st1, st1 + alpha * ct1)
        c2x, c2y = to_pt(ct2 + alpha * st2, st2 - alpha * ct2)
        ex, ey = to_pt(ct2, st2)
        qpath.cubicTo(c1x, c1y, c2x, c2y, ex, ey)
        t = t2


@functools.lru_cache(maxsize=128)
def parse_svg_path(d):
    """Parse a 24x24 SVG path string into a cached QPainterPath."""
    qpath = QPainterPath()
    n = len(d)
    i = 0

    def skip_sep():
        nonlocal i
        while i < n and d[i] in " \t\r\n,":
            i += 1

    def read_num():
        nonlocal i
        skip_sep()
        start = i
        if i < n and d[i] in "+-":
            i += 1
        while i < n and d[i].isdigit():
            i += 1
        if i < n and d[i] == ".":
            i += 1
            while i < n and d[i].isdigit():
                i += 1
        if i < n and d[i] in "eE":
            j = i + 1
            if j < n and d[j] in "+-":
                j += 1
            k = j
            while k < n and d[k].isdigit():
                k += 1
            if k > j:
                i = k
        if i == start:
            return None
        return float(d[start:i])

    def read_flag():
        nonlocal i
        skip_sep()
        if i < n and d[i] in "01":
            val = 1 if d[i] == "1" else 0
            i += 1
            return val
        return None

    def has_num():
        skip_sep()
        return i < n and (d[i].isdigit() or d[i] in "+-.")

    cx = cy = 0.0
    sx = sy = 0.0
    last_cmd = ""
    cpx = cpy = 0.0
    cmd = ""
    while True:
        skip_sep()
        if i >= n:
            break
        if d[i].isalpha():
            cmd = d[i]
            i += 1
        elif not cmd:
            break
        if cmd in "Zz":
            qpath.closeSubpath()
            cx, cy = sx, sy
            last_cmd = cmd
            cmd = ""
            continue
        first = True
        while first or has_num():
            first = False
            if cmd in "Mm":
                x, y = read_num(), read_num()
                if x is None or y is None:
                    break
                if cmd == "m":
                    x += cx
                    y += cy
                qpath.moveTo(x, y)
                cx = sx = x
                cy = sy = y
                last_cmd = cmd
                cmd = "l" if cmd == "m" else "L"
            elif cmd in "Ll":
                x, y = read_num(), read_num()
                if x is None or y is None:
                    break
                if cmd == "l":
                    x += cx
                    y += cy
                qpath.lineTo(x, y)
                cx, cy = x, y
                last_cmd = cmd
            elif cmd in "Hh":
                x = read_num()
                if x is None:
                    break
                if cmd == "h":
                    x += cx
                qpath.lineTo(x, cy)
                cx = x
                last_cmd = cmd
            elif cmd in "Vv":
                y = read_num()
                if y is None:
                    break
                if cmd == "v":
                    y += cy
                qpath.lineTo(cx, y)
                cy = y
                last_cmd = cmd
            elif cmd in "Cc":
                vals = [read_num() for _ in range(6)]
                if any(v is None for v in vals):
                    break
                x1, y1, x2, y2, x, y = vals
                if cmd == "c":
                    x1 += cx; y1 += cy; x2 += cx; y2 += cy; x += cx; y += cy
                qpath.cubicTo(x1, y1, x2, y2, x, y)
                cpx, cpy = x2, y2
                cx, cy = x, y
                last_cmd = cmd
            elif cmd in "Ss":
                vals = [read_num() for _ in range(4)]
                if any(v is None for v in vals):
                    break
                x2, y2, x, y = vals
                if cmd == "s":
                    x2 += cx; y2 += cy; x += cx; y += cy
                if last_cmd in "CcSs":
                    x1, y1 = 2.0 * cx - cpx, 2.0 * cy - cpy
                else:
                    x1, y1 = cx, cy
                qpath.cubicTo(x1, y1, x2, y2, x, y)
                cpx, cpy = x2, y2
                cx, cy = x, y
                last_cmd = cmd
            elif cmd in "Qq":
                vals = [read_num() for _ in range(4)]
                if any(v is None for v in vals):
                    break
                x1, y1, x, y = vals
                if cmd == "q":
                    x1 += cx; y1 += cy; x += cx; y += cy
                qpath.quadTo(x1, y1, x, y)
                cpx, cpy = x1, y1
                cx, cy = x, y
                last_cmd = cmd
            elif cmd in "Tt":
                vals = [read_num() for _ in range(2)]
                if any(v is None for v in vals):
                    break
                x, y = vals
                if cmd == "t":
                    x += cx; y += cy
                if last_cmd in "QqTt":
                    x1, y1 = 2.0 * cx - cpx, 2.0 * cy - cpy
                else:
                    x1, y1 = cx, cy
                qpath.quadTo(x1, y1, x, y)
                cpx, cpy = x1, y1
                cx, cy = x, y
                last_cmd = cmd
            elif cmd in "Aa":
                rx, ry, rot = read_num(), read_num(), read_num()
                fa, fs = read_flag(), read_flag()
                x, y = read_num(), read_num()
                if None in (rx, ry, rot, fa, fs, x, y):
                    break
                if cmd == "a":
                    x += cx
                    y += cy
                _svg_arc_to_cubics(qpath, cx, cy, rx, ry, rot, fa, fs, x, y)
                cx, cy = x, y
                last_cmd = cmd
            else:
                break
    return qpath


def render_icon(path_str, color_str, stroke, width, height):
    """Rasterize a 24x24 SVG stroke icon into a QImage."""
    w = max(1, int(width))
    h = max(1, int(height))
    img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    if not path_str:
        return img
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(w / 24.0, h / 24.0)
    pen = QPen(QColor(color_str), float(stroke), Qt.PenStyle.SolidLine,
               Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.strokePath(parse_svg_path(path_str), pen)
    painter.end()
    return img


class IconImageProvider(QQuickImageProvider):
    """Serves image://icon/<color>/<stroke>/<svg-path> synchronously on the GUI thread."""

    def __init__(self):
        super().__init__(QQuickImageProvider.ImageType.Image)
        self.requests = 0

    def requestImage(self, img_id, size, requestedSize):
        self.requests += 1
        w = requestedSize.width() if requestedSize.width() > 0 else 24
        h = requestedSize.height() if requestedSize.height() > 0 else w
        parts = img_id.split("/", 2)
        if len(parts) == 3:
            color_str = unquote(parts[0])
            try:
                stroke = float(parts[1])
            except ValueError:
                stroke = 2.0
            path_str = unquote(parts[2])
        else:
            color_str, stroke, path_str = "#ffffff", 2.0, ""
        img = render_icon(path_str, color_str, stroke, w, h)
        if size is not None:
            size.setWidth(img.width())
            size.setHeight(img.height())
        return img
