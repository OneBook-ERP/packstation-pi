"""Draw one printed row of carton labels as a 203 dpi PNG, from the real TSPL program.

Example (the Helett 35 x 25 mm stock, three across):
    .venv/bin/python deploy/label_preview.py --out docs/img/label-35x25-3up.png \
        --width 35 --height 25 --columns 3 --pitch 37 --margin 1

One pixel is one printer dot; grey outlines are the label edges. Text is a stand-in monospace
font stretched to the printer font's cell, so positions and sizes are exact, letter shapes not.
"""

import argparse
import os
import sys
from datetime import datetime

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QGuiApplication

from packstation.printing.label import LabelContent, LabelSize, mm_to_dots
from packstation.printing.preview import row_image
from packstation.printing.tspl import render_tspl


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    parser.add_argument("--width", type=int, default=35)
    parser.add_argument("--height", type=int, default=25)
    parser.add_argument("--columns", type=int, default=3)
    parser.add_argument("--pitch", type=float, default=None)
    parser.add_argument("--margin", type=float, default=1)
    parser.add_argument("--code", default="S01-HAFATQD7YM")
    parser.add_argument("--item", default="Round 500ML T/T")
    parser.add_argument("--packs", type=int, default=10)
    parser.add_argument("--per-pack", type=int, default=100)
    parser.add_argument("--grams", type=int, default=45120)
    parser.add_argument("--partial", action="store_true")
    parser.add_argument("--scale", type=int, default=1, help="enlarge the PNG this many times")
    args = parser.parse_args()
    size = LabelSize(args.width, args.height, columns=args.columns, column_pitch_mm=args.pitch,
                     margin_left_mm=args.margin)
    content = LabelContent(
        carton_code=args.code, item_name=args.item, pack_count=args.packs,
        items_per_pack=args.per_pack, total_weight_g=args.grams,
        closed_at=datetime(2026, 12, 9, 14, 32), station_code="S01", is_partial=args.partial,
    )
    program = render_tspl(content, size)
    _app = QGuiApplication(sys.argv[:1])
    cells = [(offset, mm_to_dots(args.width)) for offset in size.column_offsets_dots]
    image = row_image(program, cells)
    if args.scale > 1:
        image = image.scaled(image.width() * args.scale, image.height() * args.scale)
    image.save(args.out)
    sys.stdout.write(program.decode("ascii"))


if __name__ == "__main__":
    main()
