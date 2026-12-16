"""セキュリティ点検で直した箇所の回帰テスト"""
import ftplib
import hashlib
import io

import pytest

from samples import make_jpeg
from sonycamlink import winsetup
from sonycamlink.ftp_server import unsafe_upload_name
from sonycamlink.organizer import OrganizeOptions, _sanitize, build_plan, collect_files
import test_security
from test_security import _login

server = test_security.server   # FTP サーバーの fixture を共用


@pytest.mark.parametrize("name", ["a.jpg:evil.exe", "CON.JPG", "nul", "com1.arw", "x.jpg.", "x.jpg ",
                                  ".hidden.jpg", "a\x01.jpg", "a\\b.jpg", "a" * 201 + ".jpg"])
def test_unsafe_upload_names_rejected(name):
    assert unsafe_upload_name(name)


@pytest.mark.parametrize("name", ["DSC00001.JPG", "C0001.MP4", "C0001M01.XML", "100MSDCF", "DSC_0001 (1).ARW"])
def test_camera_names_accepted(name):
    assert unsafe_upload_name(name) == ""


def test_ftp_rejects_stream_and_device_names(server, tmp_path):
    srv, start = server
    ftp = _login(start())
    for bad in ("DSC1.JPG:x.JPG", "CON.JPG"):
        with pytest.raises(ftplib.error_perm, match="553"):
            ftp.storbinary(f"STOR {bad}", io.BytesIO(b"x"))
    with pytest.raises(ftplib.error_perm, match="553"):
        ftp.mkd("LPT1")
    with open(make_jpeg(tmp_path / "ok.JPG"), "rb") as f:   # 普通の名前は受け付ける
        ftp.storbinary("STOR DSC2.JPG", f)
    ftp.quit()
    assert (tmp_path / "inbox" / "DSC2.JPG").exists()


@pytest.mark.parametrize("value", ["../../evil", "..\\..\\evil", "/abs/evil", "C:\\evil", "CON", "a" * 500])
def test_sanitize_stays_one_component(value):
    s = _sanitize(value)
    assert "/" not in s and "\\" not in s and ":" not in s and s not in (".", "..")
    assert len(s) <= 121 and s.split(".")[0].upper() != "CON"


def test_exif_model_cannot_escape_library(tmp_path):
    card = tmp_path / "card" / "DCIM" / "100MSDCF"
    card.mkdir(parents=True)
    make_jpeg(card / "DSC00001.JPG", model="../../../../escaped")
    lib = tmp_path / "lib"
    opts = OrganizeOptions(dest_root=lib, folder_pattern="{model}/{YYYY}",
                           rename_pattern="{model}_{name}", separate_by_type=False)
    plan = build_plan(collect_files([tmp_path / "card"]), opts)
    assert plan
    for p in plan:
        assert p.dst.resolve().is_relative_to(lib.resolve()), p.dst


def test_elevated_wrapper_checks_hash_and_reports_step():
    body, names = winsetup.elevated_script_body("Get-Thing -A 1\n\nSet-Thing -B 2\n")
    assert names == ["Get-Thing", "Set-Thing"]
    assert "Transcript" not in body and "$global:SclStep=2" in body
    digest = hashlib.sha256(body.encode()).hexdigest()
    cmd = winsetup.elevated_command("C:\\Users\\o'neil\\AppData\\Local\\Temp\\s.ps1", digest)
    assert "o''neil" in cmd and digest.upper() in cmd and '"' not in cmd
    assert winsetup.describe_elevated_exit(0, names) == ""
    assert "Set-Thing" in winsetup.describe_elevated_exit(12, names)
    assert "書き換え" in winsetup.describe_elevated_exit(winsetup.ELEVATED_TAMPERED, names)


def test_system_commands_use_absolute_paths():
    import ntpath
    for exe in (winsetup.powershell_exe(), winsetup.system_exe("netsh.exe")):
        assert ntpath.isabs(exe.replace("/", "\\")) and "System32" in exe
