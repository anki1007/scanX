"""Trading symbols the exchange has replaced, old -> new.

A board can go on listing an old symbol for days after the change, and the
fundamentals bake builds a page for every code a board lists. Without this list
it would re-create the page of a retired symbol beside the new one, and the
company would show up twice. PURE.
"""
from __future__ import annotations

__all__ = ["RENAMED", "is_retired"]

RENAMED = {
    "ABCOTS": "ABCIND",
    "AMIRCHAND": "AEROPLANE",
    "ASHIKA": "ASHIKAG",
    "GFSTEELS": "TIKONA",
    "GUJGASLTD": "GUJENERGY",
    "HEG": "HEGAM",
    "ICICIPRULI": "ICICILIFE",
    "KEL": "VISDEM",
    "LAL": "MONTEIL",
    "LYPSAGEMS": "AURUS",
    "MAHSCOOTER": "BAJAJNIV",
    "MANBRO": "KDGREEN",
    "MIRCELECTR": "ONIDA",
    "NOVARTIND": "EVONILE",
    "ROML": "RAJCC",
    "SANGINITA": "AGASTYAEN",
    "SHUKRAPHAR": "SHUKRAMED",
    "SILLYMONKS": "CRESTO",
    "SURANI": "SINGLON",
    "TAJGVK": "KRISHNAGVK",
    "UMIYA-MRO": "MROTEK",
    "VIRAT": "BRAHMVIRAT",
}


def is_retired(code) -> bool:
    """True when `code` is an old symbol that now trades under another one."""
    return str(code or "").strip().upper() in RENAMED
