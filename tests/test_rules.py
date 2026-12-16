import os
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path

from samples import make_arw_full, make_jpeg, make_jpeg_full, make_mp4, make_sony_xml
from sonycamlink.metadata import extract_preview, read_media_info
from sonycamlink.organizer import OrganizeOptions, build_plan, collect_files, execute_plan


def test_arw_full_metadata_and_previews(tmp_path):
    p = make_arw_full(tmp_path / "DSC1.ARW", offset="-05:00", rating=4)
    i = read_media_info(p)
    assert i.taken == datetime(2025, 12, 20, 10, 11, 12) and i.offset == "-05:00" and i.rating == 4
    assert i.model == "ILCE-7M5"
    small, large = extract_preview(p), extract_preview(p, largest=True)
    assert small[:2] == large[:2] == b"\xff\xd8" and len(small) < len(large)


def test_arw_xmp_rating(tmp_path):
    p = make_arw_full(tmp_path / "DSC2.ARW", rating=None, xmp_rating=5)
    assert read_media_info(p).rating == 5


def test_jpeg_full_metadata_and_thumb(tmp_path):
    p = make_jpeg_full(tmp_path / "DSC3.JPG", xmp_rating=2)
    i = read_media_info(p)
    assert i.rating == 2 and i.offset == "+09:00" and i.source == "exif"
    t = extract_preview(p)
    assert t and t[:2] == b"\xff\xd8" and len(t) < p.stat().st_size
    assert extract_preview(p, largest=True) == p.read_bytes()


def test_xml_offset(tmp_path):
    make_mp4(tmp_path / "C0001.MP4", datetime(2020, 1, 1, tzinfo=timezone.utc))
    make_sony_xml(tmp_path / "C0001M01.XML", "2025-12-22T19:30:00-08:00")
    assert read_media_info(tmp_path / "C0001.MP4").offset == "-08:00"


def test_time_shift_and_timezone(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    make_arw_full(src / "DSC1.ARW", dt="2025:12:20 23:30:00", offset="-05:00")   # ニューヨーク 23:30
    # 時計ずれ +45 分
    plan = build_plan(collect_files([src]), OrganizeOptions(dest_root=tmp_path / "lib", time_shift_minutes=45,
                                                             separate_by_type=False))
    assert plan[0].taken == datetime(2025, 12, 21, 0, 15) and "2025-12-21" in str(plan[0].dst)
    # 時差を PC のローカル時刻に換算
    plan = build_plan(collect_files([src]), OrganizeOptions(dest_root=tmp_path / "lib", normalize_timezone=True))
    expect = datetime(2025, 12, 20, 23, 30, tzinfo=timezone(timedelta(hours=-5))).astimezone().replace(tzinfo=None)
    assert plan[0].taken == expect


def test_events_and_label(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    make_jpeg(src / "A1.JPG", "2025:12:24 09:00:00")
    make_jpeg(src / "A2.JPG", "2025:12:24 11:00:00")   # 2 時間後 → 同じイベント
    make_jpeg(src / "B1.JPG", "2025:12:24 18:30:00")   # 7.5 時間後 → 新しいイベント
    opts = OrganizeOptions(dest_root=tmp_path / "lib", folder_pattern="{YYYY}/{event}{_label}",
                           event_gap_hours=4, label="クリスマス", separate_by_type=False)
    rel = {p.src.name: p.dst.parent.relative_to(tmp_path / "lib").as_posix() for p in build_plan(collect_files([src]), opts)}
    assert rel["A1.JPG"] == rel["A2.JPG"] == "2025/2025-12-24_0900_クリスマス"
    assert rel["B1.JPG"] == "2025/2025-12-24_1830_クリスマス"
    opts.label = ""
    rel = {p.src.name: p.dst.parent.name for p in build_plan(collect_files([src]), opts)}
    assert rel["A1.JPG"] == "2025-12-24_0900"


def test_picks_rating_and_protect(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    make_arw_full(src / "DSC1.ARW", rating=0)
    make_jpeg_full(src / "DSC1.JPG", xmp_rating=4)       # ★は JPEG 側にのみ → RAW も一緒に選別
    make_arw_full(src / "DSC2.ARW", rating=1)
    make_arw_full(src / "DSC3.ARW", rating=0)
    os.chmod(src / "DSC3.ARW", stat.S_IREAD)              # カメラのプロテクト = 読み取り専用
    opts = OrganizeOptions(dest_root=tmp_path / "lib", pick_min_rating=3, pick_protected=True, move=True)
    plan = build_plan(collect_files([src]), opts)
    rel = {p.src.name: p.dst.relative_to(tmp_path / "lib").as_posix() for p in plan}
    assert rel["DSC1.ARW"] == "2025/2025-12-20/PICK/RAW/DSC1.ARW"
    assert rel["DSC1.JPG"] == "2025/2025-12-20/PICK/JPEG/DSC1.JPG"
    assert rel["DSC2.ARW"] == "2025/2025-12-20/RAW/DSC2.ARW"
    assert rel["DSC3.ARW"] == "2025/2025-12-20/PICK/RAW/DSC3.ARW"
    stats = execute_plan(plan)
    assert stats["errors"] == 0 and stats["kept_protected"] == 1
    assert (src / "DSC3.ARW").exists() and not (src / "DSC2.ARW").exists()   # プロテクトは元を残す
    assert os.access(tmp_path / "lib" / rel["DSC3.ARW"], os.W_OK)            # 整理先は編集可能


def test_proxies(tmp_path):
    card = tmp_path / "card" / "PRIVATE" / "M4ROOT"
    (card / "CLIP").mkdir(parents=True)
    (card / "SUB").mkdir()
    make_mp4(card / "CLIP" / "C0001.MP4", datetime(2025, 12, 22, 1, tzinfo=timezone.utc))
    make_mp4(card / "SUB" / "C0001S03.MP4", datetime(2025, 12, 22, 1, tzinfo=timezone.utc))
    srcs = [card / "CLIP", card / "SUB"]
    assert [p.name for p in collect_files(srcs)] == ["C0001.MP4"]
    files = collect_files(srcs, include_proxies=True)
    plan = build_plan(files, OrganizeOptions(dest_root=tmp_path / "lib", include_proxies=True))
    cats = {p.src.name: (p.category, p.dst.parent.name) for p in plan}
    assert cats["C0001S03.MP4"] == ("PROXY", "PROXY") and cats["C0001.MP4"] == ("MOVIE", "MOVIE")


def test_camera_token(tmp_path):
    src = tmp_path / "inbox" / "A-body"
    src.mkdir(parents=True)
    make_jpeg(src / "DSC1.JPG")
    opts = OrganizeOptions(dest_root=tmp_path / "lib", folder_pattern="{camera}/{YYYY}-{MM}-{DD}",
                           separate_by_type=False, camera_of=lambda p: p.parent.name)
    assert build_plan(collect_files([src]), opts)[0].dst.parent.relative_to(tmp_path / "lib") == \
        Path("A-body/2025-12-20")
