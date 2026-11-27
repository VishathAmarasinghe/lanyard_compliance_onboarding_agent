"""Image normalisation (SPEC-07 commit 5, R07-4, architecture section 11).

Every photo is decoded, turned upright from its EXIF orientation, and re-encoded from raw
pixels, so no metadata survives (EXIF with GPS, XMP, ICC, comments) and nothing hidden in the
original file's structure reaches the clean bucket. HEIC/HEIF becomes JPEG; JPEG stays JPEG and
PNG stays PNG. Quality hints for the confidence function (SPEC-11) ride on the verdict: pixel
size, blur (variance of the Laplacian) and mean brightness.
"""

from __future__ import annotations

import io
import warnings
from dataclasses import dataclass

import numpy as np
import pillow_heif
from lanyard_contracts.events import FailureReason, ImageQuality
from PIL import Image, ImageOps, UnidentifiedImageError

from lanyard_scan.errors import FileRejected
from lanyard_scan.filetypes import Kind

pillow_heif.register_heif_opener()

_QUALITY_SIDE = 1024


@dataclass(frozen=True)
class NormalisedImage:
    data: bytes
    mime: str
    extension: str
    quality: ImageQuality


def _flatten(image: Image.Image) -> Image.Image:
    """RGB for JPEG output; transparency is composited onto white."""
    if image.mode in {"RGBA", "LA"} or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    return image.convert("RGB")


def quality_of(image: Image.Image) -> ImageQuality:
    """Pixel size, blur score and brightness, measured on a grey copy at most 1024 px wide."""
    grey = image.convert("L")
    grey.thumbnail((_QUALITY_SIDE, _QUALITY_SIDE))
    pixels = np.asarray(grey, dtype=np.float64)
    if pixels.shape[0] >= 3 and pixels.shape[1] >= 3:
        laplacian = (
            pixels[:-2, 1:-1]
            + pixels[2:, 1:-1]
            + pixels[1:-1, :-2]
            + pixels[1:-1, 2:]
            - 4 * pixels[1:-1, 1:-1]
        )
        blur = float(laplacian.var())
    else:
        blur = 0.0
    return ImageQuality(
        width_px=image.width,
        height_px=image.height,
        blur_score=round(blur, 3),
        mean_brightness=round(float(pixels.mean()), 3),
    )


def normalise(data: bytes, kind: Kind, *, max_pixels: int, jpeg_quality: int) -> NormalisedImage:
    """Decode, orient upright, strip and re-encode; `FileRejected` when it cannot be read."""
    Image.MAX_IMAGE_PIXELS = max_pixels
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as probe:
                probe.verify()
            with Image.open(io.BytesIO(data)) as source:
                if source.width * source.height > max_pixels:
                    raise FileRejected(FailureReason.TOO_LARGE, "the image has too many pixels")
                upright = ImageOps.exif_transpose(source)
                upright.load()
    except FileRejected:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise FileRejected(FailureReason.TOO_LARGE, "the image has too many pixels") from None
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as error:
        raise FileRejected(
            FailureReason.CORRUPT, f"unreadable image: {type(error).__name__}"
        ) from None

    keep_png = kind is Kind.PNG
    pixels = upright if keep_png else _flatten(upright)
    if keep_png and pixels.mode not in {"1", "L", "LA", "P", "RGB", "RGBA", "I", "I;16"}:
        pixels = pixels.convert("RGBA")
    # A fresh image from raw pixels carries no metadata at all.
    fresh = Image.frombytes(pixels.mode, pixels.size, pixels.tobytes())
    if pixels.mode == "P" and (palette := pixels.getpalette()) is not None:
        fresh.putpalette(palette)
    out = io.BytesIO()
    if keep_png:
        fresh.save(out, format="PNG", optimize=True)
        mime, extension = "image/png", "png"
    else:
        fresh.save(out, format="JPEG", quality=jpeg_quality, optimize=True)
        mime, extension = "image/jpeg", "jpg"
    return NormalisedImage(out.getvalue(), mime, extension, quality_of(fresh))
