"""Deterministic composition: sizes, legibility (measured contrast), accent extraction."""

from __future__ import annotations

import io

import pytest
from PIL import Image

from app.core.models import AspectRatio, CreativeCopy
from app.services.composer import compose_ad, contrast_ratio, extract_accent, select_chips, text_width, _font, EYEBROW_FONT
from tests.conftest import PRODUCT_PNG


def scene(color, size=(1024, 1280)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def noisy_scene() -> bytes:
    """Worst case for legibility: high-frequency black/white stripes behind the copy."""
    img = Image.new("RGB", (1024, 1280), "white")
    for x in range(0, 1024, 8):
        for y in range(0, 1280):
            if (x // 8) % 2 == 0:
                img.putpixel((x, y), (0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


COPY = CreativeCopy(
    headline="Lock it. Loop it. Go.",
    supporting_text="Cold drinks for commutes, workouts and days outside.",
    cta="Explore ROAM",
    visual_direction="Outdoor",
    scene_description="Trail",
)


@pytest.mark.parametrize("bg", [(250, 250, 250), (10, 12, 14), (120, 130, 110)])
def test_text_contrast_meets_wcag_aa_on_any_background(bg):
    png, report = compose_ad(scene(bg), COPY, AspectRatio.portrait, (60, 90, 60))
    assert report.headline_contrast >= 4.5
    assert report.body_contrast >= 4.5
    assert report.cta_contrast >= 4.5
    assert Image.open(io.BytesIO(png)).size == (1080, 1350)


def test_busy_background_gets_a_scrim():
    _, report = compose_ad(noisy_scene(), COPY, AspectRatio.portrait, (60, 90, 60))
    assert report.scrim_opacity > 0
    assert min(report.headline_contrast, report.body_contrast) >= 4.5


@pytest.mark.parametrize("style", ["bold_sans", "heavy_display", "elegant_serif"])
@pytest.mark.parametrize("ratio", list(AspectRatio))
def test_long_copy_fits_every_format_and_typeface(style, ratio):
    copy = COPY.model_copy(update={
        "typeface_style": style,
        "headline": "Built for early starts and long trails ahead",
        "supporting_text": "Cold drinks for commutes, workouts and days outside, with a carry loop and a lid that locks.",
    })
    png, report = compose_ad(scene((200, 200, 190)), copy, ratio, (60, 90, 60))
    w, _ = report.width, report.height
    for box in report.boxes.values():
        assert box[0] >= 0 and box[2] <= w


def test_accent_is_taken_from_the_product():
    accent = extract_accent(PRODUCT_PNG)
    r, g, b = accent
    assert g > r and g > b  # synthetic product is green


def test_cta_label_contrast_helper():
    assert contrast_ratio((0, 0, 0), (255, 255, 255)) == pytest.approx(21, rel=1e-3)


def test_every_text_role_including_chips_and_eyebrow_is_legible():
    _, report = compose_ad(noisy_scene(), COPY, AspectRatio.portrait, (60, 90, 60),
                           eyebrow="ROAM Lock 750", chips=["Locking lid"])
    assert set(report.contrasts) >= {"eyebrow", "headline", "supporting_text", "cta", "chips"}
    assert min(report.contrasts.values()) >= 4.5


def test_busy_top_moves_the_copy_to_the_bottom():
    img = Image.open(io.BytesIO(noisy_scene())).convert("RGB")
    img.paste((200, 200, 195), (0, 640, 1024, 1280))  # calm lower half, busy upper half
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    _, report = compose_ad(buf.getvalue(), COPY, AspectRatio.portrait, (60, 90, 60))
    assert report.layout == "bottom"


def test_copy_keeps_to_a_calm_left_column_beside_the_product():
    img = Image.new("RGB", (1024, 1280), (225, 222, 215))
    stripes = Image.open(io.BytesIO(noisy_scene())).convert("RGB").crop((0, 0, 420, 1280))
    img.paste(stripes, (604, 0))  # 'product' detail on the right ~40%
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    _, report = compose_ad(buf.getvalue(), COPY, AspectRatio.portrait, (60, 90, 60))
    assert report.column < 0.98
    assert report.boxes["headline"][2] <= report.width * report.column + 2


def test_chips_are_verbatim_benefits_not_already_in_the_copy():
    benefits = ["Locking lid", "Carry loop", "Up to 12 hours cold for long commutes and weekend trails"]
    chips = select_chips(benefits, "Lock it. Loop it. Go. With a carry loop for trails.")
    assert chips == ["Locking lid"]  # 'Carry loop' already said; the long one does not fit a chip
    assert all(c in benefits for c in chips)


def test_positive_tracking_keeps_word_spaces():
    font = _font(EYEBROW_FONT, 24)
    assert text_width(font, "ROAM LOCK", 4.0) > text_width(font, "ROAMLOCK", 4.0) + font.getlength(" ")


def test_demo_label_is_reported():
    _, report = compose_ad(scene((200, 200, 190)), COPY, AspectRatio.square, (60, 90, 60), demo_label=True)
    assert report.demo_label is True


def test_long_eyebrow_stays_single_line_within_canvas():
    long_name = "Ultra Insulated Expedition Titanium Vacuum Tumbler Pro 750ml Edition"
    _, report = compose_ad(scene((230, 228, 222)), COPY, AspectRatio.portrait, (60, 90, 60), eyebrow=long_name)
    assert report.boxes["eyebrow"][2] <= report.width
    assert report.boxes["eyebrow"][3] < report.boxes["headline"][1]
