r"""Faults that the three reviews of the T5 branch reproduced (Codex, agy, a Claude reviewer; 2026-11-28).

One test per fault. Each input is the reviewer's, or the fleet sentence that showed the fault.
"""
import html
import re
import sys
import time
import unicodedata

import pytest
import yaml

from tooling.cards import extract_cards as ec
from tooling.cards.extract_cards import clean_latex
from tooling.cards.generate_anki import convert_latex_to_anki


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch):
    for name in ("_id_prefix", "_id_scope", "_legacy_prefix"):
        monkeypatch.setattr(ec, name, None)
    for held in (ec._legacy_seen, ec._legacy_ids, ec._id_collision_warnings, ec._long_field_warnings,
                 ec._generic_front_warnings, ec._empty_drill_warnings):
        held.clear()


# ── cross-references ────────────────────────────────────────────────────────
@pytest.mark.parametrize("src, expected", [
    # a range keeps what lies between its ends
    (r"Modules~\ref{ch:M2}--\ref{ch:M5} cover it.", "Module 2 to Module 5 cover it."),
    (r"See \cref{ch:M5}, \cref{ch:M11}--\cref{ch:M14}.", "See Module 5 and Module 11 to Module 14."),
    (r"From \S\ref{sec:m7-a}--\S\ref{sec:m7-b} on.", "From Module 7 on."),
    # an \eqref the sentence needs is named, one in apposition is dropped
    (r"Compare \eqref{eq:m8-loss} and \cref{fig:m9-fit} before tuning.",
     "Compare the Module 8 equation and the Module 9 figure before tuning."),
    (r"This recovers \eqref{eq:dpo_core}.", "This recovers the equation."),
    (r"Since \eqref{eq:m3-loss} is convex, stop.", "Since the Module 3 equation is convex, stop."),
    (r"Substituting into \eqref{eq:m1-a} gives \eqref{eq:m2-b}.",
     "Substituting into the Module 1 equation gives the Module 2 equation."),
    (r"Derive the DPO gradient \eqref{eq:dpo_gradient} for intuition.", "Derive the DPO gradient for intuition."),
    (r"Advantage follows GRPO's \eqref{eq:GRPO_ADV}.", "Advantage follows GRPO's equation."),
    # the noun before a reference is not said twice
    (r"By Theorem~\ref{thm:m3-bayes}, it holds.", "By the Module 3 theorem, it holds."),
    (r"From Eqs.~\eqref{eq:m3-a} and \eqref{eq:m4-b}, done.", "From the Module 3 equation and the Module 4 equation, done."),
    (r"See page~\pageref{sec:m3-intro}.", "See Module 3."),
    (r"Problem~\ref{prob:m3-1} is similar.", "The Module 3 problem is similar."),
    (r"We apply the Bellman equation \eqref{eq:m3-bellman}.", "We apply the Bellman equation."),
    (r"See this Section~\ref{sec:intro} for more.", "See this chapter for more."),
    # an equation number in parentheses is the reference; a chapter in parentheses is an aside
    (r"Substituting (\ref{eq:m3-a}) into (\ref{eq:m4-b}) gives 0.",
     "Substituting the Module 3 equation into the Module 4 equation gives 0."),
    (r"Eq.~(\ref{eq:m3-loss}) defines it.", "The Module 3 equation defines it."),
    (r"The loss (\ref{eq:m3-loss}) is convex.", "The loss is convex."),
    (r"Agents loop (\cref{ch:M3}, \cref{ch:M4}).", "Agents loop."),
    (r"\begin{description}\item[\ref{ch:M3}] Attention.\end{description}", "- **Module 3** Attention."),
    # a comma between two named references ends a clause
    (r"Unlike Figure~\ref{fig:m1-old}, Figure~\ref{fig:m2-new} uses a log scale.",
     "Unlike the Module 1 figure, the Module 2 figure uses a log scale."),
    (r"Read \cref{ch:M1}, \cref{ch:M4}, and \cref{ch:M6}.", "Read Module 1, Module 4 and Module 6."),
    # a noun that is not the target's kind is prose, and the reference still says where
    (r"This is the same structural problem \cref{sec:m2-rlvr} raises.", "This is the same structural problem Module 2 raises."),
    (r"It reuses the same table \cref{ch:M2} uses.", "It reuses the same table Module 2 uses."),
    (r"As the earlier figure \ref{fig:m2-a} shows, it holds.", "As the earlier figure shows, it holds."),
    # a sentence may start after a closing brace
    (r"\noindent\textbf{How to use.} \autoref{app:quickref} is the recall sheet.",
     "How to use. The appendix is the recall sheet."),
])
def test_cross_references(src, expected):
    assert clean_latex(src) == expected


