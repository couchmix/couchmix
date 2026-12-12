"""Cut a device photo out of its white background for the shop's device thumbnails.

    python sites/couchmix.gg/cutout_photo.py sites/couchmix.gg/public/assets/rock-5c.webp

writes rock-5c-cutout.webp beside the photo. Needs Pillow. Lower --threshold
when a pale shadow survives around the device, and raise it when pale parts of
the device go missing.
"""

import argparse
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

SIZE = (144, 96)


def cutout(photo, threshold):
    image = Image.open(photo).convert("RGB")
    darkest = ImageChops.darker(ImageChops.darker(*image.split()[:2]), image.split()[2])
    pale = darkest.point(lambda value: 255 if value >= threshold else 0)
    # Flood the background in from a pale frame, so pale parts inside the device stay.
    width, height = pale.size
    framed = Image.new("L", (width + 2, height + 2), 255)
    framed.paste(pale, (1, 1))
    ImageDraw.floodfill(framed, (0, 0), 128)
    alpha = framed.crop((1, 1, width + 1, height + 1)).point(lambda value: 0 if value == 128 else 255)
    image.putalpha(alpha.filter(ImageFilter.MinFilter(3)))
    return image.convert("RGBa").resize(SIZE, Image.LANCZOS).convert("RGBA")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("photo", type=Path)
    parser.add_argument("--threshold", type=int, default=244,
                        help="darkest channel value that still counts as background (default 244)")
    args = parser.parse_args()
    target = args.photo.with_name(f"{args.photo.stem}-cutout.webp")
    cutout(args.photo, args.threshold).save(target, "WEBP", quality=90, method=6)
    print(target)


if __name__ == "__main__":
    main()
