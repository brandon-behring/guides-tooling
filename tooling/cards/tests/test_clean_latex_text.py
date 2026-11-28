r"""Regression tests: text fixes in the card extractor (guides-manning ROADMAP T5).

Every case here was wrong on real cards: labels printed as text, set braces that
vanished in MathJax, stray braces, swallowed spaces, LOS tags on checkpoint fronts.
"""
import pytest

from tooling.anki.yaml_to_apkg import convert_math_delimiters
from tooling.cards import extract_cards as ec
from tooling.cards.extract_cards import clean_latex
from tooling.cards.generate_anki import convert_latex_to_anki


@pytest.mark.parametrize("src, expected", [
    # lists
    (r"\begin{description}\item[Greedy] take the top\end{description}", "- **Greedy** take the top"),
    (r"\begin{description}\item[Cost:] low\end{description}", "- **Cost:** low"),
    (r"\begin{enumerate}\item[(a)] one\item two\end{enumerate}", "- **(a)** one\n- two"),
    (r"\item[\texttt{max(c, key=lambda n: c[n])}] removed", "- **max(c, key=lambda n: c[n])** removed"),
    # text symbols
    (r"wait\ldots done", "wait… done"),
    (r"tools=[\dots], x", "tools=[…], x"),
    (r"42 U.S.C. \S 12112 and \S3.2", "42 U.S.C. §12112 and §3.2"),
    # braces
    (r"\textbf{5{,}760} rows", "5,760 rows"),
    (r"\textbf{a \emph{b \texttt{c}} d} e", "a b c d e"),
    (r"\texttt{\{x: \{y\}\}} set", "{x: {y}} set"),
    (r"\emph{the {\em inner} word}.", None),
    (r"set \texttt{NUM\_HASH\_BINS} to 5", "set NUM_HASH_BINS to 5"),  # adjacent sentinels
    # spaces before punctuation
    (r"the \texttt{.env} file", "the .env file"),
    (r"why is 0.3 != 0.1", "why is 0.3 != 0.1"),
    (r"a claim~\parencite{x2020}.", "a claim."),
    (r"a claim \footnote{n}, then", "a claim, then"),
    # substeps
    (r"\substep{Size $2^{n}$}{States $= (\text{b}+1)^{\text{p}}$ here}", "**Step 1: Size $2^{n}$**\nStates $= (\\text{b}+1)^{\\text{p}}$ here"),
])
def test_text(src, expected):
    out = clean_latex(src)
    if expected is None:  # only: no stray or one-sided brace
        assert out.count("{") == out.count("}")
    else:
        assert out == expected
    assert "\x00" not in out and "\x01" not in out and "\x02" not in out


@pytest.mark.parametrize("src, expected", [
    (r"See \cref{ch:M3}.", "See Module 3."),
    (r"\Cref{ch:M3} draws the line", "Module 3 draws the line"),
    (r"held by last click. (Ch~\ref{ch:M11})", "held by last click."),
    (r"as defined (\S\ref{sec:m3-faithfulness})---context", "as defined—context"),
    (r"a claim (see \Cref{sec:m2-x} and \cref{sec:m4-y}).", "a claim."),
    (r"the axes from \S\ref{sec:m3-a}--\S\ref{sec:m3-b}: code", "the axes from Module 3: code"),
    (r"cause from \cref{sec:m4-failure-modes,sec:m6-mcp}.", "cause from Module 4 and Module 6."),
    (r"discipline from \cref{ch:M2} / \cref{ch:M3}: plot", "discipline from Module 2 and Module 3: plot"),
    (r"That is how Eleanor's Ch~\ref{ch:M1} analysis", "That is how Eleanor's Module 1 analysis"),
    (r"a batch \cref{ch:M1} builds", "a batch Module 1 builds"),
    (r"seed it with \Cref{eq:m8-deltaL}, read", "seed it with the Module 8 equation, read"),
    (r"\Cref{fig:arch} shows it", "The figure shows it"),
    (r"the optimal policy \eqref{eq:opt}.", "the optimal policy."),
    (r"substituting \eqref{eq:opt} gives", "substituting the equation gives"),
    (r"from the \cref{ch:M4} rule", "from the Module 4 rule"),
    (r"in \cref{app:glossary}", "in the appendix"),
    (r"in \cref{sec:intro}", "in the chapter"),
])
def test_cross_references_never_print_a_label(src, expected):
    assert clean_latex(src) == expected


