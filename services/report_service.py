import io
import os
import re
from typing import Any

from pypdf import PdfReader


NO_OCR_ERROR = (
    "This document does not contain readable embedded text. "
    "Medi cannot analyze scanned or image-only reports because OCR is not supported."
)
MAX_REPORT_BYTES = 10 * 1024 * 1024  # 10 MB

IMAGE_SIGNATURES = (
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
    b"GIF87a",
    b"GIF89a",
    b"BM",
    b"II*\x00",
    b"MM\x00*",
)
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tiff", ".tif"}


class ReportExtractionError(ValueError):
    """Raised when an uploaded report cannot be safely extracted without OCR."""


class ReportService:
    """Zero-OCR medical document validation and embedded text extraction."""

    def validate_and_extract(self, file_bytes: bytes, original_filename: str) -> dict[str, Any]:
        if not file_bytes:
            raise ReportExtractionError("Uploaded file is empty.")
        if len(file_bytes) > MAX_REPORT_BYTES:
            raise ReportExtractionError("File exceeds the 10 MB maximum upload size.")

        ext = os.path.splitext(original_filename or "")[1].lower()
        if ext in IMAGE_EXTENSIONS or any(file_bytes.startswith(sig) for sig in IMAGE_SIGNATURES):
            raise ReportExtractionError(NO_OCR_ERROR)

        if file_bytes.startswith(b"%PDF-") or ext == ".pdf":
            if not file_bytes.startswith(b"%PDF-"):
                raise ReportExtractionError("Invalid PDF file header.")
            text, page_count = self._extract_pdf_text(file_bytes)
            if len(re.findall(r"[A-Za-z0-9\u0900-\u097F\u0B80-\u0BFF\u0C00-\u0C7F]", text)) < 15:
                raise ReportExtractionError(NO_OCR_ERROR)
            return {
                "file_type": "pdf",
                "extracted_text": text,
                "page_count": page_count,
                "extraction_status": "extracted",
            }

        if ext == ".txt":
            if b"\x00" in file_bytes[:4096]:
                raise ReportExtractionError("Unsupported binary file.")
            text = self._decode_text(file_bytes)
            if len(re.findall(r"[A-Za-z0-9\u0900-\u097F\u0B80-\u0BFF\u0C00-\u0C7F]", text)) < 10:
                raise ReportExtractionError(NO_OCR_ERROR)
            return {
                "file_type": "txt",
                "extracted_text": text,
                "page_count": 1,
                "extraction_status": "extracted",
            }

        raise ReportExtractionError(
            "Unsupported file format. Please upload a text-based PDF or TXT report."
        )

    def _decode_text(self, raw: bytes) -> str:
        for encoding in ("utf-8-sig", "utf-8", "cp1252"):
            try:
                return raw.decode(encoding).strip()
            except UnicodeDecodeError:
                continue
        raise ReportExtractionError("Unable to decode text file encoding.")

    def _extract_pdf_text(self, pdf_bytes: bytes) -> tuple[str, int]:
        try:
            reader = PdfReader(io.BytesIO(pdf_bytes))
        except Exception as exc:
            raise ReportExtractionError("Unable to read PDF file. The file may be corrupt or encrypted.") from exc

        pages_text: list[str] = []
        for idx, page in enumerate(reader.pages, start=1):
            try:
                raw_page_text = page.extract_text() or ""
            except Exception:
                raw_page_text = ""
            # Normalize horizontal whitespace/blank lines without altering decimals, signs, or units
            lines = [re.sub(r"[ \t]+", " ", line).strip() for line in raw_page_text.splitlines()]
            cleaned = "\n".join(line for line in lines if line).strip()
            if cleaned:
                pages_text.append(f"[Page {idx}]\n{cleaned}")

        return "\n\n".join(pages_text).strip(), max(1, len(reader.pages))
