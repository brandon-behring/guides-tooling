#!/usr/bin/env python3
r"""
Extract card definitions from LaTeX chapters for Anki generation.

Extracts:
- \term{name}{definition} - Term definitions (inline macro)
- \begin{definition}[Title]...\end{definition} - Math-reference formal definitions
- \begin{proposition}[Title]...\end{proposition} - Math-reference propositions
- \begin{theorem}[Title]...\end{theorem} - Math-reference theorems (priority:high)
- \begin{redflag}[title]...\end{redflag} - Common mistakes
- \begin{problem}[LOS]...\end{problem} + \begin{solution}...\end{solution} - Problems with solutions
- \begin{problembox}{Title}...\end{problembox} + \begin{solution}...\end{solution} - Vol 14 style problems
- \begin{vignette}[title]...\end{vignette} - CFA-style case studies
- \begin{interviewcontext}...\end{interviewcontext} - Interview strategy contexts
- \begin{actuarialbridge}[title]...\end{actuarialbridge} - SOA-to-DS concept mappings
- \companytags{...} - Company tags for filtering

Also auto-appends actuarial notes to cards matching concepts in shared/actuarial-mappings.yml.

Usage:
    python extract_cards.py vol1_experimentation/chapters/*.tex -o vol1_experimentation/cards/
"""
from __future__ import annotations

import argparse
import hashlib
import re
import sys
import textwrap
from collections import Counter
from pathlib import Path
from typing import Any

import yaml
from tooling._fail_loud import warn_audit_error


# Custom YAML dumper: force block style (|) for multi-line strings so that
# indentation in code blocks survives round-tripping.  width=1000 in the
# yaml.dump() call prevents PyYAML from inserting unwanted line-wraps.
class CardDumper(yaml.SafeDumper):
    """YAML dumper that uses literal block style for multi-line strings."""
    pass


def _str_representer(dumper: yaml.Dumper, data: str) -> yaml.ScalarNode:
    if '\n' in data:
        return dumper.represent_scalar('tag:yaml.org,2002:str', data, style='|')
    return dumper.represent_scalar('tag:yaml.org,2002:str', data)


CardDumper.add_representer(str, _str_representer)


# ============================================================================
# Scaffolding Level Defaults (per card type)
# ============================================================================
# Maps card type -> default scaffolding_level indicating the depth of guidance
# provided on the back. Values:
#   - "none":   pure recall (no scaffolding; just the fact/definition)
#   - "partial": guided answer (approach + key insight + answer)
#   - "full":   detailed walkthrough (step-by-step reasoning, scenarios)
#
# Per-card overrides are honored: if a card already has a non-empty
# scaffolding_level key when apply_scaffolding_level() runs, it is preserved.

SCAFFOLDING_LEVEL_DEFAULTS: dict[str, str] = {
    # Pure recall
    'term': 'none',
    'drill': 'none',
    'clozeterm': 'none',
    'termbi': 'none',
    'formula': 'none',
    # Guided answer
    'checkpoint': 'partial',
    'problem': 'partial',
    'keyconcept': 'partial',
    'redflag': 'partial',
    'pitfall': 'partial',
    'decisiontree': 'partial',
    'sixtysec': 'partial',
    'levelcard': 'partial',
    'comparisoncard': 'partial',
    'mathdef': 'partial',
    'proposition': 'partial',
    'theorem': 'partial',
    'generatefirst': 'partial',
    'ordering': 'partial',
    'matching': 'partial',
    'actuarialbridge': 'partial',
    # Detailed walkthrough
    'vignette': 'full',
    'interview': 'full',
    'interviewtip': 'full',
    'starstory': 'full',
    'paradox': 'full',
}


def apply_scaffolding_level(card: dict[str, Any]) -> None:
    """Set card['scaffolding_level'] from SCAFFOLDING_LEVEL_DEFAULTS if absent.

    Honors per-card overrides: if the card already has a truthy
    scaffolding_level value, it is left unchanged. Unknown card types fall
    back to "partial".
    """
    if card.get('scaffolding_level'):
        return
    card_type = card.get('type', '')
    card['scaffolding_level'] = SCAFFOLDING_LEVEL_DEFAULTS.get(card_type, 'partial')


# Import tikzpicture renderer (optional - fails gracefully if unavailable)
try:
    from tooling.cards.render_tikz import (
        extract_and_render_tikz,
        extract_figures_from_back,
        has_tikzpicture,
        configure as configure_tikz_rendering,
        stats as tikz_render_stats,
    )
    TIKZ_RENDER_AVAILABLE = True
except ImportError:
    TIKZ_RENDER_AVAILABLE = False

    def has_tikzpicture(content: str) -> bool:
        return r'\begin{tikzpicture}' in content

    def extract_and_render_tikz(content: str) -> str:
        # Fallback: replace with placeholder
        pattern = r'\\begin\{tikzpicture\}.*?\\end\{tikzpicture\}'
        return re.sub(pattern, '[Diagram: see PDF for visual]', content, flags=re.DOTALL)

    def extract_figures_from_back(back: str) -> list:
        return []

    def configure_tikz_rendering(enabled: bool, output_dir=None) -> None:
        pass

    def tikz_render_stats() -> dict:
        return {"enabled": False}


# ============================================================================
# Actuarial Mappings Support
# ============================================================================

# Global cache for actuarial mappings (loaded once)
_actuarial_mappings: list[dict] | None = None


def load_actuarial_mappings() -> list[dict]:
    """Load actuarial concept mappings from shared/actuarial-mappings.yml."""
    global _actuarial_mappings
    if _actuarial_mappings is not None:
        return _actuarial_mappings

    # Try to find the mappings file
    possible_paths = [
        Path(__file__).parent.parent / 'shared' / 'actuarial-mappings.yml',
        Path('shared/actuarial-mappings.yml'),
        Path('../shared/actuarial-mappings.yml'),
    ]

    for path in possible_paths:
        if path.exists():
            with open(path, 'r', encoding='utf-8') as f:
                data = yaml.safe_load(f)
                _actuarial_mappings = data.get('mappings', [])
                return _actuarial_mappings

    # No mappings file found - return empty list
    _actuarial_mappings = []
    return _actuarial_mappings


# ============================================================================
# Volume Mappings Support
# ============================================================================

# Global cache for volume folder → card ID prefix mappings
_volume_mappings: dict[str, str] | None = None


def load_volume_mappings() -> dict[str, str]:
    """Load volume folder to card ID prefix mappings from shared/volume-mappings.yml.

    Returns:
        Dict mapping folder names (e.g., 'vol_speed_drills') to prefixes (e.g., 'vol_spd')
    """
    global _volume_mappings
    if _volume_mappings is not None:
        return _volume_mappings

    # Try to find the mappings file
    possible_paths = [
        Path(__file__).parent.parent / 'shared' / 'volume-mappings.yml',
        Path('shared/volume-mappings.yml'),
        Path('../shared/volume-mappings.yml'),
    ]

    for path in possible_paths:
        if path.exists():
            with open(path, 'r', encoding='utf-8') as f:
                data = yaml.safe_load(f)
                # Filter out None values and comments
                _volume_mappings = {k: v for k, v in (data or {}).items()
                                    if isinstance(v, str)}
                return _volume_mappings

    # No mappings file found - return empty dict (graceful degradation)
    _volume_mappings = {}
    return _volume_mappings


def load_existing_los_ids(output_file: Path) -> dict[str, str]:
    """Load los_id values from existing YAML file for preservation.

    When extract_cards.py regenerates YAML from LaTeX, los_id values that were
    assigned via fix_vol*.py scripts (or manual editing) would normally be lost.
    This function reads the existing file to build a lookup table for preservation.

    Args:
        output_file: Path to the existing YAML card file

    Returns:
        Dict mapping card_id → los_id for cards that have los_id set
    """
    if not output_file.exists():
        return {}
    try:
        with open(output_file, 'r', encoding='utf-8') as f:
            data = yaml.safe_load(f)
        if data is None:
            return {}
        # Handle both per-file format (data['cards']) and combined format
        cards = data.get('cards', [])
        return {
            card['id']: card.get('los_id')
            for card in cards
            if card.get('los_id')
        }
    except Exception as exc:  # noqa: BLE001 — losing the LOS map silently strips
        # los_id from re-extracted cards; degrade visibly
        warn_audit_error("extract_cards.los_map", output_file, exc)
        return {}


def find_actuarial_mapping(card_content: str, volume: str) -> dict | None:
    """Find matching actuarial mapping for card content.

    Searches the card's front+back for tech concepts and returns the matching
    actuarial mapping if found and applicable to this volume.
    """
    mappings = load_actuarial_mappings()
    content_lower = card_content.lower()

    for mapping in mappings:
        tech_concept = mapping.get('tech_concept', '').lower()
        applicable_volumes = mapping.get('volumes', [])

        # Check if concept appears in content and volume matches
        if tech_concept and tech_concept in content_lower:
            # Volume format: 'vol1' in mappings, 'vol1' from extract
            vol_key = volume.lower()
            if not applicable_volumes or vol_key in applicable_volumes:
                return mapping

    return None


def add_actuarial_note_to_card(card: dict, volume: str) -> None:
    """Add actuarial note to card back if matching mapping exists.

    Appends a footer like:
    ---
    📊 *Actuarial: Analogous to [concept] from [EXAM]*
    """
    content = f"{card.get('front', '')} {card.get('back', '')}"
    mapping = find_actuarial_mapping(content, volume)

    if mapping:
        actuarial = mapping.get('actuarial', '')
        exam = mapping.get('exam', '')
        if actuarial and exam:
            note = f"\n\n---\n📊 *Actuarial: Analogous to {actuarial} from {exam}*"
            card['back'] = card.get('back', '') + note
            card['actuarial_mapping'] = {
                'tech': mapping.get('tech_concept'),
                'actuarial': actuarial,
                'exam': exam
            }
            # Add actuarial tag
            if 'tags' in card:
                card['tags'].append('has_actuarial_note')


def slugify(text: str, max_len: int = 50) -> str:
    """Convert text to URL-safe slug for card IDs."""
    # Remove LaTeX commands
    text = re.sub(r'\\[a-zA-Z]+\{[^}]*\}', '', text)
    text = re.sub(r'\\[a-zA-Z]+', '', text)
    # Keep alphanumeric and spaces
    text = re.sub(r'[^a-zA-Z0-9\s]', '', text)
    # Replace spaces with underscores
    text = re.sub(r'\s+', '_', text.strip())
    # Uppercase and truncate
    return text.upper()[:max_len]


# Track warnings for reporting
_id_collision_warnings: list[str] = []
_generic_front_warnings: list[str] = []

# ID prefix (the guide's LOS prefix in lower case), set by main().
_id_prefix: str | None = None
# (volume, chapter) parts of the IDs of the file being processed, set by process_file().
_id_scope: tuple[str, str] | None = None

# Before 2026-11-28 an ID began with the first path part ("chapters") and used the LOS
# tag when the title was short. los_id values assigned by hand are stored under those
# IDs, so each card's old ID is computed alongside and main() falls back to it. Delete
# these (and _legacy_card_id) once every consuming repo has re-extracted its cards.
_legacy_prefix: str | None = None
_legacy_seen: set[str] = set()
_legacy_ids: dict[str, str] = {}  # new ID -> old ID


# Default set of generic titles that require semantic content fallback
GENERIC_TITLES = frozenset({
    'practice question', 'example', 'question', 'case study',
    'vignette', 'scenario', 'key concept', 'common mistake',
    'warning', 'tip', 'formula', 'interview tip', 'interview context',
    'decision tree', 'pitfall', 'common pitfall', 'soa connection',
    'behavioral example', 'product tension', '',
})


def _extract_semantic_text(body: str) -> str:
    """Extract first meaningful line from body content for ID generation.

    Skips:
    - Empty lines
    - Difficulty markers (★)
    - Formatting prefixes (textbf, **)
    - Meta labels (Prompt:, Time:, Scenario:)
    - Company tag lines (DS-Google-L4, etc.)

    Returns:
        First meaningful text snippet (up to 100 chars) or empty string
    """
    body_clean = clean_latex(body)
    for line in body_clean.split('\n'):
        line = line.strip()
        if not line or len(line) < 10:
            continue
        # Skip formatting prefixes
        line = re.sub(r'^\[★+\]\s*', '', line)
        line = re.sub(r'^\\?textbf\{[^}]*\}\s*', '', line)
        line = re.sub(r'^\*\*[^*]+\*\*\s*', '', line)
        line = re.sub(r'^(Prompt|Time|Type|Context|Scenario|Question):\s*', '', line)
        # Skip company tags
        if re.match(r'^[A-Z]+-[A-Z][a-z]+-', line):
            continue
        # Skip pure list markers
        if re.match(r'^[-•]\s*$', line):
            continue
        if len(line) > 10:
            return line[:100]
    return ""


def _semantic_slug(title: str, body: str, generic_titles: frozenset) -> str:
    """Slug of the title, or of the first meaningful body line when the title is generic."""
    if title.lower().strip() not in generic_titles:
        return slugify(title, 50)
    semantic_text = _extract_semantic_text(body)
    return slugify(semantic_text[:60], 50) if semantic_text else ""


def _legacy_card_id(volume: str, chapter: str, card_type: str, title: str, body: str,
                    los_id: str | None, slug: str) -> str:
    """The ID this card had before the prefix change (see _legacy_ids)."""
    if len(slug) < 8 and los_id:
        slug = '_'.join(sorted(p.strip().replace('-', '_').replace('.', '_').upper() for p in los_id.split(',')))
    if len(slug) < 4:
        slug = f"H{hashlib.md5((title + body).encode()).hexdigest()[:8].upper()}"
    base_id = f"{volume}-{chapter}-{card_type}-{slug}"
    if _legacy_prefix:
        base_id = f"{_legacy_prefix}-{base_id}"
    if base_id in _legacy_seen:
        base_id += f"_H{hashlib.md5((title + body).encode()).hexdigest()[:6].upper()}"
    _legacy_seen.add(base_id)
    return base_id


def generate_card_id(
    volume: str,
    chapter: str,
    card_type: str,
    title: str,
    body: str,
    los_id: str | None,
    seen_ids: set,
    generic_titles: frozenset | None = None,
) -> str:
    """Generate a stable card ID: ``{los_prefix}-{volume}-{chapter}-{TYPE}-{slug}``.

    The slug comes from the title, or from the body when the title is generic. A
    slug under 4 characters ("C", "AI") gets a short content hash, so that "C" and
    "C++" stay apart. A collision gets a hash of title and body, and a further
    copy of the same card a running number.

    Args:
        volume, chapter: ID parts used when no file is being processed (tests);
            process_file() sets the real ones from the file name (see id_scope)
        card_type: Card type for the ID (e.g., 'TERM', 'RF', 'PROB')
        title: Card title (may be generic)
        body: Card body content for semantic extraction
        los_id: LOS reference; only the legacy ID uses it
        seen_ids: Set of already-used IDs for collision detection
        generic_titles: Optional override of default generic title set

    Returns:
        Unique, deterministic card ID
    """
    generic_titles = generic_titles or GENERIC_TITLES
    raw_slug = _semantic_slug(title, body, generic_titles)
    slug = raw_slug
    if len(slug) < 4:
        seed = title + body if title.lower().strip() in generic_titles else title
        pad = f"H{hashlib.md5(seed.encode()).hexdigest()[:6].upper()}"
        slug = f"{slug}_{pad}" if slug else pad

    id_volume, id_chapter = _id_scope or (volume, chapter)
    base_id = f"{id_volume}-{id_chapter}-{card_type}-{slug}"
    if _id_prefix:
        base_id = f"{_id_prefix}-{base_id}"

    # Collision resolution with deterministic hash
    if base_id in seen_ids:
        content_hash = hashlib.md5((title + body).encode()).hexdigest()[:6]
        hashed = base_id = f"{base_id}_H{content_hash.upper()}"
        copy = 1
        while base_id in seen_ids:  # the same title and body again: a third card must not vanish
            copy += 1
            base_id = f"{hashed}_{copy}"
        _id_collision_warnings.append(f"Hash-resolved: {base_id}")

    seen_ids.add(base_id)
    _legacy_ids.setdefault(base_id, _legacy_card_id(volume, chapter, card_type, title, body, los_id, raw_slug))
    return base_id


# Generic front patterns to warn about
GENERIC_FRONT_PATTERNS = [
    "Key Concept: Key Concept",
    "Case Study: Case Study",
    "Warning: Common Mistake",
    "Interview Tip: Interview Tip",
]


def check_generic_front(card: dict) -> None:
    """Check if a card has a generic front and warn if so."""
    front = card.get('front', '')
    card_id = card.get('id', 'unknown')

    for pattern in GENERIC_FRONT_PATTERNS:
        if front == pattern:
            _generic_front_warnings.append(f"Generic front: {card_id} has '{pattern}'")


def _has_unclosed_math(text: str) -> tuple[str, int] | None:
    r"""Detect whether ``text`` ends inside an unclosed math region.

    Returns a ``(kind, open_pos)`` tuple identifying the unclosed delimiter
    and its opening position, or ``None`` if math is balanced.

    Delimiter kinds (in check order):
        * ``"display_bracket"`` — unclosed ``\[``
        * ``"display_dollar"`` — odd count of ``$$``
        * ``"inline_paren"`` — unclosed ``\(``
        * ``"inline_dollar"`` — odd count of ``$`` after stripping ``\$``

    The checks are ordered so display math is diagnosed before inline math,
    matching the way clean_latex protects regions.
    """
    # \[ ... \] — count occurrences, flag if unbalanced.
    # Negative lookbehind excludes row-separator `\\[Npt]` (two backslashes +
    # bracket) inside align blocks — those are vertical-space arguments, not
    # display-math openers. Same for `\\]` row-separator closers. 2026-04-22.
    open_disp = [m.start() for m in re.finditer(r'(?<!\\)\\\[', text)]
    close_disp = [m.start() for m in re.finditer(r'(?<!\\)\\\]', text)]
    if len(open_disp) > len(close_disp):
        return ("display_bracket", open_disp[len(close_disp)])

    # $$ ... $$ — odd count of ``$$`` means unclosed.
    dollar_dollar = [m.start() for m in re.finditer(r'\$\$', text)]
    if len(dollar_dollar) % 2 == 1:
        return ("display_dollar", dollar_dollar[-1])

    # \( ... \) — count occurrences of ``\(`` and ``\)``.
    open_inl = [m.start() for m in re.finditer(r'\\\(', text)]
    close_inl = [m.start() for m in re.finditer(r'\\\)', text)]
    if len(open_inl) > len(close_inl):
        return ("inline_paren", open_inl[len(close_inl)])

    # $ ... $ — count single ``$`` that are not part of ``$$`` or ``\$``.
    # Strip ``$$`` and ``\$`` first so what remains is single-dollar math.
    stripped = re.sub(r'\$\$', '', text)
    stripped = re.sub(r'\\\$', '', stripped)
    if stripped.count('$') % 2 == 1:
        # Find the last unmatched ``$``.
        positions = [m.start() for m in re.finditer(r'(?<!\\)\$', text)
                     if not text[m.start():m.start() + 2] == '$$'
                     and not (m.start() + 1 < len(text) and text[m.start() + 1] == '$')]
        if positions:
            return ("inline_dollar", positions[-1])

    return None


_DATA_URI_RE = re.compile(r'data:image/[^"\')\s]+')

# Fields longer than their card type's review limit: (card_id, field, length, limit).
_long_field_warnings: list[tuple[str, str, int, int]] = []


def keep_full(text: str, limit: int, card_id: str, field: str) -> str:
    """Return ``text`` unchanged; record a warning when it is longer than ``limit``.

    Cards used to be cut at ``limit`` with no trace, which dropped answers and
    conditions. The text is now always kept, and ``main`` prints the long fields
    so the source can be split. An embedded base64 image does not count.
    """
    length = len(_DATA_URI_RE.sub('', text))
    if length > limit:
        _long_field_warnings.append((card_id, field, length, limit))
    return text


def extract_volume_chapter(filepath: Path) -> tuple[str, str]:
    """Extract volume and chapter identifiers from filepath.

    Example: vol1_experimentation/chapters/04_sample_size.tex -> ('vol1', 'ch04')
    Special case: vol_speed_drills/chapters/01_*.tex -> ('vol_spd', 'ch01')

    Volume ID resolution order:
    1. Explicit mappings from shared/volume-mappings.yml
    2. Numeric pattern (vol1_*, vol2_*, etc.)
    3. Default to 'vol0' (should not happen with proper config)
    """
    parts = filepath.parts

    # Load volume mappings (cached after first call)
    mappings = load_volume_mappings()

    # Find volume directory
    volume = 'vol0'
    for part in parts:
        if part.startswith('vol'):
            # Check explicit mappings first (handles non-numeric volumes)
            if part in mappings:
                volume = mappings[part]
                break
            # Then try numeric pattern (e.g., 'vol1' from 'vol1_experimentation')
            match = re.match(r'(vol\d+)', part)
            if match:
                volume = match.group(1)
                break

    # Extract chapter from filename (e.g., '04_sample_size.tex' -> 'ch04')
    filename = filepath.stem
    chapter_match = re.match(r'(\d+)', filename)
    chapter = f"ch{chapter_match.group(1).zfill(2)}" if chapter_match else 'ch00'

    return volume, chapter


def id_scope(filepath: Path, volume: str) -> tuple[str, str]:
    """The ``{volume}-{chapter}`` parts of a file's card IDs.

    ``01_m1_intro.tex`` → ``m1``, ``1``; an appendix ``C_glossary.tex`` → ``app``, ``c``;
    in a multi-volume guide the real volume replaces the module
    (``vol1_x/chapters/04_y.tex`` → ``vol1``, ``4``).
    """
    numbered = re.match(r'(\d+)(?:_m(\d+)(?=_|$))?', filepath.stem)
    appendix = re.match(r'([A-Za-z])(?:_|$)', filepath.stem)
    if numbered:
        chapter = str(int(numbered.group(1)))
        own = f"m{int(numbered.group(2) or chapter)}"
    elif appendix:
        chapter, own = appendix.group(1).lower(), 'app'
    else:
        chapter, own = re.sub(r'[^A-Za-z0-9]+', '_', filepath.stem).strip('_').lower()[:20] or '0', 'm0'
    return (volume if volume != 'vol0' else own), chapter


def _textcite_short(m: re.Match) -> str:
    """\\textcite{key,...} → ' Surname (Year)' for author+year keys, else ''."""
    names = []
    for key in m.group(1).split(','):
        k = re.match(r'^([a-zA-Z]+)[_:-]?((?:19|20)\d{2})[a-zA-Z0-9_]*$', key.strip())
        if k:
            names.append(f'{k.group(1).capitalize()} ({k.group(2)})')
    return (' ' + ' and '.join(names)) if names else ''


