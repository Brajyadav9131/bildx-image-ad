"""Deterministic ad composition (Pillow) - layout engine v2.

The image model paints the scene; this module designs the ad on top of it.
Typography in code (not in the image model) gives exact, validated wording and
*measured* legibility. Design system:

- Content-aware layout: the scene is analysed (edge density) and the copy goes
  where the photo is calmest - an editorial top stack, or a bottom stack.
- Type scale: tracked uppercase eyebrow (product name) -> large display headline
  with negative tracking, tight leading and balanced line breaks -> supporting
  line -> CTA pill with an arrow.
- Benefit chips: frosted pills containing *verbatim* benefits from the brief
  (grounded by construction).
- Legibility: a smooth eased scrim is strengthened until every text line clears
  WCAG 4.5:1 against the worst 2 % of pixels behind it; chips and CTA are checked too.
- Finish: 2x supersampled type and shapes (smooth edges), subtle film grain,
  soft CTA shadow.
"""

from __future__ import annotations

import colorsys
import io
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps

from app.core.models import AspectRatio, CreativeCopy
from app.prompts.image_scene import COPY_ZONE_FRACTION

FONT_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"
SS = 2  # supersampling factor for type and shapes

# style -> (font file, tracking in em, leading)
HEADLINE_FONTS = {
    "bold_sans": ("InterTight-800.ttf", -0.035, 0.95),
    "heavy_display": ("BricolageGrotesque-800.ttf", -0.03, 0.93),
    "elegant_serif": ("InstrumentSerif-400.ttf", -0.01, 1.0),
}
BODY_FONT = "Inter-500.ttf"
EYEBROW_FONT = "Inter-700.ttf"
CHIP_FONT = "Inter-600.ttf"
CTA_FONT = "InterTight-700.ttf"

OUTPUT_SIZE = {
    AspectRatio.portrait: (1080, 1350),
    AspectRatio.square: (1080, 1080),
    AspectRatio.story: (1080, 1920),
}
MIN_CONTRAST = 4.5
DARK_INK = (14, 14, 12)
LIGHT_INK = (255, 255, 255)


# --------------------------------------------------------------------- colour
def _linear(c: float) -> float:
    c = c / 255
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def luminance(rgb: tuple[int, ...]) -> float:
    r, g, b = rgb[:3]
    return 0.2126 * _linear(r) + 0.7152 * _linear(g) + 0.0722 * _linear(b)


def contrast_ratio(a: tuple[int, ...], b: tuple[int, ...]) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def extract_accent(image_bytes: bytes) -> tuple[int, int, int]:
    """Most prominent mid-tone colour of the product photo (centre-weighted)."""
    with Image.open(io.BytesIO(image_bytes)) as src:
        img = ImageOps.exif_transpose(src).convert("RGB")
    w, h = img.size
    img = img.crop((int(w * 0.2), int(h * 0.1), int(w * 0.8), int(h * 0.9))).resize((48, 48))
    buckets: dict[int, list[tuple[float, float, float]]] = {}
    pixels = list(img.getdata())
    for r, g, b in pixels:
        hh, ll, ss = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
        # Mid-tones only: excludes bright studio backdrops and black lids/shadows,
        # and keeps muted product colours (e.g. sage green, s~0.1) in play.
        if ss > 0.06 and 0.15 < ll < 0.72:
            buckets.setdefault(int(hh * 12) % 12, []).append((hh, ll, ss))
    best = max(buckets.values(), key=len) if buckets else []
    if len(best) < len(pixels) * 0.05:  # essentially a neutral (black/white/grey) product
        return (24, 24, 24)
    hh = sum(p[0] for p in best) / len(best)
    ss = sum(p[2] for p in best) / len(best)
    r, g, b = colorsys.hls_to_rgb(hh, 0.34, min(0.5, max(0.28, ss * 2)))
    return (int(r * 255), int(g * 255), int(b * 255))


def _hex(rgb) -> str:
    return "#{:02x}{:02x}{:02x}".format(*rgb[:3])


# ----------------------------------------------------------------------- type
_FONT_CACHE: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}


