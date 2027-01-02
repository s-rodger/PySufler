"""Public build identity. Never includes paths, endpoints or user configuration."""
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

VERSION='3.1.1'
APP_ID='PySufler.Modern.Voice26RC'
ROOT=Path(getattr(sys,'_MEIPASS',Path(__file__).resolve().parents[1]))
STABLE_NAMESPACE = "PySufler-3.1-Stable"
PREVIEW_NAMESPACE = "PySufler-3.1-Preview"
PROFILE_SCHEMA = 1


def appdata_base():
    base = Path(os.environ.get("APPDATA") or Path.home())
    return base.parent if base.name.casefold() in {
        "pysufler-2.4", "pysufler-2.5-rc1", "pysufler-2.6", "pysufler-2.6-rc1", "pysufler-2.7",
        "pysufler-2.7-desktop", "pysufler-2.7-stable", "pysufler-2.8-preview", "pysufler-2.8-stable",
        "pysufler-2.9-preview", "pysufler-2.9-stable", "pysufler-3.0-preview", "pysufler-3.0-stable",
        "pysufler-3.1-preview", "pysufler-3.1-stable",
    } else base


def appdata_namespace(release):
    major, minor = (int(part) for part in release.split(".")[:2])
    if (major, minor) >= (3, 1):
        return PREVIEW_NAMESPACE if "-" in release else STABLE_NAMESPACE
    if release.startswith("3.0."):
        return "PySufler-3.0-Preview" if "-" in release else "PySufler-3.0-Stable"
    if release.startswith("2.9."):
        return "PySufler-2.9-Preview" if "-" in release else "PySufler-2.9-Stable"
    if release.startswith("2.8."):
        return "PySufler-2.8-Preview" if "-" in release else "PySufler-2.8-Stable"
    if release.startswith("2.7."):
        if "-" not in release:
            return "PySufler-2.7-Stable"
        # The first two previews have no profile lock. They keep their own data namespace.
        return "PySufler-2.7" if release in ("2.7.0-preview.1", "2.7.0-preview.2") else "PySufler-2.7-Desktop"
    if release.startswith("2.6."):
        return "PySufler-2.6" if "-preview." in release else "PySufler-2.6-RC1"
    return "PySufler-2.5-RC1"


@lru_cache(maxsize=1)
def build_info():
    try:
        data=json.loads((ROOT/'build-info.json').read_text(encoding='utf-8'))
        return {key:str(data.get(key,'')) for key in ('version','commit','built_at','profile_schema')}
    except (OSError,ValueError,TypeError):
        pass
    commit='unknown'
    if not getattr(sys,'frozen',False):
        try:
            flags=subprocess.CREATE_NO_WINDOW if sys.platform=='win32' else 0
            commit=subprocess.check_output(['git','rev-parse','--short=12','HEAD'],cwd=ROOT,creationflags=flags,timeout=2,stderr=subprocess.DEVNULL,text=True).strip()
            dirty=subprocess.check_output(['git','status','--porcelain','--untracked-files=normal'],cwd=ROOT,creationflags=flags,timeout=2,stderr=subprocess.DEVNULL,text=True)
            if dirty.strip():commit+=' + local'
        except (OSError,subprocess.SubprocessError):pass
    frontend=ROOT/'frontend'/'dist'/'index.html'
    date=datetime.fromtimestamp(frontend.stat().st_mtime,timezone.utc).isoformat(timespec='seconds') if frontend.exists() else 'not built'
    return {'version':VERSION,'commit':commit,'built_at':date,'profile_schema':str(PROFILE_SCHEMA)}
