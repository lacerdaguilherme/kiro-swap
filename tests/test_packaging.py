"""The sdist ships only the source, tests, the docs, READMEs (English and Portuguese), CHANGELOG, CONTRIBUTING, LICENSE and pyproject: no .context/, CLAUDE.md or AGENT(S).md."""

from pathlib import Path

import pytest

tomllib = pytest.importorskip("tomllib", reason="Python 3.10 has no tomllib")

PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"


def test_packaging_sdist_includes_only_the_public_files():
    config = tomllib.loads(PYPROJECT.read_text())["tool"]["hatch"]["build"]["targets"]["sdist"]
    assert sorted(config["include"]) == [
        "/CHANGELOG.md", "/CONTRIBUTING.md", "/LICENSE", "/README.md", "/README.pt-BR.md", "/docs", "/pyproject.toml", "/src", "/tests", "/tools",
    ]


def test_the_version_is_the_same_in_pyproject_and_the_package():
    from kiro_swap import __version__

    assert tomllib.loads(PYPROJECT.read_text())["project"]["version"] == __version__ == "0.3.0"