# ── Cross-references ────────────────────────────────────────────────────────
# A card has no numbered targets, so a reference becomes a neutral noun phrase
# ("Module 3", "the Module 8 equation") and never the raw label text. Labels carry
# the module number (``ch:M3``, ``sec:m3-groups``); without one the phrase is generic.
_XREF_CMD = r'\\(?:[Cc]ref|autoref|eqref|nameref|pageref|ref)\*?\{([^{}]*)\}'
# A noun that names the target and travels with the reference: "Section~\ref{..}", "Eqs.~\eqref{..}".
_XREF_WORD = (
    r'(?:[Cc]h(?:apters?|s?\.?)|[Mm]odules?|[Ss]ec(?:tions?|s?\.?)|[Ff]ig(?:ures?|s?\.?)|[Tt]ab(?:les?|s?\.)|[Tt]bl\.'
    r'|[Aa]pp(?:endi(?:x|ces)|\.)|[Ee]q(?:uations?|s?\.?)|[Aa]lg(?:orithms?|\.)|[Tt]heorems?|[Tt]hm\.|[Dd]efinitions?'
    r'|[Dd]ef\.|[Pp]ropositions?|[Pp]rop\.|[Ll]emmas?|[Cc]orollar(?:y|ies)|[Ll]istings?|[Pp]ages?|pp?\.'
    r'|Problems?|Examples?|Exercises?|Parts?)'
)
_XREF_BARE = rf'(?:\\S\s*|§\s*)?{_XREF_CMD}'
_XREF_ONE = rf'(?:(?<![A-Za-z]){_XREF_WORD}\s+|\\S\s*|§\s*)?{_XREF_CMD}'
# A list or a range of references. A bare comma joins only a reference with no noun of its
# own: in "Unlike Figure~\ref{a}, Figure~\ref{b} uses ..." the comma ends a clause.
_XREF_SEQ_RE = re.compile(
    rf'{_XREF_ONE}(?:(?:\s*(?:--|–|/)|\s*,\s+(?:and|to)|\s+(?:and|to))\s*{_XREF_ONE}|\s*,\s*{_XREF_BARE})*'
)
_XREF_PAREN_RE = re.compile(
    rf'(\s*)([(\[])((?:(?:see(?:\s+also)?|cf\.?|from|in|via|per|recall)\s+)?)({_XREF_SEQ_RE.pattern})\s*[)\]]',
    re.IGNORECASE,
)
# "Eq.~(\ref{eq:loss})": the number in parentheses is the reference itself.
_XREF_WORD_PAREN_RE = re.compile(rf'(?<![A-Za-z])({_XREF_WORD})[~ ]*\(\s*({_XREF_CMD})\s*\)')
_XREF_NEXT_PAREN_RE = re.compile(rf'({_XREF_CMD})([~ ]*(?:--|–|,|,?[~ ]+and|,?[~ ]+to)[~ ]*)\(\s*({_XREF_CMD})\s*\)')
_XREF_KIND = {
    'eq': 'equation', 'fig': 'figure', 'tab': 'table', 'tbl': 'table', 'alg': 'algorithm', 'def': 'definition',
    'prop': 'proposition', 'thm': 'theorem', 'lem': 'lemma', 'cor': 'corollary', 'lst': 'listing',
    'prob': 'problem', 'ex': 'example', 'exer': 'exercise',
}


def _xref_phrase(label: str) -> str:
    prefix, _, name = label.strip().partition(':')
    num = re.match(r'(?:tf-)?[Mm]0*(\d+)(?![A-Za-z0-9])', name)
    prefix = prefix.lower()
    if prefix in _XREF_KIND:
        kind = _XREF_KIND[prefix]
        return f"the Module {num.group(1)} {kind}" if num else f"the {kind}"
    if prefix.startswith('app'):
        return "the appendix"
    if num:
        return f"Module {num.group(1)}"
    return "the chapter" if prefix in ('ch', 'chap', 'sec', 'subsec', 'part') else "the guide"


# An ``\eqref`` with no noun of its own is one of two things. After a noun phrase it is a
# bare "(5.3)" in apposition ("the DPO loss \eqref{..}") and is dropped. After one of these
# words, at the start of a sentence or after a comma it is the object or subject of the
# phrase ("substituting into \eqref{..}", "This recovers \eqref{..}.") and is named.
_XREF_GOVERNOR_RE = re.compile(
    r'(?:\b(?:from|in|into|of|by|to|via|with|per|under|at|on|as|than|like|unlike|and|or|but|not|both|either'
    r'|that|since|because|when|if|where|while|whether|then|so|is|are|was|does|do|see|recall|use|uses|using'
    r'|apply|applies|applying|plug|substitut(?:e|es|ing)|combin(?:e|es|ing)|compar(?:e|es|ing)|consider|check'
    r'|differentiat(?:e|ing)|integrat(?:e|ing)|evaluat(?:e|ing)|expand(?:ing)?|rewrit(?:e|ing)|solv(?:e|ing)'
    r'|yields?|gives?|recovers?|reproduces?|satisf(?:y|ies)|impl(?:y|ies)|becomes?|obtain(?:s|ing)?'
    r'|equations?|eqs?\.?)|^|[.!?:;,(]\s*|\n[ \t]*\n|\\item)\s*$', re.IGNORECASE
)
_PAREN_GOVERNOR_RE = re.compile(
    r'\b(?:from|in|into|of|by|to|via|with|using|substitut(?:e|es|ing)|combin(?:e|es|ing)|and|or)\s*$', re.IGNORECASE
)
_DETERMINER_END_RE = re.compile(r"(?:\b(?:the|this|that|these|those|our|its|their|each|every)|'s)\s+$", re.IGNORECASE)
_MODIFIED_NOUN_END_RE = re.compile(r'\b(?:the|this|that|our|its|an?)\s+(?:[\w-]+\s+){1,3}$', re.IGNORECASE)
_SENTENCE_START_RE = re.compile(
    r'(?:^\s*|[.!?][}\'"”’)\]]*\s+|:\}\s*|\n[ \t]*\n\s*|\\item\s*(?:\[[^\]]*\]\s*)?|\\(?:begin|end)\{[^{}]*\}\s*|\*\*\s+|\n\s*-\s+)$')


def _word_kind(word: str) -> str | None:
    """The kind of target a lead noun names ("Eqs." is an equation); None for a place (chapter, section)."""
    w = word.lower()
    for stem, kind in (('eq', 'equation'), ('fig', 'figure'), ('tab', 'table'), ('tbl', 'table'), ('alg', 'algorithm'),
                       ('theorem', 'theorem'), ('thm', 'theorem'), ('def', 'definition'), ('prop', 'proposition'),
                       ('lem', 'lemma'), ('cor', 'corollary'), ('listing', 'listing'), ('prob', 'problem'),
                       ('example', 'example'), ('exercise', 'exercise')):
        if w.startswith(stem):
            return kind
    return None


def _target_kind(ref: re.Match) -> str | None:
    if ref.group(0).startswith('\\eqref'):
        return 'equation'
    return _XREF_KIND.get(ref.group(1).split(',')[0].strip().partition(':')[0].lower())


def _xref_word_paren(m: re.Match) -> str:
    r'''"Eq.~(\ref{eq:a})": the parentheses belong to the number. After a lowercase noun of another kind they hold an
    aside: "The algorithm (\cref{ch:M1}) is linear." '''
    word, ref = m.group(1), m.group(2)
    kind = _word_kind(word)
    if word[0].isupper() or (kind and kind == _target_kind(re.match(_XREF_CMD, ref))):
        return f'{word} {ref}'
    return m.group(0)


def _xref_next_paren(m: re.Match) -> str:
    "The second number of a range or pair whose first is already bare and led by a noun."
    led = re.search(rf'(?<![A-Za-z]){_XREF_WORD}[~ ]+$', m.string[:m.start()]) or re.search(
        rf'{_XREF_CMD}[~ ]*(?:--|–|,|,?[~ ]+and|,?[~ ]+to)[~ ]*$', m.string[:m.start()])
    return f'{m.group(1)}{m.group(3)}{m.group(4)}' if led else m.group(0)


def _xref_paren(m: re.Match) -> str:
    r"""A reference in parentheses is an aside and is dropped: "(see \cref{ch:M3})".

    Two are not asides: an ``\item[\ref{..}]`` label, and an equation number that the
    sentence needs ("Substituting (\ref{eq:a}) into (\ref{eq:b}) gives ...").
    """
    space, bracket, intro, seq = m.group(1), m.group(2), m.group(3), m.group(4)
    before = m.string[:m.start()]
    if bracket == '[':
        return m.group(0) if re.search(r'\\item\s*$', before) else ''
    equation = re.fullmatch(r'\\eqref\*?\{[^{}]*\}|\\ref\*?\{\s*eq:[^{}]*\}', seq.strip())
    if equation and not intro and _PAREN_GOVERNOR_RE.search(before[-40:]):
        return f"{space or ' '}\\ref{{{re.search(_XREF_CMD, seq).group(1)}}}"
    return ''


def _expand_xref_seq(m: re.Match) -> str:
    src, before = m.group(0), m.string[:m.start()]
    refs = list(re.finditer(_XREF_CMD, src))
    possessive = bool(re.search(r"'s\s+$", before))
    if src.lstrip().startswith('\\eqref') and not possessive and not _XREF_GOVERNOR_RE.search(before[-40:]):
        return ''
    items: list[str] = []            # one phrase per target; a range is "A to B"
    for i, ref in enumerate(refs):
        ranged = bool(i and re.search(r'--|–|\bto\b', src[refs[i - 1].end():ref.start()]))
        for label in filter(str.strip, ref.group(1).split(',')):
            phrase = _xref_phrase(label)
            if ranged and items:
                first = items[-1].split(' to ')[0]
                if phrase != first:
                    items[-1] = f"{first} to {phrase}"
                ranged = False
            elif phrase not in items:
                items.append(phrase)
    if not items:
        return ''
    word = re.match(rf'({_XREF_WORD})\s', src)
    if word and word.group(1)[0].islower() and _MODIFIED_NOUN_END_RE.search(before):
        kind = _word_kind(word.group(1))
        if items == ['the guide'] or (kind and all(kind == _target_kind(ref) for ref in refs)):
            return word.group(1)     # "the Bellman equation \eqref{..}": the noun phrase already names it
        if len(refs) == 1:
            return f"{word.group(1)} {items[0]}"   # "the same table \cref{ch:M2} uses": the noun is prose
    if _DETERMINER_END_RE.search(before) and items[0].startswith('the '):
        items[0] = items[0][4:]
    out = items[0] if len(items) == 1 else ', '.join(items[:-1]) + ' and ' + items[-1]
    if _SENTENCE_START_RE.search(before):
        out = out[0].upper() + out[1:]
    return out


# The heading of a worked step. Not one: "from \textbf{Step 1} into ..." (a mention, in
# the middle of a sentence), a table cell, an \item[..] label.
_STEP_RE = re.compile(r'[ \t]*\\textbf\s*\{(?=\s*Step\s+\d)')


# Listings are literal text. Held aside before any pass reads them as LaTeX: the passes
# ended a line at its "%" (``x % 2`` became ``x``), made ``--flag`` a dash and ``''`` a
# quotation mark, and dropped ``~``. The value is the language of the fence.
_LISTING_LANGS = {'verbatim': '', 'Verbatim': '', 'lstlisting': '', 'minted': '', 'pycode': 'python',
                  'bashcode': 'bash', 'sqlcode': 'sql', 'jsoncode': 'json'}
_LISTING_RE = re.compile(
    r'\\begin\{(?P<env>' + '|'.join(_LISTING_LANGS) + r')(?P<star>\*?)\}'
    r'(?P<opt>\[(?:[^\[\]{}]|\{(?:[^{}]|\{[^{}]*\})*\}|\[[^\[\]]*\])*\])?(?:[ \t]*(?P<arg>\{[^{}\n]*\}))?'
    r'(?P<code>(?s:.*?))\\end\{(?P=env)(?P=star)\}')


def _listing_fence(m: re.Match) -> str:
    """The listing ``m`` as a markdown fence, its lines as written."""
    code, lang = m.group('code'), _LISTING_LANGS[m.group('env')]
    if m.group('env') == 'minted':
        lang = (m.group('arg') or '{}')[1:-1]
    elif m.group('env') == 'lstlisting':
        named = re.search(r'language=\{?(\w+)', m.group('opt') or '')
        lang = named.group(1).lower() if named else ''
    elif m.group('arg'):             # verbatim and the \newminted environments take no argument
        code = m.group('arg') + code
    if m.group('env') == 'verbatim':   # and verbatim no option
        code = (m.group('opt') or '') + code
    lines = [line.rstrip() for line in code.split('\n')]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    # A listing can hold a fence of its own (a prompt template with ```json in it).
    fence = '`' * max([3, *(len(run) + 1 for run in re.findall(r'`{3,}', code))])
    return f'{fence}{lang}\n' + textwrap.dedent('\n'.join(lines)) + f'\n{fence}'


# What is not read as LaTeX, in one scan from the left: a listing, ``\verb|..|``, an escape
# (``\%`` is not a comment; in ``\\%`` the backslashes are a line break and the comment is
# real), a comment. Whichever starts first wins, so a commented-out listing is a comment.
_LITERAL_RE = re.compile(
    _LISTING_RE.pattern + r'|\\(?:verb\*?|lstinline(?:\[[^\]]*\])?|mintinline(?:\[[^\]]*\])?\{[^{}]*\})(?P<delim>[^A-Za-z0-9\s*{])(?P<content>[^\n]+?)(?P=delim)'
    r'|\\(?:url|nolinkurl|path)\*?(?P<mark>[^A-Za-z0-9\s*{])[^\n]*?(?P=mark)'
    r'|\\(?:url|nolinkurl|path|href)\*?(?:\[[^\]]*\])?\{[^{}\n]*\}|\\.|(?P<comment>%[^\n]*)')


def _strip_comments(text: str) -> str:
    """``text`` without its TeX comments; listings and ``\\verb`` keep their ``%``."""
    return _LITERAL_RE.sub(lambda m: '' if m.group('comment') else m.group(0), text)


def _mark_steps(text: str) -> str:
    r"""``\textbf{Step N: label}`` → ``**Step N: label**`` in a paragraph of its own.

    Worked solutions are written as numbered steps. Unwrapping the bold made the
    steps invisible to readers of a long back and to ``audit_atomicity``.
    """
    text = _strip_comments(text)
    out, pos = [], 0
    for m in _STEP_RE.finditer(text):
        line = text[text.rfind('\n', 0, m.start()) + 1:m.start()]
        line = re.sub(r'\\(?:noindent|par|(?:small|med|big)skip|[hv]space\*?\{[^{}]*\})(?![A-Za-z])\s*', '', line)
        if line.strip() and not re.search(r'(?:[.!?:;]|\\\\(?:\[[^\]]*\])?|\\item)\s*$', line):
            continue
        span = _extract_balanced_braces(text, m.end() - 1)
        if span is None or m.start() < pos:
            continue
        label = ' '.join(text[span[0]:span[1]].split())
        out += [text[pos:m.start()].rstrip(), '\n\n' if text[:m.start()].strip() else '', f'**{label}**']
        pos = span[1] + 1
    return ''.join(out) + text[pos:]


def _expand_substeps(text: str) -> str:
    """``\\substep{label}{content}`` → ``**Step N: label**`` + content, with matched braces."""
    out, pos, n = [], 0, 0
    for m in re.finditer(r'\\substep\s*\{', text):
        if m.start() < pos:
            continue
        label = _extract_balanced_braces(text, m.end() - 1)
        body = _extract_balanced_braces(text, label[1] + 1) if label else None
        if body is None:
            continue
        n += 1
        out += [text[pos:m.start()], f"\n**Step {n}: {text[label[0]:label[1]]}**\n{text[body[0]:body[1]]}\n"]
        pos = body[1] + 1
    return ''.join(out) + text[pos:]


def _strip_command_args(text: str, command: str, n: int, keep_last: bool = False) -> str:
    """Remove every match of ``command`` and the ``n`` brace groups after it. With
    ``keep_last`` the group that follows those is kept, without its braces."""
    for m in reversed(list(re.finditer(command, text))):
        end, inner = m.end(), None
        for k in range(n + keep_last):
            opening = re.compile(r'\s*\{').match(text, end)
            span = _extract_balanced_braces(text, opening.end() - 1) if opening else None
            if span is None:
                break
            end, inner = span[1] + 1, (text[span[0]:span[1]] if k == n else inner)
        text = text[:m.start()] + (inner or '') + text[end:]
    return text


_SOLUTION_RE = re.compile(r'\\begin\{solution\}(.*?)\\end\{solution\}', re.DOTALL)
_missing_solution_warnings: list[str] = []


def _own_solution(body: str, rest: str, window: int, where: str) -> tuple[str, str | None]:
    r"""(body without its solution, the solution or None) of a problem.

    The solution is inside the problem, or the next block after it. Any solution that
    comes after another problem or vignette has opened belongs to that one: without the
    check a problem with no solution took the next problem's answer.
    """
    inside = _SOLUTION_RE.search(body)
    if inside:
        return (body[:inside.start()] + body[inside.end():]).strip(), inside.group(1).strip()
    after = _SOLUTION_RE.search(rest[:window])
    if after and not re.search(r'\\begin\{(?:problem|problembox|vignette|drill|exercise|checkpoint)\}', rest[:after.start()]):
        return body, after.group(1).strip()
    _missing_solution_warnings.append(where)
    return body, None


_FORMAT_CMD_RE = re.compile(r'\\(textbf|textit|emph|texttt|code|underline|textsc|textrm)\{')
_CODE_CMD_RE = re.compile(r'\\(?:texttt|code)\{')
# Macros that set nothing. TeX skips the spaces after a control word, so
# ``\texttt{a()}\allowbreak .b()`` is "a().b()".
_NO_OUTPUT_RE = re.compile(
    r'\\(?:allowbreak|nobreak|noindent|relax|leavevmode|linebreak|nolinebreak|sloppy|fussy|protect)(?![A-Za-z])'
    r'(?:\{\}|[ \t]*)')


def _hold_code_ligatures(text: str) -> str:
    r"""Keep runs of hyphens, and an empty string, inside ``\texttt{..}`` as typed.

    The monospace font has no dash ligature, so the PDF shows ``--strict`` and ``end=''``;
    the text passes would make them ``–strict`` and ``end="``. ``\texttt{``quoted''}``
    still becomes a quotation mark pair.
    """
    for m in reversed(list(_CODE_CMD_RE.finditer(text))):
        span = _extract_balanced_braces(text, m.end() - 1)
        if span is None:
            continue
        content = re.sub(r'-(?:\{\}-)+', lambda run: run.group(0).replace('{}', ''), text[span[0]:span[1]])
        content = re.sub(r'-{2,}', lambda run: '\x01HYPHEN\x02' * len(run.group(0)), content)
        if '``' not in content:
            content = content.replace("''", '\x01APOS\x02\x01APOS\x02')
        text = text[:span[0]] + content + text[span[1]:]
    return text


def _unwrap_formatting(text: str, unwrap_texttt) -> str:
    """Replace ``\\textbf{…}`` and friends by their content, innermost first, matching braces.

    Matching braces (rather than ``[^{}]*``) is what keeps ``\\textbf{a {b} c}`` from
    leaving a stray ``}`` behind.
    """
    for m in reversed(list(_FORMAT_CMD_RE.finditer(text))):
        span = _extract_balanced_braces(text, m.end() - 1)
        if span is None:
            continue
        content = text[span[0]:span[1]]
        if m.group(1) in ('texttt', 'code'):
            content = unwrap_texttt(content)
        # ``\noindent\textbf{How}``: without a space the macro before would swallow the word.
        glue = ' ' if content[:1].isalnum() and re.search(r'\\[a-zA-Z]+$', text[max(0, m.start() - 40):m.start()]) else ''
        text = text[:m.start()] + glue + content + text[span[1] + 1:]
    return text


# Spaces before punctuation are residue of stripped citations and footnotes, but a
# space before ``.env``, ``:param``, ``..`` or ``::std`` is a word break: only close
# up when the punctuation ends a word.
_PUNCT_END = r'(?=[\s)\]}"\'”’*—–]|$)'
_CITE = r'\\(?:[Pp]aren|[Aa]uto|[Ff]oot|[Ff]ull)?cite[a-z]*\*?(?:\[[^\]]*\]){0,2}\{[^}]*\}'


# Text-mode symbol macros: the generic command strip deleted the character with the
# command ("\textless N\textgreater" became "N"). "~" waits behind a sentinel, since a
# bare one is a tie. TeX skips the spaces after a control word.
_TEXT_SYMBOLS = {
    'textless': '<', 'textgreater': '>', 'textasciitilde': '\x01TILDE\x02', 'textasciicircum': '^', 'texttimes': '×',
    'textdegree': '°', 'textbar': '|', 'textquotesingle': "'", 'textunderscore': '\x01USCORE\x02', 'textbullet': '•',
    'textbackslash': '\x01BACKSLASH\x02', 'textdollar': '\x01DOLLAR\x02',
    # Units and Greek. Without these the generic command-stripper below deletes
    # the macro and leaves the number, so ``5000\,\AA{}`` read "5000" and - the
    # dangerous one - ``10\,\textmu m`` read "10 m", wrong by a factor of a
    # million rather than merely incomplete.
    'AA': 'Å', 'aa': 'å', 'angstrom': 'Å', 'micro': 'µ', 'textmu': 'µ',
    'textpm': '±', 'textminus': '−', 'textcelsius': '°C', 'textohm': 'Ω',
    'textperthousand': '‰',
    **{f'text{name}': char for name, char in zip(           # every letter that textgreek.sty declares
        'alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mugreek nu xi omikron pi rho sigma varsigma '
        'tau upsilon phi chi psi omega Alpha Beta Gamma Delta Epsilon Zeta Eta Theta Iota Kappa Lambda Mu Nu Xi '
        'Omikron Pi Rho Sigma Tau Upsilon Phi Chi Psi Omega'.split(),
        'αβγδεζηθικλμνξοπρσςτυφχψωΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩ', strict=True)},
}
# The backslashes before the macro are kept: in ``AB\\AA`` the line break ends right before the letters "AA".
_TEXT_SYMBOL_RE = re.compile(r'(?<!\\)((?:\\\\)*)\\(' + '|'.join(_TEXT_SYMBOLS) + r')(?![A-Za-z])'
                             r'(?:\{\}|[ \t]*(?:\n[ \t]*)?(\{)|[ \t]*(?:\n[ \t]*(?=\S))?)')


def _text_symbol(m: re.Match) -> str:
    r"""A symbol takes no argument, so a group after it is text: ``\textpm{0.05}`` is ±0.05. As the argument of
    ``\text`` the later passes unwrap it; a bare ``{0.05}`` they would delete as a column specification."""
    return m[1] + _TEXT_SYMBOLS[m[2]] + (r'\text{' if m[3] else '')


