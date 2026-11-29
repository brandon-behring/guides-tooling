r"""Interview fronts come from the title; no card field is cut (guides-manning ROADMAP T5)."""
import sys

import pytest
import yaml

from tooling.cards import extract_cards as ec


@pytest.fixture(autouse=True)
def _clean_warnings():
    ec._long_field_warnings.clear()
    ec._generic_front_warnings.clear()


@pytest.mark.parametrize("title, front", [
    ("Why Are GANs Hard to Train?", "Why Are GANs Hard to Train?"),
    ("``How Would You Scale It?''", "How Would You Scale It?"),
    ("Reasoning Topology and Budget Control",
     'How would you discuss "Reasoning Topology and Budget Control" in an interview?'),
    ("Why GANs Are Hard to Train", 'How would you explain "Why GANs Are Hard to Train" in an interview?'),
    ("When Pandas Stops Being the Right Tool",
     'How would you explain "When Pandas Stops Being the Right Tool" in an interview?'),
    ("Explain PageRank Without Hand-Waving",
     'How would you respond to "Explain PageRank Without Hand-Waving" in an interview?'),
    ("``Walk Me Through a Pipeline''", 'How would you respond to "Walk Me Through a Pipeline" in an interview?'),
    (r"AI Agents vs.\ Assistants", 'How would you compare the options in "AI Agents vs. Assistants"?'),
    ("Build vs Buy and Overengineering", 'How would you compare the options in "Build vs Buy and Overengineering"?'),
    ("Define context engineering vs.\\ prompt engineering",
     'How would you respond to "Define context engineering vs. prompt engineering" in an interview?'),
    ("Does the model run the tool? Trace function calling",
     'How would you respond to "Does the model run the tool? Trace function calling" in an interview?'),
    (r"SFT vs.\ RLHF, and Why Naive RLHF Collapses",
     'How would you discuss "SFT vs. RLHF, and Why Naive RLHF Collapses" in an interview?'),
    ("``Make It Right'' --- When to Flip",
     "How would you discuss “\"Make It Right\" — When to Flip” in an interview?"),
])
def test_interview_front(title, front):
    tex = rf"\begin{{interviewcontext}}[{title}][TA-1.1]" "\nWhen asked about caching, describe the keys.\n" r"\end{interviewcontext}"
    c = ec.extract_interview_contexts(tex, "01.tex", "vol0", "ch01", set())[0]
    assert c["front"] == front and c["front"].endswith("?")
    assert c["los_id"] == "TA-1.1" and not ec._generic_front_warnings


def test_body_questions_never_become_the_front():
    tex = (r"\begin{interviewcontext}[Caching] How would you explain the keys? What is a hit? Walk me through "
           r"the misses. \end{interviewcontext}")
    c = ec.extract_interview_contexts(tex, "01.tex", "vol0", "ch01", set())[0]
    assert c["front"] == 'How would you discuss "Caching" in an interview?'


def test_untitled_context_is_reported_and_uncut():
    sentence = "Open with the cost of a cache miss " + "and then the cost of a stale entry " * 8
    tex = rf"\begin{{interviewcontext}} {sentence.strip()}. Then the rest. \end{{interviewcontext}}"
    c = ec.extract_interview_contexts(tex, "01.tex", "vol0", "ch01", set())[0]
    assert sentence.strip() in c["front"] and c["front"].endswith("?") and "..." not in c["front"]
    assert len(ec._generic_front_warnings) == 1 and c["id"] in ec._generic_front_warnings[0]


LONG = "The estimator is unbiased only when the assignment is ignorable given the covariates. "


@pytest.mark.parametrize("env, n, limit, extract", [
    ("redflag", 12, 500, ec.extract_redflags),
    ("keyconcept", 30, 1500, ec.extract_keyconcepts),
    ("interviewcontext", 60, 3000, ec.extract_interview_contexts),
])
def test_long_back_is_kept_in_full_and_reported(env, n, limit, extract):
    body = (LONG * n).strip()
    c = extract(rf"\begin{{{env}}}[Ignorability] {body} \end{{{env}}}", "01.tex", "vol0", "ch01", set())[0]
    assert c["back"] == body
    assert ec._long_field_warnings == [(c["id"], "back", len(body), limit)]


def test_long_problem_front_and_glossary_definition_are_kept():
    body = (LONG * 12).strip()
    p = ec.extract_problems(rf"\begin{{problem}}[T][TA-1.1] {body} \end{{problem}}"
                            r"\begin{solution}Two.\end{solution}", "01.tex", "vol0", "ch01", set())[0]
    t = ec.extract_terms(rf"\term[TA-1.1]{{ignorability}}{{{body}}}", "01.tex", "vol0", "ch01", set())[0]
    assert p["front"] == body and t["back"] == body
    assert [(i, f, lim) for i, f, _, lim in ec._long_field_warnings] == [(p["id"], "front", 800), (t["id"], "back", 400)]


def test_an_embedded_image_does_not_count_and_is_untouched():
    text = 'Short. <img src="data:image/png;base64,' + "A" * 9000 + '"> end'
    assert ec.keep_full(text, 400, "x", "back") == text and not ec._long_field_warnings


def test_long_math_stays_whole():
    body = LONG * 6 + r"\[ a = \frac{1}{2} \]" + LONG
    assert ec.keep_full(body, 500, "x", "back") == body


def test_main_prints_every_long_field(tmp_path, monkeypatch, capsys):
    (tmp_path / "chapters").mkdir()
    (tmp_path / "chapters" / "01_a.tex").write_text(
        rf"\begin{{redflag}}[Ignorability] {LONG * 12}\end{{redflag}}" "\n"
        rf"\begin{{redflag}}[Overlap] {LONG * 14}\end{{redflag}}" "\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["x", "chapters/01_a.tex", "-o", "cards"])
    ec.main()
    cards = yaml.safe_load((tmp_path / "cards" / "all_cards.yml").read_text())["cards"]
    err = capsys.readouterr().err
    assert "Long fields, kept in full (2)" in err
    assert all(f"{c['id']} back: " in err for c in cards) and err.count("(limit 500)") == 2
