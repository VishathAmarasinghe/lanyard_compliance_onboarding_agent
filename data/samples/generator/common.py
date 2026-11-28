"""Shared building blocks: watermark, deterministic PDFs, card rendering and phone-photo effects.

Everything is deterministic: PDFs are written with fixed metadata and no random file ID, pages
are laid out by MuPDF's HTML engine (which embeds its own fonts, including Sinhala and Tamil),
and photo effects draw from a `random.Random` seeded per sample. The same code and library
versions give the same bytes (R11-8).
"""

from __future__ import annotations

import io
import math
import random

import pymupdf
from PIL import Image, ImageDraw, ImageFilter

WATERMARK = "SPECIMEN \u2013 SYNTHETIC"  # en dash, as rule 13 writes it
SEED = 20261127
_FIXED_DATE = "D:20261127000000Z"

A4 = (595.0, 842.0)
BASE_CSS = """
* { font-family: serif; }
body { font-size: 10.5pt; color: #111111; }
h1 { font-size: 15pt; margin: 0 0 4pt 0; }
h2 { font-size: 12pt; margin: 6pt 0 4pt 0; }
p { margin: 0 0 5pt 0; }
.small { font-size: 8.5pt; color: #333333; }
.mono { font-family: monospace; font-size: 10.5pt; letter-spacing: 0; }
.right { text-align: right; }
.center { text-align: center; }
.sig { font-family: sans-serif; font-style: italic; font-size: 13pt; color: #1a2a6c; }
"""
BANNER_CSS = "* { font-family: sans-serif; font-weight: bold; color: #c62828; }"


def banner(page: pymupdf.Page, *, size: float = 9.0) -> None:
    """The visible watermark at the top and bottom of a page, in red."""
    width, height = page.rect.width, page.rect.height
    html = f'<p style="font-size:{size}pt; text-align:center">{WATERMARK}</p>'
    page.insert_htmlbox(pymupdf.Rect(20, 6, width - 20, 6 + size * 2.4), html, css=BANNER_CSS)
    page.insert_htmlbox(
        pymupdf.Rect(20, height - 6 - size * 2.4, width - 20, height - 6), html, css=BANNER_CSS
    )


def html_page(
    document: pymupdf.Document,
    html: str,
    *,
    size: tuple[float, float] = A4,
    margin: float = 48.0,
    css: str = BASE_CSS,
    watermark: bool = True,
) -> pymupdf.Page:
    """A page laid out from HTML, with the watermark banners."""
    page = document.new_page(width=size[0], height=size[1])
    if watermark:
        banner(page)
    page.insert_htmlbox(
        pymupdf.Rect(margin, margin, size[0] - margin, size[1] - margin), html, css=css
    )
    return page


def pdf_bytes(document: pymupdf.Document, *, title: str, subset: bool = False) -> bytes:
    """The PDF with fixed metadata and no new file ID, so it is the same on every run.

    `subset` keeps only the glyphs used (the evaluation set: about a third of the size); the
    act samples keep full fonts so their committed bytes do not change."""
    if subset:
        document.subset_fonts()
    document.set_metadata(
        {
            "title": f"{title} ({WATERMARK})",
            "author": "Lanyard sample generator",
            "subject": WATERMARK,
            "creator": "data.samples.generator",
            "producer": "data.samples.generator",
            "creationDate": _FIXED_DATE,
            "modDate": _FIXED_DATE,
            "keywords": "synthetic, specimen, lanyard",
        }
    )
    data: bytes = document.tobytes(garbage=4, deflate=True, no_new_id=True)
    return data


def single_page_pdf(
    html: str, *, title: str, size: tuple[float, float] = A4, subset: bool = False
) -> bytes:
    with pymupdf.open() as document:
        html_page(document, html, size=size)
        return pdf_bytes(document, title=title, subset=subset)


