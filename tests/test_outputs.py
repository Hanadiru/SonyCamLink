import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtGui import QGuiApplication, QImage  # noqa: E402

from samples import make_arw_full, make_jpeg, make_jpeg_full  # noqa: E402
from sonycamlink.backup import enqueue, run_backup, validate_targets  # noqa: E402
from sonycamlink.card_check import check_card  # noqa: E402
from sonycamlink.history import ImportHistory, file_key  # noqa: E402
from sonycamlink.imaging import make_share_copy, make_thumbnail, share_targets  # noqa: E402
from sonycamlink.library import LibraryDB  # noqa: E402
from sonycamlink.organizer import OrganizeOptions, build_plan, collect_files, execute_plan  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def qapp():
    return QGuiApplication.instance() or QGuiApplication([])


def _import(card, lib, history):
    files = collect_files([card])
    plan = build_plan(files, OrganizeOptions(dest_root=lib))
    keys = {id(p): file_key(p.src) for p in plan}
    execute_plan(plan)
    history.add((keys[id(p)], str(p.dst)) for p in plan if p.done)
    return plan


def test_backup_queue_offline_then_catchup(tmp_path):
    card, lib, bk = tmp_path / "card", tmp_path / "lib", tmp_path / "usbhdd"
    card.mkdir()
    make_jpeg(card / "A.JPG")
    make_arw_full(card / "A.ARW")
    db = LibraryDB(tmp_path / "library.db")
    plan = _import(card, lib, ImportHistory(tmp_path / "h.db"))
    assert validate_targets(lib, [str(lib / "sub"), str(tmp_path), str(bk)]) == [str(lib / "sub"), str(tmp_path)]
    enqueue(db, lib, [p.dst for p in plan], [str(bk)])
    r = run_backup(db, lib, [str(bk)])[0]          # 未接続
    assert not r.available and r.remaining == 2
    bk.mkdir()                                       # 接続された
    r = run_backup(db, lib, [str(bk)])[0]
    assert r.copied == 2 and r.remaining == 0
    for p in plan:
        assert (bk / p.dst.relative_to(lib)).read_bytes() == p.dst.read_bytes()
    enqueue(db, lib, [p.dst for p in plan], [str(bk)])
    assert run_backup(db, lib, [str(bk)])[0].already == 2


def test_card_check(tmp_path):
    card, lib, bk = tmp_path / "card", tmp_path / "lib", tmp_path / "bk"
    (card / "DCIM").mkdir(parents=True)
    make_jpeg(card / "DCIM" / "A.JPG")
    make_jpeg(card / "DCIM" / "B.JPG", "2025:12:21 10:00:00")
    h = ImportHistory(tmp_path / "h.db")
    db = LibraryDB(tmp_path / "library.db")
    plan = _import(card, lib, h)
    assert check_card([card], h, lib).safe
    assert check_card([card], h, lib, full=True).safe
    # 未取り込みのファイルが増えた
    make_jpeg(card / "DCIM" / "C.JPG", "2025:12:22 10:00:00")
    r = check_card([card], h, lib)
    assert not r.safe and [p.name for p in r.missing] == ["C.JPG"]
    (card / "DCIM" / "C.JPG").unlink()
    # バックアップ未接続 → 安全とは言わない
    bk_s = str(bk)
    r = check_card([card], h, lib, [bk_s])
    assert not r.safe and r.unavailable_targets == [bk_s]
    bk.mkdir()
    r = check_card([card], h, lib, [bk_s])
    assert len(r.no_backup) == 2
    enqueue(db, lib, [p.dst for p in plan], [bk_s])
    run_backup(db, lib, [bk_s])
    r = check_card([card], h, lib, [bk_s])
    assert r.safe and "フォーマットして問題ありません" in r.summary()
    # 整理先のファイルが壊れた（内容照合で検出）
    dst = plan[0].dst
    data = bytearray(dst.read_bytes())
    data[-10] ^= 0xFF
    dst.write_bytes(bytes(data))
    assert check_card([card], h, lib, [bk_s]).safe          # サイズ照合では同じ
    assert not check_card([card], h, lib, [bk_s], full=True).safe


