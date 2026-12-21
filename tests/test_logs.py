"""Unit and command tests for `/plexadmin logs` (parsing, filtering, redaction, preview fitting)."""

import asyncio
import io
import logging
from pathlib import Path
from typing import ClassVar

from fakes import FakeTautulli, Recorder, build_bot, interaction

from plexbot.cogs import server_commands
from plexbot.cogs.server_commands import ServerCommands
from plexbot.log_reader import (
    build_logs_reply,
    filter_records,
    find_log_path,
    fit_tail,
    record_level,
    split_records,
)
from plexbot.utilities import RedactSecrets, redact

INFO_REC = "2026-10-14 17:51:36 INFO plexbot: Bot is ready"
WARN_REC = "2026-10-14 17:52:00 WARNING plexbot.tautulli: Tautulli connection using HTTP"
ERROR_REC = (
    "2026-10-14 17:53:10 ERROR plexbot.server_commands: Failed to retrieve server status\n"
    "Traceback (most recent call last):\n"
    '  File "cogs/server_commands.py", line 1, in status\n'
    "ValueError: boom"
)
CRIT_REC = "2026-10-14 17:54:00 CRITICAL plexbot: Tautulli timed out completely"
LOG_TEXT = "\n".join([INFO_REC, WARN_REC, ERROR_REC, CRIT_REC]) + "\n"


class TestSplitRecords:
    def test_traceback_stays_with_its_record(self):
        records = split_records(LOG_TEXT)
        assert records == [INFO_REC, WARN_REC, ERROR_REC, CRIT_REC]

    def test_empty(self):
        assert split_records("") == []

    def test_leading_lines_without_timestamp(self):
        records = split_records("stray line\n" + INFO_REC + "\n")
        assert records == ["stray line", INFO_REC]


class TestRecordLevel:
    def test_levels(self):
        assert record_level(INFO_REC) == logging.INFO
        assert record_level(ERROR_REC) == logging.ERROR

    def test_no_timestamp(self):
        assert record_level("stray line") is None


class TestFilterRecords:
    records: ClassVar[list[str]] = [INFO_REC, WARN_REC, ERROR_REC, CRIT_REC]

    def test_no_filter(self):
        assert filter_records(self.records, None, None) == self.records

    def test_min_level(self):
        assert filter_records(self.records, logging.ERROR, None) == [ERROR_REC, CRIT_REC]

    def test_search_case_insensitive(self):
        assert filter_records(self.records, None, "TAUTULLI") == [WARN_REC, CRIT_REC]

    def test_search_matches_traceback_lines(self):
        assert filter_records(self.records, None, "valueerror") == [ERROR_REC]

    def test_level_and_search(self):
        assert filter_records(self.records, logging.ERROR, "tautulli") == [CRIT_REC]

    def test_level_filter_drops_unlevelled_records(self):
        assert filter_records(["stray line", INFO_REC], logging.DEBUG, None) == [INFO_REC]


class TestRedact:
    def test_configured_secrets(self):
        text = "token abc123secret and key KEY999"
        assert redact(text, ["abc123secret", "KEY999"]) == "token [REDACTED] and key [REDACTED]"

    def test_empty_and_missing_secrets_ignored(self):
        assert redact("nothing here", ["", None]) == "nothing here"

    def test_non_string_secret(self):
        assert redact("pin 123456", [123456]) == "pin [REDACTED]"

    def test_query_params(self):
        text = "failed: 500, url='http://host:8181/api/v2?apikey=deadbeef&cmd=get_activity'"
        assert redact(text, []) == (
            "failed: 500, url='http://host:8181/api/v2?apikey=[REDACTED]&cmd=get_activity'"
        )

    def test_query_params_case_insensitive(self):
        assert redact("?API_KEY=abc&x=1", []) == "?API_KEY=[REDACTED]&x=1"


class TestFitTail:
    def test_all_fit(self):
        assert fit_tail(["a", "b", "c"], 100) == ["a", "b", "c"]

    def test_keeps_most_recent(self):
        # "bb\ncc" is 5 chars; adding "aa" would need 8.
        assert fit_tail(["aa", "bb", "cc"], 6) == ["bb", "cc"]

    def test_long_last_record_is_truncated(self):
        shown = fit_tail(["x" * 50], 20)
        assert len(shown) == 1
        assert len(shown[0]) <= 20
        assert shown[0].endswith("…")

    def test_empty(self):
        assert fit_tail([], 100) == []


class TestFindLogPath:
    def test_finds_file_handler(self, tmp_path):
        log = logging.getLogger("test_logs_find")
        handler = logging.FileHandler(tmp_path / "bot.log", delay=True)
        log.addHandler(handler)
        try:
            assert find_log_path(log) == Path(handler.baseFilename)
        finally:
            log.removeHandler(handler)
            handler.close()

    def test_none_without_file_handler(self):
        log = logging.getLogger("test_logs_none")
        log.propagate = False
        assert find_log_path(log) is None


