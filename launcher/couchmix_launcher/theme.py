"""Console colors. Check foreground/surface pairs in tests/test_theme.py.

The accent marks controller focus. Covers use it as an outline, while
controls use it as their fill with accentInk for text and icons. Scrims
are QML #AARRGGBB colors.
"""

THEMES = {
    "light": {
        "light": True,
        "ground": "#F4F5F7",
        "raised": "#E5E8EE",
        "raised2": "#D6DBE4",
        "text": "#0A0A0C",
        "muted": "#505766",
        "accent": "#1D5BFF",
        "accentInk": "#FFFFFF",
        "sky": "#1745B8",
        "coral": "#A51D38",
        "scrim": "#70101527",
    },
    "dark": {
        "light": False,
        "ground": "#101527",
        "raised": "#222C49",
        "raised2": "#313D5B",
        "text": "#EFFAFF",
        "muted": "#BEC9E2",
        "accent": "#BDFA60",
        "accentInk": "#101527",
        "sky": "#9BE3F0",
        "coral": "#FFA5B6",
        "scrim": "#A0040712",
    },
}


def lum(h):
    def linear(c):
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    rgb = h.lstrip("#")
    r, g, b = (linear(int(rgb[i:i + 2], 16) / 255) for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(x, y):
    a, b = lum(x), lum(y)
    return (max(a, b) + 0.05) / (min(a, b) + 0.05)
