"""
Enterprise document parser and heading-aware overlapping chunker for RAG runbooks.

Supports:
  - Markdown (.md): splits by headings (# / ## / ###) then applies overlapping sliding-window chunking.
  - PDF (.pdf): extracts per-page text via pypdf (when installed) and chunks with page provenance.
  - Plain text (.txt): paragraph-aware overlapping chunking.
"""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

_HEADING_RE = re.compile(r"^(#{1,4})\s+(.*)$")


def chunk_text(text: str, chunk_size: int = 450, overlap: int = 80) -> list[str]:
    """Split text into overlapping character windows aligned on whitespace boundaries where possible."""
    cleaned = " ".join(text.split())
    if not cleaned:
        return []
    if len(cleaned) <= chunk_size:
        return [cleaned]

    step = max(1, chunk_size - max(0, min(overlap, chunk_size // 2)))
    chunks: list[str] = []
    start = 0
    while start < len(cleaned):
        end = min(len(cleaned), start + chunk_size)
        if end < len(cleaned):
            space_pos = cleaned.rfind(" ", start + step // 2, end)
            if space_pos > start:
                end = space_pos
        piece = cleaned[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= len(cleaned):
            break
        start = max(start + 1, end - overlap)
    return chunks


def parse_markdown_file(path: Path, chunk_size: int = 450, overlap: int = 80) -> list[dict[str, Any]]:
    """Parse a Markdown runbook into heading-aware chunks with deterministic D: IDs."""
    raw_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    sections: list[tuple[str, list[str]]] = []
    current_title = path.stem.replace("_", " ")
    current_buf: list[str] = []

    for line in raw_lines:
        m = _HEADING_RE.match(line.strip())
        if m:
            if current_buf:
                sections.append((current_title, current_buf))
                current_buf = []
            current_title = m.group(2).strip()
        else:
            current_buf.append(line)
    if current_buf:
        sections.append((current_title, current_buf))

    docs: list[dict[str, Any]] = []
    chunk_idx = 0
    for title, buf in sections:
        body = "\n".join(buf).strip()
        for piece in chunk_text(body, chunk_size=chunk_size, overlap=overlap):
            chunk_idx += 1
            docs.append(
                {
                    "id": f"D:rb_{path.stem}_{chunk_idx}",
                    "title": title,
                    "source": path.name,
                    "format": "markdown",
                    "text": f"{title}: {piece}",
                }
            )
    return docs


def parse_pdf_file(path: Path, chunk_size: int = 450, overlap: int = 80) -> list[dict[str, Any]]:
    """Parse a PDF runbook page-by-page using pypdf into overlapping chunks with page metadata."""
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise RuntimeError(
            "PDF parsing requires 'pypdf'. Install via: pip install -r requirements-enterprise.txt"
        ) from exc

    reader = PdfReader(str(path))
    docs: list[dict[str, Any]] = []
    chunk_idx = 0
    for page_num, page in enumerate(reader.pages, 1):
        page_text = (page.extract_text() or "").strip()
        for piece in chunk_text(page_text, chunk_size=chunk_size, overlap=overlap):
            chunk_idx += 1
            docs.append(
                {
                    "id": f"D:pdf_{path.stem}_p{page_num}_{chunk_idx}",
                    "title": f"{path.stem} (p.{page_num})",
                    "source": path.name,
                    "page": page_num,
                    "format": "pdf",
                    "text": piece,
                }
            )
    return docs


def load_runbooks_dir(runbooks_dir: Path, chunk_size: int = 450, overlap: int = 80) -> list[dict[str, Any]]:
    """Recursively parse all .md, .txt, and .pdf runbooks in a directory."""
    if not runbooks_dir.exists():
        return []
    docs: list[dict[str, Any]] = []
    for path in sorted(runbooks_dir.iterdir()):
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        if suffix == ".md":
            docs.extend(parse_markdown_file(path, chunk_size=chunk_size, overlap=overlap))
        elif suffix == ".txt":
            text = path.read_text(encoding="utf-8", errors="replace")
            for idx, piece in enumerate(chunk_text(text, chunk_size=chunk_size, overlap=overlap), 1):
                docs.append(
                    {
                        "id": f"D:txt_{path.stem}_{idx}",
                        "title": path.stem,
                        "source": path.name,
                        "format": "text",
                        "text": piece,
                    }
                )
        elif suffix == ".pdf":
            try:
                docs.extend(parse_pdf_file(path, chunk_size=chunk_size, overlap=overlap))
            except RuntimeError:
                continue
    return docs
