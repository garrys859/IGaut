"""
Instagram DM -> Discord forwarder (FastAPI)

Flujo:
  1. Meta envia un GET al endpoint /webhook para verificarlo (handshake).
  2. Cuando alguien te escribe un DM, Meta hace un POST a /webhook.
  3. Esta app extrae remitente + texto y lo reenvia a un webhook de Discord.

Variables de entorno necesarias:
  VERIFY_TOKEN          -> una cadena secreta que tu inventas (la pones igual en Meta)
  DISCORD_WEBHOOK_URL   -> URL del webhook de tu canal de Discord
  IG_ACCESS_TOKEN       -> (opcional) token de la API de IG para resolver el username
"""

import os
import hmac
import hashlib
import logging

import httpx
from fastapi import FastAPI, Request, Response, HTTPException
from fastapi.responses import HTMLResponse

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("ig-discord")

VERIFY_TOKEN = os.environ.get("VERIFY_TOKEN", "cambia-esto")
DISCORD_WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK_URL", "")
APP_SECRET = os.environ.get("APP_SECRET", "")  # opcional: para validar firma de Meta

app = FastAPI()


@app.get("/")
def health():
    return {"status": "ok"}


# --- Politica de privacidad (requerida por Meta para el App Review) ---
@app.get("/privacy", response_class=HTMLResponse)
def privacy():
    return """
    <!doctype html><html lang="es"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Politica de privacidad</title>
    <style>body{font-family:system-ui,sans-serif;max-width:720px;margin:40px auto;
    padding:0 20px;line-height:1.6;color:#222}h1{font-size:1.6rem}h2{font-size:1.1rem;
    margin-top:1.8rem}</style></head><body>
    <h1>Politica de privacidad</h1>
    <p><strong>Ultima actualizacion:</strong> junio de 2026</p>

    <p>Esta aplicacion es una herramienta personal cuyo unico proposito es recibir
    los mensajes directos enviados a la cuenta de Instagram de su propietario y
    reenviar una notificacion (nombre de usuario del remitente y texto del mensaje)
    a un canal privado de Discord controlado por el propietario.</p>

    <h2>Datos que se procesan</h2>
    <p>La aplicacion procesa el identificador y, cuando esta disponible, el nombre de
    usuario del remitente, asi como el contenido textual de los mensajes recibidos.
    Estos datos se reenvian en tiempo real al canal de Discord del propietario.</p>

    <h2>Almacenamiento</h2>
    <p>La aplicacion no almacena los mensajes en ninguna base de datos. Los datos solo
    transitan por el servidor el tiempo necesario para reenviarlos a Discord.</p>

    <h2>Comparticion con terceros</h2>
    <p>No se venden ni comparten datos con terceros. La unica transmision es hacia el
    canal de Discord privado del propietario, mediante un webhook de Discord.</p>

    <h2>Eliminacion de datos</h2>
    <p>Como no se almacenan datos, no hay informacion que eliminar. Para dejar de
    procesar mensajes, el propietario desactiva la suscripcion al webhook en su
    cuenta de Meta for Developers.</p>

    <h2>Contacto</h2>
    <p>Para cualquier consulta sobre privacidad: garrys0000@gmail.com</p>
    </body></html>
    """


# --- 1. Verificacion del webhook (Meta hace un GET la primera vez) ---
@app.get("/webhook")
def verify(request: Request):
    params = request.query_params
    mode = params.get("hub.mode")
    token = params.get("hub.verify_token")
    challenge = params.get("hub.challenge")

    if mode == "subscribe" and token == VERIFY_TOKEN:
        log.info("Webhook verificado correctamente.")
        return Response(content=challenge, media_type="text/plain")
    raise HTTPException(status_code=403, detail="Token de verificacion invalido")


# --- 2. Recepcion de mensajes (Meta hace POST cuando llega un DM) ---
@app.post("/webhook")
async def receive(request: Request):
    raw = await request.body()

    # (Opcional pero recomendado) validar que el POST viene de Meta
    if APP_SECRET:
        signature = request.headers.get("X-Hub-Signature-256", "")
        expected = "sha256=" + hmac.new(
            APP_SECRET.encode(), raw, hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(signature, expected):
            raise HTTPException(status_code=403, detail="Firma invalida")

    data = await request.json()
    log.info("Evento recibido: %s", data)

    for entry in data.get("entry", []):
        for event in entry.get("messaging", []):
            sender_id = event.get("sender", {}).get("id")
            message = event.get("message", {})

            # Ignora los "echo" (mensajes que envias tu mismo)
            if message.get("is_echo"):
                continue

            text = message.get("text", "(sin texto / adjunto)")
            await forward_to_discord(sender_id, text)

    # Meta espera un 200 rapido, si no reintenta
    return Response(status_code=200)


async def resolve_username(sender_id: str) -> str | None:
    """Intenta obtener el username a partir del ID. Requiere IG_ACCESS_TOKEN."""
    token = os.environ.get("IG_ACCESS_TOKEN")
    if not token or not sender_id:
        return None
    url = f"https://graph.instagram.com/{sender_id}"
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(url, params={"fields": "username", "access_token": token})
            if r.status_code == 200:
                return r.json().get("username")
    except Exception as e:
        log.warning("No se pudo resolver username: %s", e)
    return None


async def forward_to_discord(sender_id: str, text: str):
    if not DISCORD_WEBHOOK_URL:
        log.error("DISCORD_WEBHOOK_URL no esta configurada.")
        return

    username = await resolve_username(sender_id)
    if username:
        quien = f"[@{username}](https://instagram.com/{username})"
    else:
        quien = f"ID `{sender_id}`"

    payload = {
        "embeds": [
            {
                "title": "Nuevo DM de Instagram",
                "description": text,
                "color": 0xE1306C,  # rosa Instagram
                "fields": [{"name": "De", "value": quien}],
            }
        ]
    }

    async with httpx.AsyncClient(timeout=10) as client:
        r = await client.post(DISCORD_WEBHOOK_URL, json=payload)
        if r.status_code >= 300:
            log.error("Discord respondio %s: %s", r.status_code, r.text)
