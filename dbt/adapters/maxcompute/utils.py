import re
import time
import functools
from typing import Callable, Optional, TypeVar

from dbt.adapters.events.logging import AdapterLogger
from odps.errors import ODPSError, NoSuchObject
from odps.utils import escape_odps_string

from pathlib import Path

# used for this adapter's version and in determining the compatible dbt-core version
VERSION = Path(__file__).parent / "__version__.py"


def _dbt_maxcompute_version() -> str:
    """
    Pull the package version from the main package version file
    """
    attributes: dict[str, str] = {}
    exec(VERSION.read_text(), attributes)
    return attributes["version"]


def quote_string(value: str) -> str:
    return "'" + escape_odps_string(value) + "'"


# Native GetTable escapes table descriptions only. Decode one layer so that
# a literal backslash followed by "n" cannot become a newline on the next read.
_COMMENT_CHARS = {escape_odps_string(ch): ch for ch in '\\"\n\r\t\b\0'}
_COMMENT_ESCAPE = re.compile("|".join(map(re.escape, _COMMENT_CHARS)))


def table_comment_text(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    return _COMMENT_ESCAPE.sub(lambda match: _COMMENT_CHARS[match[0]], raw)


def quote_ref(value: str) -> str:
    value = value.replace("`", "``")
    return f"`{value}`"


def is_schema_not_found(e: ODPSError) -> bool:
    if isinstance(e, NoSuchObject):
        return True
    if "ODPS-0110061" in str(e):
        return True
    if "ODPS-0422155" in str(e):
        return True
    if "ODPS-0420111" in str(e):
        return True
    return False


logger = AdapterLogger("MaxCompute")

T = TypeVar("T")


def retry_on_exception(max_retries=3, delay=1, backoff=2, exceptions=(Exception,), condition=None):
    """
    Decorator for retrying a function if it throws an exception.

    :param max_retries: Maximum number of retries before giving up.
    :param delay: Initial delay between retries in seconds.
    :param backoff: Multiplier applied to delay between retries.
    :param exceptions: Tuple of exceptions to catch. Defaults to base Exception.
    :param condition: Optional function to determine if the exception should trigger a retry.
    """

    def decorator_retry(func):
        @functools.wraps(func)
        def wrapper_retry(*args, **kwargs):
            mtries, mdelay = max_retries, delay
            while mtries > 1:
                try:
                    return func(*args, **kwargs)
                except exceptions as ex:
                    if condition is not None and not condition(ex):
                        raise
                    logger.warning(f"{str(ex)}, Retrying in {mdelay} seconds...")
                    time.sleep(mdelay)
                    mtries -= 1
                    mdelay *= backoff
            return func(*args, **kwargs)

        return wrapper_retry

    return decorator_retry


@retry_on_exception(max_retries=3, delay=0.5, backoff=2, exceptions=(OSError,))
def retry_on_transport_error(operation: Callable[[], T]) -> T:
    """Retry a single idempotent ODPS cleanup operation after transport failures."""

    return operation()
