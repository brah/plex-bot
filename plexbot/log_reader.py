"""Log file discovery, record splitting, filtering and preview formatting for /plexadmin logs."""

import logging
import re
from pathlib import Path
from typing import List, Optional, Tuple

from plexbot.ui.format import file_size, truncate
from plexbot.utilities import redact

# A record starts with the "YYYY-MM-DD HH:MM:SS LEVEL " prefix from bot.py's log
# format; lines without it (traceback lines) belong to the record above.
_RECORD_START = re.compile(
    r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} (DEBUG|INFO|WARNING|ERROR|CRITICAL) "
)
LOG_LEVELS = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
    "critical": logging.CRITICAL,
}
# Leaves room in Discord's 2000-char message limit for the header and code fences.
_PREVIEW_BUDGET = 1800
_HEADER_SEARCH_MAX = 60


def split_records(text: str) -> List[str]:
    """Group log lines into records, keeping traceback lines with their record."""
    records: List[str] = []
    for line in text.splitlines():
        if _RECORD_START.match(line) or not records:
            records.append(line)
        else:
            records[-1] += "\n" + line
    return records


def record_level(record: str) -> Optional[int]:
    match = _RECORD_START.match(record)
    return LOG_LEVELS[match.group(1).lower()] if match else None


def filter_records(
    records: List[str], min_level: Optional[int], search: Optional[str]
) -> List[str]:
    needle = search.lower() if search else None
    matches = []
    for record in records:
        if min_level is not None:
            level = record_level(record)
            if level is None or level < min_level:
                continue
        if needle and needle not in record.lower():
            continue
        matches.append(record)
    return matches


def fit_tail(records: List[str], budget: int) -> List[str]:
    """Return the most recent records whose newline-joined length fits in budget.

    If even the newest record is too long, it is cut short rather than dropped.
    """
    shown: List[str] = []
    used = 0
    for record in reversed(records):
        cost = len(record) + (1 if shown else 0)
        if used + cost > budget:
            if not shown:
                shown.append(truncate(record, budget))
            break
        shown.append(record)
        used += cost
    return shown[::-1]


def find_log_path(log: Optional[logging.Logger] = None) -> Optional[Path]:
    """Locate the file the bot logs to, from the first FileHandler up the logger tree."""
    current = log or logging.getLogger()
    while current:
        for handler in current.handlers:
            if isinstance(handler, logging.FileHandler):
                return Path(handler.baseFilename)
        if not current.propagate:
            break
        current = current.parent
    return None


def build_logs_reply(
    text: str, min_level: Optional[int], search: Optional[str]
) -> Tuple[str, List[Tuple[str, bytes]]]:
    """Build the /plexadmin logs message and attachments as (content, [(filename, bytes), ...])."""
    records = split_records(text)
    filtered = min_level is not None or search is not None
    matches = filter_records(records, min_level, search)
    # Escape code fences with a zero-width space so a logged ``` can't break out of the preview.
    shown = fit_tail([r.replace("```", "``\u200b`") for r in matches], _PREVIEW_BUDGET)

    full_log = text.encode("utf-8")
    files = [("plexbot.log", full_log)]
    attached = f"full log attached ({file_size(len(full_log))})"
    if filtered:
        parts = []
        if min_level is not None:
            parts.append(f"{logging.getLevelName(min_level)}+")
        if search:
            parts.append(f'matching "{truncate(search, _HEADER_SEARCH_MAX)}"')
        description = " ".join(parts)
        if not matches:
            header = f"No log records **{description}** · {attached}"
        else:
            count = f"{len(matches)} match{'es' if len(matches) != 1 else ''}"
            header = f"**{description}** · {count}, showing last {len(shown)} · {attached}"
        if len(matches) > len(shown):
            files.append(("plexbot-matches.log", ("\n".join(matches) + "\n").encode("utf-8")))
    else:
        header = f"Last {len(shown)} of {len(records)} log records · {attached}"

    content = header + ("\n```\n" + "\n".join(shown) + "\n```" if shown else "")
    return content, files


def read_and_build_logs(
    log_path: Path, secrets: list, min_level: Optional[int], search: Optional[str]
) -> Optional[Tuple[str, List[Tuple[str, bytes]]]]:
    """Read, redact and format a log file in a worker thread; None when the file is blank."""
    raw = log_path.read_text(encoding="utf-8", errors="replace")
    # Records are redacted as they're logged; this also covers lines written before that.
    text = redact(raw, secrets)
    if not text.strip():
        return None
    return build_logs_reply(text, min_level, search)
