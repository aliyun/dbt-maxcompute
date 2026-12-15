"""Bounded retries for reads and explicitly keyed offline submissions."""

import random
import re
import time
from typing import Callable, TypeVar

from dbt.adapters.events.logging import AdapterLogger
from odps.errors import ODPSError
from requests import exceptions as http

logger = AdapterLogger("MaxCompute")
T = TypeVar("T")
_SUBMIT_DELAYS = (1, 2, 4, 8)
_READ_DELAYS = (0.25,)
_SUBMIT_WINDOW_SECONDS = 60


def _pending_submission(exc: ODPSError) -> bool:
    # PyODPS can expose the XML Code as StatusInvalid and keep the more
    # specific ODPS code in Message. Other 409s are not safe to retry.
    return exc.code == "ODPS-0424140" or (
        exc.code == "StatusInvalid"
        and exc.status_code == 409
        and bool(exc.args)
        and re.match(r"^(?:StatusInvalid\s+)?ODPS-0424140:", str(exc.args[0])) is not None
    )


def retry_network(
    operation: Callable[[], T],
    phase: str,
    *,
    submission_guid: str = "",
    instance_id: str = "",
) -> T:
    # PyODPS already retries GET. Allow only one extra read after SDK exhaustion.
    delays = _SUBMIT_DELAYS if submission_guid else _READ_DELAYS
    context = f"phase={phase}"
    if submission_guid:
        context += f" guid={submission_guid}"
    if instance_id:
        context += f" instance={instance_id}"
    # Limit when a new POST can start. Never cancel an in-flight request or
    # put a deadline on the lifetime of an already accepted SQL job.
    deadline = time.monotonic() + _SUBMIT_WINDOW_SECONDS if submission_guid else None
    attempt = 0
    while True:
        try:
            return operation()
        except (http.SSLError, http.ProxyError):
            raise
        except (
            http.ConnectionError,
            http.ReadTimeout,
            http.ChunkedEncodingError,
            ConnectionResetError,
            BrokenPipeError,
            ODPSError,
        ) as exc:
            retry_after = 0
            # ODPS ConnectTimeout is also a requests ConnectionError.
            if isinstance(exc, ODPSError) and not isinstance(exc, http.ConnectionError):
                if not submission_guid or not _pending_submission(exc):
                    raise
                headers = getattr(exc, "response_headers", None) or {}
                seconds = headers.get("Retry-After", "")
                if seconds.isdecimal():
                    retry_after = int(seconds)
            if attempt == len(delays):
                logger.warning(f"MaxCompute network retries exhausted: {context}")
                raise
            delay = max(retry_after, delays[attempt]) + random.uniform(0, 0.25)
            if deadline is not None and time.monotonic() + delay >= deadline:
                logger.warning(f"MaxCompute submission retry window exhausted: {context}")
                raise
            logger.warning(
                f"MaxCompute {context} {type(exc).__name__}, "
                f"retry {attempt + 1}/{len(delays)} in {delay:.2f}s"
            )
            time.sleep(delay)
            if deadline is not None and time.monotonic() >= deadline:
                raise
            attempt += 1
