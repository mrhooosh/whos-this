"""Watermarked contact sheets for client selection.

Lays a folder of photos out in a grid, captions each with its filename and
tiles a watermark over it, then writes a multi-page PDF (or JPEG/PNG pages).

The point is that a client can zoom in far enough to judge a frame and quote
its filename back to you, while the watermark keeps the sheet unusable as a
deliverable. So pages are rendered at print resolution rather than at screen
size: at the default 300 DPI on A4, each of 20 photos still carries ~570 px
across, and 400 DPI is there when a job needs more.
"""
from __future__ import annotations

import logging
import math
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from . import config
from .engine import load_image_ex

log = logging.getLogger("facefinder.contact")

# Page sizes in inches (w, h).
PAGES = {
    "a4": (8.27, 11.69),
    "a3": (11.69, 16.54),
    "letter": (8.5, 11.0),
    "tabloid": (11.0, 17.0),
}

# Where a usable sans-serif lives on each platform. PIL also resolves bare
# family names through the system font config, so those are tried as a last
# resort before giving up on a scalable font entirely.
_FONTS_BOLD = [
    # macOS
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
    # Windows
    r"C:\Windows\Fonts\arialbd.ttf",
    r"C:\Windows\Fonts\segoeuib.ttf",
    r"C:\Windows\Fonts\calibrib.ttf",
    # Linux
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    # by family name, resolved by the platform's font config
    "arialbd.ttf", "Arial Bold.ttf", "DejaVuSans-Bold.ttf",
]
_FONTS_PLAIN = [
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
    r"C:\Windows\Fonts\arial.ttf",
    r"C:\Windows\Fonts\segoeui.ttf",
    r"C:\Windows\Fonts\calibri.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "arial.ttf", "Arial.ttf", "DejaVuSans.ttf",
]

_font_cache: dict[tuple[int, bool], ImageFont.FreeTypeFont] = {}


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    key = (size, bold)
    hit = _font_cache.get(key)
    if hit is not None:
        return hit
    for p in (_FONTS_BOLD if bold else _FONTS_PLAIN):
        try:
            f = ImageFont.truetype(p, size)
            _font_cache[key] = f
            return f
        except Exception:
            continue
    # Bitmap fallback: never pretty, but a sheet still renders.
    log.warning("no scalable font found; captions will use the bitmap default")
    f = ImageFont.load_default()
    _font_cache[key] = f
    return f


@dataclass
class SheetOptions:
    cols: int = 4
    rows: int = 5
    # 400 dpi so a client can zoom right into a frame and judge it: on A4 that
    # leaves each of 20 photos ~715 px across. 300 makes noticeably smaller
    # files if the sheet has to travel by email.
    dpi: int = 400
    page: str = "a4"
    watermark: str = "TEST"
    wm_opacity: int = 70          # 0-255
    wm_scale: float = 0.40        # rendered text width as a fraction of the cell
    captions: bool = True
    quality: int = 92
    margin_in: float = 0.35
    gutter_in: float = 0.14
    title: str | None = None
    # Pages per PDF. A 10,000-photo event is 500 pages and hundreds of MB in
    # one file, which is awkward to send; 0 keeps it as a single document.
    split: int = 0


def list_photos(folder: str | Path, recursive: bool = True) -> list[Path]:
    """Every image under ``folder``, in natural filename order."""
    folder = Path(folder).expanduser().resolve()
    out: list[Path] = []
    if recursive:
        walker = os.walk(folder)
    else:
        walker = [(str(folder), [], [f.name for f in folder.iterdir() if f.is_file()])]
    for dirpath, dirnames, filenames in walker:
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for fn in filenames:
            if fn.startswith("."):
                continue
            if Path(fn).suffix.lower() in config.IMAGE_EXTS:
                out.append(Path(dirpath) / fn)
    out.sort(key=lambda p: (str(p.parent).lower(), p.name.lower()))
    return out


