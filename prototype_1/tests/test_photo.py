"""Outline detection and straightening, on drawn photos and on the real samples (when present)."""

from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from app.pipeline import photo

SAMPLES = sorted((Path(__file__).resolve().parents[2] / "_data").glob("*.jpg"))


def scene(quad, size=(1500, 2000), paper=(235, 238, 240), desk=(40, 60, 90)):
    img = np.full((size[1], size[0], 3), desk, np.uint8)
    cv2.fillPoly(img, [np.int32(quad)], paper)
    return img


def dist(corners, quad, size=(1500, 2000)):
    return np.abs(np.array(corners) * size - quad).max()


def test_finds_a_tilted_sheet():
    quad = [[300, 250], [1200, 330], [1150, 1700], [240, 1600]]
    o = photo.find_paper(scene(quad))
    assert not o.problems and dist(o.corners, quad) < 30


def test_folded_corner_is_completed():
    quad = np.array([[300, 300], [1200, 300], [1200, 1700], [300, 1700]])
    cut = [[550, 300], [1200, 300], [1200, 1700], [300, 1700], [300, 600]]
    o = photo.find_paper(scene(cut))
    assert dist(o.corners, quad) < 30


def test_grey_lid_is_not_paper():
    """The old detector's failure: a white sheet on a mid-grey surface as wide as the photo."""
    img = scene([[0, 500], [1500, 500], [1500, 1500], [0, 1500]], paper=(95, 95, 95), desk=(20, 40, 60))
    quad = [[250, 700], [1250, 700], [1250, 1300], [250, 1300]]
    cv2.fillPoly(img, [np.int32(quad)], (240, 240, 240))
    assert dist(photo.find_paper(img).corners, quad) < 30


def test_paper_beyond_the_edge_is_flagged():
    assert photo.find_paper(scene([[-50, 300], [1200, 300], [1200, 1700], [-50, 1700]])).problems


def test_no_paper():
    o = photo.find_paper(scene([[0, 0], [1, 0], [1, 1]]))
    assert o.corners == photo.FULL and o.problems


def test_straighten_keeps_proportions_and_turns():
    img = scene([[300, 300], [900, 300], [900, 1500], [300, 1500]])
    c = [[.2, .15], [.6, .15], [.6, .75], [.2, .75]]
    assert photo.straighten(img, c).shape[:2] == (1200, 600)
    assert photo.straighten(img, c, 90).shape[:2] == (600, 1200)
    assert photo.straighten(img, c).mean() > 230
    assert max(photo.straighten(cv2.resize(img, (3000, 4000)), c).shape) == photo.PAGE_SIDE


@pytest.mark.parametrize("bad", [
    None, "x", [], [[0, 0]] * 4, [[0, 0], [1, 1], [1, 0], [0, 1]], [[0, 0], [0, 1], [1, 1], [1, 0]],
    [[0, 0], [2, 0], [1, 1], [0, 1]], [[0, 0], [float("nan"), 0], [1, 1], [0, 1]], [[0, 0], [.01, 0], [.01, .01], [0, .01]]])
def test_unusable_corners(bad):
    assert photo.corner_problem(bad)


def test_exif_rotation(tmp_path):
    im = Image.new("RGB", (400, 300), "white")
    exif = im.getexif()
    exif[274] = 6
    im.save(tmp_path / "a.jpg", exif=exif)
    assert photo.load(tmp_path / "a.jpg").shape[:2] == (400, 300)


def test_heic_and_transparent_png(tmp_path):
    Image.new("RGB", (400, 300), "white").save(tmp_path / "a.heic")
    Image.new("RGBA", (400, 300), (0, 0, 0, 0)).save(tmp_path / "a.png")
    for n in ("a.heic", "a.png"):
        photo.check_file(tmp_path / n)
        assert photo.load(tmp_path / n).min() > 240


# Corners of the sheets read off by eye (fractions). Tops lies under a folded sheet: only flagged.
EXPECTED = {
    "20261230_215440": [[.086, .237], [.868, .240], [.875, .656], [.086, .660]],
    "20261230_215527": [[.157, .044], [.875, .049], [.890, .816], [.155, .808]],
    "20261230_215549": [[.086, .029], [.889, .036], [.883, .889], [.075, .877]],
}


@pytest.mark.skipif(not SAMPLES, reason="no sample photos")
@pytest.mark.parametrize("path", SAMPLES, ids=lambda p: p.stem)
def test_samples(path):
    o = photo.find_paper(photo.load(path))
    assert bool(o.problems) == (path.stem == "20261230_215519")
    if path.stem in EXPECTED:
        assert np.abs(np.array(o.corners) - EXPECTED[path.stem]).max() < 0.02


def test_screenshot_is_not_cut():
    """A white card on a grey page looks like paper on a desk."""
    img = np.full((1800, 850, 3), 90, np.uint8)
    cv2.rectangle(img, (60, 300), (790, 1500), (255, 255, 255), -1)
    assert photo.find_paper(img).corners == photo.FULL and not photo.find_paper(img).problems
    noisy = np.clip(img + np.random.default_rng(1).normal(0, 3, img.shape), 0, 255).astype(np.uint8)
    assert photo.find_paper(noisy).corners != photo.FULL  # the same as a photo


def test_paper_half_in_shadow():
    """Warm light on one half, a blue shadow on the other, on brown wood."""
    quad = [[400, 250], [1050, 270], [1020, 1650], [340, 1640]]
    img = scene(quad, paper=(190, 215, 230), desk=(60, 95, 130))
    shadow = np.zeros(img.shape[:2], np.uint8)
    cv2.rectangle(shadow, (0, 950), (700, 2000), 1, -1)
    paper = (img == (190, 215, 230)).all(2)
    img[(shadow == 1) & paper] = (170, 130, 95)
    img[(shadow == 1) & ~paper] = (35, 45, 55)
    assert dist(photo.find_paper(img).corners, quad) < 30
