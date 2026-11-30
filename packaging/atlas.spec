# -*- mode: python ; coding: utf-8 -*-
import os
from pathlib import Path
import sys
from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

repo = Path(SPECPATH).parent
stage = Path(os.environ["ATLAS_BUILD_STAGE"])
name = "Chronicle RPG Atlas"
modules = [path.stem for path in repo.glob("kalista_*.py")
           if path.stem not in {"kalista_app", "kalista_setup", "kalista_online", "kalista_desktop"}]
analysis = Analysis(
    [str(repo / "kalista_desktop.py")], pathex=[str(repo)],
    binaries=[],
    datas=[
        (str(repo / "kalista_app.py"), "."),
        (str(repo / ".streamlit/config.toml"), ".streamlit"),
        (str(repo / "components/tactical_map/index.html"), "components/tactical_map"),
        (str(stage / "components/tactical_map/maps"), "components/tactical_map/maps"),
    ] + collect_data_files("streamlit") + copy_metadata("streamlit", recursive=True),
    hiddenimports=modules + collect_submodules("streamlit"),
    excludes=["IPython", "pytest", "playwright", "matplotlib", "scipy", "notebook", "jupyter"],
)
bundle = PYZ(analysis.pure)
icon = stage / ("atlas.icns" if sys.platform == "darwin" else "atlas.ico")
exe = EXE(bundle, analysis.scripts, [], exclude_binaries=True, name=name,
          console=False, icon=str(icon), version=str(stage / "version.txt") if sys.platform == "win32" else None,
          upx=False)
collection = COLLECT(exe, analysis.binaries, analysis.datas, name=name, upx=False)
if sys.platform == "darwin":
    app = BUNDLE(collection, name=name + ".app", icon=str(icon),
                 bundle_identifier="org.chroniclerpg.atlas",
                 version="1.0", info_plist={"CFBundleShortVersionString": "1.0",
                                          "CFBundleVersion": "1.0.0",
                                          "NSHighResolutionCapable": True})
