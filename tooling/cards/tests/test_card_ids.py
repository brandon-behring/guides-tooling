r"""Card IDs follow card_standards.md, and old hand-assigned los_ids survive (guides-manning ROADMAP T5)."""
import re
import sys
from pathlib import Path

import pytest
import yaml

from tooling.cards import extract_cards as ec


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch):
    for name in ("_id_prefix", "_id_scope", "_legacy_prefix"):
        monkeypatch.setattr(ec, name, None)
    ec._legacy_seen.clear()
    ec._legacy_ids.clear()
    ec._id_collision_warnings.clear()


@pytest.mark.parametrize("path, volume, scope", [
    ("chapters/01_m1_intro.tex", "vol0", ("m1", "1")),
    ("chapters/12_m12_x.tex", "vol0", ("m12", "12")),
    ("chapters/02_m3_x.tex", "vol0", ("m3", "2")),
    ("chapters/00_how_to_use.tex", "vol0", ("m0", "0")),
    ("chapters/15_epilogue.tex", "vol0", ("m15", "15")),
    ("appendices/C_glossary.tex", "vol0", ("app", "c")),
    ("vol1_experimentation/chapters/04_sample_size.tex", "vol1", ("vol1", "4")),
    ("cheat_sheet.tex", "vol0", ("m0", "cheat_sheet")),
])
def test_scope_from_the_file_name(path, volume, scope):
    assert ec.id_scope(Path(path), volume) == scope


def _id(title, body="Some body text here.", los_id="TA-1.1", seen=None, kind="TERM"):
    return ec.generate_card_id("vol0", "ch01", kind, title, body, los_id, set() if seen is None else seen)


def test_short_title_keeps_its_own_slug_and_not_the_los_tag():
    assert _id("Tokens").endswith("-TERM-TOKENS")
    assert re.fullmatch(r"vol0-ch01-TERM-AI_H[0-9A-F]{6}", _id("AI"))
    assert "TA_1_1" not in _id("GPU") + _id("Tokens") + _id("C")


def test_short_titles_stay_apart_and_do_not_depend_on_the_definition():
    assert len({_id("C"), _id("C++"), _id("C#")}) == 3
    assert _id("AI", "First wording.") == _id("AI", "Second wording.")


def test_symbol_only_title_still_gets_an_id():
    assert re.fullmatch(r"vol0-ch01-TERM-H[0-9A-F]{6}", _id("$$"))


def test_collision_gets_a_content_hash_and_a_warning():
    seen = set()
    first, second = _id("Gradient descent", "a", seen=seen), _id("Gradient descent", "b", seen=seen)
    assert second.startswith(first + "_H") and len(ec._id_collision_warnings) == 1


@pytest.mark.parametrize("title, los_id, legacy", [
    ("Gradient descent", "TA-1.1", "chapters-vol0-ch01-TERM-GRADIENT_DESCENT"),
    ("Tokens", "TA-1.1", "chapters-vol0-ch01-TERM-TA_1_1"),
    ("Tokens", "TA-1.2, TA-1.1", "chapters-vol0-ch01-TERM-TA_1_1_TA_1_2"),
    ("Tokens", None, "chapters-vol0-ch01-TERM-TOKENS"),
])
def test_legacy_id_is_the_one_the_old_extractor_made(monkeypatch, title, los_id, legacy):
    monkeypatch.setattr(ec, "_legacy_prefix", "chapters")
    assert ec._legacy_ids[_id(title, los_id=los_id)] == legacy


def _guide(tmp_path, monkeypatch, *, los="{prefix: TA}", extra=""):
    guide = tmp_path / "topic" / "book" / "guide"
    (guide / "chapters").mkdir(parents=True)
    (guide / "appendices").mkdir()
    (guide / "cards").mkdir()
    (guide.parent / "guide_qa.yaml").write_text(f"los: {los}\n")
    (guide / "chapters" / "03_m3_x.tex").write_text(
        r"\begin{keyconcept}[Caching] Keep it close. \end{keyconcept}" "\n" r"\term[TA-3.1]{KV}{Keys.}" "\n" + extra)
    (guide / "appendices" / "C_glossary.tex").write_text(r"\term{Bus}{A wire.}" "\n")
    monkeypatch.chdir(guide)
    monkeypatch.setattr(sys, "argv", ["x", "chapters/03_m3_x.tex", "appendices/C_glossary.tex", "-o", "cards"])
    return guide


def _cards(guide):
    return {c["front"]: c for c in yaml.safe_load((guide / "cards" / "all_cards.yml").read_text())["cards"]}


def test_ids_use_the_los_prefix(tmp_path, monkeypatch):
    guide = _guide(tmp_path, monkeypatch)
    ec.main()
    ids = {f: c["id"] for f, c in _cards(guide).items()}
    assert ids["Key Concept: Caching"] == "ta-m3-3-CONCEPT-CACHING"
    assert re.fullmatch(r"ta-m3-3-TERM-KV_H[0-9A-F]{6}", ids["Define: KV"])
    assert re.fullmatch(r"ta-app-c-TERM-BUS_H[0-9A-F]{6}", ids["Define: Bus"])


def test_los_id_stored_under_the_old_id_is_kept_and_then_stored_under_the_new_one(tmp_path, monkeypatch):
    guide = _guide(tmp_path, monkeypatch)
    old = "cards:\n- {id: chapters-vol0-ch03-CONCEPT-CACHING, type: keyconcept, front: f, back: b, los_id: TA-3.9}\n"
    (guide / "cards" / "03_m3_x_cards.yml").write_text(old)
    for _ in range(2):  # the second run finds it under the new ID
        ec.main()
        card = _cards(guide)["Key Concept: Caching"]
        assert card["los_id"] == "TA-3.9" and "los:TA-3.9" in card["tags"]
    assert "chapters-vol0" not in (guide / "cards" / "03_m3_x_cards.yml").read_text()


def test_stale_declared_prefix_is_reported(tmp_path, monkeypatch, capsys):
    _guide(tmp_path, monkeypatch, los="{prefix: TX}")
    ec.main()
    assert "los.prefix is TX but the chapters use TA" in capsys.readouterr().err


def test_no_guide_qa_means_no_prefix(tmp_path, monkeypatch):
    guide = _guide(tmp_path, monkeypatch)
    (guide.parent / "guide_qa.yaml").unlink()
    ec.main()
    assert _cards(guide)["Key Concept: Caching"]["id"] == "m3-3-CONCEPT-CACHING"


def test_explicit_prefix_wins(tmp_path, monkeypatch):
    guide = _guide(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "argv", sys.argv + ["--id-prefix", "ZZ"])
    ec.main()
    assert _cards(guide)["Key Concept: Caching"]["id"] == "zz-m3-3-CONCEPT-CACHING"
