"""Messy variants of a clean page (SPEC-23 commit 1): scans, phone photos, HEIC, merged PDFs.

Every variant starts from a watermarked page, so the watermark survives into the pixels. The
effects draw from `random.Random` seeded per sample and the output is written without
timestamps, so the files are the same on every run (R11-8).
"""

from __future__ import annotations

import io
import random

import pymupdf
from PIL import Image, ImageFilter

from data.samples.generator.common import (
    A4,
    html_page,
    pdf_bytes,
    phone_photo,
    render_card,
)


def pdf_from_pages(pages_html: list[str], *, title: str) -> bytes:
    """One digital PDF holding every page (several documents in one file)."""
    with pymupdf.open() as document:
        for html in pages_html:
            html_page(document, html)
        return pdf_bytes(document, title=title, subset=True)


def _page_image(html: str, *, dpi: int) -> Image.Image:
    with pymupdf.open() as document:
        page = html_page(document, html)
        pixmap = page.get_pixmap(dpi=dpi)
        return Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)


def _scan_effect(
    image: Image.Image, rng: random.Random, *, angle: float, noise: int
) -> Image.Image:
    grey = image.convert("L").rotate(
        angle, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=245
    )
    if noise:
        pixels = grey.load()
        if pixels is None:
            return grey.convert("RGB")
        width, height = grey.size
        for _ in range(width * height // 60):
            x, y = rng.randrange(width), rng.randrange(height)
            value = pixels[x, y]
            if isinstance(value, int):
                pixels[x, y] = max(0, min(255, value + rng.randint(-noise, noise)))
    return grey.filter(ImageFilter.GaussianBlur(0.6)).convert("RGB")


def scanned_pdf(
    pages_html: list[str],
    *,
    title: str,
    seed: int,
    angle: float = 1.2,
    noise: int = 40,
    dpi: int = 110,
) -> bytes:
    """An image-only PDF, as from an office scanner: slightly skewed, grey, speckled, no text
    layer, so the reader must take the vision path."""
    rng = random.Random(seed)  # noqa: S311 - reproducible sample data, not security
    with pymupdf.open() as document:
        for index, html in enumerate(pages_html):
            image = _scan_effect(
                _page_image(html, dpi=dpi),
                rng,
                angle=angle * (1 if index % 2 == 0 else -1),
                noise=noise,
            )
            out = io.BytesIO()
            image.save(out, format="JPEG", quality=72, optimize=False, progressive=False)
            page = document.new_page(width=A4[0], height=A4[1])
            page.insert_image(page.rect, stream=out.getvalue())
        return pdf_bytes(document, title=title, subset=True)


def card_photo(
    html: str,
    *,
    size: tuple[float, float],
    seed: int,
    angle: float = 3.0,
    quarter_turns: int = 0,
    glare: tuple[float, float, float, float] | None = (0.6, 0.35, 0.2, 0.6),
    blur: float = 0.8,
    darken: float = 1.0,
) -> bytes:
    """A card (NIC, passport page) photographed on a table, as a JPEG."""
    card = render_card(html, size=size, dpi=160)
    return phone_photo(
        card,
        seed=seed,
        angle=angle,
        quarter_turns=quarter_turns,
        glare=glare,
        blur=blur,
        darken=darken,
        canvas=(1600, 1200),
        quality=82,
    )


def page_photo(
    html: str,
    *,
    seed: int,
    angle: float = -4.0,
    glare: tuple[float, float, float, float] | None = (0.4, 0.3, 0.25, 0.5),
    blur: float = 1.0,
    darken: float = 0.92,
) -> bytes:
    """A full A4 page photographed with a phone: skewed, uneven light, as a JPEG."""
    page = _page_image(html, dpi=90)
    return phone_photo(
        page,
        seed=seed,
        angle=angle,
        glare=glare,
        blur=blur,
        darken=darken,
        canvas=(1200, 1600),
        quality=80,
    )


def png_scan(html: str, *, seed: int) -> bytes:
    """A clean flatbed scan of one page, as PNG (a clean image file, no phone effects)."""
    rng = random.Random(seed)  # noqa: S311 - reproducible sample data, not security
    image = _scan_effect(_page_image(html, dpi=100), rng, angle=0.3, noise=0)
    out = io.BytesIO()
    image.save(out, format="PNG", optimize=False)
    return out.getvalue()


def heic_from_jpeg(jpeg: bytes) -> bytes:
    """The same photo as HEIC, as an iPhone sends it. Built at run time by the evaluation
    runner: HEIC encoders are not guaranteed to be byte-for-byte reproducible."""
    import pillow_heif

    pillow_heif.register_heif_opener()
    image = Image.open(io.BytesIO(jpeg)).convert("RGB")
    out = io.BytesIO()
    image.save(out, format="HEIF", quality=80)
    return out.getvalue()
