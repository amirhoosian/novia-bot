"""TASK 3 — the speed work that must not regress.

Three separate promises are pinned here:

* the heavy libraries are imported *inside* functions, so starting a worker
  never waits for Pillow/pypdf/pikepdf;
* the values that cost real time to compute (the Tesseract language list) are
  served from Django's cache instead of being recomputed per worker;
* production runs threaded gunicorn workers, read straight from
  ``gunicorn.conf.py`` because the systemd unit is root-owned.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path
from unittest.mock import patch

from django.core.cache import cache

#: Libraries whose import cost belongs on a background thread, not on boot.
HEAVY = {"PIL", "pypdf", "pikepdf", "reportlab", "docx", "pytesseract", "pypdfium2"}


def _top_level_imports(module) -> set[str]:
    """Top-level (eager) import roots of a module.

    Args:
        module: Imported module to inspect.

    Returns:
        The root package names imported outside any function.
    """
    tree = ast.parse(inspect.getsource(module))
    roots: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def test_lazy_imports_do_not_block_startup() -> None:
    """No heavy library is imported when the module is first loaded."""
    from apps.files import apps as files_apps
    from apps.files import services

    eager = _top_level_imports(services) & HEAVY
    assert not eager, f"these imports block every worker's boot: {sorted(eager)}"

    # The warm-up exists, names the right libraries and runs without raising.
    assert callable(files_apps.warm_up)
    assert "PIL.Image" in files_apps.WARMUP_MODULES
    assert "pypdf" in files_apps.WARMUP_MODULES
    files_apps.warm_up()
    # After it ran, the heaviest of them is already in ``sys.modules`` — which
    # is exactly what the first user request must not have to wait for.
    import sys

    assert "PIL.Image" in sys.modules


def test_ocr_language_cached() -> None:
    """The tessdata scan happens once, then every worker reads the cache."""
    from apps.files import services

    services._TESSERACT_LANGS = None
    cache.delete("files:ocr_langs")
    first = services.available_ocr_languages()
    assert isinstance(first, list)
    assert cache.get("files:ocr_langs") == first, "the language list was not cached"

    # A second worker with a cold module cache must NOT touch the disk again:
    # ``tesseract --list-langs`` alone costs ~266 ms.
    services._TESSERACT_LANGS = None
    with patch(
        "apps.files.services._languages_on_disk",
        side_effect=AssertionError("the tessdata scan ran twice"),
    ):
        assert services.available_ocr_languages() == first
    services._TESSERACT_LANGS = None


def test_gunicorn_threads_config() -> None:
    """Production must use threaded workers, configured from the repo.

    The systemd unit passes no ``-c``, so gunicorn loads ``gunicorn.conf.py``
    from its working directory (``/home/amir/novia-bot``). Only keys that the
    unit does not own may appear in it, or a restart would drop the binding.
    """
    config = Path(__file__).resolve().parents[2] / "gunicorn.conf.py"
    assert config.is_file(), "gunicorn.conf.py must ship with the repository"
    namespace: dict = {}
    exec(compile(config.read_text(encoding="utf-8"), str(config), "exec"), namespace)

    assert namespace["worker_class"] == "gthread", "sync workers serialize every run"
    assert int(namespace["threads"]) >= 4, "three workers are not enough on their own"
    for owned_by_the_unit in ("bind", "workers", "chdir", "access_logfile", "error_logfile"):
        assert (
            owned_by_the_unit not in namespace
        ), f"gunicorn.conf.py must not override --{owned_by_the_unit.replace('_', '-')}"


def test_http_connections_are_pooled() -> None:
    """Every ``requests`` call reuses a connection instead of rebuilding TLS."""
    from apps.core import http_pool

    assert http_pool.is_installed(), "the pooling was not installed at startup"
    first = http_pool._session_factory()
    assert http_pool._session_factory() is first, "a new session per call is the old bug"
    # ``requests.api.request`` closes the session after every call — the pooled
    # factory ignores that, which is what keeps the connections alive.
    first.close()
    assert http_pool._session_factory() is first, "closing dropped the pool"
    # Idempotent: a second install must not wrap the wrapper.
    assert http_pool.install() is True