# ── text that is code or math ───────────────────────────────────────────────
@pytest.mark.parametrize("src, expected", [
    # a space before punctuation is part of the code
    (r"Put \texttt{COPY . .} last.", "Put COPY . . last."),
    (r"Run \texttt{pip install -e .} first.", "Run pip install -e . first."),
    (r"Use \texttt{cd ..} and see \texttt{::std::cout} too.", "Use cd .. and see ::std::cout too."),
    (r"a task \cite{x} . Next", "a task. Next"),
    (r"see Pan et al.~\cite{pan2024}.", "see Pan et al."),
    # the monospace font has no dash ligature, and '' in code is an empty string
    (r"Run \texttt{mypy --strict src/} -- then \code{git log --oneline}.", "Run `mypy --strict src/` – then `git log --oneline`."),
    (r"Pass \texttt{end=''} or \texttt{print(``hi'')}.", "Pass `end=''` or print(\"hi\")."),
    (r"\begin{itemize}\item \texttt{--no-cache} skips it\end{itemize}", "- `--no-cache` skips it"),
    # a macro that sets nothing takes the spaces after it, as in TeX
    (r"\texttt{a()}\allowbreak\texttt{.b()}\allowbreak .c() runs", "a().b().c() runs"),
    (r"\noindent\textbf{How} it works", "How it works"),
    # \texttt content is still LaTeX
    (r"tags (e.g., \texttt{<API>\ldots</API>}) that", "tags (e.g., `<API>…</API>`) that"),
    (r"Use \code{a<b} here.", "Use `a<b` here."),
    # \verb is literal
    (r"Type \verb|\ldots| and \verb|{,}| and \verb|a % b| here.", r"Type `\ldots` and `{,}` and `a % b` here."),
    (r"Use \verb|\{| once. % a comment", r"Use `\{` once."),
    (r"Ends 95\% of it \\% hidden", "Ends 95% of it"),
    # \( \) is math
    (r"From float32 \(\to\) int8 and \(\frac{a}{b} \le x_{t}\).", r"From float32 \(\to\) int8 and \(\frac{a}{b} \le x_{t}\)."),
    (r"A set \(S=\{a,b\}\) of 5\%.", r"A set \(S=\{a,b\}\) of 5%."),
    # a macro glued to math or to bold text still ends where TeX ends it
    (r"\noindent$[1.0,~ 0.9]$ and more", r"$[1.0,~ 0.9]$ and more"),
    (r"\item\textbf{Bold} text", "- Bold text"),
    # a list item with an empty label
    (r"\begin{itemize}\item[] plain\end{itemize}", "- plain"),
])
def test_code_and_math_are_left_as_written(src, expected):
    assert clean_latex(src) == expected


def test_code_in_a_listing_is_not_read_as_prose():
    out = clean_latex("\\begin{verbatim}\nre.findall(r\"\\S+\", s)  # \\dots\n\\end{verbatim}\nSee \\S 2\\ldots")
    assert 're.findall(r"\\S+", s)  # \\dots' in out and out.endswith("See §2…")


def test_deck_keeps_backslashes_in_inline_code():
    assert "<code>^&#92;S+@&#92;S+&#36;</code>" in convert_latex_to_anki(r"Match `^\S+@\S+$` here, see \S 3.")
    assert "§3" in convert_latex_to_anki(r"Match `^\S+@\S+$` here, see \S 3.")
    assert "<code>C:&#92;temp&#92;new</code>" in convert_latex_to_anki(r"Path `C:\temp\new` here.")


# ── steps ───────────────────────────────────────────────────────────────────
def test_a_comment_in_or_before_a_step_heading_is_not_text():
    src = "Intro.\n% \\textbf{Step 1: Old draft.}\n\\textbf{Step 1: Compute mean % note\nand variance.} Divide by n."
    assert clean_latex(ec._mark_steps(src)) == "Intro.\n\n**Step 1: Compute mean and variance.** Divide by n."


def test_a_mention_of_a_step_is_not_a_heading():
    src = r"\textbf{Step 1: Add.} Fine. \textbf{Step 2:} Then reuse the value from \textbf{Step 1} to finish."
    out = clean_latex(ec._mark_steps(src))
    assert out.count("**Step") == 2 and "from Step 1 to finish" in out


# ── interview fronts ────────────────────────────────────────────────────────
def test_untitled_interview_keeps_its_percent():
    tex = "\\begin{interviewcontext}\nWhat is the latency at 95\\% load? It is measured.\n\\end{interviewcontext}"
    assert ec.extract_interview_contexts(tex, "01.tex", "vol0", "ch01", set())[0]["front"] == "What is the latency at 95% load?"


@pytest.mark.parametrize("title, front", [
    ("When Asked: ``Why Not Just Fine-Tune?''",
     'How would you respond to “When Asked: "Why Not Just Fine-Tune?"” in an interview?'),
    ("Design Patterns", 'How would you discuss "Design Patterns" in an interview?'),
    ("State Machines", 'How would you discuss "State Machines" in an interview?'),
    ("Design a Rate Limiter", 'How would you respond to "Design a Rate Limiter" in an interview?'),
    ("Explain Attention", 'How would you respond to "Explain Attention" in an interview?'),
])
def test_interview_title_forms(title, front):
    tex = rf"\begin{{interviewcontext}}[{title}][TA-1.1]" "\nDescribe the keys.\n" r"\end{interviewcontext}"
    assert ec.extract_interview_contexts(tex, "01.tex", "vol0", "ch01", set())[0]["front"] == front


# ── terms and the glossary ──────────────────────────────────────────────────
def test_a_term_whose_name_has_braces_is_a_card():
    tex = (r"\term{\texttt{df.groupby}}{Splits a frame.}" "\n" r"\term[TA-1.2]{Cell State ($\mathbf{c}_t$)}{The memory.}"
           "\n" r"\term{Plain}{Still here.}")
    cards = ec.extract_terms(tex, "vol0/01_a.tex", "vol0", "ch01", set())
    assert [c["front"] for c in cards] == ["Define: df.groupby", r"Define: Cell State ($\mathbf{c}_t$)", "Define: Plain"]
    assert cards[1]["los_id"] == "TA-1.2" and cards[0]["back"] == "Splits a frame."


def _term(front, back="A definition.", source="vol0/01_a.tex", kind="term"):
    return {"type": kind, "id": f"{source}-{front}", "front": front, "back": back, "los_id": None, "source": source, "tags": []}


@pytest.mark.parametrize("module, glossary, dropped", [
    (_term("Define: $x y$"), _term("Define: $x-y$", source="vol0/C_glossary.tex"), 0),       # a minus is not a hyphen
    (_term("Define: Cache", back=""), _term("Define: Cache", source="vol0/C_glossary.tex"), 0),  # empty defines nothing
    (_term("Define: Recall"), _term("Define: Recall", source="vol0/04_m4_glossary_search.tex"), 0),  # a chapter
    (_term("Define: Ridge", kind="termbi"), _term("Define: Ridge", source="vol0/C_glossary.tex"), 1),
    (_term("Define: 95% Confidence Interval"), _term("Define: 95% Value at Risk", source="vol0/C_glossary.tex"), 0),
])
def test_glossary_duplicates(module, glossary, dropped):
    assert ec.drop_glossary_duplicates([{"cards": [module]}, {"cards": [glossary]}])[0] == dropped