# A rule is a blank to fill in, unless it spans the line (a separator) or has no width (a strut).
_RULE_RE = re.compile(r'\\rule(?:\[[^\]]*\])?\{([^{}]*)\}\{[^{}]*\}')


def _rule(m: re.Match) -> str:
    return '' if re.search(r'width|^\s*0(?:\.0*)?(?:pt|em|ex|cm|mm)?\s*$', m.group(1)) else '____'


def _inline_code(code: str) -> str:
    "``code`` as a markdown code span: in more backticks than any run inside it holds."
    tick = '`' * (max([0, *map(len, re.findall(r'`+', code))]) + 1)
    pad = ' ' if code.startswith('`') or code.endswith('`') else ''
    return f'{tick}{pad}{code}{pad}{tick}'


def clean_latex(text: str) -> str:
    """Clean LaTeX artifacts from text for card display."""
    # Handle tikzpicture environments first (render to embedded images)
    if has_tikzpicture(text):
        text = extract_and_render_tikz(text)

    # Listings and ``\verb|..|`` are literal text: held aside before any pass can read them
    # as LaTeX (``\verb|\ldots|`` is seven characters, not an ellipsis; their % is no
    # comment). A listing comes back as a fenced block at the end and a ``\verb`` as inline
    # code, after the last pass that strips commands. Comments go in the same scan.
    _listings: list[str] = []
    _verbs: list[re.Match] = []

    def _hold_literal(m: re.Match) -> str:
        if m.group('comment'):
            return ''
        if m.group('env'):
            _listings.append(_listing_fence(m))
            return f'\n\n\x01LISTING{len(_listings) - 1}\x02\n\n'
        if m.group('delim'):
            _verbs.append(m)
            return f'\x01VERB{len(_verbs) - 1}\x02'
        return m.group(0)

    text = _LITERAL_RE.sub(_hold_literal, text)

    # Protect escaped \% through the pipeline (restored near the end).
    text = text.replace(r'\%', '\x01PERCENT\x02')

    # NB: \% stays protected as the \x01PERCENT\x02 sentinel THROUGH math-region
    # protection below; it is restored context-aware near the end of this function
    # (bare ``%`` in prose, ``\%`` inside math) so a percentage written inside
    # ``$...$`` is not flattened into a MathJax line comment.

    # === LaTeX-literal escape protection ==================================
    # Protect source escapes that would otherwise be destroyed downstream:
    #   \&                -> table-cell regex at the bottom rewrites bare `&`
    #                        to ` | ` and leaves an orphan backslash.
    #   \{ / \}           -> literal braces confuse the `[^{}]*` brace-counting
    #                        regex used by \texttt / \textbf / \emph cleanup,
    #                        so \texttt{\{x\}} leaves unmatched braces.
    #   \textbackslash    -> intended to render as a literal backslash `\` in
    #                        running text (e.g. "\n" escape in prompt templates).
    #   \# \_             -> symmetrical to \& for `#` and `_`.
    # Control-byte sentinels are guaranteed not to appear in user content. The opener and
    # closer differ, so adjacent sentinels (``\_HASH\_``) cannot pair up with each other.
    # Restoration runs after the full pipeline, just before the final strip.
    # Order matters: \textbackslash first (so its \ cannot be eaten by other
    # escape patches), then the punctuation escapes.
    # LaTeX command-name tokenization swallows one space after the command,
    # so `\textbackslash n` renders as `\n` (not `\ n`). Consume the optional
    # trailing `{}` or a single whitespace char to match LaTeX's behavior.
    text = _TEXT_SYMBOL_RE.sub(_text_symbol, text)
    text = text.replace(r'\&', '\x01AMP\x02')
    text = text.replace(r'\#', '\x01HASH\x02')
    text = text.replace(r'\_', '\x01USCORE\x02')
    text = text.replace(r'\{', '\x01LBRACE\x02')
    text = text.replace(r'\}', '\x01RBRACE\x02')
    # Protect escaped currency \$ BEFORE math-region protection (below) so it
    # cannot participate in $...$ / $$...$$ delimiter matching. The book idiom
    # ``\$$48$K`` (literal \$, then $48$ math, then K) otherwise forms a stray
    # ``$$`` digraph that mis-pairs the display/inline passes and leaks a
    # ``__MATH_REGION__`` placeholder. Restored context-aware near the end (bare
    # ``$`` in prose, ``\$`` inside math).
    text = text.replace(r'\$', '\x01DOLLAR\x02')

    # Sub-goal labels: \substep{label}{content} → **Step N: label**\ncontent
    # Must happen before general brace stripping
    text = _expand_substeps(text)

    # ════════════════════════════════════════════════════════════════════════
    # MATH PRESERVATION PIPELINE  (Stages A → B → C)
    #
    # Anki 2.1.54+ renders LaTeX via MathJax when delimiters ``\(...\)`` or
    # ``\[...\]`` are present. Downstream ``yaml_to_apkg.py`` converts
    # ``$...$`` → ``\(...\)`` and ``$$...$$`` → ``\[...\]`` at export time,
    # but only if the dollars survive cleanup. These three stages make sure
    # math markup reaches the YAML intact. Must run BEFORE the destructive
    # section that rewrites ``\\``, ``\frac``, ``\text``, etc.
    # ════════════════════════════════════════════════════════════════════════

    # Stage A — Expand transformer-extensions.sty macros to native LaTeX,
    # and strip cross-reference markup that survives MathJax rendering as
    # noise (``\label``, ``\autocite``, ``\footnote`` inside math environments).
    # Keeping the LaTeX form (rather than Unicode) means MathJax renders
    # them correctly inside math regions without a preamble definition.
    # Safe globally: these names do not collide with standard LaTeX.
    text = re.sub(r'\\label\{[^}]*\}', '', text)
    text = re.sub(r'\\autocite\{[^}]*\}', '', text)
    text = re.sub(r'\\reals\b', r'\\mathbb{R}', text)
    text = re.sub(r'\\vocab\b', r'\\mathcal{V}', text)
    text = re.sub(r'\\dmodel\b', r'd_{\\text{model}}', text)
    text = re.sub(r'\\dff\b', r'd_{\\text{ff}}', text)
    text = re.sub(r'\\dk\b', 'd_k', text)
    text = re.sub(r'\\dv\b', 'd_v', text)
    text = re.sub(r'\\nheads\b', 'h', text)
    text = re.sub(r'\\PE\b', r'\\operatorname{PE}', text)
    text = re.sub(r'\\softmax\b', r'\\operatorname{softmax}', text)
    text = re.sub(r'\\attn\b', r'\\operatorname{Attn}', text)
    text = re.sub(r'\\MHA\b', r'\\operatorname{MHA}', text)
    text = re.sub(r'\\FFN\b', r'\\operatorname{FFN}', text)
    text = re.sub(r'\\LN\b', r'\\operatorname{LN}', text)
    text = re.sub(r'\\Concat\b', r'\\operatorname{Concat}', text)
    text = re.sub(r'\\Var\b', r'\\operatorname{Var}', text)
    text = re.sub(r'\\Cov\b', r'\\operatorname{Cov}', text)
    text = re.sub(r'\\diag\b', r'\\operatorname{diag}', text)
    text = re.sub(r'\\rank\b', r'\\operatorname{rank}', text)
    # \top and \ell are standard LaTeX — MathJax renders them natively.

    # Stage B — Convert display-math environments to ``\[...\]`` so MathJax
    # renders them as display math. ``align`` is wrapped in ``aligned`` which
    # is the MathJax-compatible alignment environment.
    text = re.sub(
        r'\\begin\{equation\*?\}(.*?)\\end\{equation\*?\}',
        r'\\[\1\\]', text, flags=re.DOTALL
    )
    text = re.sub(
        r'\\begin\{align\*?\}(.*?)\\end\{align\*?\}',
        r'\\[\\begin{aligned}\1\\end{aligned}\\]', text, flags=re.DOTALL
    )
    text = re.sub(
        r'\\begin\{gather\*?\}(.*?)\\end\{gather\*?\}',
        r'\\[\\begin{gathered}\1\\end{gathered}\\]', text, flags=re.DOTALL
    )

    # Stage C — Protect math regions from the downstream destructive cleanup.
    # Any ``\[...\]``, ``$$...$$``, or ``$...$`` becomes a placeholder token
    # that survives the rest of ``clean_latex`` unchanged, then gets restored
    # at the end of the function.
    _math_regions: list[str] = []

    def _preserve_math(m: re.Match) -> str:
        _math_regions.append(m.group(0))
        # ``\noindent$x$``: the placeholder starts with a word character, so without a
        # space the macro before it would no longer end where TeX ends it.
        glue = ' ' if re.search(r'\\[a-zA-Z]+$', m.string[max(0, m.start() - 40):m.start()]) else ''
        return f'{glue}__MATH_REGION_{len(_math_regions) - 1}__'

    # ``$\sim$$50$`` is two formulas that touch, not a display: read as one, or the ``$$`` pairs
    # with the next such pair and the words between them become a formula.
    touching = re.compile(r'(?<![\$\\])\$([^$\n]+)\$\$(?=\S)([^$\n]+)\$(?!\$)')
    while (joined := touching.sub(r'$\1 \2$', text)) != text:
        text = joined
    text = re.sub(r'\\\[.+?\\\]', _preserve_math, text, flags=re.DOTALL)
    # ``\(..\)`` is inline math as much as ``$..$``: unprotected, ``\(\to\)`` came out as ``\( \)``.
    text = re.sub(r'(?<!\\)\\\(.+?\\\)', _preserve_math, text, flags=re.DOTALL)
    text = re.sub(r'\$\$.+?\$\$', _preserve_math, text, flags=re.DOTALL)
    # Inline: single ``$...$`` not adjacent to another ``$`` or preceded by
    # backslash (which would be escaped currency). Multi-line inline math
    # is common in source LaTeX (e.g. ``$\mathbf{M}_k = \diag(...)...$``
    # broken across lines), so newlines are allowed inside. Non-greedy
    # matching terminates at the nearest closing ``$``.
    # CL-EXTRACT-001: allow ``\$`` in math content (escaped currency) and
    # require closing ``$`` to NOT be preceded by ``\`` — without this, a
    # math expression like ``$X = \$0.01 = \$331.50$`` closes early on the
    # first ``\$`` and the trailing real ``$`` becomes a phantom opener that
    # consumes text through the next ``$`` later in the file (including
    # ``\end{itemize}`` tokens that should have been stripped).
    text = re.sub(
        r'(?<![\$\\])\$(?!\$)((?:\\\$|[^$])+?)(?<!\\)\$(?!\$)',
        _preserve_math, text, flags=re.DOTALL
    )

    text = _RULE_RE.sub(_rule, text)   # after math: ``____`` in a formula is a subscript error
    text = _NO_OUTPUT_RE.sub('', text)
    text = _hold_code_ligatures(text)

    # Thousands separator, before any command is unwrapped: ``\textbf{5{,}760}``
    # would otherwise lose its closing brace's partner. (Math keeps its ``{,}``.)
    text = text.replace('{,}', ',')

    # Cross-references (before ``~``/dash rewriting so ranges and ties are visible).
    text = re.sub(r'~(?=\\(?:[Cc]ref|autoref|eqref|nameref|pageref|ref|S)\b)', ' ', text)
    text = re.sub(r'\\hyperref\[[^\]]*\]\{([^{}]*)\}', r'\1', text)
    text = re.sub(r'~(?=\(\s*\\(?:[Cc]ref|autoref|eqref|ref)\b)', ' ', text)
    text = _XREF_WORD_PAREN_RE.sub(_xref_word_paren, text)
    while (joined := _XREF_NEXT_PAREN_RE.sub(_xref_next_paren, text)) != text:   # "Eqs. (1)--(2)"
        text = joined
    text = _XREF_PAREN_RE.sub(_xref_paren, text)
    text = _XREF_SEQ_RE.sub(_expand_xref_seq, text)

    # Common LaTeX artifacts
    text = text.replace('``', '"').replace("''", '"')
    text = re.sub(r"(?<![`\w])`(?=\S)([^`\n]{1,80}?)'(?!\w)", r"'\1'", text)
    text = re.sub(r'---', '—', text)
    text = re.sub(r'--', '–', text)
    text = re.sub(r'~', ' ', text)
    text = re.sub(r'\\\\', ' ', text)
    # LaTeX spacing primitives that render as (adjusted) space in text mode.
    # Common case: `vs.\ 2020` (non-sentence-ending space) — collapses to `vs. 2020`.
    # Also `\,` (thin), `\;` (thick), `\!` (negative thin).
    # Trailing tab / newline also counts as a swallowed inter-word space.
    text = re.sub(r'\\[ ,;\t\n]', ' ', text)
    text = re.sub(r'\\!', '', text)

    # (escaped currency ``\$`` was already protected as the \x01DOLLAR\x02
    # sentinel above, BEFORE math-region protection — see the escape block.)

    # Math commands - convert before handling dollar signs
    # Text in math mode: \text{...} → just the text
    for _ in range(3):
        text = re.sub(r'\\text\{([^{}]*)\}', r'\1', text)
    # Fractions: \frac{a}{b} → a/b (multiple passes for nested)
    for _ in range(5):  # More passes for deeply nested
        text = re.sub(r'\\frac\{([^{}]*)\}\{([^{}]*)\}', r'(\1)/(\2)', text)
    # Accents over letters: \bar{x} → x̄, \hat{x} → x̂
    text = re.sub(r'\\bar\{([^{}]*)\}', r'\1̄', text)
    text = re.sub(r'\\hat\{([^{}]*)\}', r'\1̂', text)
    text = re.sub(r'\\tilde\{([^{}]*)\}', r'\1̃', text)
    text = re.sub(r'\\vec\{([^{}]*)\}', r'\1⃗', text)
    text = re.sub(r'\\dot\{([^{}]*)\}', r'\1̇', text)
    # Subscript/superscript: x_n → x_n, x^2 → x²
    text = re.sub(r'\^2\b', '²', text)
    text = re.sub(r'\^3\b', '³', text)
    text = re.sub(r'\\sqrt\{([^{}]*)\}', r'√(\1)', text)
    text = re.sub(r'\\sum\b', 'Σ', text)
    text = re.sub(r'\\prod\b', 'Π', text)
    text = re.sub(r'\\int\b', '∫', text)
    # Table multicolumn - just extract the content (3rd arg)
    text = re.sub(r'\\multicolumn\{[^}]*\}\{[^}]*\}\{([^{}]*)\}', r'\1', text)

    # Math symbols - convert inline math to Unicode
    text = re.sub(r'\$\\times\$', '×', text)
    text = re.sub(r'\$\\cdot\$', '·', text)
    text = re.sub(r'\$\\rightarrow\$', '→', text)
    text = re.sub(r'\$\\leftarrow\$', '←', text)
    text = re.sub(r'\$\\Rightarrow\$', '⇒', text)
    text = re.sub(r'\$\\Leftarrow\$', '⇐', text)
    text = re.sub(r'\$\\leftrightarrow\$', '↔', text)
    text = re.sub(r'\$\\geq\$', '≥', text)
    text = re.sub(r'\$\\leq\$', '≤', text)
    text = re.sub(r'\$\\neq\$', '≠', text)
    text = re.sub(r'\$\\approx\$', '≈', text)
    text = re.sub(r'\$\\pm\$', '±', text)
    text = re.sub(r'\$\\infty\$', '∞', text)
    text = re.sub(r'\$\\alpha\$', 'α', text)
    text = re.sub(r'\$\\beta\$', 'β', text)
    text = re.sub(r'\$\\gamma\$', 'γ', text)
    text = re.sub(r'\$\\delta\$', 'δ', text)
    text = re.sub(r'\$\\epsilon\$', 'ε', text)
    text = re.sub(r'\$\\sigma\$', 'σ', text)
    text = re.sub(r'\$\\mu\$', 'μ', text)
    text = re.sub(r'\$\\rho\$', 'ρ', text)
    text = re.sub(r'\$\\theta\$', 'θ', text)
    text = re.sub(r'\$\\lambda\$', 'λ', text)
    text = re.sub(r'\$\\pi\$', 'π', text)
    # Also handle without dollar signs (for commands inside math mode)
    text = re.sub(r'\\times\b', '×', text)
    text = re.sub(r'\\cdot\b', '·', text)
    text = re.sub(r'\\rightarrow\b', '→', text)
    text = re.sub(r'\\leftarrow\b', '←', text)
    text = re.sub(r'\\Rightarrow\b', '⇒', text)
    text = re.sub(r'\\Leftarrow\b', '⇐', text)
    text = re.sub(r'\\leftrightarrow\b', '↔', text)
    text = re.sub(r'\\geq\b', '≥', text)
    text = re.sub(r'\\leq\b', '≤', text)
    text = re.sub(r'\\neq\b', '≠', text)
    text = re.sub(r'\\approx\b', '≈', text)
    text = re.sub(r'\\pm\b', '±', text)
    text = re.sub(r'\\infty\b', '∞', text)
    text = re.sub(r'\\alpha\b', 'α', text)
    text = re.sub(r'\\beta\b', 'β', text)
    text = re.sub(r'\\gamma\b', 'γ', text)
    text = re.sub(r'\\delta\b', 'δ', text)
    text = re.sub(r'\\epsilon\b', 'ε', text)
    text = re.sub(r'\\sigma\b', 'σ', text)
    text = re.sub(r'\\mu\b', 'μ', text)
    text = re.sub(r'\\rho\b', 'ρ', text)
    text = re.sub(r'\\theta\b', 'θ', text)
    text = re.sub(r'\\lambda\b', 'λ', text)
    text = re.sub(r'\\pi\b', 'π', text)

    # Handle simple inline math (just remove dollar signs for simple expressions)
    text = re.sub(r'\$([^$\\]+)\$', r'\1', text)
    # Remove remaining dollar signs from math mode
    text = re.sub(r'\$', '', text)

    # (currency \x01DOLLAR\x02 is restored context-aware near the end, together
    # with the \x01PERCENT\x02 sentinel.)

    def _texttt_replace(content: str) -> str:
        r"""``\texttt{}`` content as inline code when a later pass or the deck converter
        would read its characters as markup (``<``, ``|``, a backslash, ``--``, ``''``).
        Otherwise unwrapped to plain text."""
        # The content is still LaTeX: its ``\ldots`` is an ellipsis (a ``\verb``'s is not).
        content = re.sub(r'\\(?:ldots|dots|textellipsis)(?![A-Za-z])(?:\{\})?', '…', content)
        markup = any(c in content for c in "<>|&") or re.search('\x01(?:HYPHEN|APOS|BACKSLASH|AMP|TILDE)\x02', content)
        if markup and not re.search('`|__MATH_REGION_|\x01VERB', content):
            content = re.sub(r'\\(?:hspace\*?\{[^{}]*\}|q?quad(?![A-Za-z]))', ' ', content)
            content = content.replace('\x01DOLLAR\x02', '\x01CODEDOLLAR\x02')   # nothing is escaped inside code
            return '`' + re.sub(r'\s*\n\s*', ' ', content).strip() + '`'
        # ``COPY . .`` and ``pip install -e .``: a space before punctuation is part of the
        # code, not the residue of a stripped citation (see _PUNCT_END).
        return re.sub(r' (?=[.,;:!?])', '\x01CODESPACE\x02', content)

    # Remove formatting commands (keep content)
    text = _unwrap_formatting(text, _texttt_replace)

    # Clean up unclosed/orphan LaTeX commands
    text = re.sub(r'\\textbf\{', '', text)
    text = re.sub(r'\\textit\{', '', text)
    text = re.sub(r'\\emph\{', '', text)

    # Lists - convert to simple format. Optional argument (e.g.
    # ``\begin{itemize}[noitemsep]``) is consumed by the trailing ``(?:\[[^\]]*\])?``
    # so it does not leak into rendered text.
    text = re.sub(r'\\begin\{itemize\}(?:\[[^\]]*\])?', '', text)
    text = re.sub(r'\\end\{itemize\}', '', text)
    text = re.sub(r'\\begin\{enumerate\}(?:\[[^\]]*\])?', '', text)
    text = re.sub(r'\\end\{enumerate\}', '', text)
    # ``\item[Label]`` first: the plain ``\item`` rewrite would strand the bracket.
    text = re.sub(r'\\item\s*\[\s*\]\s*', r'\n- ', text)
    text = re.sub(r'\\item\s*\[((?:[^\[\]]|\[[^\[\]]*\])+)\]\s*', r'\n- **\1** ', text)
    text = re.sub(r'\\item\s*', '\n- ', text)

    # Code-like environments: wrap content in fenced code blocks so that
    # downstream HTML-escape passes don't mangle ``<``/``>`` (e.g. Cypher
    # relationship syntax, Python type hints).
    for env, lang in (('verbatim', ''), ('pycode', 'python')):
        text = re.sub(
            rf'\\begin\{{{env}\}}(?:\[[^\]]*\])?(?:\{{[^{{}}]*\}})?(.*?)\\end\{{{env}\}}',
            lambda m, _lang=lang: f'\n```{_lang}\n{m.group(1).strip()}\n```\n',
            text, flags=re.DOTALL,
        )

    # Table markup with arguments. The column specification nests braces
    # (``{@{}lp{3cm}X@{}}``), so it is matched, not guessed at.
    text = _strip_command_args(text, r'\\begin\{(?:tabularx|tabulary|tabular\*)\}(?:\[[^\]]*\])?', 2)
    text = _strip_command_args(text, r'\\begin\{(?:tabular|longtable|array)\}(?:\[[^\]]*\])?', 1)
    text = re.sub(r'\\end\{(?:tabular[xy*]?|longtable|array)\}', '', text)
    text = _strip_command_args(text, r'\\(?:multicolumn|multirow)\*?', 2, keep_last=True)
    text = _strip_command_args(text, r'\\(?:setlength|addtolength|renewcommand)(?:\[[^\]]*\])?', 2)
    text = re.sub(r'\\cmidrule(?:\[[^\]]*\])?(?:\([^)]*\))?\{[^{}]*\}|\\cline\{[^{}]*\}|\\addlinespace(?:\[[^\]]*\])?', '', text)

    # Layout / formatting environments that carry no semantic weight in card
    # output. Without explicit handling, the extractor only strips the leading
    # ``\\begin{`` and trailing ``}``, leaving the bare environment name as
    # text (``sloppyparMATCH (n)-[:REL]->...sloppypar``). Strip the wrappers
    # entirely so contents flow through unchanged.
    for env in (
        'sloppypar', 'quote', 'quotation',
        'flushleft', 'flushright', 'center', 'compacttable',
    ):
        text = re.sub(rf'\\begin\{{{env}\}}(?:\[[^\]]*\])?(?:\{{[^{{}}]*\}})?', '', text)
        text = re.sub(rf'\\end\{{{env}\}}', '', text)

    # Description lists - convert [term:] description to **term:** description
    text = re.sub(r'\\begin\{description\}(?:\[[^\]]*\])?', '', text)
    text = re.sub(r'\\end\{description\}', '', text)
    # Handle - [Label:] Description format (alternative syntax)
    text = re.sub(r'-\s*\[([^\]]+):\]\s*', r'\n**\1:** ', text)

    # Remove other common LaTeX commands
    text = re.sub(r'\\label\{[^}]*\}', '', text)
    # \ref{} and friends were expanded earlier (_expand_xref_seq)
    # Citations. \textcite is part of the sentence ("proposed by \textcite{x}"),
    # so render an author+year key as "Surname (Year)"; other keys are dropped.
    # Every other variant (\cite, \parencite, \autocite, \footcite, optional
    # [pre][post] notes) is removed with its leading ~ or space. Before this,
    # \parencite fell through to the generic command strip and left the raw
    # bibkey on the card.
    text = re.sub(
        r'[ \t~]*\\[Tt]extcite\*?(?:\[[^\]]*\]){0,2}\{([^}]*)\}',
        _textcite_short, text,
    )
    # "et al.~\cite{x}." must not end in two full stops.
    text = re.sub(r'(?<=\.)[ \t~]*' + _CITE + r'\.(?!\.)', '', text)
    text = re.sub(r'[ \t~]*' + _CITE, '', text)
    text = re.sub(r'\\footnote\{[^}]*\}', '', text)

    # STAR story framework commands - convert to formatted headers
    text = re.sub(r'\\situation\{([^}]*)\}', r'\n\n**Situation:**\n\1', text)
    text = re.sub(r'\\task\{([^}]*)\}', r'\n\n**Task:**\n\1', text)
    text = re.sub(r'\\action\{([^}]*)\}', r'\n\n**Action:**\n\1', text)
    text = re.sub(r'\\result\{([^}]*)\}', r'\n\n**Result:**\n\1', text)
    text = re.sub(r'\\youredge\{([^}]*)\}', r'\n\n**Your Edge:**\n\1', text)

    # Code blocks (minted) - preserve code content with markdown formatting
    # Preserve language tag: \begin{minted}{python} → ```python
    text = re.sub(r'\\begin\{minted\}\{([^}]*)\}', r'\n```\1\n', text)
    text = re.sub(r'\\begin\{minted\}\[[^\]]*\]\{([^}]*)\}', r'\n```\1\n', text)
    text = re.sub(r'\\end\{minted\}', '\n```\n', text)

    # lstlisting environment - normalize to markdown code fences
    # Extract language from [language=Python] option if present
    text = re.sub(r'\\begin\{lstlisting\}\[language=(\w+)[^\]]*\]', lambda m: f'\n```{m.group(1).lower()}\n', text)
    text = re.sub(r'\\begin\{lstlisting\}(?:\[[^\]]*\])?', '\n```\n', text)  # fallback without language
    text = re.sub(r'\\end\{lstlisting\}', '\n```\n', text)

    # === PROTECT CODE BLOCKS FROM WHITESPACE NORMALIZATION ===
    # Pattern proven in generate_anki.py:666-680 — extract code regions before
    # cleanup, restore after. Without this, re.sub(r'[ \t]+', ' ', text) at line
    # ~682 collapses Python indentation to single spaces.
    _code_regions: list[str] = []

    def _preserve_code(match: re.Match) -> str:
        _code_regions.append(match.group(0))
        return f'__CODE_BLOCK_{len(_code_regions) - 1}__'

    # Protect both fenced (``` ... ```) and inline (`code`) regions so that
    # downstream regex passes (math-mode dollar removal, ``<``→``&lt;``
    # escaping, brace cleanup) leave them intact. Without inline-backtick
    # protection, Cypher relationship syntax ``(c)<-[:REL]-(p)`` gets the
    # ``<-`` HTML-escaped to ``&lt;-`` even when wrapped in backticks.
    text = re.sub(
        r'(?:```[a-zA-Z]*\n.*?\n```|`[^`]+?`)',
        _preserve_code, text, flags=re.DOTALL,
    )

    # Text symbols that the generic command strip would delete. After code is held
    # aside: in a listing, ``\S+`` is a regular expression and ``\dots`` is source text.
    text = re.sub(r'\\(?:ldots|dots|textellipsis)(?![A-Za-z])(?:\{\})?', '…', text)
    text = re.sub(r'\\S(?![A-Za-z])(?:\{\}|[ ~]?)', '§', text)

    # Tables - convert simple tabular to readable format
    text = re.sub(r'\\begin\{table\}(\[[^\]]*\])?', '\n', text)  # table with optional placement
    text = re.sub(r'\\end\{table\}', '\n', text)
    # Handle tabular - match entire line containing \begin{tabular} to avoid partial matches
    text = re.sub(r'\\begin\{tabular\}[^\n]*', '\n', text)
    text = re.sub(r'\\end\{tabular\}', '\n', text)
    text = re.sub(r'\\begin\{tabularx\}[^\n]*', '\n', text)
    text = re.sub(r'\\end\{tabularx\}', '\n', text)
    text = re.sub(r'\\begin\{figure\}(\[[^\]]*\])?', '\n', text)  # figure with optional placement
    text = re.sub(r'\\end\{figure\}', '\n', text)
    text = re.sub(r'\\caption\{[^}]*\}', '', text)  # Remove captions
    text = re.sub(r'\\hline', '', text)
    text = re.sub(r'\\toprule', '', text)
    text = re.sub(r'\\midrule', '', text)
    text = re.sub(r'\\bottomrule', '', text)
    text = re.sub(r'@\{[^}]*\}', '', text)  # Remove @ column specifiers
    text = re.sub(r'&', ' | ', text)  # Table cell separator

    # Math environments - remove but keep content
    text = re.sub(r'\\begin\{equation\*?\}', '\n', text)
    text = re.sub(r'\\end\{equation\*?\}', '\n', text)
    text = re.sub(r'\\begin\{align\*?\}', '\n', text)
    text = re.sub(r'\\end\{align\*?\}', '\n', text)
    text = re.sub(r'\\begin\{gather\*?\}', '\n', text)
    text = re.sub(r'\\end\{gather\*?\}', '\n', text)
    text = re.sub(r'\\\[', '\n', text)  # Display math start
    text = re.sub(r'\\\]', '\n', text)  # Display math end

    # Other common environments
    text = re.sub(r'\\begin\{quote\}', '\n', text)
    text = re.sub(r'\\end\{quote\}', '\n', text)
    text = re.sub(r'\\begin\{center\}', '\n', text)
    text = re.sub(r'\\end\{center\}', '\n', text)
    text = re.sub(r'\\begin\{flushleft\}', '\n', text)
    text = re.sub(r'\\end\{flushleft\}', '\n', text)
    text = re.sub(r'\\begin\{flushright\}', '\n', text)
    text = re.sub(r'\\end\{flushright\}', '\n', text)

    # Additional LaTeX commands cleanup
    text = re.sub(r'\\par\b', '\n\n', text)
    text = re.sub(r'\\noindent\b', '', text)
    text = re.sub(r'\\hspace\*?\{[^}]*\}', ' ', text)
    text = re.sub(r'\\vspace\*?\{[^}]*\}', '\n', text)
    text = re.sub(r'\\medskip', '\n', text)
    text = re.sub(r'\\bigskip', '\n', text)
    text = re.sub(r'\\smallskip', '\n', text)
    text = re.sub(r'\\newline', '\n', text)
    text = re.sub(r'\\centering', '', text)

    # Clean up any remaining simple LaTeX commands (single backslash word)
    # Be careful not to remove content - only commands with no arguments
    text = re.sub(r'\\[a-z]+\b(?!\{)', ' ', text)

    # An environment nothing above knows: its name is not text
    text = re.sub(r'\\(?:begin|end)\{[A-Za-z]+\*?\}(?:\[[^\]]*\])?', '', text)

    # Final aggressive cleanup for remaining LaTeX with arguments
    # This handles nested braces by matching outer braces repeatedly
    for _ in range(5):
        # Remove \command{simple content} patterns
        text = re.sub(r'\\[a-zA-Z]+\{([^{}]*)\}', r'\1', text)
    # Remove empty braces or braces with just whitespace
    text = re.sub(r'\{\s*\}', '', text)
    # Clean up orphan table column specs like {lccc} or {|l|c|r|}
    text = re.sub(r'\{[lcr|@p\d\.\{\}\\]*\}', '', text)
    # Handle LaTeX thousand separator {,}
    text = re.sub(r'\{,\}', ',', text)
    # Last resort: remove any remaining \command{ patterns (incomplete/malformed)
    text = re.sub(r'\\[a-zA-Z]+\{', '', text)

    # Preserve paragraph breaks (double newlines) but normalize other whitespace
    # First, mark paragraph breaks
    text = re.sub(r'\n\s*\n', '\n\n', text)
    # Then normalize other whitespace
    text = re.sub(r'[ \t]+', ' ', text)
    # Clean up excessive newlines
    text = re.sub(r'\n{3,}', '\n\n', text)

    # Clean up artifacts left when citations / footnotes were stripped:
    # leading whitespace before terminal punctuation (e.g., ``task .`` → ``task.``)
    # "et al.~\cite{x}." leaves two full stops; a spaced ellipsis (". . .") is left alone.
    text = re.sub(r'(?<!\. )\. +\.(?! *\.)' + _PUNCT_END, '.', text)
    text = re.sub(r' +([.,;:!?])' + _PUNCT_END, r'\1', text)
    # Period stranded on its own line after a stripped citation
    text = re.sub(r'\n\s*([.,;:!?])' + _PUNCT_END, r'\1', text)

    # Escape bare < / > that originate from math subscripts (e.g. ``x_{<t}``).
    # Anki renders card bodies as HTML, so ``<t}`` is misparsed as an opening
    # tag. We only escape the math-artifact patterns — not well-formed HTML
    # tags that may have been intentionally emitted by upstream converters.
    # Pattern: ``<`` followed by a letter + closing brace (definitely math),
    # or ``<`` followed by a space / digit / math operator (also math).
    text = re.sub(r'<(?=[a-zA-Z]\})', '&lt;', text)       # x_{<t}, x_{<s} etc.
    text = re.sub(r'<(?=[\s0-9=+\-*/])', '&lt;', text)    # <= 5, < 0 etc.
    text = re.sub(r'(?<=[a-zA-Z0-9])\s*>(?=\s*[,.\])}])', '&gt;', text)  # n> ,

    # === RESTORE PROTECTED CODE BLOCKS ===
    for i, fence in enumerate(_listings):
        text = text.replace(f'\x01LISTING{i}\x02', fence)
    for i, verb in enumerate(_verbs):
        text = text.replace(f'\x01VERB{i}\x02', _inline_code(verb.group('content')))
    for i, region in enumerate(_code_regions):
        text = text.replace(f'__CODE_BLOCK_{i}__', region)

    # === RESTORE ESCAPED %/$ : bare in prose, escaped (``\%`` / ``\$``) in math ===
    # The \x01PERCENT\x02 / \x01DOLLAR\x02 sentinels protected ``\%`` / ``\$`` through
    # the whole pipeline (including math-region capture). HTML prose wants a literal
    # ``%`` / ``$``; MathJax wants ``\%`` / ``\$`` (a bare ``%`` is a comment, a bare
    # ``$`` a delimiter). The main text still hides math behind __MATH_REGION__
    # placeholders, so this de-escapes ONLY prose; each math region is de-escaped to
    # the backslash form when it is restored just below.
    # Currency stays escaped (\$) in the YAML: the deck converter pairs bare $ as
    # math delimiters, so a bare currency $ turned prose into math on the card.
    # convert_latex_to_anki renders an escaped \$ outside math as a literal $.
    text = text.replace('\x01PERCENT\x02', '%').replace('\x01DOLLAR\x02', r'\$').replace('\x01CODESPACE\x02', ' ')
    text = text.replace('\x01CODEDOLLAR\x02', '$')
    text = text.replace('\x01TILDE\x02', '~').replace('\x01HYPHEN\x02', '-').replace('\x01APOS\x02', "'")

    # === RESTORE PROTECTED MATH REGIONS ===
    # Math stays as ``$...$`` / ``$$...$$`` / ``\[...\]`` in the YAML so
    # yaml_to_apkg.py can apply its MathJax delimiter conversion at export.
    for i, region in reversed(list(enumerate(_math_regions))):   # a region can hold an earlier one
        # Escapes stay escaped in math: a bare ``{`` is an invisible group, a bare
        # ``_`` a subscript, ``&`` a column break and ``#`` an error. (The deck
        # converter de-escapes the arguments of \text and \texttt.)
        for sentinel, escape in (('PERCENT', r'\%'), ('DOLLAR', r'\$'), ('LBRACE', r'\{'), ('RBRACE', r'\}'),
                                 ('USCORE', r'\_'), ('HASH', r'\#'), ('AMP', r'\&')):
            region = region.replace(f'\x01{sentinel}\x02', escape)
        region = region.replace('\x01TILDE\x02', '~').replace('\x01BACKSLASH\x02', r'\backslash ')
        region = re.sub('\x01VERB(\\d+)\x02', lambda v: _verbs[int(v.group(1))].group(0), region)
        region = re.sub('\x01LISTING(\\d+)\x02', lambda v: _listings[int(v.group(1))], region)
        # ``\text{`yes'}``: a backtick in a formula is an opening quote, and the deck reads it as code.
        if '```' not in region:
            region = re.sub(r'\\(?:text\w*|mbox)\{[^{}]*\}', lambda t: re.sub("``|''", '"', t.group(0)), region)
            region = region.replace('`', "'")
        text = text.replace(f'__MATH_REGION_{i}__', region)

    # === RESTORE LATEX-LITERAL ESCAPE SENTINELS ===
    # Paired with the protection block near the top of this function.
    text = text.replace('\x01BACKSLASH\x02', '\\')
    text = text.replace('\x01AMP\x02', '&')
    text = text.replace('\x01HASH\x02', '#')
    text = text.replace('\x01USCORE\x02', '_')
    text = text.replace('\x01LBRACE\x02', '{')
    text = text.replace('\x01RBRACE\x02', '}')

    text = text.strip()

    return text


