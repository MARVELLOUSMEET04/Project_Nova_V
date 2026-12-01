"""Shared PDF and Word (.docx) text extraction helpers for NOVA."""

from pathlib import Path
import xml.etree.ElementTree as ET
import zipfile


def extract_pdf_text(
    path: Path,
    max_chars: int = 120_000,
    include_page_markers: bool = True,
) -> tuple[str, bool, str | None]:
    """Extract selectable text from a PDF file.

    Returns ``(text, truncated, error_reason)``.
    """
    try:
        from pypdf import PdfReader
    except ImportError:
        return "", False, "PDF reading requires the `pypdf` package (`pip install pypdf`)."

    try:
        reader = PdfReader(str(path))
        if getattr(reader, "is_encrypted", False):
            if reader.decrypt("") == 0:
                return "", False, f"'{path.name}' is password-protected. Unlock it first so I can read it."
        pages_out: list[str] = []
        total_chars = 0
        truncated = False
        for idx, page in enumerate(reader.pages, start=1):
            page_text = (page.extract_text() or "").strip()
            if not page_text:
                continue
            chunk = f"[Page {idx}]\n{page_text}" if include_page_markers else page_text
            if max_chars > 0 and total_chars + len(chunk) > max_chars:
                remaining = max(0, max_chars - total_chars)
                if remaining > 0:
                    pages_out.append(chunk[:remaining])
                truncated = True
                break
            pages_out.append(chunk)
            total_chars += len(chunk) + 2
    except Exception as error:
        return "", False, f"I couldn't read PDF '{path.name}': {error}"

    if not pages_out:
        return (
            "",
            False,
            f"I found {path}, but it has no selectable text "
            "(it may be a scanned/image PDF — screenshot a page and use `/see` to read it).",
        )
    return "\n\n".join(pages_out), truncated, None


def extract_docx_text(path: Path, max_chars: int = 120_000) -> tuple[str, bool, str | None]:
    """Extract paragraph text from a Word (.docx) archive.

    Returns ``(text, truncated, error_reason)``.
    """
    try:
        with zipfile.ZipFile(path) as archive:
            xml_bytes = archive.read("word/document.xml")
        root = ET.fromstring(xml_bytes)
    except Exception as error:
        return "", False, f"I couldn't read Word document '{path.name}': {error}"

    paragraphs: list[str] = []
    for elem in root.iter():
        if elem.tag.endswith("}p"):
            texts = [t.text for t in elem.iter() if t.tag.endswith("}t") and t.text]
            line = "".join(texts).strip()
            if line:
                paragraphs.append(line)

    content = "\n".join(paragraphs).strip()
    if not content:
        return "", False, f"I found {path}, but it doesn't contain any readable paragraphs."

    truncated = bool(max_chars > 0 and len(content) > max_chars)
    if truncated:
        content = content[:max_chars]
    return content, truncated, None
