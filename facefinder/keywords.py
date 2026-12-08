"""Write people's names out as keywords other photo tools understand.

Two outputs, both opt-in:

* **XMP sidecars** -- ``IMG_0001.xmp`` next to ``IMG_0001.CR3``, carrying each
  named person as a keyword (``dc:subject``) and as ``People|Name`` in
  Lightroom's keyword hierarchy. Lightroom Classic, Bridge, Capture One,
  darktable and digiKam pick these up for RAW files. (Lightroom reads JPEG
  keywords from inside the file, not from a sidecar; for JPEGs use the CSV.)

* **people.csv** -- one row per photo: path, filename, names. Opens in any
  spreadsheet and imports into most DAMs.

The originals are never touched. An existing sidecar written by anything
else -- Lightroom keeps your edits in it -- is never overwritten; only
sidecars this app wrote itself (marked with its CreatorTool) are updated.
"""
from __future__ import annotations

import csv
import logging
from pathlib import Path
from xml.sax.saxutils import escape

log = logging.getLogger("facefinder.keywords")

CREATOR = "Who's this? (FaceFinder)"


def sidecar_path(photo: str | Path) -> Path:
    """Adobe convention: same folder, same stem, .xmp extension."""
    p = Path(photo)
    return p.with_suffix(".xmp")


def is_ours(path: Path) -> bool:
    try:
        head = path.read_text(encoding="utf-8", errors="ignore")[:4000]
    except OSError:
        return False
    return CREATOR in head


def xmp_document(names: list[str]) -> str:
    names = sorted({n.strip() for n in names if n and n.strip()}, key=str.lower)
    subj = "\n".join(f"     <rdf:li>{escape(n)}</rdf:li>" for n in names)
    hier = "\n".join(f"     <rdf:li>People|{escape(n)}</rdf:li>" for n in names)
    return f"""<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about=""
    xmlns:xmp="http://ns.adobe.com/xap/1.0/"
    xmlns:dc="http://purl.org/dc/elements/1.1/"
    xmlns:lr="http://ns.adobe.com/lightroom/1.0/"
    xmp:CreatorTool="{escape(CREATOR)}">
   <dc:subject>
    <rdf:Bag>
{subj}
    </rdf:Bag>
   </dc:subject>
   <lr:hierarchicalSubject>
    <rdf:Bag>
{hier}
    </rdf:Bag>
   </lr:hierarchicalSubject>
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>
"""


def write_sidecars(photos: dict[int, str], names: dict[int, list[str]]) -> dict:
    """Write one sidecar per photo that has named people in it.

    ``photos``: photo_id -> path.  ``names``: photo_id -> names.
    RAW+JPEG pairs share one sidecar under Adobe's naming, so names are
    merged per sidecar path before writing.
    """
    per_sidecar: dict[Path, set[str]] = {}
    for pid, nm in names.items():
        path = photos.get(pid)
        if not path or not nm:
            continue
        per_sidecar.setdefault(sidecar_path(path), set()).update(nm)

    written = skipped = failed = 0
    for sc, nm in per_sidecar.items():
        if sc.exists() and not is_ours(sc):
            skipped += 1                 # someone else's sidecar: hands off
            continue
        try:
            sc.write_text(xmp_document(sorted(nm)), encoding="utf-8")
            written += 1
        except OSError as e:
            log.warning("could not write %s: %s", sc, e)
            failed += 1
    return {"written": written, "skipped_existing": skipped, "failed": failed}


def write_csv(out: Path, photos: dict[int, str], names: dict[int, list[str]]) -> int:
    out.parent.mkdir(parents=True, exist_ok=True)
    rows = 0
    with out.open("w", newline="", encoding="utf-8-sig") as f:   # BOM: Excel-friendly
        w = csv.writer(f)
        w.writerow(["path", "filename", "people"])
        for pid in sorted(names, key=lambda i: photos.get(i, "")):
            path = photos.get(pid)
            if not path:
                continue
            w.writerow([path, Path(path).name, "; ".join(sorted(set(names[pid]), key=str.lower))])
            rows += 1
    return rows
