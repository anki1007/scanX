"""A replaced trading symbol must not get its page back from a stale board."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

import refresh_fundamentals as rf  # noqa: E402
from earnings_intel.data.renamed import RENAMED, is_retired  # noqa: E402


def test_no_new_symbol_is_itself_retired():
    assert not set(RENAMED.values()) & set(RENAMED)
    assert is_retired("heg") and not is_retired("HEGAM") and not is_retired(None)


def test_no_page_or_debate_exists_for_a_retired_symbol():
    for kind in ("fundamental", "debate"):
        d = ROOT / "docs" / "data" / kind
        assert not [o for o in RENAMED if (d / f"{o}.json").exists()]


def test_a_board_listing_a_retired_symbol_does_not_bake_it(tmp_path, monkeypatch):
    board = tmp_path / "technofunda.json"
    board.write_text(json.dumps([{"code": "HEG", "composite": 9},
                                 {"code": "HEGAM", "composite": 8}]), encoding="utf-8")
    asked = []
    monkeypatch.setattr(rf, "ROOT", tmp_path)
    monkeypatch.setattr(rf.co, "fundamentals",
                        lambda code, sid=None: asked.append(code) or {"error": "x"})
    monkeypatch.setattr(rf.time, "sleep", lambda s: None)
    monkeypatch.setattr(sys, "argv", ["x", "--board", str(board), "--out", str(tmp_path / "f")])
    rf.main()
    assert asked == ["HEGAM"]
