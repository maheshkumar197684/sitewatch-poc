import logging

from sitewatch.logging_utils import redact_url, setup_logging


def test_redact_url_hides_credentials():
    assert redact_url("rtsp://admin:s3cret@10.0.0.5:554/s1") == "rtsp://***:***@10.0.0.5:554/s1"
    assert redact_url("no url here") == "no url here"


def test_redact_url_http_and_https_multiple():
    out = redact_url("a http://u:p@h/x b https://u2:p2@h2:8/y")
    assert out == "a http://***:***@h/x b https://***:***@h2:8/y"


def test_setup_logging_redacts_messages(capsys):
    setup_logging("INFO")
    logging.getLogger("sitewatch.test").info("connect rtsp://admin:s3cret@cam/s1 %s", "ok")
    err = capsys.readouterr().err
    assert "s3cret" not in err
    assert "rtsp://***:***@cam/s1 ok" in err


def test_redact_url_password_containing_at_sign():
    out = redact_url("failed rtsp://user:p@ss@w@rd@192.168.1.5:554/live now")
    assert out == "failed rtsp://***:***@192.168.1.5:554/live now"
    assert "ss" not in out and "rd" not in out


def test_redact_url_keeps_later_at_sign_in_path():
    assert redact_url("rtsp://u:p@h/a@b") == "rtsp://***:***@h/a@b"
