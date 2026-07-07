#!/usr/bin/env python3
"""Split one full-body photo into per-item apparel cutouts.

The current single-item pipeline (make_outfit_demo / feishu_outfit_worker / web_app)
expects one image per item and knows the category from the slot/field/filename.

This module adds the missing step: given ONE full-body photo of a dressed model,
produce a ``dict[str, Path]`` of per-slot cutouts (top / bottom / shoe / bag / cap)
that plugs straight into ``compose_result``.

Two backends:

- ``AliyunClothSegmenter``: calls Alibaba Cloud "服饰分割 SegmentCloth", which
  returns temporary URLs for transparent PNG cutouts or class masks.
  Credentials come from ``ALIBABA_CLOUD_ACCESS_KEY_ID`` /
  ``ALIBABA_CLOUD_ACCESS_KEY_SECRET``. The old ``ALIYUN_*`` names are also
  accepted for compatibility.
- ``LocalBandSegmenter``: a no-API fallback that mattes the person and splits the
  silhouette into vertical bands. Rough by design — only so the web flow is
  clickable before a real API key exists.
"""
from __future__ import annotations

import io
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Protocol

import numpy as np
from PIL import Image, ImageOps

from make_outfit_demo import remove_light_background, trim_alpha


def _load_env_file(path: Path) -> None:
    """Load `export KEY=VALUE` lines from a local env file into os.environ.

    Lets `python3 web_app.py` pick up aliyun_config.env without a manual
    `source`. Existing environment values always win, so an explicit export
    in the shell still overrides the file.
    """
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_env_file(Path(__file__).resolve().parent / "aliyun_config.env")


# Map every garment class a backend might return to one of our layout slots.
# Slots are intentionally few: the template only has top/bottom/shoe/bag/cap.
SLOT_FOR_CLOTH_CLASS = {
    # tops / one-pieces -> top
    "tops": "top",
    "top": "top",
    "coat": "top",
    "dress": "top",
    "jacket": "top",
    "suit": "top",
    # lower body -> bottom
    "trousers": "bottom",
    "pants": "bottom",
    "skirt": "bottom",
    "shorts": "bottom",
    # feet
    "shoes": "shoe",
    "shoe": "shoe",
    "boots": "shoe",
    # carried
    "bag": "bag",
    "handbag": "bag",
    # head
    "hat": "cap",
    "cap": "cap",
}

ALIYUN_CLOTH_CLASSES = ["tops", "coat", "skirt", "pants", "bag", "shoes", "hat"]
GENERIC_CUTOUT_CLASS = "__foreground__"
COMMODITY_MAX_UPLOAD_DIMENSION = 1999
DEFAULT_ALIYUN_SEGMENT_RETRIES = 5
PLACEHOLDER_ENV_VALUES = {
    "your_access_key_id",
    "your_access_key_secret",
    "your_aliyun_access_key_id",
    "your_aliyun_access_key_secret",
    "your-alibaba-cloud-access-key-id",
    "your-alibaba-cloud-access-key-secret",
    "replace_me",
    "replace-with-your-key",
    "change_me",
    "changeme",
    "xxx",
    "xxxx",
    "xxxxxxxx",
}

# Manual single-item uploads usually use SegmentCommodity for whole-foreground
# product cutouts. Caps are handled by SegmentFood in web_app.process_web_cutout
# because current live tests remove model face/hair better than generic mattes.
GARMENT_SLOTS = {"top", "bottom"}


def aliyun_segment_retries() -> int:
    raw_value = os.getenv("ALIYUN_SEGMENT_RETRIES", "").strip()
    if not raw_value:
        return DEFAULT_ALIYUN_SEGMENT_RETRIES
    try:
        return max(1, min(12, int(raw_value)))
    except ValueError:
        return DEFAULT_ALIYUN_SEGMENT_RETRIES


def sleep_before_aliyun_retry(attempt: int) -> None:
    import time

    time.sleep(min(15.0, 1.5 * (2 ** attempt)))


# When two detected garments land in the same slot, keep the one with the
# larger opaque area (more pixels = the more prominent item).
def _alpha_area(image: Image.Image) -> int:
    return int((np.array(image.getchannel("A")) > 16).sum())


