"""Image-model prompts: the product scene and the vision QA check.

Strategy (details in PROMPT_NOTES.md): the image model receives the *original
product photo* as a reference and is asked to re-stage that exact product in a
new environment. It must not render any text - all copy is typeset later by the
deterministic composer, which guarantees legibility and exact wording.
"""

from __future__ import annotations

from app.core.models import AspectRatio, CreativeCopy, ProductContext

SCENE_PROMPT_VERSION = "scene-v2"
QA_PROMPT_VERSION = "qa-v1"

# Fraction of the frame (from the top) reserved for typography. Shared with the
# composer so the prompt and the layout can never drift apart.
COPY_ZONE_FRACTION: dict[AspectRatio, float] = {
    AspectRatio.portrait: 0.36,
    AspectRatio.square: 0.38,
    AspectRatio.story: 0.33,
}

_FRAME_NAME = {
    AspectRatio.portrait: "vertical 4:5 social feed",
    AspectRatio.square: "square 1:1 social feed",
    AspectRatio.story: "vertical 9:16 story",
}


def build_scene_prompt(ctx: ProductContext, copy: CreativeCopy, *, strict_fidelity: bool = False) -> str:
    zone = round(COPY_ZONE_FRACTION[ctx.aspect_ratio] * 100)
    fidelity_extra = (
        "\nA previous attempt altered the product. This time copy the reference product pixel-faithfully: "
        "identical outline, colours, lid, handle/loop and printed wordmark. Change only the surroundings."
        if strict_fidelity
        else ""
    )
    return f"""Create a photorealistic, editorial-grade commercial photograph for a {_FRAME_NAME[ctx.aspect_ratio]} ad,
in the style of a current premium direct-to-consumer brand campaign.

PRODUCT (from the attached reference image): {ctx.product_name}.
Product fidelity is the top priority. Reproduce the exact product shown in the reference image:
same silhouette and proportions, same colours and finish, same lid/cap/handle details, and the
same printed logo or wordmark in the same position. Do not redesign, relabel, recolour, add or
remove any part, and do not invent extra products or variants.{fidelity_extra}

SCENE: {copy.scene_description}
Concept: {copy.visual_direction}. Audience: {ctx.target_audience}. Mood: {ctx.tone}.

COMPOSITION (a typographic layout will be added later, so this matters)
- The product is the single hero: tack-sharp, fully visible, upright and grounded with a soft,
  believable contact shadow. It fills roughly 45-60% of the frame height.
- Place the product in the RIGHT half of the frame (its centre about two-thirds of the way
  across) and in the lower two-thirds. Nothing may overlap or crop the product.
- Keep the LEFT side and the top {zone}% of the frame as calm negative space: a plain wall,
  open sky, seamless backdrop or softly out-of-focus background with even tone and very little
  detail. Do not put props, plants, hands or bright highlights there.
- Look: modern campaign photography - one clear light direction, gentle highlight roll-off,
  natural colour with a cohesive palette that complements the product colour, shallow depth
  of field behind the product, subtle film-like texture. Uncluttered, at most two or three props,
  kept small and away from the product.

DO NOT include any text, letters, numbers, captions, signage, watermarks, logos or UI elements
anywhere in the image, except the markings already printed on the product itself."""


QA_SYSTEM_PROMPT = """You are a strict quality-control reviewer for product advertising images.
Image 1 is the original product reference photo. Image 2 is a newly generated ad scene.
Judge only what you can see. Respond with JSON:
- same_product: true if image 2 clearly shows the same product as image 1 (same shape,
  proportions, colour, lid/cap and visible logo/wordmark). Background, angle and lighting may differ.
  Answer false if the product was redesigned, recoloured, relabelled, distorted or is missing.
- unwanted_text: true if image 2 contains any rendered text, letters, captions or signage
  other than markings printed on the product itself.
- copy_area_clear: true if the top-left area of image 2 is calm enough for a text overlay
  without covering the product.
- issues: short list of concrete problems (empty if none)."""

QA_JSON_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "same_product": {"type": "boolean"},
        "unwanted_text": {"type": "boolean"},
        "copy_area_clear": {"type": "boolean"},
        "issues": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["same_product", "unwanted_text", "copy_area_clear", "issues"],
    "additionalProperties": False,
}
