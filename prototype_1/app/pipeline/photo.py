"""Photo -> straightened page. Pure functions, no database.

Order: photo -> EXIF rotation -> find the paper -> straighten and crop -> turn
-> scale down. Corners are fractions of the EXIF-rotated photo, in the order
top-left, top-right, bottom-right, bottom-left. `turn` (0/90/180/270 clockwise)
is applied to the straightened page, so turning never moves the corners.
"""

from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError
from pillow_heif import register_heif_opener

register_heif_opener()  # iPhone photos

FORMATS = {"JPEG", "MPO", "PNG", "WEBP", "HEIF"}
MAX_PIXELS = 130_000_000  # 108 MP phones pass
WORK_SIDE = 4000  # px, long side of the photo in memory
PAGE_SIDE = 2000  # px, long side of the straightened page (also what the AI gets)
DETECT_SIDE = 800
OUTSIDE = 0.05  # a corner may lie this far outside the photo (folded or cut-off corner)
MARGIN = 0.006  # kept around the paper, as a share of the photo's long side
FULL = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]

Image.MAX_IMAGE_PIXELS = MAX_PIXELS


class PhotoError(ValueError):
    """Shown to the user."""


# ── reading and writing ────────────────────────────────────────────────

def check_file(path: Path) -> None:
    """Refuse what is not a usable photo; reads only the file's header."""
    try:
        with Image.open(path) as im:
            fmt, (w, h) = im.format, im.size
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError, Image.DecompressionBombError) as e:
        raise PhotoError("this is not a photo the app can read") from e
    if fmt not in FORMATS:
        raise PhotoError(f"{fmt} files are not supported; use JPEG, PNG, WebP or HEIC")
    if w * h > MAX_PIXELS:
        raise PhotoError("the photo has too many pixels")
    if min(w, h) < 200:
        raise PhotoError("the photo is too small to read")


def load(path: Path) -> np.ndarray:
    """BGR pixels, turned upright by EXIF, long side at most WORK_SIDE."""
    try:
        with Image.open(path) as im:
            im.draft("RGB", (WORK_SIDE, WORK_SIDE))  # huge JPEGs are decoded at reduced size
            im = ImageOps.exif_transpose(im)
            if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
                im = im.convert("RGBA")
                im = Image.alpha_composite(Image.new("RGBA", im.size, "white"), im)
            im = im.convert("RGB")
            im.thumbnail((WORK_SIDE, WORK_SIDE), Image.Resampling.LANCZOS)
            return cv2.cvtColor(np.asarray(im), cv2.COLOR_RGB2BGR)
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as e:
        raise PhotoError("the photo is damaged and cannot be read") from e


def shrink(img: np.ndarray, side: int) -> np.ndarray:
    s = side / max(img.shape[:2])
    return img if s >= 1 else cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)


def write_jpeg(path: Path, img: np.ndarray, quality: int = 88) -> None:
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise RuntimeError("JPEG encoding failed")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    buf.tofile(str(tmp))
    tmp.replace(path)


# ── finding the paper ──────────────────────────────────────────────────

@dataclass
class Outline:
    corners: list  # FULL when no paper was found
    problems: list[str] = field(default_factory=list)  # empty = looks good


def _cross(p, q, r, s):
    """Where the line p-q meets the line r-s, or None if (nearly) parallel."""
    d1, d2 = q - p, s - r
    det = d1[0] * d2[1] - d1[1] * d2[0]
    if abs(det) < 1e-3 * np.linalg.norm(d1) * np.linalg.norm(d2):
        return None
    return p + d1 * (((r - p)[0] * d2[1] - (r - p)[1] * d2[0]) / det)


def enclosing_quad(hull: np.ndarray) -> np.ndarray | None:
    """The 4-sided shape around a convex outline that adds the least area.

    Repeatedly drops the side whose neighbours, extended until they meet, add
    the smallest triangle. So nothing on the paper is cut off, and a folded
    corner becomes the corner the sheet would have had.
    """
    pts = [p.astype(float) for p in hull.reshape(-1, 2)]
    while len(pts) > 4:
        n, best = len(pts), None
        for i in range(n):  # drop side i -> i+1
            a, b, c, d = pts[i - 1], pts[i], pts[(i + 1) % n], pts[(i + 2) % n]
            x = _cross(a, b, d, c)
            if x is None or np.dot(x - b, b - a) < 0 or np.dot(x - c, c - d) < 0:
                continue  # the neighbours meet on the wrong side
            area = abs((b - x)[0] * (c - x)[1] - (b - x)[1] * (c - x)[0]) / 2
            if best is None or area < best[0]:
                best = (area, i, x)
        if best is None:
            return None
        _, i, x = best
        j = (i + 1) % n
        pts[i] = x
        del pts[j]
    return np.array(pts) if len(pts) == 4 else None


def order(quad: np.ndarray) -> np.ndarray:
    """Clockwise on screen, starting at the top-left."""
    c = quad.mean(0)
    q = quad[np.argsort(np.arctan2(quad[:, 1] - c[1], quad[:, 0] - c[0]))]
    return np.roll(q, -int(np.argmin(q.sum(1))), axis=0)


