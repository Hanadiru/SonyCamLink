"""受信しながら振り分け（撮影ごとの逐次整理）と、整理先と同じファイルを受信フォルダに残さない動作"""
import ftplib
import os
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path

from samples import make_arw_full, make_jpeg, make_jpeg_full, make_mp4, make_sony_xml
from sonycamlink.ftp_server import FtpAccount, FtpReceiver
from sonycamlink.live_organize import EventTracker, LiveOrganizer, LiveState, ShotGrouper
from sonycamlink.organizer import OrganizeOptions, _assign_events, build_plan, execute_plan


# ---------------------------------------------------------------- 撮影ごとのまとめ
def test_shot_grouper_groups_raw_jpeg_and_movie_xml(tmp_path):
    g = ShotGrouper()
    assert g.add(tmp_path / "DSC00001.ARW") == []
    assert g.add(tmp_path / "DSC00001.JPG") == []
    done = g.add(tmp_path / "C0001.MP4")                     # 次の撮影が届いた → 前の撮影はそろった
    assert done == [[tmp_path / "DSC00001.ARW", tmp_path / "DSC00001.JPG"]]
    assert g.add(tmp_path / "C0001M01.XML") == []            # 動画の XML は動画と同じ撮影
    assert g.flush() == [tmp_path / "C0001.MP4", tmp_path / "C0001M01.XML"]
    assert g.pending == 0 and g.flush() == []


# ---------------------------------------------------------------- イベント分け
def test_event_tracker_matches_batch_and_spans_shots():
    times = {Path(f"{i}.ARW"): datetime(2025, 12, 24, h, m) for i, (h, m) in
             enumerate([(9, 0), (9, 30), (11, 0), (18, 0), (18, 5)])}
    batch = _assign_events(times, 4.0)
    tr = EventTracker(4.0)
    live = {}
    for p, t in times.items():                               # 1 枚ずつ届く
        live.update(tr.assign({p: t}))
    assert live == batch
    assert len(set(live.values())) == 2
    # 少し前に撮った写真が後から届いても（再送など）同じイベントに入る
    assert tr.assign({Path("late.ARW"): datetime(2025, 12, 24, 10, 0)})[Path("late.ARW")] == "2025-12-24_0900"
    # 間隔 0 = 日ごと
    day = EventTracker(0)
    assert day.assign({Path("a"): datetime(2025, 1, 1, 8)}) == day.assign({Path("a"): datetime(2025, 1, 1, 23)})


def test_live_plan_keeps_event_and_pick_across_shots(tmp_path):
    inbox, lib = tmp_path / "in", tmp_path / "lib"
    inbox.mkdir()
    state = LiveState()
    opts = OrganizeOptions(dest_root=lib, folder_pattern="{event}", move=True, pick_min_rating=3, live=state)
    # 1 撮影目: JPEG（★4）が先、RAW（★なし）が後の別撮影扱いで届いても PICK にそろう
    j = make_jpeg_full(inbox / "DSC00001.JPG", dt="2025:12:24 09:00:00", xmp_rating=4)
    p1 = build_plan([j], opts)
    r = make_arw_full(inbox / "DSC00001.ARW", dt="2025:12:24 09:00:00", rating=None)
    p2 = build_plan([r], opts)
    assert p1[0].picked and p2[0].picked
    assert p1[0].dst.parent.parent == p2[0].dst.parent.parent
    # 2 撮影目（1 時間後）は同じイベント
    k = make_jpeg_full(inbox / "DSC00002.JPG", dt="2025:12:24 10:00:00", xmp_rating=None)
    p3 = build_plan([k], opts)
    assert p3[0].dst.relative_to(lib).parts[0] == p1[0].dst.relative_to(lib).parts[0] == "2025-12-24_0900"


def test_movie_and_xml_in_same_shot_go_together(tmp_path):
    inbox = tmp_path / "in"
    inbox.mkdir()
    mp4 = make_mp4(inbox / "C0001.MP4", datetime(2025, 12, 22, 10, 30, tzinfo=timezone.utc))
    xml = make_sony_xml(inbox / "C0001M01.XML")
    plan = build_plan([mp4, xml], OrganizeOptions(dest_root=tmp_path / "lib", move=True, live=LiveState()))
    assert {p.dst.parent.parent for p in plan} == {plan[0].dst.parent.parent}


# ---------------------------------------------------------------- 整理先と同じファイル
def _dup_setup(tmp_path, move=True):
    inbox, lib = tmp_path / "in", tmp_path / "lib"
    inbox.mkdir()
    src = make_jpeg(inbox / "DSC1.JPG")
    opts = OrganizeOptions(dest_root=lib, move=move)
    first = build_plan([src], opts)
    shutil.copy2(src, first[0].dst.parent.mkdir(parents=True, exist_ok=True) or first[0].dst)  # 既に整理済み
    return src, opts


def test_duplicate_in_destination_is_removed_from_inbox(tmp_path):
    src, opts = _dup_setup(tmp_path)
    plan = build_plan([src], opts)
    assert plan[0].action == "skip" and plan[0].drop_source
    stats = execute_plan(plan)
    assert not src.exists() and plan[0].dst.exists()
    assert stats["removed_dup"] == 1 and stats["errors"] == 0
    assert "削除" in plan[0].reason