def test_termbi_reverse_front_is_the_whole_definition():
    definition = "A regularized linear model that shrinks the fitted coefficients by adding $\\lambda \\sum_j \\beta_j^2$ to the loss."
    cards = ec.extract_termbi(rf"\termbi{{Ridge}}{{{definition}}}", "vol0/01_a.tex", "vol0", "ch01", set())
    assert cards[1]["front"] == f"What term describes: {definition}" and "..." not in cards[1]["back"]


# ── checkpoints ─────────────────────────────────────────────────────────────
def _checkpoints(items: str):
    tex = r"\begin{checkpointbox}\begin{enumerate}" + items + r"\end{enumerate}\end{checkpointbox}"
    return ec.extract_checkpoints(tex, "vol0/01_a.tex", "vol0", "ch01", set())


def test_a_short_question_is_still_a_card():
    cards = _checkpoints(r"\item Why BPE? \hfill\textit{(TA-1.1)} \item \hfill\textit{(TA-1.2)}")
    assert [(c["front"], c["los_id"]) for c in cards] == [("Why BPE?", "TA-1.1")]


@pytest.mark.parametrize("tag", ["(LOS TA-1.1)", "(TA-1.1, 1.2)", "(TA-1.1--TA-1.3)", "(TA-1.1a)", "(TA-1.1)"])
def test_every_tag_form_that_gives_the_los_leaves_the_front(tag):
    (card,) = _checkpoints(rf"\item Explain how attention weighs tokens. \hfill\textit{{{tag}}}")
    assert card["front"] == "Explain how attention weighs tokens." and card["los_id"] == "TA-1.1"


# ── IDs and configuration ───────────────────────────────────────────────────
def test_the_same_card_three_times_is_three_cards():
    seen: set[str] = set()
    ids = [ec.generate_card_id("vol0", "ch01", "PROB", "Find x", "Find x.", None, seen) for _ in range(3)]
    assert len(set(ids)) == 3 and ids[2] == ids[1] + "_2"


def test_a_letter_only_appendix_file_is_an_appendix():
    from pathlib import Path
    assert ec.id_scope(Path("appendices/C.tex"), "vol0") == ("app", "c")


def _guide(tmp_path, monkeypatch, qa: str, out: str = "cards"):
    guide = tmp_path / "g" / "guide"
    (guide / "chapters").mkdir(parents=True)
    (guide.parent / "guide_qa.yaml").write_text(qa)
    (guide / "chapters" / "03_m3_x.tex").write_text(r"\term{Caching}{A fast store.}" "\n")
    monkeypatch.chdir(guide)
    monkeypatch.setattr(sys, "argv", ["x", "chapters/03_m3_x.tex", "-o", out])
    return guide


def _ids(folder):
    return [c["id"] for c in yaml.safe_load((folder / "all_cards.yml").read_text())["cards"]]


@pytest.mark.parametrize("qa", ["cards: true\nlos: {prefix: TA}\n", "cards: [a]\nlos: {prefix: TA}\n"])
def test_a_section_of_the_wrong_shape_does_not_stop_the_run(tmp_path, monkeypatch, qa):
    guide = _guide(tmp_path, monkeypatch, qa)
    ec.main()
    assert _ids(guide / "cards") == ["ta-m3-3-TERM-CACHING"]


def test_guide_qa_that_is_not_a_mapping_is_reported(tmp_path, monkeypatch, capsys):
    guide = _guide(tmp_path, monkeypatch, "- just\n- a list\n")
    ec.main()
    assert _ids(guide / "cards") == ["m3-3-TERM-CACHING"] and "not a mapping" in capsys.readouterr().err


def test_the_prefix_is_the_input_guides_wherever_the_cards_go(tmp_path, monkeypatch):
    other = tmp_path / "other"
    (other / "cards").mkdir(parents=True)
    (other / "guide_qa.yaml").write_text("los: {prefix: ZZ}\n")
    _guide(tmp_path, monkeypatch, "los: {prefix: TA}\n", out=str(other / "cards"))
    ec.main()
    assert _ids(other / "cards") == ["ta-m3-3-TERM-CACHING"]


def test_a_file_that_no_longer_yields_cards_is_rewritten(tmp_path, monkeypatch):
    guide = _guide(tmp_path, monkeypatch, "los: {prefix: TA}\n")
    (guide / "chapters" / "04_m4_y.tex").write_text("No cards here.\n")
    (guide / "cards").mkdir()
    stale = guide / "cards" / "04_m4_y_cards.yml"
    stale.write_text("cards:\n- {id: old-id, type: term, front: f, back: b}\n")
    monkeypatch.setattr(sys, "argv", ["x", "chapters/03_m3_x.tex", "chapters/04_m4_y.tex", "-o", "cards"])
    ec.main()
    assert "old-id" not in stale.read_text() and _ids(guide / "cards") == ["ta-m3-3-TERM-CACHING"]


def test_long_fields_are_listed_only_for_cards_that_are_written(tmp_path, monkeypatch, capsys):
    guide = _guide(tmp_path, monkeypatch, "los: {prefix: TA}\n")
    long_text = "word " * 120
    (guide / "appendices").mkdir()
    (guide / "appendices" / "C_glossary.tex").write_text(rf"\term{{Caching}}{{{long_text}}}" "\n" rf"\term{{Only here}}{{{long_text}}}" "\n")
    monkeypatch.setattr(sys, "argv", ["x", "chapters/03_m3_x.tex", "appendices/C_glossary.tex", "-o", "cards"])
    ec.main()
    err = capsys.readouterr().err
    assert "Long fields, kept in full (1)" in err and "ONLY_HERE" in err and "app-c-TERM-CACHING" not in err


