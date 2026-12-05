"""Shared social URL resolution: recover what a shared post SAID, separately from verifying whether it is TRUE.

Kept lean on purpose: importing the package pulls in only the neutral models and the platform detector, so the
report and API models can use them without importing a resolver or any network code.
"""

from sourceroot.social.models import (
    RecoveredSocialContent,
    RecoveryConfidence,
    RecoveryMethod,
    SocialSourceSection,
    WordingStatus,
)
from sourceroot.social.platform import SocialPlatform, SocialUrl, detect_social_platform

__all__ = [
    "RecoveredSocialContent",
    "RecoveryConfidence",
    "RecoveryMethod",
    "SocialPlatform",
    "SocialSourceSection",
    "SocialUrl",
    "WordingStatus",
    "detect_social_platform",
]