def test_duplicate_kept_when_copy_mode(tmp_path):
    src, opts = _dup_setup(tmp_path, move=False)
    plan = build_plan([src], opts)
    execute_plan(plan)
    assert src.exists() and not plan[0].drop_source


def test_duplicate_kept_when_protected(tmp_path):
    src, opts = _dup_setup(tmp_path)
    os.chmod(src, 0o444)                                     # カメラのプロテクト（読み取り専用）
    try:
        plan = build_plan([src], opts)
        stats = execute_plan(plan)
        assert src.exists() and stats["kept_protected"] == 1 and stats["removed_dup"] == 0
    finally:
        os.chmod(src, 0o644)


def test_duplicate_kept_if_destination_changed_after_planning(tmp_path):
    src, opts = _dup_setup(tmp_path)
    plan = build_plan([src], opts)
    plan[0].dst.write_bytes(b"changed")                      # 計画後に整理先が書き換わった
    stats = execute_plan(plan)
    assert src.exists() and stats["errors"] == 1


def test_duplicate_created_after_planning_also_removed(tmp_path):
    inbox, lib = tmp_path / "in", tmp_path / "lib"
    inbox.mkdir()
    src = make_jpeg(inbox / "DSC1.JPG")
    plan = build_plan([src], OrganizeOptions(dest_root=lib, move=True))
    assert plan[0].action == "move"
    plan[0].dst.parent.mkdir(parents=True)
    shutil.copy2(src, plan[0].dst)                           # 計画後に同じ内容が作られた
    stats = execute_plan(plan)
    assert not src.exists() and stats["removed_dup"] == 1


# ---------------------------------------------------------------- ワーカー・受信中の判定
def test_live_organizer_runs_in_order_and_exits_when_idle(monkeypatch):
    monkeypatch.setattr(LiveOrganizer, "IDLE_EXIT_SEC", 0.2)
    seen, errs = [], []

    def work(n):
        if n == 2:
            raise ValueError("boom")
        seen.append(n)
    lo = LiveOrganizer(work, on_error=errs.append)
    for n in range(5):
        lo.submit(n)
    assert lo.wait_idle(5)
    assert seen == [0, 1, 3, 4] and len(errs) == 1 and not lo.busy
    time.sleep(0.6)
    assert lo._thread is None                                # 待機中はスレッドを残さない
    lo.submit(9)
    assert lo.wait_idle(5) and seen[-1] == 9


def test_receiver_counts_transfers_in_progress(tmp_path):
    r = FtpReceiver()
    r.start(str(tmp_path), 0, accounts=[FtpAccount(name="A", user="cam", password="pw123456")],
            host="127.0.0.1", passive_range=(0, 0))
    try:
        f = ftplib.FTP(timeout=5)
        f.connect("127.0.0.1", r._server.address[1])
        f.login("cam", "pw123456")
        f.voidcmd("TYPE I")
        c = f.transfercmd("STOR DSC1.ARW")
        c.sendall(b"x" * 100_000)
        end = time.time() + 5
        while r.receiving != 1 and time.time() < end:
            time.sleep(0.02)
        assert r.receiving == 1
        c.close()
        f.voidresp()
        end = time.time() + 5
        while r.receiving and time.time() < end:
            time.sleep(0.02)
        assert r.receiving == 0
        f.quit()
    finally:
        r.stop()


def test_move_on_same_drive_is_rename_without_overwrite(tmp_path, monkeypatch):
    from sonycamlink import organizer
    inbox, lib = tmp_path / "in", tmp_path / "lib"
    inbox.mkdir()
    src = make_jpeg(inbox / "DSC1.JPG")
    ino = src.stat().st_ino
    copies = []
    monkeypatch.setattr(organizer, "_copy_verified", lambda *a: copies.append(a) or 0)
    plan = build_plan([src], OrganizeOptions(dest_root=lib, move=True))
    stats = execute_plan(plan)
    assert not src.exists() and plan[0].dst.stat().st_ino == ino     # データのコピーなし
    assert copies == [] and stats["moved"] == 1 and stats["bytes"] > 0
    # 上書きしない
    other = make_jpeg(inbox / "X.JPG", dt="2024:01:01 00:00:00")
    target = lib / "exists.JPG"
    target.write_bytes(b"keep")
    import pytest
    with pytest.raises(FileExistsError):
        organizer._rename_no_overwrite(other, target)
    assert target.read_bytes() == b"keep" and other.exists()


def test_default_is_organize_after_receiving(tmp_path, monkeypatch):
    import json
    monkeypatch.setenv("APPDATA", str(tmp_path))
    from sonycamlink.config import AppConfig, config_dir
    assert AppConfig().organize_live is False
    # 前の版が自動で保存した「オン」は既定（オフ）に戻す。自分で選んだ「オン」はそのまま
    config_dir().mkdir(parents=True, exist_ok=True)
    (config_dir() / "config.json").write_text(json.dumps({"organize_live": True}))
    assert AppConfig.load().organize_live is False
    (config_dir() / "config.json").write_text(json.dumps({"organize_live": True, "organize_live_chosen": True}))
    assert AppConfig.load().organize_live is True
