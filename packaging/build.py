"""Build and smoke-check one native, portable Atlas delivery."""
import argparse
from hashlib import sha256
from importlib import metadata
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.request import urlopen
import zipfile

from prepare_assets import prepare

REPO = Path(__file__).resolve().parents[1]
NAME = "Chronicle RPG Atlas"
BOOKS = ("Atlas_1.0_Player_Rulebook.pdf", "Atlas_1.0_Game_Master_Rulebook.pdf")


def notices(output):
    folder = output / "Licenses"
    folder.mkdir()
    packages = []
    for dist in metadata.distributions():
        name = dist.metadata["Name"]
        packages.append(f"{name} {dist.version} · "
                        f"{dist.metadata.get('License-Expression') or 'см. лицензионные файлы дистрибутива'}")
        for entry in dist.files or []:
            if entry.parts and entry.parts[0].endswith(".dist-info") and (
                "licenses" in entry.parts or entry.name.lower().startswith(("license", "copying", "notice", "authors"))
            ):
                target = folder / name / Path(*entry.parts[1:])
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(dist.locate_file(entry), target)
    (folder / "Python-packages.txt").write_text("\n".join(sorted(set(packages))) + "\n", encoding="utf-8")
    urls = {
        "CPython.txt": f"https://raw.githubusercontent.com/python/cpython/v{platform.python_version()}/LICENSE",
        "Tcl.txt": "https://raw.githubusercontent.com/tcltk/tcl/core-8-6-16/license.terms",
        "Tk.txt": "https://raw.githubusercontent.com/tcltk/tk/core-8-6-16/license.terms",
    }
    for file, url in urls.items():
        with urlopen(url, timeout=30) as response:
            (folder / file).write_bytes(response.read())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=REPO / "dist")
    parser.add_argument("--books", type=Path, default=REPO / "release-books")
    parser.add_argument("--browser", action="store_true", help="Check login from two native browser sessions")
    args = parser.parse_args()
    args.out = args.out.resolve()
    machine = platform.machine().lower()
    if sys.platform == "win32" and machine in {"amd64", "x86_64"}:
        target = "Windows-x64"
    elif sys.platform == "darwin" and machine in {"arm64", "x86_64"}:
        target = "macOS-" + ("arm64" if machine == "arm64" else "x64")
    else:
        parser.error("Use native Windows x64, macOS arm64 or macOS x64 Python")
    import tkinter

    assert tkinter.Tcl().eval("info patchlevel"), "Tcl is required for the launcher"
    args.out.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="atlas-build-") as root:
        work = Path(root)
        stage = work / "assets"
        prepare(REPO, stage)
        shutil.copyfile(REPO / "packaging/version.txt", stage / "version.txt")
        subprocess.run(
            [sys.executable, "-m", "PyInstaller", "--noconfirm", "--distpath", str(work / "dist"),
             "--workpath", str(work / "work"), str(REPO / "packaging/atlas.spec")],
            cwd=REPO, env={**os.environ, "ATLAS_BUILD_STAGE": str(stage)}, check=True)
        delivery = work / "delivery"
        delivery.mkdir()
        if sys.platform == "darwin":
            source = work / "dist" / (NAME + ".app")
            app = delivery / source.name
            source.rename(app)
            executable = app / "Contents" / "MacOS" / NAME
            signing = subprocess.run(["codesign", "-dv", "--verbose=2", str(app)], text=True,
                                     capture_output=True)
            signed = "ad-hoc" if "Signature=adhoc" in signing.stderr else "unsigned or unknown"
            signature = f"macOS signature: {signed}. Not notarized."
        else:
            app = delivery / NAME
            (work / "dist" / NAME).rename(app)
            executable = app / (NAME + ".exe")
            signature = "Windows Authenticode: no signing step."
        # Verify the relocated application before arranging distribution metadata.
        subprocess.run([sys.executable, str(REPO / "packaging/verify_release.py"), str(executable),
                        *(["--browser"] if args.browser else [])], cwd=work, check=True)
        shutil.copyfile(REPO / "packaging/ПЕРВЫЙ-ЗАПУСК.txt", delivery / "ПЕРВЫЙ-ЗАПУСК.txt")
        shutil.copyfile(REPO / "packaging/THIRD_PARTY.md", delivery / "THIRD_PARTY.md")
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO, text=True).strip()
        (delivery / "VERSION.txt").write_text(f"{NAME} 1.0 RC\n{target}\nCommit {commit}\n{signature}\n",
                                              encoding="utf-8")
        for book in BOOKS:
            source = args.books / book
            if source.is_file():
                (delivery / "Документация").mkdir(exist_ok=True)
                shutil.copyfile(source, delivery / "Документация" / book)
        notices(delivery)
        basename = f"Chronicle-RPG-Atlas-1.0-{target}"
        temporary_archive = work / (basename + ".zip")
        if sys.platform == "darwin":
            subprocess.run(["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", str(delivery),
                            str(temporary_archive)], check=True)
        else:
            shutil.make_archive(str(temporary_archive.with_suffix("")), "zip", root_dir=delivery)
        with zipfile.ZipFile(temporary_archive) as archive:
            damaged = archive.testzip()
            if damaged:
                raise ValueError(f"Damage in {damaged}")
            forbidden = {".git", "secrets.toml", "kalista_save.json", "verify_release.py", "__pycache__"}
            if any(forbidden & set(Path(member).parts) for member in archive.namelist()):
                raise ValueError("Unapproved files in release archive")
        output = args.out / temporary_archive.name
        shutil.copyfile(temporary_archive, output)
        digest = sha256(output.read_bytes()).hexdigest()
        output.with_suffix(".zip.sha256").write_text(f"{digest}  {output.name}\n", encoding="ascii")
        print(f"{output.name} {output.stat().st_size} bytes SHA-256 {digest}")


if __name__ == "__main__":
    main()
