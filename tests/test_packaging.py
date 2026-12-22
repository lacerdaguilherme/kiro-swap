"""The sdist ships only the source, tests, READMEs (English and Portuguese), LICENSE and pyproject: no .context/, CLAUDE.md or AGENT(S).md."""

import tomllib
from pathlib import Path

PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"


def test_packaging_sdist_includes_only_the_public_files():
    config = tomllib.loads(PYPROJECT.read_text())["tool"]["hatch"]["build"]["targets"]["sdist"]
    assert sorted(config["include"]) == ["/LICENSE", "/README.md", "/README.pt-BR.md", "/pyproject.toml", "/src", "/tests"]


def test_the_version_is_the_same_in_pyproject_and_the_package():
    from kiro_swap import __version__

    assert tomllib.loads(PYPROJECT.read_text())["project"]["version"] == __version__ == "0.2.0"
