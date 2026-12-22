"""
Windows Toast 通知模块（纯 ctypes，零外部依赖）

使用 Shell_NotifyIconW 的 Balloon Tip API：
- Win10/11 上会显示为通知中心的通知（Toast）
- 即使通知中心被关闭，也会退化为经典气球提示
- 完全不依赖 PowerShell / WinRT，零外部包

调用 toast(title, msg) 即可发送通知，模块内部维护一个
隐藏窗口 + 托盘图标，程序退出时调用 cleanup() 清理。
"""

import ctypes
import ctypes.wintypes as w
import logging
import threading

log = logging.getLogger('dcops')

# Shell_NotifyIconW 消息类型
NIM_ADD = 0
NIM_MODIFY = 1
NIM_DELETE = 2

# NOTIFYICONDATAW 标志位
NIF_MESSAGE = 1
NIF_ICON = 2
NIF_TIP = 4
NIF_INFO = 16
NIF_SHOWTIP = 128

# 气泡图标类型
NIIF_INFO = 1
NIIF_WARNING = 2
NIIF_ERROR = 3

# 系统图标
IDI_INFORMATION = 32516
IDI_WARNING = 32515
IDI_ERROR = 32513

# 自定义回调消息
WM_APP = 32768
WM_CALLBACK = WM_APP + 1
WM_DESTROY = 2

# 窗口样式
WS_EX_TOOLWINDOW = 128
CS_HREDRAW = 2
CS_VREDRAW = 1


class GUID(ctypes.Structure):
    _fields_ = [
        ('Data1', ctypes.c_ulong),
        ('Data2', ctypes.c_ushort),
        ('Data3', ctypes.c_ushort),
        ('Data4', ctypes.c_ubyte * 8),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ('cbSize', w.DWORD),
        ('hWnd', w.HWND),
        ('uID', w.UINT),
        ('uFlags', w.UINT),
        ('uCallbackMessage', w.UINT),
        ('hIcon', w.HICON),
        ('szTip', w.WCHAR * 128),
        ('dwState', w.DWORD),
        ('dwStateMask', w.DWORD),
        ('szInfo', w.WCHAR * 256),
        ('uVersion', w.UINT),
        ('szInfoTitle', w.WCHAR * 64),
        ('dwInfoFlags', w.DWORD),
        ('guidItem', GUID),
        ('hBalloonIcon', w.HICON),
    ]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ('style', w.UINT),
        ('lpfnWndProc', ctypes.c_void_p),
        ('cbClsExtra', ctypes.c_int),
        ('cbWndExtra', ctypes.c_int),
        ('hInstance', w.HINSTANCE),
        ('hIcon', w.HICON),
        ('hCursor', w.HANDLE),
        ('hbrBackground', w.HBRUSH),
        ('lpszMenuName', w.LPCWSTR),
        ('lpszClassName', w.LPCWSTR),
    ]


_lock = threading.Lock()
_hwnd = None
_nid = None
_registered = False
_hicon = None


def _ensure_window():
    global _hwnd, _nid, _registered, _hicon
    if _registered:
        return True
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        shell32 = ctypes.windll.shell32

        class_name = 'DCOPSToastHelper'
        hinst = kernel32.GetModuleHandleW(None)

        # 使用系统默认窗口过程：不需要处理消息，只要窗口句柄存在即可
        def_proc = user32.DefWindowProcW
        wc = WNDCLASSW()
        wc.style = CS_HREDRAW | CS_VREDRAW
        wc.lpfnWndProc = ctypes.cast(def_proc, ctypes.c_void_p)
        wc.hInstance = hinst
        wc.lpszClassName = class_name
        user32.RegisterClassW(ctypes.byref(wc))

        global _hwnd
        _hwnd = user32.CreateWindowExW(WS_EX_TOOLWINDOW, class_name, 'DCOPSToastHelper',
                                       0, 0, 0, 0, 0, 0, 0, hinst, None)
        if not _hwnd:
            log.error('Toast: CreateWindowExW failed: %s', ctypes.get_last_error())
            return False

        global _hicon
        _hicon = user32.LoadIconW(0, IDI_INFORMATION)

        global _nid
        _nid = NOTIFYICONDATAW()
        _nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        _nid.hWnd = _hwnd
        _nid.uID = 1
        _nid.uFlags = NIF_ICON | NIF_MESSAGE | NIF_TIP | NIF_SHOWTIP
        _nid.uCallbackMessage = WM_CALLBACK
        _nid.hIcon = _hicon
        _nid.szTip = 'DCOPS工单监控'
        _nid.uVersion = 4

        ok = shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(_nid))
        if not ok:
            log.error('Toast: NIM_ADD failed: %s', ctypes.get_last_error())
            return False

        _registered = True
        log.info('Toast 通知模块初始化成功')
        return True
    except Exception as e:
        log.error('Toast 初始化失败: %s', e)
        return False


def _show_balloon(title, msg, icon_flag=NIIF_INFO):
    try:
        with _lock:
            if not _ensure_window():
                return False
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = _hwnd
            nid.uID = 1
            nid.uFlags = NIF_INFO | NIF_SHOWTIP
            nid.szInfoTitle = title[:63]
            nid.szInfo = msg[:255]
            nid.dwInfoFlags = icon_flag
            nid.uVersion = 4

            ok = ctypes.windll.shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))
            if not ok:
                log.error('Toast: NIM_MODIFY failed: %s', ctypes.get_last_error())
            return bool(ok)
    except Exception as e:
        log.error('Toast 显示失败: %s', e)
        return False


def toast(title, msg, level='info'):
    flag = NIIF_INFO
    if level == 'warning':
        flag = NIIF_WARNING
    elif level == 'error':
        flag = NIIF_ERROR
    return _show_balloon(title, msg, flag)


def cleanup():
    with _lock:
        global _hwnd, _nid, _registered, _hicon
        try:
            if _nid and _hwnd:
                ctypes.windll.shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(_nid))
        except Exception:
            pass
        try:
            if _hwnd:
                ctypes.windll.user32.DestroyWindow(_hwnd)
        except Exception:
            pass
        _hwnd = None
        _nid = None
        _registered = False
        _hicon = None


if __name__ == '__main__':
    import time
    logging.basicConfig(level=logging.INFO)
    print('发送测试通知 1 (info)...')
    toast('🔔 DCOPS 测试', '如果你能看到这条通知，说明 Toast 模块工作正常！')
    time.sleep(3)
    print('发送测试通知 2 (warning)...')
    toast('⚠️ DCOPS 警告', '这是一条警告级别的通知测试')
    time.sleep(3)
    cleanup()
    print('Done')
