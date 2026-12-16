from datetime import datetime, timezone
from pathlib import Path

from samples import make_arw, make_heif, make_jpeg, make_mp4, make_sony_xml
from sonycamlink.organizer import OrganizeOptions, build_plan, collect_files, execute_plan, remove_empty_dirs


def _card(root: Path) -> Path:
    d = root / "DCIM" / "100MSDCF"
    d.mkdir(parents=True)
    make_jpeg(d / "DSC00001.JPG")
    make_arw(d / "DSC00001.ARW")
    make_heif(d / "DSC00002.HIF")
    clip = root / "PRIVATE" / "M4ROOT" / "CLIP"
    clip.mkdir(parents=True)
    make_mp4(clip / "C0001.MP4", datetime(2025, 12, 22, 10, 30, tzinfo=timezone.utc))
    make_sony_xml(clip / "C0001M01.XML")
    thumb = root / "PRIVATE" / "M4ROOT" / "THMBNL"
    thumb.mkdir()
    make_jpeg(thumb / "C0001T01.JPG")  # 取り込み対象外
    return root


def test_plan_and_copy(tmp_path):
    card = _card(tmp_path / "card")
    lib = tmp_path / "lib"
    files = collect_files([card])
    assert len(files) == 5  # サムネイルは除外
    opts = OrganizeOptions(dest_root=lib)
    plan = build_plan(files, opts)
    rel = {p.src.name: p.dst.relative_to(lib).as_posix() for p in plan}
    assert rel["DSC00001.JPG"] == "2025/2025-12-20/JPEG/DSC00001.JPG"
    assert rel["DSC00001.ARW"] == "2025/2025-12-20/RAW/DSC00001.ARW"
    assert rel["DSC00002.HIF"] == "2025/2025-12-21/HEIF/DSC00002.HIF"
    assert rel["C0001.MP4"] == "2025/2025-12-22/MOVIE/C0001.MP4"
    assert rel["C0001M01.XML"] == "2025/2025-12-22/MOVIE/C0001M01.XML"

    stats = execute_plan(plan)
    assert stats["copied"] == 5 and stats["errors"] == 0
    assert all(p.dst.exists() and p.src.exists() for p in plan)

    # 2回目は同一ファイルとしてスキップ
    plan2 = build_plan(collect_files([card]), opts)
    assert all(p.action == "skip" for p in plan2)


def test_rename_and_move_and_conflict(tmp_path):
    card = _card(tmp_path / "card")
    lib = tmp_path / "lib"
    # 同名だが別内容のファイルを先に置いておく
    existing = lib / "2025-12-20" / "20251220_101112_DSC00001.JPG"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"other")
    opts = OrganizeOptions(dest_root=lib, folder_pattern="{YYYY}-{MM}-{DD}",
                           rename_pattern="{YYYY}{MM}{DD}_{hh}{mm}{ss}_{name}",
                           separate_by_type=False, move=True)
    plan = build_plan(collect_files([card]), opts)
    names = {p.src.name: p.dst.name for p in plan}
    assert names["DSC00001.JPG"] == "20251220_101112_DSC00001_1.JPG"
    assert names["DSC00001.ARW"] == "20251220_101112_DSC00001.ARW"
    mp4 = names["C0001.MP4"]
    assert mp4 == "20251222_193000_C0001.MP4"
    assert names["C0001M01.XML"] == mp4[:-4] + "M01.XML"
    stats = execute_plan(plan)
    assert stats["moved"] == 5 and stats["errors"] == 0
    assert not any(p.src.exists() for p in plan)
    remove_empty_dirs(card)
    assert not (card / "DCIM" / "100MSDCF").exists()


def test_xml_alone_follows_movie_naming(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    make_sony_xml(inbox / "C0005M01.XML")
    plan = build_plan(collect_files([inbox]), OrganizeOptions(dest_root=tmp_path / "lib"))
    assert plan[0].dst.relative_to(tmp_path / "lib").as_posix() == "2025/2025-12-22/MOVIE/C0005M01.XML"
