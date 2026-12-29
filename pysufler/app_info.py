"""Public build identity. Never includes paths, endpoints or user configuration."""
import json
import subprocess
import sys
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

VERSION='2.5.0-preview.3'
APP_ID='PySufler.Modern.NaturalVoice.Preview25p3'
ROOT=Path(getattr(sys,'_MEIPASS',Path(__file__).resolve().parents[1]))


@lru_cache(maxsize=1)
def build_info():
    try:
        data=json.loads((ROOT/'build-info.json').read_text(encoding='utf-8'))
        return {key:str(data.get(key,'')) for key in ('version','commit','built_at')}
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
    return {'version':VERSION,'commit':commit,'built_at':date}
