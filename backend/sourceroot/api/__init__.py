"""TrustLens HTTP transport. Routes call InvestigationRunner and do not reimplement it."""

from sourceroot.api.app import create_app

__all__ = ["create_app"]
