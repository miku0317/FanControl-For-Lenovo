"""ThinkPad 內嵌控制器（EC）存取：ACPI EC 協定、PawnIO、InpOut／WinRing0 與風扇暫存器輔助函式。"""

import atexit
import ctypes
import os
import threading
import time

from .platform import IS_64, IS_WIN, c_void_p, search_dirs, u16, u32, u8


# ════════════════════════════════════════════════════════════════════
#  I/O Port 存取（InpOut / WinRing0）
# ════════════════════════════════════════════════════════════════════
class PortIOError(Exception):
    pass


class UnsupportedModel(Exception):
    pass


_winring0 = None


def load_winring0():
    """載入並初始化 WinRing0（I/O port 與 CPU MSR 共用）。失敗時丟出 PortIOError。"""
    global _winring0
    if _winring0 is not None:
        return _winring0
    if not IS_WIN:
        raise PortIOError("僅支援 Windows")
    name = "WinRing0x64.dll" if IS_64 else "WinRing0.dll"
    path = PortIO._find(name)
    if not path:
        raise PortIOError(f"找不到 {name}")
    dll = ctypes.WinDLL(path)
    dll.InitializeOls.restype = ctypes.c_int
    if not dll.InitializeOls():
        raise PortIOError("WinRing0 初始化失敗（驅動被 Windows Defender／記憶體完整性封鎖，"
                          "或缺少 WinRing0x64.sys）")
    dll.ReadIoPortByte.argtypes = [u16]
    dll.ReadIoPortByte.restype = u8
    dll.WriteIoPortByte.argtypes = [u16, u8]
    dll.WriteIoPortByte.restype = None
    dll.Rdmsr.argtypes = [u32, ctypes.POINTER(u32), ctypes.POINTER(u32)]
    dll.Rdmsr.restype = ctypes.c_int
    dll.Wrmsr.argtypes = [u32, u32, u32]
    dll.Wrmsr.restype = ctypes.c_int
    atexit.register(dll.DeinitializeOls)
    _winring0 = dll
    return dll


class PortIO:
    """透過第三方核心驅動讀寫 x86 I/O port。"""

    def __init__(self):
        self.backend = None
        self._in = self._out = None
        self._close = None
        errors = []
        for loader in (self._load_inpout, self._load_winring0):
            try:
                loader()
                return
            except Exception as e:  # noqa: BLE001
                errors.append(str(e))
        raise PortIOError("\n".join(errors))

    @staticmethod
    def _find(name):
        for d in search_dirs():
            p = os.path.join(d, name)
            if os.path.isfile(p):
                return p
        return None

    def _load_inpout(self):
        name = "inpoutx64.dll" if IS_64 else "inpout32.dll"
        path = self._find(name)
        if not path:
            raise PortIOError(f"找不到 {name}")
        dll = ctypes.WinDLL(path)
        dll.IsInpOutDriverOpen.restype = ctypes.c_int
        if not dll.IsInpOutDriverOpen():
            raise PortIOError(
                "InpOut 驅動無法啟動（需系統管理員權限；或被「記憶體完整性」/"
                "易受攻擊驅動程式封鎖清單阻擋）")
        dll.DlPortReadPortUchar.argtypes = [u16]
        dll.DlPortReadPortUchar.restype = u8
        dll.DlPortWritePortUchar.argtypes = [u16, u8]
        dll.DlPortWritePortUchar.restype = None
        self._in, self._out = dll.DlPortReadPortUchar, dll.DlPortWritePortUchar
        self.backend = "InpOut"

    def _load_winring0(self):
        dll = load_winring0()
        self._in, self._out = dll.ReadIoPortByte, dll.WriteIoPortByte
        self._close = None          # 共用的 WinRing0 在程式結束時才關閉（CPU 效能功能也會用到）
        self.backend = "WinRing0"

    def inb(self, port):
        return self._in(port) & 0xFF

    def outb(self, port, value):
        self._out(port, value & 0xFF)

    def close(self):
        if self._close:
            try:
                self._close()
            except Exception:  # noqa: BLE001
                pass
            self._close = None


