"""Tests for the structured logger."""

import asyncio
import json
import logging
import stat
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from appdevcommons import (
    LogMode,
    bind_context,
    cleanup_expired_traces,
    configure_logging,
    get_logger,
    get_request_id,
    get_trace_id,
    set_trace_id,
    shutdown_logging,
    trace_context,
)
from appdevcommons.logger import Redactor


def read_log_lines(path: Path) -> list[dict]:
    """Read a JSON Lines log file."""
    return [json.loads(line) for line in path.read_text().splitlines()]


def find_trace_file(root: Path, trace_id: str) -> Path:
    """Find a trace file in any date folder under root."""
    matches = list(root.glob(f"*/{trace_id}.log"))
    assert len(matches) == 1, matches
    return matches[0]


@pytest.fixture(autouse=True)
def reset_logging():
    """Start and end every test with no logging configuration."""
    shutdown_logging()
    yield
    shutdown_logging()


@pytest.fixture
def module_log_dir(tmp_path: Path) -> Path:
    configure_logging(log_dir=tmp_path, mode="module", service="svc", env="test")
    return tmp_path


@pytest.fixture
def trace_log_dir(tmp_path: Path) -> Path:
    configure_logging(log_dir=tmp_path, mode=LogMode.TRACE, service="svc", env="test")
    return tmp_path


