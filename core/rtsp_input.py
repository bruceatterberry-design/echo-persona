"""Keep camera logins out of ffmpeg's command line.

`ps` shows every program's arguments to every user and to any Claude session that runs it. A camera address with the user name and password inside
(rtsp://user:password@host/...) used to be handed to ffmpeg as an argument. ffmpeg has no other way to take a login, so instead we write the address into a small
private file (mode 0600, in a private folder under data/) and give ffmpeg the file: `-f concat -i that_file`. The concat reader opens the camera address named inside it,
with the same settings (TCP, and optionally low delay) written as `option` lines. The command line then shows only the file name.
"""
import hashlib
import os
import urllib.parse

_WHITELIST = "file,rtsp,tcp,rtp,udp"


def _dir() -> str:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    d = os.path.join(root, "data", ".rtsp-in")
    os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def input_args(url: str, low_delay: bool = False) -> list[str]:
    """The ffmpeg arguments that replace `-rtsp_transport tcp -i <url>`. Put them where `-i <url>` was."""
    u = urllib.parse.urlsplit(url)
    key = hashlib.sha256(f"{u.hostname}:{u.port}{u.path}".encode()).hexdigest()[:16]          # the name carries no part of the login
    path = os.path.join(_dir(), key + ".ffconcat")
    body = f"ffconcat version 1.0\nfile '{url.replace(chr(39), '%27')}'\noption rtsp_transport tcp\n"
    if low_delay:
        body += "option fflags nobuffer\n"
    try:
        same = open(path).read() == body
    except OSError:
        same = False
    if not same:
        tmp = f"{path}.{os.getpid()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(body)
        os.replace(tmp, path)
    return ["-f", "concat", "-safe", "0", "-protocol_whitelist", _WHITELIST, "-i", path]