def _title(raw: str) -> str:
    r"""A title as it stands on a card: ``vs.\ Agents`` and ``16\,GB`` are not text. The card's ID
    is made from the title as written, so cleaning the front leaves the ID alone."""
    if not re.search(r"[\\~]|--|``|''", raw):
        return raw
    return ' '.join(clean_latex(raw).split())


def extract_terms(content: str, source_file: str, volume: str, chapter: str, seen_ids: set) -> list[dict[str, Any]]:
    """Extract term definitions from LaTeX content.

    Supports both legacy and new format:
    - \\term{name}{definition}           - backward compatible
    - \\term[LOS]{name}{definition}      - with LOS reference for traceability
    """
    cards = []
    # Match \term[optional-LOS]{name}{ up to the definition's opening brace, then
    # BALANCE-match the definition body. The old single-regex form allowed only ONE
    # level of brace nesting in the definition, so a term whose definition held
    # 2-deep math braces (e.g. ``\varepsilon_{\mathrm{uncond}}``) failed to match
    # and was SILENTLY dropped (no warning, no ID collision). _extract_balanced_braces
    # handles arbitrary depth.
    # The name is balance-matched too: ``\term{\texttt{df.groupby}}{..}`` and
    # ``\term{Cell State ($\mathbf{c}_t$)}{..}`` matched nothing and yielded no card
    # (251 definitions in 27 guides on 2026-11-28).
    header = re.compile(r'\\term(?![A-Za-z])(?:\[([^\]]*)\])?\{')

    for match in header.finditer(content):
        los_id = match.group(1)  # Optional LOS bracket (None if not present)
        name_span = _extract_balanced_braces(content, match.end() - 1)
        if name_span is None:
            continue
        name = content[name_span[0]:name_span[1]].strip()
        opening = re.compile(r'\s*\{').match(content, name_span[1] + 1)
        if not name or opening is None:
            continue
        shown = _title(name)
        if '{' in name:  # formatting around or inside the name; math is kept as written
            shown = name = clean_latex(name)
        if not name:
            continue
        def_open = opening.end() - 1  # index of the '{' opening the definition body
        span = _extract_balanced_braces(content, def_open)
        if span is None:
            print(f"⚠️  \\term '{name}' has unbalanced definition braces — skipped")
            continue
        definition = content[span[0]:span[1]].strip()
        definition = clean_latex(definition)

        card_id = generate_card_id(
            volume=volume,
            chapter=chapter,
            card_type="TERM",
            title=name,
            body=definition,
            los_id=los_id,
            seen_ids=seen_ids
        )

        # Build tags
        tags = ['type:term', f'term:{name.lower().replace(" ", "_")}']
        if los_id:
            # Handle multiple LOS IDs separated by comma
            for single_los in los_id.split(','):
                single_los = single_los.strip()
                if single_los:
                    tags.append(f'los:{single_los.replace(" ", "_")}')

        cards.append({
            'type': 'term',
            'id': card_id,
            'front': f"Define: {shown}",
            'back': keep_full(definition, 400, card_id, 'back'),
            'los_id': los_id.strip() if los_id else None,
            'source': source_file,
            'tags': tags
        })

    return cards


def extract_redflags(content: str, source_file: str, volume: str, chapter: str, seen_ids: set) -> list[dict[str, Any]]:
    r"""Extract common mistakes (red flags) from LaTeX content.

    Supports two-optional-parameter syntax:
    - \begin{redflag}[Title]...\end{redflag}           - backward compatible
    - \begin{redflag}[Title][LOS-ID]...\end{redflag}   - with LOS reference
    """
    cards = []
    # Pattern: \begin{redflag}[title][optional-LOS]...
    # Two optional bracket parameters: Group 1 = title, Group 2 = LOS
    pattern = r'\\begin\{redflag\}(?:\[([^\]]*)\])?(?:\[([^\]]*)\])?(.*?)\\end\{redflag\}'

    for match in re.finditer(pattern, content, re.DOTALL):
        title = match.group(1) or "Common Mistake"
        los_id = match.group(2)  # None if not present
        body = match.group(3).strip()
        body = clean_latex(body)

        card_id = generate_card_id(
            volume=volume,
            chapter=chapter,
            card_type="RF",
            title=title,
            body=body,
            los_id=los_id,
            seen_ids=seen_ids
        )

        # Build tags
        tags = ['type:redflag', 'type:mistake']
        if los_id:
            for single_los in los_id.split(','):
                single_los = single_los.strip()
                if single_los:
                    tags.append(f'los:{single_los.replace(" ", "_")}')

        cards.append({
            'type': 'redflag',
            'id': card_id,
            'front': f"Warning: {_title(title)}",
            'back': keep_full(body, 500, card_id, 'back'),
            'los_id': los_id.strip() if los_id else None,
            'source': source_file,
            'tags': tags
        })

    return cards


DIFFICULTY_SYNONYMS = {
    'foundation': 'foundation', 'easy': 'foundation', 'basic': 'foundation',
    'standard': 'standard', 'moderate': 'standard', 'medium': 'standard', 'intermediate': 'standard', 'core': 'standard',
    'stretch': 'stretch', 'hard': 'stretch', 'advanced': 'stretch', 'challenge': 'stretch',
}
PROBLEM_KINDS = frozenset({'applied', 'conceptual', 'design'})  # what a problem asks for, not how hard it is
_difficulty_warnings: list[str] = []


def parse_difficulty(raw: str | None, where: str) -> tuple[str | None, str | None]:
    """``(difficulty, kind)`` for a problem's third bracket; an unknown value warns (gt#37)."""
    value = (raw or "").strip().lower()
    if not value:
        return None, None
    if value in PROBLEM_KINDS:
        return None, value
    if value not in DIFFICULTY_SYNONYMS:
        _difficulty_warnings.append(f"{where}: unknown difficulty {raw.strip()!r}, dropped")
        return None, None
    return DIFFICULTY_SYNONYMS[value], None


def extract_problems(content: str, source_file: str, volume: str, chapter: str, seen_ids: set) -> list[dict[str, Any]]:
    r"""Extract problems with their solutions.

    Only extracts problems that have an explicit \begin{solution}...\end{solution} block.
    Problems without solutions are skipped (quality over quantity).

    Supports three formats:
    - \begin{problem}[LOS-ID]...\end{problem} - Standard format with LOS reference
    - \begin{problem}[][LOS-ID]...\end{problem} - Two-bracket format (empty title, LOS)
    - \begin{problembox}{Title}...\end{problembox} - Vol 14 format with title

    Special handling for Vol 4 SQL cards with SQL-X.Y LOS format.
    """
    cards = []

    # Pattern 1: \begin{problem}[title][LOS-ID][difficulty][scaffolding]body\end{problem}
    # Supports 1-4 brackets. Group 1-4 = brackets, 5 = body
    problem_pattern = r'\\begin\{problem\}(?:\[([^\]]*)\])?(?:\[([^\]]*)\])?(?:\[([^\]]*)\])?(?:\[([^\]]*)\])?(.*?)\\end\{problem\}'

    # Pattern 2: \begin{problembox}{Title}...\end{problembox} (Vol 14 style)
    problembox_pattern = r'\\begin\{problembox\}\{([^}]*)\}(.*?)\\end\{problembox\}'

    # Find all standard problems
    for match in re.finditer(problem_pattern, content, re.DOTALL):
        # Handle two-bracket vs one-bracket formats
        if match.group(2) is not None:
            # Two+ brackets: [][LOS] or [Title][LOS] - second is LOS
            los_id = match.group(2) or ""
        else:
            # One bracket: [LOS] - first is LOS
            los_id = match.group(1) or ""
        # Third bracket is difficulty (foundation|standard|stretch, or a synonym)
        difficulty, kind = parse_difficulty(match.group(3), f"{source_file}, problem {los_id or '(no LOS)'}")
        # Fourth bracket is scaffolding level (full|partial|none) for WFP tracking
        scaffolding = (match.group(4) or "").strip().lower() or None
        if scaffolding and scaffolding not in ("full", "partial", "none"):
            scaffolding = None
        problem_text = match.group(5).strip()

        # Skip problems without a solution of their own
        problem_text, solution_text = _own_solution(
            problem_text, content[match.end():], 15000, f"{source_file}: {los_id or '(untitled)'}")
        if solution_text is None:
            continue

        # Clean up the text
        problem_clean = clean_latex(problem_text)
        solution_clean = clean_latex(_mark_steps(solution_text))

        # Strip \companytags{} from problem text for ID generation
        problem_for_id = re.sub(r'\\companytags\{[^}]*\}', '', problem_clean)

        # Use unified ID generator with problem content as "title" (for semantic extraction)
        card_id = generate_card_id(
            volume=volume,
            chapter=chapter,
            card_type="PROB",
            title="",  # Force semantic extraction from body
            body=problem_for_id,
            los_id=los_id,
            seen_ids=seen_ids
        )

        # Build tags
        tags = ['type:problem']
        if los_id:
            # Handle multiple LOS IDs separated by comma
            for single_los in los_id.split(','):
                single_los = single_los.strip()
                if single_los:
                    # Replace spaces with underscores for tag validity
                    tags.append(f'los:{single_los.replace(" ", "_")}')

        card = {
            'type': 'problem',
            'id': card_id,
            'front': keep_full(problem_clean, 800, card_id, 'front'),
            'back': keep_full(solution_clean, 8000, card_id, 'back'),
            'los_id': los_id if los_id else None,
            'source': source_file,
            'tags': tags,
        }
        if difficulty:
            card['difficulty'] = difficulty
            tags.append(f'difficulty:{difficulty}')
        if kind:
            tags.append(f'kind:{kind}')
        if scaffolding:
            card['scaffolding_level'] = scaffolding
            tags.append(f'scaffolding:{scaffolding}')
        cards.append(card)

    # Find all problembox entries (Vol 14 style)
    for match in re.finditer(problembox_pattern, content, re.DOTALL):
        title = match.group(1).strip()
        problem_text = match.group(2).strip()

        # Skip problems without a solution of their own
        problem_text, solution_text = _own_solution(
            problem_text, content[match.end():], 15000, f"{source_file}: {title or '(untitled)'}")
        if solution_text is None:
            continue

        # Clean up the text
        problem_clean = clean_latex(problem_text)
        solution_clean = clean_latex(_mark_steps(solution_text))

        # Use unified ID generator with title (problembox has explicit titles)
        card_id = generate_card_id(
            volume=volume,
            chapter=chapter,
            card_type="PROB",
            title=title,
            body=problem_clean,
            los_id=None,
            seen_ids=seen_ids
        )

        # Build tags - use title as tag since no LOS ID
        tags = ['type:problem', f'title:{slugify(title, 30)}']

        cards.append({
            'type': 'problem',
            'id': card_id,
            'front': f"**{_title(title)}**\n\n{keep_full(problem_clean, 750, card_id, 'front')}",
            'back': keep_full(solution_clean, 8000, card_id, 'back'),
            'los_id': None,  # problembox doesn't have LOS ID
            'source': source_file,
            'tags': tags
        })

    return cards


