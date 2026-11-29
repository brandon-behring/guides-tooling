#!/usr/bin/env python3
# ruff: noqa: W605
r"""audit_gold.py -- live Gold-tier runner for the guides-manning fleet (roadmap T2).

Ported from ``course_learning/scripts/audit_gold.py`` and rewired onto the
``tooling.*`` package + the T1 per-guide audit suite
(``tooling.audits.guide.*``). The proven machinery is carried over verbatim
(the ``HonestReport`` PASS / GOLD-ELIGIBLE / SCAFFOLD-ONLY / FAIL
classification, the live-truth ``git_metadata`` header, ``gold_exceptions``
waiver parsing, and the G5 scaffold/TBV/word/citation checks); the gate logic
is brought up to the 7-gate Gold definition in
``tooling/standards/tier_model.md``:

  G1  retrieval coverage (100%) + zero checkpoint stubs (short items whose text is
      boilerplate across three or more modules; see ``checkpoint_stubs``).
  G2  **13**-audit clean: the twelve binary audits emit no failure, AND
      ``back_content`` reports zero CRITICAL and zero HIGH (MEDIUM/INFO advisory).
  G3  built per-chapter decks (>= max(2, chapters-1)) + a complete deck + an
      ``anki.course_map`` covering every module; waiver ``decks_complete_only``.
      (Built-artifact check -- run ``make decks`` first; see check_gate3_decks.)
  G4  size-aware crossref floor (no family detection -- the fleet is all-Manning).
  G5  source-fidelity doc: >=500 non-template words, >=3 citation markers, a
      dedicated "E/F source verification" section; scaffold/TBV text fails.
  G6  dashboard zero RED; waiver ``dashboard_red_waiver``.
  G7  filename-keyed currency appendices E/F: a dated, non-stub
      ``E_post_course_updates.tex`` within the guide's velocity SLA (+ MEAP
      version tie), and a >=3-debate ``F_contrasting_opinions_open_debates.tex``;
      F waiver ``debates_waiver``.

Classification (G5 is the soft gate -- a guide that clears every *other* gate
but lacks a hand-authored fidelity doc is structurally Gold-eligible):

  PASS           -- all 7 gates pass.
  GOLD-ELIGIBLE  -- every non-G5 gate passes; G5 doc is MISSING.
  SCAFFOLD-ONLY  -- every non-G5 gate passes; G5 doc EXISTS but is scaffold/thin.
  FAIL           -- any non-G5 gate fails.

The G2 binary audits do not share a failure convention: some exit non-zero only
under ``--strict``/``--check``, some print a leading ``FAIL`` line but exit 0,
and ``margin_quality`` / ``term_consistency`` signal neither (advisory-only in
their CLI form). G2 therefore detects a failure as ``exit_code != 0`` (running
each audit with its strict/check flag) OR a ``^FAIL`` line in the output.

Known limitations (documented T2 scope -- see the PR thread):
- **G2 binary-gates 9 of the 11 audits.** ``margin_quality`` and
  ``term_consistency`` expose no pass/fail gate in their current CLI, so a bad
  margin density or a cross-guide term conflict is advisory, not a G2 failure.
  Making them gate (a ``--strict`` mode on those two T1 audits) is a tracked
  follow-up, not part of this runner port.
- **G3 is a built-artifact check, not a live ``make decks`` build.** Run
  ``make decks`` / ``make decks-all`` before auditing; a clean checkout with no
  built ``.apkg`` fails "decks/ missing". Gold is locally-verified, not CI-wired.
- **G7's E/F checks are structural + per-item citation presence** (date stamp,
  item/debate counts, the per-debate anchor, the velocity SLA; and, since gt#33
  row 7, >=1 resolvable citation marker per E currency item and per F Position,
  gated by ``G7_CITES_STRICT``). They still do not semantically verify that a
  cited source supports the claim beside it -- that is the G5 "E/F source
  verification" section's job.
- **The MEAP version<->date "at-or-after" tie is deferred to T4** (the
  MEAP-freshness checker, which carries clean version+date data); here G7 only
  checks that a pinned ``vN`` version is named in E.

Machine-local precondition: G3/G6 (and G7's dashboard reads) check BUILT
artifacts, which are gitignored -- a fresh checkout scores 0 Gold everywhere.
Rebuild first (~4 min on 16 cores from the host repo root)::

    ls */*/guide/Makefile | xargs -P 16 -I{} make -C "$(dirname {})" pilot
    make dashboards && make decks-all   # then run this audit

Exit codes: fleet mode AND ``--guide`` mode exit 1 when any audited guide
classifies FAIL or SCAFFOLD-ONLY (single-guide exit-0-on-FAIL was a defect,
fixed 2026-08; automation may rely on the exit code). GOLD-ELIGIBLE exits 0.

Usage:
    python -m tooling.audits.fleet.audit_gold                 # all Silver-PASS
    python -m tooling.audits.fleet.audit_gold --guide <slug>  # single guide
    python -m tooling.audits.fleet.audit_gold --verbose
    python -m tooling.audits.fleet.audit_gold --report        # write markdown
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

import yaml

from tooling import discovery, layout, paths
from tooling._fail_loud import read_text_or_warn, warn_audit_error

REPORTS_DIR = paths.host_root() / "reports"

# ---------------------------------------------------------------------------
# G2 -- the thirteen gated audits.
# ---------------------------------------------------------------------------
# The twelve binary audits, each mapped to the flag that makes it exit non-zero on
# its OWN failure condition (empty = no strict flag needed). check_gate2 treats
# a failure as any non-zero exit OR a leading "FAIL" line, so all ten run
# uniformly: crossref_quality exits 1 on broken refs; card_presentation prints
# "FAIL" and exits 0; the --strict/--check audits exit non-zero on failure.
#
# T2b: margin_quality and term_consistency now EXPOSE a --strict gate (margin =
# density/quality RED; term = within-guide duplicate definitions). They are
# deliberately still run WITHOUT --strict here -- activating the gate today would
# regress 4 of the 5 live Gold guides (ai_model_evaluation + docker_in_action_2e
# are margin-RED; nlp_in_action + llms_in_production carry within-guide term
# dupes), which is a content-remediation / threshold-calibration decision, not a
# tooling toggle. Flip these two to ["--strict"] once that pass lands. They are
# still invoked (flagless) so a future leading "FAIL" line is caught, not skipped.
#
# audit_checkpoint_originality and audit_content_substance are registered FLAGLESS
# during the warning-first rollout of their detectors: in advisory mode each
# reports but never emits a "FAIL" line, so neither gates anything (Gold count is
# unchanged). Flip each to ["--strict"] -- and relabel G2 (14-/15-audit) -- once
# its sweep clears the fleet (originality: zero template-tailed / verbatim-LOS
# items; content_substance: margin-clone rate under MAX_DUP_RATE fleet-wide).
GUIDE_AUDITS: dict[str, list[str]] = {
    "audit_atomicity": ["--check"],
    "audit_box_styles": ["--strict"],       # gated: every used tcolorbox style is defined
    "audit_card_presentation": [],          # FAIL via ^FAIL line; exits 0
    "audit_card_quality": ["--strict"],
    "audit_checkpoint_bloom_verbs": ["--strict"],  # gated: 0 duplicated-verb LOS
    "audit_checkpoint_originality": [],     # advisory (warning-first): 0 template-tailed
                                            # checkpoints; flip to ["--strict"] post-sweep
    "audit_content_freshness": ["--strict"],
    "audit_content_quality": ["--strict"],
    "audit_content_substance": [],          # advisory (warning-first): cloned margins /
                                            # no retrieval; flip to ["--strict"] post-sweep
    "audit_crossref_quality": [],           # exits 1 on broken refs
    "audit_margin_quality": ["--strict-templates"],  # gated: 0 content-free templated
                                            # margins (density/quality --strict still T2b)
    "audit_retrieval_coverage": ["--strict"],
    "audit_solution_quality": ["--strict"],
    "audit_term_consistency": [],           # --strict exists (T2b); not gated yet
}

RETRIEVAL_RE = re.compile(r"coverage\s+([\d.]+)%", re.IGNORECASE)
FAIL_RE = re.compile(r"^FAIL\b", re.MULTILINE)
# Out-of-scope markers only. "No card files found" is intentionally NOT here:
# for a card-bearing audit it is a real Gold-blocking failure (the audit exits
# non-zero), not a scope skip.
NOT_FOUND_RE = re.compile(r"Error: guide.*not found|No guides found")
CROSSREF_RE = re.compile(r"\\crossrefmargin\{")
# The bracket form as one regex. G1 no longer reads it (iter_checkpoint_items does both forms);
# audit_checkpoint_bloom_verbs still imports it.
CHECKPOINT_ITEM_RE = re.compile(
    r"\\item\[([A-Z][A-Z0-9-]*-[\d.]+)\](.*?)(?=\\item\[|\\end\{)", re.DOTALL
)

_LOS_ID = r"[A-Z][A-Z0-9-]*-\d[\d.]*"
# The other checkpoint form: ``\item Question text \hfill\textit{(LOS-1.2)}``.
CHECKPOINT_HFILL_TAG_RE = re.compile(
    # After the ID, a note that stays on the line and inside the braces: "(TA-1.2, recall)",
    # "(TA-1.2 (recall))". A tag with its ")" missing matches nothing, not the next item's tag.
    r"\\hfill\s*\\textit\s*\{\s*\(\s*(" + _LOS_ID + r")(?:[^(){}\n]|\([^(){}\n]*\))*\)\s*\}"
)
_BRACKET_LOS_RE = re.compile(r"\s*\[\s*(" + _LOS_ID + r")\s*\]")
# Any other optional label (\item[Q1], \item[\textbf{a}]) is a label, not words of the item.
_ITEM_LABEL_RE = re.compile(r"\s*\[[^\]]*\]")
_ITEM_TOKEN_RE = re.compile(
    r"\\(begin|end)\s*\{[^{}]*\}|\\item\b|" + CHECKPOINT_HFILL_TAG_RE.pattern
)
_VERBATIM_RE = re.compile(r"\\begin\{(verbatim\*?|lstlisting|minted)\}.*?\\end\{\1\}", re.DOTALL)
# A comment runs from a live % to the end of its line. Not live: the % of ``\%``, and a %
# inside ``\verb|..|``. In ``\\%`` the backslashes are a line break and the % is live.
_DEAD_RE = re.compile(r"\\verb\*?(?P<d>[^a-zA-Z*\s]).*?(?P=d)|\\.|(?P<comment>%[^\n]*)")


def _blank(m: re.Match) -> str:
    return re.sub(r"[^\n]", " ", m.group(0))


def mask_dead_text(content: str) -> str:
    """``content`` with verbatim listings and comments blanked, every offset and line kept."""
    live = _VERBATIM_RE.sub(_blank, content)
    return _DEAD_RE.sub(lambda m: " " * len(m.group(0)) if m.group("comment") else m.group(0), live)


class CheckpointItem(NamedTuple):
    """One LOS-tagged checkpoint item, in either form."""
    start: int
    los: str
    body: str


def iter_checkpoint_items(content: str) -> list[CheckpointItem]:
    r"""Every LOS-tagged checkpoint item, in file order.

    Two forms: ``\item[LOS-1.2] body`` and ``\item body \hfill\textit{(LOS-1.2)}``.
    An item runs from its ``\item`` to the next ``\item`` of the same list or to that
    list's ``\end``, so its body keeps a nested list or equation, written before or
    after the tag, and never borrows a neighbour's words. A tag belongs to the
    innermost item open where it stands. The body leaves out the tag and comments.
    """
    # Commented-out text and listings are not items and not words; blanking keeps every offset.
    live = mask_dead_text(content)
    found: list[list] = []            # [start, body_start, end, los]
    open_at: dict[int, list] = {}     # environment depth -> the item open in it
    depth = 0

    def close(d: int, end: int) -> None:
        item = open_at.pop(d, None)
        if item is not None:
            item[2] = end

    for tok in _ITEM_TOKEN_RE.finditer(live):
        if tok.group(1) == "begin":
            depth += 1
        elif tok.group(1) == "end":
            close(depth, tok.start())
            depth -= 1
        elif tok.group(2):            # a \hfill tag
            if open_at and open_at[max(open_at)][3] is None:
                open_at[max(open_at)][3] = tok.group(2)
        else:                         # \item
            close(depth, tok.start())
            bracket = _BRACKET_LOS_RE.match(live, tok.end())
            label = bracket or _ITEM_LABEL_RE.match(live, tok.end())
            item = [tok.start(), label.end() if label else tok.end(), len(live),
                    bracket.group(1) if bracket else None]
            open_at[depth] = item
            found.append(item)
    return [
        CheckpointItem(start, los, CHECKPOINT_HFILL_TAG_RE.sub(" ", live[body_start:end]))
        for start, body_start, end, los in found if los
    ]


# ---------------------------------------------------------------------------
# G5 -- source-fidelity doc thresholds (carried over verbatim).
# ---------------------------------------------------------------------------
SCAFFOLD_SIGNATURES = [
    "aggressive-pace promotion",
    "deep spot-check would be scoped as a separate content-QA pass",
    "Subsequent revisions may deepen",
    "scaffolded by `scripts/scaffold_gold_audit.py`",
]
AUTHOR_RE = re.compile(r"\*\*Guide\*\*:\s*`[^`]+`\s*\([^,]*,\s*([^)]+)\)")
FIDELITY_CITATION_RE = re.compile(
    r"(?i)(book\s*§|Ch\.?\s*\d+|Chapter\s*\d+|Figure\s*\d+|Table\s*\d+|p\.\s*\d+)"
)
FIDELITY_MIN_CITATIONS = 3
FIDELITY_MIN_WORDS = 500
# T0 addition: G5 must record that the E/F appendices were source-verified.
EF_VERIFICATION_RE = re.compile(r"(?i)E/F\s+source\s+verification")

# ---------------------------------------------------------------------------
# G4 size-aware crossref floor.
# ---------------------------------------------------------------------------
G4_LARGE_MIN_CHAPTERS = 10
G4_LARGE_MIN_TOTAL = 6
G4_LARGE_MIN_FILES = 4

# ---------------------------------------------------------------------------
# G6 dashboard.
# ---------------------------------------------------------------------------
G6_DASHBOARD_RED_THRESHOLD = 1

# ---------------------------------------------------------------------------
# G7 -- currency appendices + velocity SLA.
# ---------------------------------------------------------------------------
E_FILENAME = "E_post_course_updates.tex"
F_FILENAME = "F_contrasting_opinions_open_debates.tex"
G7_MIN_CURRENCY_ITEMS = 3
G7_MIN_DEBATES = 3
# F citation floor: a contested debate is only honest if its Positions are cited.
# Enforce max(G7_F_CITE_FLOOR, 2 x debates) resolvable citation markers across the
# (comment-stripped) appendix, so verdict flags alone cannot pass an uncited F.
G7_F_CITE_FLOOR = 6
# Per-item citation checks (gt#33 row 7; owner-ruled BLOCKING on landing, 2026-08-28).
# True: an uncited E currency item or an uncited F Position fails G7. False: the
# same counts are computed and shown in the G7 detail as advisory but gate nothing.
# This constant is the policy knob -- flip it here, do not add a CLI flag.
G7_CITES_STRICT = True
E_ITEM_MIN_CITES = 1
F_POSITION_MIN_CITES = 1
# A stub E: "No significant {breaking changes / best-practice shifts / ...}
# identified yet" and the like. Substantive change items still naming a surface
# do not match because of the trailing "yet".
E_STUB_RE = re.compile(r"(?i)no\s+(?:significant|notable|major)\b.{0,50}?\byet\b")
WHAT_HOLDS_RE = re.compile(r"(?i)(still\s+hold|what\s+still|source[-\s]stability|stability)")
# E date stamp: "current as of 2026-06" or "as of June 2026".
E_DATE_ISO_RE = re.compile(r"(?i)(?:current\s+)?as\s+of\s+(\d{4})-(\d{2})")
E_DATE_WORD_RE = re.compile(r"(?i)(?:current\s+)?as\s+of\s+([A-Z][a-z]+)\.?\s+(\d{4})")
_MONTHS = {
    m: i + 1 for i, m in enumerate(
        ["january", "february", "march", "april", "may", "june", "july",
         "august", "september", "october", "november", "december"]
    )
}
# Common 3-letter abbreviations ("as of Jun 2026" / "Sept 2026").
_MONTHS.update({"jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7,
                "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12})
# Currency-item / debate structural markers. E currency items are item-level
# (itemize \item or per-update \subsection); top-level \section headers are
# category/framing groupings ("Library & API Changes"), NOT individual items.
ITEM_RE = re.compile(r"^\s*\\item\b", re.MULTILINE)
SUBSECTION_RE = re.compile(r"^\s*\\(?:subsection|paragraph)\*?\{", re.MULTILINE)
# Anchored to the per-debate bold marker (\textbf{Where the book sits.}), NOT the
# loose phrase: every F template's intro prose also says "...names where the book
# sits..." once, which would otherwise inflate the debate count by 1.
WHERE_BOOK_RE = re.compile(r"(?i)\\textbf\{[^}]*?where\s+(?:this|the)\s+book\s+sits")
VERDICT_RE = re.compile(r"(?i)(well[-\s]supported|contested|dated)")
# G7 per-item spans -- pinned definitions (tier_model.md §G7, gt#33 row 7):
#   E item     = a \subsection/\paragraph block (an \item when the appendix has no
#                subsections) that appears BEFORE the "what still holds" \section; the
#                source-stability notes after it are not currency items.
#   F Position = from \textbf{Position X ...} to the next Position marker or the
#                debate's "where the book sits" anchor, whichever comes first -- a
#                citation in the verdict paragraph cannot credit a Position.
WHAT_HOLDS_SECTION_RE = re.compile(
    r"^\s*\\section\*?\{[^}]*(?:still\s+hold|what\s+still|source[-\s]stability|stability)",
    re.MULTILINE | re.IGNORECASE,
)
F_POSITION_RE = re.compile(r"\\textbf\{\s*Position\s+[A-Z]\b", re.IGNORECASE)
# Resolvable citation markers (same family as the epilogue gate): a biblatex cite
# command, an arXiv id, a DOI, or an http(s) permalink. Counted on comment-stripped
# text so a fresh scaffold's commented example-cites do not satisfy the floor.
F_CITE_RES = (
    re.compile(r"\\(?:parencite|cite|footcite|textcite|autocite|href)\b"),
    re.compile(r"\b\d{4}\.\d{4,5}\b"),       # arXiv id
    re.compile(r"10\.\d{4,}/\S+"),            # DOI
    re.compile(r"https?://"),                 # permalink
)


def _strip_tex_comments(text: str) -> str:
    """Drop full-line and trailing TeX comments (ignoring escaped ``\\%``)."""
    out = []
    for line in text.splitlines():
        m = re.search(r"(?<!\\)%", line)
        out.append(line[: m.start()] if m else line)
    return "\n".join(out)

VELOCITY_MAX_AGE_MONTHS = {"fast": 6, "medium": 12, "slow": 18}
SHELF_VELOCITY = {
    "ai-agents": "fast",
    "ai-engineering-and-llm-apps": "fast",
    "llms-and-transformers": "fast",
    "rag-and-search": "fast",
    "evaluation-alignment-safety": "fast",
    "generative-ai-and-diffusion": "medium",
    "graphs-and-knowledge-graphs": "medium",
    "ml-engineering-and-mlops": "medium",
    "deep-learning": "medium",
    "ml-and-data-foundations": "slow",
    "reinforcement-learning": "slow",
    "software-engineering-and-python": "slow",
}
DEFAULT_VELOCITY = "medium"


# ---------------------------------------------------------------------------
# guide_qa.yaml + source_manifest readers.
# ---------------------------------------------------------------------------

def load_guide_qa(guide_dir: Path) -> dict:
    """Parse guide_qa.yaml (sibling of guide/): ``{}`` when absent or empty, RAISES when broken.

    A malformed or unreadable guide_qa.yaml used to come back as ``{}`` silently,
    which dropped every waiver / velocity / course_map the file carried and let
    G3 / G6 / G7 evaluate defaults as if the author had written none (gt#33 row 8).
    The ``ValueError`` propagates to ``main()``'s per-guide handler, which records
    the guide as ``G0: audit error`` -> class FAIL, exit 1.
    """
    qa = guide_dir / "guide_qa.yaml"
    if not qa.exists():
        return {}
    try:
        data = yaml.safe_load(qa.read_text(errors="replace"))
    except (OSError, yaml.YAMLError) as exc:
        warn_audit_error("audit_gold.load_guide_qa", qa, exc)
        raise ValueError(f"unreadable guide_qa.yaml: {qa}: {type(exc).__name__}: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        exc = TypeError(f"top level is {type(data).__name__}, expected a mapping")
        warn_audit_error("audit_gold.load_guide_qa", qa, exc)
        raise ValueError(f"malformed guide_qa.yaml: {qa}: {exc}")
    return data


def _is_true(value) -> bool:
    return value is True or (isinstance(value, str) and value.strip().lower() == "true")


def get_gold_exceptions(qa: dict) -> dict:
    exc = qa.get("gold_exceptions")
    return exc if isinstance(exc, dict) else {}


def get_velocity(guide_dir: Path, qa: dict) -> str:
    """gold.velocity from guide_qa.yaml, else the topic-shelf default."""
    gold = qa.get("gold")
    if isinstance(gold, dict):
        v = gold.get("velocity")
        if isinstance(v, str) and v.strip().lower() in VELOCITY_MAX_AGE_MONTHS:
            return v.strip().lower()
    shelf = guide_dir.parent.name
    return SHELF_VELOCITY.get(shelf, DEFAULT_VELOCITY)


def meap_version(guide_dir: Path) -> str | None:
    """The covered MEAP version from review/source_manifest.md, or None.

    Returns the value of the ``**MEAP version**: <v>`` line (the authoritative
    field per tier_model.md G7). A literal ``TBV`` is returned as-is so the
    caller can treat it as "MEAP but version unpinned".
    """
    manifest = layout.source_manifest(guide_dir)
    if not manifest.exists():
        return None
    text = manifest.read_text(errors="replace")
    m = re.search(r"(?im)^\s*[-*]?\s*\*\*MEAP version\*\*:\s*(.+)$", text)
    if m:
        return m.group(1).strip()
    # Fall back to a publication-status check so non-MEAP guides return None.
    if re.search(r"(?im)^\s*[-*]?\s*\*\*Publication status\*\*:\s*meap", text):
        return "unspecified"
    return None


# ---------------------------------------------------------------------------
# Subprocess helpers.
# ---------------------------------------------------------------------------

def git_metadata() -> dict[str, str]:
    """git SHA + dirty status + UTC timestamp for the live-truth header."""
    root = str(paths.host_root())
    try:
        sha = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=root,
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        porcelain = subprocess.run(
            ["git", "status", "--porcelain"], cwd=root,
            capture_output=True, text=True, check=True,
        ).stdout
    except (subprocess.CalledProcessError, FileNotFoundError):
        return {"sha": "unknown", "dirty": "unknown",
                "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    return {
        "sha": sha,
        "dirty": "true" if porcelain.strip() else "false",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def _audit_env() -> dict[str, str]:
    """Ensure the tooling mount is importable in the audit subprocess."""
    env = dict(os.environ)
    mount = str(paths.package_root())
    existing = env.get("PYTHONPATH", "")
    if mount not in existing.split(os.pathsep):
        env["PYTHONPATH"] = mount + (os.pathsep + existing if existing else "")
    return env


def run_guide_audit(module: str, slug: str, extra: list[str] | None = None) -> tuple[int, str]:
    """Run one per-guide audit as ``python -m tooling.audits.guide.<module>``."""
    cmd = [sys.executable, "-m", f"tooling.audits.guide.{module}", "--guide", slug]
    if extra:
        cmd += extra
    result = subprocess.run(
        cmd, cwd=str(paths.host_root()), env=_audit_env(),
        capture_output=True, text=True,
    )
    return result.returncode, result.stdout + result.stderr


def run_back_content(slug: str) -> dict[str, int] | None:
    """Run audit_back_content --guides <slug> --json; return by_severity or None."""
    # --report-only suppresses the per-guide review/back_content_audit_*.json
    # side-writes; --json still prints the by_severity totals to stdout.
    cmd = [sys.executable, "-m", "tooling.audits.guide.audit_back_content",
           "--guides", slug, "--json", "--report-only"]
    result = subprocess.run(
        cmd, cwd=str(paths.host_root()), env=_audit_env(),
        capture_output=True, text=True,
    )
    for raw in (result.stdout, result.stderr):
        # Try the whole stream, then the {...} substring (defensive against any
        # stray prefix line); --json makes stdout pure JSON in the normal case.
        candidates = [raw]
        if "{" in raw and "}" in raw:
            candidates.append(raw[raw.index("{"):raw.rindex("}") + 1])
        for chunk in candidates:
            try:
                data = json.loads(chunk)
            except (json.JSONDecodeError, ValueError):
                continue
            sev = data.get("by_severity")
            if isinstance(sev, dict):
                return {k: int(v) for k, v in sev.items()}
    return None


# ---------------------------------------------------------------------------
# Report dataclasses + classification.
# ---------------------------------------------------------------------------

@dataclass
class GateResult:
    name: str
    passed: bool
    detail: str = ""


@dataclass
class HonestReport:
    slug: str
    gates: list[GateResult] = field(default_factory=list)
    # missing | unreadable | scaffold | short | thin_citations | no_ef_section | pass
    g5_reason: str = ""

    @property
    def auto_gates_pass(self) -> bool:
        """Every gate EXCEPT G5 passes (keyed by name, robust to gate order)."""
        return all(g.passed for g in self.gates if not g.name.startswith("G5"))

    @property
    def classification(self) -> str:
        if all(g.passed for g in self.gates):
            return "PASS"
        if self.auto_gates_pass:
            return "GOLD-ELIGIBLE" if self.g5_reason == "missing" else "SCAFFOLD-ONLY"
        return "FAIL"


# ---------------------------------------------------------------------------
# Gate 1 -- retrieval coverage + checkpoint stubs.
# ---------------------------------------------------------------------------

# A checkpoint item is a stub when it is short AND its text is boilerplate: the same
# sentence, or the same sentence with the module's title pasted in, in STUB_MIN_MODULES
# or more modules of the guide. A short question asked once is not a stub (owner
# ruling 2026-11-28: of 787 items under 10 words in the fleet, about 350 were specific
# questions and the rest were filler of these two kinds).
STUB_MAX_WORDS = 10
STUB_MIN_MODULES = 3
STUB_MIN_FRAME_WORDS = 3
_TITLE_SLOT = "\0"
_WORD_EDGE_RE = re.compile(r"^(?:(?![+#])[\W_])+|(?:(?![+#])[\W_])+$")
_MODULE_KEY_RE = re.compile(r"(?:^|_)(m\d+)(?=_|$)")
_BRACED = r"\{((?:[^{}]|\{[^{}]*\})*)\}"
_MODULE_TITLE_RE = re.compile(
    r"\\moduleheader\s*" + _BRACED + r"\s*" + _BRACED
    + r"|\\chapter\*?\s*(?:\[([^\]]*)\])?\s*" + _BRACED
)
_FILE_TITLE_RE = re.compile(r"^(?:\d+_)?(?:m\d+_)?(.*)$")


class CheckpointStubs(NamedTuple):
    """What G1 found in a guide's checkpoint items."""
    total: int
    short: int                             # items under STUB_MAX_WORDS words
    stubs: list[tuple[str, str, str]]      # (chapter file, LOS id, text) per stub
    unreadable: list[str]


def checkpoint_words(body: str) -> list[str]:
    r"""The words of a checkpoint item, lower-cased, as G1 counts and compares them.

    Macro names, their [..] options, environment names and line breaks go, {..} contents
    stay; ``~`` separates words; a word is any token with a letter or digit, so "a" and "3" count
    and a bare "?" or "--" does not. Punctuation at a word's edges is dropped, except
    ``+`` and ``#``, which tell C, C++ and C# apart.
    """
    text = re.sub(r"\\(?:begin|end)\s*\{[^{}]*\}(?:\s*\[[^\]]*\])?", " ", body.replace("~", " "))
    text = re.sub(r"\\\\\*?(?:\s*\[[^\]]*\])?", " ", text)   # a line break, with its [4pt]
    text = re.sub(r"\\([_&%#$])", r"\1", text)
    text = re.sub(r"\\[a-zA-Z]+\*?(\[[^\]]*\])?", " ", text)
    text = re.sub(r"[{}]", " ", text).lower()
    words = (_WORD_EDGE_RE.sub("", w) for w in text.split())
    return [w for w in words if re.search(r"[^\W_]", w)]


def _module_titles(content: str, stem: str) -> list[list[str]]:
    """The module's title as words: from its header, and from its file name."""
    titles = [checkpoint_words(_FILE_TITLE_RE.match(stem).group(1).replace("_", " "))]
    m = _MODULE_TITLE_RE.search(mask_dead_text(content))
    if m:  # \moduleheader{id}{title}, or \chapter[short title]{title}
        titles += [checkpoint_words(t) for t in m.group(2, 3, 4) if t]
    return sorted((t for t in titles if t), key=len, reverse=True)


def _title_frames(words: list[str], titles: list[list[str]]) -> set[tuple[str, ...]]:
    """``words`` with the module title cut out, once for each place the title stands. A frame
    with fewer than STUB_MIN_FRAME_WORDS other words is left out: "What is <title>?" asked in
    every module is thin, but its answer differs. The shortest frame in the fleet's filler
    was three words ("What tools support <title>?")."""
    frames = set()
    for title in titles:
        n = len(title)
        for i in range(len(words) - n + 1):
            if words[i:i + n] == title and len(words) - n >= STUB_MIN_FRAME_WORDS:
                frames.add((*words[:i], _TITLE_SLOT, *words[i + n:]))
    return frames


_NUMBERED_UNIT_WORDS = frozenset({"module", "chapter", "part", "unit", "lesson", "section", "week"})


def _own_numbers_slotted(words: list[str], los: str, module: str) -> list[str]:
    """``words`` with the item's own LOS code, and its module's number after "module",
    "chapter" and the like, replaced by a slot: "Summarize Module 3 in one sentence."
    stamped into every module is one sentence. Other numbers are content and stay."""
    number = str(int(module[1:])) if re.fullmatch(r"m\d+", module) else None
    out = []
    for i, word in enumerate(words):
        own = word == los.lower() or (
            word.isdecimal() and str(int(word)) == number and i and words[i - 1] in _NUMBERED_UNIT_WORDS)
        out.append(_TITLE_SLOT if own else word)
    return out


def checkpoint_stubs(chapters_dir: Path) -> CheckpointStubs:
    """Count a guide's checkpoint prompts and name its stubs.

    Answer-key items (the ``Answers:`` list that repeats each LOS tag) are not prompts
    and are left out, as in audit_checkpoint_originality. A module is a chapter file,
    or all the files that share an ``mN`` token. An unreadable chapter is returned by
    NAME in ``unreadable`` rather than skipped: a skipped file under-counts and lets
    "0 stubs" pass on content it never saw (gt#33 row 8).
    """
    # Imported here: that module imports this one.
    from tooling.audits.guide.audit_checkpoint_originality import answer_key_offsets

    unreadable: list[str] = []
    items: list[tuple[str, str, str, str, list[tuple[str, ...]]]] = []  # file, module, LOS, text, keys
    short_keys: list[bool] = []
    if not chapters_dir.exists():
        return CheckpointStubs(0, 0, [], [])
    for tex in sorted(chapters_dir.glob("*.tex")):
        content = read_text_or_warn("audit_gold.G1", tex)
        if content is None:
            unreadable.append(tex.name)
            continue
        module_titles = _module_titles(content, tex.stem)
        module = (_MODULE_KEY_RE.search(tex.stem) or [None, tex.stem])[1]
        answers = answer_key_offsets(content)
        for item in iter_checkpoint_items(content):
            if item.start in answers:
                continue
            words = _own_numbers_slotted(checkpoint_words(item.body), item.los, module)
            # A title that holds its own number ("Attention, Part 2") is slotted like the item it stands in.
            titles = [_own_numbers_slotted(t, item.los, module) for t in module_titles]
            items.append((tex.name, module, item.los, " ".join(item.body.split()),
                          [tuple(words), *sorted(_title_frames(words, titles))]))
            short_keys.append(len(words) < STUB_MAX_WORDS)
    # Texts are counted over every item, long ones too: a frame whose title is long
    # in most modules is still the same sentence in the module where it comes out short.
    modules: dict[tuple[str, ...], set[str]] = {}
    for _name, module, _los, _text, keys in items:
        for key in keys:
            if key:
                modules.setdefault(key, set()).add(module)
    # An item with no words at all is a stub wherever it stands: there is no text to repeat.
    named = [(name, los, text) for (name, _module, los, text, keys), short in zip(items, short_keys)
             if short and (not keys[0] or any(key and len(modules[key]) >= STUB_MIN_MODULES for key in keys))]
    return CheckpointStubs(len(items), sum(short_keys), named, unreadable)


def count_stub_checkpoint_items(chapters_dir: Path) -> tuple[int, int, list[str]]:
    """(total, stubs, unreadable): see :func:`checkpoint_stubs`."""
    found = checkpoint_stubs(chapters_dir)
    return found.total, len(found.stubs), found.unreadable


def check_gate1_retrieval(slug: str, guide_dir: Path) -> GateResult:
    _code, out = run_guide_audit("audit_retrieval_coverage", slug)
    match = RETRIEVAL_RE.search(out)
    pct = float(match.group(1)) if match else 0.0
    coverage_ok = pct >= 100.0

    found = checkpoint_stubs(layout.chapters_dir(guide_dir))
    total, stubs, unreadable = found.total, len(found.stubs), found.unreadable
    stubs_ok = stubs == 0

    parts = [f"coverage {pct:.1f}%" if match else "coverage unknown"]
    if total:
        parts.append(f"stubs {stubs}/{total} ({stubs / total * 100:.0f}%)")
        if found.short > stubs:
            parts.append(f"{found.short - stubs} other items under {STUB_MAX_WORDS} words")
    else:
        parts.append("stubs 0/0 (no checkpoint items)")
    if not coverage_ok:
        parts.append("< 100%")
    if not stubs_ok:
        file, los, text = found.stubs[0]
        parts.append(f">0 stubs (Gold requires 0), e.g. {file} {los}: {text[:60]}")
    if unreadable:
        parts.append(f"unreadable: {', '.join(unreadable)}")
    return GateResult("G1: 100% retrieval + zero checkpoint stubs",
                      coverage_ok and stubs_ok and not unreadable, "; ".join(parts))


# ---------------------------------------------------------------------------
# Gate 2 -- 13-audit clean.
# ---------------------------------------------------------------------------

def check_gate2_audits(slug: str) -> GateResult:
    failures: list[str] = []
    for module, flags in GUIDE_AUDITS.items():
        code, out = run_guide_audit(module, slug, flags)
        if NOT_FOUND_RE.search(out):
            failures.append(f"{module}: not in audit scope")
            continue
        if code != 0 or FAIL_RE.search(out):
            snippet = ""
            for line in out.splitlines():
                if line.startswith("FAIL"):
                    snippet = ": " + line.strip()[:60]
                    break
            failures.append(f"{module}{snippet}")

    # 13th audit: back_content gates on CRITICAL + HIGH == 0.
    sev = run_back_content(slug)
    if sev is None:
        failures.append("back_content: no JSON output")
    else:
        crit, high = sev.get("critical", 0), sev.get("high", 0)
        if crit or high:
            failures.append(f"back_content: {crit} CRITICAL / {high} HIGH")

    if not failures:
        return GateResult("G2: 13-audit clean (zero FAIL)", True, "all 13 clean")
    return GateResult("G2: 13-audit clean (zero FAIL)", False,
                      f"{len(failures)} failing: " + "; ".join(failures[:3]))


# ---------------------------------------------------------------------------
# Gate 3 -- per-chapter decks + complete deck + course_map.
# ---------------------------------------------------------------------------

def count_chapters(chapters_dir: Path) -> int:
    """Count authored content chapters.

    Excludes appendices (A_-F_ prefixes) and front-matter whose leading number
    is 0 (``00_how_to_use.tex``, present in ~80/81 guides) -- counting it would
    inflate the chapter count by 1 fleet-wide and mis-size G3 (required decks)
    and G4 (the >=10-chapter crossref branch).
    """
    if not chapters_dir.exists():
        return 0
    seen = set()
    for tex in chapters_dir.glob("*.tex"):
        name = tex.stem
        if name.startswith(("A_", "B_", "C_", "D_", "E_", "F_")):
            continue
        num = re.match(r"^(\d+)", name)
        if num:
            if int(num.group(1)) != 0:
                seen.add(name)  # skip 00_ front-matter
        elif re.match(r"^ch\d", name):
            seen.add(name)
    return len(seen)


def _course_map_covers_modules(course_map, chapters_dir: Path) -> tuple[bool, str]:
    """course_map must be a non-empty dict covering every ``mN`` module token in
    the chapter filenames (``NN_mN_slug.tex``). Guides without the mN convention
    fall back to the non-empty check."""
    if not isinstance(course_map, dict) or not course_map:
        return False, "empty/absent"
    modules = set()
    if chapters_dir.exists():
        for tex in chapters_dir.glob("*.tex"):
            m = re.search(r"_(m\d+)_", tex.stem)
            if m:
                modules.add(m.group(1))
    if not modules:
        return True, f"{len(course_map)} entries"
    missing = sorted(modules - {str(k) for k in course_map}, key=lambda s: int(s[1:]))
    if missing:
        return False, f"missing modules {','.join(missing)}"
    return True, f"covers {len(modules)} modules"


def check_gate3_decks(guide_dir: Path, qa: dict) -> GateResult:
    """G3: per-chapter decks + complete deck + course_map coverage.

    NOTE: this is a built-artifact check, not a live ``make decks`` invocation.
    Decks are gitignored and rebuilt on demand, so run ``make decks`` (or the
    fleet ``make decks-all``) before a Gold audit -- a clean checkout with no
    built ``.apkg`` files will fail G3 with "decks/ missing". A full live build
    per guide is intentionally out of scope for the fleet runner (the spec marks
    Gold as locally-verified, not CI-wired).
    """
    decks_dir = layout.decks_dir(guide_dir)
    chap_count = count_chapters(layout.chapters_dir(guide_dir))
    required = max(2, chap_count - 1)
    exc = get_gold_exceptions(qa)

    if not decks_dir.exists():
        return GateResult("G3: per-chapter decks + complete + course_map", False,
                          "decks/ missing (run make decks)")

    apkgs = list(decks_dir.glob("*.apkg"))
    complete = [p for p in apkgs if "complete" in p.name.lower()]
    per_chapter = [p for p in apkgs
                   if "complete" not in p.name.lower() and "appendices" not in p.name.lower()]

    anki = qa.get("anki") if isinstance(qa.get("anki"), dict) else {}
    course_map_ok, course_map_detail = _course_map_covers_modules(
        anki.get("course_map"), layout.chapters_dir(guide_dir))

    issues = []
    if not complete:
        issues.append("no complete deck")
    if not course_map_ok:
        issues.append(f"course_map {course_map_detail}")

    waived = _is_true(exc.get("decks_complete_only")) and str(exc.get("justification", "")).strip()
    if waived:
        # complete deck + course_map still required even when per-chapter is waived
        passed = not issues
        detail = (f"per-chapter waived ({str(exc.get('justification'))[:40]}); "
                  f"{len(complete)} complete, course_map {course_map_detail}")
        if issues:
            detail += " -- " + "; ".join(issues)
        return GateResult("G3: per-chapter decks + complete + course_map", passed, detail)

    if len(per_chapter) < required:
        issues.append(f"{len(per_chapter)}/{required} per-chapter decks")
    passed = not issues
    detail = (f"{len(per_chapter)} per-chapter (need {required}), {len(complete)} complete, "
              f"course_map {course_map_detail} (chapters={chap_count})")
    if issues:
        detail += " -- " + "; ".join(issues)
    return GateResult("G3: per-chapter decks + complete + course_map", passed, detail)


# ---------------------------------------------------------------------------
# Gate 4 -- size-aware crossref floor (no family detection).
# ---------------------------------------------------------------------------

def check_gate4_crossref(guide_dir: Path) -> GateResult:
    chapters_dir = layout.chapters_dir(guide_dir)
    if not chapters_dir.exists():
        return GateResult("G4: size-aware crossref floor", False, "chapters/ missing")
    chap_count = count_chapters(chapters_dir)
    total = 0
    files_with: set[str] = set()
    unreadable: list[str] = []
    for tex in sorted(chapters_dir.glob("*.tex")):
        text = read_text_or_warn("audit_gold.G4", tex)
        if text is None:
            unreadable.append(tex.name)  # never skip: an unread file is a FAIL, by name
            continue
        found = len(CROSSREF_RE.findall(text))
        if found:
            total += found
            files_with.add(tex.name)

    if chap_count >= G4_LARGE_MIN_CHAPTERS:
        min_total, min_files = G4_LARGE_MIN_TOTAL, G4_LARGE_MIN_FILES
    else:
        min_total = max(2, min(4, chap_count // 4))
        min_files = max(2, min(3, chap_count // 3))

    passed = total >= min_total and len(files_with) >= min_files and not unreadable
    detail = (f"{total} crossrefs in {len(files_with)} files "
              f"(need {min_total}/{min_files}; chapters={chap_count})")
    if total < min_total:
        detail += f" -- total < {min_total}"
    elif len(files_with) < min_files:
        detail += f" -- files < {min_files}"
    if unreadable:
        detail += f" -- unreadable: {', '.join(unreadable)}"
    return GateResult("G4: size-aware crossref floor", passed, detail)


# ---------------------------------------------------------------------------
# Gate 5 -- source-fidelity doc (+ E/F verification section).
# ---------------------------------------------------------------------------

def strip_template_lines(text: str) -> str:
    return "\n".join(
        line for line in text.split("\n")
        if not any(sig in line for sig in SCAFFOLD_SIGNATURES)
    )


def check_gate5_fidelity(guide_dir: Path) -> tuple[GateResult, str]:
    name = "G5: source-fidelity (citations + word + E/F section)"
    audit_files = sorted(layout.review_dir(guide_dir).glob("gold_audit_*.md"))
    if not audit_files:
        return GateResult(name, False, "file missing"), "missing"
    path = audit_files[-1]
    text = read_text_or_warn("audit_gold.G5", path)
    if text is None:
        # "unreadable" (not "missing"): the doc exists, so the guide classifies
        # SCAFFOLD-ONLY (exit 1), never GOLD-ELIGIBLE.
        return GateResult(name, False, f"{path.name}: unreadable"), "unreadable"

    matched = [s for s in SCAFFOLD_SIGNATURES if s in text]
    if matched:
        return GateResult(name, False, f"{path.name}: scaffold-template ({len(matched)} sig)"), "scaffold"
    author = AUTHOR_RE.search(text)
    if author and author.group(1).strip() == "TBV":
        return GateResult(name, False, f"{path.name}: author=TBV"), "scaffold"

    stripped = strip_template_lines(text)
    words = len(re.findall(r"\S+", stripped))
    if words < FIDELITY_MIN_WORDS:
        return GateResult(name, False, f"{path.name}: {words} words (<{FIDELITY_MIN_WORDS})"), "short"
    citations = len(FIDELITY_CITATION_RE.findall(stripped))
    if citations < FIDELITY_MIN_CITATIONS:
        return GateResult(name, False,
                          f"{path.name}: {citations} citation marker(s) (need >={FIDELITY_MIN_CITATIONS})"), "thin_citations"
    if not EF_VERIFICATION_RE.search(text):
        return GateResult(name, False, f"{path.name}: no 'E/F source verification' section"), "no_ef_section"

    return GateResult(name, True, f"{path.name} ({words} words, {citations} citations, E/F section)"), "pass"


# ---------------------------------------------------------------------------
# Gate 6 -- dashboard zero RED.
# ---------------------------------------------------------------------------

DASHBOARD_STATUS_RE = re.compile(r"\[\s*([RYG])\s*\]")


def dashboard_red_count(guide_dir: Path) -> int:
    dash = layout.dashboard(guide_dir)
    if not dash.exists():
        return 0
    text = dash.read_text(errors="replace")
    return sum(1 for m in DASHBOARD_STATUS_RE.finditer(text) if m.group(1).upper() == "R")


def check_gate6_dashboard(guide_dir: Path, qa: dict) -> GateResult:
    if not layout.dashboard(guide_dir).exists():
        # A missing dashboard cannot be "zero RED" -- it is unverifiable. Fail
        # rather than silently pass (reachable on the single-guide --guide path,
        # which bypasses the Silver pre-filter).
        return GateResult("G6: dashboard zero RED", False, "dashboard.md missing")
    red = dashboard_red_count(guide_dir)
    exc = get_gold_exceptions(qa)
    waiver = _is_true(exc.get("dashboard_red_waiver"))
    just = str(exc.get("dashboard_red_waiver_justification", "")).strip()
    if red < G6_DASHBOARD_RED_THRESHOLD:
        return GateResult("G6: dashboard zero RED", True, f"{red} RED markers")
    if waiver and just:
        return GateResult("G6: dashboard zero RED", True, f"{red} RED waived: {just[:50]}")
    detail = f"{red} RED marker(s) (Gold requires 0)"
    if waiver and not just:
        detail += "; waiver flag set but justification empty"
    return GateResult("G6: dashboard zero RED", False, detail)


# ---------------------------------------------------------------------------
# Gate 7 -- currency appendices E/F + velocity SLA.
# ---------------------------------------------------------------------------

def _parse_e_date(text: str) -> tuple[int, int] | None:
    """Return (year, month) from the E appendix date stamp, or None."""
    m = E_DATE_ISO_RE.search(text)
    if m:
        year, month = int(m.group(1)), int(m.group(2))
        if 1 <= month <= 12:  # reject malformed stamps like "2026-00"
            return year, month
    m = E_DATE_WORD_RE.search(text)
    if m and m.group(1).lower() in _MONTHS:
        return int(m.group(2)), _MONTHS[m.group(1).lower()]
    return None


def _count_currency_items(text: str) -> int:
    return max(len(ITEM_RE.findall(text)), len(SUBSECTION_RE.findall(text)))


def _count_debates(text: str) -> int:
    """Count debates by the per-debate 'where (this|the) book sits' anchor,
    which the spec requires once per debate. Counting \\section headers instead
    would over-count framing sections (an intro or a "broader landscape"
    wrap-up) and false-PASS; all current F files carry the anchor >=6 times."""
    return len(WHERE_BOOK_RE.findall(text))


def _cite_count(text: str) -> int:
    """Number of resolvable citation markers (``F_CITE_RES``) in *text*."""
    return sum(len(rx.findall(text)) for rx in F_CITE_RES)


def _e_item_spans(live: str) -> list[str]:
    """The text of each E currency item, in order (pass comment-stripped text).

    Items are the ``\\subsection``/``\\paragraph`` blocks before the "what still
    holds" section; an appendix with no subsections falls back to its ``\\item``s.
    """
    cut = WHAT_HOLDS_SECTION_RE.search(live)
    body = live[: cut.start()] if cut else live
    marks = [m.start() for m in SUBSECTION_RE.finditer(body)]
    if not marks:
        marks = [m.start() for m in ITEM_RE.finditer(body)]
    return [body[a:b] for a, b in zip(marks, marks[1:] + [len(body)])]


def _f_position_spans(live: str) -> list[str]:
    """The text of each F Position block, in order (pass comment-stripped text).

    A block runs from its ``\\textbf{Position X`` marker to the next Position marker
    or the debate's "where the book sits" anchor, whichever comes first.
    """
    starts = [m.start() for m in F_POSITION_RE.finditer(live)]
    anchors = [m.start() for m in WHERE_BOOK_RE.finditer(live)]
    spans: list[str] = []
    for i, a in enumerate(starts):
        nxt = starts[i + 1] if i + 1 < len(starts) else len(live)
        stop = next((e for e in anchors if e > a), len(live))
        spans.append(live[a:min(nxt, stop)])
    return spans


def _cite_verdict(uncited: int, total: int, noun: str) -> tuple[str | None, str | None]:
    """``(issue, note)`` for an uncited count -- exactly one is set when ``uncited > 0``.

    Under ``G7_CITES_STRICT`` the count is a gate failure (issue); otherwise it is an
    advisory note carried in the G7 detail so the debt stays visible on every run.
    """
    if not total or not uncited:
        return None, None
    msg = f"{uncited}/{total} {noun} uncited"
    return (msg, None) if G7_CITES_STRICT else (None, msg + ", advisory")


def _check_e_appendix(guide_dir: Path, qa: dict, now: datetime) -> tuple[list[str], list[str]]:
    """Return ``(failure reasons, advisory notes)`` for the E appendix; no reasons == pass."""
    path = layout.appendices_dir(guide_dir) / E_FILENAME
    if not path.exists():
        return [f"{E_FILENAME} missing"], []
    text = path.read_text(errors="replace")
    body = strip_template_lines(text)
    issues: list[str] = []
    notes: list[str] = []

    currency_items = _count_currency_items(body)
    if E_STUB_RE.search(body) and currency_items < G7_MIN_CURRENCY_ITEMS:
        issues.append("E is a stub (no-changes-yet placeholder)")

    date = _parse_e_date(text)
    if date is None:
        issues.append("E has no 'current as of YYYY-MM' date")
    else:
        velocity = get_velocity(guide_dir, qa)
        max_age = VELOCITY_MAX_AGE_MONTHS[velocity]
        age = (now.year - date[0]) * 12 + (now.month - date[1])
        if age > max_age:
            issues.append(f"E age {age}mo > {velocity} SLA {max_age}mo")
        elif age < 0:
            issues.append("E date is in the future")

    if currency_items < G7_MIN_CURRENCY_ITEMS:
        issues.append(f"<{G7_MIN_CURRENCY_ITEMS} currency items")
    if not WHAT_HOLDS_RE.search(body):
        issues.append("no 'what still holds' section")

    # Per-item citation presence (gt#33 row 7): every currency item span must carry
    # >= E_ITEM_MIN_CITES resolvable markers, counted on comment-stripped text.
    spans = _e_item_spans(_strip_tex_comments(body))
    uncited = sum(1 for s in spans if _cite_count(s) < E_ITEM_MIN_CITES)
    issue, note = _cite_verdict(uncited, len(spans), "items")
    if issue:
        issues.append(issue)
    if note:
        notes.append(note)

    mv = meap_version(guide_dir)
    if mv is not None:
        ver = mv.split()[0] if mv.split() else ""  # e.g. "v4" from "v4 (CloudFront ...)"
        # Enforce "names the covered version" only for a clean vN token (v1..vN).
        # Unpinned/placeholder values seen in real manifests -- TBV, TODO, n/a,
        # bare numbers, blank -- are NOT reliably enforceable here (an empty token
        # would \b-match everywhere; a bare "6" would match any "6" in prose), so
        # they are skipped. The version<->date tie lands with the MEAP-freshness
        # checker (roadmap T4), which carries clean version data.
        if re.fullmatch(r"v\d+", ver, re.IGNORECASE):
            if not re.search(rf"(?i)\b{re.escape(ver)}\b", body):
                issues.append(f"E does not name MEAP version ({ver})")
    return issues, notes


def _check_f_appendix(guide_dir: Path, qa: dict) -> tuple[list[str], list[str]]:
    """Return ``(failure reasons, advisory notes)`` for the F appendix; no reasons == pass."""
    exc = get_gold_exceptions(qa)
    if _is_true(exc.get("debates_waiver")) and str(exc.get("debates_waiver_justification", "")).strip():
        return [], []  # waived
    path = layout.appendices_dir(guide_dir) / F_FILENAME
    if not path.exists():
        return [f"{F_FILENAME} missing"], []
    text = strip_template_lines(path.read_text(errors="replace"))
    issues: list[str] = []
    notes: list[str] = []
    debates = _count_debates(text)
    if debates < G7_MIN_DEBATES:
        issues.append(f"<{G7_MIN_DEBATES} debates ({debates})")
    if len(VERDICT_RE.findall(text)) < G7_MIN_DEBATES:
        issues.append("missing verdict flags (well-supported/contested/dated)")
    # Cited-Contested: every debate's Positions must carry resolvable citations.
    live = _strip_tex_comments(text)
    cites = _cite_count(live)
    cite_floor = max(G7_F_CITE_FLOOR, 2 * debates)
    if cites < cite_floor:
        issues.append(f"<{cite_floor} resolvable citations ({cites})")
    # Per-Position floor (gt#33 row 7): the file-wide floor above lets one
    # heavily-cited debate carry three uncited ones; each Position block must
    # carry >= F_POSITION_MIN_CITES markers of its own.
    positions = _f_position_spans(live)
    uncited = sum(1 for s in positions if _cite_count(s) < F_POSITION_MIN_CITES)
    issue, note = _cite_verdict(uncited, len(positions), "Positions")
    if issue:
        issues.append(issue)
    if note:
        notes.append(note)
    return issues, notes


def check_gate7_currency(guide_dir: Path, qa: dict, now: datetime) -> GateResult:
    e_issues, e_notes = _check_e_appendix(guide_dir, qa, now)
    f_issues, f_notes = _check_f_appendix(guide_dir, qa)
    exc = get_gold_exceptions(qa)
    f_waived = _is_true(exc.get("debates_waiver")) and str(exc.get("debates_waiver_justification", "")).strip()
    f_ok_word = "waived" if f_waived else "ok"

    passed = not e_issues and not f_issues
    if passed and not e_notes and not f_notes:
        detail = f"E ok; F {f_ok_word}"
    else:
        def _part(label: str, issues: list[str], notes: list[str], ok_word: str) -> str:
            core = "; ".join(issues) if issues else ok_word
            if notes:
                core += " (" + "; ".join(notes) + ")"
            return f"{label}: {core}"
        detail = " | ".join([_part("E", e_issues, e_notes, "ok"),
                             _part("F", f_issues, f_notes, f_ok_word)])
    return GateResult("G7: currency appendices E/F", passed, detail)


# ---------------------------------------------------------------------------
# Gate B (opt-in) -- a fresh 2-pass build that emits a clean log.
# ---------------------------------------------------------------------------
# audit_gold is otherwise STATIC -- it never compiles the PDF, so a guide with a
# real LaTeX build-breaker (e.g. a raw ``&`` in a bib author field) can still
# clear G1-G7. ``--build`` adds this hard gate: it runs ``make ... digital`` and
# scans ``main_digital.log`` with the shared, file:line:error-aware error regex.

# Undefined cites/refs are reported as WARNINGS in the .log (not file:line errors)
# and a failed biber run is logged to .blg, not the .log -- and many guide
# Makefiles ``-``-prefix biber/lualatex so ``make`` can exit 0 anyway. So GB must
# scan for these too, not just LaTeX errors + the make return code.
# "Reference/Citation `x' ... undefined" (either word order) + the summary line.
_UNDEF_CITE_RE = re.compile(
    r"(?i)(?:undefined (?:reference|citation)|(?:reference|citation) `[^']*'[^\n]*undefined"
    r"|there were undefined (?:references|citations))")
# A biber HARD error (``> ERROR -`` / ``> FATAL -``) OR a ``> WARN - ... skipping``
# line (gt#33 row 4). On a duplicate entry key ("Duplicate entry key: 'x' in file
# 'references.bib', skipping ..."), a missing required field or an unknown entry
# type, biber DROPS the entry and logs only a WARN -- the .bbl then binds every
# \cite{x} to whichever duplicate survived, silently (gold-wave review 2026-08-27,
# A6: two live-Gold guides read "biber clean" this way). The benign WARN class
# ("BibTeX subsystem: warning: comma(s) at end of name (removing)") never says
# "skipping"; INFO-level skip lines are excluded by the "> WARN - " anchor.
_BIBER_ERR_RE = re.compile(r"> (?:ERROR|FATAL) -")
# A cite key with no bib entry: "WARN - I didn't find a database entry for 'x' (section 0)".
# The page prints the bare key; gt T5.
_BIBER_MISSING_RE = re.compile(r"> WARN - I didn't find a database entry for (?:[a-z]+ )?'(?P<key>[^']*)'")
# Case-insensitive: biber capitalizes the first word of some messages
# ("WARN - Skipping entry ..."), and a dropped entry is a dropped entry.
_BIBER_SKIP_RE = re.compile(r"> WARN - (?P<msg>[^\n]*\bskipping\b[^\n]*)", re.IGNORECASE)


def check_gate_build(guide_dir: Path) -> GateResult:
    """GB: fresh 2-pass ``make digital`` with a clean log (LaTeX errors, undefined
    cites/refs, biber errors AND biber "skipping" / missing-entry warnings -- a dropped
    or absent bib entry -- all fail it; a non-zero make rc is not required because guide Makefiles may
    ``-``-ignore the underlying tool's exit code)."""
    from tooling.qa.guide_readiness import _LATEX_ERROR_RE
    guide_sub = guide_dir / "guide"
    name = "GB: clean 2-pass build"
    if not (guide_sub / "Makefile").exists() and not (guide_sub / "main.tex").exists():
        return GateResult(name, False, "no buildable guide/ (Makefile/main.tex missing)")
    # Remove stale intermediates so the .bbl/.blg/.log we scan are THIS build's
    # (a stale .bbl can mask a real bib break; a stale .blg can fake a biber error).
    # The index and latexmk's own state go too: a main_digital.ind left by an older
    # source stopped lualatex on its first pass, so makeindex never ran again and a
    # guide with clean sources failed GB (practices_python_pro, 2026-11-28).
    for ext in ("bbl", "bcf", "aux", "blg", "run.xml", "ind", "ilg", "idx", "toc", "lof", "lot", "lol", "out", "fdb_latexmk", "fls"):
        (guide_sub / f"main_digital.{ext}").unlink(missing_ok=True)
    proc = subprocess.run(
        ["make", "-C", str(guide_sub), "digital"],
        cwd=str(paths.host_root()), capture_output=True, text=True,
    )
    log = guide_sub / "main_digital.log"
    log_text = log.read_text(errors="replace") if log.exists() else ""
    err_lines = [ln.strip() for ln in log_text.splitlines() if _LATEX_ERROR_RE.match(ln)]
    undef = bool(_UNDEF_CITE_RE.search(log_text))
    blg = guide_sub / "main_digital.blg"
    blg_text = blg.read_text(errors="replace") if blg.exists() else ""
    biber_err = bool(_BIBER_ERR_RE.search(blg_text))
    biber_skip = _BIBER_SKIP_RE.search(blg_text)
    missing = sorted(set(_BIBER_MISSING_RE.findall(blg_text)))
    if proc.returncode == 0 and not (err_lines or undef or biber_err or biber_skip or missing):
        return GateResult(name, True, "rc=0; 0 LaTeX errors; cites + biber clean")
    parts = [f"rc={proc.returncode}"]
    if err_lines:
        parts.append(f"{len(err_lines)} LaTeX error(s); e.g. {err_lines[0][:60]!r}")
    if undef:
        parts.append("undefined reference/citation in log")
    if biber_err:
        parts.append("biber ERROR in .blg (failed/skipped entry)")
    if biber_skip:
        parts.append(f"biber WARN skipped entry in .blg: {biber_skip.group('msg')[:70]}")
    if missing:
        parts.append(f"{len(missing)} cite key(s) with no bib entry in .blg; e.g. {missing[0]!r}")
    if proc.returncode != 0 and not (err_lines or undef or biber_err or biber_skip or missing):
        parts.append("build rc!=0 (see main_digital.log)")
    return GateResult(name, False, "; ".join(parts))


# ---------------------------------------------------------------------------
# Orchestration.
# ---------------------------------------------------------------------------

def audit_guide_gold(guide_dir: Path, now: datetime, build: bool = False) -> HonestReport:
    slug = guide_dir.name
    qa = load_guide_qa(guide_dir)
    report = HonestReport(slug=slug)
    report.gates.append(check_gate1_retrieval(slug, guide_dir))
    report.gates.append(check_gate2_audits(slug))
    report.gates.append(check_gate3_decks(guide_dir, qa))
    report.gates.append(check_gate4_crossref(guide_dir))
    g5, reason = check_gate5_fidelity(guide_dir)
    report.gates.append(g5)
    report.g5_reason = reason
    report.gates.append(check_gate6_dashboard(guide_dir, qa))
    report.gates.append(check_gate7_currency(guide_dir, qa, now))
    if build:  # opt-in hard gate; audit_gold is static unless --build is passed
        report.gates.append(check_gate_build(guide_dir))
    return report


def filter_silver_pass(guide_dirs: list[Path]) -> tuple[list[Path], list[tuple[Path, Exception]]]:
    """Restrict a fleet run to Silver-PASS guides; return ``(passing, errored)``.

    A guide whose Silver pre-check RAISES comes back in ``errored`` so ``main()``
    can report it as a FAIL row (``G0: silver pre-check error``). It used to be
    printed to stderr and dropped from the report entirely -- a guide that
    vanished counted as neither Gold nor FAIL (gt#33 row 8).
    """
    from tooling.audits.fleet.audit_silver import audit_guide as silver_audit
    out: list[Path] = []
    errored: list[tuple[Path, Exception]] = []
    for gd in guide_dirs:
        try:
            if silver_audit(gd).get("silver_pass"):
                out.append(gd)
        except Exception as exc:  # noqa: BLE001 -- a broken guide must not abort the fleet
            warn_audit_error("audit_gold.filter_silver_pass", gd, exc)
            errored.append((gd, exc))
    return out, errored


# ---------------------------------------------------------------------------
# Reporting.
# ---------------------------------------------------------------------------

_SYMBOL = {"PASS": "GOLD", "SCAFFOLD-ONLY": "SCFLD", "GOLD-ELIGIBLE": "ELIG", "FAIL": "FAIL"}


def print_report(reports: list[HonestReport], meta: dict[str, str], verbose: bool) -> None:
    print("=" * 78)
    print(f"Audit run:  {meta['timestamp_utc']}")
    print(f"Git SHA:    {meta['sha']} (dirty: {meta['dirty']})")
    print(f"Gold audit -- {len(reports)} guide(s) evaluated")
    print("=" * 78)
    counts = {"PASS": 0, "SCAFFOLD-ONLY": 0, "GOLD-ELIGIBLE": 0, "FAIL": 0}
    for r in reports:
        counts[r.classification] += 1
        print(f"  [{_SYMBOL[r.classification]:5}] {r.slug}")
        if verbose or r.classification != "PASS":
            for g in r.gates:
                print(f"            {'PASS' if g.passed else 'FAIL'}  {g.name}: {g.detail}")
    print("=" * 78)
    print(f"Summary: {counts['PASS']} Gold, {counts['SCAFFOLD-ONLY']} scaffold-only, "
          f"{counts['GOLD-ELIGIBLE']} gold-eligible, {counts['FAIL']} fail")
    print("=" * 78)


def write_markdown_report(reports: list[HonestReport], meta: dict[str, str]) -> Path:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    today = datetime.now().strftime("%Y%m%d")
    path = REPORTS_DIR / f"qa_gold_{today}.md"
    counts = {"PASS": 0, "SCAFFOLD-ONLY": 0, "GOLD-ELIGIBLE": 0, "FAIL": 0}
    for r in reports:
        counts[r.classification] += 1
    lines = [
        f"# Gold Fleet Audit -- {today}",
        "",
        f"**Audit run**: {meta['timestamp_utc']}",
        f"**Git SHA**: `{meta['sha']}` (dirty: {meta['dirty']})",
        "",
        "Generated by `tooling.audits.fleet.audit_gold` (7-gate Gold; see "
        "`tooling/standards/tier_model.md` §Gold).",
        "",
        f"**Summary**: {counts['PASS']} Gold / {counts['SCAFFOLD-ONLY']} SCAFFOLD-ONLY / "
        f"{counts['GOLD-ELIGIBLE']} GOLD-ELIGIBLE / {counts['FAIL']} FAIL "
        f"(total {sum(counts.values())})",
        "",
    ]
    # Columns = the gate short-names seen across reports (G1..G7, plus GB when
    # --build is used), keyed by name so no gate (e.g. GB) is silently dropped.
    def _short(g: GateResult) -> str:
        return g.name.split(":", 1)[0]
    cols: list[str] = []
    for r in reports:
        for g in r.gates:
            s = _short(g)
            if s not in cols and s != "G0":
                cols.append(s)
    cols = cols or ["G1"]
    lines.append("| Guide | Class | " + " | ".join(cols) + " |")
    lines.append("|" + "----|" * (2 + len(cols)))
    for r in reports:
        by = {_short(g): ("PASS" if g.passed else "FAIL") for g in r.gates}
        cells = [by.get(c, "—") for c in cols]
        lines.append("| " + " | ".join([r.slug, r.classification, *cells]) + " |")
    path.write_text("\n".join(lines) + "\n")
    return path



def exit_code_for(reports) -> int:
    """1 when any audited guide classifies FAIL or SCAFFOLD-ONLY, else 0.

    Applies in fleet mode AND ``--guide`` mode (single-guide exit-0-on-FAIL
    was a defect, fixed 2026-08). GOLD-ELIGIBLE is exit 0.
    """
    return 1 if any(r.classification in ("FAIL", "SCAFFOLD-ONLY") for r in reports) else 0


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__.split("\n")[0],
        epilog="Gold checks built artifacts (gitignored): rebuild PDFs/decks/dashboards "
               "first or gates G3/G6 read a stale or empty state. Exits 1 on any "
               "FAIL/SCAFFOLD-ONLY, in --guide mode too.",
    )
    ap.add_argument("--guide", help="Audit a single guide by slug")
    ap.add_argument("--verbose", action="store_true", help="Per-gate detail for all guides")
    ap.add_argument("--report", action="store_true", help="Write markdown report to reports/")
    ap.add_argument("--build", action="store_true",
                    help="Add gate GB: a fresh 2-pass `make digital` with a clean log "
                         "(audit_gold is static without this). Slow; compiles each guide.")
    args = ap.parse_args()

    errored: list[tuple[Path, Exception]] = []
    if args.guide:
        from tooling.audits.guide._guide_scope import guide_dir_for_slug
        gd = guide_dir_for_slug(args.guide)
        if gd is None:
            print(f"Error: guide '{args.guide}' not found", file=sys.stderr)
            sys.exit(1)
        targets = [gd]
    else:
        targets, errored = filter_silver_pass(discovery.iter_guide_dirs())

    now = datetime.now()
    meta = git_metadata()
    reports = []
    for gd in targets:
        try:
            reports.append(audit_guide_gold(gd, now, build=args.build))
        except Exception as exc:  # noqa: BLE001 -- one bad guide must not abort the fleet
            warn_audit_error("audit_gold.audit_guide_gold", gd, exc)
            r = HonestReport(slug=gd.name)
            r.gates.append(GateResult("G0: audit error", False, f"{type(exc).__name__}: {exc}"))
            reports.append(r)
    for gd, exc in errored:  # Silver pre-check blew up: a FAIL row, not a vanished guide
        r = HonestReport(slug=gd.name)
        r.gates.append(GateResult("G0: silver pre-check error", False,
                                  f"{type(exc).__name__}: {exc}"))
        reports.append(r)
    print_report(reports, meta, verbose=args.verbose)

    if args.report:
        print(f"\nReport saved: {write_markdown_report(reports, meta)}")

    code = exit_code_for(reports)
    if code:
        sys.exit(code)


if __name__ == "__main__":
    main()
