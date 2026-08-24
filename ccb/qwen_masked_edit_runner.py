"""Qwen Image Edit runner with per-step latent mask preservation.

This script is intentionally executed by ``image_root/.venv/bin/python``.  It
reuses mflux's Qwen 2511 prompt, conditioning, LoRA and callback paths, and only
adds the pipeline-side latent blending used by Qwen inpainting pipelines:

* white mask cells keep the scheduler's generated proposal;
* black mask cells return to the source latent at the next scheduler sigma;
* the same initial noise is used for generation and source re-noising.

The caller still applies a final pixel-space composite because VAE receptive
fields can otherwise change pixels outside the mask.  This file is kept in the
repo rather than patching the user's mflux installation.
"""

from __future__ import annotations

import importlib.metadata
from pathlib import Path


SUPPORTED_MFLUX_MINOR = (0, 19)


def _require_supported_mflux() -> None:
    """Fail before private imports when the loop contract may have changed."""
    try:
        raw = importlib.metadata.version("mflux")
    except importlib.metadata.PackageNotFoundError as exc:
        raise RuntimeError(
            "Qwen 遮罩 runner 需要 image_root 內安裝 mflux 0.19.x"
        ) from exc
    try:
        parts = tuple(int(piece) for piece in raw.split(".")[:2])
    except ValueError as exc:
        raise RuntimeError(f"無法辨識 mflux 版本：{raw}") from exc
    if parts != SUPPORTED_MFLUX_MINOR:
        expected = ".".join(str(piece) for piece in SUPPORTED_MFLUX_MINOR)
        raise RuntimeError(
            f"Qwen 遮罩 runner 已驗證 mflux {expected}.x，目前是 {raw}；"
            "請先更新 bridge 相容性測試，不能靜默退回其他模型。"
        )


# This runner intentionally uses mflux's private Qwen loop.  Check its pinned
# minor before importing those symbols so API moves produce an actionable
# compatibility error instead of a misleading ModuleNotFoundError.
_require_supported_mflux()

import mlx.core as mx
import numpy as np
from PIL import Image
from tqdm import tqdm

from mflux.callbacks.callback_manager import CallbackManager
from mflux.cli.defaults import defaults as ui_defaults
from mflux.cli.parser.parsers import lora_init_kwargs_from_args
from mflux.models.common.latent_creator.latent_creator import LatentCreator
from mflux.models.common.vae.vae_util import VAEUtil
from mflux.models.qwen.cli.qwen_image_edit_generate import build_parser
from mflux.models.qwen.latent_creator.qwen_latent_creator import QwenLatentCreator
from mflux.models.qwen.variants.edit.qwen_edit_util import QwenEditUtil
from mflux.models.qwen.variants.edit.qwen_image_edit import QwenImageEdit
from mflux.models.qwen.variants.txt2img.qwen_image import QwenImage
from mflux.utils.dimension_resolver import DimensionResolver
from mflux.utils.exceptions import PromptFileReadError, StopImageGenerationException
from mflux.utils.image_util import ImageUtil
from mflux.utils.prompt_util import PromptUtil


def _packed_mask(mask_path: str | Path, *, width: int, height: int) -> mx.array:
    """Convert white model pixels to a packed ``[1, H/16*W/16, 64]`` mask.

    Max-pooling each 8x8 image block retains thin selections that nearest-point
    sampling could erase.  Qwen packing then preserves the four 8x8 quadrants
    within each 16x16 transformer token.
    """
    with Image.open(mask_path) as opened:
        mask = opened.convert("L")
        if mask.size != (width, height):
            raise ValueError(
                f"遮罩尺寸 {mask.width}x{mask.height} 與工作尺寸 "
                f"{width}x{height} 不一致"
            )
        pixels = np.asarray(mask, dtype=np.uint8) >= 128

    latent_height = height // 8
    latent_width = width // 8
    pooled = pixels.reshape(latent_height, 8, latent_width, 8).max(axis=(1, 3))
    latent_mask = mx.array(pooled.astype(np.float32))[None, None, :, :]
    latent_mask = mx.broadcast_to(
        latent_mask, (1, 16, latent_height, latent_width)
    )
    packed = QwenLatentCreator.pack_latents(
        latents=latent_mask,
        height=height,
        width=width,
        num_channels_latents=16,
    )
    return packed.astype(mx.bool_)


