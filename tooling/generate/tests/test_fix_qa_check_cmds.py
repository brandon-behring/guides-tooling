"""fix_qa_check_cmds: page-count and overfull checks read main_digital.*, then main.* (gm#80)."""
import os
import shutil
import subprocess
import sys

import pytest
import yaml

from tooling.generate import fix_qa_check_cmds as fx
from tooling.qa._check_exec import vet_check_cmd

REL = "../../tooling"
OLD_PAGE = (r"""python3 -c \"import subprocess,re,shutil; pdf='guide/{pdf}'; r=subprocess.run(['pdfinfo',pdf],"""
            r"""capture_output=True,text=True); m=re.search(r'Pages:\\s*(\\d+)',r.stdout); print(m.group(1))\"""")
OLD_LOG = ("PYTHONPATH=../../tooling python3 -m tooling.validation.check_latex_warnings guide/{log}"
           " --json 2>/dev/null | python3 -c \\\"import sys,json; print(json.load(sys.stdin).get('overfull_50pt',0))\\\"")


def _sample(stem):
    return f'''guide: x
# a comment that must stay
metrics:
  page_count:
    description: "Compiled PDF page count"
    target: 200
    check_cmd: "{OLD_PAGE.format(pdf=stem + '.pdf')}"
  latex_overflow_visible:
    target: 0
    check_cmd: "{OLD_LOG.format(log=stem + '.log')}"
  bib_count:
    check_cmd: "grep -c '^@' guide/references.bib"
readiness_checks:
  - name: "Build"
    cmd: "make -C guide pilot; test -f guide/main.pdf"
  - name: "LaTeX Presentation"
    cmd: "PYTHONPATH=../../tooling python3 -m tooling.validation.check_latex_warnings guide/{stem}.log --threshold-red 5"
'''


@pytest.mark.parametrize("stem", ["main", "main_digital"])
def test_both_styles_become_digital_first(stem):
    new, changed = fx.rewrite(_sample(stem), REL)
    assert changed
    fx._verify(new, REL)
    cfg = yaml.safe_load(new)
    page = cfg["metrics"]["page_count"]["check_cmd"]
    assert "('guide/main_digital.pdf','guide/main.pdf')" in page
    assert "guide/main_digital.log guide/main.log --json" in cfg["metrics"]["latex_overflow_visible"]["check_cmd"]
    assert "guide/main_digital.log guide/main.log --threshold-red 5" in cfg["readiness_checks"][1]["cmd"]


@pytest.mark.parametrize("stem", ["main", "main_digital"])
def test_idempotent_and_every_other_line_untouched(stem):
    old = _sample(stem)
    new, _ = fx.rewrite(old, REL)
    assert fx.rewrite(new, REL) == (new, False)
    differing = [a for a, b in zip(old.split("\n"), new.split("\n"), strict=True) if a != b]
    assert len(differing) == 3 and all("cmd:" in line for line in differing)


def test_the_two_styles_converge():
    assert fx.rewrite(_sample("main"), REL)[0] == fx.rewrite(_sample("main_digital"), REL)[0]


def test_new_commands_pass_vetting():
    cfg = yaml.safe_load(fx.rewrite(_sample("main"), REL)[0])
    cmds = [m["check_cmd"] for m in cfg["metrics"].values()] + [c["cmd"] for c in cfg["readiness_checks"]]
    assert [vet_check_cmd(c) for c in cmds] == [None] * len(cmds)


def _older(path, seconds: int) -> None:
    then = path.stat().st_mtime - seconds
    os.utime(path, (then, then))


@pytest.mark.skipif(not shutil.which("pdfinfo"), reason="pdfinfo not installed")
@pytest.mark.parametrize("present, stale, expected", [
    (("main_digital", "main"), "main", "2"), (("main_digital", "main"), "main_digital", "1"),
    (("main",), None, "1"), (("main_digital",), None, "2"), ((), None, "unknown")])
def test_page_count_reads_the_newer_pdf(tmp_path, present, stale, expected):
    pages = {"main": 1, "main_digital": 2}
    (tmp_path / "guide").mkdir()
    for stem in present:
        (tmp_path / "guide" / f"{stem}.pdf").write_bytes(_pdf(pages[stem]))
    if stale:
        _older(tmp_path / "guide" / f"{stale}.pdf", 60)
    out = subprocess.run(fx.PAGE_TMPL, shell=True, cwd=tmp_path, capture_output=True, text=True)
    assert out.stdout.strip() == expected, out.stderr


def _pdf(pages: int) -> bytes:
    kids = " ".join(f"{3 + i} 0 R" for i in range(pages))
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", f"<< /Type /Pages /Kids [{kids}] /Count {pages} >>"]
    objs += ["<< /Type /Page /Parent 2 0 R /MediaBox [0 0 10 10] >>"] * pages
    body, offsets = b"%PDF-1.4\n", []
    for n, obj in enumerate(objs, 1):
        offsets.append(len(body))
        body += f"{n} 0 obj\n{obj}\nendobj\n".encode()
    xref = len(body)
    body += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    body += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    return body + f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()


@pytest.mark.parametrize("present, stale, overfull", [
    (("main_digital", "main"), "main", 1), (("main_digital", "main"), "main_digital", 0), (("main",), None, 0)])
def test_overfull_check_reads_the_newer_log(tmp_path, present, stale, overfull):
    text = {"main": "clean\n", "main_digital": "Overfull \\hbox (60.0pt too wide) in paragraph\n"}
    for stem in present:
        (tmp_path / f"{stem}.log").write_text(text[stem])
    if stale:
        _older(tmp_path / f"{stale}.log", 60)
    args = [sys.executable, "-m", "tooling.validation.check_latex_warnings", str(tmp_path / "main_digital.log"),
            str(tmp_path / "main.log"), "--json"]
    out = subprocess.run(args, capture_output=True, text=True)
    assert yaml.safe_load(out.stdout)["overfull_50pt"] == overfull, out.stderr


def test_no_log_at_all_is_an_error(tmp_path):
    args = [sys.executable, "-m", "tooling.validation.check_latex_warnings", str(tmp_path / "a.log"), str(tmp_path / "b.log")]
    out = subprocess.run(args, capture_output=True, text=True)
    assert out.returncode == 1 and "no log file found" in out.stderr and not out.stdout
