import ftplib
import socket
import ssl

import pytest

from samples import make_jpeg
from sonycamlink.certs import CAMERA_FILE_NAME, CertificateManager
from sonycamlink.ftp_server import FtpReceiver, SecurityPolicy


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture
def ftps(tmp_path):
    certs = CertificateManager(tmp_path / "certs")
    tls, _cert = certs.ssl_context(["127.0.0.1"])
    srv = FtpReceiver(on_log=lambda s: None)
    port, pport = _free_port(), _free_port()
    srv.start(str(tmp_path / "inbox"), port, "camera", "secret", (pport, pport), host="127.0.0.1",
              policy=SecurityPolicy(auth_failed_delay=0.05, min_free_bytes=0), tls_context=tls)
    # カメラ役: アプリの CA だけを信頼し、ホスト名(IP)も検証する
    cafile = certs.export_camera_file(tmp_path)
    ctx = ssl.create_default_context(cafile=str(cafile))
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    yield srv, port, ctx, certs, tmp_path
    srv.stop()


def test_ftps_upload_verified(ftps):
    srv, port, ctx, _certs, tmp = ftps
    ftp = ftplib.FTP_TLS(context=ctx)
    ftp.connect("127.0.0.1", port, timeout=5)
    ftp.login("camera", "secret")       # AUTH TLS → 証明書検証 → 暗号化された状態でログイン
    ftp.prot_p()                         # データ接続も暗号化
    jpg = make_jpeg(tmp / "DSC1.JPG")
    with open(jpg, "rb") as f:
        ftp.storbinary("STOR DSC1.JPG", f)
    ftp.quit()
    assert (tmp / "inbox" / "DSC1.JPG").read_bytes() == jpg.read_bytes()
    assert srv.tls


def test_plain_login_rejected(ftps):
    _srv, port, _ctx, _c, _tmp = ftps
    ftp = ftplib.FTP()
    ftp.connect("127.0.0.1", port, timeout=5)
    with pytest.raises(ftplib.error_perm, match="550"):
        ftp.login("camera", "secret")    # 暗号化せずにパスワードを送ることはできない
    ftp.close()


def test_unencrypted_data_rejected(ftps):
    _srv, port, ctx, _c, tmp = ftps
    ftp = ftplib.FTP_TLS(context=ctx)
    ftp.connect("127.0.0.1", port, timeout=5)
    ftp.login("camera", "secret")
    jpg = make_jpeg(tmp / "DSC2.JPG")
    with pytest.raises(ftplib.error_perm, match="^5"):
        ftp.voidcmd("PBSZ 0")
        ftp.voidcmd("PROT C")            # データ接続を平文に（拒否されるはず）
        with open(jpg, "rb") as f:
            ftp.storbinary("STOR DSC2.JPG", f)
    ftp.close()
    assert not (tmp / "inbox" / "DSC2.JPG").exists()


def test_wrong_ca_rejected(ftps, tmp_path):
    _srv, port, _ctx, _c, _tmp = ftps
    other = CertificateManager(tmp_path / "other").export_camera_file(tmp_path / "other")
    ctx = ssl.create_default_context(cafile=str(other))
    ftp = ftplib.FTP_TLS(context=ctx)
    ftp.connect("127.0.0.1", port, timeout=5)
    with pytest.raises(ssl.SSLCertVerificationError):
        ftp.auth()
    ftp.close()


@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_old_tls_rejected(ftps):
    _srv, port, ctx, _c, _tmp = ftps
    ctx.minimum_version = ssl.TLSVersion.TLSv1
    ctx.maximum_version = ssl.TLSVersion.TLSv1_1
    ftp = ftplib.FTP_TLS(context=ctx)
    ftp.connect("127.0.0.1", port, timeout=5)
    with pytest.raises((ssl.SSLError, OSError)):
        ftp.auth()
    ftp.close()


def test_ca_persistence_and_camera_file(tmp_path):
    m1 = CertificateManager(tmp_path)
    fp = m1.load_or_create_ca().fingerprint
    assert CertificateManager(tmp_path).load_or_create_ca().fingerprint == fp   # 再起動後も同じ CA
    card = tmp_path / "card"
    card.mkdir()
    assert not m1.camera_file_matches(card)
    p = m1.export_camera_file(card)
    assert p.name == CAMERA_FILE_NAME and m1.camera_file_matches(card)
    assert p.read_text().startswith("-----BEGIN CERTIFICATE-----")
    assert b"PRIVATE KEY" not in p.read_bytes()          # 秘密鍵がカードに出ないこと
    assert m1.recreate_ca().fingerprint != fp
    assert not m1.camera_file_matches(card)


def test_hostname_filtering(tmp_path):
    from cryptography import x509
    m = CertificateManager(tmp_path)
    cert, _ = m.issue_server_cert(["192.168.1.10"], ["DESKTOP-ABC", "写真PC", "my_pc", "-bad"])
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert san.get_values_for_type(x509.DNSName) == ["DESKTOP-ABC"]
    with pytest.raises(ValueError):
        m.issue_server_cert([], ["写真PC"])
