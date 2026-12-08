"""Tests para helpers de identidad."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from config import Config
from cogs.identity import IdentityCog


class TestBuildNickname:
    def test_no_prefix(self):
        assert IdentityCog._build_nickname("", "Kaizer") == "Kaizer"

    def test_with_prefix(self):
        assert IdentityCog._build_nickname("[LH]", "Kaizer") == "[LH] Kaizer"

    def test_with_long_name(self):
        name = "KaizerenriqueElEternoYLegendario"
        result = IdentityCog._build_nickname("[LH]", name)
        assert len(result) <= 32

    def test_prefix_too_long(self):
        result = IdentityCog._build_nickname("[SUPERLONG]", "X", max_len=8)
        assert len(result) <= 8

    def test_exact_32_chars(self):
        name = "A" * 26
        assert len(IdentityCog._build_nickname("[ABC]", name)) == 32

    def test_33_chars_truncates(self):
        name = "A" * 27
        result = IdentityCog._build_nickname("[ABC]", name)
        assert len(result) == 32
        assert result == f"[ABC] {'A' * 26}"


class TestNormalizeDecision:
    def test_linhir_guild_is_member_even_if_api_says_allied(self, monkeypatch):
        monkeypatch.setattr(Config, "GUILD_NAME", "Linhir")
        assert IdentityCog._normalize_decision(
            "allied", {"guild_name": " linhir "}
        ) == "member"

    def test_other_guild_keeps_allied_decision(self, monkeypatch):
        monkeypatch.setattr(Config, "GUILD_NAME", "Linhir")
        assert IdentityCog._normalize_decision(
            "allied", {"guild_name": "Otra guild"}
        ) == "allied"

    def test_missing_guild_keeps_api_decision(self, monkeypatch):
        monkeypatch.setattr(Config, "GUILD_NAME", "Linhir")
        assert IdentityCog._normalize_decision("public", {}) == "public"