r"""G1's checkpoint items: both forms are seen (gt#25), words are counted as written,
and a stub is a short item whose text is boilerplate across modules."""
from __future__ import annotations

import pytest

from tooling.audits.fleet.audit_gold import (
    checkpoint_stubs, checkpoint_words, count_stub_checkpoint_items, iter_checkpoint_items)

LONG = "Explain why the estimator is unbiased only when assignment is ignorable given covariates"


def _short(tmp_path, body):
    """(items, items under 10 words) of one chapter."""
    (tmp_path / "01_a.tex").write_text(body, encoding="utf-8")
    found = checkpoint_stubs(tmp_path)
    return found.total, found.short


def _guide(tmp_path, modules: dict[str, str]):
    for name, body in modules.items():
        (tmp_path / name).write_text(body, encoding="utf-8")
    return checkpoint_stubs(tmp_path)


# --- which items are seen, and where each one ends -------------------------------------------

def test_short_hfill_item_is_short(tmp_path):
    body = (r"\begin{enumerate}" "\n" rf"\item {LONG}? \hfill\textit{{(TA-1.1)}}" "\n"
            r"\item What is it? \hfill\textit{(TA-1.2)}" "\n" r"\end{enumerate}")
    assert _short(tmp_path, body) == (2, 1)


def test_tag_words_do_not_count(tmp_path):
    nine = "Explain why the estimator is unbiased under random assignment"  # 9 words
    assert _short(tmp_path, rf"\item {nine} \hfill \textit{{(TA-1.1, TA-1.2)}}") == (1, 1)


def test_bracket_item_cannot_borrow_the_next_items_words(tmp_path):
    body = rf"\item[TA-1.1] Too short. \item {LONG}? \hfill\textit{{(TA-1.2)}} \end{{enumerate}}"
    assert _short(tmp_path, body) == (2, 1)


def test_bracket_item_ends_at_an_untagged_item(tmp_path):
    body = rf"\begin{{enumerate}} \item[TA-1.1] Too short. \item {LONG} \end{{enumerate}}"
    assert _short(tmp_path, body) == (1, 1)


def test_bracket_item_keeps_its_nested_list(tmp_path):
    body = rf"\item[TA-1.1] Three parts: \begin{{enumerate}} \item {LONG} \end{{enumerate}}"
    assert _short(tmp_path, body) == (1, 0)


def test_bracket_item_keeps_text_after_an_equation(tmp_path):
    body = (r"\begin{enumerate} \item[TA-1.1] Given \begin{equation} y = ax \end{equation} "
            rf"{LONG} \end{{enumerate}}")
    assert _short(tmp_path, body) == (1, 0)


def test_hfill_item_keeps_a_list_written_after_the_tag(tmp_path):
    body = (r"\begin{enumerate} \item Diagnose each dashboard. \hfill\textit{(TA-1.1)}" "\n"
            rf"\begin{{itemize}} \item {LONG} \item Reward flat. \end{{itemize}}" "\n"
            r"\item Too short. \hfill\textit{(TA-1.2)} \end{enumerate}")
    items = iter_checkpoint_items(body)
    assert [i.los for i in items] == ["TA-1.1", "TA-1.2"] and "Reward flat" in items[0].body
    assert _short(tmp_path, body) == (2, 1)


def test_hfill_item_keeps_a_list_written_before_the_tag(tmp_path):
    body = (r"\begin{enumerate} \item Which fits? \begin{itemize} \item One \item Two \end{itemize}"
            r" \hfill\textit{(TA-1.1)} \end{enumerate}")
    assert [i.body.split()[:2] for i in iter_checkpoint_items(body)] == [["Which", "fits?"]]


def test_bracket_item_with_a_tag_counts_once(tmp_path):
    body = rf"\item[TA-1.1] {LONG} \hfill\textit{{(TA-1.1)}} \end{{enumerate}}"
    assert _short(tmp_path, body) == (1, 0)


def test_bracket_item_with_a_space_before_the_bracket_is_seen():
    assert [i.los for i in iter_checkpoint_items(r"\item [TA-1.1] One \end{enumerate}")] == ["TA-1.1"]


def test_plain_items_comments_and_other_italics_are_ignored(tmp_path):
    body = "\n".join([
        r"\item A plain list item.",
        r"% \item Old. \hfill\textit{(TA-9.9)}",
        r"% \item[TA-9.8] Old too.",
        r"\item Right aligned \hfill\textit{(a note)}",
        rf"\item {LONG} \hfill\textit{{(TA-1.1)}}",
    ])
    assert _short(tmp_path, body) == (1, 0)


