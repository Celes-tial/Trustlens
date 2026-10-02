"""Tiny job used to prove a Redis worker can run a function. It does no investigation."""

from __future__ import annotations


def echo(token: str) -> str:
    return token