class TestModuleMode:
    """One log file per module."""

    def test_each_module_gets_its_own_file(self, module_log_dir: Path):
        get_logger("app.billing").info("billing line")
        get_logger("app.users").info("users line")

        assert read_log_lines(module_log_dir / "app.billing.log")[0]["message"] == "billing line"
        assert read_log_lines(module_log_dir / "app.users.log")[0]["message"] == "users line"

    def test_group_shares_one_file(self, module_log_dir: Path):
        get_logger("app.billing", group="payments").info("one")
        get_logger("app.refunds", group="payments").info("two")

        lines = read_log_lines(module_log_dir / "payments.log")
        assert [line["message"] for line in lines] == ["one", "two"]
        assert [line["logger"] for line in lines] == ["app.billing", "app.refunds"]

    def test_line_has_all_fields(self, module_log_dir: Path):
        get_logger("app.fields").info("hello %s", "world", context={"amount": 12.5})

        line = read_log_lines(module_log_dir / "app.fields.log")[0]
        assert len(line["log_id"]) == 32
        assert line["message"] == "hello world"
        assert line["level"] == "INFO"
        assert line["service"] == "svc"
        assert line["env"] == "test"
        assert line["logger"] == "app.fields"
        assert line["file"] == "test_logger.py"
        assert line["function"] == "test_line_has_all_fields"
        assert isinstance(line["line"], int)
        assert line["context"] == {"amount": 12.5}
        assert line["log_timestamp"].endswith("Z")

    def test_event_timestamp_defaults_to_log_timestamp(self, module_log_dir: Path):
        get_logger("app.ts").info("no event time")

        line = read_log_lines(module_log_dir / "app.ts.log")[0]
        assert line["event_timestamp"] == line["log_timestamp"]

    def test_explicit_event_timestamp(self, module_log_dir: Path):
        aware = datetime(2026, 1, 2, 3, 4, 5, 678000, tzinfo=timezone(timedelta(hours=9)))
        naive = datetime(2026, 1, 2, 3, 4, 5)
        logger = get_logger("app.ts")
        logger.info("aware", event_timestamp=aware)
        logger.info("naive", event_timestamp=naive)

        lines = read_log_lines(module_log_dir / "app.ts.log")
        assert lines[0]["event_timestamp"] == "2026-01-01T18:04:05.678Z"
        assert lines[1]["event_timestamp"] == "2026-01-02T03:04:05.000Z"

    def test_level_filtering(self, tmp_path: Path):
        configure_logging(log_dir=tmp_path, level="WARNING")
        logger = get_logger("app.level")
        logger.info("dropped")
        logger.warning("kept")

        assert [line["message"] for line in read_log_lines(tmp_path / "app.level.log")] == ["kept"]

    def test_debug_level(self, tmp_path: Path):
        configure_logging(log_dir=tmp_path, level=logging.DEBUG)
        get_logger("app.debug").debug("debug line")

        assert read_log_lines(tmp_path / "app.debug.log")[0]["level"] == "DEBUG"

    def test_exception_is_recorded(self, module_log_dir: Path):
        logger = get_logger("app.err")
        try:
            raise RuntimeError("boom")
        except RuntimeError:
            logger.exception("failed")

        line = read_log_lines(module_log_dir / "app.err.log")[0]
        assert line["level"] == "ERROR"
        assert "RuntimeError: boom" in line["exception"]

    def test_repeated_get_logger_does_not_duplicate_lines(self, module_log_dir: Path):
        get_logger("app.dup")
        get_logger("app.dup").info("once")

        assert len(read_log_lines(module_log_dir / "app.dup.log")) == 1

    def test_files_are_not_created_until_written(self, module_log_dir: Path):
        get_logger("app.lazy")

        assert not (module_log_dir / "app.lazy.log").exists()
        assert not (module_log_dir / "sensitive" / "app.lazy.log").exists()

    def test_reconfigure_moves_existing_loggers(self, tmp_path: Path):
        configure_logging(log_dir=tmp_path / "first")
        logger = get_logger("app.move")
        logger.info("first")
        configure_logging(log_dir=tmp_path / "second")
        logger.info("second")

        assert read_log_lines(tmp_path / "first" / "app.move.log")[0]["message"] == "first"
        assert read_log_lines(tmp_path / "second" / "app.move.log")[0]["message"] == "second"

    def test_get_logger_without_configure_uses_defaults(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        get_logger("app.default").info("default")

        assert read_log_lines(tmp_path / "logs" / "app.default.log")[0]["message"] == "default"


class TestSensitive:
    """Sensitive lines go only to the sensitive folder."""

    def test_sensitive_lines_are_separated(self, module_log_dir: Path):
        logger = get_logger("app.secret")
        logger.info("public")
        logger.error("private", sensitive=True)

        normal = read_log_lines(module_log_dir / "app.secret.log")
        sensitive = read_log_lines(module_log_dir / "sensitive" / "app.secret.log")
        assert [line["message"] for line in normal] == ["public"]
        assert [line["message"] for line in sensitive] == ["private"]

    def test_sensitive_files_are_owner_only(self, module_log_dir: Path):
        get_logger("app.secret").info("private", sensitive=True)

        sensitive_dir = module_log_dir / "sensitive"
        assert stat.S_IMODE(sensitive_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE((sensitive_dir / "app.secret.log").stat().st_mode) == 0o600

    def test_normal_lines_are_redacted(self, module_log_dir: Path):
        get_logger("app.redact").info(
            "user a@b.com sent Bearer abc.def password=hunter2",
            context={"api_key": "k-123", "note": "card 4242 4242 4242 4242"},
        )

        line = read_log_lines(module_log_dir / "app.redact.log")[0]
        assert "a@b.com" not in line["message"]
        assert "abc.def" not in line["message"]
        assert "hunter2" not in line["message"]
        assert line["context"]["api_key"] == "[REDACTED]"
        assert line["context"]["note"] == "card [REDACTED_CARD]"

    def test_sensitive_lines_are_not_redacted(self, module_log_dir: Path):
        get_logger("app.redact").info("user a@b.com", sensitive=True)

        line = read_log_lines(module_log_dir / "sensitive" / "app.redact.log")[0]
        assert line["message"] == "user a@b.com"

    def test_redact_text(self):
        assert (
            Redactor.redact_text("login a@b.com password=hunter2")
            == "login [REDACTED_EMAIL] password=[REDACTED]"
        )

    def test_redact_value_handles_nesting(self):
        result = Redactor.redact_value({"outer": [{"token": "t"}, "x@y.io"], "n": 3})
        assert result == {"outer": [{"token": "[REDACTED]"}, "[REDACTED_EMAIL]"], "n": 3}


class TestTraceContext:
    """Trace and request IDs carried in contextvars."""

    def test_set_trace_id_generates_when_missing(self):
        trace_id = bind_context(set_trace_id)()
        assert len(trace_id) == 32

    def test_trace_context_restores_previous_values(self):
        with trace_context("outer", "req-1"):
            with trace_context("inner"):
                assert get_trace_id() == "inner"
            assert get_trace_id() == "outer"
            assert get_request_id() == "req-1"
        assert get_trace_id() is None

    @pytest.mark.parametrize("bad_id", ["../etc", "a/b", "has space", "x" * 129])
    def test_unsafe_ids_are_rejected(self, bad_id: str):
        with pytest.raises(ValueError):
            set_trace_id(bad_id)
        with pytest.raises(ValueError):
            with trace_context(request_id=bad_id):
                pass

    def test_w3c_traceparent_is_accepted(self):
        traceparent = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
        with trace_context(traceparent) as trace_id:
            assert trace_id == traceparent


class TestTraceMode:
    """One log file per trace."""

    def test_trace_file_holds_lines_from_every_module(self, trace_log_dir: Path):
        with trace_context("t1", "r1"):
            get_logger("app.api").info("received")
            get_logger("app.db").info("queried")

        lines = read_log_lines(find_trace_file(trace_log_dir / "traces", "t1"))
        assert [line["message"] for line in lines] == ["received", "queried"]
        assert {line["trace_id"] for line in lines} == {"t1"}
        assert {line["request_id"] for line in lines} == {"r1"}

    def test_trace_folder_is_dated(self, trace_log_dir: Path):
        with trace_context("t1"):
            get_logger("app.api").info("x")

        folder = find_trace_file(trace_log_dir / "traces", "t1").parent.name
        datetime.strptime(folder, "%Y-%m-%d")

    def test_separate_traces_get_separate_files(self, trace_log_dir: Path):
        logger = get_logger("app.api")
        with trace_context("t1"):
            logger.info("one")
        with trace_context("t2"):
            logger.info("two")

        assert (
            read_log_lines(find_trace_file(trace_log_dir / "traces", "t1"))[0]["message"] == "one"
        )
        assert (
            read_log_lines(find_trace_file(trace_log_dir / "traces", "t2"))[0]["message"] == "two"
        )

    def test_untraced_lines_go_to_fallback(self, trace_log_dir: Path):
        get_logger("app.api").info("no trace")

        assert read_log_lines(trace_log_dir / "untraced.log")[0]["message"] == "no trace"
        assert not (trace_log_dir / "traces").exists()

    def test_sensitive_trace_lines(self, trace_log_dir: Path):
        logger = get_logger("app.api")
        with trace_context("t1"):
            logger.info("public")
            logger.info("private", sensitive=True)
        logger.info("private untraced", sensitive=True)

        public = read_log_lines(find_trace_file(trace_log_dir / "traces", "t1"))
        private_file = find_trace_file(trace_log_dir / "sensitive" / "traces", "t1")
        assert [line["message"] for line in public] == ["public"]
        assert [line["message"] for line in read_log_lines(private_file)] == ["private"]
        assert stat.S_IMODE(private_file.stat().st_mode) == 0o600
        assert stat.S_IMODE(private_file.parent.stat().st_mode) == 0o700
        untraced = read_log_lines(trace_log_dir / "sensitive" / "untraced.log")
        assert untraced[0]["message"] == "private untraced"

    def test_asyncio_tasks_inherit_trace(self, trace_log_dir: Path):
        logger = get_logger("app.async")

        async def work(step: int) -> None:
            await asyncio.sleep(0)
            logger.info(f"step {step}")

        async def main() -> None:
            with trace_context("tasync"):
                await asyncio.gather(work(1), work(2))

        asyncio.run(main())

        lines = read_log_lines(find_trace_file(trace_log_dir / "traces", "tasync"))
        assert sorted(line["message"] for line in lines) == ["step 1", "step 2"]

    def test_bind_context_carries_trace_into_threads(self, trace_log_dir: Path):
        logger = get_logger("app.thread")
        with trace_context("tthread"):
            bound = threading.Thread(target=bind_context(logger.info), args=("bound",))
            unbound = threading.Thread(target=logger.info, args=("unbound",))
            bound.start()
            unbound.start()
            bound.join()
            unbound.join()

        traced = read_log_lines(find_trace_file(trace_log_dir / "traces", "tthread"))
        assert [line["message"] for line in traced] == ["bound"]
        assert read_log_lines(trace_log_dir / "untraced.log")[0]["message"] == "unbound"

    def test_trace_running_past_midnight_stays_in_one_file(self, trace_log_dir: Path, monkeypatch):
        fake_clock = {"now": datetime(2026, 12, 18, 23, 59, tzinfo=timezone.utc)}
        monkeypatch.setattr("appdevcommons.logger._utc_now", lambda: fake_clock["now"])
        logger = get_logger("app.midnight")
        with trace_context("tlong"):
            logger.info("before midnight")
            fake_clock["now"] = datetime(2026, 12, 19, 0, 1, tzinfo=timezone.utc)
            logger.info("after midnight")
        with trace_context("tnew"):
            logger.info("new trace")

        long_file = trace_log_dir / "traces" / "2026-12-18" / "tlong.log"
        assert [line["message"] for line in read_log_lines(long_file)] == [
            "before midnight",
            "after midnight",
        ]
        assert not (trace_log_dir / "traces" / "2026-12-19" / "tlong.log").exists()
        assert (trace_log_dir / "traces" / "2026-12-19" / "tnew.log").exists()

    def test_trace_continues_in_yesterdays_file_after_restart(self, tmp_path: Path, monkeypatch):
        monkeypatch.setattr(
            "appdevcommons.logger._utc_now",
            lambda: datetime(2026, 12, 19, 0, 1, tzinfo=timezone.utc),
        )
        existing = tmp_path / "traces" / "2026-12-18" / "tlong.log"
        existing.parent.mkdir(parents=True)
        existing.write_text('{"message": "from another process"}\n')
        configure_logging(log_dir=tmp_path, mode="trace")
        with trace_context("tlong"):
            get_logger("app.midnight").info("continued")

        assert [line["message"] for line in read_log_lines(existing)] == [
            "from another process",
            "continued",
        ]

    def test_evicted_files_are_reopened_and_appended(self, tmp_path: Path):
        configure_logging(log_dir=tmp_path, mode="trace", max_open_trace_files=2)
        logger = get_logger("app.lru")
        for trace_id in ("a", "b", "c", "a"):
            with trace_context(trace_id):
                logger.info(trace_id)

        assert len(read_log_lines(find_trace_file(tmp_path / "traces", "a"))) == 2


class TestRetention:
    """Old trace date folders are deleted."""

    def test_cleanup_removes_expired_folders(self, tmp_path: Path):
        configure_logging(
            log_dir=tmp_path, mode="trace", retention_days=3, sensitive_retention_days=1
        )
        now = datetime(2026, 12, 19, 12, tzinfo=timezone.utc)
        for name in ("2026-12-19", "2026-12-16", "2026-12-15", "not-a-date"):
            (tmp_path / "traces" / name).mkdir(parents=True)
        for name in ("2026-12-18", "2026-12-17"):
            (tmp_path / "sensitive" / "traces" / name).mkdir(parents=True)

        removed = cleanup_expired_traces(now=now)

        assert sorted(path.name for path in removed) == ["2026-12-15", "2026-12-17"]
        remaining = sorted(path.name for path in (tmp_path / "traces").iterdir())
        assert remaining == ["2026-12-16", "2026-12-19", "not-a-date"]
        assert [p.name for p in (tmp_path / "sensitive" / "traces").iterdir()] == ["2026-12-18"]

    def test_cleanup_without_configuration_is_noop(self):
        assert cleanup_expired_traces() == []

    @pytest.mark.parametrize(
        "kwargs",
        [{"retention_days": 0}, {"sensitive_retention_days": 0}, {"max_open_trace_files": 0}],
    )
    def test_counts_below_one_are_rejected(self, tmp_path: Path, kwargs: dict):
        with pytest.raises(ValueError):
            configure_logging(log_dir=tmp_path, **kwargs)

    def test_unknown_mode_is_rejected(self, tmp_path: Path):
        with pytest.raises(ValueError):
            configure_logging(log_dir=tmp_path, mode="daily")