class ClothSegmenter(Protocol):
    def segment(self, image_path: Path) -> list[tuple[str, Image.Image]]:
        """Return [(cloth_class, RGBA cutout), ...] for one full-body photo."""
        ...


class AliyunClothSegmenter:
    """Alibaba Cloud 视觉智能开放平台 - 服饰分割 SegmentCloth.

    Requires the official SDK and the http client used to fetch result images::

        pip install alibabacloud_imageseg20191230 alibabacloud_tea_openapi \
            alibabacloud_tea_util requests

    Docs: https://help.aliyun.com/document_detail/155939.html
    """

    api_name = "SegmentCloth"
    DEFAULT_ENDPOINT = "imageseg.cn-shanghai.aliyuncs.com"

    def __init__(
        self,
        access_key_id: str | None = None,
        access_key_secret: str | None = None,
        endpoint: str | None = None,
        cloth_classes: list[str] | None = None,
    ):
        self.access_key_id = access_key_id or aliyun_env("ACCESS_KEY_ID")
        self.access_key_secret = access_key_secret or aliyun_env("ACCESS_KEY_SECRET")
        self.endpoint = endpoint or os.getenv("ALIYUN_IMAGESEG_ENDPOINT", self.DEFAULT_ENDPOINT)
        self.cloth_classes = cloth_classes or ALIYUN_CLOTH_CLASSES
        if not self.access_key_id or not self.access_key_secret:
            raise RuntimeError(
                "Aliyun cloth segmentation needs ALIBABA_CLOUD_ACCESS_KEY_ID / "
                "ALIBABA_CLOUD_ACCESS_KEY_SECRET, or compatible ALIYUN_* env vars."
            )

    def segment(self, image_path: Path) -> list[tuple[str, Image.Image]]:
        try:
            from alibabacloud_imageseg20191230.client import Client
            from alibabacloud_imageseg20191230.models import SegmentClothAdvanceRequest
            from alibabacloud_tea_openapi.models import Config
            from alibabacloud_tea_util.models import RuntimeOptions
        except ImportError as exc:
            raise RuntimeError(
                "missing Aliyun SDK; run: pip install alibabacloud_imageseg20191230 "
                "alibabacloud_tea_openapi alibabacloud_tea_util"
            ) from exc
        import requests

        # The SDK first uploads the photo to a temporary OSS bucket, then calls
        # SegmentCloth. Both the default read timeout (5s) and transient SSL/502
        # blips on that OSS upload routinely fail the very first call, so bump the
        # timeouts and retry the whole request a few times.
        def run_once() -> Any:
            config = Config(
                access_key_id=self.access_key_id,
                access_key_secret=self.access_key_secret,
                endpoint=self.endpoint,
            )
            client = Client(config)
            request = SegmentClothAdvanceRequest()
            # Ask Aliyun for category-level masks when the SDK supports it.
            # Older SDKs may ignore these and still return a single ImageURL.
            request.out_mode = 1
            request.cloth_class = self.cloth_classes
            runtime = RuntimeOptions()
            runtime.connect_timeout = 10000
            runtime.read_timeout = 60000
            with open(image_path, "rb") as stream:
                request.image_urlobject = stream
                return client.segment_cloth_advance(request, runtime)

        last_exc: Exception | None = None
        retries = aliyun_segment_retries()
        for attempt in range(retries):
            try:
                response = run_once()
                break
            except Exception as exc:  # SSL/timeout on the SDK's internal OSS upload
                last_exc = exc
                if attempt < retries - 1:
                    sleep_before_aliyun_retry(attempt)
        else:
            raise RuntimeError(f"Aliyun SegmentCloth failed after {retries} tries: {last_exc}")

        elements = getattr(getattr(response.body, "data", None), "elements", None) or []
        with Image.open(image_path) as source_image:
            source = source_image.convert("RGBA")
        results: list[tuple[str, Image.Image]] = []
        for element in elements:
            for cloth_class, mask_url in iter_class_urls(field_value(element, "class_url", "ClassUrl")):
                mask = download_image(mask_url, requests)
                results.append((cloth_class, apply_mask(source, mask)))

            cloth_class = str(field_value(element, "cloth_class", "ClothClass") or GENERIC_CUTOUT_CLASS).lower()
            image_url = field_value(element, "image_url", "ImageURL")
            if image_url:
                results.append((cloth_class, download_image(str(image_url), requests).convert("RGBA")))
        return results


