import socket
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def sample_xml() -> bytes:
    return (FIXTURES / "sample_index.xml").read_bytes()


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Fail fast if a test forgets to fake a network call: the suite must run offline."""
    def refuse(*args, **kwargs):
        raise RuntimeError("tests must not open network connections; fake http.get instead")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
