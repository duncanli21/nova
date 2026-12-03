"""Shared by the tailscale tests: the plugin's folder and the names the fakes use."""

from pathlib import Path

import pytest

FOLDER = Path(__file__).resolve().parent.parent
# A tailnet name and a login shaped like real ones, taken from no real tailnet or account.
HOST = "nova.example.ts.net"
OWNER = "owner@example.com"


@pytest.fixture
def fake_binary(tmp_path) -> str:
    """A stand-in for the `tailscale` program: the load check only asks that it exists."""
    binary = tmp_path / "tailscale"
    binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    binary.chmod(0o755)
    return str(binary)


def socket_of(ctx) -> Path:
    """the socket the plugin asks core for: in its own data folder"""
    return ctx.data_dir / "ingress" / "ingress.sock"
