"""Structured JSON logging with one log file per module or one log file per trace.

Every log line is a JSON object. Lines marked ``sensitive=True`` are written to a
separate ``sensitive/`` folder so that tools (e.g. coding agents) can be denied
access to that folder alone while still reading everything else.

Two file layouts are supported:

* ``LogMode.MODULE``: ``<log_dir>/<module>.log`` rotated daily with the standard
  library's ``TimedRotatingFileHandler``.
* ``LogMode.TRACE``: ``<log_dir>/traces/<YYYY-MM-DD>/<trace_id>.log``, one file per
  trace. Lines logged with no trace ID go to ``<log_dir>/untraced.log``.

The trace ID and request ID travel through the application in ``contextvars``,
so they reach every function called after ``set_trace_id`` / ``trace_context``
without being passed as arguments. asyncio tasks inherit them automatically;
use ``bind_context`` to carry them into threads.

Example:
    >>> from appdevcommons import configure_logging, get_logger, trace_context
    >>> configure_logging(log_dir="logs", mode="trace", service="billing")
    >>> logger = get_logger(__name__)
    >>> with trace_context():
    ...     logger.info("charged card", context={"amount": 12.5})
    ...     logger.error("card details", context={"last4": "4242"}, sensitive=True)
"""

import contextvars
import json
import logging
import os
import re
import shutil
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterator, MutableMapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from enum import Enum
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from typing import IO, Any, ParamSpec, TypeVar

from appdevcommons.unique_id import UniqueIdGenerator

P = ParamSpec("P")
R = TypeVar("R")

SENSITIVE_DIR_NAME = "sensitive"
TRACES_DIR_NAME = "traces"
UNTRACED_FILE_STEM = "untraced"
LOG_FILE_SUFFIX = ".log"
TRACE_DATE_FORMAT = "%Y-%m-%d"
PRIVATE_FILE_MODE = 0o600
PRIVATE_DIR_MODE = 0o700
# Normal folders get the usual default; the OS umask still narrows it.
DEFAULT_DIR_MODE = 0o777
# Rotate files once a day, at midnight UTC.
ROTATE_WHEN = "midnight"
# Two weeks covers a typical debugging window.
DEFAULT_RETENTION_DAYS = 14
# Sensitive data is kept for less time than normal logs.
DEFAULT_SENSITIVE_RETENTION_DAYS = 7
# Stays well under the usual per-process open-file limit (256 on macOS, 1024 on Linux).
DEFAULT_MAX_OPEN_TRACE_FILES = 128
# Long enough for a W3C traceparent (55 characters) and short enough for a file name.
MAX_ID_LENGTH = 128

# Trace and request IDs may come from HTTP headers, and trace IDs become file
# names, so only a safe character set is accepted (this also blocks "../").
_SAFE_ID_PATTERN = re.compile(rf"^[A-Za-z0-9_-]{{1,{MAX_ID_LENGTH}}}$")
_UNSAFE_FILENAME_CHARS = re.compile(r"[^A-Za-z0-9._-]")

_trace_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "appdevcommons_trace_id", default=None
)
_request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "appdevcommons_request_id", default=None
)


class LogMode(str, Enum):
    """How log lines are split into files."""

    MODULE = "module"
    TRACE = "trace"


@dataclass(frozen=True)
class LogConfig:
    """Settings applied by ``configure_logging``."""

    log_dir: Path
    mode: LogMode
    service: str | None
    env: str | None
    level: int
    retention_days: int
    sensitive_retention_days: int
    max_open_trace_files: int


# ---------------------------------------------------------------------------
# Trace / request context
# ---------------------------------------------------------------------------


def _validate_id(value: str, id_name: str) -> str:
    if not _SAFE_ID_PATTERN.match(value):
        raise ValueError(
            f"Invalid {id_name} {value!r}: use 1-{MAX_ID_LENGTH} characters of letters, "
            "digits, '-' or '_'"
        )
    return value


