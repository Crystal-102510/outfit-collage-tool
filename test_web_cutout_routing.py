#!/usr/bin/env python3
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

import segment_fullbody
import web_app


def opaque_cutout() -> Image.Image:
    image = Image.new("RGBA", (24, 24), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rectangle((4, 4, 19, 19), fill=(180, 90, 40, 255))
    return image


def cap_cutout_with_lower_brim() -> Image.Image:
    image = Image.new("RGBA", (84, 60), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rectangle((4, 4, 75, 39), fill=(180, 160, 120, 255))
    draw.rectangle((33, 40, 47, 49), fill=(180, 160, 120, 255))
    return image


class FakeCommoditySegmenter:
    api_name = "SegmentCommodity"

    def __init__(self) -> None:
        self.calls = 0

    def cutout(self, _image_path: Path) -> Image.Image:
        self.calls += 1
        return opaque_cutout()


class FakeFoodSegmenter:
    api_name = "SegmentFood"

    def __init__(self, image: Image.Image | None = None) -> None:
        self.calls = 0
        self.image = image

    def cutout(self, _image_path: Path) -> Image.Image:
        self.calls += 1
        return self.image.copy() if self.image is not None else opaque_cutout()


class FakeClothSegmenter:
    api_name = "SegmentCloth"

    def segment(self, _image_path: Path):
        raise AssertionError("SegmentCloth must not be used for manual item uploads")


class WebCutoutRoutingTest(unittest.TestCase):
    def make_source(self, directory: Path) -> Path:
        source = directory / "source.png"
        Image.new("RGB", (32, 32), "white").save(source)
        return source

    def test_cap_uses_food_not_commodity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = self.make_source(root)
            commodity = FakeCommoditySegmenter()
            food = FakeFoodSegmenter()

            backend = web_app.process_web_cutout(
                source,
                root / "cap.png",
                "cap",
                commodity,
                food,
                "帽子",
            )

            self.assertEqual(backend, "aliyun-food")
            self.assertEqual(food.calls, 1)
            self.assertEqual(commodity.calls, 0)
            self.assertTrue((root / "cap.png").exists())

    def test_cap_preserves_segment_food_lower_pixels(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = self.make_source(root)
            food = FakeFoodSegmenter(cap_cutout_with_lower_brim())

            web_app.process_web_cutout(
                source,
                root / "cap.png",
                "cap",
                FakeCommoditySegmenter(),
                food,
                "帽子",
            )

            saved = Image.open(root / "cap.png").convert("RGBA")
            alpha_bbox = saved.getchannel("A").getbbox()
            self.assertIsNotNone(alpha_bbox)
            self.assertGreaterEqual(alpha_bbox[3], 50)

    def test_cap_refuses_aliyun_without_food_segmenter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = self.make_source(root)
            commodity = FakeCommoditySegmenter()

            with self.assertRaisesRegex(RuntimeError, "SegmentFood"):
                web_app.process_web_cutout(
                    source,
                    root / "cap.png",
                    "cap",
                    commodity,
                    None,
                    "帽子",
                )

            self.assertEqual(commodity.calls, 0)
            self.assertFalse((root / "cap.png").exists())

    def test_manual_uploads_reject_segment_cloth(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = self.make_source(root)

            with self.assertRaisesRegex(RuntimeError, "SegmentCloth"):
                web_app.process_web_cutout(
                    source,
                    root / "top.png",
                    "top",
                    FakeClothSegmenter(),
                    None,
                    "上衣",
                )

    def test_non_cap_uses_commodity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = self.make_source(root)
            commodity = FakeCommoditySegmenter()

            backend = web_app.process_web_cutout(
                source,
                root / "shoe.png",
                "shoe",
                commodity,
                None,
                "鞋子",
            )

            self.assertEqual(backend, "aliyun-commodity")
            self.assertEqual(commodity.calls, 1)
            self.assertTrue((root / "shoe.png").exists())

    def test_status_reports_cap_food_route_in_aliyun_mode(self) -> None:
        original_backend_name = web_app.web_backend_name
        web_app.web_backend_name = lambda: "aliyun"
        try:
            with web_app.app.test_client() as client:
                response = client.get("/api/status")
            self.assertEqual(response.status_code, 200)
            payload = response.get_json()
            self.assertEqual(payload["item_backends"]["cap"], "aliyun-food")
            self.assertEqual(payload["item_backends"]["top"], "aliyun-commodity")
        finally:
            web_app.web_backend_name = original_backend_name


class AliyunRetryConfigTest(unittest.TestCase):
    def test_retry_count_reads_env_with_bounds(self) -> None:
        original_value = os.environ.get("ALIYUN_SEGMENT_RETRIES")
        try:
            os.environ.pop("ALIYUN_SEGMENT_RETRIES", None)
            self.assertEqual(segment_fullbody.aliyun_segment_retries(), 5)

            os.environ["ALIYUN_SEGMENT_RETRIES"] = "8"
            self.assertEqual(segment_fullbody.aliyun_segment_retries(), 8)

            os.environ["ALIYUN_SEGMENT_RETRIES"] = "0"
            self.assertEqual(segment_fullbody.aliyun_segment_retries(), 1)

            os.environ["ALIYUN_SEGMENT_RETRIES"] = "99"
            self.assertEqual(segment_fullbody.aliyun_segment_retries(), 12)

            os.environ["ALIYUN_SEGMENT_RETRIES"] = "bad"
            self.assertEqual(segment_fullbody.aliyun_segment_retries(), 5)
        finally:
            if original_value is None:
                os.environ.pop("ALIYUN_SEGMENT_RETRIES", None)
            else:
                os.environ["ALIYUN_SEGMENT_RETRIES"] = original_value


class AliyunCredentialConfigTest(unittest.TestCase):
    ENV_NAMES = (
        "ALIBABA_CLOUD_ACCESS_KEY_ID",
        "ALIBABA_CLOUD_ACCESS_KEY_SECRET",
        "ALIYUN_ACCESS_KEY_ID",
        "ALIYUN_ACCESS_KEY_SECRET",
    )

    def setUp(self) -> None:
        self.original_values = {name: os.environ.get(name) for name in self.ENV_NAMES}
        for name in self.ENV_NAMES:
            os.environ.pop(name, None)

    def tearDown(self) -> None:
        for name, value in self.original_values.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def test_placeholder_access_keys_do_not_enable_aliyun(self) -> None:
        os.environ["ALIBABA_CLOUD_ACCESS_KEY_ID"] = "your_access_key_id"
        os.environ["ALIBABA_CLOUD_ACCESS_KEY_SECRET"] = "your_access_key_secret"

        self.assertFalse(segment_fullbody.has_aliyun_credentials())
        self.assertEqual(segment_fullbody.web_backend_name(), "local")

    def test_legacy_alias_can_override_official_placeholders(self) -> None:
        os.environ["ALIBABA_CLOUD_ACCESS_KEY_ID"] = "your_access_key_id"
        os.environ["ALIBABA_CLOUD_ACCESS_KEY_SECRET"] = "your_access_key_secret"
        os.environ["ALIYUN_ACCESS_KEY_ID"] = "not_a_real_key_id_for_tests"
        os.environ["ALIYUN_ACCESS_KEY_SECRET"] = "not_a_real_key_secret_for_tests"

        self.assertTrue(segment_fullbody.has_aliyun_credentials())
        self.assertEqual(segment_fullbody.aliyun_env("ACCESS_KEY_ID"), "not_a_real_key_id_for_tests")


if __name__ == "__main__":
    unittest.main()