@pytest.mark.parametrize("src, expected", [
    (r"the set $\{a, b\}$ here", r"the set $\{a, b\}$ here"),
    (r"with $\mathit{loss\_val}$ now", r"with $\mathit{loss\_val}$ now"),
    (r"so $F \& B$ and $\#x$", r"so $F \& B$ and $\#x$"),
    (r"costs \texttt{a\_b} \& \#1 \{x\}", "costs a_b & #1 {x}"),
])
def test_escapes_stay_escaped_only_in_math(src, expected):
    assert clean_latex(src) == expected


def test_set_braces_reach_mathjax():
    assert r"\(\{a, b\}\)" in convert_math_delimiters(convert_latex_to_anki(clean_latex(r"the set $\{a, b\}$ here")))


def test_deck_converter_keeps_section_sign_and_ellipsis():
    out = convert_latex_to_anki(r"Define: 42 U.S.C. \S 12112 \ldots and $x \in S$")
    assert "§12112 …" in out


def _problem(diff):
    ec._difficulty_warnings.clear()
    tex = (r"\begin{problem}[T][TA-1.1]" + (f"[{diff}]" if diff is not None else "")
           + r" Compute the mean of the sample. \end{problem}\begin{solution}Two.\end{solution}")
    return ec.extract_problems(tex, "01.tex", "vol0", "ch01", set())[0]


@pytest.mark.parametrize("raw, level", [
    ("easy", "foundation"), ("Basic", "foundation"), ("moderate", "standard"), ("medium", "standard"),
    ("intermediate", "standard"), ("core", "standard"), ("standard", "standard"), ("hard", "stretch"),
    ("advanced", "stretch"), ("challenge", "stretch"), ("stretch", "stretch")])
def test_difficulty_synonyms(raw, level):
    c = _problem(raw)
    assert c["difficulty"] == level and f"difficulty:{level}" in c["tags"] and not ec._difficulty_warnings


@pytest.mark.parametrize("raw", ["applied", "conceptual", "design"])
def test_problem_kinds_are_not_difficulties(raw):
    c = _problem(raw)
    assert "difficulty" not in c and f"kind:{raw}" in c["tags"] and not ec._difficulty_warnings


def test_unknown_difficulty_warns_and_empty_does_not():
    assert "difficulty" not in _problem("spicy")
    assert len(ec._difficulty_warnings) == 1 and "'spicy'" in ec._difficulty_warnings[0]
    assert "difficulty" not in _problem("") and not ec._difficulty_warnings


@pytest.mark.parametrize("tag, los", [
    (r"\hfill\textit{(DLP2-2.1)}", "DLP2-2.1"), (r"\hfill\textit{(TA-1.1, TA-1.2)}", "TA-1.1"),
    (r"\hfill \textit{(TA-1.1 / TA-1.2)}", "TA-1.1")])
def test_checkpoint_front_drops_the_los_tag_and_keeps_the_id(tag, los):
    tex = (r"\begin{tcolorbox}[checkpointbox, title={Self-Check}]\begin{enumerate}" "\n"
           r"\item What is a tensor's rank (see \textit{(note)})? " + tag
           + r"\checkpointanswer{The number of axes.}" "\n" r"\end{enumerate}\end{tcolorbox}")
    c = ec.extract_checkpoints(tex, "02.tex", "vol0", "ch02", set())[0]
    assert c["front"] == "What is a tensor's rank (see (note))?" and c["los_id"] == los
