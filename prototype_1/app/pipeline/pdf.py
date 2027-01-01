"""PDF files: checking and previewing an uploaded one, and compiling the receipt's own PDF.

PyMuPDF must not be used by two threads at once, hence the lock around every use.
"""

import html
import os
import threading
from pathlib import Path

import cv2
import numpy as np
import pymupdf
from PIL import Image

from app.pipeline.photo import PAGE_SIDE, PhotoError

LAYOUT = "1"  # raise when compile_pdf changes, so that existing PDFs are made again
MAX_PDF_PAGES = 20
A4 = (595, 842)  # points
MARGIN = 18
FONTS = Path(__file__).resolve().parent.parent / "fonts"  # a server may have no Thai font
LOCK = threading.Lock()
pymupdf.TOOLS.mupdf_display_errors(False)


def is_pdf(path: Path) -> bool:
    with path.open("rb") as f:
        return b"%PDF-" in f.read(1024)


def _open(path: Path) -> pymupdf.Document:
    try:
        doc = pymupdf.open(stream=path.read_bytes(), filetype="pdf")
    except RuntimeError as e:  # PyMuPDF's own errors are RuntimeErrors
        raise PhotoError("the PDF is damaged and cannot be read") from e
    if doc.needs_pass:
        doc.close()
        raise PhotoError("the PDF has a password; save it without one, or take a screenshot")
    return doc


def check_file(path: Path) -> int:
    """Refuse what is not a usable PDF. Returns its number of pages."""
    with LOCK, _open(path) as doc:
        n = doc.page_count
    if not n:
        raise PhotoError("the PDF is damaged and cannot be read")
    if n > MAX_PDF_PAGES:
        raise PhotoError(f"the PDF has {n} pages; at most {MAX_PDF_PAGES} are possible")
    return n


def preview(path: Path) -> np.ndarray:
    """The first page as BGR pixels."""
    try:
        with LOCK, _open(path) as doc:
            page = doc[0]
            s = PAGE_SIDE / max(page.rect.width, page.rect.height, 1)
            pix = page.get_pixmap(matrix=pymupdf.Matrix(s, s), colorspace=pymupdf.csRGB, alpha=False)
            img = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)
            return cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
    except RuntimeError as e:
        raise PhotoError("the PDF is damaged and cannot be read") from e


SHEET_CSS = """
@font-face { font-family: sarabun; src: url(Sarabun-Regular.ttf); }
@font-face { font-family: sarabun; font-weight: bold; src: url(Sarabun-Bold.ttf); }
* { font-family: sarabun; font-size: 13px; }
h1 { font-size: 21px; margin: 0; }
p { margin: 3px 0; }
td, th { padding: 5px 8px 5px 0; border-bottom: 1px solid #bbb; text-align: left; vertical-align: top; }
.num { text-align: right; }
"""


def write_sheet(dest: Path, title: str, subtitle: str, facts: list[tuple[str, str]], head: list[str], rows: list[list[str]],
                end: list[str]) -> None:
    """A printed page of text, for an expense without any document. The last column is right-aligned."""
    def cells(tag: str, values: list[str]) -> str:
        return "<tr>" + "".join(f'<{tag}{" class=num" if i == len(values) - 1 else ""}>{html.escape(v)}</{tag}>'
                                for i, v in enumerate(values)) + "</tr>"

    body = (f"<h1>{html.escape(title)}</h1><p>{html.escape(subtitle)}</p><p>&#160;</p>"
            + "".join(f"<p><b>{html.escape(k)}:</b> {html.escape(v)}</p>" for k, v in facts)
            + f"<p>&#160;</p><table>{cells('th', head)}{''.join(cells('td', r) for r in rows)}</table><p>&#160;</p>"
            + "".join(f"<p>{html.escape(x)}</p>" for x in end))
    dest.parent.mkdir(parents=True, exist_ok=True)
    with LOCK:
        story = pymupdf.Story(body, user_css=SHEET_CSS, archive=pymupdf.Archive(str(FONTS)))
        out = pymupdf.DocumentWriter(str(dest))
        paper = pymupdf.Rect(0, 0, *A4)
        more = True
        while more:
            page = out.begin_page(paper)
            more, _ = story.place(paper + (50, 50, -50, -50))
            story.draw(page)
            out.end_page()
        out.close()


def compile_pdf(parts: list[tuple[str, Path]], dest: Path, title: str) -> None:
    """parts: ("image", a JPEG) becomes one A4 page; ("pdf", file) is taken over as it is. In this order."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f"{dest.stem}.{threading.get_ident()}.tmp")
    try:
        with LOCK, pymupdf.open() as out:
            for kind, path in parts:
                if kind == "pdf":
                    with _open(path) as src:
                        src.bake()  # filled-in form fields and notes become part of the page
                        out.insert_pdf(src)
                    continue
                data = path.read_bytes()
                with Image.open(path) as im:
                    w, h = A4 if im.height >= im.width else A4[::-1]
                page = out.new_page(width=w, height=h)
                page.insert_image(page.rect + (MARGIN, MARGIN, -MARGIN, -MARGIN), stream=data)  # keeps proportions
            out.set_metadata({"title": title})
            out.save(tmp, garbage=3, deflate=True)
        try:
            os.replace(tmp, dest)
        except PermissionError:  # Windows: the same file, made by another request, is being sent
            if not dest.exists():
                raise
    finally:
        tmp.unlink(missing_ok=True)


def join(parts: list[tuple[str, Path]], dest: Path, title: str) -> None:
    """parts: (bookmark, PDF file), in this order."""
    with LOCK, pymupdf.open() as out:
        marks = []
        for name, path in parts:
            marks.append([1, name, out.page_count + 1])
            with _open(path) as src:
                out.insert_pdf(src)
        out.set_toc(marks)
        out.set_metadata({"title": title})
        out.save(dest)
