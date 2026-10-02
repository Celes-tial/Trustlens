"""Investigation persistence. The pipeline does not import this package."""

from sourceroot.persistence.codec import dump_result, load_result
from sourceroot.persistence.postgres import PostgresInvestigationStore

__all__ = ["PostgresInvestigationStore", "dump_result", "load_result"]
