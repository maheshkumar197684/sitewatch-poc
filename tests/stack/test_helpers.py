"""Unit tests of the stack helpers (no live stack needed)."""

import json

from tests.stack.helpers import play_commands, published_ports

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