def extract_vignettes(content: str, source_file: str, volume: str, chapter: str, seen_ids: set) -> list[dict[str, Any]]:
    r"""Extract CFA-style case study vignettes.

    Supports two-optional-parameter syntax:
    - \begin{vignette}[Title]...\end{vignette}           - backward compatible
    - \begin{vignette}[Title][LOS-ID]...\end{vignette}   - with LOS reference

    Intelligently splits vignette into:
    - FRONT: Scenario + data (everything before first Question marker)
    - BACK: Questions + Answer Rubric (if solution block follows vignette)
    """
    cards = []

    # Pattern: \begin{vignette}[title][optional-LOS]...
    # Two optional bracket parameters: Group 1 = title, Group 2 = LOS
    pattern = r'\\begin\{vignette\}(?:\[([^\]]*)\])?(?:\[([^\]]*)\])?(.*?)\\end\{vignette\}'

    # Question marker patterns (conservative - only known formats)
    # Order matters: more specific patterns first
    QUESTION_MARKERS = [
        r'(\\textbf\{Question\s*\d*[:\.]?\})',           # Question 1: or Question:
        r'(\\textbf\{Discussion Questions?[:\.]?\})',    # Discussion Questions:
        r'(\\textit\{Questions?[:\.]?\})',                # \textit{Questions:}
    ]

    def split_at_questions(body: str) -> tuple[str, str]:
        """Split vignette body at first question marker.

        Returns:
            (scenario, questions) - scenario is content before marker,
            questions is marker + everything after
        """
        for q_pattern in QUESTION_MARKERS:
            parts = re.split(q_pattern, body, maxsplit=1)
            if len(parts) >= 3:
                scenario = parts[0].strip()
                questions = parts[1] + parts[2]  # marker + rest
                return scenario, questions
        # No marker found - return full body as scenario, empty questions
        return body, ""

    for match in re.finditer(pattern, content, re.DOTALL):
        title = match.group(1) or "Case Study"
        los_id = match.group(2)  # None if not present
        body = match.group(3).strip()

        # Search for solution block following this vignette (within 25000 chars)
        # Window increased from 5000 to handle long case study solutions
        solution_pattern = r'\\begin\{solution\}(.*?)\\end\{solution\}'
        search_window = content[match.end():match.end() + 25000]
        solution_match = re.search(solution_pattern, search_window, re.DOTALL)

        solution = ""
        if solution_match:
            # Only attach a solution that is THIS vignette's own: reject it if any
            # other problem/vignette environment opens between \end{vignette} and
            # the candidate solution. Without this guard a solution-less vignette
            # wrongly adopts the NEXT problem's worked answer as its rubric.
            gap = search_window[:solution_match.start()]
            if not re.search(r'\\begin\{(?:problem|problembox|vignette|drill|exercise|checkpoint)\}', gap):
                solution = clean_latex(solution_match.group(1).strip())
                solution = re.sub(r'^(?:\*\*)?Answer Rubric[.:]?(?:\*\*)?[.:]?\s*', '', solution)   # the heading is ours

        # Split at first question marker for better card structure
        scenario_raw, questions_raw = split_at_questions(body)

        if questions_raw:
            # Has questions: scenario is before, questions after
            scenario = clean_latex(scenario_raw)
            questions = clean_latex(questions_raw)

            front_text = f"Case Study: {_title(title)}\n\n{scenario}"
            back_text = questions
        else:
            # No clear question split, use full body as back
            body_cleaned = clean_latex(body)
            front_text = f"Case Study: {_title(title)}"
            # Vignettes pose their questions as a bare enumerate (no
            # \textbf{Question} marker), so the whole body lands here.
            back_text = body_cleaned

        # Append solution as Answer Rubric if found
        if solution:
            back_text = f"{back_text}\n\n---\n\n**Answer Rubric:**\n{solution}"

        # Use unified ID generator - pass scenario content for semantic extraction
        scenario_for_id = scenario_raw if questions_raw else body
        card_id = generate_card_id(
            volume=volume,
            chapter=chapter,
            card_type="VIG",
            title=title,
            body=scenario_for_id,
            los_id=los_id,
            seen_ids=seen_ids
        )

        # Build tags
        tags = ['type:vignette', 'type:case_study']
        if solution:
            tags.append('has_solution')
        if los_id:
            for single_los in los_id.split(','):
                single_los = single_los.strip()
                if single_los:
                    tags.append(f'los:{single_los.replace(" ", "_")}')

        cards.append({
            'type': 'vignette',
            'id': card_id,
            'front': front_text,
            'back': keep_full(back_text, 8000, card_id, 'back'),
            'los_id': los_id.strip() if los_id else None,
            'source': source_file,
            'tags': tags
        })

    return cards


# Titles that open like this already ask the candidate to do something.
_IMPERATIVE_TITLE_RE = re.compile(
    r"(?:tell|walk|explain|describe|design|build|compare|contrast|optimi[sz]e|trace|derive|implement|debug|"
    r"diagnose|defend|justify|choose|pick|read|write|talk|give|show|sketch|improve|fix|make|estimate|prove|"
    r"critique|evaluate|reduce|handle|scale|migrate|review|define|name|state|compute|propose|outline|convince|"
    r"pitch|sell|take|set|find|add|turn|apply|predict|map)\s+(?!(?:vs\.?|versus|and|&|patterns?)\s)", re.IGNORECASE)
_NOUN_OR_VERB = frozenset(
    "design state read name set map scale review handle pitch show sketch trace turn take talk pick fix build make "
    "find estimate contrast critique debug".split())
_VERSUS_TITLE_RE = re.compile(r"[^,:;—]+\s(?:vs\.?|versus)\s[^,:;—]+")


def _interview_front(title: str, cleaned: bool = False) -> str:
    """The front of an interview card: a question made from its bracket title.

    A title that is a question is used as is. Any other title is quoted in a
    question frame, which stays grammatical for noun phrases, clauses and
    imperatives alike.
    """
    # ``cleaned``: the text has been through clean_latex already (the first sentence of an
    # untitled body). A second pass would read the "%" of "95%" as the start of a comment.
    title = re.sub(r"\s+", " ", title if cleaned else clean_latex(title)).strip()
    if len(title) > 1 and title[0] == title[-1] == '"' and title.count('"') == 2:
        title = title[1:-1].strip()
    if title.endswith("?"):
        return title
    title = title.rstrip(" .")
    quoted = f'"{title}"' if '"' not in title else f"“{title}”"
    # Two or three capitalised words led by a word that is also a noun name a topic
    # ("Design Patterns", "State Machines"); "Explain Attention" is still a command.
    topic = bool(re.fullmatch(r"[A-Z][\w'-]*(?: [A-Z][\w'-]*){1,2}", title)
                 and title.split()[0].lower() in _NOUN_OR_VERB)
    if (_IMPERATIVE_TITLE_RE.match(title) and not topic) or "?" in title:
        return f"How would you respond to {quoted} in an interview?"
    if _VERSUS_TITLE_RE.fullmatch(title):
        return f"How would you compare the options in {quoted}?"
    if re.match(r"(?:why|how|what|when|where|which|who|whether)\b", title, re.IGNORECASE):
        return f"How would you explain {quoted} in an interview?"
    return f"How would you discuss {quoted} in an interview?"


def extract_interview_contexts(content: str, source_file: str, volume: str, chapter: str, seen_ids: set) -> list[dict[str, Any]]:
    r"""Extract interview strategy contexts; the front is a question from the title.

    Supports two-optional-parameter syntax:
    - \begin{interviewcontext}[Title]...\end{interviewcontext}           - backward compatible
    - \begin{interviewcontext}[Title][LOS-ID]...\end{interviewcontext}   - with LOS reference

    Without a title, the first sentence of the body stands in for it and the
    card is reported as a generic front.
    """
    cards = []

    # Pattern: \begin{interviewcontext}[title][optional-LOS]...
    # Two optional bracket parameters: Group 1 = title, Group 2 = LOS
    pattern = r'\\begin\{interviewcontext\}(?:\[([^\]]*)\])?(?:\[([^\]]*)\])?(.*?)\\end\{interviewcontext\}'

    for match in re.finditer(pattern, content, re.DOTALL):
        bracket_title = match.group(1)
        los_id = match.group(2)  # None if not present
        los_ids = [x.strip() for x in los_id.split(',') if x.strip()] if los_id else []
        primary_los_id = los_ids[0] if los_ids else None
        body = match.group(3).strip()
        # Capture THIS context's own \companytags (each interviewcontext carries its
        # own role line), then strip the macro so the role string neither leaks into
        # the card back nor receives the file-global over-tagging applied later.
        own_company_tags = extract_company_tags(body)
        body = re.sub(r'\\companytags\{[^}]*\}', '', body)
        body_clean = clean_latex(body)

        has_title = bool(bracket_title and bracket_title.strip())
        raw_title = bracket_title if has_title else re.split(r'(?<=[.?!])\s', body_clean, maxsplit=1)[0]
        # The ID slug uses the title without its quote marks.
        title = raw_title.replace("``", "").replace("''", "").replace('"', '').strip()
        front = _interview_front(raw_title, cleaned=not has_title)

        card_id = generate_card_id(
            volume=volume,
            chapter=chapter,
            card_type="INT",
            title=title,
            body=body_clean,
            los_id=primary_los_id,
            seen_ids=seen_ids
        )
        if not has_title:
            _generic_front_warnings.append(f"Untitled interviewcontext: {card_id}")

        # Build tags (scope company tags to THIS context, not the file-global set)
        tags = ['type:interview', 'type:strategy']
        for single_los in los_ids:
            tags.append(f'los:{single_los.replace(" ", "_")}')
        for ct in own_company_tags:
            tags.append(f'company:{ct}')

        card = {
            'type': 'interview',
            'id': card_id,
            'front': front,
            'back': keep_full(body_clean, 3000, card_id, 'back'),
            'los_id': primary_los_id,
            'source': source_file,
            'tags': tags,
            'company_tags': list(own_company_tags),  # per-card, scoped to this context
        }
        if len(los_ids) > 1:
            card['los_ids'] = los_ids
        cards.append(card)

    return cards


def extract_company_tags(content: str) -> list[str]:
    """Extract company tags from LaTeX content."""
    tags = []
    # Pattern: \companytags{tag1, tag2, tag3}
    pattern = r'\\companytags\{([^}]+)\}'

    for match in re.finditer(pattern, content):
        tag_list = match.group(1).split(',')
        tags.extend([t.strip() for t in tag_list if t.strip()])

    return sorted(set(tags))


# =============================================================================
# Vol 0 Quick Reference Environment Extractors
# =============================================================================

def extract_formulacards(content: str, source_file: str, volume: str, chapter: str, seen_ids: set) -> list[dict[str, Any]]:
    r"""Extract formula cards from Vol 0 content.

    Pattern: \begin{formulacard}[title]...\end{formulacard}
    Card type: formula
    Front: "Formula: {title}"
    """
    cards = []
    pattern = r'\\begin\{formulacard\}(?:\[([^\]]*)\])?(.*?)\\end\{formulacard\}'

    for match in re.finditer(pattern, content, re.DOTALL):
        title = match.group(1) or "Formula"
        body = match.group(2).strip()
        body = clean_latex(body)

        card_id = generate_card_id(
            volume=volume,
            chapter=chapter,
            card_type="FORMULA",
            title=title,
            body=body,
            los_id=None,
            seen_ids=seen_ids
        )

        cards.append({
            'type': 'formula',
            'id': card_id,
            'front': f"Formula: {_title(title)}",
            'back': keep_full(body, 600, card_id, 'back'),
            'source': source_file,
            'tags': ['type:formula', f'formula:{slugify(title, 30).lower()}']
        })

    return cards


def _strip_leading_label(body: str) -> str:
    r"""Strip leading ``\label{...}`` (and surrounding whitespace) from body.

    Used by math-environment extractors where the first token inside the
    environment is almost always a label that should not appear on the card.

    Parameters
    ----------
    body : str
        Raw environment body, potentially starting with a label.

    Returns
    -------
    str
        Body with leading ``\label{...}`` removed; unchanged if no label.
    """
    return re.sub(r"^\s*\\label\{[^}]*\}\s*", "", body, count=1)


def _clean_title(title: str) -> str:
    r"""Strip noise from an environment title before it lands on a card front.

    Environment titles like ``\begin{theorem}[Low-Rank Factorization~\autocite{x}]``
    pass straight into the front template. We don't want to run the full
    ``clean_latex`` pipeline on them (it would mangle math, drop bold, etc.),
    but we do want to remove a small set of artifacts that are always wrong
    on a card front:

    - Citation macros (``\autocite``, ``\cite``, ``\citep``, ``\parencite``,
      ``\textcite``, ``\citet``) — only meaningful in the typeset PDF.
    - LaTeX non-breaking space ``~`` adjacent to citations becomes a stray
      space; collapse runs of whitespace.
    - LaTeX en-dash ``--`` and em-dash ``---`` are converted to their
      Unicode equivalents so titles read naturally.

    Math (e.g. ``$d_k$``), bold (``\textbf``), and other formatting are
    intentionally preserved — drill / theorem titles legitimately use them.

    Parameters
    ----------
    title : str
        Raw bracketed-argument title from ``\begin{env}[Title]``.

    Returns
    -------
    str
        Cleaned title suitable for direct use in a card-front template.
    """
    # Strip citation macros: \autocite, \cite, \citep, \parencite, \textcite, \citet
    title = re.sub(
        r'\\(?:autocite|cite|citep|parencite|textcite|citet)\*?'
        r'(?:\[[^\]]*\])?\{[^}]*\}',
        '',
        title,
    )
    # Convert LaTeX dashes to Unicode (em-dash before en-dash so --- wins).
    title = title.replace('---', '\u2014')   # em-dash
    title = title.replace('--', '\u2013')    # en-dash
    # ``~`` is LaTeX non-breaking space; treat as a normal space here.
    title = title.replace('~', ' ')
    # Collapse runs of whitespace introduced by stripped citations + spaces.
    title = re.sub(r'\s+', ' ', title).strip()
    return title


def _extract_math_env(
    content: str,
    env_name: str,
    source_file: str,
    volume: str,
    chapter: str,
    seen_ids: set,
    *,
    card_type: str,
    front_template: str,
    type_tag: str,
    extra_tags: list[str] | None = None,
    default_title: str = "Untitled",
    back_max: int = 600,
) -> list[dict[str, Any]]:
    r"""Generic extractor for ``\begin{<env>}[Title]...\end{<env>}`` math environments.

    Unified implementation for ``definition``, ``proposition``, and ``theorem``
    environments used in math-reference guides (e.g. ``transformer_mathematics``).
    Each match emits a card whose front is ``front_template.format(title=...)``
    and whose back is the cleaned environment body with any leading
    ``\label{...}`` stripped.

    Parameters
    ----------
    content : str
        Full LaTeX source to scan.
    env_name : str
        Name of the LaTeX environment (e.g. ``"definition"``).
    source_file : str
        Source filename for provenance (already volume-prefixed).
    volume, chapter : str
        Identifiers used in ID generation.
    seen_ids : set
        Running set of emitted IDs for collision resolution.
    card_type : str
        Short tag used in the card ID (e.g. ``"MDEF"``).
    front_template : str
        Format string with ``{title}`` placeholder for card front.
    type_tag : str
        Value for the ``type`` key on each emitted card (e.g. ``"term"``).
    extra_tags : list[str] | None
        Extra tag strings merged into every card's ``tags`` list.
    default_title : str
        Title used when the optional ``[...]`` bracket is absent.
    back_max : int
        Max length (chars) before truncating the back at a sentence boundary.

    Returns
    -------
    list[dict[str, Any]]
        One card dict per matched environment, in document order.

    Raises
    ------
    ValueError
        If ``env_name`` is empty, or if ``front_template`` lacks ``{title}``.
    """
    if not env_name:
        raise ValueError("env_name must be non-empty")
    if "{title}" not in front_template:
        raise ValueError("front_template must contain '{title}' placeholder")

    extra_tags = list(extra_tags or [])
    cards: list[dict[str, Any]] = []
    pattern = (
        r"\\begin\{" + re.escape(env_name) + r"\}"
        r"(?:\[([^\]]*)\])?"
        r"(.*?)"
        r"\\end\{" + re.escape(env_name) + r"\}"
    )

    for match in re.finditer(pattern, content, re.DOTALL):
        title = _clean_title(match.group(1) or default_title)
        raw_body = match.group(2).strip()
        body_no_label = _strip_leading_label(raw_body)
        body = clean_latex(body_no_label).strip()
        if not body:
            # Skip empty environments: they carry no learnable content and
            # would produce a card with no back. Fail loudly only if the
            # title is also missing (should never happen with the regex above).
            if title == default_title:
                raise ValueError(
                    f"Empty {env_name} with default title in {source_file}: "
                    f"content[{match.start()}:{match.end()}]"
                )
            continue

        card_id = generate_card_id(
            volume=volume,
            chapter=chapter,
            card_type=card_type,
            title=title,
            body=body,
            los_id=None,
            seen_ids=seen_ids,
        )

        tags = [f"type:{type_tag}", *extra_tags, f"env:{env_name}"]
        cards.append(
            {
                "type": type_tag,
                "id": card_id,
                "front": front_template.format(title=title),
                "back": keep_full(body, back_max, card_id, 'back'),
                "los_id": None,
                "source": source_file,
                "tags": tags,
            }
        )

    return cards


def extract_mathdefs(
    content: str, source_file: str, volume: str, chapter: str, seen_ids: set
) -> list[dict[str, Any]]:
    r"""Extract ``\begin{definition}[Title]\label{...}body\end{definition}`` → ``term`` cards.

    Distinct from :func:`extract_terms`, which handles the inline
    ``\term{name}{definition}`` macro. Math-reference guides place formal
    definitions in a ``definition`` environment with an optional bracketed
    title and a ``\label{...}`` token that is stripped from the card back.

    Emits cards with front ``"Define: {title}"`` and type ``term``.
    """
    return _extract_math_env(
        content, "definition", source_file, volume, chapter, seen_ids,
        card_type="MDEF",
        front_template="Define: {title}",
        type_tag="term",
        extra_tags=["type:definition", "source:mathenv"],
        default_title="Definition",
        # Math definitions often include 1-3 display equations (100-300 chars
        # each in LaTeX source). 1500 gives headroom without bloating.
        back_max=1500,
    )


def extract_propositions(
    content: str, source_file: str, volume: str, chapter: str, seen_ids: set
) -> list[dict[str, Any]]:
    r"""Extract ``\begin{proposition}[Title]\label{...}body\end{proposition}`` → ``formula`` cards.

    Propositions are the default theorem-like statement in math-reference
    guides. Emits cards with front ``"State: {title}"`` and type ``formula``
    so spaced repetition prompts explicit recall of the statement, not just
    recognition.
    """
    return _extract_math_env(
        content, "proposition", source_file, volume, chapter, seen_ids,
        card_type="PROP",
        front_template="State: {title}",
        type_tag="formula",
        extra_tags=["type:proposition", "source:mathenv"],
        default_title="Proposition",
        # Propositions state a result plus its conditions; display equations
        # common. 1600 fits most without cropping the conclusion.
        back_max=1600,
    )


def extract_theorems(
    content: str, source_file: str, volume: str, chapter: str, seen_ids: set
) -> list[dict[str, Any]]:
    r"""Extract ``\begin{theorem}[Title]\label{...}body\end{theorem}`` → ``formula`` cards.

    Theorems are higher-priority than propositions in math-reference guides
    (reserved for load-bearing results). Emits cards with front
    ``"Theorem: {title}"`` and the ``priority:high`` tag to allow deck
    filtering in Anki.
    """
    return _extract_math_env(
        content, "theorem", source_file, volume, chapter, seen_ids,
        card_type="THM",
        front_template="Theorem: {title}",
        type_tag="formula",
        extra_tags=["type:theorem", "source:mathenv", "priority:high"],
        default_title="Theorem",
        # Theorems frequently contain multi-line aligned equations + prose.
        # 2000 accommodates the largest proofs-in-statement without chopping.
        back_max=2000,
    )


def extract_sixtysec(content: str, source_file: str, volume: str, chapter: str, seen_ids: set) -> list[dict[str, Any]]:
    r"""Extract 60-second explanation cards from Vol 0 content.

    Pattern: \begin{sixtysec}[concept]...\end{sixtysec}
    Card type: sixtysec
    Front: "60s Explain: {concept}"
    """
    cards = []
    pattern = r'\\begin\{sixtysec\}(?:\[([^\]]*)\])?(.*?)\\end\{sixtysec\}'

    for match in re.finditer(pattern, content, re.DOTALL):
        concept = match.group(1) or "Concept"
        body = match.group(2).strip()
        body = clean_latex(body)

        card_id = generate_card_id(
            volume=volume,
            chapter=chapter,
            card_type="60SEC",
            title=concept,
            body=body,
            los_id=None,
            seen_ids=seen_ids
        )

        cards.append({
            'type': 'sixtysec',
            'id': card_id,
            'front': f"60s Explain: {_title(concept)}",
            'back': keep_full(body, 500, card_id, 'back'),
            'source': source_file,
            'tags': ['type:sixtysec', 'type:explanation']
        })

    return cards


