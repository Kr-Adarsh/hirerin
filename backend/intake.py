from __future__ import annotations

import re
import zipfile
from io import BytesIO
from pathlib import Path, PurePosixPath

MAX_BYTES = 2 * 1024 * 1024
MAX_TEXT = 12000

_MAX_PDF_PAGES = 20
_MAX_DOCX_ENTRIES = 128
_MAX_DOCX_UNCOMPRESSED_BYTES = 8 * 1024 * 1024
_MAX_DOCX_RATIO = 100
_READ_CHUNK_BYTES = 64 * 1024

_SUPPORTED_EXTENSIONS = frozenset({".txt", ".pdf", ".docx"})
_ALLOWED_ZIP_COMPRESSIONS = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})
_REQUIRED_DOCX_ENTRIES = frozenset({"[Content_Types].xml", "word/document.xml"})
_XML_DANGEROUS_PATTERN = re.compile(rb"<!\s*(?:doctype|entity)\b", re.IGNORECASE)
_PASTE_FALLBACK = "Please paste the job description text instead."


def _fail(reason: str) -> ValueError:
    return ValueError(f"{reason} {_PASTE_FALLBACK}")


def _extract_txt(data: bytes) -> str:
    if b"\x00" in data:
        raise _fail("Invalid or binary text file.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise _fail("Text file must be valid UTF-8.") from None
    for ch in text:
        code = ord(ch)
        if (code < 32 and ch not in "\t\n\r") or (127 <= code <= 159):
            raise _fail("Invalid or binary text file.")
    return text


def _extract_pdf(data: bytes) -> str:
    from pypdf import PdfReader

    if not data.startswith(b"%PDF-"):
        raise _fail("Invalid PDF file.")
    try:
        reader = PdfReader(BytesIO(data), strict=True)
        if reader.is_encrypted:
            raise _fail("Encrypted PDF files are not supported.")
        pages = reader.pages
    except ValueError:
        raise
    except Exception:
        raise _fail("Unreadable or malformed PDF file.") from None

    if not pages or len(pages) > _MAX_PDF_PAGES:
        raise _fail("PDF must contain between 1 and 20 pages.")

    chunks: list[str] = []
    for page in pages:
        try:
            page_text = page.extract_text() or ""
        except Exception:
            raise _fail("Unreadable or malformed PDF file.") from None
        stripped = page_text.strip()
        if stripped:
            chunks.append(stripped)
    return "\n".join(chunks)


def _is_dangerous_zip_entry(info: zipfile.ZipInfo) -> bool:
    name = info.filename
    if not name or "\x00" in name or "\\" in name or name.startswith("/"):
        return True
    if len(name) >= 2 and name[1] == ":" and name[0].isalpha():
        return True
    if ".." in PurePosixPath(name).parts:
        return True
    # Reject Unix symlinks encoded in external_attr (S_IFLNK = 0o120000).
    return ((info.external_attr >> 16) & 0o170000) == 0o120000


def _preflight_docx_zip(data: bytes) -> None:
    if not data.startswith(b"PK\x03\x04"):
        raise _fail("Invalid DOCX file.")
    try:
        with zipfile.ZipFile(BytesIO(data), "r") as zf:
            infos = zf.infolist()
            if not infos or len(infos) > _MAX_DOCX_ENTRIES:
                raise _fail("Invalid or oversized DOCX archive.")

            seen_names: set[str] = set()
            total_declared = 0
            for info in infos:
                name = info.filename
                if name in seen_names or _is_dangerous_zip_entry(info):
                    raise _fail("Unsafe or malformed DOCX archive.")
                seen_names.add(name)

                if info.flag_bits & 0x41:
                    raise _fail("Encrypted DOCX files are not supported.")
                if info.compress_type not in _ALLOWED_ZIP_COMPRESSIONS:
                    raise _fail("Unsupported DOCX compression.")
                if info.file_size < 0 or info.compress_size < 0:
                    raise _fail("Malformed DOCX archive.")

                total_declared += info.file_size
                if total_declared > _MAX_DOCX_UNCOMPRESSED_BYTES:
                    raise _fail("DOCX exceeds uncompressed size limit.")
                if not info.is_dir() and info.file_size > 0:
                    if info.compress_size == 0 or (info.file_size / info.compress_size) > _MAX_DOCX_RATIO:
                        raise _fail("DOCX compression ratio exceeds safety limit.")

            if not _REQUIRED_DOCX_ENTRIES.issubset(seen_names):
                raise _fail("Invalid DOCX structure.")

            total_actual = 0
            for info in infos:
                if info.is_dir():
                    continue
                is_xml = info.filename.lower().endswith((".xml", ".rels"))
                entry_actual = 0
                tail = b""
                with zf.open(info, "r") as member:
                    while chunk := member.read(_READ_CHUNK_BYTES):
                        entry_actual += len(chunk)
                        total_actual += len(chunk)
                        if total_actual > _MAX_DOCX_UNCOMPRESSED_BYTES:
                            raise _fail("DOCX exceeds uncompressed size limit.")
                        if entry_actual > info.file_size:
                            raise _fail("Malformed DOCX archive.")
                        if is_xml:
                            normalized = tail + chunk.replace(b"\x00", b"")
                            if _XML_DANGEROUS_PATTERN.search(normalized):
                                raise _fail("Unsafe XML content in DOCX.")
                            tail = normalized[-32:]
    except ValueError:
        raise
    except Exception:
        raise _fail("Unreadable or malformed DOCX file.") from None


def _extract_docx(data: bytes) -> str:
    from docx import Document

    _preflight_docx_zip(data)
    parts: list[str] = []
    try:
        doc = Document(BytesIO(data))
        for para in doc.paragraphs:
            text = para.text.strip()
            if text:
                parts.append(text)

        seen_cells: set[object] = set()
        for table in doc.tables:
            for row in table.rows:
                row_cells: list[str] = []
                for cell in row.cells:
                    tc = getattr(cell, "_tc", None)
                    if tc is not None:
                        if tc in seen_cells:
                            continue
                        seen_cells.add(tc)
                    cell_text = cell.text.strip()
                    if cell_text:
                        row_cells.append(cell_text)
                if row_cells:
                    parts.append(" | ".join(row_cells))
    except Exception:
        raise _fail("Unreadable or malformed DOCX file.") from None
    return "\n".join(parts)


def extract_jd(filename: str, data: bytes) -> str:
    """Extract bounded job description text from an in-memory TXT, PDF, or DOCX file."""
    if not isinstance(filename, str) or not isinstance(data, bytes):
        raise _fail("Invalid job description input.")
    if not data or len(data) > MAX_BYTES:
        raise _fail("File is empty or exceeds the 2 MiB limit.")

    ext = Path(filename).suffix.lower()
    if ext not in _SUPPORTED_EXTENSIONS:
        raise _fail("Unsupported file type; use TXT, PDF, or DOCX.")

    if ext == ".txt":
        raw_text = _extract_txt(data)
    elif ext == ".pdf":
        raw_text = _extract_pdf(data)
    else:
        raw_text = _extract_docx(data)

    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized or not any(ch.isalnum() for ch in normalized):
        raise _fail("No readable job description text found.")
    if len(normalized) > MAX_TEXT:
        raise _fail("Extracted text exceeds the 12,000-character limit.")
    return normalized
