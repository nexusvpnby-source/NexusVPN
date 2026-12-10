import eel, os, sys, json, re, random, ctypes, time, threading, subprocess

# Убираем варнинг PyInstaller про временную папку
if getattr(sys, "frozen", False):
    import warnings
    warnings.filterwarnings("ignore")
    try:
        import PyInstaller.log as _pil
        _pil.logger.setLevel(50)
    except: pass
from license import check_license, start_trial, activate_key
try:
    import embedded_token  # noqa: F401 (вшитый токен синхронизации)
except Exception:
    pass

# UAC запрашивается через манифест EXE (uac_admin=True в spec)

# ─── ПУТИ ─────────────────────────────────────────────────────────
if getattr(sys, 'frozen', False):
    # В PyInstaller 6+ onedir файлы лежат в _internal рядом с exe
    _exe_dir = os.path.dirname(sys.executable)
    _internal = os.path.join(_exe_dir, '_internal')
    APP_DIR  = _internal if os.path.exists(_internal) else _exe_dir
    DATA_DIR = _exe_dir   # configs, settings, trial — рядом с EXE
else:
    APP_DIR  = os.path.dirname(os.path.abspath(__file__))
    DATA_DIR = APP_DIR

os.chdir(DATA_DIR)
CONFIGS_DIR      = os.path.join(DATA_DIR, "configs")
SETTINGS_FILE    = os.path.join(DATA_DIR, "settings.json")
TUNNEL_NAME      = "NexusTunnel"
SERVICE_NAME     = f"AmneziaWGTunnel${TUNNEL_NAME}"
# amneziawg.exe лежит рядом с EXE (не в _internal)
BIN_DIR          = DATA_DIR
SERVICE_EXE      = os.path.join(BIN_DIR, "amneziawg.exe")
LOCAL_BIN_CONFIG = os.path.join(DATA_DIR, f"{TUNNEL_NAME}.conf")
_split_wanted_apps = []   # список приложений раздельного туннелирования (для перезапуска после handshake)
os.makedirs(CONFIGS_DIR, exist_ok=True)

trial_timeout_timer = None
FREE_LIMIT_SEC = 60          # без лицензии: 1 минута на сессию
FREE_COOLDOWN_SEC = 30       # без лицензии: 30 с кулдаун
_limit_deadline = None       # time.time(), когда отключаем бесплатную сессию

# ─── ЛОГИРОВАНИЕ В ФАЙЛ (для отладки собранного EXE) ──────────────
_LOG_FILE = os.path.join(DATA_DIR, "nexus_log.txt")
_orig_print = print
def print(*args, **kwargs):
    """Дублирует вывод в файл. Защищён от ошибок кодировки (эмодзи и т.п.)."""
    msg = " ".join(str(a) for a in args)
    # Безопасный вывод в консоль — игнорируем символы которые консоль не тянет
    try:
        _orig_print(msg, **kwargs)
    except Exception:
        try:
            _orig_print(msg.encode("ascii", "replace").decode("ascii"), **kwargs)
        except Exception:
            pass
    # В файл пишем всегда в UTF-8
    try:
        with open(_LOG_FILE, "a", encoding="utf-8") as f:
            f.write(msg + "\n")
    except Exception:
        pass

# Очищаем лог при старте
try:
    with open(_LOG_FILE, "w", encoding="utf-8") as f:
        import datetime as _dt
        f.write(f"=== NexusVPN log {_dt.datetime.now()} ===\n")
        f.write(f"frozen={getattr(sys,'frozen',False)}\n")
        f.write(f"DATA_DIR={DATA_DIR}\n")
        f.write(f"BIN_DIR={BIN_DIR}\n")
        f.write(f"SERVICE_EXE={SERVICE_EXE}\n")
        f.write(f"admin={ctypes.windll.shell32.IsUserAnAdmin() if sys.platform=='win32' else 'n/a'}\n")
except Exception:
    pass

# ─── НАСТРОЙКИ ────────────────────────────────────────────────────
def load_settings():
    if os.path.exists(SETTINGS_FILE):
        try:
            with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except: pass
    return {"theme": "dark", "lang": "ru", "tweaks": {}}

def save_settings_to_file(s):
    with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=4)

@eel.expose
def get_settings(): return load_settings()

@eel.expose
def save_setting(key, value):
    s = load_settings()
    if key.startswith("tw-"): s.setdefault("tweaks", {})[key] = value
    else: s[key] = value
    save_settings_to_file(s)
    return True

# ─── ЛИЦЕНЗИЯ ─────────────────────────────────────────────────────
@eel.expose
def get_license_status():
    """Возвращает текущий статус лицензии в UI."""
    return check_license()

# ─── ОБНОВЛЕНИЯ (Windows) ─────────────────────────────────────────
APP_VERSION_CODE = 9
APP_VERSION_NAME = "1.5"
PROJECT_PAGE_URL = "https://github.com/nexusvpnby-source/NexusVPN"
UPDATE_CHECK_URL = "http://77.221.156.187:8778/nexusvpn/version"   # только NexusVPN (Windows), не Android

@eel.expose
def check_for_update():
    """Проверяет версию на сервере. Возвращает dict для UI."""
    try:
        import urllib.request, json as _json
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(UPDATE_CHECK_URL, timeout=6) as r:
            data = _json.loads(r.read().decode("utf-8"))
        server_code = int(data.get("version_code", 0))
        if server_code > APP_VERSION_CODE:
            return {"status": "update",
                    "version_name": data.get("version_name", ""),
                    "changelog": data.get("changelog", ""),
                    "download_url": data.get("download_url", "")}
        return {"status": "latest", "version_name": APP_VERSION_NAME}
    except Exception as e:
        return {"status": "error", "message": str(e)}

@eel.expose
def open_project_page():
    """Открывает страницу проекта NexusVPN на GitHub после успешного подключения."""
    import webbrowser
    try:
        webbrowser.open(PROJECT_PAGE_URL)
        return True
    except Exception as e:
        print(f"[Nexus] Не удалось открыть страницу проекта: {e}")
        return False

@eel.expose
def open_update_url(url):
    """Открывает ссылку на скачивание в браузере (установщик скачивается и ставится пользователем)."""
    if url and url.startswith("http"):
        import webbrowser
        webbrowser.open(url)
        return True
    return False

