"""A procedural cover generated deterministically from a game's id:
palette family, hero shape, and scatter of secondary shapes.

Each shape is a box turned by a multiple of 90 degrees holding one
element (a disc, a quarter, a half, a ring, a triangle). Every one is
worked out, turned, into what QML draws without a
Shape module: a disc (a Rectangle with a full radius, or a ring with a
border) seen through an upright clip rectangle, or a triangle (a square
turned 45 degrees) seen through one. Quarters and halves are discs cut by
their clip; a square turned by 90 degrees about its middle covers itself,
so every clip stays upright. Coordinates are in a 400 by 400 cover;
Cover.qml scales them to the tile.

cover(id) -> {"bg", "title", "shapes": [{x, y, w, h, clip: the clip (clip
false: none needed); rx, ry, rw, rh, radius, rot, border, color, fill: the
Rectangle inside it}]}. The views ask for these cached shapes on every refresh.
"""

import functools
from urllib.parse import parse_qs, quote, unquote

FAMILIES = [
    {"bg": "#C4432E", "title": "#FBF6EE", "inks": ["#FFA48A", "#FFD36E", "#FBF6EE"], "deep": "#7A2618"},
    {"bg": "#F2B441", "title": "#2E1E06", "inks": ["#D9532B", "#FFF6E8", "#2E8049"], "deep": "#B47714"},
    {"bg": "#2E8049", "title": "#FBF6EE", "inks": ["#A6E3A1", "#FFD36E", "#FBF6EE"], "deep": "#1B4D2C"},
    {"bg": "#1F827B", "title": "#FBF6EE", "inks": ["#86E6D7", "#FFB59E", "#FBF6EE"], "deep": "#10504B"},
    {"bg": "#2F6FC2", "title": "#FBF6EE", "inks": ["#A3CFFF", "#FFD36E", "#FBF6EE"], "deep": "#18407A"},
    {"bg": "#5452C2", "title": "#FBF6EE", "inks": ["#BDB9FF", "#FF9E7A", "#FBF6EE"], "deep": "#2E2B7A"},
    {"bg": "#8545AA", "title": "#FBF6EE", "inks": ["#E6B6FF", "#A6E3A1", "#FBF6EE"], "deep": "#4E2468"},
    {"bg": "#BC3A77", "title": "#FBF6EE", "inks": ["#FFA3CB", "#FFE08A", "#FBF6EE"], "deep": "#681A40"},
    {"bg": "#F6AC8C", "title": "#3A170D", "inks": ["#C4432E", "#FFF6E8", "#2F6FC2"], "deep": "#CC6E4F"},
    {"bg": "#9EDBB9", "title": "#123426", "inks": ["#1F827B", "#FFF6E8", "#E0962A"], "deep": "#5FA883"},
]
MOTIFS = [["quarter", "half"], ["circle", "dot"], ["quarter", "tri"], ["half", "dot"], ["ring", "dot"],
          ["quarter", "circle"]]
HEROES = ["circle", "rainbow", "sunrise", "target", "eclipse", "quarter"]
TURNS = [0, 90, 180, 270]
M32 = 0xFFFFFFFF


def imul(a, b):
    return (a * b) & M32


def hash32(s):
    """FNV-1a over the id's UTF-16 code units (JavaScript's charCodeAt),
    then murmur3's finaliser."""
    data = str(s).encode("utf-16-le", "surrogatepass")
    h = 2166136261
    for i in range(0, len(data), 2):
        h ^= data[i] | data[i + 1] << 8
        h = imul(h, 16777619)
    h ^= h >> 16
    h = imul(h, 0x85EBCA6B)
    h ^= h >> 13
    h = imul(h, 0xC2B2AE35)
    h ^= h >> 16
    return h


class Mulberry32:
    def __init__(self, seed):
        self.a = seed & M32

    def __call__(self):
        self.a = (self.a + 0x6D2B79F5) & M32
        a = self.a
        t = imul(a ^ (a >> 15), 1 | a)
        t = ((t + imul(t ^ (t >> 7), 61 | t)) & M32) ^ t
        return ((t ^ (t >> 14)) & M32) / 4294967296


def _r3(v):
    v = round(v, 3)
    return 0 if v == 0 else v


