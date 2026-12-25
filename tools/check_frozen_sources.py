"""Verify app bytecode and bundled frontend against this checkout (build venv)."""
import hashlib
import json
import marshal
import sys
import types
from pathlib import Path
from PyInstaller.archive.readers import CArchiveReader

ROOT=Path(__file__).resolve().parents[1]


def canonical(code):
    if isinstance(code,types.CodeType):
        return (code.co_name,code.co_argcount,code.co_posonlyargcount,code.co_kwonlyargcount,
                code.co_flags,code.co_code,code.co_exceptiontable,code.co_stacksize,code.co_names,code.co_varnames,code.co_freevars,code.co_cellvars,
                tuple(canonical(c) for c in code.co_consts))
    return code


def check(exe):
    archive=CArchiveReader(str(exe))
    pyz=archive.open_embedded_archive('PYZ.pyz')
    mismatches=[];count=0
    for path in [ROOT/'config_manager.py',ROOT/'meeting_helper.py',*sorted((ROOT/'pysufler').glob('*.py'))]:
        module=path.relative_to(ROOT).with_suffix('').as_posix().replace('/','.')
        if module.endswith('.__init__'):module=module[:-9]
        if module not in pyz.toc:continue
        frozen=pyz.extract(module)
        source=compile(path.read_bytes(),str(path),'exec',dont_inherit=True,optimize=0)
        count+=1
        if canonical(frozen)!=canonical(source):mismatches.append(module)
    entry=marshal.loads(archive.extract('meeting_helper_web_gui'))
    if canonical(entry)!=canonical(compile((ROOT/'meeting_helper_web_gui.py').read_bytes(),'meeting_helper_web_gui.py','exec',dont_inherit=True,optimize=0)):
        mismatches.append('entry')
    target=exe.parent/'_internal'/'frontend'/'dist'
    frontend=[p for p in (ROOT/'frontend'/'dist').rglob('*') if p.is_file()]
    for path in frontend:
        other=target/path.relative_to(ROOT/'frontend'/'dist')
        if not other.exists() or hashlib.sha256(path.read_bytes()).digest()!=hashlib.sha256(other.read_bytes()).digest():
            mismatches.append('frontend/'+path.name)
    result={'modules':count+1,'frontend_files':len(frontend),'mismatches':mismatches}
    print(json.dumps(result),flush=True)
    return not mismatches


if __name__=='__main__':
    sys.exit(0 if check(Path(sys.argv[1]).resolve()) else 1)