# ════════════════════════════════════════════════════════════════════
#  ACPI 內嵌控制器（EC）協定
# ════════════════════════════════════════════════════════════════════
EC_DATA, EC_CMD = 0x62, 0x66
EC_OBF, EC_IBF = 0x01, 0x02
EC_RD, EC_WR = 0x80, 0x81

FAN_REG = 0x2F
BAT_PAGE_REG = 0x81          # ThinkPad EC 電池資料頁選擇（ACPI 中的 HIID）
# 電池資料頁 1（主電池）：0xA4 = 循環次數，0xA8 = 溫度（0.1 K，Smart Battery 格式）
# 已在 ThinkPad T430 上與 Lenovo 軟體顯示的溫度比對確認
BAT_INFO_PAGE, BAT_CYCLES_OFF, BAT_TEMP_OFF = 0x01, 0xA4, 0xA8
FAN_RPM_LO, FAN_RPM_HI = 0x84, 0x85
FAN_AUTO, FAN_FULL = 0x80, 0x40
TEMP_REGS = list(range(0x78, 0x80))
TEMP_NAMES = {0x78: "CPU"}


class ECError(Exception):
    pass


class ECLock:
    """EC 存取鎖：程式內的可重入鎖 + Windows 全域具名互斥鎖「Access_EC」。
    後者是 PawnIO 模組要求的慣例，用來和其他硬體監控工具協調，避免同時操作 EC。"""

    def __init__(self):
        self._r = threading.RLock()
        self._held = []
        self._h = None
        if IS_WIN:
            k = self._k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.CreateMutexW.restype = c_void_p
            k.CreateMutexW.argtypes = [c_void_p, ctypes.c_int, ctypes.c_wchar_p]
            k.OpenMutexW.restype = c_void_p
            k.OpenMutexW.argtypes = [u32, ctypes.c_int, ctypes.c_wchar_p]
            k.WaitForSingleObject.argtypes = [c_void_p, u32]
            k.WaitForSingleObject.restype = u32
            k.ReleaseMutex.argtypes = [c_void_p]
            self._h = (k.CreateMutexW(None, 0, "Global\\Access_EC")
                       or k.OpenMutexW(0x00100001, 0, "Global\\Access_EC"))

    def __enter__(self):
        self._r.acquire()
        got = False
        if self._h:
            # 0 = 取得、0x80 = 前一個擁有者異常結束（仍算取得）；逾時就照常進行，不讓風扇控制卡住
            got = self._k.WaitForSingleObject(self._h, 500) in (0, 0x80)
        self._held.append(got)
        return self

    def __exit__(self, *exc):
        if self._held.pop():
            self._k.ReleaseMutex(self._h)
        self._r.release()


