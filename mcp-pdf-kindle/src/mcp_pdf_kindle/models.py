"""Pydantic schemas, constants, and path/page-range utilities."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

DocumentType = Literal["native_digital", "scanned_image", "hybrid_broken_ocr"]
LayoutType = Literal["single_column", "two_column_spread", "multi_column_academic"]
StrategyType = Literal[
    "epub_reflow_structured",
    "kindle_reflow_pdf",
    "kindle_vector_split_pdf",
    "kindle_graphic_reflow_pdf",
    "scan_split_and_crop_pdf",
    "ocr_to_epub",
]
KindleProfile = Literal["basic_6", "paperwhite_6_8", "scribe_10_2"]
DensityLevel = Literal["low", "medium", "high"]

# Target page dimensions in PDF points (1 inch = 72 pt) and render DPI
KINDLE_PROFILES: dict[str, dict[str, float | int]] = {
    "basic_6": {"width_pt": 260.0, "height_pt": 346.0, "dpi": 212},
    "paperwhite_6_8": {"width_pt": 295.0, "height_pt": 394.0, "dpi": 250},
    "scribe_10_2": {"width_pt": 446.0, "height_pt": 595.0, "dpi": 250},
}

_WIN_DRIVE_RE = re.compile(r"^([A-Za-z]):[\\/](.*)$")
_WSL_MNT_RE = re.compile(r"^/mnt/([a-zA-Z])/(.*)$")


def resolve_path(raw_path: str) -> Path:
    """Resolve Windows or POSIX paths transparently in WSL/Linux and Windows."""
    cleaned = raw_path.strip().strip('"').strip("'")
    if os.name != "nt":
        match = _WIN_DRIVE_RE.match(cleaned)
        if match:
            drive = match.group(1).lower()
            rest = match.group(2).replace("\\", "/")
            return Path(f"/mnt/{drive}/{rest}")
    return Path(cleaned).expanduser()


def display_path(path: Path) -> str:
    """Format a Path cleanly, converting /mnt/<drive>/... back to Windows format when running in WSL."""
    text = str(path)
    if os.name != "nt":
        match = _WSL_MNT_RE.match(text)
        if match:
            drive = match.group(1).upper()
            rest = match.group(2).replace("/", "\\")
            return f"{drive}:\\{rest}"
    return text


def parse_page_range(page_range: str | None, total_pages: int) -> list[int]:
    """Parse 1-based page range string (e.g. '1-45' or '1-5,10,12-14') into sorted 0-based indices."""
    if total_pages <= 0:
        return []
    if not page_range or not page_range.strip():
        return list(range(total_pages))

    indices: set[int] = set()
    for part in page_range.split(","):
        token = part.strip()
        if not token:
            continue
        if "-" in token:
            bounds = token.split("-", 1)
            start = max(1, int(bounds[0].strip()))
            end = min(total_pages, int(bounds[1].strip()))
            if start > end:
                raise ValueError(f"Invalid page range segment: '{token}'")
            indices.update(range(start - 1, end))
        else:
            page_num = int(token)
            if not 1 <= page_num <= total_pages:
                raise ValueError(
                    f"Page {page_num} out of range (document has {total_pages} pages)."
                )
            indices.add(page_num - 1)
    return sorted(indices)


class QualityMetrics(BaseModel):
    avg_chars_per_page: float
    image_coverage_ratio: float
    garbage_char_ratio: float
    skew_angle_deg: float
    has_dark_borders: bool


class ContentDensity(BaseModel):
    math_level: DensityLevel
    math_font_ratio: float
    math_symbol_density: float
    vector_drawing_density: float
    tables_detected: bool
    diagrams_detected: bool


class StyleSummary(BaseModel):
    font_name: str
    font_size: float
    is_bold: bool
    is_italic: bool
    char_share: float


class PDFProfile(BaseModel):
    file_name: str
    total_pages: int
    sampled_pages: list[int]
    document_type: DocumentType
    layout_type: LayoutType
    quality_metrics: QualityMetrics
    content_density: ContentDensity
    body_style: StyleSummary | None = None
    heading_styles: list[StyleSummary] = Field(default_factory=list)
    running_header_count: int = 0
    recommended_strategy: StrategyType
    estimated_tokens_saved: str


class SampleContentResult(BaseModel):
    file_name: str
    start_page: int
    end_page: int
    used_ocr: bool
    truncated: bool
    total_chars_returned: int
    content: str


class ChapterEntry(BaseModel):
    title: str
    level: int
    start_page: int
    end_page: int


class TocResult(BaseModel):
    file_name: str
    total_pages: int
    source: Literal["native_bookmarks", "heading_frequency", "fallback_chunks"]
    chapters: list[ChapterEntry]


class ConvertOptions(BaseModel):
    deskew: bool = True
    remove_dark_borders: bool = True
    split_two_page_spread: bool = True
    enhance_contrast: bool = True
    hybrid_math_epub: bool = False


class ConversionResult(BaseModel):
    status: Literal["success", "error"]
    strategy: StrategyType
    kindle_profile: KindleProfile
    output_path: str
    file_size_mb: float
    pages_processed: int
    output_pages_or_chapters: int
    notes: str = ""