@eel.expose
def show_toast(title, msg):
    """Системное уведомление Windows (тост) через PowerShell/WinRT, без зависимости от WebView."""
    try:
        icon = os.path.join(APP_DIR, "nexus_toast.png")
        if not os.path.exists(icon):
            icon = os.path.join(APP_DIR, "nexus_icon.ico")
        ps = (
            "[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime]|Out-Null;"
            "$x=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
            "[Windows.UI.Notifications.ToastTemplateType]::ToastImageAndText02);"
            "$img=$x.GetElementsByTagName('image');"
            "$img.Item(0).SetAttribute('src',$env:NX_I);"
            "$img.Item(0).SetAttribute('alt','NexusVPN');"
            "$n=$x.GetElementsByTagName('text');"
            "$n.Item(0).AppendChild($x.CreateTextNode('NexusVPN'))|Out-Null;"
            "$n.Item(1).AppendChild($x.CreateTextNode($env:NX_M))|Out-Null;"
            "$t=[Windows.UI.Notifications.ToastNotification]::new($x);"
            "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('NexusVPN').Show($t)"
        )
        env = dict(os.environ, NX_M=str(msg), NX_I="file:///" + icon.replace("\\", "/"))
        subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                         env=env, creationflags=subprocess.CREATE_NO_WINDOW,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except Exception as e:
        print(f"[Nexus] Ошибка уведомления: {e}")
        return False

@eel.expose
def init_trial():
    """Активирует триал при первом запуске."""
    return start_trial()

@eel.expose
def activate_license(token: str):
    """Активирует лицензионный ключ."""
    result = activate_key(token.strip())
    return result

# ─── КАТЕГОРИИ ────────────────────────────────────────────────────
CATEGORY_META = {
    "NexusVPN":   {"icon": "⚡", "desc_ru": "Фирменный протокол",   "desc_en": "Signature protocol"},
    "CloudFlare": {"icon": "☁️", "desc_ru": "Стабильный и быстрый", "desc_en": "Stable and fast"},
    "LTE":        {"icon": "📱", "desc_ru": "Ускорение мобильного",  "desc_en": "Mobile boost"},
    "TCP":        {"icon": "🔗", "desc_ru": "Универсальный прокси",  "desc_en": "Universal proxy"},
}

@eel.expose
def get_categories():
    result = []
    if not os.path.exists(CONFIGS_DIR): return result
    for folder in sorted(os.listdir(CONFIGS_DIR)):
        fp = os.path.join(CONFIGS_DIR, folder)
        if not os.path.isdir(fp): continue
        confs = [f for f in os.listdir(fp) if _is_config_file(f)]
        meta  = CATEGORY_META.get(folder, {"icon":"🌐","desc_ru":"VPN протокол","desc_en":"VPN protocol"})
        result.append({"id":folder,"name":folder,"icon":meta["icon"],
                        "desc_ru":meta["desc_ru"],"desc_en":meta["desc_en"],"count":len(confs)})
    return result

@eel.expose
def import_config_to_category(category, filename, content):
    cat_dir = os.path.join(CONFIGS_DIR, category)
    os.makedirs(cat_dir, exist_ok=True)
    filename = os.path.basename(filename) or "config"
    if not _is_config_file(filename): filename += ".conf"
    with open(os.path.join(cat_dir, filename), "w", encoding="utf-8") as f:
        f.write(content)
    return True

def _is_config_file(name):
    """Любой файл категории считается конфигом (расширение не важно), скрытые/временные — нет."""
    return bool(name) and not name.startswith(".") and not name.endswith(".tmp")

def get_all_configs(category):
    """Возвращает список всех конфигов в категории (перемешанных).
    Перед этим пытается подтянуть свежие конфиги с сервера."""
    _sync_configs_from_server(category)
    cat_dir = os.path.join(CONFIGS_DIR, category)
    if not os.path.exists(cat_dir): return []
    confs = [f for f in os.listdir(cat_dir) if _is_config_file(f)]
    random.shuffle(confs)  # перемешиваем чтобы распределять нагрузку
    return [os.path.join(cat_dir, c) for c in confs]

# ─── СИНХРОНИЗАЦИЯ КОНФИГОВ С СЕРВЕРОМ ────────────────────────────
CONFIG_SERVER_URL = "http://77.221.156.187:8888"   # server address (dear-blue)
# Токен НЕ хранится в коде: берётся из settings.json -> "config_token"
# (выдаётся при установке/обновлении, см. nexus-config-server на сервере)

def _config_token():
    """Токен синхронизации: вшитый в сборку (embedded_token) -> settings.json -> settings_seed.json."""
    try:
        from embedded_token import EMBEDDED_CONFIG_TOKEN as _emb
        if _emb and str(_emb).strip():
            return str(_emb).strip()
    except Exception:
        pass
    try:
        tok = str(load_settings().get("config_token", "")).strip()
        if tok:
            return tok
    except Exception:
        pass
    seed = os.path.join(DATA_DIR, "settings_seed.json")
    try:
        with open(seed, "r", encoding="utf-8") as f:
            tok = str(json.load(f).get("config_token", "")).strip()
        if tok:
            s = load_settings()
            s["config_token"] = tok
            save_settings_to_file(s)
            return tok
    except Exception:
        pass
    return ""

# ─── ФОНОВАЯ СИНХРОНИЗАЦИЯ (пока приложение открыто) ────────────────
SYNC_INTERVAL_SEC = 5
_sync_thread_started = False

def _background_sync_loop():
    """Каждые SYNC_INTERVAL_SEC синхронизирует все категории: изменения в боте доходят без нажатия «Подключить»."""
    while True:
        try:
            for cat in ("NexusVPN", "CloudFlare", "LTE", "TCP"):
                _sync_configs_from_server(cat)
        except Exception as e:
            print(f"[Nexus] фоновая синхронизация: {e}")
        time.sleep(SYNC_INTERVAL_SEC)

def _set_taskbar_icon_later(icon_path):
    """Иконка на панели задач: отдельный AppUserModelID + WM_SETICON для окна NexusVPN."""
    if sys.platform != "win32":
        return
    def _worker():
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("NexusVPN.App")
            WM_SETICON, ICON_SMALL, ICON_BIG = 0x0080, 0, 1
            LR_LOADFROMFILE, IMAGE_ICON = 0x0010, 1
            small = user32.LoadImageW(None, icon_path, IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
            big = user32.LoadImageW(None, icon_path, IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
            for _ in range(100):  # до ~10 с ждём появления окна
                hwnd = user32.FindWindowW(None, "NexusVPN")
                if hwnd:
                    user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, small)
                    user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, big)
                    print("[Nexus] иконка окна установлена")
                    return
                time.sleep(0.1)
        except Exception as e:
            print(f"[Nexus] не удалось установить иконку: {e}")
    threading.Thread(target=_worker, daemon=True).start()