def _masks(small: np.ndarray):
    """Guesses at which pixels are paper."""
    blur = cv2.GaussianBlur(small, (5, 5), 0)
    # 1. bright and colourless
    hsv = cv2.cvtColor(blur, cv2.COLOR_BGR2HSV)
    for sat in (30, 45, 60, 80):
        for val in (100, 120, 140, 160, 180):
            yield (hsv[..., 1] < sat) & (hsv[..., 2] > val)
    # 2. unlike the background, i.e. the main colours along the photo's edges. Finds paper that a
    #    shadow or warm light has tinted; brightness counts less, because shadows change it.
    lab = cv2.cvtColor(blur, cv2.COLOR_BGR2LAB).astype(np.float32) * np.float32([0.5, 1, 1])
    m = max(4, round(0.03 * max(lab.shape[:2])))
    edge = np.concatenate([a.reshape(-1, 3) for a in (lab[:m], lab[-m:], lab[:, :m], lab[:, -m:])])
    cv2.setRNGSeed(1)  # same photo, same outline
    _, _, colours = cv2.kmeans(edge, 4, None, (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 20, 0.5), 2,
                               cv2.KMEANS_PP_CENTERS)
    away = np.min([np.linalg.norm(lab - c, axis=2) for c in colours], axis=0)
    for t in (10, 14, 18, 24, 30, 38):
        yield away > t


def _candidates(small: np.ndarray):
    """The outline of the largest area in each mask."""
    h, w = small.shape[:2]
    close, open_ = np.ones((15, 15), np.uint8), np.ones((9, 9), np.uint8)
    for mask in _masks(small):
        mask = mask.astype(np.uint8) * 255
        mask = cv2.morphologyEx(cv2.morphologyEx(mask, cv2.MORPH_OPEN, open_), cv2.MORPH_CLOSE, close)
        found, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not found:
            continue
        big = max(found, key=cv2.contourArea)
        hull = cv2.convexHull(big)
        area = cv2.contourArea(hull)
        if not 0.04 * w * h < area:
            continue
        hull = cv2.approxPolyDP(hull, 0.003 * cv2.arcLength(hull, True), True)
        quad = enclosing_quad(cv2.convexHull(hull))
        if quad is None:
            continue
        quad_area = cv2.contourArea(np.float32(quad))
        yield {"quad": quad, "area": area / (w * h), "fill": area / quad_area,
               "solid": cv2.contourArea(big) / area}


def is_screenshot(img: np.ndarray) -> bool:
    """A phone's screen: tall, with rows of one single colour from edge to edge, which no photo of paper has."""
    h, w = img.shape[:2]
    return h >= 1.6 * w and bool((cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).std(axis=1) < 1.5).mean() >= 0.04)


def find_paper(img: np.ndarray) -> Outline:
    if is_screenshot(img):
        return Outline(FULL)
    small = shrink(img, DETECT_SIDE)
    h, w = small.shape[:2]
    cands = list(_candidates(small))
    if not cands:
        return Outline(FULL, ["No paper found"])
    best = max(cands, key=lambda c: c["fill"] * c["solid"] + 0.1 * c["area"])
    quad = order(best["quad"])
    away = quad - quad.mean(0)
    quad = quad + away / np.linalg.norm(away, axis=1, keepdims=True) * MARGIN * 1.4 * max(h, w)
    frac = quad / [w, h]

    problems = []
    if best["area"] > 0.97:
        return Outline(FULL, [])  # a scan or a tight crop: nothing around the paper
    if np.any(frac < 0.004) or np.any(frac > 0.996):
        problems.append("The paper reaches the edge of the photo")
    if best["area"] < 0.12:
        problems.append("The paper is small in the photo")
    if best["fill"] * best["solid"] < 0.93:
        problems.append("The outline is uneven")
    frac = np.clip(frac, -OUTSIDE, 1 + OUTSIDE)
    corners = [[round(float(x), 5), round(float(y), 5)] for x, y in frac]
    if corner_problem(corners):
        return Outline(FULL, ["No clear paper outline"])
    return Outline(corners, problems)


def corner_problem(corners) -> str | None:
    """Why these corners cannot be used, or None."""
    try:
        c = np.array(corners, dtype=float)
    except (TypeError, ValueError):
        return "The corners are not valid."
    if c.shape != (4, 2) or not np.isfinite(c).all():
        return "The corners are not valid."
    if (c < -OUTSIDE - 1e-6).any() or (c > 1 + OUTSIDE + 1e-6).any():
        return "A corner is too far outside the photo."
    e = np.roll(c, -1, axis=0) - c
    f = np.roll(e, -1, axis=0)
    if not (e[:, 0] * f[:, 1] - e[:, 1] * f[:, 0] > 1e-5).all():  # clockwise and convex
        return "The corners cross each other. Keep them in the order of the page's own corners."
    if cv2.contourArea(np.float32(c)) < 0.01:
        return "The selected area is too small."
    return None


# ── straightening ──────────────────────────────────────────────────────

def straighten(img: np.ndarray, corners: list, turn: int = 0) -> np.ndarray:
    """The page cut out along its corners, in its own proportions, long side at most PAGE_SIDE."""
    h, w = img.shape[:2]
    if np.allclose(corners, FULL, atol=1e-3):
        page = shrink(img, PAGE_SIDE)
    else:
        src = np.float32(np.array(corners, float) * [w, h])
        side = np.linalg.norm(np.roll(src, -1, axis=0) - src, axis=1)
        pw, ph = (side[0] + side[2]) / 2, (side[1] + side[3]) / 2
        s = min(1.0, PAGE_SIDE / max(pw, ph))
        # shrink first: warpPerspective does not average pixels, which would roughen small text
        if s < 0.75:
            img = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
            src *= np.float32([img.shape[1] / w, img.shape[0] / h])
        size = max(1, round(pw * s)), max(1, round(ph * s))
        dst = np.float32([[0, 0], [size[0], 0], [size[0], size[1]], [0, size[1]]])
        page = cv2.warpPerspective(img, cv2.getPerspectiveTransform(src, dst), size, flags=cv2.INTER_CUBIC,
                                   borderMode=cv2.BORDER_CONSTANT, borderValue=(255, 255, 255))
    codes = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
    return cv2.rotate(page, codes[turn % 360]) if turn % 360 else page
