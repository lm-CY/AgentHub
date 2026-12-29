"""Windows child ownership. One kill-on-close job per component, never by process name."""
import ctypes
from ctypes import wintypes as w
import os
import sys
import subprocess
from pathlib import Path

if os.name == 'nt':
    k = ctypes.WinDLL("kernel32",use_last_error=True)
    k.CreateJobObjectW.argtypes = [w.LPVOID,w.LPCWSTR]
    k.CreateJobObjectW.restype = w.HANDLE
    k.SetInformationJobObject.argtypes = [w.HANDLE,w.INT,w.LPVOID,w.DWORD]
    k.AssignProcessToJobObject.argtypes = [w.HANDLE,w.HANDLE]
    k.CloseHandle.argtypes = [w.HANDLE]


class Job:
    def __init__(self, child):
        self.job = None
        if os.name!='nt':
            return
        handle = k.CreateJobObjectW(None,None)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        self.job = handle
        # JOBOBJECT_EXTENDED_LIMIT_INFORMATION on Win64. LimitFlags is at
        # offset 16 in BasicLimitInformation. No process outside this job is affected.
        if ctypes.sizeof(w.HANDLE)!=8:
            self.close()
            raise RuntimeError("Windows x64 required")
        info = ctypes.create_string_buffer(144)
        w.DWORD.from_buffer(info,16).value = 0x2000
        if not (k.SetInformationJobObject(handle,9,ctypes.byref(info),ctypes.sizeof(info))
                and k.AssignProcessToJobObject(handle,w.HANDLE(int(child._handle)))):
            error=ctypes.get_last_error()
            self.close()
            raise ctypes.WinError(error)

    def close(self):
        if self.job:
            k.CloseHandle(self.job)
            self.job=None


def startup_command(data):
    return subprocess.list2cmdline([str(Path(sys.executable).with_name("pythonw.exe")),
                                    "-B","-X","utf8","-m","agenthub.supervisor","watch","--data",str(data)])


def autostart(data, action):
    """Manage just this user's explicit AgentHub logon entry, never a service."""
    import winreg
    command=startup_command(data)
    if not Path(sys.executable).with_name("pythonw.exe").is_file() or len(command)>259:
        raise ValueError("Use a shorter installation path with embedded pythonw.exe")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER,r"Software\Microsoft\Windows\CurrentVersion\Run") as key:
        try:
            current=winreg.QueryValueEx(key,'AgentHub')[0]
        except FileNotFoundError:
            current=None
        if current is not None and current!=command and action!='status':
            raise ValueError("Existing AgentHub logon entry belongs to another installation")
        if action=='on':
            winreg.SetValueEx(key,'AgentHub',0,winreg.REG_SZ,command)
            return True
        if action=='off' and current==command:
            winreg.DeleteValue(key,'AgentHub')
        return current==command and action!='off'