def start_background_sync():
    global _sync_thread_started
    if _sync_thread_started:
        return
    _sync_thread_started = True
    threading.Thread(target=_background_sync_loop, daemon=True).start()

def _sync_configs_from_server(category, timeout=4):
    """Синхронизация по манифесту сервера: SHA-256 каждого файла.
    - новые и изменённые конфиги скачиваются (атомарно);
    - конфиги, удалённые в боте, удаляются локально;
    - если сервер недоступен — работаем с локальными (офлайн-фолбэк)."""
    token = _config_token()
    if not token:
        print("[Nexus] Нет config_token в settings.json — синхронизация пропущена")
        return
    try:
        import urllib.request, json as _json, hashlib as _hl

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        headers = {"Authorization": f"Bearer {token}"}

        with opener.open(urllib.request.Request(
                f"{CONFIG_SERVER_URL}/manifest/{category}", headers=headers), timeout=timeout) as r:
            manifest = _json.loads(r.read().decode())
        # Валидный ответ сервера для этой категории; пустой список файлов допустим
        if not isinstance(manifest, dict) or manifest.get("protocol") != category \
                or not isinstance(manifest.get("files"), dict):
            print(f"[Nexus] Некорректный манифест для {category} — синхронизация пропущена")
            return
        server_files = manifest["files"]  # {имя: sha256}

        cat_dir = os.path.join(CONFIGS_DIR, category)
        os.makedirs(cat_dir, exist_ok=True)
        local_files = {f for f in os.listdir(cat_dir) if _is_config_file(f)}

        # 1. Скачиваем новые и изменённые (сравнение по SHA-256)
        for fname, want_sha in server_files.items():
            fpath = os.path.join(cat_dir, fname)
            have_sha = None
            if os.path.isfile(fpath):
                with open(fpath, "rb") as f:
                    have_sha = _hl.sha256(f.read()).hexdigest()
            if have_sha == want_sha:
                continue
            freq = urllib.request.Request(
                f"{CONFIG_SERVER_URL}/configs/{category}/{fname}", headers=headers)
            with opener.open(freq, timeout=timeout) as fr:
                raw = fr.read()
            if _hl.sha256(raw).hexdigest() != want_sha:
                print(f"[Nexus] Хэш не совпал у {category}/{fname} — пропускаем")
                continue
            tmp = fpath + ".tmp"
            with open(tmp, "wb") as f:
                f.write(raw)
            os.replace(tmp, fpath)
            print(f"[Nexus] Обновлён конфиг: {category}/{fname}")

        # 2. Удаляем локально только то, что бот явно удалил (метка removed с сервера)
        #    и чего нет в actual files. Ничего другого не трогаем.
        for fname in manifest.get("removed", []) or []:
            if not isinstance(fname, str) or fname in server_files:
                continue
            if fname not in local_files:
                continue
            try:
                os.remove(os.path.join(cat_dir, fname))
                print(f"[Nexus] Удалён конфиг (удалён в боте): {category}/{fname}")
            except OSError as e:
                print(f"[Nexus] Не удалось удалить {category}/{fname}: {e}")

        print(f"[Nexus] Синхронизация {category}: OK ({len(server_files)} конфигов)")
    except Exception as e:
        print(f"[Nexus] Сервер конфигов недоступен ({e}) — используем локальные")


# ─── ТВИКИ ────────────────────────────────────────────────────────
def apply_tweaks(config_text, tweaks):
    lines = config_text.splitlines()
    new_lines, sec = [], None
    mtu_r = dns_r = ep_r = False
    dpi = {}
    for t in re.split(r'[,\s;]+', tweaks.get("tw-dpi","")):
        if '=' in t:
            k,v = t.split('=',1); dpi[k.strip().lower()] = v.strip()
    for line in lines:
        s = line.strip()
        if s.startswith("[") and s.endswith("]"): sec = s.lower()
        if sec == "[interface]":
            if s.lower().startswith("mtu") and tweaks.get("tw-mtu"):   line=f"MTU = {tweaks['tw-mtu']}"; mtu_r=True
            elif s.lower().startswith("dns") and tweaks.get("tw-dns"): line=f"DNS = {tweaks['tw-dns']}"; dns_r=True
            elif dpi and any(s.lower().startswith(k) for k in dpi):    continue
        elif sec == "[peer]":
            if s.lower().startswith("endpoint") and tweaks.get("tw-endpoint"): line=f"Endpoint = {tweaks['tw-endpoint']}"; ep_r=True
        new_lines.append(line)
    final, sec = [], None
    for line in new_lines:
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            if sec == "[interface]":
                if tweaks.get("tw-mtu") and not mtu_r: final.append(f"MTU = {tweaks['tw-mtu']}")
                if tweaks.get("tw-dns") and not dns_r: final.append(f"DNS = {tweaks['tw-dns']}")
                for k,v in dpi.items(): final.append(f"{k.capitalize()} = {v}")
            elif sec == "[peer]" and tweaks.get("tw-endpoint") and not ep_r:
                final.append(f"Endpoint = {tweaks['tw-endpoint']}")
            sec = s.lower()
        final.append(line)
    return "\n".join(final)

# ─── VPN ТУННЕЛЬ ──────────────────────────────────────────────────
def _run(cmd, **kw):
    return subprocess.run(cmd, creationflags=subprocess.CREATE_NO_WINDOW,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)

def _is_running(verbose=False):
    """True если служба туннеля в состоянии RUNNING."""
    try:
        r = subprocess.run(["sc","query",SERVICE_NAME],
                           creationflags=subprocess.CREATE_NO_WINDOW,
                           capture_output=True)
        raw = r.stdout
        for enc in ('cp866', 'cp1251', 'utf-8', 'ascii'):
            try:
                out = raw.decode(enc, errors='ignore')
                if verbose:
                    print(f"[Nexus] sc query [{enc}]: {out.strip()[:150]}")
                if 'RUNNING' in out:
                    return True
                import re as _re
                if _re.search(r'STATE\s*:\s*4\b', out) or _re.search(r':\s*4\s', out):
                    return True
            except Exception:
                continue
        return False
    except Exception as e:
        if verbose: print(f"[Nexus] _is_running ошибка: {e}")
        return False

def _wait(state="RUNNING", timeout=15):
    dl = time.time()+timeout
    while time.time()<dl:
        if _is_running():
            return True
        time.sleep(0.4)
    return False

