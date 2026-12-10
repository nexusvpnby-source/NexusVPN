"""Запасной обход DPI (zapret / winws) для NexusVPN — ТОЛЬКО КОПИЯ, НЕ ПРОВЕРЕНО.

Логика: если handshake с endpoint'ом туннеля не пришёл, запускаем winws
со стратегией general (ALT) и отдельным блоком фильтра на endpoint туннеля
(UDP, fake-desync для неизвестного UDP). Если handshake появился — туннель рабочий.
"""
import os
import re
import socket
import subprocess
import time

CREATE_NO_WINDOW = 0x08000000
STRATEGY_BAT = "general (ALT9).bat"  # лучшая по test zapret.ps1 (Discord, YouTube, Gemini, ChatGPT)

_proc = None


def _read_strategy_args(zdir, strategy=None):
    """Достаёт аргументы winws из выбранной стратегии .bat, подставляя абсолютные пути."""
    bat = os.path.join(zdir, strategy or STRATEGY_BAT)
    with open(bat, "r", encoding="utf-8", errors="replace") as f:
        txt = f.read()
    txt = txt.replace("^\r\n", " ").replace("^\n", " ")
    m = re.search(r'winws\.exe"\s+([^\r\n]*)', txt)
    if not m:
        raise RuntimeError("строка winws.exe не найдена в стратегии")
    line = m.group(1)
    bin_dir = os.path.join(zdir, "bin") + os.sep
    lists_dir = os.path.join(zdir, "lists") + os.sep
    line = line.replace("%BIN%", bin_dir).replace("%LISTS%", lists_dir)
    line = line.replace("%GameFilterTCP%", "12").replace("%GameFilterUDP%", "12")
    return line


def _endpoint_from_cfg(cfg_path):
    with open(cfg_path, "r", encoding="utf-8", errors="replace") as f:
        txt = f.read()
    m = re.search(r"^\s*Endpoint\s*=\s*([^\s:#]+)\s*:\s*(\d+)", txt, re.M | re.I)
    if not m:
        return None
    return m.group(1), int(m.group(2))


def _tokenize(line):
    """Разбивает строку аргументов, снимая кавычки (пути с пробелами внутри \"...\")."""
    tokens = re.findall(r'(?:[^\s"]+|"[^"]*")+', line)
    return [t.replace('"', "") for t in tokens]


def build_args_plain(zdir, strategy=None):
    """Аргументы winws только из стратегии general (без endpoint-блока). Для VLESS."""
    base = _read_strategy_args(zdir, strategy)
    bin_dir = os.path.join(zdir, "bin") + os.sep
    return _tokenize(base.replace("%BIN%", bin_dir))


def start_plain(zdir, tmp_dir, log=print, strategy=None):
    """Запускает winws со стратегией без endpoint (VLESS). True если жив через 2 с."""
    global _proc
    stop()
    try:
        exe = os.path.join(zdir, "bin", "winws.exe")
        args = build_args_plain(zdir, strategy)
        log(f"[zapret] аргументов winws: {len(args)}")
        os.makedirs(tmp_dir, exist_ok=True)
        log_path = os.path.join(tmp_dir, "winws_log.txt")
        logf = open(log_path, "w", encoding="utf-8", errors="replace")
        _proc = subprocess.Popen([exe] + args, cwd=os.path.join(zdir, "bin"),
                                 creationflags=CREATE_NO_WINDOW,
                                 stdout=logf, stderr=subprocess.STDOUT)
        time.sleep(2)
        alive = _proc.poll() is None
        log(f"[zapret] winws {'запущен' if alive else 'завершился сразу'}, лог: {log_path}")
        return alive
    except Exception as e:
        log(f"[zapret] ошибка запуска: {e}")
        _proc = None
        return False


def build_args(zdir, cfg_path, tmp_dir, strategy=None):
    """Собирает список аргументов winws: блок endpoint'а + стратегия general (ALT)."""
    ep = _endpoint_from_cfg(cfg_path)
    if not ep:
        raise RuntimeError("в конфиге нет Endpoint")
    host, port = ep
    ip = socket.gethostbyname(host)

    os.makedirs(tmp_dir, exist_ok=True)
    ipset_path = os.path.join(tmp_dir, "nexus_endpoint_ipset.txt")
    with open(ipset_path, "w", encoding="utf-8") as f:
        f.write(f"{ip}/32\n")

    base = _read_strategy_args(zdir, strategy)
    # Глобальные --wf-* идут до первого --filter; добавляем порт endpoint'а в wf-udp
    idx = base.find(" --filter")
    head, tail = (base[:idx], base[idx:]) if idx != -1 else (base, "")
    head = re.sub(r"--wf-udp=([^\s]+)", lambda m: f"--wf-udp={m.group(1)},{port}", head)

    bin_dir = os.path.join(zdir, "bin") + os.sep
    ep_block = (
        f"--filter-udp={port} --ipset={ipset_path} "
        f"--dpi-desync=fake --dpi-desync-repeats=6 --dpi-desync-any-protocol=1 "
        f"--dpi-desync-fake-unknown-udp={bin_dir}ACTIVE_GAME_UDP.bin "
        f"--dpi-desync-cutoff=n3 --new"
    )
    # Telegram ходит по IP: отдельный блок на официальные диапазоны (zapret\lists\ipset-telegram.txt)
    tg_ipset = os.path.join(zdir, "lists", "ipset-telegram.txt")
    tg_block = (
        f"--filter-tcp=443,80 --ipset={tg_ipset} "
        f"--dpi-desync=fake,fakedsplit --dpi-desync-repeats=6 --dpi-desync-fooling=ts "
        f"--dpi-desync-fakedsplit-pattern=0x00 "
        f"--dpi-desync-fake-tls={bin_dir}tls_clienthello_www_google_com.bin --new"
    )
    full = f"{head} {ep_block} {tg_block} {tail}"
    return _tokenize(full)


def start(zdir, cfg_path, tmp_dir, log=print, strategy=None):
    """Запускает winws для endpoint'а конфига со стратегией strategy. True если процесс жив через 2 с."""
    global _proc
    stop()
    try:
        exe = os.path.join(zdir, "bin", "winws.exe")
        args = build_args(zdir, cfg_path, tmp_dir, strategy)
        log(f"[zapret] аргументов winws: {len(args)}")
        log_path = os.path.join(tmp_dir, "winws_log.txt")
        logf = open(log_path, "w", encoding="utf-8", errors="replace")
        _proc = subprocess.Popen(
            [exe] + args,
            cwd=os.path.join(zdir, "bin"),
            creationflags=CREATE_NO_WINDOW,
            stdout=logf,
            stderr=subprocess.STDOUT,
        )
        time.sleep(2)
        alive = _proc.poll() is None
        log(f"[zapret] winws {'запущен' if alive else 'завершился сразу'}, лог: {log_path}")
        return alive
    except Exception as e:
        log(f"[zapret] ошибка запуска: {e}")
        _proc = None
        return False


def start_chain(zdir, cfg_path, tmp_dir, strategies, log=print):
    """Пробует стратегии по порядку, возвращает имя первой запустившейся (или None)."""
    for strat in strategies:
        log(f"[zapret] пробуем стратегию: {strat}")
        if start(zdir, cfg_path, tmp_dir, log=log, strategy=strat):
            return strat
    return None


def stop():
    global _proc
    try:
        if _proc is not None and _proc.poll() is None:
            _proc.terminate()
    except Exception:
        pass
    _proc = None
    try:
        subprocess.run(["taskkill", "/f", "/im", "winws.exe"],
                       creationflags=CREATE_NO_WINDOW,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass
