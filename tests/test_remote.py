"""Tests for git-remote-pandora's side of git's remote-helper protocol."""

import io

import pytest

from pandora import Error
from pandora.remote import main, serve


def talk(lines: bytes) -> tuple[str | None, bytes]:
    """Feed `lines` to the helper as git would: the service it connects to, and its replies."""
    out = io.BytesIO()
    return serve(io.BytesIO(lines), out), out.getvalue()


def test_capabilities_then_connect():
    service, out = talk(b"capabilities\nconnect git-upload-pack\n")
    assert service == "git-upload-pack"
    assert out == b"connect\n\n\n"  # capability list, blank end, then connect's ok


def test_connect_receive_pack():
    assert talk(b"connect git-receive-pack\n")[0] == "git-receive-pack"


def test_eof_or_blank_line_ends_without_service():
    assert talk(b"")[0] is None
    assert talk(b"capabilities\n\n")[0] is None


def test_option_is_unsupported():
    service, out = talk(b"option verbosity 1\nconnect git-upload-pack\n")
    assert service == "git-upload-pack"
    assert out.startswith(b"unsupported\n")


@pytest.mark.parametrize(
    "lines", [b"connect sh\n", b"connect git-upload-pack x\n", b"list\n"]
)
def test_refuses_other_commands(lines):
    with pytest.raises(Error):
        talk(lines)


@pytest.mark.parametrize("argv", [[], ["pandora"], ["pandora", "x", "y"]])
def test_main_refuses_other_than_two_arguments(argv, capsys):
    assert main(argv) == 1
    assert "usage: git-remote-pandora" in capsys.readouterr().err
