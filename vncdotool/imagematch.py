"""How near two screenshots have to be to count as the same screen."""

from __future__ import annotations

import math
from typing import Tuple

from PIL import Image, ImageChops, ImageFilter, ImageMath, ImageStat

# Perceived difference in YIQ, from Kotsarenko & Ramos (2010) by way of
# pixelmatch.
_Y = (0.29889531, 0.58662247, 0.11448223)
_I = (0.59597799, -0.27417610, -0.32180189)
_Q = (0.11147015, -0.52248202, 0.41101187)
_WEIGHTS = (0.5053, 0.299, 0.1957)

# The largest delta the formula can produce for two 8-bit pixels; every score
# is scaled onto 0..255 against it.
MAX_DELTA = 35215.0

Box = Tuple[int, int, int, int]


def _bands(image: Image.Image) -> tuple[Image.Image, Image.Image, Image.Image]:
    red, green, blue = (band.convert("F") for band in image.convert("RGB").split())
    return tuple(  # type: ignore[return-value]
        ImageMath.unsafe_eval("cr*r + cg*g + cb*b", r=red, g=green, b=blue, cr=cr, cg=cg, cb=cb)
        for cr, cg, cb in (_Y, _I, _Q)
    )


def _delta_for(differences: tuple[float, float, float]) -> float:
    return sum(weight * value**2 for weight, value in zip(_WEIGHTS, differences))


def _scale(delta: float) -> float:
    return 255.0 * math.sqrt(delta / MAX_DELTA)


def _blurred(image: Image.Image, blur: int) -> Image.Image:
    if not blur:
        return image
    return image.convert("RGB").filter(ImageFilter.BoxBlur(blur))


def _scored(actual: Image.Image, expected: Image.Image, blur: int) -> Image.Image:
    left, right = _blurred(actual, blur), _blurred(expected, blur)
    y1, i1, q1 = _bands(left)
    y2, i2, q2 = _bands(right)
    return ImageMath.unsafe_eval(
        "255.0 * ((wy*(y1-y2)**2 + wi*(i1-i2)**2 + wq*(q1-q2)**2) / m) ** 0.5",
        y1=y1,
        i1=i1,
        q1=q1,
        y2=y2,
        i2=i2,
        q2=q2,
        m=MAX_DELTA,
        wy=_WEIGHTS[0],
        wi=_WEIGHTS[1],
        wq=_WEIGHTS[2],
    )


def worst_delta(actual: Image.Image, expected: Image.Image, blur: int = 0) -> float:
    _lowest, highest = _scored(actual, expected, blur).getextrema()
    return highest  # type: ignore[return-value]


def bound_for_channels(channels: tuple[int, int, int]) -> int:
    """Signs are free -- a server may round any channel either way -- so each
    coefficient contributes its magnitude.
    """
    return math.ceil(
        _scale(
            _delta_for(
                tuple(  # type: ignore[arg-type]
                    sum(abs(coefficient) * channel for coefficient, channel in zip(axis, channels))
                    for axis in (_Y, _I, _Q)
                )
            )
        )
    )


def as_reference(image: Image.Image) -> Image.Image:
    if not image.has_transparency_data:
        return image.convert("RGB")
    reference = image.convert("RGBA")
    compared = reference.getchannel("A").point(lambda alpha: 255 if alpha else 0)
    lowest, highest = compared.getextrema()
    if not highest:
        raise ValueError("the reference is fully transparent, so any screen would match it")
    if lowest:
        return reference.convert("RGB")
    reference.putalpha(compared)
    return reference


def changed_box(actual: Image.Image, expected: Image.Image, fuzz: int, blur: int = 0) -> Box | None:
    if actual.size != expected.size:
        return (0, 0, *actual.size)
    if expected.mode == "RGBA":
        expected = Image.composite(expected, actual, expected.getchannel("A"))
    actual, expected = actual.convert("RGB"), expected.convert("RGB")
    difference = ImageChops.difference(actual, expected)
    differs = difference.getbbox()
    if differs is None or fuzz == blur == 0:
        return differs
    channels = tuple(high for _low, high in ImageStat.Stat(difference.crop(differs)).extrema)
    # A box blur averages, so no pixel can come out further apart than the
    # furthest pair going in: an RGB bound taken before the blur still holds
    # after it.
    if bound_for_channels(channels) <= fuzz:  # type: ignore[arg-type]
        return None
    margin = 2 * blur
    left, top = max(0, differs[0] - margin), max(0, differs[1] - margin)
    area = (
        left,
        top,
        min(actual.width, differs[2] + margin),
        min(actual.height, differs[3] + margin),
    )
    scored = _scored(actual.crop(area), expected.crop(area), blur)
    box = ImageMath.unsafe_eval("scored > fuzz", scored=scored, fuzz=fuzz).getbbox()
    if box is None:
        return None
    return left + box[0], top + box[1], left + box[2], top + box[3]


def matches(actual: Image.Image, expected: Image.Image, fuzz: int, blur: int = 0) -> bool:
    return changed_box(actual, expected, fuzz, blur) is None
