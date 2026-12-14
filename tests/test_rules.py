"""The free, public, rule-based normalizer (no auth, no model, no DB)."""
from __future__ import annotations

import pytest

from tispell import rules


def test_normalize_collapses_space_before_shad_and_double_tsheg():
    out = rules.normalize_text("ཐུག །  འདི་་")
    assert "ཐུག།" in out
    assert "་་" not in out


def test_space_between_tibetan_becomes_tsheg():
    assert rules.normalize_text("འདིའི ལུང") == "འདིའི་ལུང"


def test_check_text_reports_changed():
    r = rules.check_text("ཐུག །")
    assert r["changed"] is True
    assert r["normalized"] == "ཐུག།"


def test_check_text_reports_clean():
    r = rules.check_text("ཐུག།")
    assert r["changed"] is False


def test_empty_input_is_empty():
    assert rules.normalize_text("   ") == ""
    assert rules.check_text("")["normalized"] == ""


# --- HTTP seam: must be reachable WITHOUT authentication ---
def test_rules_check_endpoint_is_public(client):
    resp = client.post("/api/rules/check", json={"text": "ཐུག །"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["normalized"] == "ཐུག།"
    assert body["changed"] is True


def test_rules_check_rejects_oversized_text(client):
    resp = client.post("/api/rules/check", json={"text": "ཀ" * 20001})
    assert resp.status_code == 413


# --- particle correction (needs the tibetan_particles package on this machine) ---
def test_particle_correction_when_package_available():
    """The genitive particle གི after a da-suffix becomes ཀྱི.

    Skips where the org's tibetan_particles package can't be loaded (e.g. CI
    without it installed); the free checker degrades to normalization there.
    """
    if rules._load_particles() is None:
        pytest.skip("tibetan_particles package not available")
    assert rules.fix_particles("ཆོས་གི་དོན།") == "ཆོས་ཀྱི་དོན།"
    assert rules.check_text("ཆོས་གི་དོན།")["normalized"] == "ཆོས་ཀྱི་དོན།"


def test_fix_particles_never_raises_on_bad_input():
    # Empty / whitespace returns unchanged, with or without the package.
    assert rules.fix_particles("") == ""
    assert rules.fix_particles("   ") == "   "