def test_two_interview_cards_with_one_front_are_reported(tmp_path, monkeypatch, capsys):
    guide = _guide(tmp_path, monkeypatch, "los: {prefix: TA}\n")
    box = r"\begin{interviewcontext}[Interview Context][TA-3.1]" "\nSay this about %s.\n" r"\end{interviewcontext}" "\n"
    (guide / "chapters" / "03_m3_x.tex").write_text(box % "caches" + box % "queues")
    ec.main()
    assert "Interview front used by 2 cards" in capsys.readouterr().err


# ── found while reading the fleet diff after the reviews ─────────────────────
CODE = "if x % 2 == 0:  # even\n    y = a_b['k'] -- 1 ; s = ''\n    print(f\"{x:.2f}\", d[\"$t\"], \"$5\", r\"\\S+\\alpha\")\n\n    z = ~mask & 1 < 2 ** kw"


@pytest.mark.parametrize("begin, env, lang", [
    (r"\begin{verbatim}", "verbatim", ""),
    (r"\begin{pycode}", "pycode", "python"),
    (r"\begin{bashcode}", "bashcode", "bash"),
    (r"\begin{jsoncode}", "jsoncode", "json"),
    (r"\begin{minted}[fontsize=\small]{cpp}", "minted", "cpp"),
    (r"\begin{lstlisting}[language=Python, style=x]", "lstlisting", "python"),
])
def test_a_listing_is_carried_as_written(begin, env, lang):
    src = f"Before 50\\%.\n% note\n{begin}\n{CODE}\n\\end{{{env}}}\nAfter."
    assert clean_latex(src) == f"Before 50%.\n\n```{lang}\n{CODE}\n```\n\nAfter."
    assert clean_latex(ec._mark_steps(src)) == clean_latex(src)


def test_a_listing_keeps_its_relative_indent_and_a_brace_it_starts_with():
    assert clean_latex("\\begin{verbatim}\n    a:\n      b\n\\end{verbatim}") == "```\na:\n  b\n```"
    assert clean_latex("\\begin{jsoncode}{\"a\": 1}\n\\end{jsoncode}") == "```json\n{\"a\": 1}\n```"


def test_a_commented_out_listing_is_a_comment():
    assert clean_latex("A.\n% \\begin{verbatim}\n% x\n% \\end{verbatim}\nB.") == "A.\n\nB."


def test_deck_shows_code_as_written():
    html = convert_latex_to_anki(f"Before.\n\n```python\n{CODE}\n```\n\nAfter `a % b`, `x = ''` and `--flag`.")
    import html as h
    assert h.unescape(html[html.index('">') + 2:html.index("</pre>")]) == CODE
    assert html.endswith("After <code>a % b</code>, <code>x = ''</code> and <code>--flag</code>.")
    from tooling.anki.yaml_to_apkg import convert_math_delimiters, escape_html_outside_math
    assert escape_html_outside_math(convert_math_delimiters(html)) == html


def test_code_the_deck_would_rewrite_is_sent_as_inline_code():
    card = clean_latex(r"From \texttt{\textbackslash n} to \texttt{\textbackslash r\textbackslash n}; use \texttt{\$ref} for \$5.")
    assert card == r"From `\n` to `\r\n`; use \$ref for \$5."
    assert convert_latex_to_anki(card) == "From <code>&#92;n</code> to <code>&#92;r&#92;n</code>; use &#36;ref for &#36;5."


@pytest.mark.parametrize("src, expected", [
    (r"in \texttt{<think>}\ldots\texttt{</think>} tags", "in `<think>`…`</think>` tags"),
    (r"the `Positive', `Neutral' labels; don't `stop' it", "the 'Positive', 'Neutral' labels; don't 'stop' it"),
    (r"\begin{tabularx}{\linewidth}{@{}lp{3cm}YY@{}} A & B \\ \end{tabularx}", "A | B"),
    (r"\begin{tabular}{lp{3.5cm}p{3.5cm}} A & \multicolumn{3}{@{}c@{}}{Kept} \\ \cmidrule(l){2-4} x & 1 \\ \end{tabular}", "A | Kept x | 1"),
    (r"3 is a \rule{2em}{0.4pt} prime. \rule{\linewidth}{0.4pt} x\rule{0pt}{3ex}", "3 is a ____ prime. x"),
    (r"\texttt{--randomly-seed=\textless N\textgreater} and \textasciitilde 5", "`--randomly-seed=<N>` and ~5"),
    (r"\texttt{def f(n):\textbackslash n\hspace{1em}yield n}", r"`def f(n):\n yield n`"),
    ("\\texttt{def f():\\textbackslash\n   n\\hspace{1em}n = 0}", r"`def f():\n n = 0`"),
    (r"$5$\texttimes$3$ at 90\textdegree", "$5$×$3$ at 90°"),
    (r"\texttt{<a $\to$ b>}", r"<a $\to$ b>"),      # math in code is still math
    (r"\begin{compacttable}\begin{tabular}{ll} A & B \\ \end{tabular}\end{compacttable}", "A | B"),
    (r"\begin{somebox}[title=x] text \end{somebox} on", "text on"),
])
def test_markup_does_not_leak(src, expected):
    assert clean_latex(src) == expected


def _problem(los, body, solution=None):
    block = rf"\begin{{solution}}{solution}\end{{solution}}" "\n" if solution else ""
    return rf"\begin{{problem}}[Title {los}][{los}][moderate][full]{body}\end{{problem}}" "\n" + block


