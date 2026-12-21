"""Windows 8+ recycle-only Shell operation. No permanent-delete fallback."""
import os
import uuid
from pathlib import Path


def recycle_only(path, owner_hwnd=0):
    if os.name != 'nt':
        raise OSError('仅支持 Windows 可恢复回收；未执行永久删除。')
    import ctypes as C
    from ctypes import wintypes as W

    class GUID(C.Structure):
        _fields_ = [('data1', W.DWORD), ('data2', W.WORD), ('data3', W.WORD), ('data4', C.c_ubyte * 8)]

    def guid(value):
        return GUID.from_buffer_copy(uuid.UUID(value).bytes_le)

    def checked(result, action):
        if result < 0:
            raise OSError('%s失败（HRESULT 0x%08X）；未改用永久删除。' % (action, result & 0xffffffff))

    def method(pointer, index, restype, *argtypes):
        table = C.cast(pointer, C.POINTER(C.POINTER(C.c_void_p))).contents
        return C.WINFUNCTYPE(restype, C.c_void_p, *argtypes)(table[index])

    path = Path(path).resolve()
    ole = C.WinDLL('ole32')
    shell = C.WinDLL('shell32')
    ole.CoInitializeEx.argtypes = [C.c_void_p, W.DWORD]
    ole.CoInitializeEx.restype = C.c_long
    ole.CoUninitialize.argtypes = []
    shell.SHCreateItemFromParsingName.argtypes = [W.LPCWSTR, C.c_void_p, C.POINTER(GUID), C.POINTER(C.c_void_p)]
    shell.SHCreateItemFromParsingName.restype = C.c_long
    shell.SHGetKnownFolderItem.argtypes = [C.POINTER(GUID), W.DWORD, W.HANDLE, C.POINTER(GUID), C.POINTER(C.c_void_p)]
    shell.SHGetKnownFolderItem.restype = C.c_long
    checked(ole.CoInitializeEx(None, 2), '初始化回收站接口')
    item, parent, transfer, recycle_bin, recycled = (C.c_void_p() for _ in range(5))
    try:
        item_iid = guid('43826D1E-E718-42EE-BC55-A1E261C37BFE')
        checked(shell.SHCreateItemFromParsingName(str(path), None, C.byref(item_iid), C.byref(item)), '核对回收对象')
        checked(method(item, 4, C.c_long, C.POINTER(C.c_void_p))(item, C.byref(parent)), '定位回收对象父目录')
        transfer_handler = guid('D5E346A1-F753-4932-B403-4574800E2498')  # BHID_Transfer
        transfer_iid = guid('00ADB003-BDE9-45C6-8E29-D09F9353E108')  # ITransferSource
        bind = method(parent, 3, C.c_long, C.c_void_p, C.POINTER(GUID), C.POINTER(GUID), C.POINTER(C.c_void_p))
        checked(bind(parent, None, C.byref(transfer_handler), C.byref(transfer_iid), C.byref(transfer)), '获取目录回收接口')
        folder_id = guid('B7534046-3ECB-4C18-BE4E-64CD4CB7D6AC')  # FOLDERID_RecycleBinFolder
        checked(shell.SHGetKnownFolderItem(C.byref(folder_id), 0, None, C.byref(item_iid), C.byref(recycle_bin)),
                '定位系统回收站')
        # IFileOperation.DeleteItem can descend into a locked folder and remove some
        # children before failing. Ask the filesystem handler to recycle the root once.
        recycle = method(transfer, 8, C.c_long, C.c_void_p, C.c_void_p, W.DWORD, C.POINTER(C.c_void_p))
        result = recycle(transfer, item, recycle_bin, 0, C.byref(recycled))
        checked(result, '执行回收')
        if not recycled.value or path.exists():
            raise OSError('回收取消或未完成；未登记删除成功，也未改用永久删除。')
    finally:
        for pointer in (recycled, recycle_bin, transfer, parent, item):
            if pointer.value:
                method(pointer, 2, W.ULONG)(pointer)
        ole.CoUninitialize()
