"""TrustLens input processing: one artifact in, one ExtractedContent out.

This package stops at normalized content. It does not extract claims, search, or
judge evidence. Image and video input record discovered URLs and do not fetch them.

    artifact = InputArtifact(input_type=InputType.TEXT, original_text="...")
    content = extract_input(artifact)
"""

from sourceroot.inputs.adapters import (
    DocumentInputAdapter,
    InputAdapter,
    InputAdapterRegistry,
    TextInputAdapter,
    UrlInputAdapter,
    extract_input,
)
from sourceroot.inputs.image import ImageInputAdapter
from sourceroot.inputs.video import VideoInputAdapter
from sourceroot.inputs.image_services import OCRResult, QRResult
from sourceroot.inputs.convert import parsed_document_to_extracted_content
from sourceroot.inputs.models import (
    ExtractedContent,
    InputArtifact,
    InputProcessingError,
    InputType,
)

__all__ = [
    "DocumentInputAdapter",
    "ExtractedContent",
    "InputAdapter",
    "InputAdapterRegistry",
    "InputArtifact",
    "InputProcessingError",
    "ImageInputAdapter",
    "InputType",
    "OCRResult",
    "QRResult",
    "TextInputAdapter",
    "VideoInputAdapter",
    "UrlInputAdapter",
    "extract_input",
    "parsed_document_to_extracted_content",
]