def test_a_problem_never_takes_the_next_ones_answer():
    ec._missing_solution_warnings.clear()
    tex = _problem("TA-1.1", "How many?") + r"\textbf{Answer:} 48." + "\n" + _problem("TA-1.2", "Which one?", "The second.")
    cards = ec.extract_problems(tex, "01.tex", "vol0", "ch01", set())
    assert [(c["los_id"], c["back"]) for c in cards] == [("TA-1.2", "The second.")]
    assert ec._missing_solution_warnings == ["01.tex: TA-1.1"]


def test_a_solution_inside_the_problem_is_the_answer_not_the_question():
    ec._missing_solution_warnings.clear()
    tex = _problem("TA-1.1", r"Who yields? \begin{solution}The second.\end{solution}") + _problem("TA-1.2", "Which one?", "Other.")
    cards = ec.extract_problems(tex, "01.tex", "vol0", "ch01", set())
    assert [(c["front"], c["back"]) for c in cards] == [("Who yields?", "The second."), ("Which one?", "Other.")]
    assert ec._missing_solution_warnings == []


# ── second looks at the last round (2026-11-29) ─────────────────────────────

def test_a_long_reference_list_that_is_not_a_parenthesis_returns_at_once():
    text = '(see ' + '\n    and '.join(rf'Listing~\ref{{lst:m{i}}}' for i in range(1, 15)) + ' for code)'
    start = time.perf_counter()
    out = clean_latex(text)
    assert time.perf_counter() - start < 0.5
    assert 'the Module 14 listing for code' in out


def test_references_in_parentheses():
    for source, want in {
        r'The algorithm (\cref{ch:M1}) is linear.': 'The algorithm is linear.',
        r'By Eq.~(\ref{eq:m2-loss}), it falls.': 'By the Module 2 equation, it falls.',
        r'Substituting~(\ref{eq:m3-a}) into~(\ref{eq:m4-b}) gives zero.':
            'Substituting the Module 3 equation into the Module 4 equation gives zero.',
        r'See Eqs.~(\ref{eq:m1-a})--(\ref{eq:m2-b}).': 'See the Module 1 equation to the Module 2 equation.',
    }.items():
        assert clean_latex(source) == want


def test_a_reference_after_a_noun_of_another_kind_keeps_its_target():
    for source, want in {
        r'This is the same section \cref{ch:M2} covers.': 'This is the same section Module 2 covers.',
        r'The architecture figure \ref{fig_arch} shows it.': 'The architecture figure shows it.',
        r'The Bellman equations \eqref{eq:m1-a} and \eqref{eq:m2-b} agree.': 'The Bellman equations agree.',
    }.items():
        assert clean_latex(source) == want


def test_a_wrapped_line_is_not_a_new_sentence():
    assert clean_latex('It holds with\n\\cref{eq:m8-x}, then stops.').split() == 'It holds with the Module 8 equation, then stops.'.split()
    assert clean_latex('It holds.\n\\cref{eq:m8-x} stops.').split()[2] == 'The'
    assert clean_latex('It holds\n\n\\cref{eq:m8-x} stops.').split()[2] == 'The'
    assert clean_latex(r'\textbf{When It Breaks:} \cref{eq:m8-x} stops.').endswith('The Module 8 equation stops.')
    # a wrapped apposition is still an apposition
    assert 'Module' not in clean_latex('minimise the DPO loss\n\\eqref{eq:m8-x} by descent')


def test_listings_of_every_kind_reach_the_deck_as_written():
    for source, code in (
        ('\\begin{verbatim}\nall:\n\ttrue\n\\end{verbatim}', 'all:\n\ttrue'),
        ('\\begin{verbatim}\nAsk:\n```json\n{"a": 1}\n```\n\\end{verbatim}', 'Ask:\n```json\n{"a": 1}\n```'),
        ('\\begin{minted}{c#}\nint x = 1;\n\\end{minted}', 'int x = 1;'),
        ('\\begin{minted}[linenos] {python}\nx = 1\n\\end{minted}', 'x = 1'),
        ('\\begin{lstlisting}[language=Python, caption={Index a[0]}]\nx = a[0]\n\\end{lstlisting}', 'x = a[0]'),
        ('\\begin{verbatim}[INFO] ok\\end{verbatim}', '[INFO] ok'),
        ('\\begin{sqlcode}\nSELECT 5 % 2 -- n\n\\end{sqlcode}', 'SELECT 5 % 2 -- n'),
        ('\\begin{Verbatim}[fontsize=\\small]\na_b --x ~ $y$\n\\end{Verbatim}', 'a_b --x ~ $y$'),
    ):
        deck = convert_latex_to_anki(clean_latex(source))
        blocks = re.findall(r'<pre[^>]*>(.*?)</pre>', deck, re.S)
        assert [html.unescape(b) for b in blocks] == [code], source


def test_verb_reaches_the_deck_as_written():
    for code in (r'^\$\d+$', r'echo "\$HOME"', r'\cite{smith2020}', r'\begin{tabular}{ll}', r'\footnote{note}',
                 '`Hello ${name}`', 'SELECT `id` FROM t', 'a -- b', "end=''", r'\ldots', '<a> & b', '%matplotlib'):
        deck = convert_latex_to_anki(clean_latex(rf'Use \verb|{code}| here.'))
        assert [html.unescape(c) for c in re.findall(r'<code>(.*?)</code>', deck)] == [code]
        assert deck.startswith('Use <code>') and deck.endswith('</code> here.')
    two = convert_latex_to_anki(clean_latex(r'\verb|x=`pwd`| and \verb|y=`ls`|'))
    assert re.findall(r'<code>(.*?)</code>', two) == ['x=`pwd`', 'y=`ls`']


def test_texttt_with_markup_and_a_dollar_sign_reads_as_typed():
    assert convert_latex_to_anki(clean_latex(r'run \texttt{f <\$KEY>} now')) == 'run <code>f &lt;&#36;KEY&gt;</code> now'
    assert convert_latex_to_anki(clean_latex(r'run \texttt{tox -{}- -{}-no-cov} now')) == 'run <code>tox -- --no-cov</code> now'


