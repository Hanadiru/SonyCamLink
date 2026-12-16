"""exe に埋め込むバージョン情報（エクスプローラーの［プロパティ］→［詳細］に表示）を作る

使い方: python tools/make_version_info.py <出力ファイル>   → pyinstaller --version-file <出力ファイル>
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from sonycamlink import APP_NAME, __version__  # noqa: E402

TEMPLATE = """VSVersionInfo(
  ffi=FixedFileInfo(filevers={t}, prodvers={t}, mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('041104B0', [
      StringStruct('CompanyName', '{name}'),
      StringStruct('FileDescription', '{name} - カメラの写真をパソコンへ'),
      StringStruct('FileVersion', '{v}'),
      StringStruct('InternalName', '{name}'),
      StringStruct('OriginalFilename', '{name}.exe'),
      StringStruct('ProductName', '{name}'),
      StringStruct('ProductVersion', '{v}')])]),
    VarFileInfo([VarStruct('Translation', [0x0411, 1200])])
  ]
)
"""


def main(out: Path) -> int:
    nums = [int(x) for x in __version__.split(".")[:3]] + [0]
    nums = (nums + [0, 0, 0, 0])[:4]
    out.write_text(TEMPLATE.format(t=tuple(nums), v=__version__, name=APP_NAME), encoding="utf-8")
    print(f"{out} ({__version__})")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
