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


def test_new_enricher_key_appends_pair_once_and_never_prints_it(tmp_path: Path, capsys) -> None:
    env = tmp_path / ".env"
    env.write_text("LOG_LEVEL=INFO", encoding="utf-8")
    assert cli.main(["new-enricher-key", "--env-file", str(env)]) == 0
    out = capsys.readouterr()
    values = dict(line.split("=", 1) for line in env.read_text().splitlines() if "=" in line)
    key, hashed = values["ENRICHER_KEY"], values["SITEWATCH_ENRICHER_KEY_HASH"]
    assert values["LOG_LEVEL"] == "INFO"
    assert hashed.startswith("'$argon2") and hashed.endswith("'")
    assert PasswordHasher().verify(hashed.strip("'"), key)
    assert key not in out.out + out.err and len(key) >= 40
    before = env.read_text()
    assert cli.main(["new-enricher-key", "--env-file", str(env)]) == 0
    assert env.read_text() == before


def test_new_enricher_key_refuses_half_pair_and_missing_file(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    assert cli.main(["new-enricher-key", "--env-file", str(env)]) == 1
    env.write_text("ENRICHER_KEY=abc\n", encoding="utf-8")
    assert cli.main(["new-enricher-key", "--env-file", str(env)]) == 1
    assert env.read_text() == "ENRICHER_KEY=abc\n"


def test_console_main_honours_log_level(monkeypatch: pytest.MonkeyPatch) -> None:
    from sitewatch.console import app as console_app

    levels: list[str] = []
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    monkeypatch.setattr(console_app, "setup_logging", levels.append)
    monkeypatch.setattr(console_app.ConsoleSettings, "from_env", staticmethod(lambda: None))
    monkeypatch.setattr(console_app, "create_app", lambda _settings: object())
    monkeypatch.setattr(console_app.uvicorn, "run", lambda *_a, **_k: None)
    console_app.main()
    assert levels == ["DEBUG"]


def test_push_test_help_names_the_new_push_title(capsys) -> None:
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    out = capsys.readouterr().out
    assert '"Wardline test"' in out and "SiteWatch test" not in out
    assert cli._push_test.__doc__ and "Wardline test" in cli._push_test.__doc__
