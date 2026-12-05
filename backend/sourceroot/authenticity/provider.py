"""The provider-neutral interface for media authenticity, and the HTTP transport seam.

The rest of TrustLens depends on ``MediaAuthenticityProvider`` and ``ProviderReport``. Vendor code (request
shapes, report names, status codes) lives only in the vendor's own module.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Protocol, Sequence, runtime_checkable

from sourceroot.authenticity.errors import TransportError, TransportTimeout
from sourceroot.authenticity.models import ProviderReport


@runtime_checkable
class MediaAuthenticityProvider(Protocol):
    """Asks one vendor whether media looks AI-generated. Implementations never read the factual claim.

    ``reports`` are provider-neutral report names (``REPORT_VISUAL``, ``REPORT_VOICE``, ``REPORT_DEEPFAKE``).
    A provider asks for exactly those and nothing else: it must never rely on a vendor default that could
    run an extra paid model. Each method returns a ``ProviderReport`` or raises an ``AuthenticityError``.
    """

    name: str

    def is_configured(self) -> bool:
        """True when a call can be attempted (a key is present). Must not make a request."""
        ...

    def cache_identity(self) -> str:
        """Provider name plus the version of the vendor reports it reads. Part of every cache key."""
        ...

    def analyze_video(self, data: bytes, *, reports: Sequence[str], filename: str | None = None) -> ProviderReport: ...

    def analyze_image(self, data: bytes, *, reports: Sequence[str], filename: str | None = None) -> ProviderReport: ...

    def analyze_audio(self, data: bytes, *, reports: Sequence[str] = (), filename: str | None = None) -> ProviderReport: ...


# --- transport -------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class HttpRequest:
    """One outgoing request. ``headers`` (which carry the credential) are kept out of ``repr``."""

    method: str
    url: str
    params: list[tuple[str, str]] = field(default_factory=list)
    headers: dict[str, str] = field(default_factory=dict, repr=False)
    # field name -> (filename, bytes, content type). ``repr`` would print the whole media file.
    files: dict[str, tuple[str, bytes, str]] = field(default_factory=dict, repr=False)
    timeout_s: float = 120.0


@dataclass(frozen=True)
class HttpResponse:
    status: int
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict, repr=False)


Transport = Callable[[HttpRequest], HttpResponse]


def httpx_transport(request: HttpRequest) -> HttpResponse:
    """Default transport (httpx, imported lazily so tests never need it). Errors carry fixed wording only:
    an httpx message can include a URL, and nothing here may ever carry a header."""
    import httpx

    try:
        with httpx.Client(timeout=request.timeout_s, follow_redirects=False) as client:
            response = client.request(
                request.method, request.url, params=request.params, headers=request.headers,
                files={name: value for name, value in request.files.items()},
            )
    except httpx.TimeoutException:
        raise TransportTimeout("the request timed out") from None
    except httpx.HTTPError:
        raise TransportError("the request could not be completed") from None
    return HttpResponse(
        status=response.status_code, body=response.content, headers={k.lower(): v for k, v in response.headers.items()},
    )