_DRILL_FIELD_RE = re.compile(r'\\(drillprompt|drillanswer|technique)\s*(?=\{)')
_DRILL_PART_RE = re.compile(_DRILL_FIELD_RE.pattern + r'|\\[A-Za-z]+\*?(?:\[[^\[\]]*\])*(?=\{)')
_empty_drill_warnings: list[str] = []


def _drill_fields(body: str) -> dict[str, str]:
    r"""The arguments of \drillprompt, \drillanswer and \technique, read with the balanced-brace scanner.

    Three regexes read them before. The prompt's allowed one level of braces, the other two a second level with only
    one group in each first-level one, so ``$\sqrt{(1-\bar{\alpha}_t)/\bar{\alpha}_t}$`` did not match: a prompt like
    that made no card, and an answer like that made a card with an empty back, without a warning.
    A name in a listing or a comment is not a field, and one in the argument of another command counts only when the
    drill has no such field outside it.
    """
    # Literal text is blanked at its own length, so a position found in ``visible`` is the same one in ``body``.
    visible = _LITERAL_RE.sub(lambda m: m[0] if re.fullmatch(r'\\[A-Za-z]', m[0]) else ' ' * len(m[0]), body)

    def read(pattern: re.Pattern) -> dict[str, str]:
        found: dict[str, str] = {}
        pos = 0
        while m := pattern.search(visible, pos):
            pos = m.end()
            while span := _extract_balanced_braces(visible, pos):
                pos = span[1] + 1
                if m[1]:            # a field has one argument; another command may have more: ``\newcommand{\x}{..}``
                    found.setdefault(m[1], body[span[0]:span[1]])
                    break
        return found

    return {**read(_DRILL_FIELD_RE), **read(_DRILL_PART_RE)}


def extract_drills(content: str, source_file: str, volume: str, chapter: str, seen_ids: set) -> list[dict[str, Any]]:
    r"""Extract drill cards from speed-drill chapters.

    Pattern: \begin{drill}[LOS-ID]
               \drillprompt{question}
               \drillanswer{answer}
               \technique{note}          % optional
             \end{drill}

    Card type: drill
    Front: drill prompt text
    Back: structured answer + technique
    """
    cards = []
    # Match drill environment with optional LOS bracket
    pattern = r'\\begin\{drill\}(?:\[([^\]]*)\])?(.*?)\\end\{drill\}'

    for match in re.finditer(pattern, content, re.DOTALL):
        los_id = match.group(1)  # Optional LOS-ID
        body = match.group(2).strip()

        fields = _drill_fields(body)
        if 'drillprompt' not in fields:
            _empty_drill_warnings.append(f"{source_file}: no prompt, no card made: {' '.join(body.split())[:70]}")
            continue
        prompt, answer, technique = (clean_latex(fields.get(name, '').strip())
                                     for name in ('drillprompt', 'drillanswer', 'technique'))
        if not answer:
            _empty_drill_warnings.append(f"{source_file}: no answer: {prompt[:70]}")

        # Build back text
        back_parts = []
        if answer:
            back_parts.append(f"**Answer:**\n{answer}")
        if technique:
            back_parts.append(f"---\n\n**Technique:**\n{technique}")
        back_text = "\n\n".join(back_parts)

        card_id = generate_card_id(
            volume=volume,
            chapter=chapter,
            card_type="DRILL",
            title=prompt[:60],
            body=back_text,
            los_id=los_id,
            seen_ids=seen_ids
        )

        # Build tags
        tags = ['type:drill', 'type:timed']
        if los_id:
            for single_los in los_id.split(','):
                single_los = single_los.strip()
                if single_los:
                    tags.append(f'los:{single_los.replace(" ", "_")}')

        cards.append({
            'type': 'drill',
            'id': card_id,
            'front': prompt,
            'back': keep_full(back_text, 800, card_id, 'back'),
            'los_id': los_id.strip() if los_id else None,
            'source': source_file,
            'tags': tags
        })

    return cards


def _title_to_question(title: str) -> str:
    """Convert a keyconcept title to a recall-prompting question.

    Examples:
    - "GAME Framework" -> "Describe the GAME Framework. What does each component represent?"
    - "5-Step Investigation Framework" -> "What are the steps in the 5-Step Investigation Framework?"
    - "The Value Exchange" -> "Describe the Value Exchange concept."
    - "SUTVA Definition" -> "What is SUTVA? When does it apply?"
    """
    title_lower = title.lower()

    # Framework patterns
    if 'framework' in title_lower:
        if any(x in title_lower for x in ['step', '5-', '3-', 'level']):
            return f"What are the steps in the {title}?"
        return f"Describe the {title}. What does each component represent?"

    # Definition patterns
    if 'definition' in title_lower:
        concept = title.replace('Definition', '').replace('definition', '').strip()
        return f"What is {concept}? When does it apply?"

    # Formula patterns
    if 'formula' in title_lower or 'calculation' in title_lower:
        return f"What is the {title}? Show the formula and explain when to use it."

    # Template patterns
    if 'template' in title_lower:
        return f"What is the {title}? Walk through each component."

    # Checklist patterns
    if 'checklist' in title_lower:
        return f"What items are in the {title}?"

    # Comparison patterns
    if ' vs ' in title_lower or 'versus' in title_lower:
        return f"Compare and contrast: {title}. What are the key differences?"

    # Default: "Key Concept: title"
    return f"Key Concept: {title}"


def extract_keyconcepts(content: str, source_file: str, volume: str, chapter: str, seen_ids: set) -> list[dict[str, Any]]:
    r"""Extract key concept cards from content.

    Pattern: \begin{keyconcept}[title]...\end{keyconcept}
    Card type: keyconcept
    Front: Question generated from title (prompts active recall)

    Supports multiple syntax variants:
    - \begin{keyconcept}[Title]...\end{keyconcept}           - title in brackets
    - \begin{keyconcept}[Title][LOS-ID]...\end{keyconcept}   - with LOS reference
    - \begin{keyconcept}[][LOS-ID]{Title}...\end{keyconcept} - title in braces (vol2 style)
    - \begin{keyconcept}{Title}...\end{keyconcept}           - title in braces only
    """
    cards = []
    # Pattern supports both bracket [Title] and brace {Title} formats
    # Groups: 1=bracket-title, 2=LOS, 3=brace-title, 4=body
    pattern = r'\\begin\{keyconcept\}(?:\[([^\]]*)\])?(?:\[([^\]]*)\])?(?:\{([^}]+)\})?(.*?)\\end\{keyconcept\}'

    for match in re.finditer(pattern, content, re.DOTALL):
        bracket_title = match.group(1)  # Title in brackets [Title]
        los_id = match.group(2)          # LOS in second brackets [LOS]
        brace_title = match.group(3)     # Title in braces {Title}
        body = match.group(4).strip()

        # Prefer brace title (more specific), fall back to bracket title
        title = brace_title or bracket_title or "Key Concept"
        body = clean_latex(body)

        card_id = generate_card_id(
            volume=volume,
            chapter=chapter,
            card_type="CONCEPT",
            title=title,
            body=body,
            los_id=los_id,
            seen_ids=seen_ids
        )

        # Build tags
        tags = ['type:keyconcept', 'type:concept']
        if los_id:
            for single_los in los_id.split(','):
                single_los = single_los.strip()
                if single_los:
                    tags.append(f'los:{single_los.replace(" ", "_")}')

        # Convert title to question for better recall prompting
        front_question = _title_to_question(_title(title))

        # The canonical 3-part form (Core Insight + Why It Matters + When It
        # Breaks) easily reaches 800-1000 chars, so the review limit is 1500,
        # well above the 700-char split threshold in card_standards.md.
        cards.append({
            'type': 'keyconcept',
            'id': card_id,
            'front': front_question,
            'back': keep_full(body, 1500, card_id, 'back'),
            'los_id': los_id.strip() if los_id else None,
            'source': source_file,
            'tags': tags
        })

    return cards


def extract_pitfalls(content: str, source_file: str, volume: str, chapter: str, seen_ids: set) -> list[dict[str, Any]]:
    r"""Extract pitfall cards from Vol 0 content.

    Pattern: \begin{pitfall}[title]...\end{pitfall}
    Card type: pitfall
    Front: "Pitfall: {title}"
    """
    cards = []
    # Handle both [title] and {title} syntax
    pattern = r'\\begin\{pitfall\}(?:[\[{]([^\]\}]*)[\]}])?(.*?)\\end\{pitfall\}'

    for match in re.finditer(pattern, content, re.DOTALL):
        title = match.group(1) or "Common Pitfall"
        body = match.group(2).strip()
        body = clean_latex(body)

        card_id = generate_card_id(
            volume=volume,
            chapter=chapter,
            card_type="PITFALL",
            title=title,
            body=body,
            los_id=None,
            seen_ids=seen_ids
        )

        cards.append({
            'type': 'pitfall',
            'id': card_id,
            'front': f"Pitfall: {_title(title)}",
            'back': keep_full(body, 500, card_id, 'back'),
            'source': source_file,
            'tags': ['type:pitfall', 'type:mistake']
        })

    return cards


def extract_decisiontrees(content: str, source_file: str, volume: str, chapter: str, seen_ids: set) -> list[dict[str, Any]]:
    r"""Extract decision tree cards from Vol 0 content.

    Patterns:
    - \begin{decisiontree}[title]...\end{decisiontree}            - backward compatible
    - \begin{decisiontree}[title][LOS-ID]...\end{decisiontree}    - with LOS reference
    Card type: decisiontree
    Front: "Decision: {title}"
    """
    cards = []
    # Match: optional [title], optional [LOS-ID], then body. Bracket form only.
    pattern = r'\\begin\{decisiontree\}(?:\[([^\]]*)\])?(?:\[([^\]]*)\])?(.*?)\\end\{decisiontree\}'

    for match in re.finditer(pattern, content, re.DOTALL):
        title = match.group(1) or "Decision Tree"
        los_id = match.group(2)  # None if not present
        body = match.group(3).strip()
        body = clean_latex(body)

        card_id = generate_card_id(
            volume=volume,
            chapter=chapter,
            card_type="DECISION",
            title=title,
            body=body,
            los_id=los_id,
            seen_ids=seen_ids
        )

        tags = ['type:decisiontree', 'type:framework']
        if los_id:
            for single_los in los_id.split(','):
                tags.append(f'los:{single_los.strip()}')

        cards.append({
            'type': 'decisiontree',
            'id': card_id,
            'front': f"Decision: {_title(title)}",
            'back': keep_full(body, 800, card_id, 'back'),
            'source': source_file,
            'los_id': los_id.strip() if los_id else None,
            'tags': tags,
        })

    return cards


def extract_interviewtips(content: str, source_file: str, volume: str, chapter: str, seen_ids: set) -> list[dict[str, Any]]:
    r"""Extract interview tip cards from Vol 0 content.

    Pattern: \begin{interviewtip}[title]...\end{interviewtip}
    Card type: interviewtip
    Front: "Interview Tip: {title}"
    """
    cards = []
    # Handle both [title] and {title} syntax
    pattern = r'\\begin\{interviewtip\}(?:[\[{]([^\]\}]*)[\]}])?(.*?)\\end\{interviewtip\}'

    for match in re.finditer(pattern, content, re.DOTALL):
        title = match.group(1) or "Interview Tip"
        body = match.group(2).strip()
        body = clean_latex(body)

        card_id = generate_card_id(
            volume=volume,
            chapter=chapter,
            card_type="TIP",
            title=title,
            body=body,
            los_id=None,
            seen_ids=seen_ids
        )

        cards.append({
            'type': 'interviewtip',
            'id': card_id,
            'front': f"Interview Tip: {_title(title)}",
            'back': keep_full(body, 400, card_id, 'back'),
            'source': source_file,
            'tags': ['type:interviewtip', 'type:strategy']
        })

    return cards


def extract_actuarialbridges(content: str, source_file: str, volume: str, chapter: str, seen_ids: set) -> list[dict[str, Any]]:
    r"""Extract actuarial bridge cards from LaTeX content.

    Extracts SOA-to-DS concept mappings for separate actuarial deck.

    Pattern: \begin{actuarialbridge}[Title]...\end{actuarialbridge}
    Card type: actuarialbridge
    Front: "SOA Bridge: {title}"
    """
    cards = []
    # Pattern: \begin{actuarialbridge}[title]...
    pattern = r'\\begin\{actuarialbridge\}(?:\[([^\]]*)\])?(.*?)\\end\{actuarialbridge\}'

    for match in re.finditer(pattern, content, re.DOTALL):
        title = match.group(1) or "SOA Connection"
        body = match.group(2).strip()
        body = clean_latex(body)

        card_id = generate_card_id(
            volume=volume,
            chapter=chapter,
            card_type="ACTBRIDGE",
            title=title,
            body=body,
            los_id=None,
            seen_ids=seen_ids
        )

        # Extract interview leverage line if present
        interview_leverage = None
        leverage_match = re.search(r'[Ii]nterview leverage[:\s]+["\']?([^"\']+)["\']?', body)
        if leverage_match:
            interview_leverage = leverage_match.group(1).strip()

        cards.append({
            'type': 'actuarialbridge',
            'id': card_id,
            'front': f"SOA Bridge: {_title(title)}",
            'back': keep_full(body, 800, card_id, 'back'),
            'interview_leverage': interview_leverage,
            'source': source_file,
            'tags': ['type:actuarialbridge', 'type:soa_mapping', 'actuarial']
        })

    return cards


# =============================================================================
# VOL_META_TECH_SCREEN SPECIFIC EXTRACTORS
# =============================================================================

def _part_cloze_braces(text: str) -> str:
    r"""``{{c1::\pi_\text{ref}}}`` → ``{{c1::\pi_\text{ref} }}``. Anki ends a deletion at the first
    ``}}``, so a brace that closes a group inside it must not touch the ones that close it."""
    out, pos = [], 0
    for m in re.finditer(r'\{\{c\d+::', text):
        depth, i = 0, m.end()
        while i < len(text) and not (depth == 0 and text.startswith('}}', i)):
            depth += {'{': 1, '}': -1}.get(text[i], 0)
            i += 2 if text[i] == '\\' else 1   # an escaped brace is not a brace; ``\\\\`` is a line break
        if i < len(text) and m.start() >= pos and '{{c' not in text[m.end():i]:  # a nested deletion keeps its own braces
            inner = re.sub(r'\}(?=\})', '} ', text[m.end():i])
            out += [text[pos:m.end()], inner, ' ' if inner.endswith('}') else '']
            pos = i
    return ''.join(out) + text[pos:]


def extract_clozeterms(content: str, source_file: str, volume: str, chapter: str, seen_ids: set) -> list[dict[str, Any]]:
    r"""Extract cloze deletion cards from LaTeX content.

    Pattern: \clozeterm[LOS]{name}{definition with {{c1::cloze}} deletions}
    Card type: cloze
    Front: "name" (with cloze deletions for interactive study)
    """
    cards = []
    # Use brace-balanced extraction since cloze definitions contain deeply nested
    # braces: {{c1::text}} and {{c2::\mathbb{E}_\pi[...]}} = 4 levels deep
    # Regex can't handle arbitrary nesting, so we find the start and manually
    # count braces to find the matching close.
    cloze_start_re = re.compile(r'\\clozeterm(?:\[([^\]]*)\])?\{([^}]+)\}\{')
    # Optional `\clozeback{...}` may immediately follow the closing brace of
    # the cloze front (whitespace/comments allowed between them). Captures
    # an explanatory back for the cloze card without disturbing the existing
    # macro contract. Brace balancing handled like the cloze front below.
    clozeback_start_re = re.compile(r'\A\s*\\clozeback\{')

    for match in cloze_start_re.finditer(content):
        los_id = match.group(1)
        name = match.group(2).strip()
        # Find matching closing brace by counting
        start = match.end()  # Position right after the opening {
        depth = 1
        pos = start
        while pos < len(content) and depth > 0:
            if content[pos] == '{':
                depth += 1
            elif content[pos] == '}':
                depth -= 1
            pos += 1
        if depth != 0:
            continue  # Unbalanced braces, skip
        definition = content[start:pos - 1].strip()
        definition = clean_latex(definition)

        # Optional `\clozeback{...}` immediately following — extract back text.
        back_text = ''
        tail = content[pos:]
        bm = clozeback_start_re.search(tail)
        if bm:
            bstart = pos + bm.end()  # position right after `\clozeback{`
            bdepth = 1
            bpos = bstart
            while bpos < len(content) and bdepth > 0:
                if content[bpos] == '{':
                    bdepth += 1
                elif content[bpos] == '}':
                    bdepth -= 1
                bpos += 1
            if bdepth == 0:
                back_text = clean_latex(content[bstart:bpos - 1].strip())

        card_id = generate_card_id(
            volume=volume,
            chapter=chapter,
            card_type="CLOZE",
            title=name,
            body=definition,
            los_id=los_id,
            seen_ids=seen_ids
        )

        tags = ['type:cloze', f'cloze:{name.lower().replace(" ", "_")}']
        if los_id:
            for single_los in los_id.split(','):
                single_los = single_los.strip()
                if single_los:
                    tags.append(f'los:{single_los.replace(" ", "_")}')

        cards.append({
            'type': 'cloze',
            'id': card_id,
            'front': f"{_title(name)}: {_part_cloze_braces(definition)}",  # Cloze deletions in definition
            'back': back_text,  # Optional \clozeback{} explanatory body
            'los_id': los_id.strip() if los_id else None,
            'source': source_file,
            'tags': tags
        })

    return cards


def extract_termbi(content: str, source_file: str, volume: str, chapter: str, seen_ids: set) -> list[dict[str, Any]]:
    r"""Extract bidirectional term cards from LaTeX content.

    Pattern: \termbi[LOS]{term}{definition}
    Creates TWO cards: term→definition AND definition→term
    Card type: termbi
    """
    cards = []
    # Pattern handles up to 2 levels of brace nesting (same as clozeterm)
    nested_braces = r'(?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*'
    pattern = rf'\\termbi(?:\[([^\]]*)\])?\{{([^}}]+)\}}\{{({nested_braces})\}}'

    for match in re.finditer(pattern, content, re.DOTALL):
        los_id = match.group(1)  # Optional LOS
        term = match.group(2).strip()
        definition = match.group(3).strip()
        definition = clean_latex(definition)

        # Build tags
        tags_base = ['type:termbi', 'type:term', f'term:{term.lower().replace(" ", "_")}']
        if los_id:
            for single_los in los_id.split(','):
                single_los = single_los.strip()
                if single_los:
                    tags_base.append(f'los:{single_los.replace(" ", "_")}')

        # Card 1: Term → Definition
        card_id_1 = generate_card_id(
            volume=volume,
            chapter=chapter,
            card_type="TERMBI",
            title=term,
            body=definition,
            los_id=los_id,
            seen_ids=seen_ids
        )
        cards.append({
            'type': 'termbi',
            'id': card_id_1,
            'front': f"Define: {_title(term)}",
            'back': keep_full(definition, 400, card_id_1, 'back'),
            'los_id': los_id.strip() if los_id else None,
            'source': source_file,
            'tags': tags_base + ['direction:forward']
        })

        # Card 2: Definition → Term (reverse lookup)
        # Use different body to generate distinct hash for reverse card
        card_id_2 = generate_card_id(
            volume=volume,
            chapter=chapter,
            card_type="TERMBI",
            title=f"{term}-REV",
            body=definition,
            los_id=los_id,
            seen_ids=seen_ids
        )
        # The reverse front is the whole definition: a cut at 80 characters could end
        # inside a formula, and nothing reported it.
        hint = definition
        # For reverse back: if term is short (<15 chars), add parenthetical
        # Extract first phrase (up to period or comma) for context; a long one is left out
        first_phrase = definition.split('.')[0].split(',')[0].strip()
        if len(first_phrase) > 40:
            first_phrase = ''
        # Build descriptive back: "Term (context)" if term is short
        if len(term) < 15 and first_phrase and first_phrase.lower() != term.lower():
            reverse_back = f"{_title(term)} ({first_phrase})"
        else:
            reverse_back = _title(term)
        cards.append({
            'type': 'termbi',
            'id': card_id_2,
            'front': f"What term describes: {hint}",
            'back': reverse_back,
            'los_id': los_id.strip() if los_id else None,
            'source': source_file,
            'tags': tags_base + ['direction:reverse']
        })

    return cards


def extract_levelcards(content: str, source_file: str, volume: str, chapter: str, seen_ids: set) -> list[dict[str, Any]]:
    r"""Extract level comparison cards (IC4 vs IC5) from LaTeX content.

    Pattern: \begin{levelcard}{title}[LOS-ID]...\end{levelcard}
    Card type: levelcard
    Front: "IC4 vs IC5: {title}"

    Handles \levelrow{Dimension}{IC4 expectation}{IC5 expectation} commands
    by converting them to a markdown table.
    """
    cards = []
    # Pattern: \begin{levelcard}{Title}[optional-LOS]...
    # Title is in braces, LOS is optional in brackets
    pattern = r'\\begin\{levelcard\}\{([^}]+)\}(?:\[([^\]]*)\])?(.*?)\\end\{levelcard\}'

    for match in re.finditer(pattern, content, re.DOTALL):
        title = match.group(1).strip()
        los_id = match.group(2)  # Optional LOS bracket
        body = match.group(3).strip()

        # Process \levelrow commands into markdown table
        levelrows = re.findall(r'\\levelrow\{([^}]*)\}\{([^}]*)\}\{([^}]*)\}', body)

        if levelrows:
            # Build markdown table for IC4 vs IC5 comparison
            table_lines = [
                "| Dimension | IC4 | IC5 |",
                "|-----------|-----|-----|"
            ]
            for dim, ic4, ic5 in levelrows:
                # Clean LaTeX from cell contents
                dim_clean = clean_latex(dim.strip())
                ic4_clean = clean_latex(ic4.strip())
                ic5_clean = clean_latex(ic5.strip())
                table_lines.append(f"| {dim_clean} | {ic4_clean} | {ic5_clean} |")

            body = "\n".join(table_lines)
        else:
            # Fallback: clean LaTeX normally
            body = clean_latex(body)

        card_id = generate_card_id(
            volume=volume,
            chapter=chapter,
            card_type="LEVEL",
            title=title,
            body=body,
            los_id=los_id,
            seen_ids=seen_ids
        )

        # Build tags
        tags = ['type:levelcard', 'type:level_comparison', 'meta:ic4', 'meta:ic5']
        if los_id:
            tags.append(f'los:{los_id.strip().replace(" ", "_")}')

        cards.append({
            'type': 'levelcard',
            'id': card_id,
            'front': f"IC4 vs IC5: {_title(title)}",
            'back': body,  # Already formatted as table, don't truncate
            'los_id': los_id.strip() if los_id else None,
            'source': source_file,
            'tags': tags
        })

    return cards


