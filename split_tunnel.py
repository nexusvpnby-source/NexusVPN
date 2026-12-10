"""Раздельное туннелирование (split tunneling) для NexusVPN.

Выбранные приложения ходят напрямую через физический адаптер, мимо туннеля.
Остальной трафик идёт через VPN как обычно.

Схема:
  * выбранные приложения сопоставляются по пути к .exe (при смене версии пути,
    например в WindowsApps, по имени файла);
  * PID выбранных процессов обновляются каждую секунду (PID меняются при каждом запуске);
  * локальные порты выбранных процессов берутся из psutil (только для их PID)
    и из событий WinDivert SOCKET-уровня;
  * сетевой захват WinDivert ограничен портами выбранных процессов, поэтому трафик
    остальных приложений в Python не попадает и идёт через туннель;
  * набор портов меняется -> фильтр захвата переоткрывается (дебаунс).

Перепаковка: исходящие пакеты выбранных портов получают src = IP физического адаптера,
ответы на этот IP по порту возвращаются на исходный адрес сокета.
Требуются права администратора.
"""
import os
import socket
import threading
import time

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None

try:
    import pydivert
    _PYDIVERT_ERR = ""
except Exception as _e:  # WinDivert не загрузился
    pydivert = None
    _PYDIVERT_ERR = f"{type(_e).__name__}: {_e}"


_VIRTUAL_NAME_HINTS = ("nexus", "amnezia", "wintun", "awg", "loopback", "vethernet", "tap")
_MAX_PORTS = 60           # ограничение размера фильтра WinDivert
_REFRESH_SEC = 1.0
_RESTART_MIN_SEC = 3.0    # не переоткрывать фильтр чаще этого


