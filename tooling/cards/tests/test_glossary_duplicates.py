r"""Glossary term cards that repeat a module term card are dropped (guides-manning ROADMAP T5)."""
import sys

import pytest
import yaml

from tooling.cards import extract_cards as ec


def _term(front, back="A definition.", source="vol0/01_a.tex", kind="term"):
    return {"type": kind, "id": f"{source}-{front}", "front": front, "back": back, "los_id": None,
            "source": source, "tags": []}


GLOSSARY = "vol0/C_glossary.tex"


@pytest.mark.parametrize("module, glossary, dropped", [
    ("Define: Fine-tuning", "Define: fine tuning", 1),
    (r"Define: \texttt{epoll}", "Define: epoll", 1),
    ("Define: ``Bitter lesson''", "Define: Bitter lesson", 1),
    ("Define: C", "Define: C++", 0),
    ("Define: KL divergence", "Define: Divergence", 0),
    ("Define: $k$-means", "Define: k", 0),
])
def test_normalised_match(module, glossary, dropped):
    results = [{"cards": [_term(module)]}, {"cards": [_term(glossary, source=GLOSSARY)]}]
    assert ec.drop_glossary_duplicates(results)[0] == dropped
    assert len(results[0]["cards"]) == 1 and len(results[1]["cards"]) == 1 - dropped


def test_module_card_wins_whatever_the_file_order_and_differing_backs_are_counted():
    results = [
        {"cards": [_term("Define: A", "one thing.", GLOSSARY), _term("Define: B", "Two  things!", GLOSSARY),
                   _term("Define: Only here", "x", GLOSSARY)]},
        {"cards": [_term("Define: A", "another thing."), _term("Define: B", "two things")]},
    ]
    assert ec.drop_glossary_duplicates(results) == (2, 1)
    assert [c["front"] for c in results[0]["cards"]] == ["Define: Only here"]
    assert [c["back"] for c in results[1]["cards"]] == ["another thing.", "two things"]


def test_only_term_cards_count_and_glossary_repeats_stay():
    results = [
        {"cards": [_term("Define: A", kind="cloze")]},
        {"cards": [_term("Define: A", "one", GLOSSARY), _term("Define: A", "two", GLOSSARY)]},
    ]
    assert ec.drop_glossary_duplicates(results) == (0, 0)


def test_a_placeholder_module_back_does_not_displace_a_real_definition():
    stub = "A core concept, as described in this chapter."
    results = [{"cards": [_term("Define: A", stub), _term("Define: B", stub), _term("Define: C", "real")]},
               {"cards": [_term("Define: A", "the definition", GLOSSARY), _term("Define: C", "also", GLOSSARY)]}]
    assert ec.drop_glossary_duplicates(results) == (1, 1)
    assert [c["front"] for c in results[1]["cards"]] == ["Define: A"]


def test_per_file_and_combined_yaml_both_lose_the_duplicate(tmp_path, monkeypatch, capsys):
    (tmp_path / "chapters").mkdir()
    (tmp_path / "appendices").mkdir()
    (tmp_path / "chapters" / "01_a.tex").write_text(r"\term[TA-1.1]{Cache}{A fast store.}" "\n")
    (tmp_path / "appendices" / "C_glossary.tex").write_text(
        r"\term{cache}{A small fast store.}" "\n" r"\term{Bus}{A shared wire.}" "\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["x", "appendices/C_glossary.tex", "chapters/01_a.tex", "-o", "cards"])
    ec.main()

    def fronts(name):
        return [c["front"] for c in yaml.safe_load((tmp_path / "cards" / name).read_text())["cards"]]
    assert fronts("C_glossary_cards.yml") == ["Define: Bus"]
    assert sorted(fronts("all_cards.yml")) == ["Define: Bus", "Define: Cache"]
    assert "(a module defines the term): 1, 1 with a different back" in capsys.readouterr().out


def test_glossary_file_with_nothing_left_is_rewritten_empty(tmp_path, monkeypatch):
    (tmp_path / "01_a.tex").write_text(r"\term{Cache}{A fast store.}")
    (tmp_path / "C_glossary.tex").write_text(r"\term{Cache}{A fast store.}")
    (tmp_path / "cards").mkdir()
    (tmp_path / "cards" / "C_glossary_cards.yml").write_text("cards:\n- {id: stale, front: f, back: b, type: term}\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["x", "01_a.tex", "C_glossary.tex", "-o", "cards"])
    ec.main()
    assert yaml.safe_load((tmp_path / "cards" / "C_glossary_cards.yml").read_text())["cards"] == []