def test_an_item_commented_out_at_the_end_of_a_line_is_not_an_item():
    body = (r"\item First question here. \hfill\textit{(TA-1.1)}  % note \item Second, lost in the PDF" "\n"
            r"too. \hfill\textit{(TA-1.2)} \end{enumerate}")
    assert [i.los for i in iter_checkpoint_items(body)] == ["TA-1.1"]


def test_comment_words_do_not_count_but_an_escaped_percent_does(tmp_path):
    body = (r"\item Why does it fail at 90\% load % " + LONG + "\n" r"\hfill\textit{(TA-1.1)}")
    assert _short(tmp_path, body) == (1, 1)
    assert checkpoint_words(iter_checkpoint_items(body)[0].body)[-2:] == ["90", "load"]


def test_items_come_in_file_order_with_offsets():
    body = r"\item One \hfill\textit{(TA-1.1)}" "\n" r"\item[TA-1.2] Two \item[TA-1.3] Three \end{enumerate}"
    items = iter_checkpoint_items(body)
    assert [i.los for i in items] == ["TA-1.1", "TA-1.2", "TA-1.3"]
    assert all(body.startswith("\\item", i.start) for i in items) and items[0].body.strip() == "One"


# --- how words are counted -------------------------------------------------------------------

def test_one_character_words_count():
    assert len(checkpoint_words("Name four ways a RAG answer can still be wrong.")) == 10


def test_macros_ties_and_bare_punctuation():
    words = checkpoint_words(r"What does \texttt{static\_argnums} do in Figure~3 --- and why?")
    assert words == ["what", "does", "static_argnums", "do", "in", "figure", "3", "and", "why"]


# --- which short items are stubs -------------------------------------------------------------

def _module(title: str, *items: str) -> str:
    rows = "\n".join(rf"\item {text} \hfill\textit{{(TA-1.{n})}}" for n, text in enumerate(items, 1))
    return rf"\moduleheader{{M1}}{{{title}}}{{About it.}}" "\n" r"\begin{enumerate}" "\n" + rows + "\n" r"\end{enumerate}"


def test_a_short_question_asked_once_is_not_a_stub(tmp_path):
    found = _guide(tmp_path, {"01_a.tex": _module("Queues", "Why does a bounded queue apply back-pressure?")})
    assert (found.total, found.short, found.stubs) == (1, 1, [])
    assert count_stub_checkpoint_items(tmp_path) == (1, 0, [])


def test_the_same_short_text_in_three_modules_is_a_stub_in_each(tmp_path):
    mods = {f"0{n}_m{n}.tex": _module(t, "What are common mistakes?", f"{LONG} in {t}?")
            for n, t in enumerate(["Queues", "Caches", "Locks"], 1)}
    found = _guide(tmp_path, mods)
    assert (found.total, found.short) == (6, 3)
    assert found.stubs == [(name, "TA-1.1", "What are common mistakes?") for name in sorted(mods)]


def test_the_same_short_text_in_two_modules_is_not_a_stub(tmp_path):
    mods = {f"0{n}_m{n}.tex": _module(t, "How does a feature store prevent training-serving skew?")
            for n, t in enumerate(["Feature Stores", "Serving"], 1)}
    assert _guide(tmp_path, mods).stubs == []


def test_a_sentence_with_the_module_title_pasted_in_is_a_stub(tmp_path):
    titles = ["Getting Set Up", "Don't Surprise Your Users",
              "Building Retrieval Pipelines for Very Large Document Collections"]
    mods = {f"0{n}_m{n}.tex": _module(t, f"What tools support {t.lower()}?") for n, t in enumerate(titles, 1)}
    found = _guide(tmp_path, mods)
    # The third module's copy has 11 words: it counts toward the three modules, and is not short.
    assert found.short == 2 and [s[0] for s in found.stubs] == ["01_m1.tex", "02_m2.tex"]


def test_the_title_is_also_read_from_the_file_name(tmp_path):
    mods = {f"0{n}_m{n}_{slug}.tex": rf"\item What tools support {slug.replace('_', ' ')}? \hfill\textit{{(TA-{n}.1)}}"
            for n, slug in enumerate(["getting_set_up", "api_versioning", "schema_composition"], 1)}
    assert len(_guide(tmp_path, mods).stubs) == 3


def test_a_question_about_the_title_with_a_short_frame_is_not_a_stub(tmp_path):
    mods = {f"0{n}_m{n}.tex": _module(t, f"What is {t.lower()}?", f"Define {t.lower()} briefly.")
            for n, t in enumerate(["Docker", "Kubernetes", "Helm"], 1)}
    found = _guide(tmp_path, mods)
    assert found.short == 6 and found.stubs == []


