"""Pillow-backed helpers executed inside the configured mflux virtualenv.

The main ``ccb`` process deliberately has no third-party Python dependencies.
mflux necessarily ships Pillow, so masked image preparation/compositing runs as
a tiny subprocess using ``image_root/.venv/bin/python`` instead of importing PIL
from the controller process.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path


def _open_oriented(path: str):
    from PIL import Image, ImageOps

    image = Image.open(path)
    image.load()
    return ImageOps.exif_transpose(image)


def _atomic_save(image, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".tmp.png")
    image.save(temporary, format="PNG")
    os.replace(temporary, destination)


def _pad_source_edges(source, width: int, height: int):
    """Pad only the right/bottom edges without resizing any source pixel."""
    from PIL import Image

    if source.size == (width, height):
        return source
    original_width, original_height = source.size
    padded = Image.new("RGB", (width, height))
    padded.paste(source, (0, 0))
    if width > original_width:
        right_edge = source.crop(
            (original_width - 1, 0, original_width, original_height))
        padded.paste(
            right_edge.resize((width - original_width, original_height)),
            (original_width, 0))
    if height > original_height:
        bottom_edge = padded.crop(
            (0, original_height - 1, width, original_height))
        padded.paste(
            bottom_edge.resize((width, height - original_height)),
            (0, original_height))
    return padded


def prepare(source_path: str, mask_path: str,
            prepared_source: str, prepared_mask: str) -> dict:
    """Normalize EXIF orientation and turn any readable mask into black/white."""
    source = _open_oriented(source_path).convert("RGB")
    mask = _open_oriented(mask_path).convert("L")
    if source.size != mask.size:
        raise ValueError(
            f"source dimensions {source.size[0]}x{source.size[1]} do not match "
            f"mask dimensions {mask.size[0]}x{mask.size[1]}")
    # A deterministic binary contract avoids ambiguous feather/alpha semantics:
    # white is generated, black is copied exactly from the prepared source.
    mask = mask.point(lambda value: 255 if value >= 128 else 0, mode="1").convert("L")
    if mask.getbbox() is None:
        raise ValueError("mask has no white pixels to regenerate")
    original_width, original_height = source.size
    # mflux/FLUX rounds dimensions down to multiples of 16.  Pad instead, or a
    # normal phone photo such as 453x478 would produce a smaller model output
    # that cannot be composited back without resizing user pixels.
    width = ((original_width + 15) // 16) * 16
    height = ((original_height + 15) // 16) * 16
    source = _pad_source_edges(source, width, height)
    if mask.size != (width, height):
        from PIL import Image

        padded_mask = Image.new("L", (width, height), 0)
        padded_mask.paste(mask, (0, 0))
        mask = padded_mask
    source_out = Path(prepared_source)
    mask_out = Path(prepared_mask)
    _atomic_save(source, source_out)
    _atomic_save(mask, mask_out)
    return {"width": source.width, "height": source.height,
            "original_width": original_width,
            "original_height": original_height,
            "source": str(source_out), "mask": str(mask_out)}


def composite(source_path: str, mask_path: str,
              generated_path: str, output_path: str,
              crop_width: int | None = None,
              crop_height: int | None = None) -> dict:
    """Preserve every black-mask pixel after native mask-conditioned inference."""
    from PIL import Image

    source = _open_oriented(source_path).convert("RGB")
    mask = _open_oriented(mask_path).convert("L")
    generated = _open_oriented(generated_path).convert("RGB")
    if source.size != mask.size or source.size != generated.size:
        raise ValueError(
            "cannot composite images with different dimensions: "
            f"source={source.size[0]}x{source.size[1]}, "
            f"mask={mask.size[0]}x{mask.size[1]}, "
            f"generated={generated.size[0]}x{generated.size[1]}")
    result = Image.composite(generated, source, mask)
    if crop_width is not None or crop_height is not None:
        if crop_width is None or crop_height is None:
            raise ValueError("both crop dimensions are required")
        if (crop_width < 1 or crop_height < 1
                or crop_width > result.width or crop_height > result.height):
            raise ValueError(
                f"invalid crop dimensions {crop_width}x{crop_height} for "
                f"working image {result.width}x{result.height}")
        result = result.crop((0, 0, crop_width, crop_height))
    destination = Path(output_path)
    _atomic_save(result, destination)
    return {"width": result.width, "height": result.height,
            "output": str(destination)}


def main() -> int:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    prep = subparsers.add_parser("prepare")
    prep.add_argument("source")
    prep.add_argument("mask")
    prep.add_argument("prepared_source")
    prep.add_argument("prepared_mask")
    merge = subparsers.add_parser("composite")
    merge.add_argument("source")
    merge.add_argument("mask")
    merge.add_argument("generated")
    merge.add_argument("output")
    merge.add_argument("crop_width", nargs="?", type=int)
    merge.add_argument("crop_height", nargs="?", type=int)
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            result = prepare(args.source, args.mask,
                             args.prepared_source, args.prepared_mask)
        else:
            result = composite(args.source, args.mask,
                               args.generated, args.output,
                               args.crop_width, args.crop_height)
    except Exception as exc:  # noqa: BLE001 - CLI boundary returns one clean error
        parser.exit(2, f"{type(exc).__name__}: {exc}\n")
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