class AliyunCommoditySegmenter:
    """Alibaba Cloud 视觉智能开放平台 - 商品分割 SegmentCommodity.

    This is for single-item uploads. It returns the whole foreground commodity
    instead of a garment-class mask, so it is better suited to preserving pants,
    shoes, bags, and other product photos intact.
    """

    api_name = "SegmentCommodity"
    DEFAULT_ENDPOINT = "imageseg.cn-shanghai.aliyuncs.com"

    def __init__(
        self,
        access_key_id: str | None = None,
        access_key_secret: str | None = None,
        endpoint: str | None = None,
        return_form: str = "crop",
    ):
        self.access_key_id = access_key_id or aliyun_env("ACCESS_KEY_ID")
        self.access_key_secret = access_key_secret or aliyun_env("ACCESS_KEY_SECRET")
        self.endpoint = endpoint or os.getenv("ALIYUN_IMAGESEG_ENDPOINT", self.DEFAULT_ENDPOINT)
        self.return_form = return_form
        if not self.access_key_id or not self.access_key_secret:
            raise RuntimeError(
                "Aliyun commodity segmentation needs ALIBABA_CLOUD_ACCESS_KEY_ID / "
                "ALIBABA_CLOUD_ACCESS_KEY_SECRET, or compatible ALIYUN_* env vars."
            )

    def upload_image_path(self, image_path: Path) -> tuple[Path, Path | None]:
        with Image.open(image_path) as image:
            normalized = ImageOps.exif_transpose(image)
            if normalized.width < 2000 and normalized.height < 2000:
                return image_path, None

            normalized.thumbnail(
                (COMMODITY_MAX_UPLOAD_DIMENSION, COMMODITY_MAX_UPLOAD_DIMENSION),
                Image.Resampling.LANCZOS,
            )
            if normalized.mode == "RGBA":
                rgb = Image.new("RGB", normalized.size, "white")
                rgb.paste(normalized, mask=normalized.getchannel("A"))
            else:
                rgb = normalized.convert("RGB")

        temp_file = tempfile.NamedTemporaryFile(
            prefix="aliyun_commodity_",
            suffix=".jpg",
            delete=False,
        )
        temp_path = Path(temp_file.name)
        temp_file.close()
        rgb.save(temp_path, quality=92, optimize=True)
        return temp_path, temp_path

    def cutout(self, image_path: Path) -> Image.Image:
        try:
            from alibabacloud_imageseg20191230.client import Client
            from alibabacloud_imageseg20191230.models import SegmentCommodityAdvanceRequest
            from alibabacloud_tea_openapi.models import Config
            from alibabacloud_tea_util.models import RuntimeOptions
        except ImportError as exc:
            raise RuntimeError(
                "missing Aliyun SDK; run: pip install alibabacloud_imageseg20191230 "
                "alibabacloud_tea_openapi alibabacloud_tea_util"
            ) from exc
        import requests

        def run_once() -> Any:
            config = Config(
                access_key_id=self.access_key_id,
                access_key_secret=self.access_key_secret,
                endpoint=self.endpoint,
            )
            client = Client(config)
            request = SegmentCommodityAdvanceRequest()
            request.return_form = self.return_form
            runtime = RuntimeOptions()
            runtime.connect_timeout = 10000
            runtime.read_timeout = 60000
            upload_path, temp_path = self.upload_image_path(image_path)
            try:
                stream = open(upload_path, "rb")
            except OSError:
                if temp_path is not None:
                    temp_path.unlink(missing_ok=True)
                raise
            with stream:
                request.image_urlobject = stream
                try:
                    return client.segment_commodity_advance(request, runtime)
                finally:
                    if temp_path is not None:
                        temp_path.unlink(missing_ok=True)

        last_exc: Exception | None = None
        retries = aliyun_segment_retries()
        for attempt in range(retries):
            try:
                response = run_once()
                break
            except Exception as exc:
                last_exc = exc
                if attempt < retries - 1:
                    sleep_before_aliyun_retry(attempt)
        else:
            raise RuntimeError(f"Aliyun SegmentCommodity failed after {retries} tries: {last_exc}")

        image_url = field_value(getattr(response.body, "data", None), "image_url", "ImageURL")
        if not image_url:
            raise RuntimeError("Aliyun SegmentCommodity returned no ImageURL")
        return download_image(str(image_url), requests).convert("RGBA")


