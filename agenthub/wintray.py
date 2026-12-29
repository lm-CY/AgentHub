"""Native per-user notification icon. No browser or third-party GUI library at boot."""
import ctypes as c
from ctypes import wintypes as w
from pathlib import Path

UINT_PTR=c.c_size_t
LONG_PTR=c.c_ssize_t
WNDPROC=c.WINFUNCTYPE(LONG_PTR,w.HWND,w.UINT,UINT_PTR,LONG_PTR)
class WindowClass(c.Structure):
    _fields_=[('style',w.UINT),('wndproc',WNDPROC),('cls_extra',c.c_int),('win_extra',c.c_int),
              ('instance',w.HANDLE),('icon',w.HANDLE),('cursor',w.HANDLE),('brush',w.HANDLE),
              ('menu',w.LPCWSTR),('classname',w.LPCWSTR)]

class IconData(c.Structure):
    _fields_=[('size',w.DWORD),('hwnd',w.HWND),('uid',w.UINT),('flags',w.UINT),
              ('callback',w.UINT),('icon',w.HANDLE),('tooltip',w.WCHAR*128),
              ('state',w.DWORD),('mask',w.DWORD),('info',w.WCHAR*256),('version',w.UINT),
              ('title',w.WCHAR*64),('infoflags',w.DWORD),('guid',c.c_byte*16),('balloon',w.HANDLE)]

user=c.WinDLL('user32',use_last_error=True)
shell=c.WinDLL('shell32',use_last_error=True)
kernel=c.WinDLL('kernel32',use_last_error=True)
def api(lib,name,result,*args):
    fn=getattr(lib,name)
    fn.argtypes=args
    fn.restype=result
    return fn

getmodule=api(kernel,'GetModuleHandleW',w.HANDLE,w.LPCWSTR)
register=api(user,'RegisterClassW',w.ATOM,c.POINTER(WindowClass))
create=api(user,'CreateWindowExW',w.HWND,w.DWORD,w.LPCWSTR,w.LPCWSTR,w.DWORD,c.c_int,c.c_int,c.c_int,c.c_int,
           w.HWND,w.HMENU,w.HANDLE,w.LPVOID)
defproc=api(user,'DefWindowProcW',LONG_PTR,w.HWND,w.UINT,UINT_PTR,LONG_PTR)
loadicon=api(user,'LoadIconW',w.HANDLE,w.HANDLE,w.LPVOID)
loadimage=api(user,'LoadImageW',w.HANDLE,w.HANDLE,w.LPCWSTR,w.UINT,c.c_int,c.c_int,w.UINT)
notify=api(shell,'Shell_NotifyIconW',w.BOOL,w.DWORD,c.POINTER(IconData))
append=api(user,'AppendMenuW',w.BOOL,w.HMENU,w.UINT,UINT_PTR,w.LPCWSTR)
newmenu=api(user,'CreatePopupMenu',w.HMENU)
track=api(user,'TrackPopupMenu',w.UINT,w.HMENU,w.UINT,c.c_int,c.c_int,c.c_int,w.HWND,w.LPVOID)
foreground=api(user,'SetForegroundWindow',w.BOOL,w.HWND)
destroy=api(user,'DestroyMenu',w.BOOL,w.HMENU)
destroywin=api(user,'DestroyWindow',w.BOOL,w.HWND)
peek=api(user,'PeekMessageW',w.BOOL,c.POINTER(w.MSG),w.HWND,w.UINT,w.UINT,w.UINT)
dispatch=api(user,'DispatchMessageW',LONG_PTR,c.POINTER(w.MSG))
taskbar=api(user,'RegisterWindowMessageW',w.UINT,w.LPCWSTR)('TaskbarCreated')
CALLBACK=0x8000+9

class Tray:
    def __init__(self,queue):
        self.queue=queue
        self.active=True
        self.summary='AgentHub · 正在启动'
        self.callback=WNDPROC(self.handle)
        cls=WindowClass()
        cls.wndproc=self.callback
        cls.classname='AgentHubStatusWindow'
        cls.instance=getmodule(None)
        if not register(c.byref(cls)):
            raise c.WinError(c.get_last_error())
        self.hwnd=create(0,cls.classname,'AgentHub',0,0,0,0,0,None,None,cls.instance,None)
        if not self.hwnd:raise c.WinError(c.get_last_error())
        self.data=IconData()
        self.data.size=c.sizeof(self.data)
        self.data.hwnd=self.hwnd
        self.data.uid=1
        self.data.callback=CALLBACK
        self.data.flags=7
        self.data.icon=loadimage(None,str(Path(__file__).with_name('hub.ico')),1,32,32,0x10) or loadicon(None,32512)
        self.data.tooltip=self.summary
        self.added=bool(notify(0,c.byref(self.data)))

    def handle(self,hwnd,msg,wp,lp):
        if msg==taskbar and hasattr(self,'data'):
            self.added=bool(notify(0,c.byref(self.data)))
            return 0
        if msg==CALLBACK:
            if lp==0x203: # WM_LBUTTONDBLCLK
                self.queue.put('open')
            elif lp==0x205: # WM_RBUTTONUP
                menu=newmenu()
                try:
                    append(menu,1,0,self.summary)
                    append(menu,0x800,0,None)
                    append(menu,0,1,'打开通讯录与资源看板')
                    append(menu,0,2,'停止后台服务' if self.active else '启动后台服务')
                    append(menu,0,3,'重试异常组件')
                    append(menu,0x800,0,None)
                    append(menu,0,4,'停止并退出 AgentHub')
                    pt=w.POINT()
                    user.GetCursorPos(c.byref(pt))
                    foreground(hwnd)
                    selected=track(menu,0x102,pt.x,pt.y,0,hwnd,None)
                    if selected:
                        self.queue.put({1:'open',2:'pause' if self.active else 'resume',3:'retry',4:'stop'}[selected])
                finally:
                    destroy(menu)
            return 0
        if msg==0x10:
            self.queue.put('stop')
            return 0
        return defproc(hwnd,msg,wp,lp)

    def pump(self,summary,active):
        self.active=active
        if summary!=self.summary or not self.added:
            self.summary=summary
            self.data.tooltip=summary[:120]
            self.added=bool(notify(1 if self.added else 0,c.byref(self.data)))
        message=w.MSG()
        while peek(c.byref(message),None,0,0,1):
            user.TranslateMessage(c.byref(message))
            dispatch(c.byref(message))

    def close(self):
        notify(2,c.byref(self.data))
        destroywin(self.hwnd)