def _has_handshake(timeout=12):
    """Туннель рабочий только если есть handshake с сервером (не просто служба RUNNING)."""
    awg = os.path.join(BIN_DIR, "awg.exe")
    dl = time.time() + timeout
    last_out, last_err = "", ""
    while time.time() < dl:
        try:
            r = subprocess.run([awg, "show", TUNNEL_NAME, "latest-handshakes"],
                               creationflags=subprocess.CREATE_NO_WINDOW,
                               capture_output=True, text=True, timeout=5)
            last_out, last_err = r.stdout.strip(), r.stderr.strip()
            for line in r.stdout.splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit() and int(parts[1]) > 0:
                    return True
        except Exception as e:
            last_err = str(e)
        time.sleep(1)
    print(f"[Nexus] awg show latest-handshakes: stdout={last_out!r} stderr={last_err!r}")
    return False

def start_vpn_core(cfg):
    try:
        exe = os.path.abspath(SERVICE_EXE)
        cfg = os.path.abspath(cfg)
        if not os.path.exists(exe):
            print(f"[Nexus] [X] amneziawg.exe НЕ НАЙДЕН по пути: {exe}")
            return False
        if not os.path.exists(cfg):
            print(f"[Nexus] [X] конфиг НЕ НАЙДЕН: {cfg}")
            return False
        print(f"[Nexus] exe OK: {exe}")

        # Endpoint туннеля: трафик к нему не должен перехватываться раздельным туннелированием
        try:
            _ep_m = re.search(r"^\s*Endpoint\s*=\s*([^\s:#]+)\s*:\s*(\d+)", open(cfg, "r", encoding="utf-8", errors="replace").read(), re.M | re.I)
            if _ep_m and _split is not None:
                _split.set_endpoint(_ep_m.group(1), _ep_m.group(2))
                print(f"[Nexus] split tunnel: endpoint туннеля исключён из перехвата: {_ep_m.group(1)}:{_ep_m.group(2)}")
        except Exception as _e:
            print(f"[Nexus] split tunnel: не удалось разобрать endpoint: {_e}")

        # Чистим старое (быстро, без лишних пауз)
        _run(["taskkill","/f","/im","awg.exe"])
        _run(["taskkill","/f","/im","amneziawg.exe"])
        _run([exe,"/uninstalltunnelservice",TUNNEL_NAME],cwd=BIN_DIR)
        _run(["sc","delete",SERVICE_NAME])
        time.sleep(0.3)

        # installtunnelservice САМ регистрирует И запускает службу
        r = subprocess.run([exe,"/installtunnelservice",cfg],cwd=BIN_DIR,
                       creationflags=subprocess.CREATE_NO_WINDOW,
                       capture_output=True,timeout=15)
        out = r.stdout.decode('cp866', errors='ignore') + r.stderr.decode('cp866', errors='ignore')
        print(f"[Nexus] install returncode={r.returncode}, вывод: {out.strip()[:250]}")

        # Ждём пока служба выйдет в RUNNING (до 25 сек)
        time.sleep(1)
        for i in range(25):
            if _is_running(verbose=(i in (0, 5, 12, 24))):  # логируем на 0,5,12,24 сек
                print(f"[Nexus] [OK] служба RUNNING через {i}с")
                return True
            time.sleep(1)
        print("[Nexus] [!] Таймаут — служба не вышла в RUNNING за 25с")
        # Финальная диагностика
        _is_running(verbose=True)
        return False
    except Exception as e:
        print(f"[Nexus] Ошибка: {e}"); return False

def stop_vpn_core(keep_zapret=False):
    global trial_timeout_timer, _limit_deadline
    try:
        _limit_deadline = None
        if trial_timeout_timer: trial_timeout_timer.cancel(); trial_timeout_timer = None
        exe = os.path.abspath(SERVICE_EXE)
        _run(["sc","stop",SERVICE_NAME]); time.sleep(0.5)
        if os.path.exists(exe): _run([exe,"/uninstalltunnelservice",TUNNEL_NAME],cwd=BIN_DIR)
        time.sleep(0.3); _run(["sc","delete",SERVICE_NAME])
        _run(["taskkill","/f","/im","awg.exe"]); _run(["taskkill","/f","/im","amneziawg.exe"])
        if not keep_zapret:
            try:
                import zapret_fallback
                zapret_fallback.stop()
            except Exception:
                pass
        if os.path.exists(LOCAL_BIN_CONFIG):
            try: os.remove(LOCAL_BIN_CONFIG)
            except: pass
        print("[Nexus] [OK] Туннель остановлен."); return True
    except Exception as e: print(f"[Nexus] Ошибка: {e}"); return False

def _check_internet(timeout=5):
    """Проверяет интернет через туннель. С логами. Не критично если упадёт."""
    print("[Nexus] Проверка интернета...")
    time.sleep(2)

    for attempt in range(3):  # 3 попытки достаточно
        print(f"[Nexus] ping попытка {attempt+1}/3")
        for host in ("1.1.1.1", "8.8.8.8"):
            try:
                r = subprocess.run(["ping","-n","1","-w","2000",host],
                                   creationflags=subprocess.CREATE_NO_WINDOW,
                                   capture_output=True, timeout=4)
                out = r.stdout.decode('cp866', errors='ignore') + r.stdout.decode('utf-8', errors='ignore')
                if "TTL" in out.upper():
                    print(f"[Nexus] ping {host} OK")
                    return True
            except Exception as e:
                print(f"[Nexus] ping {host} ошибка: {e}")
        time.sleep(1)

    print("[Nexus] ping не прошёл ни разу")
    return False

def _apply_split_route(txt):
    """КОПИЯ: при settings.split_route переписывает AllowedIPs на список routes/tunnel_routes.txt.
    Через туннель идут только Telegram и Google (Gemini), остальное — напрямую через zapret."""
    base = os.path.join(APP_DIR, "routes")
    routes = set()
    # 1) подсети Telegram (статический список)
    ip_file = os.path.join(base, "tunnel_routes.txt")
    if os.path.exists(ip_file):
        with open(ip_file, "r", encoding="utf-8") as f:
            routes |= {l.strip() for l in f if l.strip() and "/" in l}
    # 2) IP-адреса доменов Gemini и Telegram, резолвятся при каждом подключении
    dom_file = os.path.join(base, "tunnel_domains.txt")
    if os.path.exists(dom_file):
        with open(dom_file, "r", encoding="utf-8") as f:
            domains = [l.strip() for l in f if l.strip() and not l.strip().startswith("#")]
        import socket
        for d in domains:
            try:
                for info in socket.getaddrinfo(d, 443, socket.AF_INET, socket.SOCK_STREAM):
                    routes.add(info[4][0] + "/32")
            except Exception as e:
                print(f"[Nexus] split_route: DNS {d}: {e}")
    if not routes:
        print("[Nexus] split_route: маршруты пусты, оставляю полный туннель")
        return txt
    routes = sorted(routes)
    out, replaced = [], False
    # Endpoint VPN-сервера обязан быть в AllowedIPs, иначе handshake невозможен
    _ep = re.search(r"^\s*Endpoint\s*=\s*([^\s:#]+)", txt, re.M | re.I)
    if _ep:
        ep_route = _ep.group(1) + "/32"
        if ep_route not in routes:
            routes = routes + [ep_route]
    for line in txt.splitlines():
        if re.match(r"^\s*AllowedIPs\s*=", line, re.I):
            out.append("AllowedIPs = " + ", ".join(routes))
            replaced = True
        else:
            out.append(line)
    print(f"[Nexus] split_route: AllowedIPs заменён на {len(routes)} маршрутов (Telegram+Google), replaced={replaced}")
    return "\n".join(out) + "\n"