def _turn(px, py, c, rot):
    """(px, py) turned rot degrees clockwise (screen axes) about (c, c)."""
    dx, dy = px - c, py - c
    for _ in range(rot // 90 % 4):
        dx, dy = -dy, dx
    return c + dx, c + dy


class Shapes:
    def __init__(self):
        self.out = []

    def disc(self, box, cx, cy, r, color, clip=None, border=0.0):
        """A disc (or ring) centred at (cx, cy) in the box's own frame,
        seen through clip (x0, y0, x1, y1, the same frame) if given."""
        x, y, s, rot = box
        cx, cy = _turn(cx, cy, s / 2, rot)
        if clip:
            ax, ay = _turn(clip[0], clip[1], s / 2, rot)
            bx, by = _turn(clip[2], clip[3], s / 2, rot)
            x0, y0, x1, y1 = min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)
        else:
            x0, y0, x1, y1 = cx - r, cy - r, cx + r, cy + r
        self.add(x + x0, y + y0, x1 - x0, y1 - y0, cx - r - x0, cy - r - y0, 2 * r, 2 * r, r, 0, border, color,
                 clip is not None)

    def tri(self, box, color):
        """The triangle on the box's top and left sides: a square turned 45
        degrees about the box's top-left corner, through the box."""
        x, y, s, rot = box
        kx, ky = _turn(0, 0, s / 2, rot)
        side = s * 2 ** 0.5
        self.add(x, y, s, s, kx - side / 2, ky - side / 2, side, side, 0, 45, 0.0, color, True)

    def add(self, x, y, w, h, rx, ry, rw, rh, radius, rot, border, color, clip):
        self.out.append({"x": _r3(x), "y": _r3(y), "w": _r3(w), "h": _r3(h), "clip": clip,
                         "rx": _r3(rx), "ry": _r3(ry), "rw": _r3(rw), "rh": _r3(rh), "radius": _r3(radius),
                         "rot": rot, "border": _r3(border), "color": color, "fill": border == 0})

    def motif(self, kind, x, y, s, rot, col, alt, bg):
        box = (x, y, s, rot)
        h = s / 2
        if kind == "circle":
            self.disc(box, h, h, h, col)
        elif kind == "dot":
            self.disc(box, h, h, s * 0.2, col)
        elif kind == "quarter":
            self.disc(box, s, s, s, col, (0, 0, s, s))
        elif kind == "half":
            self.disc(box, h, s, h, col, (0, h, s, s))
        elif kind == "ring":
            self.disc(box, h, h, s * 0.4, col, border=s * 0.13)
        elif kind == "tri":
            self.tri(box, col)
        elif kind == "rainbow":
            for k, c in zip((1, 0.7, 0.4), (col, alt, bg)):
                self.disc(box, s, s, s * k, c, (s - s * k, s - s * k, s, s))
        elif kind == "sunrise":
            self.disc(box, h, s, h, col, (0, h, s, s))
            self.disc(box, s * 0.5, s * 0.21, s * 0.15, alt)
        elif kind == "target":
            self.disc(box, h, h, h, col)
            self.disc(box, h, h, s * 0.3, alt)
            self.disc(box, h, h, s * 0.13, col)
        elif kind == "eclipse":
            self.disc(box, h, h, h, col)
            self.disc(box, h, h, h, alt, (h, 0, s, s))


@functools.lru_cache(maxsize=1024)
def cover(gid):
    r = Mulberry32(hash32(gid))

    def pick(xs):
        return xs[int(r() * len(xs))]

    f = FAMILIES[hash32("palette:" + str(gid)) % len(FAMILIES)]
    shapes = Shapes()
    # One big shape on two by two cells, then small ones on the other cells
    # of the top three rows; the bottom row is left clear for the name.
    hc, hr = int(r() * 3), int(r() * 2)
    used = {(hc + dx, hr + dy) for dx in (0, 1) for dy in (0, 1)}
    hi = int(r() * 3)
    hero = f["inks"][hi]
    hero_alt = f["inks"][(hi + 1 + int(r() * 2)) % 3]
    kind = pick(HEROES)
    shapes.motif(kind, hc * 100, hr * 100, 200, pick(TURNS), hero, hero_alt, f["bg"])
    kinds = pick(MOTIFS)
    inks = [c for c in f["inks"] + [f["deep"]] if c != hero]
    small = [pick(inks), pick(inks)]
    for row in range(3):
        for col in range(4):
            if (col, row) in used or r() < 0.42:
                continue
            kind, rot, ink = pick(kinds), pick(TURNS), pick(small)
            color = f["inks"][2] if kind in ("dot", "ring") and ink == f["deep"] else ink
            shapes.motif(kind, col * 100, row * 100, 100, rot, color, f["inks"][2], f["bg"])
    return {"bg": f["bg"], "title": f["title"], "shapes": shapes.out}


def gen_cover_uri(gid):
    """QQuickImageProvider URI for a procedural cover."""
    return "image://cover/gen/" + quote(str(gid), safe="")


def file_cover_uri(gid, path, mtime_ns=0, *, jacket=False):
    """QQuickImageProvider URI for local artwork with mtime cache-busting and fallback gid."""
    kind = "jacket" if jacket else "file"
    return f"image://cover/{kind}/{int(mtime_ns)}/{quote(path, safe='')}?gid={quote(str(gid), safe='')}"


def parse_cover_id(img_id):
    """Decode a QQuickImageProvider id into (kind, gid, path_or_none, mtime_ns)."""
    body, _, query = img_id.partition("?")
    if body.startswith("gen/"):
        return "gen", unquote(body[4:]), None, 0
    if body.startswith(("file/", "jacket/")):
        kind, _, rest = body.partition("/")
        mtime_s, sep, enc_path = rest.partition("/")
        if sep:
            gid = parse_qs(query).get("gid", [""])[0]
            try:
                mtime_ns = int(mtime_s)
            except ValueError:
                mtime_ns = 0
            return kind, gid, unquote(enc_path), mtime_ns
    return "gen", unquote(body), None, 0


def cover_second(spec):
    """Secondary palette color for WallpaperArt's cover-light wash."""
    shapes = spec.get("shapes") if isinstance(spec, dict) else None
    if shapes and isinstance(shapes[0], dict):
        return shapes[0].get("color") or "#aa90ff"
    return "#aa90ff"
