from __future__ import annotations

import struct
import warnings
import zipfile
from io import BytesIO

import pytest
from docx import Document
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from backend.intake import MAX_BYTES, MAX_TEXT, extract_jd


def _make_docx(paragraphs: list[str], table_rows: list[list[str]] | None = None) -> bytes:
    doc = Document()
    for para in paragraphs:
        doc.add_paragraph(para)
    if table_rows:
        table = doc.add_table(rows=len(table_rows), cols=len(table_rows[0]))
        for r_idx, row in enumerate(table_rows):
            for c_idx, value in enumerate(row):
                table.cell(r_idx, c_idx).text = value
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _make_text_pdf(text: str, *, pages: int = 1, encrypt_pw: str | None = None) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        page = writer.add_blank_page(width=612, height=792)
        if text:
            font = DictionaryObject(
                {
                    NameObject("/Type"): NameObject("/Font"),
                    NameObject("/Subtype"): NameObject("/Type1"),
                    NameObject("/BaseFont"): NameObject("/Helvetica"),
                }
            )
            page[NameObject("/Resources")] = DictionaryObject(
                {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})}
            )
            stream = DecodedStreamObject()
            stream.set_data(f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("ascii"))
            page[NameObject("/Contents")] = writer._add_object(stream)
    if encrypt_pw:
        writer.encrypt(encrypt_pw)
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _make_zip(
    entries: list[tuple[str, bytes]],
    *,
    compression: int = zipfile.ZIP_DEFLATED,
) -> bytes:
    buf = BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(buf, "w", compression=compression) as zf:
            for name, content in entries:
                zf.writestr(name, content)
    return buf.getvalue()


def _patch_first_zip_header(raw: bytes, *, flag_or: int = 0, compress_type: int | None = None) -> bytes:
    data = bytearray(raw)
    lfh = data.find(b"PK\x03\x04")
    cdh = data.find(b"PK\x01\x02")
    assert lfh != -1 and cdh != -1
    if flag_or:
        lf_flag = struct.unpack_from("<H", data, lfh + 6)[0] | flag_or
        cd_flag = struct.unpack_from("<H", data, cdh + 8)[0] | flag_or
        struct.pack_into("<H", data, lfh + 6, lf_flag)
        struct.pack_into("<H", data, cdh + 8, cd_flag)
    if compress_type is not None:
        struct.pack_into("<H", data, lfh + 8, compress_type)
        struct.pack_into("<H", data, cdh + 10, compress_type)
    return bytes(data)


def _pseudo_random_block(length: int) -> bytes:
    x = 1
    out = bytearray(length)
    for idx in range(length):
        x = (x * 1103515245 + 12345) & 0x7FFFFFFF
        out[idx] = (x >> 16) & 0xFF
    return bytes(out)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "\ufeffSenior ML Engineer — Zürich (€120k)\r\nBuild APIs".encode(),
            "Senior ML Engineer — Zürich (€120k)\nBuild APIs",
        ),
        (b"  Backend Engineer\nPython & SQL  ", "Backend Engineer\nPython & SQL"),
    ],
)
def test_extract_txt_unicode_and_bom(raw: bytes, expected: str) -> None:
    assert extract_jd("role.txt", raw) == expected


def test_extract_docx_paragraph_and_table() -> None:
    docx_bytes = _make_docx(
        ["Staff Software Engineer"],
        [["Location", "Remote"], ["Stack", "Python, PostgreSQL"]],
    )
    extracted = extract_jd("role.docx", docx_bytes)
    assert "Staff Software Engineer" in extracted
    assert "Location | Remote" in extracted
    assert "Stack | Python, PostgreSQL" in extracted


def test_extract_pdf_text() -> None:
    pdf_bytes = _make_text_pdf("Staff Python Engineer Remote")
    assert extract_jd("role.pdf", pdf_bytes) == "Staff Python Engineer Remote"


@pytest.mark.parametrize(
    "raw",
    [
        b"Role\x00Engineer",
        b"Role\x07Engineer",
        b"\xff\xfe\x00\x00",
        b"   \n\t\r  ",
        b"--- !!! ...",
    ],
)
def test_reject_invalid_txt_inputs(raw: bytes) -> None:
    with pytest.raises(ValueError, match="paste"):
        extract_jd("role.txt", raw)


