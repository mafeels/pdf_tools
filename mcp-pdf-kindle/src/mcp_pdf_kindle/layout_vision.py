"""OpenCV/NumPy computer vision pipeline for scanned books and layout analysis."""

from __future__ import annotations

import cv2
import numpy as np


def _to_gray(img: np.ndarray) -> np.ndarray:
    if img.ndim == 2:
        return img
    return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)


def detect_dark_borders(img: np.ndarray) -> bool:
    """Return True if outer perimeter strips are predominantly dark (scanner borders)."""
    gray = _to_gray(img)
    h, w = gray.shape
    if h < 40 or w < 40:
        return False

    band_h = max(4, int(h * 0.03))
    band_w = max(4, int(w * 0.03))

    strips = [
        gray[:band_h, :],
        gray[-band_h:, :],
        gray[:, :band_w],
        gray[:, -band_w:],
    ]
    dark_ratios = [float(np.mean(strip < 80)) for strip in strips]
    return max(dark_ratios) > 0.55


def remove_dark_borders(img: np.ndarray) -> np.ndarray:
    """Crop outer dark scanner borders by finding the largest bright paper contour."""
    gray = _to_gray(img)
    h, w = gray.shape
    if h < 40 or w < 40:
        return img

    # Bright paper mask
    _, bright = cv2.threshold(gray, 110, 255, cv2.THRESH_BINARY)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7))
    bright = cv2.morphologyEx(bright, cv2.MORPH_CLOSE, kernel)

    contours, _ = cv2.findContours(bright, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return img

    largest = max(contours, key=cv2.contourArea)
    area_ratio = cv2.contourArea(largest) / float(h * w)
    if area_ratio < 0.35:
        return img

    x, y, cw, ch = cv2.boundingRect(largest)
    # Only crop if it actually trims meaningful border noise
    if x == 0 and y == 0 and cw == w and ch == h:
        return img
    return img[y : y + ch, x : x + cw]


def estimate_skew_angle(img: np.ndarray) -> float:
    """Estimate document skew angle in degrees using Hough line transform."""
    gray = _to_gray(img)
    h, w = gray.shape
    if h < 50 or w < 50:
        return 0.0

    # Downscale very large pages for speed and cleaner line detection
    scale = 1.0
    if max(h, w) > 1600:
        scale = 1600.0 / float(max(h, w))
        gray = cv2.resize(gray, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)

    blurred = cv2.GaussianBlur(gray, (3, 3), 0)
    edges = cv2.Canny(blurred, 50, 150, apertureSize=3)
    min_len = max(40, int(gray.shape[1] * 0.12))
    lines = cv2.HoughLinesP(
        edges,
        rho=1,
        theta=np.pi / 180.0,
        threshold=60,
        minLineLength=min_len,
        maxLineGap=20,
    )

    angles: list[float] = []
    if lines is not None:
        for x1, y1, x2, y2 in np.asarray(lines).reshape(-1, 4):
            dx = float(x2 - x1)
            dy = float(y2 - y1)
            if abs(dx) < 1e-3:
                continue
            angle = float(np.degrees(np.arctan2(dy, dx)))
            if -10.0 <= angle <= 10.0:
                angles.append(angle)

    if not angles:
        return 0.0
    return round(float(np.median(angles)), 2)


def deskew_image(img: np.ndarray, angle_deg: float | None = None) -> tuple[np.ndarray, float]:
    """Rotate image to correct skew if |angle| is within [0.2, 5.0] degrees."""
    angle = estimate_skew_angle(img) if angle_deg is None else angle_deg
    if not (0.2 <= abs(angle) <= 5.0):
        return img, angle

    h, w = img.shape[:2]
    center = (w / 2.0, h / 2.0)
    matrix = cv2.getRotationMatrix2D(center, angle, 1.0)
    border_val = (255, 255, 255) if img.ndim == 3 else 255
    rotated = cv2.warpAffine(
        img,
        matrix,
        (w, h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=border_val,
    )
    return rotated, angle


def find_central_valley_x(img: np.ndarray) -> int | None:
    """Find the vertical gutter valley X coordinate in the central 40%-60% band."""
    gray = _to_gray(img)
    h, w = gray.shape
    if w < 100 or h < 50:
        return None

    # Dark content mask (ignoring extreme outer margins)
    y0, y1 = int(h * 0.08), int(h * 0.92)
    roi = gray[y0:y1, :]
    _, dark_mask = cv2.threshold(roi, 190, 1, cv2.THRESH_BINARY_INV)
    col_projection = np.sum(dark_mask, axis=0).astype(np.float64)

    # Smooth projection to ignore 1px noise
    win = max(5, int(w * 0.015))
    kernel = np.ones(win, dtype=np.float64) / win
    smooth = np.convolve(col_projection, kernel, mode="same")

    left_bound = int(w * 0.40)
    right_bound = int(w * 0.60)
    if right_bound <= left_bound:
        return None

    central_slice = smooth[left_bound:right_bound]
    min_idx = int(np.argmin(central_slice))
    split_x = left_bound + min_idx
    valley_val = float(central_slice[min_idx])

    left_avg = float(np.mean(smooth[int(w * 0.10) : left_bound])) if left_bound > int(w * 0.10) else 0.0
    right_avg = float(np.mean(smooth[right_bound : int(w * 0.90)])) if int(w * 0.90) > right_bound else 0.0
    side_avg = max(left_avg, right_avg)

    # Confirm it is a true valley relative to surrounding text columns
    if side_avg > 0 and valley_val <= side_avg * 0.45:
        return split_x
    return None


def split_two_page_spread(img: np.ndarray, safety_margin_px: int = 12) -> list[np.ndarray]:
    """Split a two-page scanned spread into left and right pages when aspect ratio > 1.25."""
    h, w = img.shape[:2]
    aspect_ratio = w / float(max(1, h))
    if aspect_ratio <= 1.25:
        return [img]

    split_x = find_central_valley_x(img)
    if split_x is None:
        return [img]

    left_end = min(w, split_x + safety_margin_px)
    right_start = max(0, split_x - safety_margin_px)
    if left_end < int(w * 0.25) or (w - right_start) < int(w * 0.25):
        return [img]

    return [img[:, :left_end], img[:, right_start:]]


def smart_crop(img: np.ndarray, margin_ratio: float = 0.03) -> np.ndarray:
    """Crop excess whitespace around content while keeping a uniform margin (default 3%)."""
    gray = _to_gray(img)
    h, w = gray.shape
    if h < 40 or w < 40:
        return img

    # Ignore 1% outer edge artifacts
    _, content = cv2.threshold(gray, 225, 255, cv2.THRESH_BINARY_INV)
    # Remove isolated 1-2px speckles
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
    content = cv2.morphologyEx(content, cv2.MORPH_OPEN, kernel)

    coords = cv2.findNonZero(content)
    if coords is None:
        return img

    x, y, cw, ch = cv2.boundingRect(coords)
    pad_x = max(4, int(cw * margin_ratio))
    pad_y = max(4, int(ch * margin_ratio))

    x0 = max(0, x - pad_x)
    y0 = max(0, y - pad_y)
    x1 = min(w, x + cw + pad_x)
    y1 = min(h, y + ch + pad_y)
    return img[y0:y1, x0:x1]


def enhance_contrast(img: np.ndarray) -> np.ndarray:
    """Normalize uneven scanner background shadows and sharpen small math symbols."""
    gray = _to_gray(img)
    # Estimate smooth background illumination
    bg_kernel = max(25, (min(gray.shape[:2]) // 20) | 1)
    background = cv2.GaussianBlur(gray, (bg_kernel, bg_kernel), 0)
    # Normalize: foreground / background * 255
    normalized = cv2.divide(gray, np.maximum(background, 1), scale=255.0)
    normalized = np.clip(normalized, 0, 255).astype(np.uint8)

    # Gentle contrast stretch keeping subscripts/superscripts crisp
    clahe = cv2.createCLAHE(clipLimit=1.5, tileGridSize=(8, 8))
    enhanced = clahe.apply(normalized)
    # Push light paper towards pure white while preserving anti-aliased strokes
    enhanced = np.where(enhanced > 215, 255, enhanced).astype(np.uint8)
    return enhanced