def extract_comparisoncards(content: str, source_file: str, volume: str, chapter: str, seen_ids: set) -> list[dict[str, Any]]:
    r"""Extract 2-column comparison cards from LaTeX content.

    Pattern: \begin{comparisoncard}{title}{col1}{col2}[LOS-ID]...\end{comparisoncard}
    Card type: comparison
    Front: "Compare: {title}"

    Handles \comprow{Dimension}{Value1}{Value2} commands
    by converting them to a markdown table with custom headers.
    """
    cards = []
    # Pattern: \begin{comparisoncard}{Title}{Col1}{Col2}[optional-LOS]...
    pattern = r'\\begin\{comparisoncard\}\{([^}]+)\}\{([^}]+)\}\{([^}]+)\}(?:\[([^\]]*)\])?(.*?)\\end\{comparisoncard\}'

    for match in re.finditer(pattern, content, re.DOTALL):
        title = match.group(1).strip()
        col1 = match.group(2).strip()
        col2 = match.group(3).strip()
        los_id = match.group(4)  # Optional LOS bracket
        body = match.group(5).strip()

        # Process \comprow commands into markdown table
        comprows = re.findall(r'\\comprow\{([^}]*)\}\{([^}]*)\}\{([^}]*)\}', body)

        if comprows:
            # Build markdown table with custom column headers
            table_lines = [
                f"| Dimension | {col1} | {col2} |",
                "|-----------|--------|--------|"
            ]
            for dim, val1, val2 in comprows:
                dim_clean = clean_latex(dim.strip())
                val1_clean = clean_latex(val1.strip())
                val2_clean = clean_latex(val2.strip())
                table_lines.append(f"| {dim_clean} | {val1_clean} | {val2_clean} |")

            body = "\n".join(table_lines)
        else:
            body = clean_latex(body)

        card_id = generate_card_id(
            volume=volume,
            chapter=chapter,
            card_type="COMP",
            title=title,
            body=body,
            los_id=los_id,
            seen_ids=seen_ids
        )

        tags = ['type:comparison', 'type:compare_table']
        if los_id:
            tags.append(f'los:{los_id.strip().replace(" ", "_")}')

        cards.append({
            'type': 'comparison',
            'id': card_id,
            'front': f"Compare: {_title(title)}",
            'back': body,
            'los_id': los_id.strip() if los_id else None,
            'source': source_file,
            'tags': tags,
        })

        # Bidirectional: generate reverse card (col2 vs col1)
        # Research: Kornell & Bjork (2008) — bidirectional comparison → 43% better transfer
        if comprows:
            reverse_table_lines = [
                f"| Dimension | {col2} | {col1} |",
                "|-----------|--------|--------|"
            ]
            for dim, val1, val2 in comprows:
                dim_clean = clean_latex(dim.strip())
                val1_clean = clean_latex(val1.strip())
                val2_clean = clean_latex(val2.strip())
                reverse_table_lines.append(f"| {dim_clean} | {val2_clean} | {val1_clean} |")

            reverse_body = "\n".join(reverse_table_lines)
            reverse_id = generate_card_id(
                volume=volume,
                chapter=chapter,
                card_type="COMP_REV",
                title=f"{title} (reverse)",
                body=reverse_body,
                los_id=los_id,
                seen_ids=seen_ids,
            )
            reverse_tags = ['type:comparison', 'type:compare_table', 'bidirectional']
            if los_id:
                reverse_tags.append(f'los:{los_id.strip().replace(" ", "_")}')

            cards.append({
                'type': 'comparison',
                'id': reverse_id,
                'front': f"Compare: {_title(col2)} vs {_title(col1)} ({_title(title)})",
                'back': reverse_body,
                'los_id': los_id.strip() if los_id else None,
                'source': source_file,
                'tags': reverse_tags,
            })

    return cards


def extract_comparisoncards3(content: str, source_file: str, volume: str, chapter: str, seen_ids: set) -> list[dict[str, Any]]:
    r"""Extract 3-column comparison cards from LaTeX content.

    Pattern: \begin{comparisoncard3}{title}{col1}{col2}{col3}[LOS-ID]...\end{comparisoncard3}
    Card type: comparison3
    Front: "Compare: {title}"

    Handles \comprowiii{Dimension}{Val1}{Val2}{Val3} commands
    by converting them to a markdown table with custom headers.
    """
    cards = []
    # Pattern: \begin{comparisoncard3}{Title}{Col1}{Col2}{Col3}[optional-LOS]...
    pattern = r'\\begin\{comparisoncard3\}\{([^}]+)\}\{([^}]+)\}\{([^}]+)\}\{([^}]+)\}(?:\[([^\]]*)\])?(.*?)\\end\{comparisoncard3\}'

    for match in re.finditer(pattern, content, re.DOTALL):
        title = match.group(1).strip()
        col1 = match.group(2).strip()
        col2 = match.group(3).strip()
        col3 = match.group(4).strip()
        los_id = match.group(5)  # Optional LOS bracket
        body = match.group(6).strip()

        # Process \comprowiii commands into markdown table
        comprows = re.findall(r'\\comprowiii\{([^}]*)\}\{([^}]*)\}\{([^}]*)\}\{([^}]*)\}', body)

        if comprows:
            # Build markdown table with 3 custom column headers
            table_lines = [
                f"| Dimension | {col1} | {col2} | {col3} |",
                "|-----------|--------|--------|--------|"
            ]
            for dim, val1, val2, val3 in comprows:
                dim_clean = clean_latex(dim.strip())
                val1_clean = clean_latex(val1.strip())
                val2_clean = clean_latex(val2.strip())
                val3_clean = clean_latex(val3.strip())
                table_lines.append(f"| {dim_clean} | {val1_clean} | {val2_clean} | {val3_clean} |")

            body = "\n".join(table_lines)
        else:
            body = clean_latex(body)

        card_id = generate_card_id(
            volume=volume,
            chapter=chapter,
            card_type="COMP3",
            title=title,
            body=body,
            los_id=los_id,
            seen_ids=seen_ids
        )

        tags = ['type:comparison3', 'type:compare_table']
        if los_id:
            tags.append(f'los:{los_id.strip().replace(" ", "_")}')

        cards.append({
            'type': 'comparison3',
            'id': card_id,
            'front': f"Compare: {_title(title)}",
            'back': body,
            'los_id': los_id.strip() if los_id else None,
            'source': source_file,
            'tags': tags
        })

    return cards


def extract_starstories(content: str, source_file: str, volume: str, chapter: str, seen_ids: set) -> list[dict[str, Any]]:
    r"""Extract STAR story framework cards from LaTeX content.

    Pattern: \begin{starstory}[title]...\end{starstory}
    Card type: starstory
    Front: "STAR Story: {title}"
    """
    cards = []
    pattern = r'\\begin\{starstory\}(?:\[([^\]]*)\])?(.*?)\\end\{starstory\}'

    for match in re.finditer(pattern, content, re.DOTALL):
        title = match.group(1) or "Behavioral Example"
        body = match.group(2).strip()
        body = clean_latex(body)

        card_id = generate_card_id(
            volume=volume,
            chapter=chapter,
            card_type="STAR",
            title=title,
            body=body,
            los_id=None,
            seen_ids=seen_ids
        )

        cards.append({
            'type': 'starstory',
            'id': card_id,
            'front': f"STAR Story: {_title(title)}",
            'back': keep_full(body, 800, card_id, 'back'),
            'source': source_file,
            'tags': ['type:starstory', 'type:behavioral', 'framework:star']
        })

    return cards


def extract_paradoxes(content: str, source_file: str, volume: str, chapter: str, seen_ids: set) -> list[dict[str, Any]]:
    r"""Extract paradox/tension cards from LaTeX content.

    Pattern: \begin{paradox}[title]...\end{paradox}
    Card type: paradox
    Front: "Paradox: {title}"
    """
    cards = []
    pattern = r'\\begin\{paradox\}(?:\[([^\]]*)\])?(.*?)\\end\{paradox\}'

    for match in re.finditer(pattern, content, re.DOTALL):
        title = match.group(1) or "Product Tension"
        body = match.group(2).strip()
        body = clean_latex(body)

        card_id = generate_card_id(
            volume=volume,
            chapter=chapter,
            card_type="PARADOX",
            title=title,
            body=body,
            los_id=None,
            seen_ids=seen_ids
        )

        cards.append({
            'type': 'paradox',
            'id': card_id,
            'front': f"Paradox: {_title(title)}",
            'back': keep_full(body, 600, card_id, 'back'),
            'source': source_file,
            'tags': ['type:paradox', 'type:tension', 'product:tradeoff']
        })

    return cards


_GENERATEANSWER_RE = re.compile(r'\\generateanswer\s*\{')


def _strip_trailing_generateanswer(body: str) -> tuple[str, str | None]:
    r"""Split ``body`` into ``(prompt, answer_or_None)``.

    Mirrors ``_strip_trailing_checkpointanswer`` but for ``\generateanswer``
    inside a ``generatefirst`` environment. Uses balanced-brace scanning so
    multi-line answers with nested ``{...}`` (e.g. math) survive intact.
    """
    m = _GENERATEANSWER_RE.search(body)
    if not m:
        return body, None
    brace_open = m.end() - 1
    span = _extract_balanced_braces(body, brace_open)
    if span is None:
        return body, None
    start, end = span
    answer = body[start:end].strip()
    prompt = body[: m.start()].rstrip()
    return prompt, answer


def extract_generatefirst(content: str, source_file: str, volume: str, chapter: str, seen_ids: set) -> list[dict[str, Any]]:
    r"""Extract generation-before-reading prompt cards.

    Pattern: \begin{generatefirst}[Optional Title]
               Question text...
               \generateanswer{Optional model answer — shown on Anki back,
                               invisible in PDF.}
             \end{generatefirst}

    Card type: generatefirst
    Research: Slamecka & Graf (1978) generation effect — generating an answer
    (even incorrectly) produces stronger memory traces than reading.

    If a trailing ``\generateanswer{...}`` is present, its content becomes the
    Anki back; otherwise the back falls back to the retrieval-hint placeholder.
    """
    cards = []
    pattern = r'\\begin\{generatefirst\}(?:\[([^\]]*)\])?(.*?)\\end\{generatefirst\}'

    for match in re.finditer(pattern, content, re.DOTALL):
        title = (match.group(1) or "Predict Before Reading").strip()
        body = match.group(2).strip()
        prompt_raw, inline_answer = _strip_trailing_generateanswer(body)
        question = clean_latex(prompt_raw.strip())

        if not question or len(question) < 15:
            continue

        if inline_answer is not None:
            back = clean_latex(inline_answer)
        else:
            back = "(Answer from memory, then read the section to check.)"

        card_id = generate_card_id(
            volume=volume,
            chapter=chapter,
            card_type="GENERATE",
            title=title,
            body=question,
            los_id=None,
            seen_ids=seen_ids,
        )

        cards.append({
            'type': 'generatefirst',
            'id': card_id,
            'front': f"Before reading: {question}",
            'back': back,
            'los_id': None,
            'source': source_file,
            'tags': ['type:generatefirst', 'generation_effect'],
        })

    return cards


def _extract_balanced_braces(text: str, open_idx: int) -> tuple[int, int] | None:
    """Return ``(start, end)`` of the content inside braces beginning at ``open_idx``.

    ``open_idx`` must point at the opening ``{``. Returns ``None`` if unbalanced.
    The returned slice ``text[start:end]`` is the body; ``end`` is the index of
    the matching closing ``}``.
    """
    if open_idx >= len(text) or text[open_idx] != '{':
        return None
    depth = 1
    i = open_idx + 1
    start = i
    while i < len(text):
        ch = text[i]
        if ch == '\\':       # ``\{`` is a character, not a group; in ``\\{`` the group is real
            i += 2
            continue
        if ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                return start, i
        i += 1
    return None


_CHECKPOINTANSWER_RE = re.compile(r'\\checkpointanswer\s*\{')


def _strip_trailing_checkpointanswer(item_text: str) -> tuple[str, str | None]:
    r"""Split ``item_text`` into ``(question, answer_or_None)``.

    Looks for a trailing ``\checkpointanswer{...}`` with balanced braces. If
    present, returns the question (with the macro removed) and the answer body.
    Otherwise returns ``(item_text, None)``.
    """
    m = _CHECKPOINTANSWER_RE.search(item_text)
    if not m:
        return item_text, None
    brace_open = m.end() - 1
    span = _extract_balanced_braces(item_text, brace_open)
    if span is None:
        return item_text, None
    start, end = span
    answer = item_text[start:end].strip()
    question = item_text[: m.start()].rstrip()
    return question, answer


def _parse_item_list(body: str) -> tuple[list[str], list[str | None]]:
    r"""Return ``(item_bodies, los_brackets)`` parsed from an enumerate/itemize body.

    Nesting-aware: only ``\item`` markers at the OUTER list depth begin a new item;
    an ``\item`` inside a nested environment (e.g. a sub-list inside a checkpoint
    answer) stays part of its enclosing item. Tracks ``\begin{...}``/``\end{...}``
    depth to tell outer items from nested ones. For bodies with no nested
    environments this is identical to the previous flat regex parse — the only
    caller is ``extract_checkpoints``.
    """
    token_re = re.compile(r'\\begin\{[^}]*\}|\\end\{[^}]*\}|\\item(?![a-zA-Z])')
    recs: list[tuple[str, int, int, int]] = []  # (kind, start, end, depth_before)
    depth = 0
    for m in token_re.finditer(body):
        tok = m.group()
        if tok.startswith('\\begin'):
            recs.append(('begin', m.start(), m.end(), depth)); depth += 1
        elif tok.startswith('\\end'):
            recs.append(('end', m.start(), m.end(), depth)); depth -= 1
        else:  # \item
            recs.append(('item', m.start(), m.end(), depth))
    item_depths = [d for (k, _s, _e, d) in recs if k == 'item']
    if not item_depths:
        return [], []
    base = min(item_depths)
    tops = [(s, e) for (k, s, e, d) in recs if k == 'item' and d == base]
    # \end tokens that close a base-level list (pre-decrement depth == base).
    # Each item's content ends at the CLOSER of (the next top-level \item) and
    # (the \end that closes ITS own list). This excludes trailing junk after a
    # list (a \medskip / the \rule before "Answers:"), while still capturing
    # SIBLING lists at the same depth — a list that closes, some prose, then a
    # second \begin{...}\setcounter{enumi}{N}\item... — each in full, instead of
    # truncating everything at the first list's close.
    ends_at_base = [s for (k, s, _e, d) in recs if k == 'end' and d == base]
    items: list[str] = []
    los_brackets: list[str | None] = []
    for idx, (tstart, tend) in enumerate(tops):
        next_item = tops[idx + 1][0] if idx + 1 < len(tops) else len(body)
        list_close = next((es for es in ends_at_base if es > tstart), len(body))
        seg = body[tend:min(next_item, list_close)]
        # Mirror the old `\item\s*(?:[..]\s*)?` consumption: optional LOS bracket.
        lead = re.match(r'\s*(\[[^\]]*\])?\s*', seg)
        bracket = lead.group(1) if (lead and lead.group(1)) else None
        if lead:
            seg = seg[lead.end():]
        los_brackets.append(bracket)
        items.append(seg.strip())
    return items, los_brackets


# The right-aligned LOS tag that ends a checkpoint question: ``\hfill\textit{(TA-1.1, TA-1.2)}``.
# Any right-aligned italic note that names a LOS is the tag, whatever else it holds:
# "(LOS TA-1.1)", "(TA-1.1, 1.2)", "(TA-1.1--TA-1.3)". The LOS id is read from the same note.
_CHECKPOINT_LOS_TAG_RE = re.compile(r'\s*\\hfill\s*\\textit\{\s*(?:\((?:[^{}]*?\s)??[A-Z][A-Z0-9]*-[A-Z]?\d+\.\d[^{}]*\)'
                                    r'|(?:LOS[\s:]*)?[A-Z][A-Z0-9]*-\d+\.\d[^{}]*)\s*\}')


def extract_checkpoints(content: str, source_file: str, volume: str, chapter: str, seen_ids: set) -> list[dict[str, Any]]:
    r"""Extract checkpoint/self-check questions from tcolorbox environments.

    Two authoring patterns are supported, in priority order:

    1. **Inline per-item answer** — a trailing ``\checkpointanswer{A}`` macro
       following each ``\item Q`` body. Preferred for new content.
    2. **Paired Q/A enumerate blocks** — a question ``enumerate`` followed by
       ``\textbf{Answers:}`` and an answer ``enumerate`` (questions and
       answers paired positionally). Used by manning_llm_from_scratch.
    3. **Fallback placeholder** — when no answer is present, inject the
       legacy "Answer from memory, then verify" hint.

    Card type: checkpoint. Tags: retrieval_practice.

    Research basis: Roediger & Karpicke (2006) — single retrieval attempt
    produces 50% more long-term retention vs re-reading.
    """
    cards = []
    pattern = (
        r'(?:'
        r'\\begin\{tcolorbox\}\[checkpointbox.*?title\s*=\s*\{?([^}\]]+)\}?\](.*?)\\end\{tcolorbox\}'
        r'|'
        r'\\begin\{checkpointbox\}(.*?)\\end\{checkpointbox\}'
        r')'
    )

    for match in re.finditer(pattern, content, re.DOTALL):
        if match.group(1):
            title = match.group(1).strip().rstrip('}')
            body = match.group(2).strip()
        else:
            title = f"{chapter} Checkpoint"
            body = match.group(3).strip()

        # Split on "Answers:" marker if present; questions come from the first
        # half only, answers from the second half (pair by position).
        answers_split = re.split(
            r'\\textbf\s*\{\s*Answers?:\s*\}|\\paragraph\s*\{\s*Answers?:?\s*\}|\\subparagraph\s*\{\s*Answers?:?\s*\}',
            body,
            maxsplit=1,
        )
        question_body = answers_split[0]
        answer_body = answers_split[1] if len(answers_split) == 2 else None

        question_items, los_brackets = _parse_item_list(question_body)
        answer_items: list[str] = []
        if answer_body is not None:
            answer_items, _ = _parse_item_list(answer_body)

        for i, item_text in enumerate(question_items, 1):
            item_text = item_text.strip()
            question_raw, inline_answer = _strip_trailing_checkpointanswer(item_text)
            question = clean_latex(_CHECKPOINT_LOS_TAG_RE.sub('', question_raw).strip())
            if len(re.findall(r'[^\W_]', question)) < 2:  # an empty item; "Why BPE?" is a question
                continue

            # Priority: inline \checkpointanswer > paired enumerate > placeholder
            if inline_answer:
                back = clean_latex(inline_answer)
            elif i - 1 < len(answer_items):
                paired = answer_items[i - 1].strip()
                paired = clean_latex(paired) if paired else ""
                back = paired or (
                    f"Self-check from: {title}\n\n"
                    "(Answer from memory, then verify against the chapter text.)"
                )
            else:
                back = (
                    f"Self-check from: {title}\n\n"
                    "(Answer from memory, then verify against the chapter text.)"
                )

            los_id = None
            if i - 1 < len(los_brackets):
                bracket_content = los_brackets[i - 1]
                if bracket_content:
                    los_match = re.match(r'\[([A-Z0-9]+-[\d.]+)\]', bracket_content)
                    if los_match:
                        los_id = los_match.group(1)
            if not los_id:
                hfill_match = re.search(r'\\hfill\s*\\textit\{[^}]*?([A-Z0-9]+-[\d.]+)', item_text)
                if hfill_match:
                    los_id = hfill_match.group(1)

            card_id = generate_card_id(
                volume=volume,
                chapter=chapter,
                card_type="CHECKPOINT",
                title=f"{title} Q{i}",
                body=question,
                los_id=los_id,
                seen_ids=seen_ids,
            )

            tags = ['type:checkpoint', 'retrieval_practice']
            if los_id:
                tags.append(f'los:{los_id}')

            cards.append({
                'type': 'checkpoint',
                'id': card_id,
                'front': question,
                'back': back,
                'los_id': los_id,
                'source': source_file,
                'tags': tags,
            })

    return cards


def extract_orderings(content: str, source_file: str, volume: str, chapter: str, seen_ids: set) -> list[dict[str, Any]]:
    r"""Extract ordering (put-in-order) questions from LaTeX content.

    Pattern: \begin{ordering}[LOS-ID]
             prompt text
             \orderstep{step1}
             \orderstep{step2}
             \begin{solution}...\end{solution}
             \end{ordering}

    Solution block is INSIDE the environment.
    Only extracts orderings that have a solution block.
    """
    cards = []

    # Match entire ordering environment including optional [LOS-ID]
    env_pattern = r'\\begin\{ordering\}(?:\[([^\]]*)\])?(.*?)\\end\{ordering\}'

    for match in re.finditer(env_pattern, content, re.DOTALL):
        los_id = (match.group(1) or "").strip()
        body = match.group(2).strip()

        # Extract solution from inside the environment
        sol_match = re.search(r'\\begin\{solution\}(.*?)\\end\{solution\}', body, re.DOTALL)
        if not sol_match:
            continue
        solution_text = sol_match.group(1).strip()

        # Remove solution block from body to get prompt + steps
        body_no_sol = body[:sol_match.start()].strip()

        # Extract individual ordersteps
        step_pattern = r'\\orderstep\{([^}]+)\}'
        steps = [m.group(1).strip() for m in re.finditer(step_pattern, body_no_sol)]
        if not steps:
            continue

        # Prompt text is everything before the first \orderstep
        first_step_pos = re.search(r'\\orderstep\{', body_no_sol)
        prompt = body_no_sol[:first_step_pos.start()].strip() if first_step_pos else ""
        prompt_clean = clean_latex(prompt) if prompt else "Put these in the correct order:"

        # Build front: prompt + shuffled steps (as-written order IS the shuffled order)
        steps_clean = [clean_latex(s) for s in steps]
        front_lines = [prompt_clean, ""] + [f"- {s}" for s in steps_clean]
        front = "\n".join(front_lines)

        # Build back from solution
        back = clean_latex(solution_text)

        card_id = generate_card_id(
            volume=volume,
            chapter=chapter,
            card_type="ORDERING",
            title="",
            body=front,
            los_id=los_id,
            seen_ids=seen_ids
        )

        tags = ['type:ordering']
        if los_id:
            for single_los in los_id.split(','):
                single_los = single_los.strip()
                if single_los:
                    tags.append(f'los:{single_los.replace(" ", "_")}')

        cards.append({
            'type': 'ordering',
            'id': card_id,
            'front': keep_full(front, 800, card_id, 'front'),
            'back': keep_full(back, 1000, card_id, 'back'),
            'los_id': los_id if los_id else None,
            'source': source_file,
            'tags': tags
        })

    return cards