def enforce_trial_disconnect():
    stop_vpn_core()
    try: eel.on_trial_expired()()
    except: pass

VLESS_CATEGORY = "VLESS"
SINGBOX_EXE    = os.path.join(BIN_DIR, "sing-box.exe")
_singbox_proc = None
VLESS_TUN_NAME = "NexusVLESS"
# Через VLESS идут только Gemini, ChatGPT и Telegram. Остальное — напрямую.
# Список доменов предварительный; проверить тестом.
VLESS_DOMAINS = [
    "gemini.google.com", "bard.google.com", "generativelanguage.googleapis.com",
    "aistudio.google.com", "chatgpt.com", "chat.openai.com", "openai.com",
    "oaistatic.com", "oaiusercontent.com", "auth0.openai.com",
    "telegram.org", "t.me", "telegram.me", "telesco.pe",
]
TELEGRAM_CIDRS = [
    "91.108.4.0/22", "91.108.8.0/22", "91.108.12.0/22", "91.108.16.0/22",
    "91.108.20.0/22", "91.108.56.0/22", "149.154.160.0/20", "91.105.192.0/23",
    "185.76.151.0/24",
]

def _vless_parse(link):
    """Разбирает vless://uuid@host:port?params#name в словарь. Без записи ключей в лог."""
    from urllib.parse import urlparse, parse_qs, unquote
    u = urlparse(link.strip())
    if u.scheme != "vless" or not u.username or not u.hostname or not u.port:
        raise ValueError("некорректная ссылка vless")
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    return {"uuid": unquote(u.username), "host": u.hostname, "port": u.port,
            "flow": q.get("flow", ""), "sni": q.get("sni", ""), "fp": q.get("fp", "chrome"),
            "pbk": q.get("pbk", ""), "sid": q.get("sid", ""), "type": q.get("type", "tcp"),
            "name": unquote(u.fragment or "VLESS")}

VMESS_CATEGORY = "VMESS"

def _vmess_parse(link):
    """Разбирает vmess://base64(json) в словарь. Без записи ключей в лог."""
    import base64, json as _j
    from urllib.parse import unquote
    raw = link.strip()[len("vmess://"):]
    raw += "=" * (-len(raw) % 4)
    d = _j.loads(base64.b64decode(raw).decode("utf-8"))
    return {"host": d["add"], "port": int(d["port"]), "uuid": d["id"],
            "net": d.get("net", "tcp"), "path": d.get("path", "") or "/",
            "host_hdr": d.get("host", "") or "", "tls": d.get("tls", "") or "",
            "name": unquote(d.get("ps", "VMESS") or "VMESS")}

def _vmess_singbox_config(p):
    """Конфиг sing-box: TUN на весь трафик ПК, выход через VMess (ws)."""
    transport = {"type": p["net"], "path": p["path"]}
    if p["host_hdr"]:
        transport["headers"] = {"Host": p["host_hdr"]}
    out = {"type": "vmess", "tag": "proxy", "server": p["host"], "server_port": p["port"],
           "uuid": p["uuid"], "security": "auto", "alter_id": 0}
    if p["net"] != "tcp":
        out["transport"] = transport
    if p["tls"] == "tls":
        out["tls"] = {"enabled": True, "server_name": p["host_hdr"] or p["host"]}
    cfg = _vless_singbox_config({"host": "", "port": 0, "uuid": "", "flow": "", "sni": "", "fp": "", "pbk": "", "sid": ""})
    cfg["outbounds"] = [out, {"type": "direct", "tag": "direct"}]
    return cfg

def _vless_singbox_config(p):
    """Конфиг sing-box: TUN-адаптер на весь трафик ПК, выход через VLESS+Reality."""
    return {
        "log": {"level": "warn"},
        "dns": {"servers": [{"type": "https", "tag": "remote", "server": "1.1.1.1", "detour": "proxy"}]},
        "inbounds": [{"type": "tun", "tag": "tun-in", "interface_name": VLESS_TUN_NAME,
                      "address": ["172.19.0.1/30"], "auto_route": True, "strict_route": True,
                      "stack": "system"}],
        "outbounds": [
            {"type": "vless", "tag": "proxy", "server": p["host"], "server_port": p["port"],
             "uuid": p["uuid"], "flow": p["flow"],
             "tls": {"enabled": True, "server_name": p["sni"],
                     "utls": {"enabled": True, "fingerprint": p["fp"]},
                     "reality": {"enabled": True, "public_key": p["pbk"], "short_id": p["sid"]}}},
            {"type": "direct", "tag": "direct"},
        ],
        "route": {
            "auto_detect_interface": True,
            "final": "direct",
            "rules": [
                {"action": "sniff"},
                {"protocol": "dns", "action": "hijack-dns"},
                {"domain_suffix": VLESS_DOMAINS, "outbound": "proxy"},
                {"ip_cidr": TELEGRAM_CIDRS, "outbound": "proxy"},
            ],
        },
    }

VLESS_ZAPRET_STRATEGY = "general (ALT9).bat"

def _stop_vless():
    """Останавливает sing-box, zapret для VLESS и убирает их процессы."""
    global _singbox_proc
    try:
        import zapret_fallback
        zapret_fallback.stop()
    except Exception:
        pass
    try:
        if _singbox_proc and _singbox_proc.poll() is None:
            _singbox_proc.terminate()
            try: _singbox_proc.wait(timeout=5)
            except Exception: _singbox_proc.kill()
    except Exception:
        pass
    _singbox_proc = None
    _run(["taskkill", "/f", "/im", "sing-box.exe"])
    print("[Nexus] [OK] VLESS остановлен.")
    return True