def render_card(html: str, *, size: tuple[float, float], dpi: int = 200) -> Image.Image:
    """A document card (passport page, permit) rendered to an image, watermark across it."""
    with pymupdf.open() as document:
        page = document.new_page(width=size[0], height=size[1])
        page.draw_rect(page.rect, color=(0.55, 0.55, 0.6), fill=(0.97, 0.96, 0.93), width=2)
        page.insert_htmlbox(pymupdf.Rect(14, 12, size[0] - 14, size[1] - 10), html, css=BASE_CSS)
        stamp = f'<p style="font-size:26pt; text-align:center; color:#d9534f">{WATERMARK}</p>'
        page.insert_htmlbox(
            pymupdf.Rect(0, size[1] * 0.38, size[0], size[1] * 0.62),
            stamp,
            css=BANNER_CSS,
            opacity=0.55,
        )
        pixmap = page.get_pixmap(dpi=dpi)
        image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
    return image


def _table(width: int, height: int, rng: random.Random) -> Image.Image:
    """A wooden-table background: banded colour with grain."""
    image = Image.new("RGB", (width, height), (120, 86, 58))
    draw = ImageDraw.Draw(image)
    for y in range(0, height, 3):
        shade = rng.randint(-14, 14)
        draw.line([(0, y), (width, y)], fill=(120 + shade, 86 + shade, 58 + shade), width=3)
    return image.filter(ImageFilter.GaussianBlur(1.5))


def _glare(image: Image.Image, centre: tuple[float, float], radius: float, strength: float) -> None:
    """A soft white highlight, as from a ceiling light on a laminated card."""
    overlay = Image.new("L", image.size, 0)
    draw = ImageDraw.Draw(overlay)
    cx, cy = centre[0] * image.width, centre[1] * image.height
    steps = 24
    for i in range(steps, 0, -1):
        r = radius * image.width * i / steps
        value = int(255 * strength * (1 - i / steps) ** 0.8)
        draw.ellipse([cx - r, cy - r * 0.7, cx + r, cy + r * 0.7], fill=value)
    white = Image.new("RGB", image.size, (255, 255, 255))
    image.paste(white, (0, 0), overlay)


def phone_photo(
    card: Image.Image,
    *,
    seed: int,
    angle: float,
    quarter_turns: int = 0,
    glare: tuple[float, float, float, float] | None = None,
    blur: float = 0.0,
    darken: float = 1.0,
    canvas: tuple[int, int] = (2000, 1500),
    quality: int = 86,
) -> bytes:
    """The card photographed on a table: skewed, optionally sideways, with glare and blur."""
    rng = random.Random(seed)  # noqa: S311 - reproducible sample data, not security
    width, height = canvas
    photo = _table(width, height, rng)
    scale = min(width * 0.82 / card.width, height * 0.82 / card.height)
    shown = card.resize(
        (int(card.width * scale), int(card.height * scale)), Image.Resampling.LANCZOS
    )
    rotated = shown.convert("RGBA").rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
    x = (width - rotated.width) // 2 + rng.randint(-20, 20)
    y = (height - rotated.height) // 2 + rng.randint(-20, 20)
    photo.paste(rotated, (x, y), rotated)
    if glare is not None:
        gx, gy, radius, strength = glare
        _glare(photo, (gx, gy), radius, strength)
    if blur > 0:
        photo = photo.filter(ImageFilter.GaussianBlur(blur))
    if darken != 1.0:
        photo = photo.point(lambda v: max(0, min(255, math.floor(v * darken))))
    if quarter_turns:
        photo = photo.rotate(90 * quarter_turns, expand=True)
    out = io.BytesIO()
    photo.save(out, format="JPEG", quality=quality, optimize=False, progressive=False)
    return out.getvalue()


def lines(*pairs: tuple[str, str]) -> str:
    """Label and value paragraphs: "<b>Name:</b> KASUN ..."."""
    return "".join(f"<p><b>{label}:</b> {value}</p>" for label, value in pairs)
