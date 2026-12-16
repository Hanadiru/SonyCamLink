"""配布物に同梱するライセンス文書を集める（build.bat から呼ばれる）

使い方: python tools/collect_licenses.py <出力フォルダ>
    実行中の Python 環境から、exe に含まれるパッケージのライセンスファイルをコピーし、
    THIRD_PARTY_NOTICES.txt（一覧）を作る。Qt / PySide6 は LGPL-3.0 で利用している。
"""
from __future__ import annotations

import shutil
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUNDLED = ["PySide6_Essentials", "shiboken6", "pyftpdlib", "pyasyncore", "pyasynchat", "pyOpenSSL",
           "cryptography", "cffi", "pycparser", "pillow", "typing_extensions"]

HEADER = """SonyCamLink に含まれる第三者のソフトウェア / Third-party software included in SonyCamLink
==========================================================================================

このアプリは以下のソフトウェアを含みます。各ライセンスの全文は同じフォルダにあります。

Qt / PySide6 / Shiboken6 は GNU LGPL v3（LGPL-3.0-only）の条件で利用しています。
Qt のライブラリは _internal フォルダ内の DLL（Qt6*.dll・PySide6・shiboken6）として動的に
リンクされており、利用者は互換性のある別のビルドに差し替えることができます。
Qt と PySide6 のソースコードは https://download.qt.io/ と https://code.qt.io/ から入手できます。
LGPL-3.0 の全文は LGPL-3.0.txt、それが参照する GPL-3.0 の全文は GPL-3.0.txt にあります。

"""


def main(out: Path) -> int:
    out.mkdir(parents=True, exist_ok=True)
    lines = [HEADER]
    for name in BUNDLED:
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            print(f"見つかりません: {name}", file=sys.stderr)
            return 1
        meta = dist.metadata
        lic = meta.get("License-Expression") or meta.get("License") or ""
        if not lic:   # 分類子からライセンス名を拾う
            lic = ", ".join(c.split("::")[-1].strip() for c in meta.get_all("Classifier") or []
                            if c.startswith("License ::"))
        if len(lic) > 80:
            lic = lic.splitlines()[0][:80]
        dname = meta["Name"]
        lines.append(f"- {dname} {dist.version}  ({lic})  {meta.get('Home-page') or ''}".rstrip())
        for f in dist.files or []:
            fn = Path(str(f)).name.upper()
            if ("LICEN" in fn or "COPYING" in fn or "NOTICE" in fn) and ".dist-info" in str(f):
                src = Path(dist.locate_file(f))
                if src.is_file() and "COMMERCIAL" not in fn:
                    shutil.copyfile(src, out / f"{dname}-{Path(str(f)).name}")
    py_lic = Path(sys.base_prefix) / "LICENSE.txt"
    if py_lic.is_file():
        shutil.copyfile(py_lic, out / "Python-LICENSE.txt")
        lines.append(f"- Python {sys.version.split()[0]}  (PSF-2.0)  https://www.python.org/")
    for f in ("LGPL-3.0.txt", "GPL-3.0.txt"):
        shutil.copyfile(ROOT / "licenses" / f, out / f)
    (out / "THIRD_PARTY_NOTICES.txt").write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
    print(f"ライセンス文書: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
