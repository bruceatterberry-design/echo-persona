"""Camera logins must never appear in ffmpeg's command line (ps shows it to everyone)."""
import os
import stat

from core import rtsp_input


def test_login_goes_into_a_private_file_not_the_arguments():
    url = "rtsp://bob:s3cr%40t@10.0.0.9:554/stream2"
    args = rtsp_input.input_args(url, low_delay=True)
    assert "s3cr" not in " ".join(args) and "bob" not in " ".join(args) and "rtsp://" not in " ".join(args)
    path = args[args.index("-i") + 1]
    text = open(path).read()
    assert "file '" + url + "'" in text and "option rtsp_transport tcp" in text and "option fflags nobuffer" in text
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600 and stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode) == 0o700
    assert "bob" not in os.path.basename(path) and "s3cr" not in os.path.basename(path)


def test_same_camera_same_file_and_changed_login_is_rewritten():
    a = rtsp_input.input_args("rtsp://u:one@10.0.0.9:554/stream2")[-1]
    b = rtsp_input.input_args("rtsp://u:two@10.0.0.9:554/stream2")[-1]
    assert a == b and "two" in open(b).read() and "one" not in open(b).read()
