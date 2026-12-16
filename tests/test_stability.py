"""接続の安定性: 電波断で残った古い接続の整理・転送停止の検出・上限"""
import ftplib
import os
import time

import pytest

from sonycamlink import ftp_server
from sonycamlink.ftp_server import FtpAccount, FtpReceiver


def _wait(cond, t=10.0):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def server(tmp_path):
    logs = []
    r = FtpReceiver(on_log=logs.append)
    accts = [FtpAccount(name="A", user="cam_a", password="pw_a_123456", folder="A"),
             FtpAccount(name="B", user="cam_b", password="pw_b_123456", folder="B")]
    r.start(str(tmp_path), 0, accounts=accts, host="127.0.0.1", passive_range=(0, 0))
    yield r, r._server.address[1], tmp_path, logs
    r.stop()


def _dangling_upload(port, user, pw, name):
    """転送の途中で電波が途切れた状態（ソケットは開いたまま無応答）を作る"""
    f = ftplib.FTP(timeout=5)
    f.connect("127.0.0.1", port)
    f.login(user, pw)
    f.voidcmd("TYPE I")
    c = f.transfercmd(f"STOR {name}")
    c.sendall(os.urandom(256 * 1024))
    return f, c


def test_reconnect_closes_stale_session_and_partial_file(server, monkeypatch):
    monkeypatch.setattr(ftp_server, "STALE_SEC", 0.2)
    r, port, root, logs = server
    zombies = []
    for i in range(10):
        zombies.append(_dangling_upload(port, "cam_a", "pw_a_123456", f"DSC{i:05d}.ARW"))
        time.sleep(0.4)      # 電波が途切れ、しばらくしてカメラが再接続
    # 10 回切れても接続でき、古い接続は 1 つ（最新）以外整理される
    assert _wait(lambda: r.stats["evicted"] == 9)
    assert _wait(lambda: r.stats["interrupted"] == 9)
    assert len(r._server.ioloop.socket_map) <= 4
    # 途中までのファイルは削除され、最新の転送中ファイルだけが残る
    assert _wait(lambda: [p.name for p in (root / "A").iterdir()] == ["DSC00009.ARW"])
    assert any("古い接続を閉じました" in s for s in logs)
    assert r.active_sessions == 1
    del zombies


def test_other_camera_session_is_not_closed(server, monkeypatch):
    monkeypatch.setattr(ftp_server, "STALE_SEC", 0.2)
    r, port, root, logs = server
    b = ftplib.FTP(timeout=5)
    b.connect("127.0.0.1", port)
    b.login("cam_b", "pw_b_123456")
    keep = [_dangling_upload(port, "cam_a", "pw_a_123456", "DSC1.ARW"),
            (time.sleep(0.4), _dangling_upload(port, "cam_a", "pw_a_123456", "DSC2.ARW"))]
    assert _wait(lambda: r.stats["evicted"] == 1)
    assert b.voidcmd("NOOP").startswith("200")      # 別カメラの接続はそのまま
    b.quit()
    del keep


def test_stalled_transfer_is_dropped(tmp_path, monkeypatch):
    monkeypatch.setattr(ftp_server, "DATA_STALL_SEC", 1)
    logs = []
    r = FtpReceiver(on_log=logs.append)
    r.start(str(tmp_path), 0, accounts=[FtpAccount(name="A", user="cam_a", password="pw_a_123456")],
            host="127.0.0.1", passive_range=(0, 0))
    try:
        keep = _dangling_upload(r._server.address[1], "cam_a", "pw_a_123456", "DSC1.ARW")
        assert _wait(lambda: r.stats["stalled"] == 1, 8)
        assert _wait(lambda: not (tmp_path / "DSC1.ARW").exists())
        assert any("止まったため切断" in s for s in logs)
        del keep
    finally:
        r.stop()


def test_limits_and_buffer(server):
    r, port, root, logs = server
    assert r._server.max_cons >= 32 and r._server.max_cons_per_ip >= 4
    assert r._server.handler.dtp_handler.ac_in_buffer_size >= 512 * 1024


def test_active_parallel_session_of_same_camera_is_kept(server):
    """同じカメラが 2 本の接続を同時に使っても、やり取り中の接続は閉じない"""
    r, port, root, logs = server
    a = ftplib.FTP(timeout=5)
    a.connect("127.0.0.1", port)
    a.login("cam_a", "pw_a_123456")
    b = ftplib.FTP(timeout=5)
    b.connect("127.0.0.1", port)
    b.login("cam_a", "pw_a_123456")
    import io
    a.storbinary("STOR DSC1.ARW", io.BytesIO(b"x" * 1000))
    b.storbinary("STOR DSC2.ARW", io.BytesIO(b"y" * 1000))
    assert r.stats["evicted"] == 0
    assert sorted(p.name for p in (root / "A").iterdir()) == ["DSC1.ARW", "DSC2.ARW"]
    a.quit()
    b.quit()


def test_session_idle_timeout_is_long_after_login(server):
    r, port, root, logs = server
    f = ftplib.FTP(timeout=5)
    f.connect("127.0.0.1", port)
    assert _wait(lambda: len(r._handlers) == 1)
    h = next(iter(r._handlers))
    assert h.timeout == ftp_server.LOGIN_IDLE_SEC
    f.login("cam_a", "pw_a_123456")
    assert _wait(lambda: h.timeout == ftp_server.SESSION_IDLE_SEC)
    f.quit()


def test_trace_records_commands_speed_and_reason_without_password(server, tmp_path_factory):
    r, port, root, logs = server
    trace = tmp_path_factory.mktemp("t") / "ftp_trace.log"
    r.trace_path = trace
    import io
    f = ftplib.FTP(timeout=5)
    f.connect("127.0.0.1", port)
    f.login("cam_a", "pw_a_123456")
    f.storbinary("STOR DSC1.ARW", io.BytesIO(b"x" * 300_000))
    f.quit()
    assert _wait(lambda: "切断（正常終了）" in trace.read_text(encoding="utf-8"))
    t = trace.read_text(encoding="utf-8")
    assert "> USER cam_a" in t and "> PASS ******" in t and "pw_a_123456" not in t
    assert "> STOR DSC1.ARW" in t and "< 226" in t and "転送完了 DSC1.ARW 0.3MB" in t
    assert any("受信完了" in s and "MB" in s for s in logs)
    assert any("切断: A 127.0.0.1（正常終了）" in s for s in logs)
    assert r.stats["files"] == 1 and r.stats["bytes"] == 300_000


def test_idle_session_is_not_closed_by_another_login(server, monkeypatch):
    """撮影の合間で待機中の接続は、同じカメラの別ログインで閉じない"""
    monkeypatch.setattr(ftp_server, "STALE_SEC", 0.2)
    r, port, root, logs = server
    import io
    a = ftplib.FTP(timeout=5)
    a.connect("127.0.0.1", port)
    a.login("cam_a", "pw_a_123456")
    time.sleep(0.5)                              # 待機中（STALE_SEC より長い）
    b = ftplib.FTP(timeout=5)
    b.connect("127.0.0.1", port)
    b.login("cam_a", "pw_a_123456")
    a.storbinary("STOR DSC1.ARW", io.BytesIO(b"x" * 1000))   # 待機していた接続もそのまま使える
    assert r.stats["evicted"] == 0
    a.quit()
    b.quit()