class QwenMaskedImageEdit(QwenImageEdit):
    """mflux Qwen edit with an official-style mask clamp inside denoising."""

    def generate_masked_image(
        self,
        *,
        seed: int,
        prompt: str,
        source_path: str,
        mask_path: str,
        num_inference_steps: int,
        height: int,
        width: int,
        guidance: float,
        image_path: Path | str | None = None,
        scheduler: str = "linear",
        negative_prompt: str | None = None,
    ):
        image_paths = [source_path]
        config, vl_width, vl_height, vae_width, vae_height = self._compute_dimensions(
            width=width,
            height=height,
            guidance=guidance,
            scheduler=scheduler,
            image_path=image_path,
            image_paths=image_paths,
            num_inference_steps=num_inference_steps,
        )
        timesteps = config.scheduler.timesteps
        time_steps = tqdm(range(len(timesteps)))

        # Keep this exact noise tensor for both the target and every source
        # re-noise operation.  A fresh random tensor per step breaks the flow path.
        pure_noise = QwenLatentCreator.create_noise(
            seed=seed,
            width=config.width,
            height=config.height,
        )
        latents = pure_noise

        prompt_embeds, prompt_mask, negative_prompt_embeds, negative_prompt_mask = (
            self._encode_prompts_with_images(
                prompt=prompt,
                config=config,
                vl_width=vl_width,
                vl_height=vl_height,
                image_paths=image_paths,
                negative_prompt=negative_prompt,
            )
        )

        static_image_latents, qwen_image_ids, cond_h_patches, cond_w_patches, num_images = (
            QwenEditUtil.create_image_conditioning_latents(
                vae=self.vae,
                width=vae_width,
                height=vae_height,
                image_paths=image_paths,
                tiling_config=self.tiling_config,
            )
        )
        if num_images != 1 or static_image_latents.shape != latents.shape:
            raise RuntimeError(
                "Qwen 遮罩 runner 第一版只支援一張與輸出同尺寸的來源圖"
            )
        clean_source = static_image_latents.astype(latents.dtype)
        model_mask = _packed_mask(
            mask_path, width=config.width, height=config.height
        )
        if model_mask.shape != latents.shape:
            raise RuntimeError(
                f"packed mask shape {model_mask.shape} 與 latent shape "
                f"{latents.shape} 不一致"
            )

        ctx = self.callbacks.start(seed=seed, prompt=prompt, config=config)
        ctx.before_loop(latents)

        for step in time_steps:
            try:
                hidden_states = mx.concatenate(
                    [latents, static_image_latents], axis=1
                )
                hidden_states_neg = mx.concatenate(
                    [latents, static_image_latents], axis=1
                )
                cond_image_grid = (1, cond_h_patches, cond_w_patches)
                noise = self.transformer(
                    t=step,
                    config=config,
                    hidden_states=hidden_states,
                    encoder_hidden_states=prompt_embeds,
                    encoder_hidden_states_mask=prompt_mask,
                    qwen_image_ids=qwen_image_ids,
                    cond_image_grid=cond_image_grid,
                )[:, : latents.shape[1]]
                noise_negative = self.transformer(
                    t=step,
                    config=config,
                    hidden_states=hidden_states_neg,
                    encoder_hidden_states=negative_prompt_embeds,
                    encoder_hidden_states_mask=negative_prompt_mask,
                    qwen_image_ids=qwen_image_ids,
                    cond_image_grid=cond_image_grid,
                )[:, : latents.shape[1]]
                guided_noise = QwenImage.compute_guided_noise(
                    noise, noise_negative, config.guidance
                )
                proposed = config.scheduler.step(
                    noise=guided_noise,
                    timestep=step,
                    latents=latents,
                )

                sigma_next = config.scheduler.sigmas[step + 1].astype(
                    proposed.dtype
                )
                source_next = LatentCreator.add_noise_by_interpolation(
                    clean=clean_source,
                    noise=pure_noise.astype(proposed.dtype),
                    sigma=sigma_next,
                )
                # White takes the generated proposal; black returns to the
                # source at the same noise level.  Callbacks observe clamped
                # latents, so stepwise previews reflect the masked operation.
                latents = mx.where(model_mask, proposed, source_next)
                ctx.in_loop(step, latents, time_steps=time_steps)
                mx.eval(latents)
            except KeyboardInterrupt:  # noqa: PERF203
                ctx.interruption(step, latents, time_steps=time_steps)
                raise StopImageGenerationException(
                    f"Stopping image generation at step "
                    f"{step + 1}/{len(timesteps)}"
                )

        ctx.after_loop(latents)
        unpacked = QwenLatentCreator.unpack_latents(
            latents=latents,
            height=config.height,
            width=config.width,
        )
        decoded = VAEUtil.decode(
            vae=self.vae,
            latent=unpacked,
            tiling_config=self.tiling_config,
        )
        return ImageUtil.to_image(
            decoded_latents=decoded,
            config=config,
            seed=seed,
            prompt=prompt,
            quantization=self.bits,
            lora_paths=self.lora_paths,
            lora_scales=self.lora_scales,
            image_path=config.image_path,
            image_paths=image_paths,
            masked_image_path=mask_path,
            generation_time=time_steps.format_dict["elapsed"],
            negative_prompt=negative_prompt,
        )


