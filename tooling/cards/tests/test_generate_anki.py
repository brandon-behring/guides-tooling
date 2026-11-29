

def test_section_sign_keeps_the_space_after_empty_braces_and_ignores_line_breaks():
    from tooling.cards.generate_anki import convert_latex_to_anki
    assert "See § for details" in convert_latex_to_anki(r"See \S{} for details")
    assert "§3.2" in convert_latex_to_anki(r"See \S~3.2 for details")
    assert "§" not in convert_latex_to_anki(r"Line one\\Set two") and "…" not in convert_latex_to_anki(r"Line one\\dots two")
