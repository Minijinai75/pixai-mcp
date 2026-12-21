"""Restrict local file access to the configured reference and download folders."""

import io
import os
from pathlib import Path
from uuid import uuid4

from PIL import Image

from .client import MAX_IMAGE, PixAIError

FORMATS = {
    "PNG": ("image/png", "png"),
    "JPEG": ("image/jpeg", "jpg"),
    "WEBP": ("image/webp", "webp"),
}


def folder(name: str) -> Path:
    default = Path.home() / "PixAI" / name.lower()
    return Path(os.environ.get(f"PIXAI_{name}_DIR") or default).expanduser().resolve()


def inspect_image(data: bytes, *, reference: bool) -> tuple[str, str]:
    try:
        with Image.open(io.BytesIO(data), formats=list(FORMATS)) as image:
            if reference and max(image.size) >= 4000:
                raise PixAIError(
                    "Reference images must be under 4000 pixels on each side."
                )
            if image.width * image.height > 32_000_000 or image.is_animated:
                raise PixAIError("Use a still image of at most 32 megapixels.")
            fmt = image.format
            image.verify()
        with Image.open(io.BytesIO(data), formats=list(FORMATS)) as image:
            image.load()
        return FORMATS[fmt]
    except PixAIError:
        raise
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise PixAIError("Invalid image. Expected a PNG, JPEG or WebP file.") from None


def read_reference(filename: str) -> tuple[bytes, str]:
    root = folder("REFERENCES")
    path = root / filename
    if not filename or "/" in filename or "\\" in filename or ":" in filename:
        raise PixAIError("Provide a filename in the references directory.")
    if path.is_symlink() or path.resolve().parent != root or not path.is_file():
        raise PixAIError(
            "Reference file unavailable or outside the references directory."
        )
    with path.open("rb") as stream:
        data = stream.read(MAX_IMAGE + 1)
    if len(data) > MAX_IMAGE:
        raise PixAIError("Reference exceeds 32 MiB.")
    mime, _ = inspect_image(data, reference=True)
    return data, mime


def save_download(data: bytes, media_id: str) -> dict:
    mime, ext = inspect_image(data, reference=False)
    root = folder("DOWNLOADS")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / f"{media_id}-{uuid4().hex}.{ext}"
    with path.open("xb") as stream:
        try:
            stream.write(data)
            stream.flush()
        except OSError:
            stream.close()
            path.unlink(missing_ok=True)
            raise
    return {
        "path": str(path),
        "media_id": media_id,
        "mime_type": mime,
        "bytes": len(data),
    }