class AliyunFoodSegmenter:
    """Alibaba Cloud 视觉智能开放平台 - 食品分割 SegmentFood.

    This is intentionally used for cap uploads after live API comparison: for
    hat photos that include part of a model's face or hair, SegmentFood kept the
    hat while SegmentCommodity/CommonImage kept the unwanted face foreground.
    """

    api_name = "SegmentFood"
    DEFAULT_ENDPOINT = "imageseg.cn-shanghai.aliyuncs.com"

    def __init__(
        self,
        access_key_id: str | None = None,
        access_key_secret: str | None = None,
        endpoint: str | None = None,
    ):
        self.access_key_id = access_key_id or aliyun_env("ACCESS_KEY_ID")
        self.access_key_secret = access_key_secret or aliyun_env("ACCESS_KEY_SECRET")
        self.endpoint = endpoint or os.getenv("ALIYUN_IMAGESEG_ENDPOINT", self.DEFAULT_ENDPOINT)
        if not self.access_key_id or not self.access_key_secret:
            raise RuntimeError(
                "Aliyun food segmentation needs ALIBABA_CLOUD_ACCESS_KEY_ID / "
                "ALIBABA_CLOUD_ACCESS_KEY_SECRET, or compatible ALIYUN_* env vars."
            )

    def cutout(self, image_path: Path) -> Image.Image:
        try:
            from alibabacloud_imageseg20191230.client import Client
            from alibabacloud_imageseg20191230.models import SegmentFoodAdvanceRequest
            from alibabacloud_tea_openapi.models import Config
            from alibabacloud_tea_util.models import RuntimeOptions
        except ImportError as exc:
            raise RuntimeError(
                "missing Aliyun SDK; run: pip install alibabacloud_imageseg20191230 "
                "alibabacloud_tea_openapi alibabacloud_tea_util"
            ) from exc
        import requests

        def run_once() -> Any:
            config = Config(
                access_key_id=self.access_key_id,
                access_key_secret=self.access_key_secret,
                endpoint=self.endpoint,
            )
            client = Client(config)
            request = SegmentFoodAdvanceRequest()
            runtime = RuntimeOptions()
            runtime.connect_timeout = 10000
            runtime.read_timeout = 60000
            with open(image_path, "rb") as stream:
                request.image_urlobject = stream
                return client.segment_food_advance(request, runtime)

        last_exc: Exception | None = None
        retries = aliyun_segment_retries()
        for attempt in range(retries):
            try:
                response = run_once()
                break
            except Exception as exc:
                last_exc = exc
                if attempt < retries - 1:
                    sleep_before_aliyun_retry(attempt)
        else:
            raise RuntimeError(f"Aliyun SegmentFood failed after {retries} tries: {last_exc}")

        image_url = field_value(getattr(response.body, "data", None), "image_url", "ImageURL")
        if not image_url:
            raise RuntimeError("Aliyun SegmentFood returned no ImageURL")
        cutout = download_image(str(image_url), requests).convert("RGBA")
        if _alpha_area(cutout) <= 0:
            raise RuntimeError("Aliyun SegmentFood returned an empty cutout")
        return cutout


class LocalBandSegmenter:
    """No-API fallback: rembg-matte the person, split the silhouette into vertical bands.

    The person matte now comes from rembg (U2Net) via remove_light_background,
    so edges are clean even without an API key. The split itself is still crude —
    it has no idea what a garment is — so configure Aliyun for real per-item
    segmentation. Bands (as a fraction of the matted person's height):
        top   : 0%   - 48%
        bottom: 42%  - 80%
        shoe  : 80%  - 100%
    """

    BANDS = {
        "top": (0.00, 0.48),
        "bottom": (0.42, 0.80),
        "shoe": (0.80, 1.00),
    }

    def segment(self, image_path: Path) -> list[tuple[str, Image.Image]]:
        person = remove_light_background(Image.open(image_path))
        alpha = np.array(person.getchannel("A"))
        ys, xs = np.where(alpha > 16)
        if len(ys) == 0:
            return []
        top_y, bottom_y = int(ys.min()), int(ys.max())
        span = max(1, bottom_y - top_y)

        results: list[tuple[str, Image.Image]] = []
        for slot, (lo, hi) in self.BANDS.items():
            y1 = top_y + int(lo * span)
            y2 = top_y + int(hi * span)
            band = person.copy()
            band_alpha = np.array(band.getchannel("A"))
            mask = np.zeros_like(band_alpha)
            mask[y1:y2, :] = band_alpha[y1:y2, :]
            band.putalpha(Image.fromarray(mask))
            if _alpha_area(band) > 0:
                results.append((slot, band))
        return results


