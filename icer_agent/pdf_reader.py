from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


DEFAULT_CIC_PRINCIPLE_PAGES = [22, 23, 24, 25]
DEFAULT_BLOCKED_CODE_PAGES = [27, 28, 29, 30, 31, 32, 33]


@dataclass(frozen=True)
class PdfExtraction:
    text: str
    manifest: dict[str, object]


def extract_allowed_pdf_text(
    pdf_path: Path,
    *,
    allowed_pages: Iterable[int] = DEFAULT_CIC_PRINCIPLE_PAGES,
    blocked_pages: Iterable[int] = DEFAULT_BLOCKED_CODE_PAGES,
) -> PdfExtraction:
    pages = _read_pdf_pages(pdf_path)
    return filter_allowed_pages(
        pages,
        allowed_pages=allowed_pages,
        blocked_pages=blocked_pages,
        source_path=str(pdf_path),
    )


def filter_allowed_pages(
    pages: dict[int, str],
    *,
    allowed_pages: Iterable[int],
    blocked_pages: Iterable[int],
    source_path: str,
) -> PdfExtraction:
    allowed = sorted(set(int(page) for page in allowed_pages))
    blocked = sorted(set(int(page) for page in blocked_pages))
    overlap = sorted(set(allowed) & set(blocked))
    if overlap:
        raise ValueError(f"Allowed and blocked page lists overlap: {overlap}")

    chunks: list[str] = []
    extracted: list[int] = []
    for page in allowed:
        text = pages.get(page, "")
        if text.strip():
            chunks.append(f"--- PDF page {page} ---\n{text.strip()}")
            extracted.append(page)

    manifest: dict[str, object] = {
        "source_path": source_path,
        "allowed_pages": allowed,
        "blocked_pages": blocked,
        "extracted_pages": extracted,
        "policy": "Only allowed pages are exposed to the agent. Blocked code pages are not read into prompts.",
    }
    return PdfExtraction(text="\n\n".join(chunks).strip() + "\n", manifest=manifest)


def _read_pdf_pages(pdf_path: Path) -> dict[int, str]:
    try:
        from pypdf import PdfReader
    except ImportError:
        from PyPDF2 import PdfReader  # type: ignore[no-redef]

    reader = PdfReader(str(pdf_path))
    pages: dict[int, str] = {}
    for index, page in enumerate(reader.pages, start=1):
        pages[index] = page.extract_text() or ""
    return pages