def test_nothing_held_leaks_out_of_a_formula():
    assert clean_latex(r'$\text{\textasciitilde/data}$') == r'$\text{~/data}$'
    assert clean_latex(r'$\verb|a_b| = 1$') == r'$\verb|a_b| = 1$'
    assert clean_latex(r'$E[X] = \rule{2cm}{0.4pt}$') == r'$E[X] = \rule{2cm}{0.4pt}$'
    assert clean_latex(r'Fill in: \rule{2cm}{0.4pt}.') == 'Fill in: ____.'
    assert clean_latex(r"$P(\text{`yes'}) = f''(x) + \text{``no''}$") == r"""$P(\text{'yes'}) = f''(x) + \text{"no"}$"""


def test_text_symbols_by_name():
    for name, char in (('textasciicircum', '^'), ('textbar', '|'), ('textquotesingle', "'"), ('textunderscore', '_'),
                       ('textbullet', '•'), ('textdollar', r'\$'), ('textless', '<'), ('textbackslash', '\\')):
        assert clean_latex(rf'a\{name}{{}}b') == f'a{char}b', name


@pytest.mark.parametrize('src, expected', [
    (r'a line at 5000\,\AA{} wide', 'a line at 5000 Å wide'),
    (r'a 10\,\textmu m wire', 'a 10 µm wire'),           # read "a 10 m wire"
    (r'40\,\textcelsius, 5\,\textperthousand', '40 °C, 5 ‰'),
    (r'the \textalpha-level, \textrho{} and \textpsi', 'the α-level, ρ and ψ'),
    (r'\textGamma{} is not \textgamma', 'Γ is not γ'),
    # a group after a symbol is the text next to it, not its argument
    (r'within \textpm{0.05}\% of 10\,\textmu{l} or 5\,\textmu{m}', 'within ±0.05% of 10 µl or 5 µm'),
    (r'within \textpm{\textbf{0.05}}\%', 'within ±0.05%'),
    # a line break before the letters of a symbol's name is still a line break
    (r'rated AAA\\AA\\A', 'rated AAA AA A'),
    (r'$\begin{matrix}AB\\AA\\aa\end{matrix}$', r'$\begin{matrix}AB\\AA\\aa\end{matrix}$'),
    (r'one row\\\AA{} next', 'one row Å next'),
])
def test_units_and_greek_survive(src, expected):
    assert clean_latex(src) == expected


def test_each_greek_macro_gives_its_own_letter():
    names = ('alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mugreek nu xi omikron pi rho sigma varsigma '
             'tau upsilon phi chi psi omega Alpha Beta Gamma Delta Epsilon Zeta Eta Theta Iota Kappa Lambda Mu Nu Xi '
             'Omikron Pi Rho Sigma Tau Upsilon Phi Chi Psi Omega').split()      # as textgreek.sty declares them
    spelled = {'mugreek': 'mu', 'omikron': 'omicron', 'lambda': 'lamda', 'varsigma': 'final sigma'}
    for name in names:
        letter = f"GREEK {'CAPITAL' if name[0].isupper() else 'SMALL'} LETTER {spelled.get(name.lower(), name).upper()}"
        assert clean_latex(rf'a \text{name}{{}} b') == f'a {unicodedata.lookup(letter)} b', name


def _drills(tmp_path, *lines):
    f = tmp_path / '01_m1_x.tex'
    f.write_text('\n'.join([r'\begin{drill}[X-1.1]', *lines, r'\end{drill}', '']))
    return [(c['front'], c['back']) for c in ec.process_file(f, set())['cards'] if c['type'] == 'drill']


NESTED = r'$\sqrt{(1-\bar{\alpha}_t)/\bar{\alpha}_t}$'


@pytest.mark.parametrize('lines, front, back', [
    # the regexes stopped at this nesting: no card for the prompt, an empty back for the answer
    ([rf'\drillprompt{{Why {NESTED}?}}', r'\drillanswer{Scale.}'], f'Why {NESTED}?', '**Answer:**\nScale.'),
    ([r'\drillprompt{Q?}', rf'\drillanswer{{It is {NESTED}.}}'], 'Q?', f'**Answer:**\nIt is {NESTED}.'),
    ([r'\drillprompt{Q?}', r'\drillanswer{A.}', rf'\technique{{Write {NESTED}.}}'], 'Q?',
     f'**Answer:**\nA.\n\n---\n\n**Technique:**\nWrite {NESTED}.'),
    # the name of a field in a listing, or in the argument of another command, is not that field
    ([r'\drillprompt{Q?}', r'\verb|\drillanswer{5}|', r'\drillanswer{4}'], 'Q?', '**Answer:**\n4'),
    ([r'\drillprompt{Q?}', r'\begin{verbatim}', r'\drillanswer{5}', r'\end{verbatim}', r'\drillanswer{4}'], 'Q?',
     '**Answer:**\n4'),
    ([r'\drillprompt{Q?}', r'\verb|\drillanswer{|', r'\drillanswer{4}', r'\verb|}|'], 'Q?', '**Answer:**\n4'),
    ([r'\drillprompt{Q?}', r'\newcommand{\unused}{\drillanswer {5}}', r'\drillanswer {4}'], 'Q?', '**Answer:**\n4'),
    ([r'\drillprompt{May \verb|\drillanswer {x}| hold a space?}', r'\drillanswer{Yes.}'],
     r'May `\drillanswer {x}` hold a space?', '**Answer:**\nYes.'),
    # of two answers the first counts
    ([r'\drillprompt{Q?}', r'\drillanswer{A.}', r'\drillanswer{B.}'], 'Q?', '**Answer:**\nA.'),
    # a group around the fields only sets their type, with or without a layout command before it
    ([r'{\small\drillprompt{Q?}', r'\drillanswer{A.}}'], 'Q?', '**Answer:**\nA.'),
    ([r'\noindent {\small\drillprompt{Q?}', r'\drillanswer{A.}}'], 'Q?', '**Answer:**\nA.'),
    ([r'\noindent{\small\drillprompt{Q?}', r'\drillanswer{A.}}'], 'Q?', '**Answer:**\nA.'),
    ([r'\drillprompt{Q?}{\small\drillanswer{A.}}'], 'Q?', '**Answer:**\nA.'),
    # a brace in a listing opens no group
    ([r'\drillprompt{Q?}', r'\drillanswer{Use \verb|{\}| here.}'], 'Q?', r'**Answer:**' '\n' r'Use `{\}` here.'),
])
def test_the_fields_of_a_drill(tmp_path, lines, front, back):
    assert _drills(tmp_path, *lines) == [(front, back)]
    assert ec._empty_drill_warnings == []


