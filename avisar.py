#!/usr/bin/env python3
"""Avisa por Telegram de los correos nuevos del buzon UPM (IMAP, solo lectura).

No marca nada como leido: abre INBOX en modo solo lectura y pide las cabeceras
con BODY.PEEK. Guarda el ultimo UID avisado en state.json.
"""
import imaplib
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import timezone
from email import message_from_bytes
from email.header import decode_header, make_header
from email.utils import parseaddr, parsedate_to_datetime
from html import escape
from zoneinfo import ZoneInfo

HOST = os.environ.get("IMAP_HOST", "correo.alumnos.upm.es")
PORT = int(os.environ.get("IMAP_PORT", "993"))
STATE_FILE = os.environ.get("STATE_FILE", "state.json")
MAX_POR_EJECUCION = 15
TZ = ZoneInfo("Europe/Madrid")


def env(nombre):
    valor = os.environ.get(nombre, "").strip()
    if not valor:
        sys.exit(f"Falta el secreto/variable {nombre}")
    return valor


def decodificar(valor):
    try:
        return str(make_header(decode_header(valor or ""))).strip()
    except Exception:
        return (valor or "").strip()


def recortar(texto, n):
    texto = " ".join(texto.split())
    return texto if len(texto) <= n else texto[: n - 1] + "…"


def telegram(token, chat_id, texto):
    datos = urllib.parse.urlencode(
        {
            "chat_id": chat_id,
            "text": texto,
            "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        }
    ).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage", data=datos
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            if r.status != 200:
                raise RuntimeError(f"Telegram devolvio HTTP {r.status}")
    except urllib.error.HTTPError as e:  # sin la URL, que lleva el token
        raise RuntimeError(f"Telegram devolvio HTTP {e.code}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"No se pudo contactar con Telegram: {e.reason}") from None


def cargar_estado():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return None


def guardar_estado(estado):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(estado, f)


def leer_mensaje(imap, uid):
    """Devuelve (asunto, remitente, fecha_texto, visto) de un UID."""
    typ, data = imap.uid(
        "FETCH", str(uid), "(FLAGS BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])"
    )
    if typ != "OK":
        raise RuntimeError(f"No se pudo leer el UID {uid}")
    meta, cabeceras = b"", b""
    for parte in data:
        if isinstance(parte, tuple):
            meta += parte[0]
            cabeceras += parte[1]
        elif isinstance(parte, bytes):
            meta += parte
    visto = b"\\Seen" in meta
    msg = message_from_bytes(cabeceras)
    asunto = recortar(decodificar(msg.get("Subject")), 200) or "(sin asunto)"
    nombre, direccion = parseaddr(decodificar(msg.get("From")))
    remitente = recortar(f"{nombre} ({direccion})" if nombre else direccion, 120)
    try:
        fecha = parsedate_to_datetime(msg.get("Date"))
        if fecha.tzinfo is None:
            fecha = fecha.replace(tzinfo=timezone.utc)
        fecha_txt = fecha.astimezone(TZ).strftime("%d/%m %H:%M")
    except Exception:
        fecha_txt = "?"
    return asunto, remitente or "?", fecha_txt, visto


def main():
    usuario, clave = env("IMAP_USER"), env("IMAP_PASS")
    token, chat_id = env("TELEGRAM_TOKEN"), env("TELEGRAM_CHAT_ID")

    imap = imaplib.IMAP4_SSL(HOST, PORT, timeout=30)
    imap.login(usuario, clave)
    imap.select("INBOX", readonly=True)
    validez = int(imap.response("UIDVALIDITY")[1][0])
    typ, data = imap.uid("SEARCH", None, "ALL")
    uids = sorted(int(x) for x in data[0].split())
    ultimo = uids[-1] if uids else 0

    estado = cargar_estado()
    if not estado or estado.get("uidvalidity") != validez:
        guardar_estado({"uidvalidity": validez, "last_uid": ultimo})
        telegram(
            token,
            chat_id,
            "✅ <b>Avisos del correo UPM activados</b>\n"
            "A partir de ahora recibirás aquí cada correo nuevo.",
        )
        print("Primera ejecucion: estado inicial guardado.")
        imap.logout()
        return

    nuevos = [u for u in uids if u > estado["last_uid"]][:MAX_POR_EJECUCION]
    enviados = 0
    for uid in nuevos:
        asunto, remitente, fecha, visto = leer_mensaje(imap, uid)
        if not visto:
            telegram(
                token,
                chat_id,
                f"📧 <b>{escape(asunto)}</b>\nDe: {escape(remitente)}\n🕒 {fecha}",
            )
            enviados += 1
        estado["last_uid"] = uid
        guardar_estado(estado)  # avanza solo tras procesar cada correo
    imap.logout()
    print(f"Correos nuevos: {len(nuevos)}; avisos enviados: {enviados}")


if __name__ == "__main__":
    main()
