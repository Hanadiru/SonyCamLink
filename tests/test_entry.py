import sys

from sonycamlink import entry, winsetup


def test_cleanup_and_purge(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    calls = []
    monkeypatch.setattr(winsetup, "get_autostart", lambda: True)
    monkeypatch.setattr(winsetup, "set_autostart", lambda on: calls.append(("autostart", on)) or True)
    monkeypatch.setattr(winsetup, "IS_WINDOWS", True)
    monkeypatch.setattr(winsetup, "firewall_rules", lambda: [{"Name": "SonyCamLink FTP (TCP-In)"}])
    monkeypatch.setattr(winsetup, "disable_firewall", lambda: calls.append(("fw", None)) or (True, ""))
    assert entry.cleanup() == 0
    assert ("autostart", False) in calls and ("fw", None) in calls
    data = tmp_path / "SonyCamLink"
    assert (data / "SonyCamLink.log").read_text(encoding="utf-8").count("[cleanup]") == 2
    assert entry.cleanup(purge=True) == 0
    assert not data.exists()


def test_cleanup_cli_does_not_load_gui(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["SonyCamLink", "--cleanup"])
    sys.modules.pop("sonycamlink.gui", None)
    try:
        entry.main()
    except SystemExit as e:
        assert e.code == 0
    assert "sonycamlink.gui" not in sys.modules
