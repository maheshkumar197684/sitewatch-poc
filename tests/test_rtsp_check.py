import json
import subprocess

import pytest

from sitewatch import cli, rtsp_check

URL = "rtsp://admin:s3cr@t!@192.168.1.50:8554/live"


class FakeRunner:
    def __init__(self, stdout: str = "", stderr: str = "", code: int = 0, timeout: bool = False):
        self.result = (stdout, stderr, code)
        self.timeout = timeout
        self.calls: list[list[str]] = []
        self.kwargs: dict[str, object] = {}

    def __call__(self, args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        self.calls.append(args)
        self.kwargs = kwargs
        if self.timeout:
            raise subprocess.TimeoutExpired(args, 10)
        out, err, code = self.result
        return subprocess.CompletedProcess(args, code, out, err)


def _probe(audio: bool) -> str:
    streams = [
        {
            "codec_type": "video",
            "codec_name": "h264",
            "width": 1280,
            "height": 720,
            "avg_frame_rate": "30000/1001",
        }
    ]
    if audio:
        streams.append({"codec_type": "audio", "codec_name": "aac"})
    return json.dumps({"streams": streams})


def test_parse_video_and_audio() -> None:
    info = rtsp_check.parse_probe(_probe(audio=True))
    assert (info.codec, info.width, info.height) == ("h264", 1280, 720)
    assert info.fps == pytest.approx(29.97, abs=0.01)
    assert info.has_audio is True


def test_parse_video_only_and_zero_fps() -> None:
    raw = json.dumps(
        {
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "hevc",
                    "width": 1,
                    "height": 2,
                    "avg_frame_rate": "0/0",
                    "r_frame_rate": "15/1",
                }
            ]
        }
    )
    info = rtsp_check.parse_probe(raw)
    assert info.has_audio is False and info.fps == 15.0


def test_run_check_uses_arg_list_tcp_and_timeout() -> None:
    runner = FakeRunner(stdout=_probe(audio=False))
    result = rtsp_check.run_check(URL, runner)
    assert result.ok
    args = runner.calls[0]
    assert args[0] == "ffprobe" and URL in args
    assert args[args.index("-rtsp_transport") + 1] == "tcp"
    assert runner.kwargs.get("shell") in (None, False)
    assert runner.kwargs["timeout"] == pytest.approx(10, abs=5)


def test_timeout_is_failure_with_hint() -> None:
    result = rtsp_check.run_check(URL, FakeRunner(timeout=True))
    assert not result.ok and "timed out" in result.error


def test_auth_failure_redacts_url_in_stderr() -> None:
    err = f"[rtsp @ 0x1] method DESCRIBE failed: 401 Unauthorized\n{URL}: Server returned 401\n"
    result = rtsp_check.run_check(URL, FakeRunner(stderr=err, code=1))
    assert not result.ok
    assert "s3cr" not in result.error and "t!" not in result.error
    assert "401" in result.error


def test_no_video_stream_is_failure() -> None:
    result = rtsp_check.run_check(URL, FakeRunner(stdout=json.dumps({"streams": []})))
    assert not result.ok


def test_ffprobe_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(args: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("ffprobe")

    result = rtsp_check.run_check(URL, boom)
    assert not result.ok and "ffprobe" in result.error


def test_cli_success_with_audio_note(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PHONE_URL", URL)
    monkeypatch.setattr(rtsp_check, "default_runner", FakeRunner(stdout=_probe(audio=True)))
    assert cli.main(["check-rtsp", "--env", "PHONE_URL"]) == 0
    out = capsys.readouterr().out
    assert "reachable: yes" in out
    assert "h264" in out and "1280x720" in out and "29.97" in out
    assert "audio: yes" in out and "stripped" in out
    assert "s3cr" not in out and "rtsp://***@192.168.1.50:8554/live" in out


def test_cli_failure_exits_nonzero_with_hints(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PHONE_URL", URL)
    monkeypatch.setattr(
        rtsp_check, "default_runner", FakeRunner(stderr=f"{URL}: Connection timed out", code=1)
    )
    assert cli.main(["check-rtsp", "--env", "PHONE_URL"]) == 1
    cap = capsys.readouterr()
    text = cap.out + cap.err
    assert "reachable: no" in text and "Wi-Fi" in text and "auto-lock" in text
    assert "s3cr" not in text and "t!@" not in text


def test_cli_unset_env_variable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("PHONE_URL", raising=False)
    assert cli.main(["check-rtsp", "--env", "PHONE_URL"]) == 2
    assert "PHONE_URL" in capsys.readouterr().err


def test_cli_rejects_non_rtsp_value(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PHONE_URL", "not-a-url-secret")
    assert cli.main(["check-rtsp", "--env", "PHONE_URL"]) == 2
    assert "secret" not in capsys.readouterr().err


def test_cli_has_no_url_argument() -> None:
    with pytest.raises(SystemExit):
        cli.main(["check-rtsp", URL])


SLASH_URL = "rtsp://us%40er:pa/ss%23w@192.168.1.50:8554/secrettoken/live?k=v"


def test_display_url_hides_credentials_and_path_tail() -> None:
    assert rtsp_check.display_url(SLASH_URL) == "rtsp://***@192.168.1.50:8554/secrettoken/..."
    assert rtsp_check.display_url("rtsp://u:p@h:1/live") == "rtsp://***@h:1/live"
    assert rtsp_check.display_url("rtsp://u:p@h") == "rtsp://***@h"


@pytest.mark.parametrize(
    "echo",
    [
        SLASH_URL + ": Server returned 401",
        "bad password pa/ss#w here",
        "bad password pa/ss%23w here",
        "login us@er:pa/ss#w@192.168.1.50 failed",
        "userinfo us%40er:pa/ss%23w seen",
    ],
)
def test_run_check_scrubs_every_form_of_the_secret(echo: str) -> None:
    result = rtsp_check.run_check(SLASH_URL, FakeRunner(stderr=echo, code=1))
    for leaked in ("pa/ss", "ss#w", "ss%23w", "us@er", "us%40er"):
        assert leaked not in result.error, (leaked, result.error)
    text = rtsp_check.format_result(SLASH_URL, result)
    for leaked in ("pa/ss", "ss#w", "ss%23w", "us@er", "us%40er", "k=v"):
        assert leaked not in text, (leaked, text)
