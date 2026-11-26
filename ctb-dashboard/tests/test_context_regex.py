"""extract_context_percent must match the ASCII OMC HUD (ctx:[#---]NN%), the
block-glyph HUD it always supported, the bare form, and the native
'Context left until auto-compact' fallback."""

from ctb_dashboard.state_detector import SessionStateAnalyzer


def _analyzer():
    return SessionStateAnalyzer()


def test_ascii_hud_hash_dash_glyphs():
    screen = "[OMC#5.1.0L] some/path ctx:[######----]56%"
    assert _analyzer().extract_context_percent(screen) == 56


def test_block_glyph_hud_still_matches():
    screen = "[OMC#5.1.0L] some/path ctx:[████░░░░░░]40%"
    assert _analyzer().extract_context_percent(screen) == 40


def test_bare_percentage():
    screen = "[OMC#5.1.0L] some/path ctx:67%"
    assert _analyzer().extract_context_percent(screen) == 67


def test_native_fallback_returns_used_not_remaining():
    screen = "Context left until auto-compact: 30%"
    assert _analyzer().extract_context_percent(screen) == 70


def test_none_when_absent():
    assert _analyzer().extract_context_percent("no ctx marker here") is None


# Codex (user report 2026-11-26: Codex chips showed no context at all). Its
# footer says what is LEFT; the chip shows what is used, like Claude's.

def test_codex_footer_reads_as_used():
    screen = ("› Ask Codex to do anything\n\n"
              "  Context 53% left · weekly 70% left · 129K used · GPT-6-Astra high · ~/projects/proposal\n"
              "  ← for agents · ? for shortcuts")
    assert _analyzer().extract_context_percent(screen) == 47


def test_codex_weekly_quota_is_not_the_context():
    screen = "  weekly 70% left · 129K used · GPT-6-Astra high"
    assert _analyzer().extract_context_percent(screen) is None


def test_the_codex_fixture_footers():
    from pathlib import Path
    fx = Path(__file__).parent / "fixtures" / "codex"
    assert _analyzer().extract_context_percent((fx / "idle_statusline_no_cwd.txt").read_text()) in (0, 1)