def build_segmenter() -> tuple[ClothSegmenter, str]:
    """Pick a backend from the environment.

    Returns (segmenter, backend_name). Falls back to the local band splitter
    when Aliyun credentials are absent, so the web flow never hard-fails.
    """
    if has_aliyun_credentials():
        return AliyunClothSegmenter(), "aliyun"
    return LocalBandSegmenter(), "local"


def is_placeholder_env_value(value: str | None) -> bool:
    """Return True for example values that must not enable a paid API backend."""
    if value is None:
        return True
    normalized = value.strip().strip('"').strip("'").lower()
    if not normalized:
        return True
    if normalized in PLACEHOLDER_ENV_VALUES:
        return True
    if normalized.startswith("your_") or normalized.startswith("your-"):
        return True
    return normalized.startswith("<") and normalized.endswith(">")


def configured_env_value(name: str) -> str:
    value = os.getenv(name, "").strip()
    return "" if is_placeholder_env_value(value) else value


def aliyun_env(suffix: str) -> str:
    """Read official Alibaba Cloud env names first, then legacy aliases."""
    for prefix in ("ALIBABA_CLOUD", "ALIYUN"):
        value = configured_env_value(f"{prefix}_{suffix}")
        if value:
            return value
    return ""


def has_aliyun_credentials() -> bool:
    return bool(aliyun_env("ACCESS_KEY_ID") and aliyun_env("ACCESS_KEY_SECRET"))


def web_backend_name() -> str:
    return "aliyun" if has_aliyun_credentials() else "local"


def field_value(value: Any, *names: str) -> Any:
    if value is None:
        return None
    if isinstance(value, dict):
        for name in names:
            if name in value:
                return value[name]
        return None
    for name in names:
        found = getattr(value, name, None)
        if found is not None:
            return found
    if hasattr(value, "to_map"):
        try:
            return field_value(value.to_map(), *names)
        except Exception:
            return None
    return None


def iter_class_urls(raw: Any) -> list[tuple[str, str]]:
    if raw is None:
        return []
    if hasattr(raw, "to_map"):
        try:
            raw = raw.to_map()
        except Exception:
            pass
    if isinstance(raw, dict):
        results: list[tuple[str, str]] = []
        for key, value in raw.items():
            if isinstance(value, str) and value.startswith("http"):
                results.append((str(key).lower(), value))
            elif isinstance(value, str):
                results.extend(iter_class_urls(value))
            elif isinstance(value, dict):
                results.extend(iter_class_urls(value))
        return results
    text = str(raw)
    matches = re.findall(r"['\"]?([A-Za-z]+)['\"]?\s*:\s*(https?://[^,\s}]+)", text)
    return [(cloth_class.lower(), url) for cloth_class, url in matches]


def download_image(url: str, requests_module: Any, retries: int = 8) -> Image.Image:
    # Aliyun's temporary OSS result URLs occasionally return a transient 502/503
    # right after the job finishes, so retry with a short backoff before failing.
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            response = requests_module.get(url, timeout=60)
            response.raise_for_status()
            with Image.open(io.BytesIO(response.content)) as image:
                return image.copy()
        except Exception as exc:  # network error or non-2xx OSS response
            last_exc = exc
            if attempt < retries - 1:
                import time
                time.sleep(min(12.0, 1.8 * (attempt + 1)))
    status = getattr(getattr(last_exc, "response", None), "status_code", None)
    reason = f"HTTP {status}" if status else "network error"
    raise RuntimeError(f"failed to download segmentation result after {retries} tries: {reason}")


