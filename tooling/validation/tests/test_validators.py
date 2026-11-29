r"""Tests for the LaTeX validators (check_refs, extract_los, check_latex_warnings).

Locks in the "PR #4 review" fixes (guides-tooling#4): a commented-out \label/\ref/\los is ignored,
an explicitly-named missing file errors, and wrapped undef-refs / overfull \vbox / per-source undef
columns are detected. Runs the real scripts as subprocesses against tiny fixtures (faithful to the
CLI behaviour the course-guide repos invoke).
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

VALID = Path(__file__).resolve().parents[1]  # tooling/validation/
CHECK_REFS = VALID / "check_refs.py"
EXTRACT_LOS = VALID / "extract_los.py"
CHECK_LATEX = VALID / "check_latex_warnings.py"


def _run(*args):
    return subprocess.run([sys.executable, *map(str, args)], capture_output=True, text=True)


# --------------------------------------------------------------------- check_refs.py
def test_check_refs_commented_label_does_not_satisfy_ref(tmp_path):  # p11
    f = tmp_path / "a.tex"
    f.write_text(r"\ref{ch:method}" + "\n" + r"% \label{ch:method}" + "\n")
    r = _run(CHECK_REFS, f)
    assert r.returncode == 1, r.stdout  # a commented-out \label must NOT satisfy a live \ref
    assert "Undefined reference" in r.stdout


def test_check_refs_inline_commented_ref_not_flagged(tmp_path):  # p12
    f = tmp_path / "a.tex"
    f.write_text(r"\label{good}" + "\n" + r"\ref{good}  % \ref{bogus}" + "\n")
    r = _run(CHECK_REFS, f)
    assert r.returncode == 0, r.stdout + r.stderr  # inline-commented \ref{bogus} must be ignored
    assert "valid" in r.stdout.lower()


def test_check_refs_missing_explicit_file_errors(tmp_path):  # p14
    r = _run(CHECK_REFS, tmp_path / "does_not_exist.tex")
    assert r.returncode == 1
    assert "not found" in (r.stdout + r.stderr).lower()


# --------------------------------------------------------------------- extract_los.py
def test_extract_los_missing_explicit_file_errors(tmp_path):  # p13
    r = _run(EXTRACT_LOS, tmp_path / "nope.tex", "--validate")
    assert r.returncode == 1
    assert "not found" in (r.stdout + r.stderr).lower()


def test_extract_los_ignores_commented_los(tmp_path):  # p15
    f = tmp_path / "a.tex"
    f.write_text(r"\los{PY-1.1}{define}{Real one}" + "\n"
                 + r"% \los{PY-9.9}{bogus}{Commented out}" + "\n")
    r = _run(EXTRACT_LOS, f)
    assert r.returncode == 0, r.stderr
    assert "Total LOS: 1" in r.stdout  # the commented-out \los is not counted


# --------------------------------------------------------------------- check_latex_warnings.py
def test_latex_wrapped_undef_ref_detected(tmp_path):  # p16
    log = tmp_path / "b.log"
    label = "x" * 70  # forces the warning across LaTeX's ~79-col wrap
    log.write_text(f"LaTeX Warning: Reference `{label}' on page 5\nundefined on input line 42.\n")
    r = _run(CHECK_LATEX, log, "--json")
    assert r.returncode == 1, r.stdout  # a real (wrapped) undef ref must fail the gate
    assert json.loads(r.stdout)["undef_references"] >= 1


def test_latex_vbox_detected(tmp_path):  # p27
    log = tmp_path / "b.log"
    log.write_text("Overfull \\vbox (72.0pt too high) detected has occurred\n")
    r = _run(CHECK_LATEX, log, "--json")
    assert json.loads(r.stdout)["overfull_vbox"] >= 1


def test_latex_by_source_has_undef_columns(tmp_path):  # p18
    log = tmp_path / "b.log"
    log.write_text("(./sections/intro.tex\nLaTeX Warning: Reference `foo' undefined on input line 3.\n")
    r = _run(CHECK_LATEX, log, "--by-file")
    assert "undef_ref" in r.stdout  # the gated columns are present in the per-source table


def test_latex_section_source_attribution(tmp_path):  # p17
    log = tmp_path / "b.log"
    log.write_text("(./sections/intro.tex\nOverfull \\hbox (60.0pt too wide) in paragraph\n")
    r = _run(CHECK_LATEX, log, "--json", "--by-file")
    by_source = json.loads(r.stdout)["by_source"]
    assert any("sections/intro.tex" in s for s in by_source)  # attributed to sections/, not the log


# --------------------------------------------------------------- adversarial-review fixes (f1/f3/f4)
def test_check_refs_linebreak_then_comment_is_a_comment(tmp_path):  # f1: \\% starts a comment
    f = tmp_path / "a.tex"
    # `\\` is a LaTeX line-break; the following `%` IS a comment (even backslash run), so `\label{x}`
    # on that tail is commented out and a live `\ref{x}` must be undefined. The pre-fix stripper looked
    # only at the immediately-preceding char and wrongly treated `\\%` as an escaped percent.
    f.write_text(r"\ref{x}" + "\n" + r"row end \\% \label{x}" + "\n")
    r = _run(CHECK_REFS, f)
    assert r.returncode == 1, r.stdout  # commented-out label → \ref{x} undefined
    assert "Undefined reference" in r.stdout


def test_check_refs_percent_in_url_is_not_a_comment(tmp_path):  # f3: %XX inside \url{} is literal
    f = tmp_path / "a.tex"
    # The %20 inside \url{} must NOT truncate the line; the \label{good} after it stays live so the
    # \ref{good} resolves. The pre-fix stripper cut at the first %, dropping the label.
    f.write_text(r"\url{http://example.com/a%20b} \label{good}" + "\n" + r"\ref{good}" + "\n")
    r = _run(CHECK_REFS, f)
    assert r.returncode == 0, r.stdout + r.stderr  # URL's % did not eat the trailing \label
    assert "valid" in r.stdout.lower()


def test_extract_los_question_mark_glob_is_expanded(tmp_path):  # f4: ?/[] are globs, not literals
    (tmp_path / "ch_01.tex").write_text(r"\los{PY-1.1}{define}{Real one}" + "\n")
    # `ch_0?.tex` has no `*` but IS a glob (glob.has_magic); it must expand to ch_01.tex, not be treated
    # as a missing literal path (which the new fail-loud missing-file branch would turn into exit 1).
    r = subprocess.run(
        [sys.executable, str(EXTRACT_LOS), "ch_0?.tex"], capture_output=True, text=True, cwd=tmp_path
    )
    assert r.returncode == 0, r.stdout + r.stderr  # the ? glob expanded; no fatal "not found"
    assert "Total LOS: 1" in r.stdout


# --------------------------------------------------------------- biber's .blg (guides-manning ROADMAP T5)
MISSING_ENTRY = "[1822] Biber.pm:1234> WARN - I didn't find a database entry for 'nakano2021webgpt' (section 0)\n"


def test_latex_missing_bib_entry_in_the_blg_fails(tmp_path):
    (tmp_path / "b.log").write_text("all good\n")
    (tmp_path / "b.blg").write_text(MISSING_ENTRY)
    r = _run(CHECK_LATEX, tmp_path / "b.log", "--json")
    assert r.returncode == 1 and json.loads(r.stdout)["missing_bib_entries"] == 1
    r = _run(CHECK_LATEX, tmp_path / "b.log", "--verbose", "--by-file")
    assert r.returncode == 1 and "Missing bib entries:    1" in r.stdout and "nakano2021webgpt" in r.stdout


def test_latex_benign_or_absent_blg_passes(tmp_path):
    (tmp_path / "b.log").write_text("all good\n")
    assert _run(CHECK_LATEX, tmp_path / "b.log", "--json").returncode == 0
    (tmp_path / "b.blg").write_text("[1] Biber.pm:1> WARN - Name in key 'x' is empty\n")
    r = _run(CHECK_LATEX, tmp_path / "b.log", "--json")
    assert r.returncode == 0 and json.loads(r.stdout)["missing_bib_entries"] == 0


CROSSREF_ENTRY = "[1] Biber.pm:1> WARN - I didn't find a database entry for crossref 'conf2026' in entry 'paper' - ignoring (section 0)\n"


def test_latex_missing_crossref_entry_fails(tmp_path):
    (tmp_path / "b.log").write_text("all good\n")
    (tmp_path / "b.blg").write_text(CROSSREF_ENTRY)
    (tmp_path / "b.bcf").write_text("<bcf:citekey order=\"1\">paper</bcf:citekey>\n")  # the crossref is not a cite key
    assert json.loads(_run(CHECK_LATEX, tmp_path / "b.log", "--json").stdout)["missing_bib_entries"] == 1


def test_latex_blg_warning_for_a_key_no_longer_cited_is_stale(tmp_path):
    (tmp_path / "b.log").write_text("all good\n")
    (tmp_path / "b.blg").write_text(MISSING_ENTRY)
    (tmp_path / "b.bcf").write_text("<bcf:citekey order=\"1\" intorder=\"1\">other2020key</bcf:citekey>\n")
    r = _run(CHECK_LATEX, tmp_path / "b.log", "--json")
    assert r.returncode == 0 and json.loads(r.stdout)["missing_bib_entries"] == 0
    (tmp_path / "b.bcf").write_text("<bcf:citekey order=\"1\" intorder=\"1\">nakano2021webgpt</bcf:citekey>\n")
    assert json.loads(_run(CHECK_LATEX, tmp_path / "b.log", "--json").stdout)["missing_bib_entries"] == 1


def test_latex_bcf_keys_are_xml(tmp_path):
    # "smith&jones2020" is written smith&amp;jones2020 in the .bcf; the .blg names the key itself.
    (tmp_path / "b.log").write_text("all good\n")
    (tmp_path / "b.blg").write_text(MISSING_ENTRY.replace("nakano2021webgpt", "smith&jones2020"))
    (tmp_path / "b.bcf").write_text("<bcf:citekey order=\"1\">smith&amp;jones2020</bcf:citekey>\n")
    assert json.loads(_run(CHECK_LATEX, tmp_path / "b.log", "--json").stdout)["missing_bib_entries"] == 1


def test_latex_unreadable_blg_is_reported_not_raised(tmp_path):
    (tmp_path / "b.log").write_text("all good\n")
    (tmp_path / "b.blg").mkdir()
    r = _run(CHECK_LATEX, tmp_path / "b.log", "--json")
    assert r.returncode == 1 and "Traceback" not in r.stderr and json.loads(r.stdout)["missing_bib_entries"] == 1
