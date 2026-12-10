"""
Маршруты обновлений ТОЛЬКО для NexusVPN (Windows).
Android Nexus eSIM использует /app/version и /app/download и сюда не относится.

Подключение в бэкенде (/opt/nexusesim/backend/main.py):

    from nexusvpn_updates import router as nexusvpn_router
    app.include_router(nexusvpn_router)

Файлы на сервере:
    /opt/nexusesim/nexusvpn/version.json         -- метаданные релиза
    /opt/nexusesim/nexusvpn/NexusVPN_Setup.exe   -- установщик
"""
import json
import os

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, JSONResponse

router = APIRouter(prefix="/nexusvpn", tags=["nexusvpn"])

BASE_DIR = "/opt/nexusesim/nexusvpn"
VERSION_FILE = os.path.join(BASE_DIR, "version.json")
INSTALLER_FILE = os.path.join(BASE_DIR, "NexusVPN_Setup.exe")
PUBLIC_BASE = "http://77.221.156.187:8778"


def _load_version() -> dict:
    if not os.path.exists(VERSION_FILE):
        raise HTTPException(status_code=503, detail="version.json not published")
    with open(VERSION_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


@router.get("/version")
def nexusvpn_version():
    data = _load_version()
    return JSONResponse({
        "version_code": int(data["version_code"]),
        "version_name": str(data["version_name"]),
        "changelog": str(data.get("changelog", "")),
        "download_url": f"{PUBLIC_BASE}/nexusvpn/download",
    })


@router.get("/download")
def nexusvpn_download():
    if not os.path.exists(INSTALLER_FILE):
        raise HTTPException(status_code=404, detail="installer not published")
    return FileResponse(
        INSTALLER_FILE,
        media_type="application/vnd.microsoft.portable-executable",
        filename="NexusVPN_Setup.exe",
    )

