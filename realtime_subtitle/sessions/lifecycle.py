"""Non-blocking helpers for stopping, draining and restarting recognition sessions.

Session ``stop()`` implementations join their run thread with a bounded timeout
(``LocalInferenceSession`` may still be draining a slow finalization).  Callers
must run ``stop()`` off the event loop and then wait asynchronously for that
previous run thread to exit before reusing the same session instance.
"""
from __future__ import annotations

import asyncio
import time

# stop() itself already joins for up to ~15s.  This is the extra budget for a
# slow finalization to finish draining before a restart reuses the session.
DEFAULT_DRAIN_TIMEOUT_SECONDS = 60.0
_DRAIN_POLL_SECONDS = 0.2
_START_RETRY_DELAY_SECONDS = 0.05


def thread_is_alive(thread) -> bool:
    """Return whether ``thread`` is a live threading-like object.

    Non-thread attributes (for example MagicMock attributes on test doubles)
    are treated as not running.
    """
    if thread is None:
        return False
    is_alive = getattr(thread, "is_alive", None)
    if not callable(is_alive):
        return False
    try:
        return is_alive() is True
    except Exception:
        return False


def session_thread(session):
    if session is None:
        return None
    return getattr(session, "thread", None)


def session_thread_is_alive(session) -> bool:
    return thread_is_alive(session_thread(session))


async def wait_for_session_thread_exit(
    session,
    *,
    timeout: float = DEFAULT_DRAIN_TIMEOUT_SECONDS,
) -> bool:
    """Wait off the event loop until the session's run thread has exited.

    Returns True when no run thread is alive (or one finishes within the
    timeout), False when it is still draining after ``timeout``.
    """
    deadline = time.monotonic() + max(0.0, float(timeout))
    while True:
        thread = session_thread(session)
        if not thread_is_alive(thread):
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        join = getattr(thread, "join", None)
        if not callable(join):
            return True
        try:
            await asyncio.to_thread(join, min(remaining, _DRAIN_POLL_SECONDS))
        except RuntimeError:
            # join() rejects joining the current thread.  The caller is on the
            # event loop, so this only happens for malformed test doubles.
            return not thread_is_alive(thread)


async def stop_session(
    session,
    *,
    timeout: float = DEFAULT_DRAIN_TIMEOUT_SECONDS,
) -> bool:
    """Stop a session in a worker thread and wait for a bounded drain.

    Returns False if the previous run thread is still alive after ``timeout``.
    """
    stop = getattr(session, "stop", None)
    if callable(stop):
        await asyncio.to_thread(stop)
    return await wait_for_session_thread_exit(session, timeout=timeout)


async def start_session_when_stopped(
    session,
    *args,
    timeout: float = DEFAULT_DRAIN_TIMEOUT_SECONDS,
    **kwargs,
) -> bool:
    """Start ``session`` after its previous run thread has fully exited.

    Both the drain wait and ``start()`` run off the event loop so a slow local
    model check or drain never freezes other HTTP/WebSocket traffic.  A start
    that raced with the old thread exiting is retried until the timeout.
    """
    deadline = time.monotonic() + max(0.0, float(timeout))
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        if not await wait_for_session_thread_exit(session, timeout=remaining):
            return False
        started = await asyncio.to_thread(session.start, *args, **kwargs)
        if started is not False:
            return True
        if not session_thread_is_alive(session):
            return False
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(_START_RETRY_DELAY_SECONDS)


async def resume_session_when_stopped(
    session,
    *args,
    timeout: float = DEFAULT_DRAIN_TIMEOUT_SECONDS,
    **kwargs,
) -> bool:
    """Resume a paused session after its previous run thread has exited."""
    deadline = time.monotonic() + max(0.0, float(timeout))
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        if not await wait_for_session_thread_exit(session, timeout=remaining):
            return False
        resumed = await asyncio.to_thread(session.resume, *args, **kwargs)
        if resumed is not False:
            return True
        if not session_thread_is_alive(session):
            return False
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(_START_RETRY_DELAY_SECONDS)