def test_the_fields_of_a_drill_are_not_read_from_comments():
    assert ec._drill_fields('\\drillprompt{Q?}\n% \\drillanswer{5}\n% {\n\\drillanswer{4}') == {'drillprompt': 'Q?', 'drillanswer': '4'}


def test_a_drill_with_a_part_missing_is_reported(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / '01_m1_x.tex').write_text('\\begin{drill}[X-1.1]\n\\drillprompt{Name it.}\n\\end{drill}\n'
                                          '\\begin{drill}[X-1.2]\n\\drillanswer{Lost.}\n\\end{drill}\n')
    monkeypatch.setattr(sys, 'argv', ['extract_cards', '01_m1_x.tex', '-o', 'cards'])
    ec.main()
    report = capsys.readouterr().err
    assert 'Drills with a part missing (2)' in report
    assert 'no answer: Name it.' in report and 'no prompt, no card made: \\drillanswer{Lost.}' in report


def test_a_macro_before_a_command_or_a_formula_still_ends_there():
    assert clean_latex(r'\foo\textbf{How} it works') == 'How it works'
    assert clean_latex(r'\foo$x$ it works') == '$x$ it works'


def test_single_quotes_do_not_pair_across_code():
    assert clean_latex("The `foo` of users' data") == "The `foo` of users' data"
    assert clean_latex("the `big' one") == "the 'big' one"


def test_comments_are_not_structure(tmp_path):
    f = tmp_path / '01_m1_x.tex'
    f.write_text(
        '\\begin{problem}[X-1.1]\nWhat is two plus two? % \\begin{solution}5\\end{solution}\n\\end{problem}\n'
        '% \\begin{problem}Old draft\\end{problem}\n\\begin{solution}Four.\n\\begin{verbatim}\n%matplotlib inline\n'
        '\\end{verbatim}\nSee \\url{http://x.org/a%20b}. 50\\% off.\n\\end{solution}\n')
    (card,) = [c for c in ec.process_file(f, set())['cards'] if c['type'] == 'problem']
    assert card['front'] == 'What is two plus two?'
    assert card['back'].startswith('Four.') and '%matplotlib inline' in card['back'] and '50% off' in card['back']


@pytest.mark.parametrize('env', ['problem', 'problembox', 'vignette', 'drill', 'exercise', 'checkpoint'])
def test_a_solution_after_another_block_belongs_to_that_block(env):
    content = (f'\\begin{{problem}}First question here?\\end{{problem}}\n\\begin{{{env}}}Other\\end{{{env}}}\n'
               '\\begin{solution}Not mine.\\end{solution}')
    assert ec._own_solution('First question here?', content[content.index('\\end{problem}'):], 15000, 'x') == (
        'First question here?', None)


def test_step_headings_after_a_layout_macro():
    for lead in (r'\noindent', r'\medskip ', r'Init. \\[4pt] ', r'\vspace{2pt}'):
        assert '**Step 1: Compute loss.**' in ec._mark_steps(lead + r'\textbf{Step 1: Compute loss.} $L = 0$.')
    assert '**' not in ec._mark_steps(r'Carry \textbf{Step 1} into the next one.')


def test_titles_are_clean_on_the_front_and_unchanged_in_the_id():
    content = (r'\begin{keyconcept}[Human vs.\ AI]Body.\end{keyconcept}' r'\begin{redflag}[A 16\,GB trap---again]Body.\end{redflag}'
               r'\term{Big~O \& more}{Growth.}' r"\begin{vignette}[The 98\% ``rule'']Body.\end{vignette}")
    got = {}
    for fn in (ec.extract_keyconcepts, ec.extract_redflags, ec.extract_terms, ec.extract_vignettes):
        for c in fn(content, 's', 'vol0', 'ch01', set()):
            got[c['type']] = c['front'].split('\n')[0]
    assert got['keyconcept'] == 'Key Concept: Human vs. AI'
    assert got['redflag'] == 'Warning: A 16 GB trap—again'
    assert got['term'] == 'Define: Big O & more'
    assert got['vignette'] == 'Case Study: The 98% "rule"'


def test_a_brace_in_a_term_name_is_text():
    assert [c['front'] for c in ec.extract_terms(r'\term{\{}{Opening brace.}', 's', 'vol0', 'ch01', set())] == ['Define: {']
    assert ec.extract_terms(r'\term{ {} }{Nothing.}', 's', 'vol0', 'ch01', set()) == []


def test_terms_that_differ_by_a_minus_sign_in_either_kind_of_math():
    assert ec._term_key(r'Define: \(x y\)') != ec._term_key(r'Define: \(x-y\)')
    assert ec._term_key('Define: $x y$') != ec._term_key('Define: $x-y$')
    assert ec._term_key('Define: Fine-tuning') == ec._term_key('Define: fine tuning')