def apply_mask(source: Image.Image, mask: Image.Image) -> Image.Image:
    if mask.mode == "RGBA":
        alpha = mask.getchannel("A")
    else:
        alpha = mask.convert("L")
    if alpha.size != source.size:
        alpha = alpha.resize(source.size, Image.Resampling.LANCZOS)
    cutout = source.copy()
    cutout.putalpha(alpha)
    return cutout


def pick_slot_cutout(
    results: list[tuple[str, Image.Image]],
    slot: str,
    allow_foreground_fallback: bool = True,
) -> Image.Image | None:
    """Pick the cutout for ``slot`` from a single-item upload.

    Strict by design: the user chose the category, so we only ever return
    something that actually belongs in that slot. A garment that maps to a
    different slot (e.g. a top detected in a photo uploaded to the bottom slot)
    is never used as a fallback — we return ``None`` instead so the caller can
    report "no <category> found" rather than silently pasting the wrong item.

    The only catch-all kept is Aliyun's whole-image foreground cutout
    (``__foreground__``): a clean single-garment photo often comes back as one
    foreground with no per-class mask, and that foreground *is* the item.
    """
    matched: list[Image.Image] = []
    foreground: list[Image.Image] = []
    for cloth_class, image in results:
        if cloth_class == GENERIC_CUTOUT_CLASS:
            foreground.append(image)
            continue
        if SLOT_FOR_CLOTH_CLASS.get(cloth_class) == slot:
            matched.append(image)
    candidates = matched or (foreground if allow_foreground_fallback else [])
    candidates = [image for image in candidates if _alpha_area(image) > 0]
    if not candidates:
        return None
    return max(candidates, key=_alpha_area)


def cutout_single_item(
    image_path: Path,
    out_path: Path,
    slot: str,
    segmenter: AliyunClothSegmenter,
    slot_label: str | None = None,
    allow_foreground_fallback: bool = True,
) -> Path:
    cutout = pick_slot_cutout(segmenter.segment(image_path), slot, allow_foreground_fallback)
    if cutout is None:
        # Strict slot matching found nothing for this category. Tell the caller
        # which slot came up empty instead of returning a wrong-category item.
        raise RuntimeError(f"未在这张图里识别到「{slot_label or slot}」品类，请确认上传到了正确的模块")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    trim_alpha(cutout).save(out_path)
    return out_path


def cutout_single_commodity(
    image_path: Path,
    out_path: Path,
    segmenter: AliyunCommoditySegmenter,
) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    segmenter.cutout(image_path).save(out_path)
    return out_path


def cutout_single_food(
    image_path: Path,
    out_path: Path,
    segmenter: AliyunFoodSegmenter,
) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    trim_alpha(segmenter.cutout(image_path)).save(out_path)
    return out_path


def segment_fullbody(image_path: Path, out_dir: Path, segmenter: ClothSegmenter) -> dict[str, Path]:
    """Run a full-body photo through ``segmenter`` and write per-slot cutouts.

    Returns a ``dict[str, Path]`` keyed by layout slot, ready for ``compose_result``.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    best: dict[str, tuple[int, Image.Image]] = {}
    for cloth_class, cutout in segmenter.segment(image_path):
        slot = SLOT_FOR_CLOTH_CLASS.get(cloth_class, cloth_class if cloth_class in {
            "top", "bottom", "shoe", "bag", "cap",
        } else None)
        if slot is None:
            continue
        trimmed = trim_alpha(cutout)
        area = _alpha_area(trimmed)
        if area <= 0:
            continue
        if slot not in best or area > best[slot][0]:
            best[slot] = (area, trimmed)

    cutouts: dict[str, Path] = {}
    for slot, (_area, image) in best.items():
        path = out_dir / f"{slot}.png"
        image.save(path)
        cutouts[slot] = path
    return cutouts


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Split a full-body photo into per-item cutouts.")
    parser.add_argument("image", type=Path, help="path to a full-body photo")
    parser.add_argument("--out", type=Path, default=Path("fullbody_cutouts"))
    args = parser.parse_args()

    segmenter, backend = build_segmenter()
    cutouts = segment_fullbody(args.image, args.out, segmenter)
    print(f"backend={backend}")
    for slot, path in cutouts.items():
        print(f"{slot}: {path}")
    if not cutouts:
        print("no items detected")
