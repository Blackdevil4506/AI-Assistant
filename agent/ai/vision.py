"""
jarvis/agent/ai/vision.py

Multimodal image abstraction and preprocessor boundary for JARVIS.

Defines:
- AIImage: Immutable, MIME-aware representation of image bytes.
- MultimodalInput: Structured input container holding text and optional images.
- VisionPreprocessor: Validates, sniffs MIME type via magic bytes, enforces dimension
  and byte size limits, and standardizes image formats for downstream AI providers.
"""
from __future__ import annotations

import base64
import io
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

logger = logging.getLogger(__name__)

# Standard constraints
MAX_IMAGE_SIZE_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_DIMENSION = 2048                     # max width or height in px

ALLOWED_MIME_TYPES = {
    "image/jpeg",
    "image/png",
    "image/webp",
    "image/gif",
}


@dataclass(frozen=True)
class AIImage:
    """
    Standardized, immutable image container for multimodal AI turns and tool results.
    """
    data: bytes
    mime_type: str = "image/png"
    width: Optional[int] = None
    height: Optional[int] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.data, (bytes, bytearray)):
            raise TypeError(f"AIImage data must be bytes, got {type(self.data).__name__}")
        if not self.data:
            raise ValueError("AIImage data cannot be empty")
        if self.mime_type not in ALLOWED_MIME_TYPES:
            raise ValueError(f"Unsupported MIME type: {self.mime_type}. Allowed: {ALLOWED_MIME_TYPES}")

    @property
    def size_bytes(self) -> int:
        return len(self.data)

    def to_base64(self) -> str:
        """Return base64-encoded ASCII string of the image data."""
        return base64.b64encode(self.data).decode("ascii")

    def __repr__(self) -> str:
        dims = f", {self.width}x{self.height}" if self.width and self.height else ""
        return f"AIImage({self.mime_type}, {len(self.data)} bytes{dims})"


@dataclass
class MultimodalInput:
    """
    Structured turn input containing optional text and optional images.
    """
    text: Optional[str] = None
    images: List[AIImage] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)

    @property
    def has_images(self) -> bool:
        return bool(self.images)

    @property
    def is_empty(self) -> bool:
        return not bool(self.text and self.text.strip()) and not self.images


class VisionPreprocessor:
    """
    Controlled boundary for validating and standardizing visual inputs.
    """

    @staticmethod
    def detect_mime_type(data: bytes) -> Optional[str]:
        """
        Inspect header magic bytes to determine image MIME type safely.
        Avoids relying solely on file extensions.
        """
        if len(data) < 12:
            return None

        # JPEG: \xFF\xD8\xFF
        if data.startswith(b"\xff\xd8\xff"):
            return "image/jpeg"

        # PNG: \x89PNG\r\n\x1a\n
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image/png"

        # GIF: GIF87a or GIF89a
        if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
            return "image/gif"

        # WebP: RIFF....WEBP
        if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
            return "image/webp"

        return None

    @classmethod
    def preprocess(
        cls,
        source: Union[bytes, bytearray, str, Path, Any],
        mime_type: Optional[str] = None,
        max_size_bytes: int = MAX_IMAGE_SIZE_BYTES,
        max_dimension: int = MAX_DIMENSION,
    ) -> AIImage:
        """
        Validate, normalize, and return an AIImage.

        Accepts:
        - raw bytes / bytearray
        - file path (str or Path)
        - PIL.Image.Image instance
        """
        data: bytes
        width: Optional[int] = None
        height: Optional[int] = None

        # 1. Ingest into bytes
        if isinstance(source, (str, Path)):
            path = Path(source)
            if not path.exists() or not path.is_file():
                raise FileNotFoundError(f"Image file not found: {path}")
            if path.stat().st_size > max_size_bytes:
                raise ValueError(f"Image file exceeds maximum size {max_size_bytes} bytes: {path}")
            data = path.read_bytes()

        elif isinstance(source, (bytes, bytearray)):
            data = bytes(source)

        else:
            # Check for PIL Image without mandatory top-level import
            if hasattr(source, "save") and hasattr(source, "size"):
                buf = io.BytesIO()
                fmt = "PNG"
                if mime_type == "image/jpeg":
                    fmt = "JPEG"
                elif mime_type == "image/webp":
                    fmt = "WEBP"
                source.save(buf, format=fmt)
                data = buf.getvalue()
                width, height = source.size
            else:
                raise TypeError(f"Unsupported image source type: {type(source).__name__}")

        if len(data) > max_size_bytes:
            raise ValueError(f"Image data exceeds maximum allowed size ({len(data)} > {max_size_bytes} bytes)")

        # 2. Sniff MIME type
        detected_mime = cls.detect_mime_type(data)
        final_mime = detected_mime or mime_type

        if not final_mime:
            raise ValueError("Invalid or unsupported image data: could not detect image MIME type from magic bytes and none was specified.")

        if final_mime not in ALLOWED_MIME_TYPES:
            raise ValueError(f"Unsupported or disallowed image MIME type: {final_mime}")

        # 3. Optional PIL processing for dimension bounds & normalization
        try:
            from PIL import Image as PILImage  # type: ignore

            with PILImage.open(io.BytesIO(data)) as img:
                orig_w, orig_h = img.size
                width, height = orig_w, orig_h

                needs_resize = orig_w > max_dimension or orig_h > max_dimension
                needs_conversion = False

                # Handle color modes
                if final_mime == "image/jpeg" and img.mode in ("RGBA", "P", "LA"):
                    needs_conversion = True
                    target_mode = "RGB"
                else:
                    target_mode = img.mode

                if needs_resize or needs_conversion:
                    working_img = img
                    if needs_conversion:
                        working_img = working_img.convert(target_mode)

                    if needs_resize:
                        scale = min(max_dimension / orig_w, max_dimension / orig_h)
                        new_w = max(1, int(orig_w * scale))
                        new_h = max(1, int(orig_h * scale))
                        resample = getattr(PILImage, "Resampling", PILImage).LANCZOS
                        working_img = working_img.resize((new_w, new_h), resample)
                        width, height = new_w, new_h

                    buf = io.BytesIO()
                    save_fmt = "PNG"
                    if final_mime == "image/jpeg":
                        save_fmt = "JPEG"
                    elif final_mime == "image/webp":
                        save_fmt = "WEBP"
                    elif final_mime == "image/gif":
                        save_fmt = "GIF"

                    working_img.save(buf, format=save_fmt)
                    data = buf.getvalue()

        except ImportError:
            logger.debug("Pillow not installed; dimension validation and downsampling skipped.")
        except Exception as exc:
            logger.warning(f"Image normalization warning: {exc}")

        return AIImage(
            data=data,
            mime_type=final_mime,
            width=width,
            height=height,
        )
