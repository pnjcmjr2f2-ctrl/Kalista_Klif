"""Generate original, release-only artwork and non-artwork compatibility data."""
import json
from pathlib import Path
import sys

from PIL import Image, ImageDraw


def prepare(repo, stage):
    maps = stage / "components" / "tactical_map" / "maps"
    maps.mkdir(parents=True, exist_ok=True)
    records = json.loads((repo / "components/tactical_map/maps/catalog.json").read_text(encoding="utf-8"))
    (maps / "legacy_dimensions.json").write_text(json.dumps([
        dict(id=row["id"], width=row["width"], height=row["height"],
             name="Карта из прежнего выпуска (" + row["id"] + ")", unavailable=True)
        for row in records], ensure_ascii=False), encoding="utf-8")
    grid = Image.new("RGB", (800, 600), "#232842")
    draw = ImageDraw.Draw(grid)
    draw.rectangle((0, 230, 800, 370), fill="#34445d")
    draw.rectangle((280, 0, 520, 600), fill="#574b59")
    for x in range(0, 800, 20):
        draw.line((x, 0, x, 600), fill="#697083")
    for y in range(0, 600, 20):
        draw.line((0, y, 800, y), fill="#697083")
    grid.save(maps / "atlas-crossing.webp", lossless=True)
    (maps / "catalog.json").write_text(json.dumps([
        dict(id="atlas-crossing", file="atlas-crossing.webp", name="Переправа Atlas",
             category="Боевая", width=800, height=600, author="Chronicle RPG Atlas",
             license="Оригинальный ресурс этого выпуска")
    ], ensure_ascii=False), encoding="utf-8")

    image = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((24, 24, 488, 488), radius=84, fill="#291e3c")
    draw.ellipse((118, 118, 394, 394), outline="#d3bedf", width=22)
    draw.polygon(((256, 91), (298, 256), (256, 421), (214, 256)), fill="#d3bedf")
    draw.polygon(((91, 256), (256, 219), (421, 256), (256, 293)), fill="#b68ed1")
    draw.ellipse((231, 231, 281, 281), fill="#f3c488")
    image.save(stage / "atlas.ico", sizes=[(16, 16), (32, 32), (48, 48), (128, 128), (256, 256)])
    image.save(stage / "atlas.icns")


if __name__ == "__main__":
    prepare(Path(sys.argv[1]), Path(sys.argv[2]))
