"""Unit tests of the stack helpers (no live stack needed)."""

import json

from tests.stack.helpers import play_commands, port_violations, published_ports, service_running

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


def test_port_violations_allow_only_localhost_and_ntfy_on_a_specific_ip() -> None:
    assert port_violations(json.dumps([CONSOLE, MOSQUITTO])) == []
    assert port_violations(json.dumps([CONSOLE, ntfy("127.0.0.1")])) == []
    assert port_violations(json.dumps([CONSOLE, ntfy("192.168.1.20")])) == []
    assert port_violations(json.dumps([ntfy("0.0.0.0")])) == ["ntfy 0.0.0.0:2586"]
    assert port_violations(json.dumps([ntfy("::")])) == ["ntfy :::2586"]
    assert port_violations(json.dumps([ntfy("192.168.1.20", 8080)])) == ["ntfy 192.168.1.20:8080"]
    other = {**ntfy("192.168.1.20"), "Service": "console"}
    assert port_violations(json.dumps([other])) == ["console 192.168.1.20:2586"]
    assert port_violations(json.dumps([LEAKY])) == ["x 0.0.0.0:1883"]


def test_service_running() -> None:
    out = json.dumps([CONSOLE, ntfy("127.0.0.1")])
    assert service_running(out, "ntfy")
    assert not service_running(out, "console")  # no State: not known to be running