def _start_vless_tun(cfg_path, kind="vless"):
    """Поднимает sing-box с TUN (нужны права администратора, приложение уже с admin=1).
    kind: 'vless' или 'vmess' — выбирает разбор ссылки и конфиг sing-box."""
    import json as _j, socket as _s
    global _singbox_proc
    if not os.path.isfile(SINGBOX_EXE):
        print(f"[Nexus] {kind.upper()}: sing-box.exe не найден в {BIN_DIR}")
        return False
    with open(cfg_path, "r", encoding="utf-8", errors="replace") as f:
        link = f.read().strip().splitlines()[0]
    # Схему определяем по префиксу ссылки, а не по категории
    if link.startswith("vmess://"):
        kind = "vmess"
    if kind == "vmess":
        p = _vmess_parse(link)
        build = _vmess_singbox_config
    else:
        p = _vless_parse(link)
        build = _vless_singbox_config
    _stop_vless()
    run_cfg = os.path.join(DATA_DIR, "temp", "singbox_run.json")
    os.makedirs(os.path.dirname(run_cfg), exist_ok=True)
    with open(run_cfg, "w", encoding="utf-8") as f:
        _j.dump(build(p), f)
    log_path = os.path.join(DATA_DIR, "temp", "singbox.log")
    xlog = open(log_path, "w", encoding="utf-8")
    _singbox_proc = subprocess.Popen([SINGBOX_EXE, "run", "-c", run_cfg], cwd=DATA_DIR,
                                     creationflags=0x08000000, stdout=xlog, stderr=subprocess.STDOUT)
    time.sleep(3.0)
    if _singbox_proc.poll() is not None:
        print(f"[Nexus] VLESS: sing-box завершился, код {_singbox_proc.returncode}. См. temp\\singbox.log")
        _singbox_proc = None
        return False
    # Проверяем, что трафик действительно идёт через VLESS
    try:
        import urllib.request as _u
        # Проверка через домен из списка VLESS: иначе запрос уйдёт напрямую (final=direct)
        raw = _u.urlopen("https://chatgpt.com/cdn-cgi/trace", timeout=10).read().decode()
        ip = next((l[3:].strip() for l in raw.splitlines() if l.startswith("ip=")), "")
    except Exception as e:
        print(f"[Nexus] VLESS: проверка IP не прошла: {e}")
        _stop_vless()
        return False
    if ip != p["host"]:
        print(f"[Nexus] VLESS: IP {ip} не совпадает с сервером {p['host']}, туннель не работает")
        _stop_vless()
        return False
    print(f"[Nexus] VLESS: TUN активен, выход через {p['host']}, сервер {p['name']}")
    # zapret для Discord и YouTube (без endpoint-блока, у VLESS нет Endpoint)
    try:
        import zapret_fallback
        ok = zapret_fallback.start_plain(os.path.join(DATA_DIR, "zapret"),
                                         os.path.join(DATA_DIR, "temp"),
                                         log=print, strategy=VLESS_ZAPRET_STRATEGY)
        print(f"[Nexus] VLESS: zapret {'активен' if ok else 'не запустился'} ({VLESS_ZAPRET_STRATEGY})")
    except Exception as e:
        print(f"[Nexus] VLESS: zapret ошибка: {e}")
    return True

@eel.expose
def trigger_vpn(category, action):
    global trial_timeout_timer
    if action == "down":
        print(f"[Nexus] trigger_vpn: down, категория {category}, время {time.strftime('%H:%M:%S')}")
        _stop_vless()
        return "success" if stop_vpn_core() else "error"

    # Ветка VLESS: отдельная категория, TUN на весь трафик ПК, без AWG и без запрета
    if category == VLESS_CATEGORY:
        configs = get_all_configs(category)
        if not configs:
            print(f"[Nexus] Нет VLESS-конфигов в категории {category}")
            return "error"
        return "success" if _start_vless_tun(configs[0], kind="vless") else "error"

    if category == VMESS_CATEGORY:
        configs = get_all_configs(category)
        if not configs:
            print(f"[Nexus] Нет VMESS-конфигов в категории {category}")
            return "error"
        return "success" if _start_vless_tun(configs[0], kind="vmess") else "error"

    configs = get_all_configs(category)
    if not configs:
        print(f"[Nexus] Нет конфигов в категории {category}")
        return "error"

    # NexusVPN: если в категории есть VMess-ссылка, запускаем VMess (sing-box + zapret).
    # AWG-конфиги остаются для того же протокола, если VMess нет.
    vmess_cfgs = []
    for _c in configs:
        try:
            with open(_c, "r", encoding="utf-8", errors="replace") as _f:
                if _f.read().strip().startswith("vmess://"):
                    vmess_cfgs.append(_c)
        except OSError:
            pass
    if vmess_cfgs and category == "NexusVPN":
        return "success" if _start_vless_tun(vmess_cfgs[0], kind="vmess") else "error"

    settings = load_settings()
    tweaks   = settings.get("tweaks", {})

    # КОПИЯ: 3 лучших альта на протокол (settings.json -> protocol_strategies)
    DEFAULT_STRATEGIES = {
        "NexusVPN":  ["general (ALT9).bat", "general (FAKE TLS AUTO ALT3).bat", "general (ALT13).bat"],
        "CloudFlare": ["general (ALT9).bat", "general (FAKE TLS AUTO ALT3).bat", "general (ALT13).bat"],
        "TCP":       ["general (ALT9).bat", "general (FAKE TLS AUTO ALT3).bat", "general (ALT13).bat"],
    }
    strategies = (settings.get("protocol_strategies", {}) or {}).get(category) \
        or DEFAULT_STRATEGIES.get(category) or ["general (ALT9).bat"]
    TUNNEL_TRIES = 3

    cfg_path = configs[0]  # один конфиг на протокол
    name = os.path.basename(cfg_path)
    print(f"[Nexus] протокол {category}: конфиг {name}, стратегии {strategies}")

    try:
        with open(cfg_path, "r", encoding="utf-8", errors="replace") as f:
            txt = f.read()
        if not txt.strip():
            print(f"[Nexus] {name}: пустой файл")
            return "error"
        modified = apply_tweaks(txt, tweaks)
        if settings.get("split_route"):
            modified = _apply_split_route(modified)
        with open(LOCAL_BIN_CONFIG, "w", encoding="utf-8") as f:
            f.write(modified)
    except Exception as e:
        print(f"[Nexus] Ошибка чтения {name}: {e}")
        return "error"

    global _split
    try:
        if _split is not None and _split.is_running():
            _split.stop()
            print("[Nexus] split tunnel: остановлен на время установки туннеля")
    except Exception as _e:
        print(f"[Nexus] split tunnel: не удалось остановить перед туннелем: {_e}")

    # Zapret поднимаем первым и оставляем в фоне: он нужен в любом случае
    zdir = os.path.join(APP_DIR, "zapret")
    tmp_dir = os.path.join(DATA_DIR, "temp")
    zapret_strategy = None
    try:
        import zapret_fallback
        zapret_strategy = zapret_fallback.start_chain(zdir, cfg_path, tmp_dir, strategies)
        print(f"[Nexus] zapret: стратегия={zapret_strategy}")
    except Exception as _ze:
        print(f"[Nexus] zapret ошибка: {_ze}")

    # Туннель: несколько попыток. Не поднялся — подключение всё равно успешно (только zapret).
    tunnel_ok = False
    for attempt in range(1, TUNNEL_TRIES + 1):
        print(f"[Nexus] туннель, попытка {attempt}/{TUNNEL_TRIES}")
        if start_vpn_core(LOCAL_BIN_CONFIG) and _has_handshake():
            tunnel_ok = True
            break
        # сброс только службы туннеля; winws не трогаем
        stop_vpn_core(keep_zapret=True)

    if tunnel_ok:
        try:
            if _split_wanted_apps and _split is not None:
                ok, msg = _split.start(apps=_split_wanted_apps)
                print(f"[Nexus] split tunnel: перезапуск после handshake ok={ok}, msg={msg}")
        except Exception as _e:
            print(f"[Nexus] split tunnel: не удалось перезапустить после handshake: {_e}")
        print(f"[Nexus] [OK] {name}: туннель подключён, zapret активен={bool(zapret_strategy)}")
    else:
        print(f"[Nexus] туннель не поднялся за {TUNNEL_TRIES} попытки — работает только zapret ({zapret_strategy})")

    _start_trial_timer_if_needed()
    return "success" if zapret_strategy or tunnel_ok else "error"

