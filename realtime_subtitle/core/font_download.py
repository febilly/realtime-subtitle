"""Download the optional Noto Sans CJK subtitle font.

The official file lives on GitHub, which is not reliably reachable from
mainland China, so we probe a set of mirrors (jsDelivr / gh-proxy) and the
official origin at the same time and use whichever answers first, falling
back to the rest on failure. Partial downloads are kept as ``.part`` and
resumed with HTTP Range requests.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)

FONT_FILENAME = "NotoSansCJK-Regular.ttc"
FONT_MAGIC = b"ttcf"
FONT_MIN_BYTES = 5_000_000

_RAW_GITHUB = (
    "https://raw.githubusercontent.com/notofonts/noto-cjk/main/"
    "Sans/OTC/NotoSansCJK-Regular.ttc"
)

# jsDelivr has several equivalent edges that stay reachable in mainland China;
# gh-proxy / ghproxy mirror raw GitHub. The official origin is kept last.
FONT_SOURCES = (
    "https://cdn.jsdelivr.net/gh/notofonts/noto-cjk@main/Sans/OTC/NotoSansCJK-Regular.ttc",
    "https://fastly.jsdelivr.net/gh/notofonts/noto-cjk@main/Sans/OTC/NotoSansCJK-Regular.ttc",
    "https://gcore.jsdelivr.net/gh/notofonts/noto-cjk@main/Sans/OTC/NotoSansCJK-Regular.ttc",
    "https://testingcf.jsdelivr.net/gh/notofonts/noto-cjk@main/Sans/OTC/NotoSansCJK-Regular.ttc",
    "https://gh-proxy.com/" + _RAW_GITHUB,
    "https://ghproxy.net/" + _RAW_GITHUB,
    "https://github.com/notofonts/noto-cjk/raw/main/Sans/OTC/NotoSansCJK-Regular.ttc",
    _RAW_GITHUB,
)

_USER_AGENT = "RealtimeSubtitle"
_PROBE_TIMEOUT = 6.0
_DOWNLOAD_TIMEOUT = 20.0
_CHUNK_SIZE = 64 * 1024


class FontDownloadBusy(Exception):
    """Another font download is already running."""


class _Cancelled(Exception):
    pass


_state_lock = threading.Lock()
_state = {
    "active": False,
    "stage": "idle",
    "done": 0,
    "total": None,
    "source": "",
    "error": None,
    "retrying": False,
}
_cancel_event = threading.Event()


def get_progress() -> dict:
    with _state_lock:
        return dict(_state)


def _update(**fields) -> None:
    with _state_lock:
        _state.update(fields)


def cancel_download() -> bool:
    with _state_lock:
        if not _state["active"]:
            return False
    _cancel_event.set()
    return True


def start_download(target_path: str) -> str:
    """Start downloading the font to *target_path* in a background thread.

    Returns ``"already"`` when a non-empty file is already there, otherwise
    ``"started"``. Raises :class:`FontDownloadBusy` if a download is running.
    """
    if not target_path:
        raise OSError("Font destination is unavailable")
    with _state_lock:
        if _state["active"]:
            raise FontDownloadBusy("A font download is already running")
        if os.path.exists(target_path) and os.path.getsize(target_path) > 0:
            size = os.path.getsize(target_path)
            _state.update(
                active=False,
                stage="done",
                done=size,
                total=size,
                source="",
                error=None,
                retrying=False,
            )
            return "already"
        _cancel_event.clear()
        _state.update(
            active=True,
            stage="source-probe",
            done=0,
            total=None,
            source="",
            error=None,
            retrying=False,
        )
        thread = threading.Thread(
            target=_run_download,
            args=(target_path,),
            daemon=True,
            name="font-download",
        )
    thread.start()
    return "started"


def _probe_source(url: str, timeout: float = _PROBE_TIMEOUT) -> bool:
    """Fetch the first bytes (not the whole file) to check reachability."""
    request = Request(url, headers={"User-Agent": _USER_AGENT, "Range": "bytes=0-3"})
    started = time.monotonic()
    try:
        with urlopen(request, timeout=timeout) as response:
            status = getattr(response, "status", None) or response.getcode()
            if status not in (200, 206):
                return False
            if (response.headers.get_content_type() or "").lower() == "text/html":
                return False
            magic = response.read(4)
        ok = magic[:4] == FONT_MAGIC
        logger.warning(
            "Font source probe: %s %s in %.1fs",
            urlparse(url).netloc,
            "OK" if ok else "unexpected content",
            time.monotonic() - started,
        )
        return ok
    except Exception as exc:
        logger.warning(
            "Font source probe: %s failed after %.1fs: %s",
            urlparse(url).netloc,
            time.monotonic() - started,
            exc,
        )
        return False


def _ordered_sources() -> list[str]:
    """Probe all sources together; return the fastest reachable one first."""
    pool = ThreadPoolExecutor(max_workers=len(FONT_SOURCES), thread_name_prefix="font-probe")
    futures = {pool.submit(_probe_source, url): url for url in FONT_SOURCES}
    ordered: list[str] = []
    try:
        pending = set(futures)
        deadline = time.monotonic() + _PROBE_TIMEOUT + 1.0
        while pending and time.monotonic() < deadline:
            done, pending = wait(
                pending,
                timeout=max(0.0, deadline - time.monotonic()),
                return_when=FIRST_COMPLETED,
            )
            if not done:
                break
            for future in done:
                try:
                    if future.result():
                        ordered.append(futures[future])
                except Exception:
                    pass
            if ordered:
                break
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    if not ordered:
        raise OSError("No font download source is reachable")
    for url in FONT_SOURCES:
        if url not in ordered:
            ordered.append(url)
    return ordered


def _parse_content_range_total(headers) -> int | None:
    value = headers.get("Content-Range") if headers else None
    if not value or "/" not in value:
        return None
    total = value.rsplit("/", 1)[1].strip()
    return int(total) if total.isdigit() else None


def _content_length(headers) -> int | None:
    value = headers.get("Content-Length") if headers else None
    if value and value.strip().isdigit():
        return int(value.strip())
    return None


def _validate_part(part_path: str) -> int:
    size = os.path.getsize(part_path) if os.path.exists(part_path) else 0
    if size < FONT_MIN_BYTES:
        raise OSError("Downloaded font file is too small")
    with open(part_path, "rb") as handle:
        magic = handle.read(4)
    if magic != FONT_MAGIC:
        try:
            os.remove(part_path)
        except OSError:
            pass
        raise OSError("Downloaded file is not a valid Noto Sans CJK font")
    return size


def _download_from_source(url: str, part_path: str, target_path: str) -> int:
    offset = os.path.getsize(part_path) if os.path.exists(part_path) else 0
    headers = {"User-Agent": _USER_AGENT}
    if offset > 0:
        headers["Range"] = f"bytes={offset}-"
    request = Request(url, headers=headers)
    try:
        response = urlopen(request, timeout=_DOWNLOAD_TIMEOUT)
    except HTTPError as exc:
        if exc.code == 416 and offset > 0:
            # The .part may already be complete from an earlier attempt.
            try:
                total = _parse_content_range_total(exc.headers)
            except Exception:
                total = None
            size = _validate_part(part_path)
            if total is None or size >= total:
                os.replace(part_path, target_path)
                return size
        raise

    with response:
        status = getattr(response, "status", None) or response.getcode()
        if (response.headers.get_content_type() or "").lower() == "text/html":
            raise OSError("Download source returned an HTML page")
        if status == 206:
            total = _parse_content_range_total(response.headers)
            mode = "ab"
            done = offset
        elif status == 200:
            total = _content_length(response.headers)
            mode = "wb"
            done = 0
        else:
            raise OSError(f"Unexpected HTTP status {status}")

        _update(stage="download", source=url, total=total, done=done, retrying=False)
        with open(part_path, mode) as handle:
            while True:
                if _cancel_event.is_set():
                    raise _Cancelled()
                chunk = response.read(_CHUNK_SIZE)
                if not chunk:
                    break
                handle.write(chunk)
                done += len(chunk)
                _update(done=done)

    if _cancel_event.is_set():
        raise _Cancelled()
    if total is not None and done < total:
        raise OSError(f"Incomplete download ({done}/{total} bytes)")
    size = _validate_part(part_path)
    os.replace(part_path, target_path)
    return size


def _run_download(target_path: str) -> None:
    part_path = f"{target_path}.part"
    try:
        sources = _ordered_sources()
        errors: list[str] = []
        for index, url in enumerate(sources):
            if _cancel_event.is_set():
                raise _Cancelled()
            if index > 0:
                _update(retrying=True, source=url)
            try:
                size = _download_from_source(url, part_path, target_path)
            except _Cancelled:
                raise
            except Exception as exc:
                errors.append(f"{urlparse(url).netloc}: {exc}")
                _update(retrying=True)
                continue
            _update(
                active=False,
                stage="done",
                done=size,
                total=size,
                source=url,
                error=None,
                retrying=False,
            )
            return
        raise OSError("; ".join(errors) or "All font download sources failed")
    except _Cancelled:
        _update(active=False, stage="cancelled", error=None, retrying=False)
    except Exception as exc:
        logger.warning("Font download failed: %s", exc)
        _update(active=False, stage="error", error=str(exc) or exc.__class__.__name__, retrying=False)
