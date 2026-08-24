"""Pillow-level mask algorithm tests; skipped in the stdlib-only ccb runtime.

Run this module with ``image_root/.venv/bin/python`` to exercise the exact
dependency environment used by :mod:`ccb.imagegen`.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    from PIL import Image, ImageDraw
except ImportError:  # ccb itself deliberately has no third-party dependencies
    Image = ImageDraw = None

from ccb import image_mask

try:
    if Image is None:
        raise ImportError
    from ccb.qwen_masked_edit_runner import _packed_mask
except (ImportError, RuntimeError):
    # The ordinary ccb runtime deliberately has neither MLX nor mflux.  This
    # contract is exercised by image_root/.venv in the dedicated command below.
    _packed_mask = None


@unittest.skipUnless(Image is not None, "image_root Pillow environment required")
class ImageMaskTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ccb-image-mask-")
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def save_source(self, size=(453, 478)) -> Path:
        path = self.root / "source.png"
        Image.new("RGB", size, (10, 20, 30)).save(path)
        return path

    def save_mask(self, size=(453, 478), *, background=0, selected=True) -> Path:
        path = self.root / "mask.png"
        mask = Image.new("L", size, background)
        if selected:
            ImageDraw.Draw(mask).rectangle((100, 120, 300, 360), fill=255)
        mask.save(path)
        return path

    def test_rejects_dimension_mismatch_and_all_black_mask(self):
        source = self.save_source()
        mismatch = self.save_mask((452, 478))
        with self.assertRaisesRegex(ValueError, "453x478.*452x478"):
            image_mask.prepare(source, mismatch,
                               self.root / "source-out.png",
                               self.root / "mask-out.png")

        black = self.save_mask(selected=False)
        with self.assertRaisesRegex(ValueError, "no white pixels"):
            image_mask.prepare(source, black,
                               self.root / "source-out.png",
                               self.root / "mask-out.png")

    def test_thresholds_mask_without_modifying_user_files(self):
        source = self.save_source((16, 16))
        mask = Image.new("L", (16, 16), 127)
        mask.putpixel((8, 8), 128)
        mask_path = self.root / "threshold-mask.png"
        mask.save(mask_path)
        before = mask_path.read_bytes()
        prepared_mask = self.root / "prepared-mask.png"

        image_mask.prepare(source, mask_path,
                           self.root / "prepared-source.png", prepared_mask)
        normalized = Image.open(prepared_mask)
        self.assertEqual(normalized.getpixel((0, 0)), 0)
        self.assertEqual(normalized.getpixel((8, 8)), 255)
        self.assertEqual(mask_path.read_bytes(), before)

    def test_non_multiple_dimensions_pad_composite_and_crop_exactly(self):
        source = self.save_source()
        mask = self.save_mask()
        prepared_source = self.root / "prepared-source.png"
        prepared_mask = self.root / "prepared-mask.png"
        meta = image_mask.prepare(
            source, mask, prepared_source, prepared_mask)
        self.assertEqual(
            (meta["width"], meta["height"],
             meta["original_width"], meta["original_height"]),
            (464, 480, 453, 478))

        generated = self.root / "generated.png"
        Image.new("RGB", (464, 480), (200, 1, 2)).save(generated)
        output = self.root / "output.png"
        result = image_mask.composite(
            prepared_source, prepared_mask, generated, output, 453, 478)
        final = Image.open(output)
        self.assertEqual((result["width"], result["height"]), (453, 478))
        self.assertEqual(final.size, (453, 478))
        self.assertEqual(final.getpixel((0, 0)), (10, 20, 30))
        self.assertEqual(final.getpixel((200, 200)), (200, 1, 2))


@unittest.skipUnless(_packed_mask is not None,
                     "image_root Qwen/mflux environment required")
class QwenPackedMaskTest(unittest.TestCase):
    def test_eight_pixel_cell_survives_pooling_and_qwen_packing(self):
        with tempfile.TemporaryDirectory(prefix="ccb-packed-mask-") as tmp:
            mask_path = Path(tmp) / "mask.png"
            mask = Image.new("L", (48, 32), 0)
            ImageDraw.Draw(mask).rectangle((0, 0, 7, 7), fill=255)
            mask.save(mask_path)

            try:
                packed = _packed_mask(mask_path, width=48, height=32)
            except RuntimeError as exc:
                if "No Metal device available" in str(exc):
                    self.skipTest("MLX is installed but Metal is unavailable")
                raise
            values = packed.tolist()[0]

        self.assertEqual(tuple(packed.shape), (1, 6, 64))
        self.assertEqual(sum(bool(value) for row in values for value in row), 16)
        self.assertEqual(sum(bool(value) for value in values[0]), 16)
        self.assertFalse(any(value for row in values[1:] for value in row))


if __name__ == "__main__":
    unittest.main()