def test_thumbnails_and_share(tmp_path):
    arw = make_arw_full(tmp_path / "DSC1.ARW", preview=(640, 480), thumb=(64, 48))
    jpg = make_jpeg_full(tmp_path / "DSC2.JPG", size=(1200, 900), thumb=(64, 48))
    plain = make_jpeg(tmp_path / "DSC3.JPG")
    for p in (arw, jpg, plain):
        t = make_thumbnail(p, 160)
        assert isinstance(t, QImage) and max(t.width(), t.height()) <= 160, p
    out = tmp_path / "share" / "x.jpg"
    assert make_share_copy(jpg, out, long_edge=600)
    img = QImage(str(out))
    assert max(img.width(), img.height()) == 600
    assert b"Exif" not in out.read_bytes()[:2048] and b"ILCE" not in out.read_bytes()   # メタデータを含まない
    assert make_share_copy(arw, tmp_path / "share" / "r.jpg", long_edge=2048)          # RAW は埋め込みプレビューから
    assert not make_share_copy(tmp_path / "none.HIF", tmp_path / "share" / "h.jpg")


def test_share_targets_prefers_jpeg(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    make_arw_full(src / "DSC1.ARW")
    make_jpeg_full(src / "DSC1.JPG")
    make_arw_full(src / "DSC2.ARW")
    lib = tmp_path / "lib"
    plan = build_plan(collect_files([src]), OrganizeOptions(dest_root=lib))
    execute_plan(plan)
    t = share_targets(plan, lib, tmp_path / "share", {"RAW", "JPEG", "HEIF", "MOVIE", "PROXY", "TIFF", "OTHER"})
    rel = sorted((a.suffix, b.relative_to(tmp_path / "share").as_posix()) for a, b in t)
    assert rel == [(".ARW", "2025/2025-12-20/DSC2.jpg"), (".JPG", "2025/2025-12-20/DSC1.jpg")]


def test_library_stats(tmp_path):
    from datetime import datetime
    db = LibraryDB(tmp_path / "l.db")
    f = tmp_path / "a.jpg"
    f.write_bytes(b"x" * 10)
    db.add_media([(f, datetime(2025, 11, 3), "JPEG", "ILCE-7M5", 10, 3),
                  (tmp_path / "b.arw", datetime(2025, 12, 1), "RAW", "", 30, 0)])
    s = db.stats()
    assert s["count"] == 2 and s["bytes"] == 40
    assert s["by_month"] == [("2025-11", 1, 10), ("2025-12", 1, 30)]
    assert ("不明", 1, 30) in s["by_model"]
    assert db.remove_missing() == 1 and db.stats()["count"] == 1


def test_portrait_orientation(tmp_path):
    import struct
    import samples
    tiff = samples.build_tiff([(0x0110, "A", "ILCE-7M5"), (0x0112, "S", 6)],
                              [(0x9003, "A", "2025:12:20 10:11:12")], None, samples.jpeg_bytes(64, 48))
    app1 = b"Exif\x00\x00" + tiff
    body = samples.jpeg_bytes(400, 300)
    jpg = tmp_path / "v.JPG"
    jpg.write_bytes(body[:2] + b"\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + body[2:])
    arw = tmp_path / "v.ARW"
    arw.write_bytes(samples.build_tiff([(0x0110, "A", "ILCE-7M5"), (0x0112, "S", 6)],
                                       [(0x9003, "A", "2025:12:20 10:11:12")],
                                       samples.jpeg_bytes(640, 480), samples.jpeg_bytes(64, 48)))
    for p in (jpg, arw):
        t = make_thumbnail(p)
        assert t.height() > t.width(), p
        assert make_share_copy(p, tmp_path / (p.stem + p.suffix + ".jpg"), 300)
        s = QImage(str(tmp_path / (p.stem + p.suffix + ".jpg")))
        assert s.height() == 300 and s.width() < 300, p
