"""Unit tests of the stack helpers (no live stack needed)."""

import json

from sitewatch.site_agent.frigate_adapter import parse_event_message
from tests.stack.helpers import (
    frigate_event,
    leaked_secret_names,
    parse_env_file,
    play_commands,
    port_violations,
    published_ports,
    secret_values,
    service_running,
)

CONSOLE = {
    "Service": "console",
    "Publishers": [
        {"URL": "127.0.0.1", "TargetPort": 8080, "PublishedPort": 8080, "Protocol": "tcp"}
    ],
}
MOSQUITTO = {
    "Service": "mosquitto",
    "Publishers": [{"URL": "", "TargetPort": 1883, "PublishedPort": 0, "Protocol": "tcp"}],
}
LEAKY = {
    "Service": "x",
    "Publishers": [{"URL": "0.0.0.0", "TargetPort": 1, "PublishedPort": 1883, "Protocol": "tcp"}],
}


def test_published_ports_json_lines_and_array() -> None:
    lines = "\n".join(json.dumps(r) for r in (CONSOLE, MOSQUITTO))
    assert published_ports(lines) == ["127.0.0.1:8080"]
    assert published_ports(json.dumps([CONSOLE, MOSQUITTO, LEAKY])) == [
        "127.0.0.1:8080",
        "0.0.0.0:1883",
    ]
    assert published_ports("") == []


def test_play_stops_loop_plays_once_then_restarts() -> None:
    stop, play, start = play_commands("con_yard_intruder.mp4")
    assert stop[-2:] == ["stop", "sim"]
    assert play[-6:] == [
        "--no-deps",
        "sim",
        "sitewatch-sim",
        "run",
        "--clip",
        "con_yard_intruder.mp4",
    ]
    assert "--rm" in play and "--loop" not in play
    assert start[-2:] == ["start", "sim"]


def ntfy(ip: str, port: int = 2586) -> dict[str, object]:
    return {
        "Service": "ntfy",
        "State": "running",
        "Publishers": [{"URL": ip, "TargetPort": 80, "PublishedPort": port, "Protocol": "tcp"}],
    }


def test_port_violations_follow_the_bind_class_rule() -> None:
    assert port_violations(json.dumps([CONSOLE, MOSQUITTO])) == []
    assert port_violations(json.dumps([CONSOLE, ntfy("127.0.0.1")])) == []
    assert port_violations(json.dumps([CONSOLE, ntfy("100.101.102.103")])) == []  # Tailscale
    assert port_violations(json.dumps([ntfy("192.168.1.20")])) == ["ntfy 192.168.1.20:2586"]
    assert port_violations(json.dumps([ntfy("192.168.1.20")]), allow_cleartext_lan=True) == []
    assert port_violations(json.dumps([ntfy("100.128.0.1")])) == ["ntfy 100.128.0.1:2586"]
    for wildcard in ("0.0.0.0", "::"):
        assert port_violations(json.dumps([ntfy(wildcard)]), allow_cleartext_lan=True) == [
            f"ntfy {wildcard}:2586"
        ]
    assert port_violations(json.dumps([ntfy("100.101.102.103", 8080)])) == [
        "ntfy 100.101.102.103:8080"
    ]
    other = {**ntfy("100.101.102.103"), "Service": "console"}
    assert port_violations(json.dumps([other])) == ["console 100.101.102.103:2586"]
    assert port_violations(json.dumps([LEAKY])) == ["x 0.0.0.0:1883"]


def test_service_running() -> None:
    out = json.dumps([CONSOLE, ntfy("127.0.0.1")])
    assert service_running(out, "ntfy")
    assert not service_running(out, "console")  # no State: not known to be running


def test_parse_env_file_handles_quotes_and_comments() -> None:
    text = "\n".join(
        [
            "# comment",
            "",
            "A=plain",
            "B='lit$eral \"x\"'",
            'C="double"',
            "D=value # trailing comment",
            "export E=exported",
            "F=",
            "not a line",
        ]
    )
    assert parse_env_file(text) == {
        "A": "plain",
        "B": 'lit$eral "x"',
        "C": "double",
        "D": "value",
        "E": "exported",
        "F": "",
    }


def test_secret_values_cover_plain_site_keys_and_rtsp_passwords() -> None:
    env = {
        "MQTT_PASSWORD": "mqtt-secret-123",
        "SITEWATCH_SESSION_SECRET": "session-secret-456",
        "NTFY_PUBLISHER_TOKEN": "",
        "SITE_API_KEYS": json.dumps({"site-a": "key-aaa", "site-b": "key-bbb"}),
        "FRIGATE_RTSP_CON_YARD": "rtsp://viewer:cam-pass-789@10.0.0.5:554/sub",
        "FRIGATE_RTSP_WH_DOCK": "rtsp://10.0.0.6:554/sub",
        "LOG_LEVEL": "INFO",
    }
    found = secret_values(env)
    assert found == {
        "MQTT_PASSWORD": "mqtt-secret-123",
        "SITEWATCH_SESSION_SECRET": "session-secret-456",
        "SITE_API_KEYS[site-a]": "key-aaa",
        "SITE_API_KEYS[site-b]": "key-bbb",
        "FRIGATE_RTSP_CON_YARD (password)": "cam-pass-789",
        "FRIGATE_RTSP_CON_YARD (full URL)": env["FRIGATE_RTSP_CON_YARD"],
    }
    logs = "connected to rtsp://viewer:*@10.0.0.5 ... auth key-bbb rejected"
    leaked = leaked_secret_names(logs, found)
    assert leaked == ["SITE_API_KEYS[site-b]"]  # names only, never values
    assert secret_values({"SITE_API_KEYS": "not json"}) == {}


def test_frigate_event_matches_the_adapter() -> None:
    payload = frigate_event("new", "ev-1", "con_yard", ["equipment_yard"], 1_700_000_000.0)
    update = parse_event_message(payload)
    assert update is not None
    assert (update.type, update.event_id, update.camera, update.label) == (
        "new",
        "ev-1",
        "con_yard",
        "person",
    )
    assert update.current_zones == ["equipment_yard"] and update.score == 0.91
    end = parse_event_message(
        frigate_event("end", "ev-1", "con_yard", [], 1_700_000_000.0, end_time=1_700_000_010.0)
    )
    assert end is not None and end.end_time is not None