class EmbeddedController:
    """ACPI EC 協定。預設用標準埠 0x62/0x66；ThinkPad 的第二組介面為 0x1600/0x1604。"""

    def __init__(self, io, data=EC_DATA, cmd=EC_CMD):
        self.io = io
        self.data, self.cmd = data, cmd
        self.lock = ECLock()            # 可重入：電池資料頁掃描需要連續持有

    def _wait(self, mask, want, timeout=0.05):
        end = time.perf_counter() + timeout
        while True:
            if (self.io.inb(self.cmd) & mask) == want:
                return True
            if time.perf_counter() > end:
                return False

    def _idle(self):
        # 等待 Windows ACPI 驅動完成可能進行中的交易
        if self._wait(EC_IBF | EC_OBF, 0, 0.05):
            return True
        if self.io.inb(self.cmd) & EC_OBF:   # 殘留資料，讀掉
            self.io.inb(self.data)
        return self._wait(EC_IBF, 0, 0.05)

    def read(self, addr):
        with self.lock:
            for _ in range(5):
                if not self._idle():
                    continue
                self.io.outb(self.cmd, EC_RD)
                if not self._wait(EC_IBF, 0):
                    continue
                self.io.outb(self.data, addr)
                if not self._wait(EC_OBF, EC_OBF):
                    continue
                return self.io.inb(self.data)
                # （不會到這裡）
            raise ECError(f"EC 讀取逾時 0x{addr:02X}")

    def write(self, addr, value):
        with self.lock:
            for _ in range(5):
                if not self._idle():
                    continue
                self.io.outb(self.cmd, EC_WR)
                if not self._wait(EC_IBF, 0):
                    continue
                self.io.outb(self.data, addr)
                if not self._wait(EC_IBF, 0):
                    continue
                self.io.outb(self.data, value)
                if not self._wait(EC_IBF, 0):
                    continue
                return
            raise ECError(f"EC 寫入逾時 0x{addr:02X}")


# ---------------- PawnIO（有數位簽章的硬體存取驅動） ----------------
PAWNIO_DEVICE = r"\\?\GLOBALROOT\Device\PawnIO"
IOCTL_PIO_LOAD_BINARY = (41394 << 16) | (0x821 << 2)
IOCTL_PIO_EXECUTE_FN = (41394 << 16) | (0x841 << 2)
PAWNIO_DOWNLOAD_URL = "https://pawnio.eu/"


class PawnIOError(Exception):
    pass


def pawnio_version():
    """已安裝的 PawnIO 版本字串；未安裝回傳 None。"""
    if not IS_WIN:
        return None
    import winreg
    for view in (0, winreg.KEY_WOW64_64KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\PawnIO",
                                0, winreg.KEY_READ | view) as k:
                return str(winreg.QueryValueEx(k, "DisplayVersion")[0])
        except OSError:
            continue
    return None


def _to_i64(v):
    v &= 0xFFFFFFFFFFFFFFFF
    return v - (1 << 64) if v >= 1 << 63 else v


class PawnIOModule:
    """開啟 PawnIO 驅動並載入一個官方簽章模組（每個 handle 一個模組），之後以函式名稱呼叫。"""

    def __init__(self, filename):
        path = next((os.path.join(d, filename) for d in search_dirs()
                     if os.path.isfile(os.path.join(d, filename))), None)
        if not path:
            raise PawnIOError(f"找不到模組 {filename}")
        with open(path, "rb") as f:
            blob = f.read()
        k = self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateFileW.argtypes = [ctypes.c_wchar_p, u32, u32, c_void_p, u32, u32, c_void_p]
        k.CreateFileW.restype = c_void_p
        k.DeviceIoControl.argtypes = [c_void_p, u32, c_void_p, u32, c_void_p, u32,
                                      ctypes.POINTER(u32), c_void_p]
        k.DeviceIoControl.restype = ctypes.c_int
        k.CloseHandle.argtypes = [c_void_p]
        h = k.CreateFileW(PAWNIO_DEVICE, 0xC0000000, 0x3, None, 3, 0x80, None)
        if not h or h == c_void_p(-1).value:
            raise PawnIOError("無法開啟 PawnIO 驅動（未安裝、未啟動或沒有系統管理員權限）")
        self.h = h
        self.lock = threading.Lock()
        buf = ctypes.create_string_buffer(blob, len(blob))
        ret = u32()
        if not k.DeviceIoControl(h, IOCTL_PIO_LOAD_BINARY, ctypes.addressof(buf), len(blob),
                                 None, 0, ctypes.byref(ret), None):
            err = ctypes.get_last_error()
            k.CloseHandle(h)
            self.h = None
            raise PawnIOError(f"載入 {filename} 失敗（錯誤 {err}：{ctypes.FormatError(err).strip()}）")
        self.name = filename

    def execute(self, fn, inputs=(), out_n=0):
        import struct
        data = fn.encode("ascii")[:31].ljust(32, b"\0") + struct.pack(
            f"<{len(inputs)}q", *[_to_i64(v) for v in inputs])
        inbuf = ctypes.create_string_buffer(data, len(data))
        outbuf = ctypes.create_string_buffer(max(8, 8 * out_n))
        ret = u32()
        with self.lock:
            ok = self.k.DeviceIoControl(self.h, IOCTL_PIO_EXECUTE_FN, ctypes.addressof(inbuf),
                                        len(data), ctypes.addressof(outbuf) if out_n else None,
                                        8 * out_n, ctypes.byref(ret), None)
        if not ok:
            err = ctypes.get_last_error()
            raise OSError(err, f"PawnIO {fn} 失敗：{ctypes.FormatError(err).strip()}")
        n = ret.value // 8
        return list(struct.unpack(f"<{n}q", outbuf.raw[:8 * n]))

    def close(self):
        if getattr(self, "h", None):
            self.k.CloseHandle(self.h)
            self.h = None


