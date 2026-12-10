"""
NexusVPN — Модуль проверки лицензий (встраивается в приложение)
"""
import os, json, base64, hashlib, platform, subprocess, uuid
from datetime import datetime, date, timedelta
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.backends import default_backend
from cryptography.exceptions import InvalidSignature

import sys as _sys
if getattr(_sys, 'frozen', False):
    _exe_dir  = os.path.dirname(_sys.executable)
    _internal = os.path.join(_exe_dir, '_internal')
    _APP_DIR  = _internal if os.path.exists(_internal) else _exe_dir
else:
    _APP_DIR  = os.path.dirname(os.path.abspath(__file__))

# Лицензию и триал храним в AppData — эта папка НЕ удаляется при переустановке
# приложения, поэтому подписка сохраняется после обновления.
_APPDATA = os.environ.get("APPDATA") or os.path.expanduser("~")
_DATA_DIR = os.path.join(_APPDATA, "NexusVPN")
try:
    os.makedirs(_DATA_DIR, exist_ok=True)
except Exception:
    _DATA_DIR = _APP_DIR  # запасной вариант

# Публичный ключ зашит в код, но путь оставляем на случай fallback
PUB_KEY_FILE  = os.path.join(_APP_DIR,  "nexus_public.pem")
LICENSE_FILE  = os.path.join(_DATA_DIR, "nexus_license.dat")
TRIAL_FILE    = os.path.join(_DATA_DIR, "nexus_trial.dat")