def test_distinct_short_questions_in_every_module_are_not_stubs(tmp_path):
    mods = {"01_a.tex": _module("Queues", "When is a ring buffer the right queue?"),
            "02_b.tex": _module("Caches", "When is a write-through cache the right choice?"),
            "03_c.tex": _module("Locks", "When is a spin lock the right lock?")}
    assert _guide(tmp_path, mods).stubs == []


# --- found by the Codex review of this rule, 2026-11-28 --------------------------------------

def test_a_line_break_before_a_percent_does_not_hide_the_comment():
    body = r"\item[TA-1.1] Why does it fail? \\% \item[TA-1.2] What are common mistakes?" "\n" r"\end{enumerate}"
    assert [i.los for i in iter_checkpoint_items(body)] == ["TA-1.1"]


def test_items_shown_in_a_listing_are_not_items():
    body = (r"\begin{verbatim}" "\n" r"\item[TA-1.2] What are common mistakes?" "\n" r"\end{verbatim}" "\n"
            rf"\begin{{enumerate}} \item[TA-1.1] {LONG} \end{{enumerate}}")
    assert [i.los for i in iter_checkpoint_items(body)] == ["TA-1.1"]


def test_environment_names_are_not_words():
    body = r"Explain this. \begin{itemize}[nosep]\item Describe a failure and suggest one mitigation.\end{itemize}"
    assert len(checkpoint_words(body)) == 9


def test_c_cpp_and_csharp_are_different_words(tmp_path):
    mods = {f"0{n}_m{n}.tex": _module(t, rf"How do you specify a type in \texttt{{{lang}}}?")
            for n, (t, lang) in enumerate([("One", "C"), ("Two", "C++"), ("Three", r"C\#")], 1)}
    found = _guide(tmp_path, mods)
    assert found.short == 3 and found.stubs == []


def test_answer_key_items_are_not_prompts(tmp_path):
    def box(n: int, title: str) -> str:
        return (rf"\moduleheader{{M{n}}}{{{title}}}{{x}}" "\n" r"\begin{checkpointbox}\begin{enumerate}" "\n"
                rf"\item {LONG} in {title}? \hfill\textit{{(TA-{n}.1)}}" "\n" r"\end{enumerate}" "\n"
                r"\textbf{Answers:}\begin{enumerate}" "\n"
                rf"\item No, because the operation is not atomic. \hfill\textit{{(TA-{n}.1)}}" "\n"
                r"\end{enumerate}\end{checkpointbox}")
    found = _guide(tmp_path, {f"0{n}_m{n}.tex": box(n, t) for n, t in enumerate(["Queues", "Caches", "Locks"], 1)})
    assert (found.total, found.short, found.stubs) == (3, 0, [])


def test_two_files_of_one_module_are_one_module(tmp_path):
    mods = {name: _module("T", "Describe one real-world application.")
            for name in ("01_m1_intro.tex", "02_m1_examples.tex", "03_m2_review.tex")}
    assert _guide(tmp_path, mods).stubs == []


def test_a_title_that_also_appears_in_the_frame_still_matches(tmp_path):
    mods = {f"0{n}_m{n}.tex": _module(t, f"What tools support caching in {t.lower()}?")
            for n, t in enumerate(["Caching", "Queues", "Locks"], 1)}
    assert len(_guide(tmp_path, mods).stubs) == 3


def test_a_commented_out_header_is_not_the_title(tmp_path):
    mods = {f"0{n}_m{n}.tex": r"% \moduleheader{M0}{Old Title}{x}" "\n" + _module(t, f"What tools support {t.lower()}?")
            for n, t in enumerate(["Caching", "Queues", "Locks"], 1)}
    assert len(_guide(tmp_path, mods).stubs) == 3


# --- found by the agy review of this rule, 2026-11-28 ----------------------------------------

def test_a_percent_inside_verb_is_not_a_comment():
    body = r"\item What does \verb|a % b| compute for negative integers in Python? \hfill\textit{(TA-1.1)}"
    (item,) = iter_checkpoint_items(body + "\n" + r"\end{enumerate}")
    assert item.los == "TA-1.1" and len(checkpoint_words(item.body)) == 10  # "%" is not a word


def test_a_label_that_is_not_a_los_id_is_not_part_of_the_item():
    body = r"\item[Q1] What are common mistakes? \hfill\textit{(TA-1.1)}" "\n" r"\end{enumerate}"
    (item,) = iter_checkpoint_items(body)
    assert checkpoint_words(item.body) == ["what", "are", "common", "mistakes"]


