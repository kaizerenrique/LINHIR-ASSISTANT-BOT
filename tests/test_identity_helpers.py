"""Tests para helpers y aplicación de roles de identidad."""

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from api_client import APIClient
from cogs.identity import IdentityCog
from config import Config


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


# ===================================================================== #
#                     Aplicación de roles por estado                    #
# ===================================================================== #

class _Role:
    def __init__(self, role_id: int, name: str):
        self.id = role_id
        self.name = name

    def __repr__(self) -> str:
        return f"<Role {self.name}>"


LINHIR = _Role(1001, "Linhir")
PUBLICO = _Role(1002, "Publico")
HRL = _Role(1003, "HRL")
ALLIED = _Role(2001, "Aliado")
ALL_ROLES = (LINHIR, PUBLICO, HRL, ALLIED)


class _Guild:
    def get_role(self, role_id):
        return next((r for r in ALL_ROLES if r.id == role_id), None)


class _Member:
    def __init__(self, roles):
        self.roles = list(roles)
        self.nick = None
        self.guild = _Guild()

    async def edit(self, nick=None, **_):
        self.nick = nick

    async def add_roles(self, *roles, **_):
        for role in roles:
            if role not in self.roles:
                self.roles.append(role)

    async def remove_roles(self, *roles, **_):
        self.roles = [r for r in self.roles if r not in roles]


@pytest.fixture
def role_config(monkeypatch):
    monkeypatch.setattr(Config, "LINHIR_ROLE_ID", LINHIR.id)
    monkeypatch.setattr(Config, "PUBLICO_ROLE_ID", PUBLICO.id)
    monkeypatch.setattr(Config, "HRL_ROLE_ID", HRL.id)
    monkeypatch.setattr(Config, "NICKNAME_PREFIX", "[LH]")
    monkeypatch.setattr(IdentityCog, "_allied_roles_cache", set())
    monkeypatch.setattr(IdentityCog, "_allied_cache_ts", 0.0)


def _cog_with_allied_ids(allied_ids):
    cog = IdentityCog(bot=None)

    async def fake_allied_ids():
        return set(allied_ids)

    cog._get_allied_role_ids = fake_allied_ids
    return cog


class TestAlliedRoleList:
    def test_excludes_base_roles(self, monkeypatch, role_config):
        async def fake_allied_guilds():
            return {
                "success": True,
                "guilds": [
                    {"discord_role_id": str(LINHIR.id)},
                    {"discord_role_id": str(PUBLICO.id)},
                    {"discord_role_id": str(HRL.id)},
                    {"discord_role_id": str(ALLIED.id)},
                ],
            }, 200

        monkeypatch.setattr(APIClient, "get_allied_guilds", fake_allied_guilds)

        cog = IdentityCog(bot=None)
        assert asyncio.run(cog._get_allied_role_ids()) == {ALLIED.id}


class TestRoleApplication:
    def test_role_in_add_and_remove_lists_is_kept(self, role_config):
        cog = _cog_with_allied_ids(set())
        member = _Member([LINHIR])

        actions = asyncio.run(
            cog._apply_role_changes(member, "Test", [LINHIR, PUBLICO], [LINHIR], "test")
        )

        assert set(member.roles) == {LINHIR, PUBLICO}
        assert actions["roles_removed"] == []

    def test_member_keeps_linhir_when_api_marks_it_as_allied(self, role_config):
        cog = _cog_with_allied_ids({LINHIR.id, ALLIED.id})
        member = _Member([LINHIR, PUBLICO, HRL, ALLIED])

        actions = asyncio.run(cog._apply_member(member, {"name": "Test", "guild_name": "Linhir"}))

        assert set(member.roles) == {LINHIR, PUBLICO, HRL}
        assert actions["roles_removed"] == [ALLIED.name]

    def test_member_update_is_idempotent(self, role_config):
        cog = _cog_with_allied_ids({LINHIR.id, ALLIED.id})
        member = _Member([LINHIR, PUBLICO, HRL])

        for _ in range(3):
            asyncio.run(cog._apply_member(member, {"name": "Test"}))

        assert set(member.roles) == {LINHIR, PUBLICO, HRL}

    def test_allied_guild_swaps_linhir_for_new_guild(self, role_config):
        cog = _cog_with_allied_ids({LINHIR.id, ALLIED.id})
        member = _Member([LINHIR, PUBLICO, HRL, ALLIED])
        allied = {"discord_role_id": str(ALLIED.id), "tag": "AL", "guild_name": "Aliado"}

        asyncio.run(cog._apply_allied(member, {"name": "Test"}, allied))

        assert set(member.roles) == {PUBLICO, HRL, ALLIED}

    def test_allied_decision_for_linhir_itself_keeps_linhir(self, role_config):
        cog = _cog_with_allied_ids(set())
        member = _Member([LINHIR, PUBLICO, HRL])
        allied = {"discord_role_id": str(LINHIR.id), "tag": "LH", "guild_name": "Linhir"}

        asyncio.run(cog._apply_allied(member, {"name": "Test"}, allied))

        assert set(member.roles) == {LINHIR, PUBLICO, HRL}

    def test_public_removes_linhir_and_hrl(self, role_config):
        cog = _cog_with_allied_ids({ALLIED.id})
        member = _Member([LINHIR, PUBLICO, HRL, ALLIED])

        asyncio.run(cog._apply_public(member, {"name": "Test"}))

        assert set(member.roles) == {PUBLICO}
