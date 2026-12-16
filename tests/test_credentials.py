"""ユーザー名/パスワードを自分で決める: 入力ルールと、変更直後の遮断猶予"""
import ftplib

import pytest

from sonycamlink.ftp_server import FtpAccount, FtpReceiver, SecurityPolicy, validate_credentials


@pytest.mark.parametrize("user,pw", [
    ("camera", "abcd1234"), ("a7v.cam_01", "P@ss-w0rd!#"), ("me@home", "x" * 64), ("U" * 32, "12345678"),
])
def test_valid(user, pw):
    assert validate_credentials(user, pw) == []


@pytest.mark.parametrize("user,pw,frag", [
    ("", "abcd1234", "ユーザー名を入力"),
    ("カメラ", "abcd1234", "半角英数字"),
    ("my cam", "abcd1234", "半角英数字"),
    ("u" * 33, "abcd1234", "32 文字以内"),
    ("camera", "short", "8 文字以上"),
    ("camera", "x" * 65, "64 文字以内"),
    ("camera", "pass word1", "スペース"),
    ("camera", "パスワード1234", "スペース・全角"),
    ("camera1", "CAMERA1", "8 文字以上"),
    ("camera12", "CAMERA12", "ユーザー名と同じ"),
    ("taken", "abcd1234", "同じユーザー名"),
])
def test_invalid(user, pw, frag):
    errs = validate_credentials(user, pw, other_users=["taken"])
    assert errs and any(frag in e for e in errs), errs


def test_grace_after_change_does_not_ban_old_password(tmp_path):
    r = FtpReceiver()
    r.start(str(tmp_path), 0, accounts=[FtpAccount(name="A", user="newuser", password="NewPass123")],
            host="127.0.0.1", passive_range=(0, 0), policy=SecurityPolicy(max_failures=2, auth_failed_delay=0))
    port = r._server.address[1]
    try:
        r.relax_ban(600)
        for _ in range(4):                       # カメラが古い値で再試行し続ける
            f = ftplib.FTP(timeout=5)
            f.connect("127.0.0.1", port)
            with pytest.raises(ftplib.error_perm):
                f.login("camera", "OldPass99")
            f.close()
        assert r.banned_ips() == []
        f = ftplib.FTP(timeout=5)                # カメラ側を書き換えたら、すぐ入れる
        f.connect("127.0.0.1", port)
        assert f.login("newuser", "NewPass123").startswith("230")
        f.quit()
        r.relax_ban(0)                           # 猶予が終われば通常どおり遮断する
        for _ in range(2):
            f = ftplib.FTP(timeout=5)
            f.connect("127.0.0.1", port)
            with pytest.raises(ftplib.error_perm):
                f.login("camera", "OldPass99")
            f.close()
        assert r.banned_ips() == ["127.0.0.1"]
    finally:
        r.stop()
