from datetime import datetime, timezone

from samples import make_arw, make_heif, make_jpeg, make_mp4, make_sony_xml
from sonycamlink.metadata import read_media_info


def test_jpeg(tmp_path):
    info = read_media_info(make_jpeg(tmp_path / "DSC00001.JPG"))
    assert info.taken == datetime(2025, 12, 20, 10, 11, 12)
    assert info.source == "exif" and info.model == "ILCE-7M5"


def test_arw_tiff(tmp_path):
    info = read_media_info(make_arw(tmp_path / "DSC00001.ARW", "2024:01:02 03:04:05"))
    assert info.taken == datetime(2024, 1, 2, 3, 4, 5) and info.source == "exif"


def test_heif(tmp_path):
    info = read_media_info(make_heif(tmp_path / "DSC00002.HIF"))
    assert info.taken == datetime(2025, 12, 21, 8, 9, 10) and info.source == "exif"


def test_mp4_mvhd(tmp_path):
    utc = datetime(2025, 12, 22, 1, 2, 3, tzinfo=timezone.utc)
    info = read_media_info(make_mp4(tmp_path / "C0001.MP4", utc))
    assert info.source == "mvhd"
    assert info.taken == utc.astimezone().replace(tzinfo=None)


def test_mp4_prefers_xml(tmp_path):
    make_mp4(tmp_path / "C0001.MP4", datetime(2020, 1, 1, tzinfo=timezone.utc))
    make_sony_xml(tmp_path / "C0001M01.XML")
    info = read_media_info(tmp_path / "C0001.MP4")
    assert info.taken == datetime(2025, 12, 22, 19, 30) and info.source == "xml"
    assert info.model == "ILCE-7M5"


def test_fallback_mtime(tmp_path):
    p = tmp_path / "broken.JPG"
    p.write_bytes(b"not a jpeg")
    assert read_media_info(p).source == "mtime"
