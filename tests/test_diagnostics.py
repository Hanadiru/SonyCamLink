import socket

from sonycamlink.certs import CertificateManager
from sonycamlink.diagnostics import ERROR, OK, WARN, DiagContext, run_diagnostics, summarize
from sonycamlink.ftp_server import FtpReceiver, SecurityPolicy
from sonycamlink.winsetup import LocalAddress


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _ctx(tmp_path, **kw):
    base = dict(port=_free_port(), passive=(50000, 50001), running=False, tls=False,
                accounts=[{"name": "A", "user": "cam", "password": "Secret123", "enabled": True}],
                receive_dir=str(tmp_path / "in"), dest_root=str(tmp_path / "lib"), min_free_gb=0,
                windows_checks=False, addresses=[LocalAddress("127.0.0.1", "lo", 8)], ping=False)
    base.update(kw)
    return DiagContext(**base)


def _by_title(items, text):
    return [i for i in items if text in i.title]


def test_stopped_server_and_account_problems(tmp_path):
    items = run_diagnostics(_ctx(tmp_path, accounts=[
        {"name": "A", "user": "cam", "password": "short", "enabled": True, "allowed_ip": "10.9.9.9"},
        {"name": "B", "user": "cam", "password": "Secret123", "enabled": True, "allowed_ip": "bad ip"},
    ]))
    assert _by_title(items, "停止")[0].action == "start_ftp"
    assert _by_title(items, "重複")[0].level == ERROR
    assert _by_title(items, "短いパスワード")[0].level == WARN
    assert _by_title(items, "書式が不正")
    assert _by_title(items, "別のネットワーク")[0].level == ERROR       # 10.9.9.9 は 127/8 外
    assert _by_title(items, "受信フォルダ")[0].level == OK
    assert summarize(items).startswith("問題")


def test_live_ftps_probe(tmp_path):
    certs = CertificateManager(tmp_path / "certs")
    tls, _ = certs.ssl_context(["127.0.0.1"])
    srv = FtpReceiver()
    port, pport = _free_port(), _free_port()
    srv.start(str(tmp_path / "in"), port, "cam", "Secret123", (pport, pport), host="127.0.0.1",
              policy=SecurityPolicy(min_free_bytes=0), tls_context=tls)
    try:
        ctx = _ctx(tmp_path, port=port, passive=(pport, pport), running=True, tls=True, ftps_enabled=True,
                   ca_pem=certs.load_or_create_ca().pem, allowed_clients=["127.0.0.1"])
        items = run_diagnostics(ctx)
        probe = _by_title(items, f"127.0.0.1:{port}")[0]
        assert probe.level == OK and "証明書の検証 OK" in probe.detail
        assert _by_title(items, "同じネットワーク")[0].level == OK
        # 別の CA では検証に失敗することを検出できる
        other = CertificateManager(tmp_path / "other").load_or_create_ca().pem
        items = run_diagnostics(_ctx(tmp_path, port=port, passive=(pport, pport), running=True, tls=True,
                                     ftps_enabled=True, ca_pem=other))
        bad = _by_title(items, f"127.0.0.1:{port}")[0]
        assert bad.level == ERROR and "証明書" in bad.detail
        assert srv.banned_ips() == []         # 診断はログインしないので BAN されない
    finally:
        srv.stop()


def test_unwritable_folder(tmp_path):
    f = tmp_path / "file"
    f.write_text("x")
    items = run_diagnostics(_ctx(tmp_path, dest_root=str(f / "sub")))
    assert _by_title(items, "整理先フォルダに書き込めません")


def test_parse_excluded_port_ranges():
    from sonycamlink.winsetup import parse_port_ranges
    text = """
Protocol tcp Port Exclusion Ranges

Start Port    End Port
----------    --------
      5357        5357
     50000       50099
     50150       50249     *

* - Administered port exclusions.
"""
    assert parse_port_ranges(text) == [(5357, 5357), (50000, 50099), (50150, 50249)]


def test_reserved_and_dynamic_passive_ports_are_reported(monkeypatch, tmp_path):
    from sonycamlink import diagnostics, winsetup
    monkeypatch.setattr(winsetup, "excluded_port_ranges", lambda: [(50000, 50099)])
    for name in ("firewall_rules", "blocking_rules_for_app", "network_profiles"):
        monkeypatch.setattr(winsetup, name, lambda: [])
    ctx = diagnostics.DiagContext(port=_free_port(), passive=(50000, 50010), running=True, tls=False, accounts=[],
                                  receive_dir=str(tmp_path), dest_root=str(tmp_path), windows_checks=True,
                                  addresses=[], ping=False)
    titles = [i.title for i in diagnostics.run_diagnostics(ctx)]
    assert any("11 個を Windows が予約" in t for t in titles)
    assert any("自動割り当て範囲" in t for t in titles)


def test_old_default_passive_range_is_migrated(tmp_path, monkeypatch):
    import json
    monkeypatch.setenv("APPDATA", str(tmp_path))
    from sonycamlink.config import AppConfig, config_dir
    config_dir().mkdir(parents=True, exist_ok=True)
    (config_dir() / "config.json").write_text(json.dumps({"passive_start": 50000, "passive_end": 50010}))
    cfg = AppConfig.load()
    assert (cfg.passive_start, cfg.passive_end, cfg.migrated_passive) == (40000, 40049, True)
    (config_dir() / "config.json").write_text(json.dumps({"passive_start": 50100, "passive_end": 50120}))
    cfg = AppConfig.load()
    assert (cfg.passive_start, cfg.passive_end, cfg.migrated_passive) == (50100, 50120, False)
