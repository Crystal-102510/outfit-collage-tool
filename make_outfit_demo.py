#!/usr/bin/env python3
from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError

try:
    from rembg import remove as rembg_remove
    _REMBG_AVAILABLE = True
    _REMBG_IMPORT_ERROR: Exception | None = None
except Exception as exc:
    rembg_remove = None
    _REMBG_AVAILABLE = False
    _REMBG_IMPORT_ERROR = exc


ROOT = Path(__file__).resolve().parent
SOURCE_DIR = ROOT / "source_images"
CUTOUT_DIR = ROOT / "cutouts"
OUTPUT_DIR = ROOT / "output"


CANVAS_W = 1400
CANVAS_H = 1800
PAD = 90


SLOTS = {
    "top": (365, 150, 670, 530),
    "bottom": (165, 580, 570, 1380),
    "cap": (845, 165, 1135, 420),
    "bag": (790, 585, 1250, 965),
    "shoe": (820, 1140, 1235, 1440),
    "accessory": (980, 445, 1200, 610),
}


SOURCE_NOTES = {
    "baseball_cap.jpg": "Wikimedia Commons: File:Baseball cap.jpg",
    "doctor_bag.jpg": "Wikimedia Commons: File:Belber Doctor Bag.jpg",
    "dress_shirt.jpg": "Wikimedia Commons: File:Arnaud Rousseau Dress Shirt with a Modern Spread Collar.jpg",
    "handbag.jpg": "Wikimedia Commons: File:Bandee Handytasche Vorderseite.jpg",
    "jeans.jpg": "Wikimedia Commons: File:Jeans BW 2 (3213391837).jpg",
    "sneaker.jpg": "Wikimedia Commons: File:ASICS GEL-Kayano 19.jpg",
    "tshirt.jpg": "Wikimedia Commons: File:T-shirt2.jpg",
}

EXCLUDE_FROM_DEMO = {
    "handbag.jpg",      # downloaded test file is a phone armband, not a bag
    "tshirt.jpg",       # non-white textile background is useful later, but weak for the first visual demo
    "white_tshirt.png", # failed redirect response saved as HTML
}


def infer_kind(path: Path, image: Image.Image) -> str:
    name = path.stem.lower()
    w, h = image.size
    if "jean" in name or "pant" in name or h > w * 1.7:
        return "bottom"
    if "shirt" in name or "tee" in name or "top" in name:
        return "top"
    if "cap" in name or "hat" in name:
        return "cap"
    if "bag" in name or "hand" in name:
        return "bag"
    if "shoe" in name or "sneaker" in name or "asics" in name:
        return "shoe"
    return "accessory"


def open_rgb(path: Path) -> Image.Image | None:
    try:
        return Image.open(path).convert("RGB")
    except (UnidentifiedImageError, OSError):
        return None


