"""Text tools that run without any file (upper, lower, count, dedupe)."""

import zlib

import pytest

from apps.files.models import FileAction
from apps.files.services import (
    FileToolError,
    compress_text,
    count_chars,
    dedupe_lines,
    to_lower,
    to_upper,
    trim_spaces,
    word_count,
)
from apps.files.tools import run_text_action

from .helpers import (
    SAMPLE,
)

pytestmark = pytest.mark.django_db


class TestTextTools:
    """Pure standard-library text transformations."""

    def test_word_count(self) -> None:
        stats = word_count("سلام دنیا این یک تست است")
        assert stats["words"] == 6
        assert stats["characters"] > 0
        assert stats["lines"] == 1

    def test_word_count_multi_line(self) -> None:
        assert word_count("a b\nc d")["lines"] == 2

    def test_upper(self) -> None:
        assert to_upper("hello") == "HELLO"

    def test_lower(self) -> None:
        assert to_lower("HELLO") == "hello"

    def test_trim(self) -> None:
        assert trim_spaces("a   b  \n  c  ") == "a b\nc"

    def test_count_chars(self) -> None:
        assert count_chars("aXbXc", "X")["occurrences"] == 2
        assert count_chars("abc")["characters"] == 3

    def test_dedupe_lines(self) -> None:
        clean, removed = dedupe_lines(SAMPLE)
        assert removed == 1
        assert clean.count("سلام دنیا") == 1

    def test_compress_text(self) -> None:
        assert zlib.decompress(compress_text("x" * 1000)) == b"x" * 1000


class TestRunTextAction:
    """The dispatcher used by the bot commands."""

    def test_wordcount_action(self) -> None:
        result = run_text_action(FileAction.WORDCOUNT, "یک دو سه")
        assert "کلمات: 3" in result.text

    def test_upper_action(self) -> None:
        assert run_text_action(FileAction.UPPER, "hi").text == "HI"

    def test_lower_action(self) -> None:
        assert run_text_action(FileAction.LOWER, "HI").text == "hi"

    def test_trim_action(self) -> None:
        assert run_text_action(FileAction.TRIM, "a   b").text == "a b"

    def test_count_action(self) -> None:
        result = run_text_action(FileAction.COUNT, "aXbXc", "X")
        assert "2 بار" in result.text

    def test_dedupe_action(self) -> None:
        result = run_text_action(FileAction.DEDUPE, SAMPLE)
        assert "1 خط تکراری" in result.summary

    def test_empty_text_raises(self) -> None:
        with pytest.raises(FileToolError):
            run_text_action(FileAction.UPPER, "   ")

    def test_unknown_action_raises(self) -> None:
        with pytest.raises(FileToolError):
            run_text_action("nope", "text")
