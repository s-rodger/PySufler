"""Verify app bytecode and bundled frontend against this checkout (build venv)."""
import hashlib
import json
import marshal
import sys
import types
import struct
from pathlib import Path
from PyInstaller.archive.readers import CArchiveReader

ROOT=Path(__file__).resolve().parents[1]


def pe_icon_frames(exe):
    if sys.platform!='win32':return None
    import ctypes
    from ctypes import wintypes
    api=ctypes.windll.kernel32
    api.LoadLibraryExW.argtypes=[wintypes.LPCWSTR,wintypes.HANDLE,wintypes.DWORD];api.LoadLibraryExW.restype=wintypes.HMODULE
    api.FindResourceW.argtypes=[wintypes.HMODULE,ctypes.c_void_p,ctypes.c_void_p];api.FindResourceW.restype=ctypes.c_void_p
    api.LoadResource.argtypes=[wintypes.HMODULE,ctypes.c_void_p];api.LoadResource.restype=ctypes.c_void_p
    api.LockResource.argtypes=[ctypes.c_void_p];api.LockResource.restype=ctypes.c_void_p
    api.SizeofResource.argtypes=[wintypes.HMODULE,ctypes.c_void_p];api.SizeofResource.restype=wintypes.DWORD
    api.FreeLibrary.argtypes=[wintypes.HMODULE]
    module=api.LoadLibraryExW(str(exe),None,2)
    if not module:raise OSError('Cannot read EXE resources')
    def resource(name,kind):
        value=api.FindResourceW(module,name,kind)
        if not value:raise ValueError('Missing icon resource')
        return ctypes.string_at(api.LockResource(api.LoadResource(module,value)),api.SizeofResource(module,value))
    names=[]
    callback_type=ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HMODULE,ctypes.c_void_p,ctypes.c_void_p,wintypes.LPARAM)
    callback=callback_type(lambda mod,kind,name,param:(names.append(name) or True))
    api.EnumResourceNamesW.argtypes=[wintypes.HMODULE,ctypes.c_void_p,callback_type,wintypes.LPARAM]
    try:
        api.EnumResourceNamesW(module,14,callback,0)
        group=resource(names[0],14)
        count=struct.unpack_from('<H',group,4)[0]
        result={}
        for i in range(count):
            w,h,_,_,planes,bits,length,identifier=struct.unpack_from('<BBBBHHIH',group,6+14*i)
            result[w or 256]=resource(identifier,3)
        return result
    finally:api.FreeLibrary(module)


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
    icon=(ROOT/'meeting_helper.ico').read_bytes()
    if (exe.parent/'_internal'/'meeting_helper.ico').read_bytes()!=icon:mismatches.append('window_icon')
    frames=pe_icon_frames(exe)
    expected={}
    for i in range(struct.unpack_from('<H',icon,4)[0]):
        w,h,_,_,planes,bits,length,offset=struct.unpack_from('<BBBBHHII',icon,6+16*i)
        expected[w or 256]=icon[offset:offset+length]
    if frames is not None and frames!=expected:mismatches.append('exe_icon')
    result={'modules':count+1,'frontend_files':len(frontend),'icon_sizes':sorted(frames or expected),'mismatches':mismatches}
    print(json.dumps(result),flush=True)
    return not mismatches


if __name__=='__main__':
    sys.exit(0 if check(Path(sys.argv[1]).resolve()) else 1)
