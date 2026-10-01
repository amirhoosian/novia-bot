#!/usr/bin/env python
"""Benchmark the offline file tools — the numbers reported in TASK 9.

Run it from a checkout::

    python scripts/bench_files.py

Every figure is measured **in this machine**, in-process: the platform
connector is a stub and the download is patched, so what is timed is exactly
the code that changed (imports, file handling, PDF/image work) and not the
network. Two numbers per operation:

``cold`` — the first run of a fresh process, the one a user feels right after
a deploy (it pays for every import);
``warm`` — the median of the following runs.

The script adapts to the code it runs on: on a checkout that predates the
format picker, ``/convert`` silently produces its result and the press column
stays empty.
"""

from __future__ import annotations

import io
import os
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.test")

ROOT = Path(__file__).resolve().parents[1]
# ``python scripts/bench_files.py`` puts ``scripts/`` on sys.path, not the
# project root — the imports below need the latter.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
MB = 1024 * 1024
RUNS = 5
SEED = 20261001

#: The stub connector every bench writes into (assigned in :func:`main`), so
#: nothing on the network is ever touched while timing.
CONNECTOR = None

#: Words used to build PDFs of a predictable size with real extractable text.
WORDS = (
    "file tools offline convert document layout persian text extract "
    "compress watermark rotate pages lines number reverse archive"
).split()


def build_pdf(min_bytes: int, *, pad_with_image: bool = True) -> bytes:
    """Build a PDF of at least ``min_bytes`` with real extractable text.

    The file holds a few pages of generated prose — enough for ``/extract``
    to do visible work — and, when ``pad_with_image`` is set, an
    incompressible noise image that carries it to the requested size. The
    result is deterministic, which is what makes a before/after run
    comparable.

    Args:
        min_bytes: Size the finished file must reach.
        pad_with_image: Append the noise image instead of stopping after the
            text (text alone never reaches a megabyte once compressed).

    Returns:
        The PDF bytes.
    """
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    rng = random.Random(SEED)
    page_height = A4[1]
    text_target = min(min_bytes, 200 * 1024)
    padding = 0
    for _attempt in range(4):
        buffer = io.BytesIO()
        pdf = canvas.Canvas(buffer, pagesize=A4)
        y = page_height - 40
        written = 0
        while written < text_target:
            line = " ".join(rng.choice(WORDS) for _ in range(8))
            if y < 40:
                pdf.showPage()
                y = page_height - 40
            pdf.drawString(40, y, line)
            y -= 16
            written += len(line) + 1
        if padding:
            pdf.showPage()
            pdf.drawImage(ImageReader(_noise_png(padding)), 40, 40, width=320, height=320)
        pdf.save()
        payload = buffer.getvalue()
        if len(payload) >= min_bytes or not pad_with_image:
            return payload
        # The text compressed better than estimated: enlarge the image pad.
        padding = int((min_bytes - len(payload)) * 1.05) + 8 * 1024
    return payload


