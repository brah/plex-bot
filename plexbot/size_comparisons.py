"""Playful real-world size comparisons for the /plex status footer (floppy disks, discs, speeds)."""

import random
from typing import List, Optional

from plexbot.ui.format import file_size, plural

# 3.5" HD floppy: bytes, thickness (mm), length (m), weight (g).
_FLOPPY_BYTES, _FLOPPY_MM, _FLOPPY_LONG_M, _FLOPPY_G = 1_474_560, 3.3, 0.09, 20
_CD_BYTES, _DISC_MM = 734_003_200, 1.2  # 700 MB CD; CDs, DVDs and Blu-rays are 1.2 mm thick
_DVD_BYTES, _BLURAY_BYTES = 4_700_000_000, 25_000_000_000  # single-layer discs
_PHONE_BYTES = 128_000_000_000
_ELEPHANT_KG = 6_000
_CONNECTIONS = [
    (0.056, "on a 56k dial-up modem"),
    (8, "on 8 Mbps ADSL"),
    (100, "at 100 Mbps"),
    (1_000, "on gigabit fibre"),
]
_EDGE_OF_SPACE_M = 100_000  # the Kármán line
_LANDMARKS = [
    (8_849, "Mount Everest"),
    (828, "the Burj Khalifa"),
    (330, "the Eiffel Tower"),
    (96, "Big Ben"),
    (46, "the Statue of Liberty"),
    (5.5, "a giraffe"),
    (1.7, "a person"),
]


def _count(n: float) -> str:
    return f"{n / 1e6:.1f} million" if n >= 1e6 else f"{n:,.0f}"


def _distance(metres: float) -> str:
    if metres >= 10_000:
        return f"{metres / 1000:,.0f} km"
    return f"{metres:,.0f} m" if metres >= 10 else f"{metres:.1f} m"


def _stacked(metres: float) -> str:
    if metres >= _EDGE_OF_SPACE_M:
        return f"stacked {_distance(metres)} high, past the edge of space"
    for height, name in _LANDMARKS:
        if metres >= height:
            times = metres / height
            comparison = (
                f"taller than {name}" if times < 2 else f"{times:,.0f}× the height of {name}"
            )
            return f"stacked {_distance(metres)} high, {comparison}"
    return f"stacked {_distance(metres)} high"


def _weight(kg: float) -> str:
    if kg < _ELEPHANT_KG:
        return f"{kg:,.0f} kg of floppy disks"
    elephants = kg / _ELEPHANT_KG
    return f"{kg / 1000:,.0f} tonnes of floppy disks, as heavy as {elephants:,.0f} elephants"


def _download(num_bytes: int, mbps: float, connection: str) -> str:
    seconds = num_bytes * 8 / (mbps * 1_000_000)
    if seconds < 3600:
        span = plural(max(round(seconds / 60), 1), "minute")
    elif seconds < 48 * 3600:
        span = plural(round(seconds / 3600), "hour")
    elif seconds < 365 * 86400:
        span = f"{seconds / 86400:,.1f} days"
    else:
        span = f"{seconds / (365 * 86400):,.1f} years"
    return f"{span} of non-stop downloading {connection}"


def _discs(n: float, kind: str) -> Optional[str]:
    if n < 2:
        return None
    height = n * _DISC_MM / 1000
    stack = f", {_stacked(height)}" if height >= _LANDMARKS[-1][0] else ""
    return f"about {_count(n)} {kind}{stack}"


def size_comparisons(total: int) -> List[str]:
    """Every comparison for this size, as text: what /plex status picks from."""
    floppies, phones = total / _FLOPPY_BYTES, total / _PHONE_BYTES
    lines = [
        f"about {_count(floppies)} floppy disks, {_stacked(floppies * _FLOPPY_MM / 1000)}",
        (
            f"about {_count(floppies)} floppy disks, "
            f"laid end to end for {_distance(floppies * _FLOPPY_LONG_M)}"
        ),
        _weight(floppies * _FLOPPY_G / 1000),
        _discs(total / _CD_BYTES, "CDs"),
        _discs(total / _DVD_BYTES, "DVDs"),
        _discs(total / _BLURAY_BYTES, "Blu-rays"),
        f"enough to fill {_count(phones)} phones with 128 GB each" if phones >= 2 else None,
    ]
    lines += [_download(total, mbps, connection) for mbps, connection in _CONNECTIONS]
    return [line for line in lines if line]


def size_comparison(total: int, pick=random.choice) -> Optional[str]:
    """"8.1 TB of media: about 5.5 million floppy disks, stacked 18 km high, …" (one at random)."""
    if not total or total <= 0:
        return None
    return f"{file_size(total)} of media: " + pick(size_comparisons(total))