def set_trace_id(trace_id: str | None = None) -> str:
    """
    Set the trace ID for the current context, generating one if not given.

    Call this once at an entry point (API handler, CLI command, job). Every
    function called afterwards in the same context logs with this trace ID.

    Args:
        trace_id: The trace ID to use, e.g. read from an incoming request header.
            If None, a new random ID is generated.

    Returns:
        str: The trace ID now in effect.

    Raises:
        ValueError: If trace_id contains characters other than letters, digits,
            '-' or '_', or is longer than 128 characters.

    Example:
        >>> trace_id = set_trace_id()
        >>> get_trace_id() == trace_id
        True
    """
    value = _validate_id(trace_id, "trace_id") if trace_id else UniqueIdGenerator.generate_id()
    _trace_id_var.set(value)
    return value


def get_trace_id() -> str | None:
    """
    Return the trace ID of the current context.

    Returns:
        str | None: The trace ID, or None if none was set.
    """
    return _trace_id_var.get()


def set_request_id(request_id: str | None = None) -> str:
    """
    Set the request ID for the current context, generating one if not given.

    Args:
        request_id: The request ID to use. If None, a new random ID is generated.

    Returns:
        str: The request ID now in effect.

    Raises:
        ValueError: If request_id contains characters other than letters, digits,
            '-' or '_', or is longer than 128 characters.
    """
    value = (
        _validate_id(request_id, "request_id") if request_id else UniqueIdGenerator.generate_id()
    )
    _request_id_var.set(value)
    return value


def get_request_id() -> str | None:
    """
    Return the request ID of the current context.

    Returns:
        str | None: The request ID, or None if none was set.
    """
    return _request_id_var.get()


@contextmanager
def trace_context(trace_id: str | None = None, request_id: str | None = None) -> Iterator[str]:
    """
    Set a trace ID and request ID for the duration of a ``with`` block.

    The previous values are restored when the block exits.

    Args:
        trace_id: The trace ID to use. If None, a new one is generated.
        request_id: The request ID to use. If None, a new one is generated.

    Yields:
        str: The trace ID in effect inside the block.

    Example:
        >>> with trace_context("abc123") as trace_id:
        ...     trace_id
        'abc123'
        >>> get_trace_id() is None
        True
    """
    trace_value = (
        _validate_id(trace_id, "trace_id") if trace_id else UniqueIdGenerator.generate_id()
    )
    request_value = (
        _validate_id(request_id, "request_id") if request_id else UniqueIdGenerator.generate_id()
    )
    trace_token = _trace_id_var.set(trace_value)
    request_token = _request_id_var.set(request_value)
    try:
        yield trace_value
    finally:
        _request_id_var.reset(request_token)
        _trace_id_var.reset(trace_token)


def bind_context(fn: Callable[P, R]) -> Callable[P, R]:
    """
    Wrap a function so it runs with the caller's current trace and request IDs.

    New threads do not inherit ``contextvars``. Wrap the target before handing it
    to a thread or executor so its logs keep the trace ID. The context is
    captured when ``bind_context`` is called, and each call runs in its own copy,
    so the wrapper is safe to use from several threads at once.

    Args:
        fn: The function to wrap.

    Returns:
        Callable: A function with the same signature that runs fn in the
            captured context.

    Example:
        >>> from concurrent.futures import ThreadPoolExecutor
        >>> with trace_context("abc123"):
        ...     with ThreadPoolExecutor() as pool:
        ...         pool.submit(bind_context(get_trace_id)).result()
        'abc123'
    """
    captured_context = contextvars.copy_context()

    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        return captured_context.copy().run(fn, *args, **kwargs)

    return wrapper


# ---------------------------------------------------------------------------
# Formatting and redaction
# ---------------------------------------------------------------------------


