"""Freeze public source revision/date before PyInstaller; no user config read."""
import json
import subprocess
import sys
from datetime import datetime,timezone
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from pysufler.app_info import PROFILE_SCHEMA, VERSION

def prepare(path=None):
    flags=subprocess.CREATE_NO_WINDOW if sys.platform=='win32' else 0
    commit=subprocess.check_output(['git','rev-parse','--short=12','HEAD'],cwd=ROOT,text=True,creationflags=flags).strip()
    dirty=subprocess.check_output(['git','status','--porcelain','--untracked-files=normal'],cwd=ROOT,text=True,creationflags=flags)
    if dirty.strip():raise SystemExit('Commit runtime changes before preparing the final build metadata')
    path = Path(path) if path else ROOT / "dist" / "build-info.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    value={'version':VERSION,'commit':commit,'built_at':datetime.now(timezone.utc).isoformat(timespec='seconds'),
           'profile_schema':PROFILE_SCHEMA}
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(value))
if __name__=='__main__':prepare(sys.argv[1] if len(sys.argv) > 1 else None)
