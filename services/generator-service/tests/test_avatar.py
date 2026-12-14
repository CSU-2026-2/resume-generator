"""Tests for the avatar renderer."""
from __future__ import annotations

import base64
import io

import pytest
from PIL import Image

from app.avatar import avatar_data_uri, avatar_png, initials


@pytest.mark.parametrize(
    ("name", "expected"),
    [("Иван Петров", "ИП"), ("john", "J"), ("  anna-maria   lopez ", "AL"), ("", "?"), ("   ", "?")],
)
def test_initials(name, expected):
    assert initials(name) == expected


def test_avatar_is_a_stable_png_of_the_requested_size():
    first = avatar_png("Иван Петров", size=64)
    second = avatar_png("Иван Петров", size=64)

    assert first == second
    assert first.startswith(b"\x89PNG\r\n\x1a\n")
    assert Image.open(io.BytesIO(first)).size == (64, 64)
    assert avatar_png("Пётр Иванов", size=64) != first


def test_data_uri_carries_the_png():
    uri = avatar_data_uri("Иван Петров", size=64)

    assert uri.startswith("data:image/png;base64,")
    assert base64.b64decode(uri.split(",", 1)[1]) == avatar_png("Иван Петров", size=64)


def test_missing_font_falls_back_to_the_builtin_one(tmp_path):
    assert avatar_png("Иван Петров", size=64, font_path=str(tmp_path / "missing.ttf")).startswith(b"\x89PNG")