class Redactor:
    """Masks common secrets in log text that is not marked sensitive."""

    REDACTED = "[REDACTED]"
    _TEXT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
        (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9\-._~+/]+=*"), "Bearer [REDACTED]"),
        (
            re.compile(r"(?i)\b(password|passwd|secret|api[_-]?key|token)\b(\s*[=:]\s*)\S+"),
            r"\1\2[REDACTED]",
        ),
        (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[REDACTED_EMAIL]"),
        # Card numbers are 13-19 digits: 12-18 digits (each optionally followed by a
        # space or dash) plus a final digit.
        (re.compile(r"\b(?:\d[ -]?){12,18}\d\b"), "[REDACTED_CARD]"),
    )
    _SENSITIVE_KEY = re.compile(r"(?i)password|passwd|secret|token|api[_-]?key|authorization|ssn")

    @staticmethod
    def redact_text(text: str) -> str:
        """
        Mask bearer tokens, key=value secrets, emails and card numbers in text.

        Args:
            text: The text to scrub.

        Returns:
            str: The text with matches replaced by redaction markers.

        Example:
            >>> Redactor.redact_text("login a@b.com password=hunter2")
            'login [REDACTED_EMAIL] password=[REDACTED]'
        """
        for pattern, replacement in Redactor._TEXT_PATTERNS:
            text = pattern.sub(replacement, text)
        return text

    @staticmethod
    def redact_value(value: Any) -> Any:
        """
        Recursively scrub strings in a value, masking whole values under secret keys.

        Args:
            value: A string, dict, list, tuple or other value.

        Returns:
            Any: A scrubbed copy; non-string scalars are returned unchanged.
        """
        if isinstance(value, str):
            return Redactor.redact_text(value)
        if isinstance(value, dict):
            return {
                key: (
                    Redactor.REDACTED
                    if Redactor._SENSITIVE_KEY.search(str(key))
                    else Redactor.redact_value(item)
                )
                for key, item in value.items()
            }
        if isinstance(value, (list, tuple)):
            return [Redactor.redact_value(item) for item in value]
        return value


def _format_timestamp(moment: datetime) -> str:
    utc = moment.astimezone(timezone.utc)
    return utc.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _to_utc(moment: datetime | None) -> datetime | None:
    if moment is None:
        return None
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


class JsonFormatter(logging.Formatter):
    """Formats a log record as a single-line JSON object."""

    def __init__(self, service: str | None, env: str | None, redact: bool) -> None:
        """
        Args:
            service: Service name written on every line.
            env: Environment name (e.g. "prod") written on every line.
            redact: Whether to scrub message, context and exception text.
        """
        super().__init__()
        self._service = service
        self._env = env
        self._redact = redact

    def format(self, record: logging.LogRecord) -> str:
        """
        Serialize a record to JSON.

        Args:
            record: The record to format.

        Returns:
            str: One line of JSON with no trailing newline.
        """
        log_time = datetime.fromtimestamp(record.created, tz=timezone.utc)
        event_time = getattr(record, "event_timestamp", None) or log_time
        # Gather the free-text fields that may hold secrets.
        text_fields = self._collect_text_fields(record)
        # Mask secrets in them unless this is a sensitive log file.
        if self._redact:
            text_fields = self._redact_text_fields(text_fields)
        message, context, exception, stack = text_fields

        # Build the JSON line.
        log_line: dict[str, Any] = {
            "log_id": UniqueIdGenerator.generate_id(),
            "event_timestamp": _format_timestamp(event_time),
            "log_timestamp": _format_timestamp(log_time),
            "level": record.levelname,
            "message": message,
            "trace_id": getattr(record, "trace_id", None),
            "request_id": getattr(record, "request_id", None),
            "service": self._service,
            "env": self._env,
            "logger": record.name,
            "file": record.filename,
            "function": record.funcName,
            "line": record.lineno,
            "context": context,
        }
        if exception:
            log_line["exception"] = exception
        if stack:
            log_line["stack"] = stack
        return json.dumps(log_line, default=str, ensure_ascii=False)

    def _collect_text_fields(
        self, record: logging.LogRecord
    ) -> tuple[str, Any, str | None, str | None]:
        """Return the record's message, context, exception text and stack text."""
        message = record.getMessage()
        context = getattr(record, "context", None)
        exception = self.formatException(record.exc_info) if record.exc_info else None
        stack = self.formatStack(record.stack_info) if record.stack_info else None
        return message, context, exception, stack

    @staticmethod
    def _redact_text_fields(
        text_fields: tuple[str, Any, str | None, str | None],
    ) -> tuple[str, Any, str | None, str | None]:
        """Mask secrets in message, context, exception text and stack text."""
        message, context, exception, stack = text_fields
        return (
            Redactor.redact_text(message),
            Redactor.redact_value(context),
            Redactor.redact_text(exception) if exception else None,
            Redactor.redact_text(stack) if stack else None,
        )