def test_only_a_los_code_is_cut_from_a_checkpoint_question():
    tag = ec._CHECKPOINT_LOS_TAG_RE
    for tail in (r'\hfill\textit{(TA-1.1)}', r'\hfill\textit{(LOS TA-1.1, 1.2)}', r'\hfill \textit{(TA-1.1--TA-1.3)}',
                 r'\hfill\textit{TA-1.1}', r'\hfill\textit{LOS TA-1.1}'):
        assert tag.sub('', 'Estimate cost. ' + tail) == 'Estimate cost.', tail
    assert 'Use GPT-4' in tag.sub('', r'Estimate cost. \hfill\textit{Use GPT-4}')


def test_cloze_braces_do_not_end_the_deletion():
    assert ec._part_cloze_braces(r'$\frac{a}{{{c1::\pi_\text{ref}}}(y)}$') == r'$\frac{a}{{{c1::\pi_\text{ref} }}(y)}$'
    assert ec._part_cloze_braces(r'{{c1::x_{a_{b}}}} and {{c2::y}}') == r'{{c1::x_{a_{b} } }} and {{c2::y}}'
    assert ec._part_cloze_braces(r'$\sqrt{{{c1::n}}}$') == r'$\sqrt{{{c1::n}}}$'


def test_long_lines_do_not_break_inside_code():
    from tooling.cards.wrap_long_lines import wrap_long_text
    span = '`' + 'from agents import Agent, Runner, and, more ' * 5 + '`'
    line = 'Connect an agent to the server with the SDK: ' + span + ' and then run it once more, please.'
    wrapped = wrap_long_text(line)
    assert span in wrapped and wrapped != line
    code = '```python\n' + 'x = call(a, b, c) + ' * 20 + '\n```'
    assert wrap_long_text(code) == code


def test_the_rubric_heading_is_not_printed_twice():
    content = (r'\begin{vignette}[T]Scenario text here.\end{vignette}\begin{solution}\textbf{Answer Rubric:} Q1: yes.\end{solution}')
    (card,) = ec.extract_vignettes(content, 's', 'vol0', 'ch01', set())
    assert card['back'].count('Answer Rubric') == 1 and card['back'].endswith('Q1: yes.')


def test_formulas_that_touch_are_not_a_display():
    assert clean_latex(r'($\sim$$50$\,MB on H100, $\sim$$200$ cycles)') == r'($\sim 50$ MB on H100, $\sim 200$ cycles)'
    assert clean_latex('Then $$x = 1$$ and $y$.') == 'Then $$x = 1$$ and $y$.'
    assert clean_latex(r'It costs \$5 and $x$ more.') == r'It costs \$5 and $x$ more.'


class TestLastDelta:
    """Edge cases from the last second look; none occurs in the fleet on 2026-11-29."""

    @pytest.mark.parametrize("before", [r"\lstinline|%|", r"\url|a%20b|", r"\href[page=2]{a%20b}{L}", r"\path+50%+", r"\mintinline{python}|5 % 2|"])
    def test_a_percent_in_an_inline_literal_is_not_a_comment(self, before):
        from tooling.cards.extract_cards import _strip_comments
        assert r"\term{x}{y}" in _strip_comments(before + r"\term{x}{y}")

    def test_a_formula_inside_a_display_is_not_a_touching_pair(self):
        assert "$$" in clean_latex(r"$$\text{$x$}$$ $y$")

    def test_touching_formulas_are_still_joined(self):
        assert clean_latex(r"about $\sim$$50$ percent").count("$") == 2

    @pytest.mark.parametrize("text, out", [
        (r"{{c1::{{c2::x}}}}", r"{{c1::{{c2::x}}}}"),
        (r"{{c1::\}}}", r"{{c1::\} }}"),
        (r"{{c1::\text{a\\}}}", r"{{c1::\text{a\\} }}"),
        (r"{{c1::\pi_\text{ref}}}", r"{{c1::\pi_\text{ref} }}"),
    ])
    def test_cloze_braces(self, text, out):
        from tooling.cards.extract_cards import _part_cloze_braces
        assert _part_cloze_braces(text) == out

    def test_a_cleaned_term_name_is_not_cleaned_again(self):
        from tooling.cards.extract_cards import extract_terms
        front = extract_terms(r"\term{95\% \(x_{i}\)}{Interval.}", "c.tex", "m1", "1", set())[0]["front"]
        assert front == r"Define: 95% \(x_{i}\)"

    def test_a_model_name_is_not_a_los_tag(self):
        from tooling.cards.extract_cards import _CHECKPOINT_LOS_TAG_RE
        assert not _CHECKPOINT_LOS_TAG_RE.search(r"\hfill\textit{(GPT-4)}")
        assert _CHECKPOINT_LOS_TAG_RE.search(r"\hfill\textit{(DLP2-4.1, 4.2)}")
        assert _CHECKPOINT_LOS_TAG_RE.search(r"\hfill\textit{(EAS-G1.2)}")

    def test_a_run_of_backticks_inside_a_block_does_not_close_it(self):
        from tooling.cards.generate_anki import convert_latex_to_anki
        html = convert_latex_to_anki("```\na````b\nc\n```\nAfter")
        assert "a````b" in html and html.index("c") < html.index("</pre>") < html.index("After")

    def test_an_inline_span_is_not_the_start_of_a_block(self):
        from tooling.cards.wrap_long_lines import wrap_long_text
        out = wrap_long_text("```a``b```\n" + "A sentence that goes on. " * 20)
        assert max(len(line) for line in out.split("\n")) <= 200

    def test_a_listing_option_with_a_command_in_braces(self):
        tex = "\\begin{lstlisting}[language=Python, caption={The \\texttt{f} call}]\nx = 1\n\\end{lstlisting}"
        assert clean_latex(tex).strip() == "```python\nx = 1\n```"
