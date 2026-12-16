#!/usr/bin/env python3
"""Avisa por Telegram de los correos nuevos del buzon UPM (IMAP, solo lectura).

No marca nada como leido: abre INBOX en modo solo lectura y pide las cabeceras
con BODY.PEEK. Guarda el ultimo UID avisado en state.json.

Si BORRAR_AL_LEER no es "0", borra de Telegram el aviso de cada correo cuando
se lee (o desaparece de INBOX). Telegram solo permite borrar mensajes de menos
de 48 horas, asi que a las 47 h se deja de seguir el aviso.
"""
import imaplib
import json
import os
import re
import socket
import ssl
import sys
import time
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
BORRAR_AL_LEER = os.environ.get("BORRAR_AL_LEER", "1") != "0"
MAX_PENDIENTES = 100
EDAD_MAX_BORRADO = 47 * 3600
# Caidas de red/IMAP (el servidor de la UPM no responde a ratos). No pierden
# correos: el estado no avanza y la siguiente comprobacion los recupera.
ERRORES_DE_RED = (
    TimeoutError,
    ConnectionError,
    EOFError,
    socket.gaierror,
    socket.herror,
    ssl.SSLError,
    imaplib.IMAP4.abort,
)
# Solo se falla "de verdad" (y GitHub avisa por correo) si la caida dura
# varias ejecuciones seguidas (~4,5 min cada una).
MAX_CAIDAS_SEGUIDAS = 3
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


