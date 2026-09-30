from __future__ import annotations

from pathlib import Path

import pytest

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "documents"


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


@pytest.fixture(scope="session")
def academic_pdf() -> bytes:
    return fixture_bytes("academic_paper.pdf")


@pytest.fixture(scope="session")
def report_pdf() -> bytes:
    return fixture_bytes("report_with_tables.pdf")


@pytest.fixture(scope="session")
def multipage_pdf() -> bytes:
    return fixture_bytes("multipage_stats.pdf")


@pytest.fixture(scope="session")
def corrupt_pdf() -> bytes:
    return fixture_bytes("corrupt_truncated.pdf")


@pytest.fixture(scope="session")
def clean_html() -> bytes:
    return fixture_bytes("article_clean.html")


@pytest.fixture(scope="session")
def noisy_html() -> bytes:
    return fixture_bytes("article_noisy.html")
