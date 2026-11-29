r"""audit_runon_lists: what counts as an inline run-on list, and what only looks like one."""
from __future__ import annotations

import pytest

from tooling.audits.fleet.audit_runon_lists import scan_text


@pytest.mark.parametrize("text", [
    r"Steps: (1)~load the data, (2)~clean it, (3)~ship it.",
    r"It fails when (a) the cache is cold, (b) the key is stale, or (c) the clock drifts.",
    r"Check (1) & one thing (2) & another, then (1) this, (2) that, (3) the other.",
    r"\begin{tabular}{p{9cm}} DPIA & (1) describe it, (2) assess it, (3) reduce it \\ \end{tabular}",  # a list in a cell
    r"\begin{tabular}{p{3cm}} (1) a, (2) b, (3) $c$ \\ \end{tabular}",
    "(1) a, (2) b,\n\\begin{figure}\\end{figure}\n(3) c.",  # a float does not end its paragraph
    "% \\begin{figure}\n(1) a, (2) b, (3) c.\n% \\end{figure}",
])
def test_a_run_on_list_is_flagged(text):
    assert scan_text(text) == 1


@pytest.mark.parametrize("text", [
    "Leaked secrets (1) & Likely (3) & Severe (5) \\\\\nPrompt injection (2) & Rare (1) & Low (1) \\\\",
    "Report & Art.~73(2) \\\\\nDeath & Art.~73(4) \\\\\nSpread & Art.~73(3) \\\\",
    "8 (8)  & 64 (8) & 128 (8) & x \\\\",
    "\\begin{tikzpicture}\n\\node (a) at (0,0) {x};\n\\draw (a) -- (b); \\draw (c) -- (d); \\draw (e) -- (a);\n\\end{tikzpicture}",
    r"\begin{figure*}[t] x \caption{Three ways. (a)~All. (b)~Windowed. (c)~Shifted.} \end{figure*}",
    "A (1) \\tabularnewline\nB (2) \\tabularnewline\nC (3) \\tabularnewline",
    "% (1) a, (2) b, (3) c\n50\\% of it.",
    r"Only two: (1) this and (2) that.",
])
def test_table_values_and_figures_are_not_lists(text):
    assert scan_text(text) == 0


def test_text_after_a_figure_still_counts():
    fig = "\\begin{tikzpicture}\\draw (a) -- (b) ;\\end{tikzpicture}"
    assert scan_text(fig + " Then (1) load, (2) clean, (3) ship.") == 1
