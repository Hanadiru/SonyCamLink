"""FTPS 用の証明書管理

* アプリ専用のローカル認証局（CA）を 1 度だけ作成し、その証明書 (cacert.pem) をカメラに登録する
* サーバー証明書は FTP 開始のたびに、現在の PC の IP アドレス入りでメモリ上に発行する
  （サーバー秘密鍵はディスクに保存しない。IP が変わってもカメラ側の再登録は不要）
* CA 秘密鍵は Windows では DPAPI で暗号化して保存する
* この CA は Windows の「信頼されたルート証明機関」には登録しない（PC の他の通信に影響させない）
"""
from __future__ import annotations

import datetime as dt
import ipaddress
import os
import re
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from .secure_store import IS_WINDOWS, protect_bytes, unprotect_bytes

CA_CERT_NAME = "ca_cert.pem"
CA_KEY_NAME = "ca_key.bin"      # Windows: DPAPI 暗号化 / その他: PEM(0600)
CAMERA_FILE_NAME = "cacert.pem"  # Sony カメラがカードのルートから読み込むファイル名
CA_YEARS = 10
SERVER_DAYS = 397
KEY_BITS = 2048                  # 組み込み機器の互換性を優先して RSA-2048
_DNS_RE = re.compile(r"(?=.{1,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*")


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


@dataclass
class LocalCA:
    cert: x509.Certificate
    key: rsa.RSAPrivateKey

    @property
    def pem(self) -> bytes:
        return self.cert.public_bytes(serialization.Encoding.PEM)

    @property
    def fingerprint(self) -> str:
        return self.cert.fingerprint(hashes.SHA256()).hex(":").upper()

    @property
    def not_after(self) -> dt.datetime:
        return self.cert.not_valid_after_utc