def _font(name: str, size: int) -> ImageFont.FreeTypeFont:
    key = (name, size)
    if key not in _FONT_CACHE:
        _FONT_CACHE[key] = ImageFont.truetype(str(FONT_DIR / name), size)
    return _FONT_CACHE[key]


def _gaps_before(text: str, i: int, tracking: float = -1.0) -> int:
    """Letter-spacing gaps before index i. Negative (tight) tracking skips gaps that touch a
    space so display words never collapse into each other; positive tracking spaces
    everything, as CSS letter-spacing does."""
    if tracking > 0:
        return min(i, len(text) - 1)
    return sum(1 for j in range(1, i + 1) if text[j - 1] != " " and j < len(text) and text[j] != " ")


def _extra_space_before(text: str, i: int, tracking: float) -> float:
    """Extra gap per space character when positive tracking is used, so word boundaries stay clear."""
    if tracking <= 0:
        return 0.0
    return text[:i].count(" ") * tracking * 1.6


def text_width(font: ImageFont.FreeTypeFont, text: str, tracking: float) -> float:
    return (
        font.getlength(text)
        + tracking * _gaps_before(text, len(text) - 1, tracking)
        + _extra_space_before(text, len(text), tracking)
    )


def draw_tracked(draw: ImageDraw.ImageDraw, x: float, baseline: float, text: str,
                 font: ImageFont.FreeTypeFont, fill, tracking: float) -> None:
    """Draw text on a baseline with letter-spacing; prefix widths keep the font's kerning,
    and word spaces stay wider than letter gaps for both negative and positive tracking."""
    if abs(tracking) < 0.01:
        draw.text((x, baseline), text, font=font, fill=fill, anchor="ls")
        return
    for i, ch in enumerate(text):
        if ch != " ":
            dx = (
                font.getlength(text[:i])
                + _gaps_before(text, i, tracking) * tracking
                + _extra_space_before(text, i, tracking)
            )
            draw.text((x + dx, baseline), ch, font=font, fill=fill, anchor="ls")


def cap_height(font: ImageFont.FreeTypeFont) -> int:
    return -font.getbbox("H", anchor="ls")[1]


def _balanced(words: list[str], width_of, max_width: float, max_lines: int) -> list[str] | None:
    """Best line breaks for short text: every split is tried, ragged right minimised, orphans avoided."""
    n = len(words)
    best, best_score = None, float("inf")
    has_punct = any(w[-1] in ".,;:!?—" for w in words[:-1])
    for cuts in range(1 << max(0, n - 1)):
        lines, current = [], [words[0]]
        for i in range(1, n):
            if cuts >> (i - 1) & 1:
                lines.append(" ".join(current))
                current = [words[i]]
            else:
                current.append(words[i])
        lines.append(" ".join(current))
        if len(lines) > max_lines:
            continue
        widths = [width_of(line) for line in lines]
        if max(widths) > max_width:
            continue
        longest = max(widths)
        unit = (0.25 * max_width) ** 2
        score = sum((longest - w) ** 2 for w in widths) + len(lines) * 0.5 * unit
        for line in lines[:-1]:
            # Break at phrase boundaries ("Lock it. / Loop it. / Go."), never mid-phrase when avoidable.
            score += -1.5 * unit if line[-1] in ".,;:!?—" else (2.0 * unit if has_punct else 0)
        if len(lines) > 1 and len(lines[-1].split()) == 1 and len(words) > 3 and not has_punct:
            score += 2 * unit  # single-word orphan
        if score < best_score:
            best, best_score = lines, score
    return best


def _greedy(words: list[str], width_of, max_width: float) -> list[str]:
    lines, current = [], ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if width_of(candidate) <= max_width or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    if len(lines) > 1 and len(lines[-1].split()) == 1:  # pull a word down to avoid an orphan
        prev = lines[-2].split()
        if len(prev) > 2 and width_of(f"{prev[-1]} {lines[-1]}") <= max_width:
            lines[-2], lines[-1] = " ".join(prev[:-1]), f"{prev[-1]} {lines[-1]}"
    return lines


