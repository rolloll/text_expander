"""빌드할 때마다 실행되는 버전 번호 증가 스크립트 (build.bat에서 호출).

- VERSION 파일의 build 번호를 1 증가시켜 저장한다 (MAJOR.MINOR.BUILD).
- _version.py 를 생성해 앱(gui.py)이 창 제목에 버전을 표시할 수 있게 한다.
- PyInstaller용 version_info.txt(윈도우 exe 속성/파일 버전 리소스)를 생성한다.
- 표준출력으로 새 버전 문자열 하나만 출력한다 (build.bat이 그대로 캡처해서 사용).
"""
import os
import re

from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
VERSION_PATH = os.path.join(BASE_DIR, "VERSION")
VERSION_PY_PATH = os.path.join(BASE_DIR, "_version.py")
VERSION_INFO_PATH = os.path.join(BASE_DIR, "version_info.txt")


def _read_current_version():
    if os.path.exists(VERSION_PATH):
        text = open(VERSION_PATH, "r", encoding="utf-8").read().strip()
        m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", text)
        if m:
            return tuple(int(x) for x in m.groups())
    return (1, 0, 0)


def _write_version_py(version_str):
    with open(VERSION_PY_PATH, "w", encoding="utf-8") as f:
        f.write(f'__version__ = "{version_str}"\n')


def _write_pyinstaller_version_info(major, minor, build, version_str):
    info = VSVersionInfo(
        ffi=FixedFileInfo(
            filevers=(major, minor, build, 0),
            prodvers=(major, minor, build, 0),
            mask=0x3F, flags=0x0, OS=0x4, fileType=0x1, subtype=0x0, date=(0, 0),
        ),
        kids=[
            StringFileInfo([StringTable("040904B0", [
                StringStruct("CompanyName", "Your Company"),
                StringStruct("FileDescription", "Text Expander"),
                StringStruct("FileVersion", version_str),
                StringStruct("InternalName", "TextExpander"),
                StringStruct("OriginalFilename", "TextExpander.exe"),
                StringStruct("ProductName", "Text Expander"),
                StringStruct("ProductVersion", version_str),
            ])]),
            VarFileInfo([VarStruct("Translation", [1033, 1200])]),
        ],
    )
    with open(VERSION_INFO_PATH, "w", encoding="utf-8") as f:
        f.write(str(info))


def main():
    major, minor, build = _read_current_version()
    build += 1
    version_str = f"{major}.{minor}.{build}"
    with open(VERSION_PATH, "w", encoding="utf-8") as f:
        f.write(version_str + "\n")
    _write_version_py(version_str)
    _write_pyinstaller_version_info(major, minor, build, version_str)
    print(version_str)


if __name__ == "__main__":
    main()
