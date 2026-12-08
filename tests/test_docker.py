"""Tests for the docker CLI wrapper: what a failed build reports."""

import pytest

from pandora import Error, docker


def test_failed_build_reports_the_end_of_its_output():
    argv = ["sh", "-c", 'for i in $(seq 100); do echo "line $i" >&2; done; exit 1']
    with pytest.raises(Error) as e:
        docker.build(argv)
    assert "line 100" in str(e.value)
    assert "line 50\n" not in str(e.value)