def _start_trial_timer_if_needed():
    """Лимит 1 мин без лицензии. Срок считается по настенным часам (time.time),
    поэтому сон компьютера не сдвигает таймер. Проверка каждые 2 с."""
    global trial_timeout_timer, _limit_deadline
    lic = check_license()
    if lic.get("status") == "premium" or lic.get("status") == "trial":
        _limit_deadline = None
        return
    _limit_deadline = time.time() + FREE_LIMIT_SEC
    if trial_timeout_timer:
        trial_timeout_timer.cancel()
    trial_timeout_timer = threading.Timer(2.0, _check_limit)
    trial_timeout_timer.daemon = True
    trial_timeout_timer.start()

def _check_limit():
    global trial_timeout_timer, _limit_deadline
    if _limit_deadline is None:
        return
    if time.time() >= _limit_deadline:
        _limit_deadline = None
        enforce_trial_disconnect()
        return
    trial_timeout_timer = threading.Timer(2.0, _check_limit)
    trial_timeout_timer.daemon = True
    trial_timeout_timer.start()


# ─── РАЗДЕЛЬНОЕ ТУННЕЛИРОВАНИЕ ────────────────────────────────────
_LAUNCHER_NAMES = {"update.exe", "uninstall.exe", "unins000.exe", "setup.exe",
                   "installer.exe", "uninst.exe", "msiexec.exe", "helper.exe"}

def _real_app_exe(exe, loc, name):
    """Возвращает путь к настоящему приложению, а не к загрузчику/деинсталлятору.
    Если DisplayIcon указывает на Update.exe (как у Discord), ищем приложение рядом:
    сначала в app-* подпапках (схема Electron), затем в папке установки."""
    def ok(p):
        return bool(p) and p.lower().endswith(".exe") and os.path.basename(p).lower() not in _LAUNCHER_NAMES and os.path.isfile(p)

    if ok(exe) and not os.path.basename(os.path.dirname(exe)).lower().startswith("app-"):
        return exe
    base = loc if (loc and os.path.isdir(loc)) else (os.path.dirname(exe) if exe else "")
    if base and os.path.basename(base).lower().startswith("app-"):
        base = os.path.dirname(base)
    if not base or not os.path.isdir(base):
        return exe if ok(exe) else ""
    # Electron-схема: <base>\app-<версия>\<Name>.exe, берём самую новую версию по числам
    def _ver(d):
        try:
            return tuple(int(x) for x in d[4:].split("."))
        except ValueError:
            return ()
    try:
        for d in sorted((x for x in os.listdir(base) if x.lower().startswith("app-")), key=_ver, reverse=True):
            sub = os.path.join(base, d)
            if os.path.isdir(sub):
                for f in os.listdir(sub):
                    if f.lower().endswith(".exe") and f.lower() not in _LAUNCHER_NAMES:
                        return os.path.join(sub, f)
    except OSError:
        pass
    for f in os.listdir(base):
        if f.lower().endswith(".exe") and f.lower() not in _LAUNCHER_NAMES:
            return os.path.join(base, f)
    return ""

@eel.expose
def scan_installed_apps():
    """Сканирует установленные приложения Windows (реестр Uninstall + меню Пуск).
    Возвращает список {name, path}, отсортированный по имени."""
    found = {}
    try:
        import winreg
        roots = [
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_CURRENT_USER,  r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        ]
        for hive, sub in roots:
            try:
                key = winreg.OpenKey(hive, sub)
            except OSError:
                continue
            for i in range(winreg.QueryInfoKey(key)[0]):
                try:
                    sk = winreg.OpenKey(key, winreg.EnumKey(key, i))
                    def _val(n):
                        try: return winreg.QueryValueEx(sk, n)[0]
                        except OSError: return None
                    name = _val("DisplayName")
                    exe  = _val("DisplayIcon") or ""
                    loc  = _val("InstallLocation") or ""
                    if not name: continue
                    exe = str(exe).split(",")[0].strip('"')
                    if not exe.lower().endswith(".exe"):
                        exe = ""
                    exe = _real_app_exe(exe, loc, name)
                    if exe and os.path.isfile(exe):
                        found.setdefault(exe.lower(), {"name": str(name), "path": exe})
                except OSError:
                    continue
    except Exception as e:
        print(f"[Nexus] scan_installed_apps: ошибка реестра: {e}")

    # Запущенные сейчас приложения: их exe точен, реестр может быть устаревшим
    try:
        import psutil
        for p in psutil.process_iter(["name", "exe"]):
            exe = p.info.get("exe")
            if not exe or not exe.lower().endswith(".exe"):
                continue
            if os.path.basename(exe).lower() in _LAUNCHER_NAMES:
                continue
            if "\\windows\\" in exe.lower():
                continue
            name = os.path.splitext(os.path.basename(exe))[0]
            found.setdefault(exe.lower(), {"name": name, "path": exe})
    except Exception as e:
        print(f"[Nexus] scan_installed_apps: процессы: {e}")

    # Для одного приложения оставляем одну запись: сначала запущенную, иначе самую новую по дате
    def _mtime(p):
        try: return os.path.getmtime(p)
        except OSError: return 0
    best = {}
    for a in found.values():
        key = a["name"].lower()
        cur = best.get(key)
        if cur is None:
            best[key] = a
            continue
        if _mtime(a["path"]) > _mtime(cur["path"]):
            best[key] = a
    return sorted(best.values(), key=lambda a: a["name"].lower())

