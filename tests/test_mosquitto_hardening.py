"""The MQTT password never appears on a command line (visible in `ps`) in the broker container."""

from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]


def test_entrypoint_hashes_from_a_file_not_argv() -> None:
    script = (REPO / "config/mosquitto/entrypoint.sh").read_text(encoding="utf-8")
    code = "\n".join(line for line in script.splitlines() if not line.lstrip().startswith("#"))
    assert "mosquitto_passwd -b" not in code
    assert "mosquitto_passwd -U /mosquitto/run/passwd" in code
    assert "umask 077" in code
    assert "chmod 0600" in code and "chmod 0700" in code


def test_healthcheck_uses_the_options_file() -> None:
    compose = yaml.safe_load((REPO / "docker-compose.yml").read_text(encoding="utf-8"))
    test = " ".join(compose["services"]["mosquitto"]["healthcheck"]["test"])
    assert "-P" not in test.split() and "MQTT_PASSWORD" not in test
    assert "XDG_CONFIG_HOME=/mosquitto/run/client" in test
