"""Filesystem locations shared by the desktop launcher and Streamlit."""
import os
from pathlib import Path
import sys

VERSION = "1.0 RC"
TITLE = "Chronicle RPG Atlas"


def data_directory(source=None):
    override = os.environ.get("ATLAS_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    if source is not None:
        return Path(source)
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / TITLE
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / TITLE
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "chronicle-rpg-atlas"
