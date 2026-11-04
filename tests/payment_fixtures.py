"""Reusable local payment fixtures."""

from __future__ import annotations

from io import BytesIO


def receipt_image(image_format: str = "PNG") -> bytes:
    """Create a small valid image without contacting external services."""
    from PIL import Image

    image = BytesIO()
    Image.new("RGB", (1, 1), color="white").save(image, format=image_format)
    return image.getvalue()