@dataclass
class TextBlock:
    lines: list[str]
    font: ImageFont.FreeTypeFont
    tracking: float
    line_height: float
    cap: int

    @property
    def height(self) -> float:
        """From the cap-top of the first line to the baseline of the last."""
        return self.cap + self.line_height * (len(self.lines) - 1)

    def widths(self) -> list[float]:
        return [text_width(self.font, line, self.tracking) for line in self.lines]


def fit_text(text: str, font_name: str, *, start: int, minimum: int, max_width: float, max_lines: int,
             tracking_em: float, leading: float) -> TextBlock:
    words = text.split()
    if not words:
        font = _font(font_name, minimum)
        return TextBlock([""], font, tracking_em * minimum, minimum * leading, cap_height(font))
    size = start
    while True:
        font = _font(font_name, size)
        tracking = tracking_em * size
        width_of = lambda t, f=font, tr=tracking: text_width(f, t, tr)  # noqa: E731
        lines = _balanced(words, width_of, max_width, max_lines) if len(words) <= 10 else None
        if lines is None and len(words) > 10:
            greedy = _greedy(words, width_of, max_width)
            lines = greedy if len(greedy) <= max_lines else None
        if lines is not None or size <= minimum:
            if lines is None:
                if max_lines == 1:
                    single = " ".join(words)
                    while len(single) > 4 and width_of(single) > max_width:
                        single = single[:-2].rstrip() + "…"
                    lines = [single]
                else:
                    lines = _greedy(words, width_of, max_width)
            return TextBlock(lines, font, tracking, size * leading, cap_height(font))
        size -= max(2, size // 40)


# --------------------------------------------------------------------- layout
@dataclass
class Placed:
    role: str
    block: TextBlock
    x: float
    top: float  # cap-top of first line
    text_offset_x: float = 0.0

    def baselines(self) -> list[float]:
        return [self.top + self.block.cap + i * self.block.line_height for i in range(len(self.block.lines))]

    def line_boxes(self) -> list[tuple[int, int, int, int]]:
        boxes = []
        descent = self.block.font.getmetrics()[1]
        for base, w in zip(self.baselines(), self.block.widths()):
            x0 = int(self.x)
            x1 = int(self.x + self.text_offset_x + w)
            boxes.append((x0, int(base - self.block.cap), x1, int(base + descent * 0.6)))
        return boxes

    @property
    def bottom(self) -> float:
        return self.top + self.block.height


@dataclass
class Pill:
    role: str
    text: str
    box: tuple[float, float, float, float]
    font: ImageFont.FreeTypeFont
    tracking: float = 0.0


@dataclass
class CompositionReport:
    width: int
    height: int
    layout: str
    column: float
    text_color: str
    scrim_opacity: float
    contrasts: dict[str, float]
    accent: str
    headline_font: str
    chips: list[str]
    demo_label: bool
    boxes: dict[str, tuple[int, int, int, int]] = field(default_factory=dict)

    @property
    def headline_contrast(self) -> float:
        return self.contrasts["headline"]

    @property
    def body_contrast(self) -> float:
        return self.contrasts["supporting_text"]

    @property
    def cta_contrast(self) -> float:
        return self.contrasts["cta"]

    def to_dict(self) -> dict:
        return {
            "size": [self.width, self.height],
            "layout": self.layout,
            "copy_column": round(self.column, 2),
            "text_color": self.text_color,
            "scrim_opacity": round(self.scrim_opacity, 2),
            "min_contrast": {k: round(v, 2) for k, v in self.contrasts.items()},
            "accent": self.accent,
            "headline_font": self.headline_font,
            "chips": self.chips,
            "demo_label": self.demo_label,
        }


def _cover(img: Image.Image, size: tuple[int, int]) -> Image.Image:
    return ImageOps.fit(img, size, method=Image.Resampling.LANCZOS, centering=(0.5, 0.5))


def edge_map(img: Image.Image) -> Image.Image:
    """Edge magnitude of a small grayscale copy. Pillow leaves a kernel's 1-px border unfiltered
    (raw brightness), so the border is zeroed instead of being mistaken for detail."""
    gray = img.convert("L").resize((max(8, img.width // 8), max(8, img.height // 8)), Image.Resampling.BOX)
    edges = gray.filter(ImageFilter.FIND_EDGES)
    inner = edges.crop((1, 1, edges.width - 1, edges.height - 1))
    framed = Image.new("L", edges.size, 0)
    framed.paste(inner, (1, 1))
    return framed


def _busyness(edges: Image.Image, box: tuple[int, int, int, int]) -> float:
    region = edges.crop(box)
    hist = region.histogram()
    total = sum(hist) or 1
    return sum(i * c for i, c in enumerate(hist)) / total


def _percentile_contrast(region: Image.Image, ink: tuple[int, int, int]) -> float:
    """Contrast of `ink` vs. the 2nd/98th percentile pixel of `region` (whichever is worse)."""
    gray = region.convert("L")
    hist = gray.histogram()
    total = sum(hist)
    if total == 0:
        return 21.0

    def pct(p: float) -> int:
        acc = 0
        for value, count in enumerate(hist):
            acc += count
            if acc >= total * p:
                return value
        return 255

    lo, hi = pct(0.02), pct(0.98)
    return min(contrast_ratio(ink, (lo, lo, lo)), contrast_ratio(ink, (hi, hi, hi)))


def _smoothstep(e0: float, e1: float, x: float) -> float:
    t = min(1.0, max(0.0, (x - e0) / (e1 - e0)))
    return t * t * (3 - 2 * t)


def _clamp_box(box: tuple[int, int, int, int], width: int, height: int) -> tuple[int, int, int, int]:
    x0 = max(0, min(width - 1, box[0]))
    y0 = max(0, min(height - 1, box[1]))
    x1 = max(x0 + 1, min(width, box[2]))
    y1 = max(y0 + 1, min(height, box[3]))
    return (x0, y0, x1, y1)


def _scrim(base: Image.Image, layout: str, extent: float, ink_is_dark: bool, opacity: float,
           column: float = 1.0) -> Image.Image:
    """Eased gradient from the copy edge (top or bottom). When the copy sits in a calm side column,
    the scrim also fades out horizontally so the product side of the frame is never tinted."""
    w, h = base.size
    tone = (247, 245, 240) if ink_is_dark else (6, 8, 10)
    reach = min(h, extent + h * 0.16)
    e0 = extent * 0.55
    v_bytes = bytes(
        int(255 * opacity * (1 - _smoothstep(e0, reach, y if layout == "top" else h - 1 - y)))
        for y in range(h)
    )
    mask = Image.frombytes("L", (1, h), v_bytes).resize((w, h), Image.Resampling.NEAREST)
    if column < 0.98:
        c0, c1 = column * 0.72, column * 1.08
        h_bytes = bytes(int(255 * (1 - _smoothstep(c0, c1, x / w))) for x in range(w))
        horizontal = Image.frombytes("L", (w, 1), h_bytes).resize((w, h), Image.Resampling.NEAREST)
        mask = ImageChops.multiply(mask, horizontal)
    return Image.composite(Image.new("RGB", (w, h), tone), base, mask)


def calm_column(gray: Image.Image, band: tuple[int, int], strips: int = 12) -> float:
    """Fraction of the width, from the left, that is free of the busy subject within `band` rows."""
    w = gray.width
    values = [_busyness(gray, (int(i * w / strips), band[0], int((i + 1) * w / strips), band[1]))
              for i in range(strips)]
    calm = sorted(values)[len(values) // 4]
    threshold = calm * 2.0 + 3.0
    span = 0
    for v in values:
        if v > threshold:
            break
        span += 1
    return span / strips


def _grain(img: Image.Image, strength: float = 0.28) -> Image.Image:
    noise = Image.effect_noise(img.size, 22).convert("RGB")
    return Image.blend(img, ImageChops.soft_light(img, noise), strength)


def _rounded_mask(size: tuple[int, int], boxes: list[tuple[float, float, float, float]], radius_of) -> Image.Image:
    """Anti-aliased mask: drawn at SS x, downsampled."""
    big = Image.new("L", (size[0] * SS, size[1] * SS), 0)
    d = ImageDraw.Draw(big)
    for box in boxes:
        d.rounded_rectangle([int(v) for v in box], radius=radius_of(box), fill=255)
    return big.resize(size, Image.Resampling.LANCZOS)


def _arrow(draw: ImageDraw.ImageDraw, x: float, cy: float, size: float, fill, width: int) -> None:
    draw.line([(x, cy), (x + size, cy)], fill=fill, width=width)
    head = size * 0.42
    draw.line([(x + size - head, cy - head), (x + size, cy), (x + size - head, cy + head)], fill=fill,
              width=width, joint="curve")


def compose_ad(
    scene_bytes: bytes,
    copy: CreativeCopy,
    aspect_ratio: AspectRatio,
    accent: tuple[int, int, int],
    *,
    eyebrow: str = "",
    chips: list[str] | None = None,
    demo_label: bool = False,
) -> tuple[bytes, CompositionReport]:
    chips = list(chips or [])
    width, height = OUTPUT_SIZE[aspect_ratio]
    W, H = width * SS, height * SS
    with Image.open(io.BytesIO(scene_bytes)) as src:
        base = _cover(ImageOps.exif_transpose(src).convert("RGB"), (width, height))
    gray = edge_map(base)  # analyse the clean photo, before grain is added
    base = _grain(base)

    story = aspect_ratio == AspectRatio.story
    margin = W * 0.075
    pad_top = H * 0.115 if story else margin * 0.95       # story: clear the platform's top UI
    pad_bottom = H * 0.15 if story else margin            # story: clear the reply bar
    # ---------------------------------------------------------- content-aware layout
    # 1) top or bottom stack: whichever band of the photo is calmer;
    # 2) within it, the calm column beside the product: the copy is set in that column
    #    and the scrim fades out before the product, so the product is never tinted.
    zone = COPY_ZONE_FRACTION[aspect_ratio]
    top_band = (0, int(gray.height * (zone + 0.08)))
    bottom_band = (int(gray.height * (0.92 - zone)), gray.height)
    top_busy = _busyness(gray, (0, top_band[0], gray.width, top_band[1]))
    bottom_busy = _busyness(gray, (0, bottom_band[0], gray.width, bottom_band[1]))
    layout = "bottom" if top_busy > bottom_busy * 1.3 else "top"
    # Scan the vertical span the copy stack actually reaches so lower-right products force a calm left column.
    col_band = (
        (0, min(gray.height, int(gray.height * (zone + 0.22))))
        if layout == "top"
        else (max(0, int(gray.height * (0.78 - zone))), gray.height)
    )
    column = calm_column(gray, col_band)
    if column < 0.35 or column >= 0.98:
        column = 1.0  # either no product in the band, or no usable side column
    max_w = (W - 2 * margin) if column == 1.0 else max(W * 0.40, column * W - margin * 1.55)

    # ---------------------------------------------------------- type scale
    style = copy.typeface_style if copy.typeface_style in HEADLINE_FONTS else "bold_sans"
    h_font, h_track, h_lead = HEADLINE_FONTS[style]
    start = {AspectRatio.portrait: 0.128, AspectRatio.square: 0.112, AspectRatio.story: 0.13}[aspect_ratio]
    headline = fit_text(copy.headline, h_font, start=int(W * start), minimum=int(W * 0.064), max_width=max_w,
                        max_lines=3, tracking_em=h_track, leading=h_lead)
    body = fit_text(copy.supporting_text, BODY_FONT, start=int(W * 0.036), minimum=int(W * 0.029),
                    max_width=min(max_w, W * 0.62), max_lines=3, tracking_em=-0.008, leading=1.38)
    eyebrow_text = eyebrow.upper().strip()
    brow = fit_text(eyebrow_text, EYEBROW_FONT, start=int(W * 0.0215), minimum=int(W * 0.017),
                    max_width=max(W * 0.2, max_w - W * 0.03), max_lines=1, tracking_em=0.16, leading=1.0) if eyebrow_text else None
    brow_offset = (brow.cap * 0.62 + brow.cap * 0.9) if brow else 0.0

    cta_font = _font(CTA_FONT, int(W * 0.031))
    cta_h = cta_font.size * 2.35
    arrow_size = cta_font.size * 0.62
    cta_w = text_width(cta_font, copy.cta, -0.005 * cta_font.size) + cta_font.size * 1.15 * 2 + arrow_size + cta_font.size * 0.55

    chip_font = _font(CHIP_FONT, int(W * 0.0235))
    chip_h = chip_font.size * 2.25
    icon_d = chip_font.size * 1.05

    def chip_w(text: str) -> float:
        return chip_font.size * 0.75 + icon_d + chip_font.size * 0.55 + chip_font.getlength(text) + chip_font.size * 1.0


    gap_brow = W * 0.03
    gap_body = W * 0.028
    gap_cta = W * 0.05
    placed: list[Placed] = []
    pills: list[Pill] = []

    def stack_height(include_chips_row: bool) -> float:
        h = (brow.cap + gap_brow if brow else 0) + headline.height + gap_body + body.height + gap_cta + cta_h
        return h + (chip_h + W * 0.025 if include_chips_row else 0)

    if layout == "top":
        y = pad_top
        if brow:
            placed.append(Placed("eyebrow", brow, margin, y, brow_offset))
            y += brow.cap + gap_brow
        placed.append(Placed("headline", headline, margin, y))
        y += headline.height + gap_body
        placed.append(Placed("supporting_text", body, margin, y + body.cap * 0.15))
        y += body.height + gap_cta
        pills.append(Pill("cta", copy.cta, (margin, y, margin + cta_w, y + cta_h), cta_font))
        copy_extent = (y + cta_h) / SS
        # Chips sit on the ground line at the bottom, out of the product's way.
        x = margin
        for text in chips:
            w = chip_w(text)
            if x + w > W - margin:
                break
            pills.append(Pill("chip", text, (x, H - pad_bottom - chip_h, x + w, H - pad_bottom), chip_font))
            x += w + W * 0.014
    else:
        y = H - pad_bottom - stack_height(bool(chips))
        if brow:
            placed.append(Placed("eyebrow", brow, margin, y, brow_offset))
            y += brow.cap + gap_brow
        placed.append(Placed("headline", headline, margin, y))
        y += headline.height + gap_body
        placed.append(Placed("supporting_text", body, margin, y + body.cap * 0.15))
        y += body.height + gap_cta * 0.8
        if chips:
            x = margin
            for text in chips:
                w = chip_w(text)
                if x + w > W - margin:
                    break
                pills.append(Pill("chip", text, (x, y, x + w, y + chip_h), chip_font))
                x += w + W * 0.014
            y += chip_h + W * 0.025
        pills.append(Pill("cta", copy.cta, (margin, y, margin + cta_w, y + cta_h), cta_font))
        copy_extent = (H - (placed[0].top - W * 0.02)) / SS

    # ---------------------------------------------------------- ink + scrim (measured)
    text_boxes = {
        p.role: [_clamp_box(tuple(int(v / SS) for v in b), width, height) for b in p.line_boxes()]
        for p in placed
    }
    union = [b for boxes in text_boxes.values() for b in boxes]
    region = _clamp_box((0, min(b[1] for b in union), width, max(b[3] for b in union)), width, height)
    mean_lum = sum(base.crop(region).convert("L").getdata()) / (255 * ((region[2] - region[0]) * (region[3] - region[1]) or 1))
    ink_is_dark = mean_lum >= 0.6
    ink = DARK_INK if ink_is_dark else LIGHT_INK

    opacity = 0.0 if ink_is_dark else 0.22  # a gentle base gradient reads as intentional on photos
    while True:
        scrimmed = _scrim(base, layout, copy_extent, ink_is_dark, opacity, column) if opacity > 0 else base
        contrasts = {role: min(_percentile_contrast(scrimmed.crop(b), ink) for b in boxes)
                     for role, boxes in text_boxes.items()}
        if min(contrasts.values()) >= MIN_CONTRAST or opacity >= 0.94:
            break
        opacity = min(0.94, opacity + 0.06)
    base = scrimmed

    # ---------------------------------------------------------- CTA colours
    if ink_is_dark:
        button = accent if contrast_ratio(LIGHT_INK, accent) >= MIN_CONTRAST else DARK_INK
        label = LIGHT_INK
    else:
        button, label = (255, 255, 255), DARK_INK
    contrasts["cta"] = contrast_ratio(label, button)

    # Soft shadow beneath the CTA (blurred only on its local bounding region for speed).
    cta_pill = next(p for p in pills if p.role == "cta")
    sb = [v / SS for v in cta_pill.box]
    pad_s = 46
    s_reg = _clamp_box((int(sb[0] - pad_s), int(sb[1] - pad_s), int(sb[2] + pad_s), int(sb[3] + pad_s + 14)), width, height)
    sw, sh = s_reg[2] - s_reg[0], s_reg[3] - s_reg[1]
    shadow_crop = Image.new("L", (sw, sh), 0)
    ImageDraw.Draw(shadow_crop).rounded_rectangle(
        [sb[0] - s_reg[0], sb[1] + 6 - s_reg[1], sb[2] - s_reg[0], sb[3] + 10 - s_reg[1]],
        radius=int(cta_h / SS / 2),
        fill=90,
    )
    shadow_crop = shadow_crop.filter(ImageFilter.GaussianBlur(14))
    base.paste(Image.new("RGB", (sw, sh), (0, 0, 0)), (s_reg[0], s_reg[1]), shadow_crop)

    # ---------------------------------------------------------- frosted chips (photo layer)
    chip_pills = [p for p in pills if p.role == "chip"]
    chip_text_color = DARK_INK
    if chip_pills:
        boxes1x = [_clamp_box(tuple(int(v / SS) for v in p.box), width, height) for p in chip_pills]
        strip = _clamp_box(
            (min(b[0] for b in boxes1x) - 36, min(b[1] for b in boxes1x) - 36,
             max(b[2] for b in boxes1x) + 36, max(b[3] for b in boxes1x) + 36),
            width, height,
        )
        strip_w, strip_h = strip[2] - strip[0], strip[3] - strip[1]
        frosted_strip = base.crop(strip).filter(ImageFilter.GaussianBlur(18))
        white_strip = Image.new("RGB", (strip_w, strip_h), (255, 255, 255))
        rel_boxes = [(b[0] - strip[0], b[1] - strip[1], b[2] - strip[0], b[3] - strip[1]) for b in boxes1x]
        tint_alpha = 0.55
        while True:
            fill_strip = Image.blend(frosted_strip, white_strip, tint_alpha)
            worst = min(_percentile_contrast(fill_strip.crop(rb), chip_text_color) for rb in rel_boxes)
            if worst >= MIN_CONTRAST or tint_alpha >= 0.95:
                break
            tint_alpha += 0.08
        contrasts["chips"] = worst
        rel_2x = [
            (p.box[0] - strip[0] * SS, p.box[1] - strip[1] * SS, p.box[2] - strip[0] * SS, p.box[3] - strip[1] * SS)
            for p in chip_pills
        ]
        mask_strip = _rounded_mask((strip_w, strip_h), rel_2x, lambda b: int((b[3] - b[1]) / 2))
        base.paste(fill_strip, (strip[0], strip[1]), mask_strip)

    # ---------------------------------------------------------- type + shapes at 2x
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    for p in placed:
        color = ink
        for line, base_y in zip(p.block.lines, p.baselines()):
            x = p.x
            if p.role == "eyebrow":
                dot = p.block.cap * 0.62
                cy = base_y - p.block.cap / 2
                draw.ellipse([x, cy - dot / 2, x + dot, cy + dot / 2], fill=accent if ink_is_dark else (255, 255, 255))
                x += dot + p.block.cap * 0.9
            draw_tracked(draw, x, base_y, line, p.block.font, color, p.block.tracking)

    # CTA
    x0, y0, x1, y1 = cta_pill.box
    draw.rounded_rectangle([x0, y0, x1, y1], radius=int(cta_h / 2), fill=button)
    pad = cta_font.size * 1.15
    baseline = y0 + cta_h / 2 + cap_height(cta_font) / 2
    draw_tracked(draw, x0 + pad, baseline, copy.cta, cta_font, label, -0.005 * cta_font.size)
    _arrow(draw, x1 - pad - arrow_size, y0 + cta_h / 2, arrow_size, label, max(2, int(cta_font.size * 0.11)))

    # Chips: hairline border, accent check badge, label
    for p in chip_pills:
        x0, y0, x1, y1 = p.box
        draw.rounded_rectangle([x0, y0, x1, y1], radius=int((y1 - y0) / 2), outline=(255, 255, 255, 150),
                               width=max(2, SS))
        cx = x0 + chip_font.size * 0.75
        cy = (y0 + y1) / 2
        draw.ellipse([cx, cy - icon_d / 2, cx + icon_d, cy + icon_d / 2], fill=accent)
        s = icon_d
        draw.line([(cx + s * 0.28, cy + s * 0.02), (cx + s * 0.44, cy + s * 0.18), (cx + s * 0.74, cy - s * 0.16)],
                  fill=(255, 255, 255), width=max(2, int(s * 0.12)), joint="curve")
        tx = cx + icon_d + chip_font.size * 0.55
        draw_tracked(draw, tx, cy + cap_height(chip_font) / 2, p.text, chip_font, chip_text_color, 0)

    if demo_label:
        tag_font = _font(CHIP_FONT, int(W * 0.0165))
        tag = "DEMO RENDER · NOT AI-GENERATED"
        tw = text_width(tag_font, tag, 0.06 * tag_font.size)
        tx, ty = W - margin - tw, (H * 0.035 if layout == "bottom" else H - pad_bottom * 0.45)
        draw.rounded_rectangle([tx - 16, ty - tag_font.size - 12, tx + tw + 16, ty + 14], radius=10, fill=(0, 0, 0, 150))
        draw_tracked(draw, tx, ty, tag, tag_font, (255, 255, 255, 235), 0.06 * tag_font.size)

    # Downsample the type layer in premultiplied space (no dark fringes), then composite.
    small = layer.convert("RGBa").resize((width, height), Image.Resampling.LANCZOS).convert("RGBA")
    final = Image.alpha_composite(base.convert("RGBA"), small).convert("RGB")

    out = io.BytesIO()
    final.save(out, format="PNG", compress_level=4)
    report = CompositionReport(
        width=width,
        height=height,
        layout=layout,
        column=column,
        text_color=_hex(ink),
        scrim_opacity=opacity,
        contrasts=contrasts,
        accent=_hex(button),
        headline_font=h_font.rsplit(".", 1)[0],
        chips=[p.text for p in chip_pills],
        demo_label=demo_label,
        boxes={
            **{
                p.role: tuple(int(v / SS) for v in (p.x, p.top, p.x + p.text_offset_x + max(p.block.widths()), p.bottom))
                for p in placed
            },
            "cta": tuple(int(v / SS) for v in cta_pill.box),
        },
    )
    return out.getvalue(), report


def select_chips(benefits: list[str], already_said: str, limit: int = 2) -> list[str]:
    """Pick short benefits (verbatim from the brief) that the copy hasn't already stated."""
    said = already_said.lower()
    picked = []
    for b in benefits:
        text = b.strip().rstrip(".")
        if len(text.split()) > 4 or len(text) > 24:
            continue
        if text.lower() in said:
            continue
        picked.append(text[0].upper() + text[1:])
        if len(picked) == limit:
            break
    return picked


def normalize_reference(image_bytes: bytes, max_side: int = 1536) -> bytes:
    """Re-encode the source image as PNG (alpha flattened) bounded to `max_side` for model input."""
    with Image.open(io.BytesIO(image_bytes)) as src:
        img = ImageOps.exif_transpose(src)
        if img.mode in ("RGBA", "LA", "P"):
            img = img.convert("RGBA")
            bg = Image.new("RGBA", img.size, (255, 255, 255, 255))
            img = Image.alpha_composite(bg, img)
        img = img.convert("RGB")
        img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        img.save(out, format="PNG")
        return out.getvalue()


def downscale_png(image_bytes: bytes, max_side: int = 768) -> bytes:
    """Smaller copy for vision QA (cheaper, faster)."""
    with Image.open(io.BytesIO(image_bytes)) as src:
        img = src.convert("RGB")
        img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        img.save(out, format="PNG")
        return out.getvalue()