# ---------------------------------------------------------------------------
# Filters and handlers
# ---------------------------------------------------------------------------


class _SensitivityFilter(logging.Filter):
    """Passes only sensitive records, or only non-sensitive records."""

    def __init__(self, sensitive: bool) -> None:
        super().__init__()
        self._sensitive = sensitive

    def filter(self, record: logging.LogRecord) -> bool:
        return bool(getattr(record, "sensitive", False)) == self._sensitive


class _HasTraceFilter(logging.Filter):
    """Passes only records with a trace ID, or only records without one."""

    def __init__(self, has_trace: bool) -> None:
        super().__init__()
        self._has_trace = has_trace

    def filter(self, record: logging.LogRecord) -> bool:
        return bool(getattr(record, "trace_id", None)) == self._has_trace


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _safe_filename(name: str) -> str:
    return _UNSAFE_FILENAME_CHARS.sub("_", name) or "_"


def _open_log_file(path: Path, private: bool) -> IO[str]:
    if not private:
        return open(path, "a", encoding="utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, PRIVATE_FILE_MODE)
    os.chmod(path, PRIVATE_FILE_MODE)
    return open(fd, "a", encoding="utf-8")


class _PrivateTimedRotatingFileHandler(TimedRotatingFileHandler):
    """A ``TimedRotatingFileHandler`` whose files are readable by the owner only."""

    def _open(self) -> IO[str]:  # type: ignore[override]
        return _open_log_file(Path(self.baseFilename), private=True)


class TraceFileHandler(logging.Handler):
    """
    Writes each record to ``<base_dir>/<YYYY-MM-DD>/<trace_id>.log``.

    The date folder is the UTC date when the trace's file is first created. A
    trace still running after midnight keeps writing to the previous day's
    file; one running longer than that is split. A small LRU cache keeps the
    most recently used files open so many concurrent traces do not exhaust
    file descriptors.
    """

    def __init__(self, base_dir: Path, private: bool, max_open_files: int) -> None:
        """
        Args:
            base_dir: Folder that holds the date folders.
            private: Whether files are created readable by the owner only.
            max_open_files: How many trace files to keep open at once.
        """
        super().__init__()
        self._base_dir = base_dir
        self._private = private
        self._max_open_files = max_open_files
        self._streams: OrderedDict[Path, IO[str]] = OrderedDict()

    @property
    def private(self) -> bool:
        """Whether this handler writes owner-only (sensitive) files."""
        return self._private

    def emit(self, record: logging.LogRecord) -> None:
        """
        Append the formatted record to its trace's file.

        Args:
            record: The record to write; it must carry a ``trace_id`` attribute.
        """
        try:
            stream = self._get_or_open_trace_file(str(getattr(record, "trace_id", "")))
            stream.write(self.format(record) + "\n")
            stream.flush()
        except Exception:
            self.handleError(record)

    def close(self) -> None:
        """Close every open trace file."""
        self.acquire()
        try:
            for stream in self._streams.values():
                stream.close()
            self._streams.clear()
        finally:
            self.release()
        super().close()

    def _trace_file_path(self, trace_id: str) -> Path:
        now = _utc_now()
        filename = f"{_safe_filename(trace_id)}{LOG_FILE_SUFFIX}"
        today = self._base_dir / now.strftime(TRACE_DATE_FORMAT) / filename
        if today in self._streams or today.exists():
            return today
        yesterday = (
            self._base_dir / (now - timedelta(days=1)).strftime(TRACE_DATE_FORMAT) / filename
        )
        if yesterday in self._streams or yesterday.exists():
            return yesterday
        return today

    def _get_or_open_trace_file(self, trace_id: str) -> IO[str]:
        path = self._trace_file_path(trace_id)
        # Reuse the file if it is already open, marking it most recently used.
        stream = self._streams.get(path)
        if stream is not None:
            self._streams.move_to_end(path)
            return stream
        # Otherwise open it, then close the oldest files beyond the limit.
        stream = self._open_trace_file(path)
        self._close_least_recent_files()
        return stream

    def _open_trace_file(self, path: Path) -> IO[str]:
        dir_mode = PRIVATE_DIR_MODE if self._private else DEFAULT_DIR_MODE
        path.parent.mkdir(mode=dir_mode, parents=True, exist_ok=True)
        stream = _open_log_file(path, self._private)
        self._streams[path] = stream
        return stream

    def _close_least_recent_files(self) -> None:
        while len(self._streams) > self._max_open_files:
            _, oldest = self._streams.popitem(last=False)
            oldest.close()


# ---------------------------------------------------------------------------
# Logger
# ---------------------------------------------------------------------------


class AppLogger(logging.LoggerAdapter):
    """
    Logger returned by ``get_logger``.

    Supports the usual ``debug``/``info``/``warning``/``error``/``exception``/
    ``critical`` methods, plus these keyword arguments on each:

    * ``sensitive``: route the line to the ``sensitive/`` folder instead.
    * ``event_timestamp``: when the event happened (a ``datetime``; naive values
      are treated as UTC). Defaults to the time the line is logged.
    * ``context``: a dict of structured fields written under ``"context"``.
    """

    def process(
        self, msg: Any, kwargs: MutableMapping[str, Any]
    ) -> tuple[Any, MutableMapping[str, Any]]:
        """
        Move the custom keyword arguments and current trace context into ``extra``.

        Args:
            msg: The log message.
            kwargs: Keyword arguments of the log call.

        Returns:
            tuple: The message and the keyword arguments for the underlying logger.
        """
        extra = dict(kwargs.get("extra") or {})
        extra["sensitive"] = bool(kwargs.pop("sensitive", False))
        extra["event_timestamp"] = _to_utc(kwargs.pop("event_timestamp", None))
        extra["context"] = kwargs.pop("context", None)
        extra["trace_id"] = get_trace_id()
        extra["request_id"] = get_request_id()
        kwargs["extra"] = extra
        return msg, kwargs


_lock = threading.RLock()
_config: LogConfig | None = None
# Logger name -> file stem (the group, or the logger name).
_file_stem_by_logger_name: dict[str, str] = {}
# File stem -> handlers (module mode), or "" -> shared handlers (trace mode).
_handlers_by_file_stem: dict[str, list[logging.Handler]] = {}

_SHARED_HANDLERS_KEY = ""


def _build_daily_file_handler(
    path: Path, retention_days: int, private: bool
) -> TimedRotatingFileHandler:
    handler_class = _PrivateTimedRotatingFileHandler if private else TimedRotatingFileHandler
    return handler_class(
        path,
        when=ROTATE_WHEN,
        utc=True,
        backupCount=retention_days,
        encoding="utf-8",
        delay=True,
    )


def _build_module_handlers(config: LogConfig, file_stem: str) -> list[logging.Handler]:
    filename = f"{_safe_filename(file_stem)}{LOG_FILE_SUFFIX}"
    normal = _build_daily_file_handler(
        config.log_dir / filename, config.retention_days, private=False
    )
    sensitive = _build_daily_file_handler(
        config.log_dir / SENSITIVE_DIR_NAME / filename,
        config.sensitive_retention_days,
        private=True,
    )
    normal.addFilter(_SensitivityFilter(sensitive=False))
    sensitive.addFilter(_SensitivityFilter(sensitive=True))
    return [normal, sensitive]


def _build_trace_handlers(config: LogConfig) -> list[logging.Handler]:
    untraced_filename = f"{UNTRACED_FILE_STEM}{LOG_FILE_SUFFIX}"
    traced_normal = TraceFileHandler(
        config.log_dir / TRACES_DIR_NAME, private=False, max_open_files=config.max_open_trace_files
    )
    traced_sensitive = TraceFileHandler(
        config.log_dir / SENSITIVE_DIR_NAME / TRACES_DIR_NAME,
        private=True,
        max_open_files=config.max_open_trace_files,
    )
    untraced_normal = _build_daily_file_handler(
        config.log_dir / untraced_filename, config.retention_days, private=False
    )
    untraced_sensitive = _build_daily_file_handler(
        config.log_dir / SENSITIVE_DIR_NAME / untraced_filename,
        config.sensitive_retention_days,
        private=True,
    )
    for handler, sensitive, has_trace in (
        (traced_normal, False, True),
        (traced_sensitive, True, True),
        (untraced_normal, False, False),
        (untraced_sensitive, True, False),
    ):
        handler.addFilter(_SensitivityFilter(sensitive=sensitive))
        handler.addFilter(_HasTraceFilter(has_trace=has_trace))
    return [traced_normal, traced_sensitive, untraced_normal, untraced_sensitive]


def _apply_formatters(config: LogConfig, handlers: list[logging.Handler]) -> None:
    for handler in handlers:
        private = isinstance(handler, _PrivateTimedRotatingFileHandler) or (
            isinstance(handler, TraceFileHandler) and handler.private
        )
        handler.setFormatter(JsonFormatter(config.service, config.env, redact=not private))


def _get_or_build_handlers(config: LogConfig, file_stem: str) -> list[logging.Handler]:
    handlers_key = _SHARED_HANDLERS_KEY if config.mode is LogMode.TRACE else file_stem
    if handlers_key not in _handlers_by_file_stem:
        if config.mode is LogMode.TRACE:
            handlers = _build_trace_handlers(config)
        else:
            handlers = _build_module_handlers(config, file_stem)
        _apply_formatters(config, handlers)
        _handlers_by_file_stem[handlers_key] = handlers
    return _handlers_by_file_stem[handlers_key]


def _attach_file_handlers(config: LogConfig, name: str, file_stem: str) -> logging.Logger:
    stdlib_logger = logging.getLogger(name)
    stdlib_logger.setLevel(config.level)
    stdlib_logger.propagate = False
    for handler in _get_or_build_handlers(config, file_stem):
        if handler not in stdlib_logger.handlers:
            stdlib_logger.addHandler(handler)
    return stdlib_logger


def _detach_and_close_handlers() -> None:
    all_handlers = [handler for handlers in _handlers_by_file_stem.values() for handler in handlers]
    for name in _file_stem_by_logger_name:
        stdlib_logger = logging.getLogger(name)
        for handler in all_handlers:
            stdlib_logger.removeHandler(handler)
    for handler in all_handlers:
        handler.close()
    _handlers_by_file_stem.clear()


def _validate_counts(**counts: int) -> None:
    for label, count in counts.items():
        if count < 1:
            raise ValueError(f"{label} must be at least 1, got {count}")


def _create_log_dirs(config: LogConfig) -> None:
    config.log_dir.mkdir(parents=True, exist_ok=True)
    sensitive_dir = config.log_dir / SENSITIVE_DIR_NAME
    sensitive_dir.mkdir(mode=PRIVATE_DIR_MODE, exist_ok=True)
    os.chmod(sensitive_dir, PRIVATE_DIR_MODE)


def _reattach_registered_loggers(config: LogConfig) -> None:
    for name, file_stem in _file_stem_by_logger_name.items():
        _attach_file_handlers(config, name, file_stem)


def configure_logging(
    log_dir: str | Path = "logs",
    mode: LogMode | str = LogMode.MODULE,
    service: str | None = None,
    env: str | None = None,
    level: int | str = logging.INFO,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    sensitive_retention_days: int = DEFAULT_SENSITIVE_RETENTION_DAYS,
    max_open_trace_files: int = DEFAULT_MAX_OPEN_TRACE_FILES,
) -> LogConfig:
    """
    Configure where and how logs are written. Call once at application startup.

    Calling it again closes the current files and moves every logger already
    returned by ``get_logger`` to the new settings. If it is never called,
    ``get_logger`` applies the defaults.

    Args:
        log_dir: Folder for log files. Sensitive logs go to ``<log_dir>/sensitive``.
        mode: ``"module"`` for one file per module, ``"trace"`` for one file per trace.
        service: Service name written on every line.
        env: Environment name written on every line.
        level: Minimum level written, e.g. ``logging.DEBUG`` or ``"DEBUG"``.
        retention_days: Days of normal logs to keep (at least 1).
        sensitive_retention_days: Days of sensitive logs to keep (at least 1).
        max_open_trace_files: Trace files kept open at once in trace mode (at least 1).

    Returns:
        LogConfig: The settings now in effect.

    Raises:
        ValueError: If mode is unknown or a count is below 1.

    Example:
        >>> configure_logging(log_dir="logs", mode="trace", service="billing", env="prod")
    """
    # Reject retention and file limits below 1.
    _validate_counts(
        retention_days=retention_days,
        sensitive_retention_days=sensitive_retention_days,
        max_open_trace_files=max_open_trace_files,
    )
    # Collect the settings.
    config = LogConfig(
        log_dir=Path(log_dir),
        mode=LogMode(mode),
        service=service,
        env=env,
        level=logging._checkLevel(level),  # type: ignore[attr-defined]
        retention_days=retention_days,
        sensitive_retention_days=sensitive_retention_days,
        max_open_trace_files=max_open_trace_files,
    )
    with _lock:
        global _config
        # Close the files of any earlier configuration.
        _detach_and_close_handlers()
        _config = config
        # Create the log folder and the owner-only sensitive folder.
        _create_log_dirs(config)
        # Move loggers already returned by get_logger to the new settings.
        _reattach_registered_loggers(config)
        # Delete trace folders past their retention.
        if config.mode is LogMode.TRACE:
            cleanup_expired_traces()
    return config


def get_logger(name: str, group: str | None = None) -> AppLogger:
    """
    Return the logger for a module, creating its log files on first write.

    Args:
        name: Logger name; pass ``__name__``. In module mode this names the file.
        group: Optional file name shared by several modules in module mode, e.g.
            ``"payments"``. The group given on the first call for a name is kept.

    Returns:
        AppLogger: A logger that accepts ``sensitive``, ``event_timestamp`` and
            ``context`` keyword arguments.

    Example:
        >>> logger = get_logger(__name__)
        >>> logger.info("started", context={"version": "1.2.0"})
    """
    with _lock:
        config = _config or configure_logging()
        file_stem = _file_stem_by_logger_name.setdefault(name, group or name)
        stdlib_logger = _attach_file_handlers(config, name, file_stem)
    return AppLogger(stdlib_logger, {})


def shutdown_logging() -> None:
    """Close all log files, detach handlers and forget the configuration."""
    global _config
    with _lock:
        _detach_and_close_handlers()
        _file_stem_by_logger_name.clear()
        _config = None


def cleanup_expired_traces(now: datetime | None = None) -> list[Path]:
    """
    Delete trace date folders older than the retention period.

    Runs automatically when trace mode is configured; call it periodically in
    long-running services. Normal and sensitive traces use their own retention.

    Args:
        now: The current time, for testing. Defaults to the current UTC time.

    Returns:
        list[Path]: The folders that were deleted.
    """
    with _lock:
        config = _config
    if config is None:
        return []
    today = (now or _utc_now()).astimezone(timezone.utc).date()
    removed: list[Path] = []
    for traces_dir, retention_days in (
        (config.log_dir / TRACES_DIR_NAME, config.retention_days),
        (config.log_dir / SENSITIVE_DIR_NAME / TRACES_DIR_NAME, config.sensitive_retention_days),
    ):
        cutoff = today - timedelta(days=retention_days)
        removed.extend(_delete_date_folders_before(traces_dir, cutoff))
    return removed


def _delete_date_folders_before(traces_dir: Path, cutoff: date) -> list[Path]:
    if not traces_dir.is_dir():
        return []
    removed: list[Path] = []
    for date_folder in traces_dir.iterdir():
        folder_date = _parse_trace_date(date_folder.name)
        if date_folder.is_dir() and folder_date is not None and folder_date < cutoff:
            shutil.rmtree(date_folder)
            removed.append(date_folder)
    return removed


def _parse_trace_date(name: str) -> date | None:
    try:
        return datetime.strptime(name, TRACE_DATE_FORMAT).date()
    except ValueError:
        return None
