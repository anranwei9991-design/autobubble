"""Generate a fictitious two-plate DXF for trying the CAD view."""

from pathlib import Path

import ezdxf
from ezdxf import units


def main():
    drawing = ezdxf.new("R2010")
    drawing.units = units.MM
    model = drawing.modelspace()

    for x, width, height in ((0, 220, 110), (260, 165, 90)):
        model.add_lwpolyline([(x, 0), (x + width, 0), (x + width, height), (x, height)], close=True)
        for dx in (35, width - 35):
            for y in (25, height - 25):
                model.add_circle((x + dx, y), 3)
        model.add_circle((x + width / 2, height / 2), 10)

    target = Path("demo-plates.dxf")
    if target.exists():
        raise SystemExit(f"File already exists: {target}")
    drawing.saveas(target)
    print(target.resolve())


if __name__ == "__main__":
    main()