# ─── Hardware ID ───────────────────────────────────────────────────
def get_machine_guid() -> str | None:
    """MachineGuid из реестра (HKLM, чтение без прав администратора).
    Не зависит от wmic (он отсутствует в новых Windows) и от сетевых адаптеров."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\Cryptography",
                            0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
            val, _ = winreg.QueryValueEx(k, "MachineGuid")
            return str(val).strip() or None
    except Exception:
        return None

def get_hwid() -> str:
    """Стабильный ID устройства: MachineGuid, а при его отсутствии — старая схема."""
    guid = get_machine_guid()
    if guid:
        return hashlib.sha256(("mg|" + guid).encode()).hexdigest()[:32]
    return get_legacy_hwid()

def _device_ids() -> set:
    """Все допустимые ID этого устройства (новый и старый), для совместимости."""
    ids = {get_hwid()}
    try:
        ids.add(get_legacy_hwid())
    except Exception:
        pass
    return ids

def get_legacy_hwid() -> str:
    """Старая схема (wmic + диск + MAC). Нужна только для совместимости со старыми привязками."""
    parts = []
    try:
        # UUID материнской платы
        r = subprocess.run(
            ["wmic", "csproduct", "get", "UUID"],
            capture_output=True, text=True, creationflags=0x08000000
        )
        parts.append(r.stdout.strip().split()[-1])
    except Exception:
        pass
    try:
        # Серийник диска C
        r = subprocess.run(
            ["wmic", "diskdrive", "get", "SerialNumber"],
            capture_output=True, text=True, creationflags=0x08000000
        )
        lines = [l.strip() for l in r.stdout.strip().splitlines() if l.strip() and l.strip() != "SerialNumber"]
        if lines: parts.append(lines[0])
    except Exception:
        pass
    try:
        # MAC-адрес
        parts.append(str(uuid.getnode()))
    except Exception:
        pass
    raw = "|".join(parts) or "fallback"
    return hashlib.sha256(raw.encode()).hexdigest()[:32]

# ─── Публичный ключ зашит в код (нельзя подменить без перекомпиляции)
_EMBEDDED_PUBLIC_KEY = b"""-----BEGIN PUBLIC KEY-----
MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAELt0fM8FB84/M4SHLAPNOOJcRRvDR
nFvMfZX6+yjKktxdLsEqP0SbhtnM1fG+Cemyy2gejBZPotH/sUgzUC8xmQ==
-----END PUBLIC KEY-----"""

def load_public_key():
    """Загружает публичный ключ из зашитой в код константы."""
    try:
        return serialization.load_pem_public_key(_EMBEDDED_PUBLIC_KEY)
    except Exception:
        return None

# ─── Проверка подписи токена ───────────────────────────────────────
def verify_token(token: str) -> dict | None:
    """Проверяет токен. Возвращает payload или None если невалидный."""
    try:
        pub = load_public_key()
        if not pub: return None
        raw_b64, sig_b64 = token.strip().split(".")
        raw = base64.urlsafe_b64decode(raw_b64 + "==")
        sig = base64.urlsafe_b64decode(sig_b64 + "==")
        pub.verify(sig, raw, ec.ECDSA(hashes.SHA256()))
        return json.loads(raw)
    except (InvalidSignature, Exception):
        return None

# ─── Работа с лицензионным файлом (+ дубль в реестре) ─────────────
def _save_license(data: dict):
    raw = json.dumps(data, separators=(',', ':'))
    # Пишем в файл (AppData)
    try:
        with open(LICENSE_FILE, "wb") as f:
            f.write(raw.encode())
    except Exception:
        pass
    # Дублируем в реестр — переживёт даже удаление AppData
    try:
        _reg_write_key(REG_LIC, raw)
    except Exception:
        pass

def _load_license() -> dict | None:
    # Сначала пробуем файл
    if os.path.exists(LICENSE_FILE):
        try:
            with open(LICENSE_FILE, "rb") as f:
                return json.loads(f.read())
        except Exception:
            pass
    # Файла нет (например, после переустановки) — берём из реестра
    try:
        raw = _reg_read_key(REG_LIC)
        if raw:
            data = json.loads(raw)
            # Восстанавливаем файл обратно
            try:
                with open(LICENSE_FILE, "wb") as f:
                    f.write(raw.encode())
            except Exception:
                pass
            return data
    except Exception:
        pass
    return None


# --- РЕЕСТР (защита триала и лицензии от переустановки) ---
import winreg as _winreg

REG_PATH = "SOFTWARE\\NexusVPN"
REG_KEY  = "TrialData"
REG_LIC  = "LicenseData"

def _reg_read_key(key_name):
    """Читает произвольный ключ из реестра (HKLM, fallback HKCU)."""
    for root in (_winreg.HKEY_LOCAL_MACHINE, _winreg.HKEY_CURRENT_USER):
        try:
            key = _winreg.OpenKey(root, REG_PATH)
            val, _ = _winreg.QueryValueEx(key, key_name)
            _winreg.CloseKey(key)
            if val:
                return val
        except Exception:
            continue
    return None

def _reg_write_key(key_name, value):
    """Пишет ключ в реестр. Пробует HKLM (нужен админ), потом HKCU."""
    for root in (_winreg.HKEY_LOCAL_MACHINE, _winreg.HKEY_CURRENT_USER):
        try:
            key = _winreg.CreateKeyEx(root, REG_PATH, 0, _winreg.KEY_SET_VALUE)
            _winreg.SetValueEx(key, key_name, 0, _winreg.REG_SZ, value)
            _winreg.CloseKey(key)
            return True
        except Exception:
            continue
    return False

def _reg_read():
    return _reg_read_key(REG_KEY)

def _reg_write(value):
    _reg_write_key(REG_KEY, value)

def _parse_trial(raw):
    try:
        data = json.loads(raw)
        if data.get("hwid") not in _device_ids():
            return None
        return data
    except Exception:
        return None

# --- ТРИАЛ ---
def get_trial_status():
    hwid = get_hwid()

    # Читаем из файла и реестра
    data = None
    raw_file = None
    raw_reg  = _reg_read()

    if os.path.exists(TRIAL_FILE):
        try:
            with open(TRIAL_FILE, "r", encoding="utf-8") as f:
                raw_file = f.read()
        except Exception:
            pass

    # Пробуем распарсить с проверкой HWID
    if raw_file:
        data = _parse_trial(raw_file)
    if not data and raw_reg:
        data = _parse_trial(raw_reg)

    if data is None:
        # Если что-то есть но HWID не совпадает — expired (триал уже был)
        if raw_file or raw_reg:
            return {"active": False, "expired": True}
        return {"active": False, "never_started": True}

    end = _trial_end(data)
    now = datetime.now()
    if now < end:
        secs = int((end - now).total_seconds())
        hours_left = (secs + 3599) // 3600
        return {"active": True, "hours_left": hours_left,
                "expires_at": end.isoformat(timespec="seconds"), "expires": str(end.date())}
    return {"active": False, "expired": True}

def _trial_end(data):
    """Конец триала. Новый формат — expires_at (точное время), старый — только дата expires."""
    if data.get("expires_at"):
        return datetime.fromisoformat(data["expires_at"])
    from datetime import time as _t
    return datetime.combine(date.fromisoformat(data["expires"]), _t.max)

def start_trial():
    """Активирует триал если ещё не активировался на этом железе."""
    status = get_trial_status()
    if not status.get("never_started"):
        return status

    hwid    = get_hwid()
    end     = datetime.now() + timedelta(hours=24)
    data    = {"hwid": hwid, "started": datetime.now().isoformat(timespec="seconds"),
               "expires_at": end.isoformat(timespec="seconds"), "expires": str(end.date())}
    raw     = json.dumps(data, separators=(",", ":"))

    # Сохраняем в файл И реестр
    with open(TRIAL_FILE, "w", encoding="utf-8") as f:
        f.write(raw)
    _reg_write(raw)

    return {"active": True, "hours_left": 24, "expires": str(end.date())}


# ─── АКТИВАЦИЯ КЛЮЧА ──────────────────────────────────────────────
def activate_key(token: str) -> dict:
    """
    Активирует ключ. Возвращает:
      {"ok": True,  "plan": "1 месяц", "expires": "2026-08-04", "platform": "pc"}
      {"ok": False, "error": "invalid"}         — невалидный токен
      {"ok": False, "error": "expired"}         — срок истёк
      {"ok": False, "error": "wrong_platform"}  — не та платформа (pc/mobile)
      {"ok": False, "error": "already_used"}    — ключ уже активирован на другом устройстве
    """
    payload = verify_token(token)
    if not payload:
        return {"ok": False, "error": "invalid"}

    expires = date.fromisoformat(payload["expires"])
    if expires < date.today():
        return {"ok": False, "error": "expired"}

    platform_ok = payload.get("platform") in ("pc", "both")
    if not platform_ok:
        return {"ok": False, "error": "wrong_platform"}

    hwid = get_hwid()

    # Проверяем — не был ли ключ уже активирован на ДРУГОМ устройстве
    existing = _load_license()
    if existing and existing.get("token_id") == payload.get("id"):
        if existing.get("hwid") not in _device_ids():
            return {"ok": False, "error": "already_used"}
        # Тот же компьютер (новый или старый HWID) — лицензия сохраняется, переносим на новый ID
        existing["hwid"] = hwid
        _save_license(existing)
        return {
            "ok":      True,
            "plan":    existing["plan"],
            "expires": existing["expires"],
            "platform": existing["platform"],
        }

    # Сохраняем лицензию
    lic = {
        "token_id": payload["id"],
        "hwid":     hwid,
        "plan":     payload["plan"],
        "expires":  payload["expires"],
        "platform": payload["platform"],
        "activated": date.today().isoformat(),
    }
    _save_license(lic)
    return {"ok": True, "plan": payload["plan"], "expires": payload["expires"], "platform": payload["platform"]}

# ─── ПРОВЕРКА ТЕКУЩЕЙ ЛИЦЕНЗИИ ────────────────────────────────────
def check_license() -> dict:
    """
    Проверяет активна ли лицензия прямо сейчас.
    Возвращает:
      {"status": "premium", "plan": "1 месяц", "expires": "2026-08-04", "days_left": 28}
      {"status": "trial",   "days_left": 1, "expires": "2026-07-06"}
      {"status": "expired"}
      {"status": "none"}
    """
    hwid = get_hwid()

    # Сначала проверяем платную лицензию (принимаем и новый, и старый HWID этого ПК)
    lic = _load_license()
    if lic and lic.get("hwid") in _device_ids():
        if lic.get("hwid") != hwid:
            lic["hwid"] = hwid          # миграция на новый стабильный ID
            _save_license(lic)
        expires    = date.fromisoformat(lic["expires"])
        days_left  = (expires - date.today()).days
        if days_left >= 0:
            return {
                "status":    "premium",
                "plan":      lic["plan"],
                "expires":   lic["expires"],
                "days_left": days_left,
            }

    # Потом — триал
    trial = get_trial_status()
    if trial.get("active"):
        return {"status": "trial", "hours_left": trial["hours_left"], "expires": trial["expires"]}
    if trial.get("never_started"):
        return {"status": "none"}

    return {"status": "expired"}
