"""A fake world for the Kiro IDE tests: a temporary HOME with a fake ~/.aws/sso/cache and a temporary KSWAP_HOME.

Every value is fake; nothing here touches the real IDE login, ~/.aws or kswap directories.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kiro_swap import paths
from kiro_swap.idestore import IdeStore

START_URL = "https://{tag}.example.invalid/start/#/"
DEVICE_ID = "machine-device-id"
OTHER_TOOL = "0123456789abcdef0123456789abcdef01234567.json"  # a file of another AWS tool: never touched


def login_files(tag: str, *, variant: str = "base", expires: str = "2030-01-01T00:00:00.000Z", social: bool = False,
                device_id: str | None = None, refresh: str | None = None) -> dict[str, Any]:
    """The files of one fake IDE login, as parsed JSON, keyed by file name."""
    suffix = "-code" if variant == "code" else ""
    token = {"accessToken": f"FAKE-ACCESS-{tag}", "authMethod": "social" if social else "IdC",
             "provider": "Google" if social else "Enterprise", "refreshToken": refresh or f"FAKE-REFRESH-{tag}",
             "region": "us-east-2", "expiresAt": expires}
    files: dict[str, Any] = {f"kiro-connection{suffix}.json": {"authMethod": token["authMethod"], "provider": token["provider"],
                                                              "region": "us-east-2", "startUrl": START_URL.format(tag=tag)}}
    if not social:
        token["clientIdHash"] = f"hash{tag}"
        files[f"hash{tag}.json"] = {"clientId": f"FAKE-CLIENT-{tag}", "clientSecret": f"FAKE-SECRET-{tag}",
                                    "expiresAt": "2031-01-01T00:00:00.000Z"}
    if device_id:
        token["amplitudeDeviceId"] = device_id
    files[f"kiro-auth-token{suffix}.json"] = token
    return files


def write_files(cache: Path, files: dict[str, Any]) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (cache / name).write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")


def read_file(cache: Path, name: str) -> Any:
    return json.loads((cache / name).read_text(encoding="utf-8"))


@dataclass
class IdeWorld:
    home: Path
    cache: Path
    root: Path
    store: IdeStore


def make_ide_world(tmp_path, monkeypatch) -> IdeWorld:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("KSWAP_HOME", str(tmp_path / "kswap"))
    monkeypatch.delenv("KSWAP_ALLOW_ROOT", raising=False)
    cache = paths.ide_cache_dir()
    cache.mkdir(parents=True)
    (cache / OTHER_TOOL).write_text('{"startUrl": "other-tool"}\n', encoding="utf-8")
    return IdeWorld(home, cache, paths.ide_root(), IdeStore(paths.ide_root()))