class CertificateManager:
    def __init__(self, directory: Path):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._ca: LocalCA | None = None

    # ------------------------------------------------------------------ CA
    @property
    def ca_cert_path(self) -> Path:
        return self.dir / CA_CERT_NAME

    @property
    def ca_key_path(self) -> Path:
        return self.dir / CA_KEY_NAME

    def has_ca(self) -> bool:
        return self.ca_cert_path.exists() and self.ca_key_path.exists()

    def load_or_create_ca(self) -> LocalCA:
        if self._ca is None:
            self._ca = self._load() if self.has_ca() else None
            if self._ca is None:
                self._ca = self.create_ca()
        return self._ca

    def _load(self) -> LocalCA | None:
        try:
            cert = x509.load_pem_x509_certificate(self.ca_cert_path.read_bytes())
            raw = self.ca_key_path.read_bytes()
            if IS_WINDOWS:
                dec = unprotect_bytes(raw)
                if dec is None:
                    return None   # 別ユーザー/別 PC では復号不可 → 作り直し
                raw = dec
            key = serialization.load_pem_private_key(raw, password=None)
            if cert.public_key().public_numbers() != key.public_key().public_numbers():
                return None
            if cert.not_valid_after_utc < _now():
                return None
            return LocalCA(cert, key)
        except (OSError, ValueError):
            return None

    def create_ca(self) -> LocalCA:
        key = rsa.generate_private_key(public_exponent=65537, key_size=KEY_BITS)
        host = socket.gethostname()[:40] or "PC"
        name = x509.Name([
            x509.NameAttribute(NameOID.COMMON_NAME, f"SonyCamLink Local CA ({host})"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "SonyCamLink (local)"),
        ])
        now = _now()
        ski = x509.SubjectKeyIdentifier.from_public_key(key.public_key())
        cert = (x509.CertificateBuilder()
                .subject_name(name).issuer_name(name)
                .public_key(key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - dt.timedelta(days=1))
                .not_valid_after(now + dt.timedelta(days=365 * CA_YEARS))
                .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
                .add_extension(x509.KeyUsage(digital_signature=False, content_commitment=False,
                                             key_encipherment=False, data_encipherment=False,
                                             key_agreement=False, key_cert_sign=True, crl_sign=True,
                                             encipher_only=False, decipher_only=False), critical=True)
                .add_extension(ski, critical=False)
                .sign(key, hashes.SHA256()))
        pem_key = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption())
        self._write_key(pem_key)
        tmp = self.ca_cert_path.with_suffix(".tmp")
        tmp.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        os.replace(tmp, self.ca_cert_path)
        self._ca = LocalCA(cert, key)
        return self._ca

    def _write_key(self, pem_key: bytes) -> None:
        data = pem_key
        if IS_WINDOWS:
            enc = protect_bytes(pem_key)
            if enc is None:
                raise OSError("CA 秘密鍵の暗号化 (DPAPI) に失敗しました")
            data = enc
        tmp = self.ca_key_path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, self.ca_key_path)

    def recreate_ca(self) -> LocalCA:
        self._ca = None
        for p in (self.ca_cert_path, self.ca_key_path):
            try:
                p.unlink()
            except OSError:
                pass
        return self.load_or_create_ca()

    # ------------------------------------------------------------------ サーバー証明書
    def issue_server_cert(self, ips: Iterable[str], hostnames: Iterable[str] = ()
                          ) -> tuple[x509.Certificate, rsa.RSAPrivateKey]:
        ca = self.load_or_create_ca()
        key = rsa.generate_private_key(public_exponent=65537, key_size=KEY_BITS)
        ip_list = []
        for ip in ips:
            try:
                ip_list.append(ipaddress.ip_address(ip))
            except ValueError:
                pass
        # PC 名に日本語や "_" が含まれる場合など、DNS 名として不正なものは除外
        dns = [h for h in dict.fromkeys(hostnames) if h and _DNS_RE.fullmatch(h)]
        if not ip_list and not dns:
            raise ValueError("証明書に含める IP アドレスがありません")
        cn = str(ip_list[0]) if ip_list else dns[0]
        san = [x509.IPAddress(a) for a in dict.fromkeys(ip_list)] + [x509.DNSName(h) for h in dns]
        now = _now()
        not_after = min(now + dt.timedelta(days=SERVER_DAYS), ca.not_after)
        cert = (x509.CertificateBuilder()
                .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]))
                .issuer_name(ca.cert.subject)
                .public_key(key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - dt.timedelta(days=1))
                .not_valid_after(not_after)
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
                                             key_encipherment=True, data_encipherment=False,
                                             key_agreement=False, key_cert_sign=False, crl_sign=False,
                                             encipher_only=False, decipher_only=False), critical=True)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                .add_extension(x509.SubjectAlternativeName(san), critical=False)
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca.key.public_key()),
                               critical=False)
                .sign(ca.key, hashes.SHA256()))
        return cert, key

    def ssl_context(self, ips: Iterable[str], hostnames: Iterable[str] = ()):
        """pyftpdlib の TLS_FTPHandler 用 pyOpenSSL コンテキスト（鍵はメモリ上のみ）"""
        from OpenSSL import SSL

        cert, key = self.issue_server_cert(ips, hostnames)
        ctx = SSL.Context(SSL.TLS_SERVER_METHOD)
        ctx.set_min_proto_version(SSL.TLS1_2_VERSION)
        opts = SSL.OP_NO_SSLv2 | SSL.OP_NO_SSLv3 | SSL.OP_CIPHER_SERVER_PREFERENCE
        if hasattr(SSL, "OP_NO_COMPRESSION"):
            opts |= SSL.OP_NO_COMPRESSION
        if hasattr(SSL, "OP_NO_RENEGOTIATION"):
            opts |= SSL.OP_NO_RENEGOTIATION
        ctx.set_options(opts)
        # 前方秘匿性のある AEAD 暗号のみ（TLS1.3 は OpenSSL 既定の安全なスイート）
        ctx.set_cipher_list(b"ECDHE+AESGCM:ECDHE+CHACHA20:DHE+AESGCM")
        ctx.use_certificate(cert)       # pyOpenSSL 24.3+ は cryptography のオブジェクトをそのまま受け付ける
        ctx.use_privatekey(key)
        ctx.check_privatekey()
        return ctx, cert

    # ------------------------------------------------------------------ カメラ用ファイル
    def export_camera_file(self, target: Path) -> Path:
        """cacert.pem を書き出す。target がフォルダならその直下に作成"""
        ca = self.load_or_create_ca()
        target = Path(target)
        path = target / CAMERA_FILE_NAME if target.is_dir() else target
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(ca.pem)
        os.replace(tmp, path)
        return path

    def camera_file_matches(self, card_root: Path) -> bool:
        try:
            return (Path(card_root) / CAMERA_FILE_NAME).read_bytes().strip() == \
                self.load_or_create_ca().pem.strip()
        except OSError:
            return False