class SplitTunnel:
    def __init__(self):
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._apps = set()            # нормализованные пути exe (normcase)
        self._app_names = set()       # имена exe (нижний регистр) для обновлённых путей
        self._selected_pids = set()
        self._ports = set()           # {(proto, local_port)} выбранных процессов
        self._sock_ports = {}        # (proto, local_port) -> pid из SOCKET-событий
        self._nat = {}                # (proto, local_port) -> исходный src IP
        self._nat_lock = threading.Lock()
        self._phys_ip = None
        self._phys_if = None
        self._endpoint = None         # (ip, port) endpoint'а туннеля: не трогаем
        self._handle = None
        self._last_error = ""
        self._rewrites = 0
        self._net_restart = threading.Event()
        self._threads = []

    # ─── публичное API (совместимо с main.py) ────────────────────
    def set_endpoint(self, ip, port):
        try:
            self._endpoint = (str(ip), int(port)) if ip and port else None
        except (TypeError, ValueError):
            self._endpoint = None

    def is_running(self):
        return any(t.is_alive() for t in self._threads)

    def last_error(self):
        return self._last_error

    def set_apps(self, paths):
        apps = {os.path.normcase(os.path.abspath(p)) for p in (paths or []) if p}
        with self._lock:
            self._apps = apps
            self._app_names = {os.path.basename(p) for p in apps}

    def start(self, apps=None):
        try:
            return self._start(apps)
        except Exception as e:
            return self._fail(f"ошибка старта: {type(e).__name__}: {e}")

    def stop(self):
        self._stop.set()
        self._net_restart.set()
        h = self._handle
        if h is not None:
            try:
                h.close()
            except Exception:
                pass
        for t in self._threads:
            if t.is_alive():
                t.join(timeout=2)
        self._threads = []
        self._selected_pids = set()
        self._ports = set()
        self._sock_ports = {}
        with self._nat_lock:
            self._nat.clear()

    # ─── запуск ──────────────────────────────────────────────────
    def _start(self, apps=None):
        if apps is not None:
            self.set_apps(apps)
        if pydivert is None:
            return self._fail(f"WinDivert не загружен (pydivert): {_PYDIVERT_ERR}")
        if psutil is None:
            return self._fail("Не установлен psutil")
        if not self._is_admin():
            return self._fail("Нужны права администратора для раздельного туннелирования")
        if not self._apps:
            return self._fail("Список приложений пуст")
        if self.is_running():
            return True, "уже запущено"

        self._phys_ip = self._find_physical_ip()
        if not self._phys_ip:
            return self._fail("Не найден физический сетевой адаптер")
        self._phys_if = self._find_physical_ifindex()
        if not self._phys_if:
            return self._fail("Не найден индекс физического адаптера")

        self._stop.clear()
        self._net_restart.clear()
        self._last_error = ""
        self._refresh_once()
        print(f"[Nexus] split tunnel: старт, phys_ip={self._phys_ip}, приложения={sorted(self._apps)}")

        self._threads = [
            threading.Thread(target=self._refresh_loop, name="SplitRefresh", daemon=True),
            threading.Thread(target=self._socket_loop, name="SplitSocket", daemon=True),
            threading.Thread(target=self._net_loop, name="SplitNet", daemon=True),
        ]
        for t in self._threads:
            t.start()
        # Даём WinDivert открыть дескриптор или упасть
        time.sleep(0.8)
        if not self._threads[2].is_alive():
            return self._fail(self._last_error or "WinDivert (сетевой) не запустился")
        return True, "ok"

    # ─── служебное ───────────────────────────────────────────────
    def _fail(self, msg):
        self._last_error = msg
        print(f"[Nexus] split tunnel: {msg}")
        return False, msg

    @staticmethod
    def _is_admin():
        try:
            import ctypes
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False

    @staticmethod
    def _find_physical_ip():
        """IPv4 адрес физического адаптера (не туннеля, не loopback, не APIPA)."""
        for name, addrs in psutil.net_if_addrs().items():
            if any(h in name.lower() for h in _VIRTUAL_NAME_HINTS):
                continue
            for a in addrs:
                if a.family.name == "AF_INET" and a.address:
                    if a.address.startswith(("127.", "169.254.")):
                        continue
                    return a.address
        return None

    @staticmethod
    def _find_physical_ifindex():
        ip = SplitTunnel._find_physical_ip()
        if not ip:
            return None
        try:
            import subprocess
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 f"(Get-NetIPAddress -IPAddress {ip} -ErrorAction Stop).InterfaceIndex"],
                capture_output=True, text=True, timeout=10,
            ).stdout.strip()
            return int(out) if out.isdigit() else None
        except Exception:
            return None

    # ─── выбор процессов и портов ────────────────────────────────
    def _match_selected(self):
        """PID процессов, чей exe совпадает с выбранным путём (или имя файла, если путь изменился)."""
        pids = set()
        with self._lock:
            apps = set(self._apps)
            names = set(self._app_names)
        for p in psutil.process_iter(["name"]):
            try:
                if (p.info.get("name") or "").lower() not in names:
                    continue
                exe = os.path.normcase(os.path.abspath(p.exe()))
            except (psutil.Error, OSError):
                continue
            if exe in apps or os.path.basename(exe) in names:
                pids.add(p.pid)
        return pids

    def _ports_of(self, pids):
        """Локальные порты процессов из psutil (только для выбранных PID)."""
        ports = set()
        for pid in pids:
            try:
                proc = psutil.Process(pid)
                conns = getattr(proc, "net_connections", None) or proc.connections
                for c in conns(kind="inet"):
                    if not c.laddr:
                        continue
                    proto = 6 if c.type == socket.SOCK_STREAM else 17
                    ports.add((proto, c.laddr.port))
            except (psutil.Error, OSError):
                continue
        return ports

    def _refresh_once(self):
        pids = self._match_selected()
        fresh = self._ports_of(pids)
        with self._lock:
            # порты, которые SOCKET-уровень видел у выбранных PID с прошлого обновления
            fresh |= {k for k, pid in self._sock_ports.items() if pid in pids}
            self._sock_ports = {}
        # Набор = только живые порты выбранных процессов. Закрытые порты убираем,
        # иначе набор растёт без границ (в логе до 232) и порт может достаться другому приложению.
        new_ports = fresh - self._ports
        if new_ports:
            merged = fresh
            if len(merged) > _MAX_PORTS:
                kept = set(sorted(merged)[:_MAX_PORTS])
                print(f"[Nexus] split tunnel: портов {len(merged)}, ограничено {_MAX_PORTS}")
                for pid in sorted(pids):
                    pp = self._ports_of({pid})
                    print(f"[Nexus] split tunnel: pid={pid} портов={len(pp)}, в фильтре={len(pp & kept)}")
                merged = kept
            self._ports = merged
            self._net_restart.set()   # перезапуск только при появлении новых портов
        elif self._ports - fresh:
            # закрытые порты убираем без перезапуска фильтра (применятся при следующем перезапуске)
            self._ports = self._ports & fresh
        if pids != self._selected_pids:
            print(f"[Nexus] split tunnel: выбранные процессы pid={sorted(pids)}")
        self._selected_pids = pids

    def _refresh_loop(self):
        while not self._stop.wait(_REFRESH_SEC):
            try:
                self._refresh_once()
            except Exception as e:
                print(f"[Nexus] split tunnel: ошибка обновления: {e}")

    # ─── SOCKET-уровень: порты новых соединений выбранных процессов ─
    def _socket_loop(self):
        try:
            with pydivert.WinDivert("true", layer=pydivert.Layer.SOCKET,
                                    flags=pydivert.Flag.SNIFF | pydivert.Flag.RECV_ONLY) as w:
                while not self._stop.is_set():
                    try:
                        p = w.recv()
                    except Exception:
                        break
                    sk = p.socket
                    if sk is None or sk.ProcessId not in self._selected_pids:
                        continue
                    key = (int(sk.Protocol), int(sk.LocalPort))
                    with self._lock:
                        self._sock_ports[key] = sk.ProcessId
        except Exception as e:
            if not self._stop.is_set():
                print(f"[Nexus] split tunnel: SOCKET-захват недоступен: {e}")

    # ─── сетевой захват, ограниченный портами выбранных процессов ─
    def _build_filter(self, ports):
        out_parts, in_parts = [], []
        for proto, port in sorted(ports):
            name = "tcp" if proto == 6 else "udp"
            out_parts.append(f"{name}.SrcPort == {port}")
            in_parts.append(f"{name}.DstPort == {port}")
        if not out_parts:
            return None
        out_expr = " or ".join(out_parts)
        in_expr = " or ".join(in_parts)
        return (
            "ip and (tcp or udp) and ("
            f"(outbound and !loopback and ({out_expr})) or "
            f"(inbound and ip.DstAddr == {self._phys_ip} and ({in_expr}))"
            ")"
        )

    def _net_loop(self):
        last_open = 0.0
        while not self._stop.is_set():
            # не переоткрываем фильтр чаще _RESTART_MIN_SEC
            wait = _RESTART_MIN_SEC - (time.time() - last_open)
            if wait > 0:
                self._stop.wait(wait)
                if self._stop.is_set():
                    break
            self._net_restart.clear()
            ports = set(self._ports)
            flt = self._build_filter(ports)
            if flt is None:
                self._stop.wait(_REFRESH_SEC)
                continue
            if len(flt) > 4000:
                print(f"[Nexus] split tunnel: фильтр слишком длинный ({len(flt)}), портов={len(ports)}")
                self._stop.wait(_REFRESH_SEC)
                continue
            try:
                with pydivert.WinDivert(flt) as w:
                    self._handle = w
                    last_open = time.time()
                    print(f"[Nexus] split tunnel: захват портов={len(ports)}")
                    for pkt in w:
                        if self._stop.is_set() or self._net_restart.is_set():
                            break
                        try:
                            if pkt.is_outbound:
                                self._handle_outbound(pkt, w)
                            else:
                                self._handle_inbound(pkt)
                        except Exception as e:
                            print(f"[Nexus] split tunnel: ошибка пакета: {e}")
                        try:
                            w.send(pkt, recalculate_checksum=False)
                        except Exception as e:
                            print(f"[Nexus] split tunnel: не отправлен пакет: {e}")
            except Exception as e:
                if not self._stop.is_set() and not self._net_restart.is_set():
                    self._last_error = f"WinDivert: {e}"
                    print(f"[Nexus] split tunnel: {self._last_error}")
                    self._stop.wait(1.0)
            finally:
                self._handle = None

    def _handle_outbound(self, pkt, w):
        """Пакет выбранного порта переотправляем через физический адаптер."""
        if pkt.src_addr == self._phys_ip:
            return  # уже переписан, не трогаем (защита от петли)
        if self._endpoint and (pkt.dst_addr, pkt.dst_port) == self._endpoint:
            return  # трафик туннеля не переписываем
        proto = 6 if pkt.tcp else 17
        with self._nat_lock:
            self._nat[(proto, pkt.src_port)] = pkt.src_addr
        self._rewrites += 1
        if self._rewrites <= 5 or self._rewrites % 500 == 0:
            print(f"[Nexus] split tunnel: переписано исходящих={self._rewrites}, порт={pkt.src_port}")
        pkt.src_addr = self._phys_ip
        pkt.interface = (self._phys_if, 0)
        pkt.recalculate_checksums()

    def _handle_inbound(self, pkt):
        proto = 6 if pkt.tcp else 17
        with self._nat_lock:
            orig = self._nat.get((proto, pkt.dst_port))
        if orig is None:
            return
        pkt.dst_addr = orig
        pkt.recalculate_checksums()