@pytest.mark.parametrize(
    ("filename", "raw"),
    [
        ("role.txt", b""),
        ("role.txt", b"a" * (MAX_BYTES + 1)),
        ("role.exe", b"Senior Engineer"),
        ("role", b"Senior Engineer"),
        ("role.txt", b"a" * (MAX_TEXT + 1)),
    ],
)
def test_reject_bounds_and_extensions(filename: str, raw: bytes) -> None:
    with pytest.raises(ValueError, match="paste"):
        extract_jd(filename, raw)


@pytest.mark.parametrize(
    ("filename", "raw"),
    [
        ("role.pdf", b"Plain text masquerading as PDF"),
        ("role.docx", b"%PDF-1.4\nPlain PDF header"),
        ("role.pdf", b"%PDF-1.4\n%%EOF\nbroken"),
        (
            "role.docx",
            _make_zip([("[Content_Types].xml", b"<bad"), ("word/document.xml", b"<bad")]),
        ),
    ],
)
def test_reject_extension_mismatch_and_malformed(filename: str, raw: bytes) -> None:
    with pytest.raises(ValueError, match="paste"):
        extract_jd(filename, raw)


@pytest.mark.parametrize(
    "raw",
    [
        _make_text_pdf("", pages=1),
        _make_text_pdf("Senior Engineer", pages=1, encrypt_pw="secret"),
        _make_text_pdf("Page text", pages=21),
    ],
)
def test_reject_pdf_scanned_encrypted_and_page_limit(raw: bytes) -> None:
    with pytest.raises(ValueError, match="paste"):
        extract_jd("role.pdf", raw)


def test_reject_docx_zip_bomb_and_archive_bounds() -> None:
    ratio_bomb = _make_zip(
        [
            ("[Content_Types].xml", b"<Types/>"),
            ("word/document.xml", b"<w:document>" + (b" " * 200_000) + b"</w:document>"),
        ]
    )
    large_block = _pseudo_random_block(2048) * 50  # 100 KiB, ~48x deflate ratio (< 100)
    size_bomb = _make_zip(
        [("[Content_Types].xml", b"<Types/>"), ("word/document.xml", b"<w:document/>")]
        + [(f"word/pad_{i}.bin", large_block) for i in range(90)]
    )
    too_many = _make_zip(
        [("[Content_Types].xml", b"<Types/>"), ("word/document.xml", b"<w:document/>")]
        + [(f"word/extra_{i}.xml", b"<x/>") for i in range(127)]
    )
    missing_doc = _make_zip([("[Content_Types].xml", b"<Types/>")])
    bad_comp = _patch_first_zip_header(
        _make_zip([("[Content_Types].xml", b"<Types/>"), ("word/document.xml", b"<doc/>")]),
        compress_type=99,
    )

    for payload in (ratio_bomb, size_bomb, too_many, missing_doc, bad_comp):
        with pytest.raises(ValueError, match="paste"):
            extract_jd("role.docx", payload)


@pytest.mark.parametrize(
    "raw",
    [
        _make_zip(
            [
                ("[Content_Types].xml", b"<Types/>"),
                ("word/document.xml", b'<!DOCTYPE foo [<!ENTITY xxe "bar">]><w:document/>'),
            ]
        ),
        _make_zip(
            [
                ("[Content_Types].xml", b"<Types/>"),
                ("word/document.xml", b"<w:document/>"),
                ("word/document.xml", b"<w:document/>"),
            ]
        ),
        _make_zip(
            [
                ("[Content_Types].xml", b"<Types/>"),
                ("word/document.xml", b"<w:document/>"),
                ("../evil.xml", b"<x/>"),
            ]
        ),
        _patch_first_zip_header(
            _make_zip([("[Content_Types].xml", b"<Types/>"), ("word/document.xml", b"<w:document/>")]),
            flag_or=0x1,
        ),
    ],
)
def test_reject_docx_dtd_duplicate_dangerous_and_encrypted_flag(raw: bytes) -> None:
    with pytest.raises(ValueError, match="paste"):
        extract_jd("role.docx", raw)


def test_error_messages_safe_with_paste_fallback() -> None:
    secret_name = "/private/candidate_secret_path/internal_jd.exe"
    secret_body = b"SENSITIVE_PAYLOAD_MARKER"
    with pytest.raises(ValueError) as exc_info:
        extract_jd(secret_name, secret_body)
    message = str(exc_info.value)
    assert "paste" in message.lower()
    assert "candidate_secret_path" not in message
    assert "internal_jd" not in message
    assert "SENSITIVE_PAYLOAD_MARKER" not in message
