import ftplib
import socket
import threading

import pytest

from samples import make_jpeg
from sonycamlink.ftp_server import FtpReceiver


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_ftp_receive(tmp_path):
    inbox = tmp_path / "inbox"
    got, logs = [], []
    ev = threading.Event()

    def on_file(p):
        got.append(p)
        ev.set()

    port, pstart = _free_port(), _free_port()
    srv = FtpReceiver(on_log=logs.append, on_file=on_file)
    srv.start(str(inbox), port, "camera", "secret", (pstart, pstart), host="127.0.0.1")
    try:
        jpg = make_jpeg(tmp_path / "DSC00010.JPG")
        ftp = ftplib.FTP()
        ftp.connect("127.0.0.1", port, timeout=5)
        with pytest.raises(ftplib.error_perm):
            ftp.login("camera", "wrong")
        ftp.connect("127.0.0.1", port, timeout=5)
        ftp.login("camera", "secret")
        ftp.set_pasv(True)
        ftp.mkd("ILCE-7M5")              # カメラの「階層構造」設定でフォルダが作られるケース
        ftp.cwd("ILCE-7M5")
        with open(jpg, "rb") as f:
            ftp.storbinary("STOR DSC00010.JPG", f)
        ftp.quit()
        assert ev.wait(5)
        assert got[0] == inbox / "ILCE-7M5" / "DSC00010.JPG"
        assert got[0].read_bytes() == jpg.read_bytes()
        assert any("ログイン失敗" in l for l in logs)
    finally:
        srv.stop()
    assert not srv.running