def _noise_png(size: int) -> io.BytesIO:
    """A lossless PNG of roughly ``size`` bytes — random data barely shrinks."""
    from PIL import Image

    rng = random.Random(SEED + 1)
    width = max(1, int((max(size, 1024) // 3) ** 0.5))
    height = max(1, size // (3 * width))
    image = Image.frombytes("RGB", (width, height), rng.randbytes(width * height * 3))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return io.BytesIO(buffer.getvalue())


def _setup() -> tuple:
    """Bring up Django with an isolated test database and media directory."""
    import django

    django.setup()

    from django.conf import settings

    settings.MEDIA_ROOT = tempfile.mkdtemp(prefix="bench-media-")

    from django.test.runner import DiscoverRunner
    from django.test.utils import setup_test_environment

    setup_test_environment()
    runner = DiscoverRunner(verbosity=0, interactive=False)
    return runner, runner.setup_databases()


def _fresh_handler():
    """A command handler whose replies go to the shared stub connector."""
    from apps.bridge.commands import BaleCommandHandler

    handler = BaleCommandHandler.__new__(BaleCommandHandler)
    handler.send_message = lambda chat_id, text: None  # type: ignore[method-assign]
    return handler


def _timed(function, runs: int = RUNS) -> tuple[float, float]:
    """Run ``function`` ``runs`` times and split cold from warm.

    Args:
        function: Callable taking the 0-based iteration index.
        runs: How many times to run it.

    Returns:
        ``(cold_ms, warm_median_ms)``.
    """
    samples: list[float] = []
    for index in range(runs):
        started = time.perf_counter()
        function(index)
        samples.append((time.perf_counter() - started) * 1000)
    warm = statistics.median(samples[1:]) if len(samples) > 1 else samples[0]
    return samples[0], warm


def bench_start() -> tuple[float, float]:
    """``/start`` — the cheapest command, so import cost shows up here."""
    from apps.files.commands import PendingActionStore

    handler = _fresh_handler()

    def run(_index: int) -> None:
        PendingActionStore.clear_all()
        handler.handle_command("1", "2", "/start")

    return _timed(run)


def bench_extract(pdf: bytes) -> tuple[float, float]:
    """/extract on a PDF of ``pdf``'s size."""
    from apps.files.commands import PendingActionStore, handle_document

    handler = _fresh_handler()

    def run(index: int) -> None:
        PendingActionStore.clear_all()
        handler.handle_command("1", "2", "/extract")
        with patch(
            "apps.files.commands._download",
            return_value=(pdf, "bench.pdf", "application/pdf"),
        ):
            handle_document(
                handler,
                "1",
                "2",
                {"file_id": f"bench{index}", "file_name": "bench.pdf", "file_size": len(pdf)},
            )

    return _timed(run)


def bench_convert(pdf: bytes) -> tuple[float, float, float | None, float | None]:
    """/convert PDF→TXT: upload, then (on the picker build) the press."""
    from apps.bridge.callbacks import dispatch_callback
    from apps.files import callbacks as _callbacks  # noqa: F401  registers convert:
    from apps.files.commands import PendingActionStore, handle_document, handle_menu_label

    handler = _fresh_handler()
    stub = CONNECTOR
    uploads: list[float] = []
    presses: list[float] = []

    for index in range(RUNS):
        PendingActionStore.clear_all()
        stub.reset()
        handle_menu_label(handler, "1", "2", "🔄 تبدیل")
        started = time.perf_counter()
        with patch(
            "apps.files.commands._download",
            return_value=(pdf, "bench.pdf", "application/pdf"),
        ):
            handle_document(
                handler,
                "1",
                "2",
                {"file_id": f"c{index}", "file_name": "bench.pdf", "file_size": len(pdf)},
            )
        uploads.append((time.perf_counter() - started) * 1000)

        markup = stub.keyboard_after("فرمت مقصد")
        if markup is None:
            # Old behaviour: the conversion already ran during the upload.
            presses.append(0.0)
            continue
        buttons = {
            str(button.get("text", "")): str(button.get("callback_data", ""))
            for row in markup.get("inline_keyboard", [])
            for button in row
        }
        data = next(value for value in buttons.values() if value.startswith("convert:txt:"))
        started = time.perf_counter()
        with patch("apps.bridge.commands.get_command_handler", return_value=handler):
            dispatch_callback(
                platform="bale",
                callback_data=data,
                callback_query_id="cb1",
                user_id="2",
                chat_id="1",
                message_id="1",
            )
        presses.append((time.perf_counter() - started) * 1000)

    warm_upload = statistics.median(uploads[1:]) if len(uploads) > 1 else uploads[0]
    if all(value == 0.0 for value in presses):
        # No picker: the old build converted during the upload itself.
        return uploads[0], warm_upload, None, None
    warm_press = statistics.median(presses[1:]) if len(presses) > 1 else presses[0]
    return uploads[0], warm_upload, presses[0], warm_press


def bench_compress(pdf: bytes) -> tuple[float, float]:
    """/compress on a PDF of ``pdf``'s size."""
    from apps.files.commands import PendingActionStore, handle_document

    handler = _fresh_handler()

    def run(index: int) -> None:
        PendingActionStore.clear_all()
        handler.handle_command("1", "2", "/compress")
        with patch(
            "apps.files.commands._download",
            return_value=(pdf, "bench.pdf", "application/pdf"),
        ):
            handle_document(
                handler,
                "1",
                "2",
                {"file_id": f"k{index}", "file_name": "bench.pdf", "file_size": len(pdf)},
            )

    return _timed(run)


def bench_ocr() -> tuple[float, float] | None:
    """/ocr on one image — ``None`` when Tesseract is not installed."""
    if shutil.which("tesseract") is None:
        return None
    from apps.files.commands import PendingActionStore, handle_document
    from tests.files.helpers import dim_photo

    handler = _fresh_handler()
    image = dim_photo()

    def run(index: int) -> None:
        PendingActionStore.clear_all()
        handler.handle_command("1", "2", "/ocr")
        with patch("apps.files.commands._download", return_value=(image, "a.png", "image/png")):
            handle_document(
                handler,
                "1",
                "2",
                {"file_id": f"o{index}", "file_name": "a.png", "file_size": len(image)},
            )

    return _timed(run)


def bench_startup(runs: int = 3) -> float:
    """Milliseconds for a fresh process to reach a ready Django app."""
    env = dict(os.environ, DJANGO_SETTINGS_MODULE="config.settings.test")
    samples: list[float] = []
    for _ in range(runs):
        started = time.perf_counter()
        subprocess.run(
            [sys.executable, "-c", "import django; django.setup()"],
            cwd=ROOT,
            env=env,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        samples.append((time.perf_counter() - started) * 1000)
    return statistics.median(samples)


def main() -> None:
    """Measure everything and print a Markdown table ready for the report."""
    started = time.perf_counter()
    runner, old_config = _setup()

    # The result cache would turn run 2..5 into a lookup: disable it so every
    # sample measures real work (both before and after behave the same).
    cache_patch = patch("apps.files.commands.cache_get", return_value=None)
    cache_patch.start()

    global CONNECTOR
    from tests.files.helpers import _StubConnector

    CONNECTOR = _StubConnector()
    connector_patch = patch("apps.platforms.registry.get_connector", return_value=CONNECTOR)
    connector_patch.start()

    try:
        pdf_1mb = build_pdf(MB)
        pdf_2mb = build_pdf(2 * MB)

        rows: list[tuple[str, str, str, str]] = []
        cold, warm = bench_start()
        rows.append(("/start", cold, warm, "stateless command"))
        cold, warm = bench_extract(pdf_1mb)
        rows.append(
            (f"/extract ({len(pdf_1mb) // MB} MB PDF)", cold, warm, "pypdf text extraction")
        )
        up_cold, up_warm, press_cold, press_warm = bench_convert(pdf_1mb)
        if press_cold is None:
            rows.append(("/convert PDF→TXT", up_cold, up_warm, "silent conversion, no picker"))
        else:
            rows.append(("/convert PDF→TXT (upload)", up_cold, up_warm, "upload → format picker"))
            rows.append(("/convert PDF→TXT (press)", press_cold, press_warm, "button → result"))
        cold, warm = bench_compress(pdf_2mb)
        rows.append((f"/compress ({len(pdf_2mb) // MB} MB PDF)", cold, warm, "pikepdf re-save"))
        ocr = bench_ocr()
        if ocr is None:
            rows.append(("/ocr (1 image)", "-", "-", "skipped: tesseract is not installed"))
        else:
            rows.append(("/ocr (1 image)", ocr[0], ocr[1], "tesseract is installed"))
        startup = bench_startup()
        rows.append(("process start-up", startup, startup, "django.setup() in a fresh process"))

        print(f"\nCheckout: {ROOT}")
        print(
            f"Input sizes: /extract PDF {len(pdf_1mb) // MB} MB, /compress PDF {len(pdf_2mb) // MB} MB"
        )
        print(f"Samples per operation: {RUNS} (cold = first, warm = median of the rest)\n")
        print("| Operation | Cold (ms) | Warm (ms) | Notes |")
        print("|---|---:|---:|---|")
        for label, cold, warm, note in rows:
            print(f"| {label} | {_cell(cold)} | {_cell(warm)} | {note} |")
        print(f"\n(total script time {time.perf_counter() - started:.1f} s)")
    finally:
        cache_patch.stop()
        connector_patch.stop()
        runner.teardown_databases(old_config)


def _cell(value: object) -> str:
    """Format one table cell (``-`` for anything not measured)."""
    if isinstance(value, (int, float)):
        return f"{value:.0f}"
    return str(value)


if __name__ == "__main__":
    main()
