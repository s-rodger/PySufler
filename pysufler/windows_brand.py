"""Native Windows chrome stays native: DWM colors + explicit application identity."""
import sys


def set_app_id(app_id):
    if sys.platform!='win32':return False
    try:
        import ctypes
        function=ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
        function.argtypes=[ctypes.c_wchar_p];function.restype=ctypes.c_long
        return function(app_id)==0
    except (OSError,AttributeError):return False


def get_app_id():
    if sys.platform!='win32':return None
    import ctypes
    value=ctypes.c_void_p()
    function=ctypes.windll.shell32.GetCurrentProcessExplicitAppUserModelID
    function.argtypes=[ctypes.POINTER(ctypes.c_void_p)];function.restype=ctypes.c_long
    if function(ctypes.byref(value))!=0:return None
    try:return ctypes.wstring_at(value.value)
    finally:
        free=ctypes.windll.ole32.CoTaskMemFree;free.argtypes=[ctypes.c_void_p];free(value)


def titlebar_theme(hwnd,dark):
    if sys.platform!='win32':return {}
    import ctypes
    from ctypes import wintypes
    api=ctypes.windll.dwmapi.DwmSetWindowAttribute
    api.argtypes=[wintypes.HWND,wintypes.DWORD,ctypes.c_void_p,wintypes.DWORD];api.restype=ctypes.c_long
    def set_value(attribute,value):
        native=wintypes.DWORD(value)
        return api(hwnd,attribute,ctypes.byref(native),ctypes.sizeof(native))==0
    def color(value):
        return int(value[1:3],16)|(int(value[3:5],16)<<8)|(int(value[5:7],16)<<16)
    # Older Windows versions simply reject unsupported optional color attributes.
    result={'dark':set_value(20,int(dark))}
    if not result['dark']:result['dark']=set_value(19,int(dark))
    result['caption']=set_value(35,color('#17181c' if dark else '#eceef3'))
    result['text']=set_value(36,color('#f0f1f5' if dark else '#242735'))
    return result
