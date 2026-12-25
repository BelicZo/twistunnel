from __future__ import annotations

import argparse
import hashlib
import platform
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENTRYPOINT = ROOT / "packaging" / "entrypoint.py"
APP_NAME = "twistunnel"

_SYSTEM_TAGS = {
    "windows": "windows",
    "linux": "linux",
    "darwin": "macos",
}

_ARCH_TAGS = {
    "amd64": "x86_64",
    "x86_64": "x86_64",
    "arm64": "arm64",
    "aarch64": "arm64",
    "x86": "x86",
    "i386": "x86",
    "i686": "x86",
}


def platform_tag() -> str:
    system = platform.system().lower()
    return _SYSTEM_TAGS.get(system, system)


def arch_tag() -> str:
    machine = platform.machine().lower()
    return _ARCH_TAGS.get(machine, machine)


def hidden_imports() -> list[str]:
    if platform.system() == "Linux":
        return [
            "twisted.internet.epollreactor",
            "twisted.internet.pollreactor",
            "twisted.internet.selectreactor",
        ]
    return ["twisted.internet.selectreactor"]


def app_version() -> str:
    src = str(ROOT / "src")
    if src not in sys.path:
        sys.path.insert(0, src)
    from twistunnel import __version__

    return __version__


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Build a standalone twistunnel binary for the current platform with PyInstaller"
    )
    parser.add_argument(
        "--dist-dir",
        type=Path,
        default=ROOT / "dist" / "bin",
        help="output directory for the final binary and checksum (default: dist/bin)",
    )
    parser.add_argument(
        "--keep-build",
        action="store_true",
        help="keep PyInstaller work/spec staging directories under build/",
    )
    args = parser.parse_args()

    version = app_version()
    target_platform = platform_tag()
    arch = arch_tag()
    suffix = ".exe" if target_platform == "windows" else ""
    output_name = f"{APP_NAME}-{version}-{target_platform}-{arch}{suffix}"

    stage_dir = ROOT / "build" / "pyinstaller-dist"
    work_dir = ROOT / "build" / "pyinstaller-work"
    spec_dir = ROOT / "build" / "pyinstaller-spec"
    for path in (stage_dir, work_dir, spec_dir):
        if path.exists():
            shutil.rmtree(path)

    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--console",
        "--noupx",
        "--name",
        APP_NAME,
        "--distpath",
        str(stage_dir),
        "--workpath",
        str(work_dir),
        "--specpath",
        str(spec_dir),
        "--paths",
        str(ROOT / "src"),
        "--copy-metadata",
        "twisted",
    ]
    for module in hidden_imports():
        command.extend(["--hidden-import", module])
    command.append(str(ENTRYPOINT))

    print("Running PyInstaller:", " ".join(command), flush=True)
    subprocess.run(command, check=True, cwd=ROOT)

    built = stage_dir / f"{APP_NAME}{suffix}"
    if not built.is_file():
        raise SystemExit(f"expected built binary not found: {built}")

    args.dist_dir.mkdir(parents=True, exist_ok=True)
    final_path = args.dist_dir / output_name
    shutil.copy2(built, final_path)
    digest = hashlib.sha256(final_path.read_bytes()).hexdigest()
    checksum_path = final_path.with_name(final_path.name + ".sha256")
    checksum_path.write_text(f"{digest}  {final_path.name}\n", encoding="utf-8")

    print(f"Built binary: {final_path} ({final_path.stat().st_size} bytes)")
    print(f"SHA256: {digest}")
    print(f"Checksum file: {checksum_path}")

    if not args.keep_build:
        shutil.rmtree(work_dir, ignore_errors=True)
        shutil.rmtree(spec_dir, ignore_errors=True)
        shutil.rmtree(stage_dir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
