r"""Worked solutions keep their ``\textbf{Step N ...}`` markers (guides-manning ROADMAP T5)."""
import pytest

from tooling.audits.guide.audit_atomicity import classify_atomicity, count_step_markers
from tooling.cards import extract_cards as ec
from tooling.cards.generate_anki import convert_latex_to_anki


def _back(solution):
    tex = (r"\begin{problem}[T][TA-1.1] Compute the mean of the sample. \end{problem}" "\n"
           rf"\begin{{solution}}{solution}\end{{solution}}")
    return ec.extract_problems(tex, "01.tex", "vol0", "ch01", set())[0]


@pytest.mark.parametrize("src, expected", [
    ("\\textbf{Step 1:} Add.\n\\textbf{Step 2 --- divide.} Then.", "**Step 1:** Add.\n\n**Step 2 — divide.** Then."),
    ("\\textbf{Approach:} Sum.\n\n\\textbf{Step 1 (one matrix):} Go.", "Approach: Sum.\n\n**Step 1 (one matrix):** Go."),
    ("Sum. \\textbf{Step 2: Size $2^{n}$ of \\texttt{a\\_b}.} Go.", "Sum.\n\n**Step 2: Size $2^{n}$ of a_b.** Go."),
    ("**Step 1:** Add.\n\n**Step 2:** Divide.", "**Step 1:** Add.\n\n**Step 2:** Divide."),
    ("\\textbf{Stepwise} is bold, and so is \\textbf{Answer:} 4.", "Stepwise is bold, and so is Answer: 4."),
])
def test_step_markers_survive(src, expected):
    assert _back(src)["back"] == expected


def test_a_step_in_a_list_stays_a_bullet():
    assert _back(r"\begin{itemize}\item \textbf{Step 1:} Add.\end{itemize}")["back"] == "- **Step 1:** Add."


def test_deck_renders_bold_steps():
    assert "<b>Step 1:</b> Add." in convert_latex_to_anki(_back(r"\textbf{Step 1:} Add.")["back"])


def test_atomicity_counts_the_steps():
    card = _back("\n\n".join(rf"\textbf{{Step {n}:}} " + "Work through the part. " * 10 for n in range(1, 8)))
    assert count_step_markers(card["back"]) == 7
    severity, reasons = classify_atomicity(card)
    assert severity == "compound" and any("7 steps" in r for r in reasons)
