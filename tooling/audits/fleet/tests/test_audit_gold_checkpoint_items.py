r"""G1 sees both checkpoint forms: \item[LOS] and \item ... \hfill\textit{(LOS)} (gt#25)."""
from __future__ import annotations

from tooling.audits.fleet.audit_gold import count_stub_checkpoint_items, iter_checkpoint_items

LONG = "Explain why the estimator is unbiased only when assignment is ignorable given covariates"


def _count(tmp_path, body):
    (tmp_path / "01_a.tex").write_text(body, encoding="utf-8")
    return count_stub_checkpoint_items(tmp_path)


def test_short_hfill_item_is_a_stub(tmp_path):
    body = (r"\begin{enumerate}" "\n" rf"\item {LONG}? \hfill\textit{{(TA-1.1)}}" "\n"
            r"\item What is it? \hfill\textit{(TA-1.2)}" "\n" r"\end{enumerate}")
    assert _count(tmp_path, body) == (2, 1, [])


def test_tag_words_do_not_count(tmp_path):
    nine = "Explain why the estimator is unbiased under random assignment"  # 9 words
    assert _count(tmp_path, rf"\item {nine} \hfill \textit{{(TA-1.1, TA-1.2)}}") == (1, 1, [])


def test_bracket_item_cannot_borrow_the_next_items_words(tmp_path):
    body = rf"\item[TA-1.1] Too short. \item {LONG}? \hfill\textit{{(TA-1.2)}} \end{{enumerate}}"
    assert _count(tmp_path, body) == (2, 1, [])


def test_bracket_item_with_a_nested_list_is_unchanged(tmp_path):
    body = rf"\item[TA-1.1] Three parts: \begin{{enumerate}} \item {LONG} \end{{enumerate}}"
    assert _count(tmp_path, body) == (1, 0, [])


def test_bracket_item_with_a_tag_counts_once(tmp_path):
    body = rf"\item[TA-1.1] {LONG} \hfill\textit{{(TA-1.1)}} \end{{enumerate}}"
    assert _count(tmp_path, body) == (1, 0, [])


def test_plain_items_comments_and_other_italics_are_ignored(tmp_path):
    body = "\n".join([
        r"\item A plain list item.",
        r"% \item Old. \hfill\textit{(TA-9.9)}",
        r"\item Right aligned \hfill\textit{(a note)}",
        rf"\item {LONG} \hfill\textit{{(TA-1.1)}}",
    ])
    assert _count(tmp_path, body) == (1, 0, [])


def test_items_come_in_file_order_with_offsets():
    body = r"\item One \hfill\textit{(TA-1.1)}" "\n" r"\item[TA-1.2] Two \item[TA-1.3] Three \end{enumerate}"
    items = iter_checkpoint_items(body)
    assert [i.los for i in items] == ["TA-1.1", "TA-1.2", "TA-1.3"]
    assert all(body.startswith("\\item", i.start) for i in items) and items[0].body.strip() == "One"