class TestBuildLogsReply:
    def test_unfiltered(self):
        content, files = build_logs_reply(LOG_TEXT, None, None)
        assert content.startswith("Last 4 of 4 log records")
        assert CRIT_REC in content
        assert [name for name, _ in files] == ["plexbot.log"]
        assert files[0][1] == LOG_TEXT.encode("utf-8")

    def test_level_filter_header(self):
        content, files = build_logs_reply(LOG_TEXT, logging.ERROR, None)
        assert content.startswith("**ERROR+** · 2 matches, showing last 2")
        assert INFO_REC not in content
        assert [name for name, _ in files] == ["plexbot.log"]

    def test_no_matches(self):
        content, files = build_logs_reply(LOG_TEXT, None, "nothing like this")
        assert content.startswith('No log records **matching "nothing like this"**')
        assert "```" not in content
        assert [name for name, _ in files] == ["plexbot.log"]

    def test_overflow_attaches_matches_file(self):
        text = "".join(f"2026-10-14 10:00:00 INFO plexbot: routine {i}\n" for i in range(200))
        content, files = build_logs_reply(text, None, "routine")
        assert len(content) <= 2000
        assert [name for name, _ in files] == ["plexbot.log", "plexbot-matches.log"]
        assert files[1][1].decode("utf-8").count("routine") == 200

    def test_code_fences_escaped_in_preview(self):
        text = "2026-10-14 10:00:00 INFO plexbot: has ``` fence\n"
        content, _ = build_logs_reply(text, None, None)
        assert content.count("```") == 2  # only the preview block's own fences

    def test_long_search_truncated_in_header(self):
        content, _ = build_logs_reply(LOG_TEXT, None, "x" * 200)
        assert "x" * 60 not in content


class TestLogsCommand:
    def _run_cmd(self, monkeypatch, path, *, level=None, search=None):
        recorder = Recorder(monkeypatch)
        monkeypatch.setattr(server_commands, "find_log_path", lambda: path)
        monkeypatch.setattr(server_commands, "config_secrets", lambda: ["topsecret"])

        async def run():
            bot, cog = build_bot(FakeTautulli([]))
            await ServerCommands.logs.callback(
                cog, interaction(bot), level=level, search=search
            )

        asyncio.run(run())
        return recorder

    def test_missing_log_file_returns_standard_error_frame(self, monkeypatch, tmp_path):
        recorder = self._run_cmd(monkeypatch, tmp_path / "missing.log")
        sent = recorder.last("followup")
        assert sent["ephemeral"] is True
        assert sent["embeds"][0].description == "No log file found."

    def test_empty_log_file_returns_empty_state_frame(self, monkeypatch, tmp_path):
        log_file = tmp_path / "plexbot.log"
        log_file.write_text("   \n", encoding="utf-8")
        recorder = self._run_cmd(monkeypatch, log_file)
        sent = recorder.last("followup")
        assert sent["ephemeral"] is True
        assert sent["embeds"][0].description == "The log file is empty."

    def test_redacts_and_attaches_filtered_logs(self, monkeypatch, tmp_path):
        log_file = tmp_path / "plexbot.log"
        log_file.write_text(
            LOG_TEXT + "2026-10-14 17:55:00 ERROR plexbot: token topsecret leaked\n",
            encoding="utf-8",
        )
        recorder = self._run_cmd(monkeypatch, log_file, level="error", search="token")
        sent = recorder.last("followup")
        assert sent["ephemeral"] is True
        assert "topsecret" not in sent["content"]
        assert "[REDACTED]" in sent["content"]
        assert [f.filename for f in sent["files"]] == ["plexbot.log"]
        assert b"topsecret" not in sent["files"][0].fp.read()


def test_every_logged_record_is_redacted_once_across_multiple_handlers(monkeypatch):
    """aiohttp errors carry the request URL, apikey included; multiple handlers redact once."""
    from plexbot import utilities

    calls = []
    real_redact = utilities.redact

    def counted_redact(text, secrets):
        calls.append(text)
        return real_redact(text, secrets)

    monkeypatch.setattr(utilities, "redact", counted_redact)
    s1, s2 = io.StringIO(), io.StringIO()
    h1, h2 = logging.StreamHandler(s1), logging.StreamHandler(s2)
    redactor = RedactSecrets()
    h1.addFilter(redactor)
    h2.addFilter(redactor)
    log = logging.getLogger("plexbot.test_redaction")
    log.addHandler(h1)
    log.addHandler(h2)
    try:
        url = "http://tautulli:8181/api/v2?apikey=hunter2&cmd=get_activity"
        log.error("API call failed: %s", url)
        try:
            raise RuntimeError(f"500, url='{url}'")
        except RuntimeError:
            log.exception("Request crashed")
    finally:
        log.removeHandler(h1)
        log.removeHandler(h2)
    # 1 call for first message + 2 calls (msg + traceback) for second message, NOT doubled across h2.
    assert len(calls) == 3
    for stream in (s1, s2):
        written = stream.getvalue()
        assert "hunter2" not in written
        assert written.count("apikey=[REDACTED]") == 2