def _fit_font(text: str, target_w: int, bold: bool = True) -> ImageFont.FreeTypeFont:
    """Font sized so ``text`` renders about ``target_w`` wide.

    Picking a font size as a fraction of the cell overflows on long watermarks
    and looks tiny on short ones, so measure and solve for the size instead.
    """
    probe = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    lo, hi, best = 6, 400, 6
    while lo <= hi:
        mid = (lo + hi) // 2
        f = _font(mid, bold=bold)
        box = probe.textbbox((0, 0), text, font=f)
        if (box[2] - box[0]) <= target_w:
            best, lo = mid, mid + 1
        else:
            hi = mid - 1
    return _font(best, bold=bold)


def _watermark_tile(size: tuple[int, int], text: str, opacity: int,
                    font: ImageFont.FreeTypeFont) -> Image.Image:
    """A transparent layer with the text tiled across it."""
    w, h = size
    layer = Image.new("RGBA", size, (255, 255, 255, 0))
    d = ImageDraw.Draw(layer)
    box = d.textbbox((0, 0), text, font=font)
    tw, th = max(1, box[2] - box[0]), max(1, box[3] - box[1])
    # Tight enough that every photo carries several marks: a single word can be
    # cropped out of a screenshot, a dense tiling cannot.
    step_x = max(1, int(tw * 1.45))
    step_y = max(1, int(th * 2.6))
    fill = (255, 255, 255, opacity)
    row = 0
    y = -th
    while y < h + th:
        # Offset alternate rows so the tiling doesn't read as rigid columns.
        x = -tw + (step_x // 2 if row % 2 else 0)
        while x < w + tw:
            d.text((x, y), text, font=font, fill=fill)
            x += step_x
        y += step_y
        row += 1
    return layer


def build_sheets(
    source: str | Path | list,
    out_path: str | Path,
    opts: SheetOptions | None = None,
    recursive: bool = True,
    progress=None,
    threads: int = 4,
) -> dict:
    """Render photos into contact sheets.

    ``source`` is either a folder to scan or an explicit list of image paths --
    the latter is how a set of search results becomes a sheet, keeping the
    caller's ordering (best match first) instead of re-sorting by filename.

    Writes a multi-page PDF when ``out_path`` ends in .pdf, otherwise numbered
    image pages next to it.
    """
    opts = opts or SheetOptions()
    if isinstance(source, (list, tuple)):
        photos = [Path(p) for p in source if Path(p).exists()]
        if not photos:
            raise ValueError("none of those photos are on disk")
    else:
        photos = list_photos(source, recursive=recursive)
        if not photos:
            raise ValueError(f"no images found in {source}")

    page_w_in, page_h_in = PAGES.get(opts.page.lower(), PAGES["a4"])
    PW, PH = int(page_w_in * opts.dpi), int(page_h_in * opts.dpi)
    margin = int(opts.margin_in * opts.dpi)
    gutter = int(opts.gutter_in * opts.dpi)

    cols, rows = max(1, opts.cols), max(1, opts.rows)
    per_page = cols * rows

    cell_w = (PW - 2 * margin - (cols - 1) * gutter) // cols
    header_h = int(opts.dpi * 0.34) if opts.title else 0
    cell_h = (PH - 2 * margin - header_h - (rows - 1) * gutter) // rows

    cap_h = int(cell_w * 0.085) if opts.captions else 0
    photo_h = cell_h - cap_h
    if photo_h < 40 or cell_w < 40:
        raise ValueError("cells are too small — reduce cols/rows or raise dpi")

    cap_font = _font(max(9, int(cap_h * 0.62)))
    title_font = _font(max(12, int(header_h * 0.45)), bold=True)
    wm_font = (_fit_font(opts.watermark, int(cell_w * opts.wm_scale), bold=True)
               if opts.watermark else None)

    # Photos are fitted inside the cell, so portrait and landscape frames end
    # up different sizes. Cache one tile per size rather than re-rendering the
    # same tiling thousands of times.
    wm_cache: dict[tuple[int, int], Image.Image] = {}

    def watermark_for(size: tuple[int, int]) -> Image.Image | None:
        if not opts.watermark or wm_font is None:
            return None
        tile = wm_cache.get(size)
        if tile is None:
            tile = _watermark_tile(size, opts.watermark, opts.wm_opacity, wm_font)
            wm_cache[size] = tile
        return tile

    n_pages = math.ceil(len(photos) / per_page)
    out_path = Path(out_path).expanduser()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    as_pdf = out_path.suffix.lower() == ".pdf"

    def load(p: Path):
        # Decode a little above the cell size: enough to stay sharp after the
        # fit, without pulling whole 45 MP frames into memory.
        img, _, _ = load_image_ex(p, long_edge=int(max(cell_w, photo_h) * 1.15))
        return p, img

    pages: list[Image.Image] = []
    image_files: list[Path] = []
    done = 0
    for pi in range(n_pages):
        chunk = photos[pi * per_page:(pi + 1) * per_page]
        page = Image.new("RGB", (PW, PH), "white")
        draw = ImageDraw.Draw(page)

        if opts.title:
            draw.text((margin, int(margin * 0.55)), opts.title,
                      font=title_font, fill=(30, 30, 30))

        with ThreadPoolExecutor(max_workers=threads) as pool:
            for i, (path, arr) in enumerate(pool.map(load, chunk)):
                r, c = divmod(i, cols)
                x0 = margin + c * (cell_w + gutter)
                y0 = margin + header_h + r * (cell_h + gutter)

                if arr is None:
                    draw.rectangle([x0, y0, x0 + cell_w, y0 + photo_h], fill=(242, 242, 242))
                    draw.text((x0 + 6, y0 + 6), "unreadable", font=cap_font, fill=(150, 60, 60))
                else:
                    im = Image.fromarray(arr[:, :, ::-1])       # BGR -> RGB
                    im.thumbnail((cell_w, photo_h), Image.LANCZOS)
                    tile = watermark_for((im.width, im.height))
                    if tile is not None:
                        im = Image.alpha_composite(im.convert("RGBA"), tile).convert("RGB")
                    # Centre inside the cell so mixed orientations stay aligned.
                    ox = x0 + (cell_w - im.width) // 2
                    oy = y0 + (photo_h - im.height) // 2
                    page.paste(im, (ox, oy))

                if opts.captions:
                    label = path.name
                    tb = draw.textbbox((0, 0), label, font=cap_font)
                    tx = x0 + (cell_w - (tb[2] - tb[0])) // 2
                    draw.text((tx, y0 + photo_h + int(cap_h * 0.16)),
                              label, font=cap_font, fill=(70, 70, 70))
                done += 1
                if progress:
                    progress(done, len(photos))

        if as_pdf:
            pages.append(page)
        else:
            # One numbered image per page, written as we go so a long run does
            # not hold every page in memory at once.
            suffix = out_path.suffix or ".jpg"
            p = out_path.with_name(f"{out_path.stem}-page{pi + 1:03d}{suffix}")
            if suffix.lower() in (".jpg", ".jpeg"):
                page.save(p, "JPEG", quality=opts.quality, subsampling=0,
                          dpi=(opts.dpi, opts.dpi), optimize=True)
            else:
                page.save(p, dpi=(opts.dpi, opts.dpi))
            image_files.append(p)

    written: list[Path] = []
    if as_pdf:
        def write_pdf(target: Path, group: list[Image.Image]) -> None:
            group[0].save(target, "PDF", save_all=True, append_images=group[1:],
                          resolution=float(opts.dpi), quality=opts.quality)
            written.append(target)

        if opts.split and opts.split > 0 and len(pages) > opts.split:
            total_parts = math.ceil(len(pages) / opts.split)
            for pi in range(total_parts):
                group = pages[pi * opts.split:(pi + 1) * opts.split]
                write_pdf(out_path.with_name(
                    f"{out_path.stem}-part{pi + 1:02d}of{total_parts:02d}.pdf"), group)
        else:
            write_pdf(out_path, pages)
    else:
        written = image_files

    size_mb = sum(p.stat().st_size for p in written if p.exists()) / 1e6
    return {
        "photos": len(photos),
        "pages": n_pages,
        "per_page": per_page,
        "output": str(written[0] if len(written) == 1 else out_path.parent),
        "files": [str(p) for p in written],
        "page_px": [PW, PH],
        "photo_px": [cell_w, photo_h],
        "size_mb": round(size_mb, 1),
    }
