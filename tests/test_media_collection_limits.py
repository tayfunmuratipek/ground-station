import base64
import hashlib
import io
import random
import tempfile
import unittest
import wave

from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app.live_media import collect, LIMIT, product_type
from app.meteor_media import (
    APPROVED_PRODUCTS,
    METEOR_IMAGE_LIMIT,
    collect_meteor,
    verified_composite,
)


START = "2026-12-21T16:00:00Z"


def png(mode, width, height, seed):
    channels = 3 if mode == "RGB" else 1
    data = random.Random(seed).randbytes(
        width * height * channels
    )
    image = Image.frombytes(mode, (width, height), data)
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def payload(item):
    return base64.b64decode(
        item["metadata"]["satellite_media"],
        validate=True,
    )


class MediaCollectionLimitsTests(unittest.TestCase):

    def test_multiple_non_meteor_images_no_total_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            originals = []

            for index in range(3):
                data = png("RGB", 1024, 1024, index)
                self.assertLessEqual(len(data), LIMIT)
                originals.append(data)
                (root / f"image-{index}.png").write_bytes(data)

            self.assertGreater(
                sum(map(len, originals)), LIMIT
            )

            products = collect(root, START)

            self.assertEqual(len(products), 3)
            self.assertCountEqual(
                [payload(item) for item in products],
                originals,
            )

    def test_oversized_non_meteor_image_not_discarded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            original = png("RGB", 2400, 1600, 42)

            self.assertGreater(len(original), LIMIT)

            path = root / "large.png"
            path.write_bytes(original)

            products = collect(root, START)
            self.assertEqual(len(products), 1)

            data = payload(products[0])

            self.assertLessEqual(len(data), LIMIT)
            self.assertEqual(product_type(data), "png")
            self.assertEqual(path.read_bytes(), original)

            with Image.open(io.BytesIO(data)) as image:
                w, h = image.size
                self.assertLessEqual(
                    abs(w * 1600 - h * 2400), 2400
                )

            print(
                f"Non-METEOR: {len(original)/1024**2:.2f}"
                f" -> {len(data)/1024**2:.2f} MiB"
            )

    def test_multiple_meteor_composites_no_total_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            originals = {}

            for index, (name, spec) in enumerate(
                APPROVED_PRODUCTS.items()
            ):
                height = 2048 if spec["mode"] == "L" else 800

                data = png(
                    spec["mode"],
                    spec["width"],
                    height,
                    index,
                )

                self.assertLessEqual(
                    len(data), METEOR_IMAGE_LIMIT
                )

                originals[name] = data

            self.assertGreater(
                sum(map(len, originals.values())),
                METEOR_IMAGE_LIMIT,
            )

            def generate(source, output):
                for name, data in originals.items():
                    (output / name).write_bytes(data)

                return list(originals), {}

            with patch(
                "app.meteor_products.generate",
                side_effect=generate,
            ):
                products = collect_meteor(
                    root, START, vcid5_blocks=1294
                )

            self.assertEqual(len(products), len(APPROVED_PRODUCTS))

            self.assertCountEqual(
                [payload(item) for item in products],
                list(originals.values()),
            )

            for item in products:
                data = payload(item)
                self.assertTrue(
                    verified_composite(data, item["metadata"])
                )

            print(
                "METEOR total:",
                round(
                    sum(len(payload(p)) for p in products)
                    / 1024**2, 2
                ),
                f"MiB, {len(products)} images",
            )

    def test_native_meteor_multiple_images_no_total_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            originals = []

            for channel in (1, 2, 3):
                data = png("L", 1568, 3072, channel)

                self.assertLessEqual(
                    len(data), METEOR_IMAGE_LIMIT
                )

                originals.append(data)
                (root / f"MSU-MR-{channel}.png").write_bytes(
                    data
                )

            self.assertGreater(
                sum(map(len, originals)),
                METEOR_IMAGE_LIMIT,
            )

            products = collect(root, START, weather=True)

            self.assertEqual(len(products), 3)
            self.assertCountEqual(
                [payload(item) for item in products],
                originals,
            )

    def test_small_jpeg_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = Image.new("RGB", (640, 480), "orange")
            path = root / "image.jpg"
            image.save(path, quality=90)

            original = path.read_bytes()
            products = collect(root, START)

            self.assertEqual(len(products), 1)
            self.assertEqual(payload(products[0]), original)

            self.assertEqual(
                products[0]["message_content"],
                "Image " + hashlib.sha256(original).hexdigest(),
            )

    def test_black_meteor_image_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            for channel, mode in ((1, "L"), (2, "I;16")):
                Image.new(mode, (1568, 128), 0).save(
                    root / f"MSU-MR-{channel}.png"
                )

            self.assertEqual(
                collect(root, START, weather=True), []
            )

    def test_audio_total_budget_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            for index in range(3):
                path = root / f"audio-{index}.wav"

                with wave.open(str(path), "wb") as audio:
                    audio.setnchannels(1)
                    audio.setsampwidth(2)
                    audio.setframerate(48000)
                    audio.writeframes(bytes(1536 * 1024))

            products = collect(root, START)

            self.assertEqual(len(products), 2)
            self.assertLessEqual(
                sum(len(payload(p)) for p in products),
                LIMIT,
            )

            for item in products:
                self.assertEqual(
                    product_type(payload(item)), "wav"
                )

    def test_audio_budget_does_not_consume_image_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            with wave.open(str(root / "audio.wav"), "wb") as audio:
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(48000)
                audio.writeframes(bytes(3 * 1024**2))

            original = png("RGB", 1024, 1024, 45)
            (root / "image.png").write_bytes(original)

            products = collect(root, START)

            self.assertEqual(len(products), 2)
            self.assertIn(
                original, [payload(p) for p in products]
            )

            self.assertGreater(
                sum(len(payload(p)) for p in products),
                LIMIT,
            )


if __name__ == "__main__":
    unittest.main()