def main() -> int:
    parser = build_parser()
    parser.description = (
        "Edit one image with Qwen Image Edit and a per-step binary latent mask."
    )
    parser.add_argument(
        "--mask-path",
        type=Path,
        required=True,
        help="Binary mask: white regenerates, black preserves the source.",
    )
    args = parser.parse_args()
    if len(args.image_paths) != 1:
        parser.error("Qwen masked edit requires exactly one --image-paths source")
    if not args.image_paths[0].is_file():
        parser.error(f"Source image not found: {args.image_paths[0]}")
    if not args.mask_path.is_file():
        parser.error(f"Mask image not found: {args.mask_path}")
    if args.guidance is None:
        args.guidance = ui_defaults.GUIDANCE_SCALE_KONTEXT

    qwen = QwenMaskedImageEdit(
        quantize=args.quantize,
        model_path=args.model_path,
        **lora_init_kwargs_from_args(args),
    )
    memory_saver = CallbackManager.register_callbacks(
        args=args,
        model=qwen,
        latent_creator=QwenLatentCreator,
    )
    try:
        source_path = str(args.image_paths[0])
        width, height = DimensionResolver.resolve(
            width=args.width,
            height=args.height,
            reference_image_path=source_path,
        )
        for seed in args.seed:
            image = qwen.generate_masked_image(
                seed=seed,
                prompt=PromptUtil.read_prompt(args),
                negative_prompt=PromptUtil.read_negative_prompt(args),
                width=width,
                height=height,
                guidance=args.guidance,
                image_path=source_path,
                source_path=source_path,
                mask_path=str(args.mask_path),
                num_inference_steps=args.steps,
                scheduler=args.scheduler,
            )
            output_path = Path(args.output.format(seed=seed))
            image.save(path=output_path, export_json_metadata=args.metadata)
    except (StopImageGenerationException, PromptFileReadError) as exc:
        print(exc)
    finally:
        if memory_saver:
            print(memory_saver.memory_stats())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
