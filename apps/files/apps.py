"""File-tools app config: warm the heavy imports up in the background.

Importing Pillow, pypdf, pikepdf, python-docx, reportlab and pypdfium2 costs
several hundred milliseconds — and paying it on the *first* file the user
sends is exactly the "the bot feels slow at first" complaint. The warm-up
thread does the imports while the worker is still starting, so a request that
arrives one second later finds them already in ``sys.modules``.

Only third-party libraries are imported here (never Django models), so the
thread cannot race the app registry.
"""

from __future__ import annotations

import logging
import threading
import time

from django.apps import AppConfig

logger = logging.getLogger(__name__)

#: Modules worth pre-importing: everything a file tool touches on its hot path.
WARMUP_MODULES = (
    "PIL.Image",
    "PIL.ImageOps",
    "pypdf",
    "pikepdf",
    "reportlab.pdfgen.canvas",
    "docx",
    "pypdfium2",
    "zipfile",
)


def warm_up() -> None:
    """Import the heavy libraries once, reporting what could not be loaded.

    A missing optional library (``pypdfium2``, ``pikepdf``) is logged at
    debug level, not raised: the tool that needs it raises a friendly Persian
    message at the moment the user asks for it instead.
    """
    slow: list[str] = []
    for name in WARMUP_MODULES:
        try:
            __import__(name)
        except Exception as exc:  # pragma: no cover - depends on the machine
            logger.debug("Warm-up could not import %s: %s", name, exc)
            slow.append(name)

    try:
        import PIL

        version = str(getattr(PIL, "__version__", ""))
        if version.lower().startswith("pillow-simd"):
            logger.info("Pillow-SIMD %s is active — image tools run at SIMD speed.", version)
        else:
            logger.debug(
                "Pillow %s (stock). Pillow-SIMD drops in for faster image tools "
                "(pip install --force-reinstall pillow-simd).",
                version,
            )
    except Exception:  # pragma: no cover - Pillow is a hard dependency
        logger.debug("Pillow version could not be read", exc_info=True)

    if slow:
        logger.debug("Warm-up finished with %d module(s) unavailable", len(slow))


#: Seconds the warm-up waits before importing anything.
#:
#: ``django.setup()`` must return without competing for the GIL, otherwise the
#: "speed-up" makes the worker slower to *boot* than it was before — and boot
#: time is what gunicorn measures before it sends the first request our way.
WARMUP_DELAY = 0.3


def _delayed_warm_up() -> None:
    """Wait for :data:`WARMUP_DELAY` seconds, then run :func:`warm_up`."""
    if WARMUP_DELAY:
        time.sleep(WARMUP_DELAY)
    warm_up()


class FilesConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.files"
    label = "files"
    verbose_name = "ابزار فایل"

    def ready(self) -> None:
        """Start the background import warm-up (once per process)."""
        thread = threading.Thread(target=_delayed_warm_up, name="files-warmup", daemon=True)
        thread.start()


__all__ = ["FilesConfig", "WARMUP_DELAY", "WARMUP_MODULES", "warm_up"]