@eel.expose
def add_app_by_path(raw):
    """Проверяет путь к .exe, введённый пользователем в поиске. Возвращает {ok, name, path, message}."""
    p = str(raw or "").strip().strip('"').strip("'")
    if p.lower().startswith("file:///"):
        p = p[8:].replace("/", "\\")
    if not p.lower().endswith(".exe"):
        return {"ok": False, "message": "Нужен путь к .exe файлу"}
    p = os.path.abspath(p)
    if not os.path.isfile(p):
        return {"ok": False, "message": "Файл не найден"}
    if os.path.basename(p).lower() in _LAUNCHER_NAMES:
        return {"ok": False, "message": "Это загрузчик или деинсталлятор, выберите основной .exe приложения"}
    return {"ok": True, "name": os.path.splitext(os.path.basename(p))[0], "path": p, "message": ""}

@eel.expose
def apply_split_tunnel(enabled, app_paths):
    """Включает/выключает раздельное туннелирование. Возвращает {ok, message}."""
    global _split, _split_wanted_apps
    try:
        if _split is None:
            from split_tunnel import SplitTunnel
            _split = SplitTunnel()
        if not enabled or not app_paths:
            _split.stop()
            _split_wanted_apps = []
            return {"ok": True, "message": "off"}
        _split_wanted_apps = list(app_paths)
        ok, msg = _split.start(apps=app_paths)
        print(f"[Nexus] apply_split_tunnel: результат start() ok={ok}, msg={msg}")
        return {"ok": ok, "message": msg}
    except Exception as e:
        import traceback
        print(f"[Nexus] apply_split_tunnel: исключение: {e}\n{traceback.format_exc()}")
        return {"ok": False, "message": str(e)}

_split = None


import atexit

_shutdown_done = False

def _shutdown_vpn_if_needed():
    """Отключает VPN при выходе, если фоновый режим ВЫКЛ. Вызывается из разных мест."""
    global _shutdown_done
    if _shutdown_done:
        return
    try:
        if _split is not None:
            _split.stop()
    except Exception:
        pass
    try:
        settings = load_settings()
    except Exception:
        settings = {}
    if settings.get("background_mode"):
        print("[Nexus] Фоновый режим ВКЛ — VPN продолжает работать.")
    else:
        print("[Nexus] Приложение закрыто, фоновый режим ВЫКЛ — отключаем VPN.")
        try:
            stop_vpn_core()
        except Exception as e:
            print(f"[Nexus] Ошибка при отключении VPN: {e}")
        _shutdown_done = True

def _on_window_closed():
    """Вызывается при закрытии окна pywebview."""
    _shutdown_vpn_if_needed()
    # Форсированно завершаем процесс чтобы ничего не висело в фоне
    try:
        os._exit(0)
    except Exception:
        pass

# Страховка: отключить VPN при любом выходе процесса
atexit.register(_shutdown_vpn_if_needed)

if __name__ == "__main__":
    # Чистим зависшую службу от прошлого запуска (если приложение упало/зависло)
    try:
        print("[Nexus] Проверка остаточной службы при запуске...")
        stop_vpn_core()
    except Exception:
        pass

    eel.init(os.path.join(APP_DIR, "web"))
    start_background_sync()

    WIN_W, WIN_H = 880, 680
    PORT = 8000

    # ── Запускаем eel-сервер в отдельном потоке ──
    def _run_eel_server():
        try:
            eel.start("index.html", mode=None, host="localhost",
                      port=PORT, block=True, close_callback=lambda *a: None)
        except Exception as e:
            print(f"[Nexus] eel server error: {e}")

    threading.Thread(target=_run_eel_server, daemon=True).start()

    # Ждём пока сервер реально поднимется
    import socket as _socket
    server_ready = False
    for _ in range(80):  # до 8 секунд
        try:
            with _socket.create_connection(("localhost", PORT), timeout=0.2):
                server_ready = True
                break
        except Exception:
            time.sleep(0.1)
    print(f"[Nexus] eel сервер {'готов' if server_ready else 'НЕ поднялся'} на порту {PORT}")

    started_native = False

    # ── Пытаемся открыть НАТИВНОЕ окно через pywebview ──
    try:
        import webview

        icon_path = None
        for name in ("nexus_icon.ico", "icon.ico"):
            p = os.path.join(APP_DIR, name)
            if os.path.exists(p):
                icon_path = p
                break

        window = webview.create_window(
            "NexusVPN",
            url=f"http://localhost:{PORT}/index.html",
            width=WIN_W,
            height=WIN_H,
            resizable=True,
            background_color="#070b14",
        )
        # Вешаем обработчик закрытия окна
        window.events.closed += _on_window_closed

        if icon_path:
            _set_taskbar_icon_later(icon_path)
            try:
                webview.start(icon=icon_path)
            except TypeError:
                webview.start()
        else:
            webview.start()

        started_native = True

        # После закрытия окна pywebview — на всякий случай ещё раз проверяем
        _shutdown_vpn_if_needed()

    except ImportError:
        print("[Nexus] pywebview не установлен — откроется через браузер. "
              "Установи: pip install pywebview")
    except Exception as e:
        print(f"[Nexus] Ошибка pywebview: {e} — откроется через браузер")

    # ── Фолбэк: если pywebview недоступен, открываем через браузер ──
    if not started_native:
        import webbrowser
        opened = False
        for mode in ("chrome", "edge", "default"):
            try:
                webbrowser.open(f"http://localhost:{PORT}/index.html")
                opened = True
                break
            except Exception:
                continue
        # Держим процесс живым пока работает eel
        try:
            while True:
                eel.sleep(1.0)
        except (KeyboardInterrupt, SystemExit):
            pass
        _on_window_closed()