def remove_light_background(image: Image.Image) -> Image.Image:
    """Remove background using rembg (U2Net) when available, falling back to color-distance."""
    img = ImageOps.exif_transpose(image)
    if _REMBG_AVAILABLE:
        return rembg_remove(img.convert("RGBA"))

    # Fallback: color-distance matte against the border color.
    rgb = np.array(img.convert("RGB"))
    h, w = rgb.shape[:2]
    border = max(8, min(h, w) // 30)
    samples = np.concatenate(
        [
            rgb[:border, :, :].reshape(-1, 3),
            rgb[-border:, :, :].reshape(-1, 3),
            rgb[:, :border, :].reshape(-1, 3),
            rgb[:, -border:, :].reshape(-1, 3),
        ],
        axis=0,
    )
    bg = np.median(samples, axis=0).astype(np.float32)
    dist = np.linalg.norm(rgb.astype(np.float32) - bg, axis=2)

    alpha = np.clip((dist - 18) * 7, 0, 255).astype(np.uint8)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    if float(bg.mean()) > 238:
        shadow_candidate = (gray < 245).astype(np.uint8) * 255
        alpha = np.maximum(alpha, cv2.GaussianBlur(shadow_candidate, (0, 0), 1.0))

    kernel = np.ones((5, 5), np.uint8)
    alpha = cv2.morphologyEx(alpha, cv2.MORPH_OPEN, kernel, iterations=1)
    alpha = cv2.morphologyEx(alpha, cv2.MORPH_CLOSE, kernel, iterations=2)

    n, labels, stats, _ = cv2.connectedComponentsWithStats((alpha > 20).astype(np.uint8), 8)
    if n > 1:
        biggest = 1 + np.argmax(stats[1:, cv2.CC_STAT_AREA])
        alpha = np.where(labels == biggest, alpha, 0).astype(np.uint8)

    alpha = cv2.GaussianBlur(alpha, (0, 0), 0.8)
    rgba = np.dstack([rgb, alpha])
    return Image.fromarray(rgba, "RGBA")


def trim_alpha(image: Image.Image, margin: int = 20) -> Image.Image:
    alpha = np.array(image.getchannel("A"))
    ys, xs = np.where(alpha > 16)
    if len(xs) == 0 or len(ys) == 0:
        return image
    left = max(0, int(xs.min()) - margin)
    top = max(0, int(ys.min()) - margin)
    right = min(image.width, int(xs.max()) + margin)
    bottom = min(image.height, int(ys.max()) + margin)
    return image.crop((left, top, right, bottom))


def fit_into(image: Image.Image, box: tuple[int, int, int, int]) -> Image.Image:
    x1, y1, x2, y2 = box
    max_w = x2 - x1
    max_h = y2 - y1
    scale = min(max_w / image.width, max_h / image.height)
    new_size = (max(1, int(image.width * scale)), max(1, int(image.height * scale)))
    return image.resize(new_size, Image.Resampling.LANCZOS)


def paste_center(canvas: Image.Image, item: Image.Image, box: tuple[int, int, int, int]) -> None:
    x1, y1, x2, y2 = box
    x = x1 + ((x2 - x1) - item.width) // 2
    y = y1 + ((y2 - y1) - item.height) // 2
    canvas.alpha_composite(item, (x, y))


def make_source_sheet(paths: list[Path]) -> None:
    thumbs = []
    for path in paths:
        image = open_rgb(path)
        if image is None:
            continue
        image.thumbnail((300, 300), Image.Resampling.LANCZOS)
        thumb = Image.new("RGB", (320, 360), "white")
        thumb.paste(image, ((320 - image.width) // 2, 20))
        ImageDraw.Draw(thumb).text((16, 326), path.name[:32], fill=(60, 60, 60))
        thumbs.append(thumb)

    sheet = Image.new("RGB", (1040, 760), (248, 248, 248))
    for idx, thumb in enumerate(thumbs):
        x = 20 + (idx % 3) * 340
        y = 20 + (idx // 3) * 380
        sheet.paste(thumb, (x, y))
    sheet.save(OUTPUT_DIR / "source_contact_sheet.jpg", quality=92)


def make_collage(items: list[dict]) -> None:
    canvas = Image.new("RGBA", (CANVAS_W, CANVAS_H), "white")
    draw = ImageDraw.Draw(canvas)
    try:
        title_font = ImageFont.truetype("/System/Library/Fonts/HelveticaNeue.ttc", 62)
        small_font = ImageFont.truetype("/System/Library/Fonts/HelveticaNeue.ttc", 28)
    except OSError:
        title_font = ImageFont.load_default()
        small_font = ImageFont.load_default()

    draw.text((PAD, 70), "cleanfit auto collage demo", fill=(25, 25, 25), font=title_font)
    draw.text((PAD, 145), "batch cutout -> trim -> scale -> white-background outfit layout", fill=(120, 120, 120), font=small_font)

    used = set()
    for item in items:
        kind = item["kind"]
        slot = kind if kind in SLOTS else "accessory"
        if slot in used:
            slot = "accessory"
        used.add(slot)
        cutout = Image.open(item["cutout"]).convert("RGBA")
        fitted = fit_into(cutout, SLOTS[slot])
        paste_center(canvas, fitted, SLOTS[slot])

    draw.rounded_rectangle((PAD, 1580, CANVAS_W - PAD, 1668), radius=26, outline=(225, 225, 225), width=2)
    draw.text((PAD + 34, 1604), "Demo note: cutout uses rembg (U2Net) locally; production can swap in Ali/Baidu/Volcengine cutout API.", fill=(90, 90, 90), font=small_font)

    out = OUTPUT_DIR / "outfit_collage_demo.png"
    canvas.convert("RGB").save(out, quality=95)


def write_html(items: list[dict]) -> None:
    rows = "\n".join(
        f"<tr><td>{Path(i['source']).name}</td><td>{i['kind']}</td><td>{SOURCE_NOTES.get(Path(i['source']).name, 'local demo source')}</td></tr>"
        for i in items
    )
    html = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Outfit Collage Demo</title>
  <style>
    body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif; color: #202124; background: #f6f6f4; }}
    main {{ max-width: 1180px; margin: 0 auto; padding: 42px 28px 64px; }}
    h1 {{ font-size: 34px; margin: 0 0 10px; letter-spacing: 0; }}
    p {{ color: #626262; line-height: 1.7; margin: 0 0 28px; }}
    .grid {{ display: grid; grid-template-columns: 0.92fr 1.08fr; gap: 24px; align-items: start; }}
    figure {{ margin: 0; background: white; border: 1px solid #e8e5df; border-radius: 8px; overflow: hidden; }}
    img {{ width: 100%; display: block; }}
    figcaption {{ padding: 14px 16px; color: #666; font-size: 14px; border-top: 1px solid #eee; }}
    table {{ width: 100%; border-collapse: collapse; margin-top: 28px; background: white; border: 1px solid #e8e5df; border-radius: 8px; overflow: hidden; }}
    th, td {{ padding: 12px 14px; border-bottom: 1px solid #eee; text-align: left; font-size: 14px; }}
    th {{ background: #fafafa; }}
    @media (max-width: 820px) {{ .grid {{ grid-template-columns: 1fr; }} }}
  </style>
</head>
<body>
  <main>
    <h1>服饰单品自动抠图组合 Demo</h1>
    <p>这个页面展示第一版可视化样片：输入一批服饰素材，自动生成透明抠图，再组合成一张白底 cleanfit 穿搭集合图。当前用 rembg(U2Net) 本地深度学习抠图，生产版可以替换为国内 AI 抠图 API。</p>
    <section class="grid">
      <figure>
        <img src="output/source_contact_sheet.jpg" alt="source images">
        <figcaption>输入素材：批量来源图</figcaption>
      </figure>
      <figure>
        <img src="output/outfit_collage_demo.png" alt="outfit collage demo">
        <figcaption>输出效果：白底穿搭集合图</figcaption>
      </figure>
    </section>
    <table>
      <thead><tr><th>素材</th><th>自动分类</th><th>来源说明</th></tr></thead>
      <tbody>{rows}</tbody>
    </table>
  </main>
</body>
</html>
"""
    (ROOT / "demo.html").write_text(html, encoding="utf-8")


def main() -> None:
    CUTOUT_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    source_paths = [path for path in sorted(SOURCE_DIR.iterdir()) if path.name not in EXCLUDE_FROM_DEMO]
    items = []
    for path in source_paths:
        image = open_rgb(path)
        if image is None:
            continue
        cutout = trim_alpha(remove_light_background(image))
        cutout_path = CUTOUT_DIR / f"{path.stem}.png"
        cutout.save(cutout_path)
        items.append(
            {
                "source": str(path),
                "cutout": str(cutout_path),
                "kind": infer_kind(path, image),
            }
        )

    priority = {"top": 0, "bottom": 1, "cap": 2, "bag": 3, "shoe": 4, "accessory": 5}
    items.sort(key=lambda item: priority.get(item["kind"], 9))
    make_source_sheet([Path(item["source"]) for item in items])
    make_collage(items)
    write_html(items)
    (OUTPUT_DIR / "manifest.json").write_text(json.dumps(items, indent=2), encoding="utf-8")
    print(f"wrote {OUTPUT_DIR / 'outfit_collage_demo.png'}")
    print(f"wrote {ROOT / 'demo.html'}")


if __name__ == "__main__":
    main()
