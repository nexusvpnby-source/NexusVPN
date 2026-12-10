"""
NexusVPN Config Server
Раздаёт .conf файлы по протоколам. Управление — просто кладёшь/удаляешь
файлы в папки configs/<Протокол>/ по SSH.
"""
import os
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import PlainTextResponse

# ─── НАСТРОЙКИ ──────────────────────────────────────────────
API_TOKEN = "ПОМЕНЯЙ_НА_СВОЙ_СЕКРЕТНЫЙ_ТОКЕН_123456"
CONFIGS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "configs")
ALLOWED_PROTOCOLS = {"NexusVPN", "CloudFlare", "LTE", "TCP"}

app = FastAPI(title="NexusVPN Config Server")

def _check_token(authorization: str | None):
    if authorization != f"Bearer {API_TOKEN}":
        raise HTTPException(status_code=403, detail="Invalid token")

def _safe_protocol(protocol: str) -> str:
    if protocol not in ALLOWED_PROTOCOLS:
        raise HTTPException(status_code=404, detail="Unknown protocol")
    return protocol

@app.get("/health")
def health():
    return {"status": "ok"}

@app.get("/configs/{protocol}")
def list_configs(protocol: str, authorization: str = Header(None)):
    """Список имён конфигов для протокола."""
    _check_token(authorization)
    proto = _safe_protocol(protocol)
    folder = os.path.join(CONFIGS_DIR, proto)
    if not os.path.isdir(folder):
        return {"configs": []}
    files = [f for f in os.listdir(folder) if f.endswith(".conf")]
    return {"configs": files}

@app.get("/configs/{protocol}/{filename}", response_class=PlainTextResponse)
def get_config(protocol: str, filename: str, authorization: str = Header(None)):
    """Содержимое конкретного конфига."""
    _check_token(authorization)
    proto = _safe_protocol(protocol)
    # защита от выхода за пределы папки
    if "/" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail="Bad filename")
    path = os.path.join(CONFIGS_DIR, proto, filename)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Config not found")
    with open(path, "r", encoding="utf-8") as f:
        return f.read()