class PawnIOPorts:
    """以 PawnIO 的埠讀寫模組（LpcThinkpadEC／LpcACPIEC）提供 inb/outb。"""

    def __init__(self, module, label):
        self.m, self.backend = module, label

    def inb(self, port):
        return self.m.execute("ioctl_pio_read", [port], 1)[0] & 0xFF

    def outb(self, port, value):
        self.m.execute("ioctl_pio_write", [port, value & 0xFF], 0)

    def close(self):
        self.m.close()


def open_ec():
    """依序嘗試可用的 EC 存取方式，回傳 (EmbeddedController, 說明文字)：
    1. PawnIO・ThinkPad 專用 EC 介面（0x1600，不與 Windows ACPI 驅動共用埠，最安全）
    2. PawnIO・標準 ACPI EC（0x62/0x66）
    3. InpOut／WinRing0（舊方式）"""
    errors = []
    if IS_WIN and pawnio_version():
        for module, data, cmd, label in (
                ("LpcThinkpadEC.bin", 0x1600, 0x1604, "PawnIO・ThinkPad EC 介面"),
                ("LpcACPIEC.bin", EC_DATA, EC_CMD, "PawnIO・ACPI EC")):
            try:
                io = PawnIOPorts(PawnIOModule(module), label)
                ec = EmbeddedController(io, data, cmd)
                try:
                    ec.read(FAN_REG)                     # 連線測試
                    t = ec.read(0x78)
                    if not 0 < t < 0x80:
                        raise ECError(f"CPU 溫度讀值異常（{t}）")
                except ECError:
                    io.close()
                    raise
                return ec, label
            except (PawnIOError, ECError, OSError) as e:
                errors.append(f"{label}：{e}")
    elif IS_WIN:
        errors.append("未安裝 PawnIO")
    try:
        io = PortIO()
        ec = EmbeddedController(io)
        ec.read(FAN_REG)
        return ec, io.backend
    except (PortIOError, ECError) as e:
        errors.append(str(e))
    raise PortIOError("\n".join(errors))


def fan_reg_matches(want, reg):
    if reg is None:
        return False
    if want == FAN_AUTO:
        return bool(reg & FAN_AUTO) and not reg & FAN_FULL
    if want == FAN_FULL:
        return bool(reg & FAN_FULL)
    return reg == want


def describe_fan_reg(reg):
    if reg is None:
        return "未知"
    if reg & FAN_FULL:
        return "全速"
    if reg & FAN_AUTO:
        return "BIOS 自動"
    return f"等級 {reg & 7}"


def level_text(level):
    return "全速" if level >= 8 else f"等級 {level}"


# ════════════════════════════════════════════════════════════════════
#  硬體後端
# ════════════════════════════════════════════════════════════════════
def _valid_temp(v):
    return v if v is not None and 0 < v < 0x80 else None