def _llamar_telegram(token, metodo, parametros):
    datos = urllib.parse.urlencode(parametros).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{metodo}", data=datos
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            cuerpo = json.load(r)
            if r.status != 200 or not cuerpo.get("ok"):
                raise RuntimeError(f"Telegram devolvio HTTP {r.status}")
            return cuerpo.get("result")
    except urllib.error.HTTPError as e:  # sin la URL, que lleva el token
        raise RuntimeError(f"Telegram devolvio HTTP {e.code}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"No se pudo contactar con Telegram: {e.reason}") from None


def telegram(token, chat_id, texto):
    """Envia un mensaje y devuelve su message_id."""
    resultado = _llamar_telegram(
        token,
        "sendMessage",
        {
            "chat_id": chat_id,
            "text": texto,
            "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        },
    )
    return resultado["message_id"]


def borrar_aviso(token, chat_id, message_id):
    """True si el aviso ya no existe (borrado o imposible de borrar)."""
    try:
        _llamar_telegram(
            token, "deleteMessage", {"chat_id": chat_id, "message_id": message_id}
        )
        return True
    except RuntimeError as e:
        if "HTTP 400" in str(e):  # ya borrado o demasiado antiguo
            return True
        print(f"No se pudo borrar el aviso {message_id}: {e}")
        return False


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


def limpiar_leidos(imap, token, chat_id, estado):
    """Borra de Telegram los avisos de correos ya leidos o desaparecidos."""
    pendientes = estado.get("pendientes", {})
    if not pendientes:
        return 0
    typ, data = imap.uid("FETCH", ",".join(pendientes), "(FLAGS)")
    if typ != "OK":
        return 0  # sin datos fiables no se borra nada
    leido = {}
    for parte in data:
        texto = parte[0] if isinstance(parte, tuple) else parte
        if isinstance(texto, bytes):
            m = re.search(rb"UID (\d+)", texto)
            if m:
                leido[m.group(1).decode()] = b"\\Seen" in texto
    ahora = time.time()
    borrados = 0
    for uid, aviso in list(pendientes.items()):
        caducado = ahora - aviso["t"] > EDAD_MAX_BORRADO
        if caducado:
            del pendientes[uid]  # ya no se puede borrar: se deja de seguir
        elif leido.get(uid, True):  # leido, o movido/borrado de INBOX
            if borrar_aviso(token, chat_id, aviso["m"]):
                del pendientes[uid]
                borrados += 1
    return borrados


def conectar(usuario, clave, intentos=4):
    """Conecta por IMAP; reintenta los fallos de red (p. ej. DNS) del runner."""
    for n in range(1, intentos + 1):
        try:
            imap = imaplib.IMAP4_SSL(HOST, PORT, timeout=30)
            imap.login(usuario, clave)
            return imap
        except (OSError, imaplib.IMAP4.abort) as e:  # no reintenta contrasena mala
            if n == intentos:
                raise
            print(f"Conexion IMAP fallida ({type(e).__name__}); reintento {n}/{intentos - 1}")
            time.sleep(5 * n)


def revisar():
    usuario, clave = env("IMAP_USER"), env("IMAP_PASS")
    token, chat_id = env("TELEGRAM_TOKEN"), env("TELEGRAM_CHAT_ID")

    imap = conectar(usuario, clave)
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

    pendientes = estado.setdefault("pendientes", {})
    borrados = 0
    if BORRAR_AL_LEER:
        borrados = limpiar_leidos(imap, token, chat_id, estado)
        guardar_estado(estado)

    nuevos = [u for u in uids if u > estado["last_uid"]][:MAX_POR_EJECUCION]
    enviados = 0
    for uid in nuevos:
        asunto, remitente, fecha, visto = leer_mensaje(imap, uid)
        if not visto:
            id_aviso = telegram(
                token,
                chat_id,
                f"📧 <b>{escape(asunto)}</b>\nDe: {escape(remitente)}\n🕒 {fecha}",
            )
            enviados += 1
            if BORRAR_AL_LEER:
                pendientes[str(uid)] = {"m": id_aviso, "t": time.time()}
                for viejo in sorted(pendientes, key=int)[:-MAX_PENDIENTES]:
                    del pendientes[viejo]
        estado["last_uid"] = uid
        guardar_estado(estado)  # avanza solo tras procesar cada correo
    imap.logout()
    print(f"Correos nuevos: {len(nuevos)}; avisos enviados: {enviados}; avisos borrados: {borrados}")



def _contar_caidas(suma):
    """Cuenta las ejecuciones seguidas que acaban por una caida de red.

    suma=0 pone el contador a cero; suma=1 lo incrementa. Devuelve el valor.
    Si todavia no hay estado, no lo crea (lo hace revisar() al conectar).
    """
    estado = cargar_estado()
    if not isinstance(estado, dict):
        return suma
    previo = estado.get("caidas_red", 0)
    nuevo = previo + 1 if suma else 0
    if nuevo != previo:
        estado["caidas_red"] = nuevo
        guardar_estado(estado)
    return nuevo


def main():
    """Una comprobacion, o varias seguidas si DURACION_SEG > 0.

    Con DURACION_SEG (p. ej. 270) una sola ejecucion de GitHub Actions
    comprueba el buzon cada INTERVALO_SEG segundos (60 por defecto), lo que
    da avisos casi inmediatos con pocas ejecuciones.
    """
    duracion = int(os.environ.get("DURACION_SEG", "0") or 0)
    intervalo = int(os.environ.get("INTERVALO_SEG", "60") or 60)
    fin = time.time() + duracion
    error = None
    while True:
        try:
            revisar()
            error = None
        except Exception as e:  # un fallo puntual no corta el bucle
            error = e
            print(f"Fallo en la comprobacion: {type(e).__name__}: {e}")
        if time.time() + intervalo >= fin:
            break
        time.sleep(intervalo)
    if error is None:
        _contar_caidas(0)
    elif isinstance(error, ERRORES_DE_RED):
        seguidas = _contar_caidas(1)
        if seguidas >= MAX_CAIDAS_SEGUIDAS:
            raise error
        # Sin salir con error: GitHub no manda un correo por cada caida puntual.
        print(
            f"::warning::IMAP/red no disponible ({type(error).__name__}); "
            f"ejecucion {seguidas}/{MAX_CAIDAS_SEGUIDAS - 1} con caida, se reintenta en la siguiente"
        )
    else:
        raise error


if __name__ == "__main__":
    main()
