from pathlib import Path

from samples import make_arw, make_jpeg
from sonycamlink.config import AppConfig, generate_password
from sonycamlink.history import ImportHistory
from sonycamlink.usb_import import inspect_volume, is_sony_volume
from sonycamlink.watchers import DriveWatcher


def test_drive_watcher_reports_only_new():
    state = {"C:\\"}
    w = DriveWatcher(lambda: set(state))
    assert w.poll() == []
    state.add("E:\\")
    assert w.poll() == [Path("E:\\")]
    assert w.poll() == []
    state.discard("E:\\")
    assert w.poll() == []


def test_sony_volume_detection(tmp_path):
    sony = tmp_path / "sony"
    (sony / "DCIM" / "100MSDCF").mkdir(parents=True)
    other = tmp_path / "phone"
    (other / "DCIM" / "Camera").mkdir(parents=True)
    assert is_sony_volume(sony) and not is_sony_volume(other)
    assert inspect_volume(sony, sony_only=True) is not None
    assert inspect_volume(other, sony_only=True) is None
    assert inspect_volume(other, sony_only=False) is not None
    assert inspect_volume(tmp_path / "missing") is None


def test_history(tmp_path):
    h = ImportHistory(tmp_path / "h.db")
    a = make_jpeg(tmp_path / "A.JPG")
    b = make_arw(tmp_path / "B.ARW")
    new, known = h.split_new([a, b])
    assert new == [a, b] and known == 0
    from sonycamlink.history import file_key
    h.add([(file_key(a), "dst")])
    new, known = h.split_new([a, b])
    assert new == [b] and known == 1
    h.clear()
    assert h.count() == 0


def test_config_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    c = AppConfig.load()
    c.allowed_clients = ["192.168.1.50"]
    c.usb_auto_action = "ask"
    c.save()
    c2 = AppConfig.load()
    assert c2.allowed_clients == ["192.168.1.50"] and c2.usb_auto_action == "ask"
    assert c2.ftp_password == c.ftp_password
    assert all(ch not in generate_password(50) for ch in "0O1lI")