def extract_matchings(content: str, source_file: str, volume: str, chapter: str, seen_ids: set) -> list[dict[str, Any]]:
    r"""Extract matching (map items to categories) questions from LaTeX content.

    Pattern: \begin{matching}[LOS-ID]
             prompt text
             \matchpair{item}{category}
             \matchpair{item}{category}
             \begin{solution}...\end{solution}
             \end{matching}

    Solution block is INSIDE the environment.
    Only extracts matchings that have a solution block.
    """
    cards = []

    env_pattern = r'\\begin\{matching\}(?:\[([^\]]*)\])?(.*?)\\end\{matching\}'

    for match in re.finditer(env_pattern, content, re.DOTALL):
        los_id = (match.group(1) or "").strip()
        body = match.group(2).strip()

        # Extract solution from inside the environment
        sol_match = re.search(r'\\begin\{solution\}(.*?)\\end\{solution\}', body, re.DOTALL)
        if not sol_match:
            continue
        solution_text = sol_match.group(1).strip()

        # Remove solution block from body to get prompt + pairs
        body_no_sol = body[:sol_match.start()].strip()

        # Extract matchpairs
        pair_pattern = r'\\matchpair\{([^}]+)\}\{([^}]+)\}'
        pairs = [(m.group(1).strip(), m.group(2).strip())
                 for m in re.finditer(pair_pattern, body_no_sol)]
        if not pairs:
            continue

        # Prompt text is everything before the first \matchpair
        first_pair_pos = re.search(r'\\matchpair\{', body_no_sol)
        prompt = body_no_sol[:first_pair_pos.start()].strip() if first_pair_pos else ""
        prompt_clean = clean_latex(prompt) if prompt else "Match each item to its category:"

        # Build front: prompt + items with their targets
        items_clean = [(clean_latex(item), clean_latex(cat)) for item, cat in pairs]
        front_lines = [prompt_clean, ""]
        for item, cat in items_clean:
            front_lines.append(f"- {item} -> ???")
        front_lines.append("")
        front_lines.append("**Categories:** " + " | ".join(cat for _, cat in items_clean))
        front = "\n".join(front_lines)

        # Build back from solution
        back = clean_latex(solution_text)

        card_id = generate_card_id(
            volume=volume,
            chapter=chapter,
            card_type="MATCHING",
            title="",
            body=front,
            los_id=los_id,
            seen_ids=seen_ids
        )

        tags = ['type:matching']
        if los_id:
            for single_los in los_id.split(','):
                single_los = single_los.strip()
                if single_los:
                    tags.append(f'los:{single_los.replace(" ", "_")}')

        cards.append({
            'type': 'matching',
            'id': card_id,
            'front': keep_full(front, 800, card_id, 'front'),
            'back': keep_full(back, 1000, card_id, 'back'),
            'los_id': los_id if los_id else None,
            'source': source_file,
            'tags': tags
        })

    return cards


def _term_key(front: str) -> str:
    """Normal form of a term card's front: "Define: Fine-tuning" and "Define: fine tuning" match.

    Math is compared as written: ``$x-y$`` and ``$x y$`` are different terms.
    """
    # A front may be raw LaTeX ("95\% CI") or cleaned text ("95% CI"); a bare % is not a comment here.
    raw = re.sub(r'(?<!\\)%', r'\\%', re.sub(r'^Define:\s*', '', front))
    parts = re.split(r'(\$[^$]*\$|\\\(.*?\\\))', clean_latex(raw))
    prose = lambda text: re.sub(r'[\s\-\u2010-\u2015_]+', ' ', re.sub(r'["\'“”‘’`*]', '', text.lower()))
    return ' '.join(''.join(part if i % 2 else prose(part) for i, part in enumerate(parts)).split()).strip(' .')


def drop_glossary_duplicates(results: list[dict[str, Any]]) -> tuple[int, int]:
    """Drop glossary term cards whose term also has a module term card.

    Both cards ask "Define: X", so the learner would review the same front twice,
    often with two wordings of the answer. The module card wins: it carries the
    LOS context. Two exceptions: a module back shared by several terms is a
    placeholder ("A core concept ... as described in this chapter."), and an empty
    one defines nothing; neither displaces a real definition. Returns ``(dropped, dropped with a different back)``.
    """
    def is_glossary(card: dict[str, Any]) -> bool:
        # The glossary is an appendix (``C_glossary.tex``); a numbered chapter about
        # glossaries (``05_m5_building_a_glossary.tex``) is a module.
        stem = Path(card['source']).stem.lower()
        return 'glossary' in stem and not stem[:1].isdigit()

    def defines(card: dict[str, Any]) -> bool:
        return card['type'] == 'term' or (card['type'] == 'termbi' and card['front'].startswith('Define:'))

    def body(card: dict[str, Any]) -> str:
        return re.sub(r'\W+', '', card['back']).lower()

    module_backs: dict[str, set[str]] = {}
    for result in results:
        for card in result['cards']:
            if defines(card) and not is_glossary(card) and body(card):  # an empty definition defines nothing
                module_backs.setdefault(_term_key(card['front']), set()).add(body(card))
    terms_per_back = Counter(back for backs in module_backs.values() for back in backs)
    module_backs = {term: real for term, backs in module_backs.items()
                    if (real := {back for back in backs if terms_per_back[back] == 1})}

    dropped = differing = 0
    for result in results:
        kept = []
        for card in result['cards']:
            backs = module_backs.get(_term_key(card['front'])) if card['type'] == 'term' and is_glossary(card) else None
            if backs is None:
                kept.append(card)
                continue
            dropped += 1
            differing += body(card) not in backs
        result['cards'] = kept
    return dropped, differing


def deduplicate_cards(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Remove duplicate cards within a volume (keep first occurrence)."""
    seen_ids = set()
    unique_cards = []
    duplicates_removed = 0

    for card in cards:
        card_id = card.get('id', '')
        if card_id not in seen_ids:
            seen_ids.add(card_id)
            unique_cards.append(card)
        else:
            duplicates_removed += 1

    if duplicates_removed > 0:
        print(f"  Removed {duplicates_removed} duplicate cards", file=sys.stderr)

    return unique_cards


def process_file(filepath: Path, seen_ids: set) -> dict[str, Any]:
    """Process a single LaTeX file and extract all card types.

    Args:
        filepath: Path to LaTeX file
        seen_ids: Set of already-used card IDs (for collision detection across files)
    """
    content = filepath.read_text(encoding='utf-8')

    # Strip LaTeX comments before regex extraction so that scaffold-template
    # examples (e.g. ``% \term[DFS-G]{Term Name}{Definition}``) inside
    # ``C_glossary.tex`` placeholders are not extracted as real cards.
    # A listing keeps its lines (``%matplotlib inline``), and an inline comment goes too:
    # ``% \begin{solution}`` at the end of a line is no solution.
    content = _strip_comments(content)

    # Extract volume and chapter from filepath
    volume, chapter = extract_volume_chapter(filepath)
    global _id_scope
    _id_scope = id_scope(filepath, volume)

    # Source includes volume prefix for clarity (e.g., "vol1/04_sample_size.tex")
    source = f"{volume}/{filepath.name}"

    cards = []
    cards.extend(extract_terms(content, source, volume, chapter, seen_ids))
    cards.extend(extract_redflags(content, source, volume, chapter, seen_ids))
    cards.extend(extract_problems(content, source, volume, chapter, seen_ids))
    cards.extend(extract_vignettes(content, source, volume, chapter, seen_ids))
    cards.extend(extract_interview_contexts(content, source, volume, chapter, seen_ids))

    # Vol 0 Quick Reference environments (also useful in cheat sheets)
    cards.extend(extract_formulacards(content, source, volume, chapter, seen_ids))
    # Math-reference environments: definition/proposition/theorem
    cards.extend(extract_mathdefs(content, source, volume, chapter, seen_ids))
    cards.extend(extract_propositions(content, source, volume, chapter, seen_ids))
    cards.extend(extract_theorems(content, source, volume, chapter, seen_ids))
    cards.extend(extract_sixtysec(content, source, volume, chapter, seen_ids))
    cards.extend(extract_keyconcepts(content, source, volume, chapter, seen_ids))
    cards.extend(extract_pitfalls(content, source, volume, chapter, seen_ids))
    cards.extend(extract_decisiontrees(content, source, volume, chapter, seen_ids))
    cards.extend(extract_interviewtips(content, source, volume, chapter, seen_ids))

    # Drill environments (speed drill Q&A)
    cards.extend(extract_drills(content, source, volume, chapter, seen_ids))

    # Actuarial bridge environments (SOA-to-DS mappings)
    cards.extend(extract_actuarialbridges(content, source, volume, chapter, seen_ids))

    # Vol_meta_tech_screen specific environments
    cards.extend(extract_clozeterms(content, source, volume, chapter, seen_ids))
    cards.extend(extract_termbi(content, source, volume, chapter, seen_ids))
    cards.extend(extract_levelcards(content, source, volume, chapter, seen_ids))
    cards.extend(extract_comparisoncards(content, source, volume, chapter, seen_ids))
    cards.extend(extract_comparisoncards3(content, source, volume, chapter, seen_ids))
    cards.extend(extract_starstories(content, source, volume, chapter, seen_ids))
    cards.extend(extract_paradoxes(content, source, volume, chapter, seen_ids))

    # Generation-before-reading prompts (generation effect)
    cards.extend(extract_generatefirst(content, source, volume, chapter, seen_ids))

    # Checkpoint / self-check questions (retrieval practice)
    cards.extend(extract_checkpoints(content, source, volume, chapter, seen_ids))

    # Cert-prep environments (ordering, matching)
    cards.extend(extract_orderings(content, source, volume, chapter, seen_ids))
    cards.extend(extract_matchings(content, source, volume, chapter, seen_ids))
    _id_scope = None

    # Get company tags for this file
    company_tags = extract_company_tags(content)

    # Add company tags, actuarial notes, scaffolding level, and check quality
    for card in cards:
        # Apply the file-global company tags only to cards that did not already
        # scope their own (interview cards each carry their own role line). Use a
        # per-card list copy so PyYAML does not emit a shared &id001/*id001 anchor.
        if not card.get('company_tags'):
            card['company_tags'] = list(company_tags)
            card['tags'].extend([f'company:{tag}' for tag in company_tags])
        check_generic_front(card)  # Warn on generic fronts

        # Default scaffolding_level from card type (honors pre-existing overrides)
        apply_scaffolding_level(card)

        # Add actuarial embedded note if matching mapping exists
        # (skip actuarialbridge cards - they're already actuarial content)
        if card.get('type') != 'actuarialbridge':
            add_actuarial_note_to_card(card, volume)

    return {
        'source': str(filepath),
        'volume': volume,
        'chapter': chapter,
        'cards': cards,
        'company_tags': company_tags
    }


def _load_guide_qa(*starts: Path) -> dict[str, Any]:
    """The guide's ``guide_qa.yaml``: the first one found at or above each of ``starts`` in turn.

    Callers pass the folder of the first input file, then the output folder: the
    chapters say which guide this is, wherever the cards are written. {} if there is
    none, or it is broken, or it is not a mapping.
    """
    for start in starts:
        folder = start.resolve()
        for candidate in (folder / 'guide_qa.yaml', *(parent / 'guide_qa.yaml' for parent in folder.parents)):
            if not candidate.is_file():
                continue
            try:
                with open(candidate, encoding='utf-8') as f:
                    data = yaml.safe_load(f) or {}
            except Exception as exc:  # noqa: BLE001 — fall back to defaults, visibly
                warn_audit_error("extract_cards.guide_qa", candidate, exc)
                return {}
            if not isinstance(data, dict):
                warn_audit_error("extract_cards.guide_qa", candidate, TypeError("guide_qa.yaml is not a mapping"))
                return {}
            return data
    return {}


def _qa_section(qa: dict[str, Any], key: str) -> dict[str, Any]:
    """``qa[key]`` when it is a mapping, else {} (``cards: true`` must not crash the run)."""
    section = qa.get(key)
    return section if isinstance(section, dict) else {}


def _resolve_tikz_setting(cli_choice: str, *starts: Path) -> bool:
    """Resolve the --render-tikz CLI choice to True/False.

    "on"/"off" are explicit. "auto" reads `guide_qa.yaml.cards.render_tikz`
    from the guide's root directory. Absent file or absent key -> False.
    """
    if cli_choice != 'auto':
        return cli_choice == 'on'
    return bool(_qa_section(_load_guide_qa(*starts), 'cards').get('render_tikz', False))


def _los_prefix_mismatch(declared: str, cards: list[dict[str, Any]]) -> str | None:
    """The LOS prefix most cards use, when it is not the declared one."""
    used = Counter(m.group(1) for c in cards if (m := re.match(r'([A-Z][A-Z0-9]*)-\d', c.get('los_id') or '')))
    if not used:
        return None
    prefix = used.most_common(1)[0][0]
    return prefix if prefix.lower() != declared.lower() else None


def main():
    parser = argparse.ArgumentParser(
        description='Extract card definitions from LaTeX chapters'
    )
    parser.add_argument(
        'files',
        nargs='+',
        help='LaTeX files to process (glob patterns supported)'
    )
    parser.add_argument(
        '-o', '--output',
        required=True,
        help='Output directory for YAML files'
    )
    parser.add_argument(
        '--verbose',
        action='store_true',
        help='Print detailed extraction info'
    )
    parser.add_argument(
        '--id-prefix',
        help='Prefix of the card IDs (default: guide_qa.yaml los.prefix, in lower case)'
    )
    parser.add_argument(
        '--render-tikz',
        choices=['auto', 'on', 'off'],
        default='auto',
        help='Render tikzpicture blocks in card content to PNGs. '
             '"auto" (default) reads guide_qa.yaml.cards.render_tikz '
             '(off if absent). "on"/"off" force the behavior.'
    )

    args = parser.parse_args()

    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)

    # --- Configure TikZ rendering (opt-in per guide) ------------------------
    # `render_tikz: true` in the guide's guide_qa.yaml enables; everything else
    # uses the placeholder fallback (current fleet-wide behavior).
    qa_starts = (Path(args.files[0]).parent, output_dir)
    tikz_enabled = _resolve_tikz_setting(args.render_tikz, *qa_starts)
    if tikz_enabled:
        figures_dir = output_dir / 'figures'
        configure_tikz_rendering(enabled=True, output_dir=figures_dir)
        if args.verbose:
            print(f"TikZ rendering: ENABLED (figures -> {figures_dir})")
    else:
        configure_tikz_rendering(enabled=False)

    # Card IDs start with the guide's LOS prefix
    global _id_prefix, _legacy_prefix
    declared_prefix = args.id_prefix or _qa_section(_load_guide_qa(*qa_starts), 'los').get('prefix')
    _id_prefix = str(declared_prefix).lower() if declared_prefix else None
    _legacy_prefix = Path(args.files[0]).parts[0] if len(Path(args.files[0]).parts) > 1 else None
    if _legacy_prefix in ('.', '..', 'shared', 'scripts', 'output', '/', 'cards'):
        _legacy_prefix = None
    _legacy_seen.clear()
    _legacy_ids.clear()
    if args.verbose:
        print(f"Card ID prefix: {_id_prefix}")

    results: list[tuple[Path, dict[str, Any]]] = []  # (output file, extraction result)
    total_terms = 0
    total_redflags = 0
    total_problems = 0
    total_vignettes = 0
    total_interviews = 0
    total_actuarial_notes = 0  # Cards with embedded actuarial notes

    # Track seen IDs across all files for collision detection
    seen_ids: set[str] = set()

    for file_pattern in args.files:
        for filepath in Path('.').glob(file_pattern) if '*' in file_pattern else [Path(file_pattern)]:
            if not filepath.exists():
                print(f"Warning: File not found: {filepath}", file=sys.stderr)
                continue

            if args.verbose:
                print(f"Processing: {filepath}")

            result = process_file(filepath, seen_ids)

            output_file = output_dir / f"{filepath.stem}_cards.yml"
            if not result['cards'] and output_file.exists():
                # The source used to yield cards and no longer does: an old file left in
                # place would disagree with all_cards.yml.
                results.append((output_file, result))
            if result['cards']:

                # Preserve existing los_id values from previous extraction
                # This prevents los_id assigned via fix_vol*.py from being lost
                # IMPORTANT: Must happen BEFORE adding to all_cards for consistency
                existing_los_ids = load_existing_los_ids(output_file)
                los_preserved_count = 0
                for card in result['cards']:
                    preserved = existing_los_ids.get(card['id']) or existing_los_ids.get(_legacy_ids.get(card['id']))
                    if not card.get('los_id') and preserved:
                        card['los_id'] = preserved
                        los_preserved_count += 1
                        # Also update tags to include the preserved los_id
                        los_tag = f"los:{card['los_id'].replace(' ', '_')}"
                        if los_tag not in card.get('tags', []):
                            card['tags'].append(los_tag)

                if args.verbose and los_preserved_count > 0:
                    print(f"  Preserved {los_preserved_count} existing los_id values")

                # Populate `figures:` from rendered <img src="..."> tags, if any.
                # Only sets the key when figures exist → backward-compat: cards
                # without TikZ produce byte-identical YAML.
                if tikz_enabled:
                    for card in result['cards']:
                        back = card.get('back', '')
                        if back:
                            figs = extract_figures_from_back(back)
                            if figs:
                                card['figures'] = figs

                results.append((output_file, result))

    glossary_dropped, glossary_differing = drop_glossary_duplicates([r for _, r in results])
    interview_fronts = Counter(c['front'] for _, r in results for c in r['cards'] if c['type'] == 'interview')
    _generic_front_warnings.extend(
        f"Interview front used by {n} cards: {front}" for front, n in interview_fronts.items() if n > 1)

    all_cards = []
    for output_file, result in results:
        all_cards.extend(result['cards'])

        # Count by type
        for card in result['cards']:
            if card['type'] == 'term':
                total_terms += 1
            elif card['type'] == 'redflag':
                total_redflags += 1
            elif card['type'] == 'problem':
                total_problems += 1
            elif card['type'] == 'vignette':
                total_vignettes += 1
            elif card['type'] == 'interview':
                total_interviews += 1
            # Count cards with actuarial notes
            if card.get('actuarial_mapping'):
                total_actuarial_notes += 1

        # Write per-file YAML
        with open(output_file, 'w', encoding='utf-8') as f:
            yaml.dump(result, f, Dumper=CardDumper, default_flow_style=False, allow_unicode=True, width=1000)

        if args.verbose:
            print(f"  {output_file.name}: {len(result['cards'])} cards")

    # Deduplicate cards within volume
    original_count = len(all_cards)
    all_cards = deduplicate_cards(all_cards)
    dedup_count = original_count - len(all_cards)

    # Count all card types dynamically (including Vol 0 types)
    type_counts: dict[str, int] = {}
    for card in all_cards:
        card_type = card['type']
        type_counts[card_type] = type_counts.get(card_type, 0) + 1

    # Write combined YAML
    combined_file = output_dir / "all_cards.yml"
    with open(combined_file, 'w', encoding='utf-8') as f:
        yaml.dump({
            'total': len(all_cards),
            'by_type': type_counts,
            'cards': all_cards
        }, f, Dumper=CardDumper, default_flow_style=False, allow_unicode=True, width=1000)

    print(f"Extracted {len(all_cards)} cards total:")
    for card_type, count in sorted(type_counts.items()):
        print(f"  - {card_type}: {count}")
    if dedup_count > 0:
        print(f"  - Duplicates removed: {dedup_count}")
    if glossary_dropped:
        print(f"  - Glossary cards dropped (a module defines the term): {glossary_dropped}, "
              f"{glossary_differing} with a different back")
    if total_actuarial_notes > 0:
        print(f"  📊 Actuarial notes embedded: {total_actuarial_notes}")
    print(f"Output: {combined_file}")

    # Report quality warnings
    has_warnings = False
    if _missing_solution_warnings:
        has_warnings = True
        print(f"\n⚠️  Problems with no solution of their own, no card made ({len(_missing_solution_warnings)}):", file=sys.stderr)
        for where in _missing_solution_warnings:
            print(f"  - {where}", file=sys.stderr)
    if _empty_drill_warnings:
        has_warnings = True
        print(f"\n⚠️  Drills with a part missing ({len(_empty_drill_warnings)}):", file=sys.stderr)
        for where in _empty_drill_warnings:
            print(f"  - {where}", file=sys.stderr)
    if _id_collision_warnings:
        has_warnings = True
        print(f"\n⚠️  ID Collisions ({len(_id_collision_warnings)}):", file=sys.stderr)
        for warning in _id_collision_warnings[:10]:
            print(f"  {warning}", file=sys.stderr)
        if len(_id_collision_warnings) > 10:
            print(f"  ... and {len(_id_collision_warnings) - 10} more", file=sys.stderr)

    used_prefix = _los_prefix_mismatch(_id_prefix, all_cards) if _id_prefix else None
    if used_prefix:
        has_warnings = True
        print(f"\n⚠️  guide_qa.yaml los.prefix is {_id_prefix.upper()} but the chapters use {used_prefix}; "
              "the card IDs use the former", file=sys.stderr)

    if _difficulty_warnings:
        has_warnings = True
        print(f"\n⚠️  Unknown problem difficulty ({len(_difficulty_warnings)}):", file=sys.stderr)
        for warning in _difficulty_warnings[:10]:
            print(f"  {warning}", file=sys.stderr)

    written_ids = {card['id'] for card in all_cards}
    long_fields = [w for w in _long_field_warnings if w[0] in written_ids]  # not the dropped glossary cards
    if long_fields:
        has_warnings = True
        print(f"\n⚠️  Long fields, kept in full ({len(long_fields)}); consider splitting the source:",
              file=sys.stderr)
        for card_id, field, length, limit in long_fields:
            print(f"  {card_id} {field}: {length} chars (limit {limit})", file=sys.stderr)

    if _generic_front_warnings:
        has_warnings = True
        print(f"\n⚠️  Generic Fronts ({len(_generic_front_warnings)}):", file=sys.stderr)
        for warning in _generic_front_warnings[:10]:
            print(f"  {warning}", file=sys.stderr)
        if len(_generic_front_warnings) > 10:
            print(f"  ... and {len(_generic_front_warnings) - 10} more", file=sys.stderr)
        print("\nRun: python scripts/fix_generic_fronts.py --apply", file=sys.stderr)

    if has_warnings:
        print("\n⚠️  Quality issues found. Review warnings above.", file=sys.stderr)


if __name__ == '__main__':
    main()
