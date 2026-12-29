param(
    [Parameter(Mandatory=$true)][string]$Target,
    [string]$Destination=(Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) 'PySufler 2.5 Preview 2.lnk')
)
$ErrorActionPreference='Stop'
$Target=(Resolve-Path -LiteralPath $Target).Path
if ([IO.Path]::GetFileName($Target) -ne 'PySufler.exe') { throw 'Expected PySufler.exe' }
if (Test-Path -LiteralPath $Destination) { throw 'Shortcut already exists; existing file was not changed.' }
Add-Type -TypeDefinition @'
using System;
using System.Text;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
public static class PySuflerShortcut {
 [ComImport,Guid("00021401-0000-0000-C000-000000000046")] class LinkObject{}
 [ComImport,Guid("000214F9-0000-0000-C000-000000000046"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)] interface ILink {
  void GetPath([Out,MarshalAs(UnmanagedType.LPWStr)] StringBuilder s,int n,IntPtr data,uint flags);
  void GetIDList(out IntPtr p); void SetIDList(IntPtr p);
  void GetDescription([Out,MarshalAs(UnmanagedType.LPWStr)] StringBuilder s,int n);
  void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string s);
  void GetWorkingDirectory([Out,MarshalAs(UnmanagedType.LPWStr)] StringBuilder s,int n);
  void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string s);
  void GetArguments([Out,MarshalAs(UnmanagedType.LPWStr)] StringBuilder s,int n);
  void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string s);
  void GetHotkey(out short k); void SetHotkey(short k); void GetShowCmd(out int c); void SetShowCmd(int c);
  void GetIconLocation([Out,MarshalAs(UnmanagedType.LPWStr)] StringBuilder s,int n,out int i);
  void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string s,int i);
  void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string s,uint r); void Resolve(IntPtr h,uint f);
  void SetPath([MarshalAs(UnmanagedType.LPWStr)] string s);
 }
 [StructLayout(LayoutKind.Sequential)] struct Key { public Guid fmtid; public uint pid; }
 [StructLayout(LayoutKind.Explicit,Size=24)] struct Value {
  [FieldOffset(0)] public ushort vt; [FieldOffset(8)] public IntPtr ptr;
 }
 [ComImport,Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)] interface IStore {
  void GetCount(out uint n); void GetAt(uint n,out Key key); void GetValue(ref Key key,out Value value);
  void SetValue(ref Key key,ref Value value); void Commit();
 }
 [DllImport("ole32.dll")] static extern int PropVariantClear(ref Value value);
 public static string Create(string target,string destination) {
  object obj=new LinkObject();
  try {
   var link=(ILink)obj;
   link.SetPath(target);link.SetWorkingDirectory(System.IO.Path.GetDirectoryName(target));
   link.SetDescription("PySufler 2.0 Preview");link.SetIconLocation(target,0);link.SetShowCmd(1);
   var store=(IStore)obj;
   var key=new Key{fmtid=new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"),pid=5};
   var value=new Value{vt=31,ptr=Marshal.StringToCoTaskMemUni("PySufler.Modern.NaturalVoice.Preview25p2")};
   try { store.SetValue(ref key,ref value);store.Commit(); } finally {PropVariantClear(ref value);}
   ((IPersistFile)obj).Save(destination,true);
   Value check;store.GetValue(ref key,out check);
   try {return Marshal.PtrToStringUni(check.ptr);} finally {PropVariantClear(ref check);}
  } finally {Marshal.FinalReleaseComObject(obj);}
 }
}
'@
$appId=[PySuflerShortcut]::Create($Target,[IO.Path]::GetFullPath($Destination))
if ($appId -ne 'PySufler.Modern.NaturalVoice.Preview25p2') { throw 'AppUserModelID verification failed' }
Write-Output 'Shortcut created; AppUserModelID verified: PySufler.Modern.NaturalVoice.Preview25p2'
