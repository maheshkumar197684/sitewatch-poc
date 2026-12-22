import logging

import pytest

from sitewatch.logging_utils import redact_url, setup_logging


def test_redact_url_hides_credentials():
    assert redact_url("rtsp://admin:s3cret@10.0.0.5:554/s1") == "rtsp://***@10.0.0.5:554/s1"
    assert redact_url("no url here") == "no url here"


def test_redact_url_http_and_https_multiple():
    out = redact_url("a http://u:p@h/x b https://u2:p2@h2:8/y")
    assert out == "a http://***@h/x b https://***@h2:8/y"


def test_setup_logging_redacts_messages(capsys):
    setup_logging("INFO")
    logging.getLogger("sitewatch.test").info("connect rtsp://admin:s3cret@cam/s1 %s", "ok")
    err = capsys.readouterr().err
    assert "s3cret" not in err
    assert "rtsp://***@cam/s1 ok" in err


@pytest.mark.parametrize("pw", ["p@ss@w@rd", "pa/ss", "pa#ss", "pa?ss", "pa:ss", "a/b#c?d@e:f"])
def test_redact_url_awkward_passwords(pw: str) -> None:
    out = redact_url(f"failed rtsp://user:{pw}@192.168.1.5:554/live now")
    assert out == "failed rtsp://***@192.168.1.5:554/live now"


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("rtsp://:p@h/x", "rtsp://***@h/x"),
        ("rtsp://tok@h:554/x", "rtsp://***@h:554/x"),
        ("rtsp://us@er:pw@h/x", "rtsp://***@h/x"),
        ("https://u:p@h/x", "https://***@h/x"),
        ("rtsp://h:554/x", "rtsp://h:554/x"),
        ("http://h/a", "http://h/a"),
        ("mail me@example.com", "mail me@example.com"),
        ("no url here", "no url here"),
    ],
)
def test_redact_url_forms(raw: str, want: str) -> None:
    assert redact_url(raw) == want


def test_setup_logging_silences_http_client_request_lines(capsys: pytest.CaptureFixture[str]):
    """httpx logs every request URL at INFO; URL paths can be capabilities (the ntfy topic)."""
    setup_logging("INFO")
    logging.getLogger("httpx").info('HTTP Request: PUT http://ntfy/secret-topic "HTTP/1.1 200 OK"')
    logging.getLogger("httpcore.http11").info("send_request_headers.started")
    logging.getLogger("httpx").warning("still shown")
    err = capsys.readouterr().err
    assert "secret-topic" not in err and "send_request_headers" not in err
    assert "still shown" in err
