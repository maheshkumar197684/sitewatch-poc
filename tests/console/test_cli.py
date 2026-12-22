import io
from pathlib import Path

import pytest
import yaml
from argon2 import PasswordHasher

from sitewatch import cli

EXAMPLE = Path("config/console/sites.example.yaml")


def test_new_site_key_writes_hash_and_prints_key(tmp_path: Path, capsys) -> None:
    sites = tmp_path / "sites.yaml"
    sites.write_text(EXAMPLE.read_text())
    assert cli.main(["new-site-key", "retail-c", "--sites-file", str(sites)]) == 0
    key = capsys.readouterr().out.strip()
    assert key.startswith("retail-c.")
    data = yaml.safe_load(sites.read_text())
    by_id = {s["site_id"]: s for s in data["sites"]}
    assert PasswordHasher().verify(by_id["retail-c"]["key_hash"], key)
    assert by_id["care-d"]["key_hash"] == "" and len(by_id) == 4


def test_new_site_key_copies_example_when_missing(tmp_path: Path, capsys) -> None:
    (tmp_path / "sites.example.yaml").write_text(EXAMPLE.read_text())
    sites = tmp_path / "sites.yaml"
    assert cli.main(["new-site-key", "care-d", "--sites-file", str(sites)]) == 0
    assert sites.exists() and "care-d." in capsys.readouterr().out


def test_new_site_key_unknown_site(tmp_path: Path) -> None:
    sites = tmp_path / "sites.yaml"
    sites.write_text(EXAMPLE.read_text())
    assert cli.main(["new-site-key", "nope", "--sites-file", str(sites)]) == 1


def test_hash_password(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setattr("getpass.getpass", lambda _p="": "hunter2")
    assert cli.main(["hash-password"]) == 0
    assert PasswordHasher().verify(capsys.readouterr().out.strip(), "hunter2")


def test_hash_password_stdin(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("s3cret pass\r\n"))
    assert cli.main(["hash-password", "--stdin"]) == 0
    assert PasswordHasher().verify(capsys.readouterr().out.strip(), "s3cret pass")


def test_hash_password_stdin_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert cli.main(["hash-password", "--stdin"]) == 1
