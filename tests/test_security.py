import ftplib
import socket
import threading

import pytest

from samples import make_jpeg
from sonycamlink.ftp_server import FtpReceiver, SecurityPolicy


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture
def server(tmp_path):
    events, logs = [], []
    srv = FtpReceiver(on_log=logs.append, on_session=lambda e, ip, name: events.append(e))
    port, pport = _free_port(), _free_port()

    def start(**policy):
        policy.setdefault("auth_failed_delay", 0.05)
        policy.setdefault("min_free_bytes", 0)
        srv.start(str(tmp_path / "inbox"), port, "camera", "secret", (pport, pport), host="127.0.0.1",
                  policy=SecurityPolicy(**policy))
        return port

    srv.events, srv.logs = events, logs
    yield srv, start
    srv.stop()


def _login(port):
    ftp = ftplib.FTP()
    ftp.connect("127.0.0.1", port, timeout=5)
    ftp.login("camera", "secret")
    return ftp


def test_write_only_and_type_filter(server, tmp_path):
    srv, start = server
    port = start()
    ftp = _login(port)
    jpg = make_jpeg(tmp_path / "DSC1.JPG")
    with open(jpg, "rb") as f:
        ftp.storbinary("STOR DSC1.JPG", f)
    # 写真以外は拒否
    exe = tmp_path / "evil.exe"
    exe.write_bytes(b"MZ")
    with pytest.raises(ftplib.error_perm, match="553"), open(exe, "rb") as f:
        ftp.storbinary("STOR evil.exe", f)
    assert not (tmp_path / "inbox" / "evil.exe").exists()
    # ダウンロード・削除・リネーム不可
    with pytest.raises(ftplib.error_perm):
        ftp.retrbinary("RETR DSC1.JPG", lambda b: None)
    with pytest.raises(ftplib.error_perm):
        ftp.delete("DSC1.JPG")
    with pytest.raises(ftplib.error_perm):
        ftp.rename("DSC1.JPG", "x.JPG")
    # 受信フォルダの外へは出られない
    ftp.cwd("..")
    assert ftp.pwd() == "/"
    ftp.quit()
    assert (tmp_path / "inbox" / "DSC1.JPG").exists()
    assert srv.events[:2] == ["login", "logout"] or srv.events[0] == "login"


def test_ban_after_failures(server):
    srv, start = server
    port = start(max_failures=2)
    for _ in range(2):
        ftp = ftplib.FTP()
        ftp.connect("127.0.0.1", port, timeout=5)
        with pytest.raises(ftplib.error_perm):
            ftp.login("camera", "wrong")
        ftp.close()
    # 正しいパスワードでも遮断中は接続拒否
    with pytest.raises((ftplib.error_temp, EOFError, ConnectionError)):
        _login(port)
    assert any("一時遮断" in l for l in srv.logs)
    srv.unban_all()
    _login(port).quit()


def test_allowlist_rejects(server):
    srv, start = server
    port = start(allowed_clients=["10.9.9.9"])
    with pytest.raises((ftplib.error_temp, EOFError, ConnectionError)):
        _login(port)
    assert any("許可リスト" in l for l in srv.logs)


def test_disk_space_guard(server, tmp_path):
    srv, start = server
    port = start(min_free_bytes=1 << 62)
    ftp = _login(port)
    jpg = make_jpeg(tmp_path / "DSC2.JPG")
    with pytest.raises(ftplib.error_perm, match="552"), open(jpg, "rb") as f:
        ftp.storbinary("STOR DSC2.JPG", f)
    ftp.close()


def test_session_events(server):
    srv, start = server
    port = start()
    done = threading.Event()
    ftp = _login(port)
    for _ in range(100):   # ログイン通知はサーバー側のスレッドで少し遅れて届くことがある
        if srv.active_sessions == 1:
            break
        threading.Event().wait(0.02)
    assert srv.active_sessions == 1
    ftp.quit()
    for _ in range(100):
        if srv.active_sessions == 0:
            done.set()
            break
        threading.Event().wait(0.05)
    assert done.is_set() and srv.events == ["login", "logout"]


def test_multi_accounts(tmp_path):
    from sonycamlink.ftp_server import FtpAccount
    events = []
    srv = FtpReceiver(on_session=lambda e, ip, name: events.append((e, name)))
    port, pport = _free_port(), _free_port()
    accts = [FtpAccount("α7V-A", "cam_a", "pa", folder="A"),
             FtpAccount("α7V-B", "cam_b", "pb", folder="B", allowed_ip="10.1.2.3"),   # 別 IP 専用
             FtpAccount("紛失", "cam_x", "px", folder="X", enabled=False)]
    srv.start(str(tmp_path / "in"), port, passive_range=(pport, pport), host="127.0.0.1",
              policy=SecurityPolicy(auth_failed_delay=0.05, min_free_bytes=0), accounts=accts)
    try:
        f = ftplib.FTP()
        f.connect("127.0.0.1", port, timeout=5)
        f.login("cam_a", "pa")
        jpg = make_jpeg(tmp_path / "DSC1.JPG")
        with open(jpg, "rb") as fh:
            f.storbinary("STOR DSC1.JPG", fh)
        f.quit()
        assert (tmp_path / "in" / "A" / "DSC1.JPG").exists()          # カメラ別フォルダ
        assert srv.camera_for_path(tmp_path / "in" / "A" / "DSC1.JPG", tmp_path / "in") == "α7V-A"
        for user, pw in (("cam_b", "pb"), ("cam_x", "px")):           # IP 不一致 / 無効化
            f = ftplib.FTP()
            f.connect("127.0.0.1", port, timeout=5)
            with pytest.raises(ftplib.error_perm):
                f.login(user, pw)
            f.close()
        assert ("login", "α7V-A") in events
    finally:
        srv.stop()
    with pytest.raises(ValueError):
        srv.start(str(tmp_path / "in"), port, accounts=[FtpAccount("a", "u", "p"), FtpAccount("b", "u", "q")])


def test_safe_folder_name():
    from sonycamlink.ftp_server import safe_folder_name
    assert safe_folder_name("..") == ""
    assert safe_folder_name("../evil") == "_evil" or "/" not in safe_folder_name("../evil")
    assert "\\" not in safe_folder_name("a\\b") and "/" not in safe_folder_name("a/b")
    assert safe_folder_name(" α7V ") == "α7V"


def test_account_home_recreated(tmp_path):
    from sonycamlink.ftp_server import FtpAccount
    srv = FtpReceiver()
    port, pport = _free_port(), _free_port()
    srv.start(str(tmp_path / "in"), port, passive_range=(pport, pport), host="127.0.0.1",
              policy=SecurityPolicy(min_free_bytes=0), accounts=[FtpAccount("A", "cam_a", "Secret123", folder="A")])
    try:
        (tmp_path / "in" / "A").rmdir()          # 手動整理の「空フォルダ削除」で消えた想定
        f = ftplib.FTP()
        f.connect("127.0.0.1", port, timeout=5)
        f.login("cam_a", "Secret123")
        jpg = make_jpeg(tmp_path / "DSC2.JPG")
        with open(jpg, "rb") as fh:
            f.storbinary("STOR DSC2.JPG", fh)
        f.quit()
        assert (tmp_path / "in" / "A" / "DSC2.JPG").exists()
    finally:
        srv.stop()