def test_a_line_break_is_not_a_word_and_eats_no_word():
    assert checkpoint_words(r"What fails in practice?\\Give one example.") == [
        "what", "fails", "in", "practice", "give", "one", "example"]
    assert checkpoint_words(r"What are the tradeoffs? \\[4pt] Explain.") == ["what", "are", "the", "tradeoffs", "explain"]


def test_a_tag_with_a_note_in_parentheses_is_a_tag():
    body = rf"\item {LONG} \hfill\textit{{(TA-1.1 (recall))}}" "\n" r"\end{enumerate}"
    assert [i.los for i in iter_checkpoint_items(body)] == ["TA-1.1"]


def test_a_tag_missing_its_parenthesis_does_not_swallow_the_next_item():
    body = (rf"\item {LONG} \hfill\textit{{(TA-1.1}}" "\n"
            rf"\item {LONG} \hfill\textit{{(TA-1.2)}}" "\n" r"\end{enumerate}")
    assert [i.los for i in iter_checkpoint_items(body)] == ["TA-1.2"]


def test_an_item_with_no_words_is_a_stub_wherever_it_stands(tmp_path):
    found = _guide(tmp_path, {"01_m1.tex": _module("One", "???"), "02_m2.tex": _module("Two", LONG)})
    assert (found.total, found.short, len(found.stubs)) == (2, 1, 1)


def test_the_short_title_of_a_chapter_is_a_title_too(tmp_path):
    def mod(short: str, title: str) -> str:
        return (rf"\chapter[{short}]{{{title}}}" "\n" r"\begin{checkpointbox}\begin{enumerate}" "\n"
                rf"\item[TA-1.1] What tools support {short.lower()}?" "\n" r"\end{enumerate}\end{checkpointbox}")
    mods = {f"0{n}_m{n}.tex": mod(s, t) for n, (s, t) in enumerate(
        [("Caching", "Caching at the Edge"), ("Queues", "Queues and Streams"), ("Locks", "Locks in Practice")], 1)}
    assert len(_guide(tmp_path, mods).stubs) == 3


def _numbered(n: int, title: str) -> str:
    return (rf"\moduleheader{{M{n}}}{{{title}}}{{About it.}}" "\n" r"\begin{enumerate}" "\n"
            rf"\item Restate TA-{n}.1 in your own words. \hfill\textit{{(TA-{n}.1)}}" "\n"
            rf"\item Summarize Module {n} in one sentence. \hfill\textit{{(TA-{n}.2)}}" "\n"
            rf"\item Contrast this with Module {n + 3} briefly. \hfill\textit{{(TA-{n}.3)}}" "\n"
            r"\end{enumerate}")


def test_a_sentence_that_differs_only_by_its_own_module_number_or_los_code_is_one_sentence(tmp_path):
    found = _guide(tmp_path, {f"0{n}_m{n}_x.tex": _numbered(n, t) for n, t in enumerate(["Caching", "Queues", "Locks"], 1)})
    # Another module's number is content: "Contrast this with Module 4" is asked once.
    assert sorted(los for _, los, _ in found.stubs) == ["TA-1.1", "TA-1.2", "TA-2.1", "TA-2.2", "TA-3.1", "TA-3.2"]


def test_a_bare_own_number_and_another_los_code_are_content(tmp_path):
    body = r"\item Give {n} real examples today. \hfill\textit{{(TA-{n}.1)}} \item Contrast with TA-9.{n} now. \hfill\textit{{(TA-{n}.2)}}"
    found = _guide(tmp_path, {f"0{n}_m{n}_x.tex": body.format(n=n) for n in (1, 2, 3)})
    assert found.total == 6 and found.stubs == []


@pytest.mark.parametrize("pad", ["", "0"])
def test_a_title_with_its_own_number_is_still_the_title(tmp_path, pad):
    modules = {}
    for n, title in enumerate(("Embeddings", "Attention Part 2", "Decoding"), 1):
        modules[f"0{n}_m{pad}{n}_x.tex"] = (rf"\moduleheader{{m{n}}}{{{title}}}" "\n"
                                       rf"\item What tools support {title}? \hfill\textit{{(TA-{n}.1)}}")
    assert sorted(los for _, los, _ in _guide(tmp_path, modules).stubs) == ["TA-1.1", "TA-2.1", "TA-3.1"]


@pytest.mark.parametrize("pad", ["", "0"])
def test_a_zero_padded_module_number_is_the_modules_own_number(tmp_path, pad):
    found = _guide(tmp_path, {f"0{n}_m{pad}{n}_x.tex": rf"\item Summarize Module {n} in one sentence. \hfill\textit{{(TA-{n}.1)}}"
                              for n in (1, 2, 3)})
    assert len(found.stubs) == 3
