# tools.py
import os
from langchain.tools import tool
from langchain.messages import ToolMessage
import json
from datetime import datetime
from zoneinfo import ZoneInfo
import requests
from langgraph.config import get_stream_writer
import time
import random
import logging
import contextvars


log = logging.getLogger("DeepgramARI-RT")

# ====== CONFIG desde .env (antes hardcodeados) ======
WEBHOOK_CHECK_HORA = os.getenv("WEBHOOK_CHECK_HORA", "https://flows.secretia.es/webhook/checkhour_and_commoner_vital")
WEBHOOK_COMPROBAR_COMUNIDAD = os.getenv("WEBHOOK_COMPROBAR_COMUNIDAD", "https://flows.secretia.es/webhook/get-communities-call_vital")
WEBHOOK_CHECK_TRASPASO = os.getenv("WEBHOOK_CHECK_TRASPASO", "https://flows.secretia.es/webhook/resis3")
WEBHOOK_CHECK_TRASPASO_EMERGENCIA = os.getenv("WEBHOOK_CHECK_TRASPASO_EMERGENCIA", "https://flows.secretia.es/webhook/emerg3")
SERVICE_DID = os.getenv("SERVICE_DID", "+34843721452")

_backend_var: contextvars.ContextVar[object | None] = contextvars.ContextVar("llamadas_backend", default=None)

def get_backend_llamadas():
    """Devuelve el backend (CallSession) asociado al contexto actual, o None."""
    return _backend_var.get()

def configurar_backend_llamadas(backend):
    """
    Registra un backend de llamadas.

    El backend debe tener, al menos:
      - colgar() : colgar la llamada (salir del bucle principal)
      - handle_transfer(num: str) : gestionar traspaso real
    """
    return _backend_var.set(backend)

def reset_backend_llamadas(token):
    """Restaura el backend anterior del contexto."""
    _backend_var.reset(token)

def _get_call_ctx():
    backend = _backend_var.get()
    if backend is None:
        return {"call_id": None, "from_number": None, "to_number": None}
    return {
        "call_id": getattr(backend, "conversation_id", None),
        "from_number": getattr(backend, "caller", None),
        "to_number": getattr(backend, "called", None),
    }

def _normalize_tool_phone(tel: str | None) -> str:
    value = (tel or "").strip()
    if not value:
        return ""
    if value.startswith("+34"):
        return value[3:]
    if value.startswith("0034"):
        return value[4:]
    if value.startswith("00"):
        return value[2:]
    if value.startswith("+"):
        return value[1:]
    return value

@tool
def check_hora():
    """Obtiene la hora actual para saber que saludo utilizar."""

    url = WEBHOOK_CHECK_HORA

    ctx = _get_call_ctx()

    call_id = ctx["call_id"] or 0
    from_number = _normalize_tool_phone(ctx["from_number"]) or "unknown"
    to_number = _normalize_tool_phone(ctx["to_number"] or SERVICE_DID) or SERVICE_DID

    payload = {
        "call": {
            "call_id": call_id,
            "to_number": to_number,
            "from_number": from_number,
        }
    }

    log.info(
        "[TOOL][check_hora] call_id=%s from=%s to=%s",
        call_id,
        from_number,
        to_number,
    )

    MAX_INTENTOS = 3
    last_err = None

    for intento in range(1, MAX_INTENTOS + 1):
        try:
            resp = requests.post(
                url,
                json=payload,
                timeout=8,
            )

            # Si n8n devuelve 500/502 etc.
            resp.raise_for_status()

            text = (resp.text or "").strip()
            if not text:
                raise ValueError(f"Respuesta vacía (HTTP {resp.status_code})")

            # Intentar parsear JSON
            try:
                data = resp.json()
            except ValueError:
                snippet = text[:200].replace("\n", " ")
                last_err = f"Respuesta no-JSON (HTTP {resp.status_code}): {snippet}"
                raise ValueError(last_err)

            # Validación mínima de formato
            if not isinstance(data, dict):
                last_err = f"Formato inesperado (no dict): {type(data).__name__}"
                raise ValueError(last_err)

            # OK
            return data

        except (requests.RequestException, ValueError) as e:
            last_err = str(e)

            # Si aún quedan intentos, espera un poco (backoff simple con jitter)
            if intento < MAX_INTENTOS:
                base = 0.5 * (2 ** (intento - 1))  # 0.5s, 1s
                time.sleep(base + random.uniform(0, 0.2))
                continue

            #  tras 3 intentos devolver algo “consumible” por el agente
            return {
                "ok": False,
                "disponible": None,
                "telefono": None,
                "fallback_text": f"No he podido comprobar si es posible el traspaso ahora mismo.",
                "error": last_err
            }


@tool
def comprobar_comunidad(comunidad : str =" "):
    """
    Devuelve las comunidades de la organización que comparten al menos una palabra con la "comunidad" de entrada.
    """

    url = WEBHOOK_COMPROBAR_COMUNIDAD

    ctx = _get_call_ctx()

    call_id = ctx["call_id"] or 0
    from_number = _normalize_tool_phone(ctx["from_number"]) or "unknown"
    to_number = _normalize_tool_phone(ctx["to_number"] or SERVICE_DID) or SERVICE_DID

    payload = {
        "call": {
            "call_id": call_id,
            "to_number": to_number,
            "from_number": from_number,
        },
        "direccion_comunidad": comunidad,
        
    }

    MAX_INTENTOS = 3
    last_err = None

    for intento in range(1, MAX_INTENTOS + 1):
        try:
            resp = requests.post(
                url,
                json=payload,
                timeout=8,
            )

            # Si n8n devuelve 500/502 etc.
            resp.raise_for_status()

            text = (resp.text or "").strip()
            if not text:
                raise ValueError(f"Respuesta vacía (HTTP {resp.status_code})")

            # Intentar parsear JSON
            try:
                data = resp.json()
            except ValueError:
                snippet = text[:200].replace("\n", " ")
                last_err = f"Respuesta no-JSON (HTTP {resp.status_code}): {snippet}"
                raise ValueError(last_err)

            # Validación mínima de formato
            if not isinstance(data, dict):
                last_err = f"Formato inesperado (no dict): {type(data).__name__}"
                raise ValueError(last_err)

            # OK
            return data

        except (requests.RequestException, ValueError) as e:
            last_err = str(e)

            # Si aún quedan intentos, espera un poco (backoff simple con jitter)
            if intento < MAX_INTENTOS:
                base = 0.5 * (2 ** (intento - 1))  # 0.5s, 1s
                time.sleep(base + random.uniform(0, 0.2))
                continue

            #  tras 3 intentos devolver algo “consumible” por el agente
            return {
                "ok": False,
                "disponible": None,
                "telefono": None,
                "fallback_text": f"No he podido comprobar si es posible el traspaso ahora mismo.",
                "error": last_err
            }

#Función obteneraux en Retell
@tool
def check_traspaso(nombre=""):
    """Consulta si se puede transferir la llamada y devuelve el resultado de disponibilidad."""
    #writer = get_stream_writer()
    #writer({"intermedias": "Voy a intentar traspasar la llamada."})
    url = WEBHOOK_CHECK_TRASPASO

    ctx = _get_call_ctx()

    call_id = ctx["call_id"] or 0
    from_number = _normalize_tool_phone(ctx["from_number"]) or "unknown"
    to_number = _normalize_tool_phone(ctx["to_number"] or SERVICE_DID) or SERVICE_DID

    payload = {
        "call": {
            "call_id": call_id,
            "to_number": to_number,
            "from_number": from_number,
            "persona_a_traspasar": nombre,
        }
    }

    """ try:
        resp = requests.post(url, json=payload, timeout=8)
        resp.raise_for_status()
    except requests.RequestException as e:
        # Mensaje ya listo para que el modelo lo pueda incluir en la respuesta
        return f"No he podido consultar el horario en este momento ({e})."

    data = resp.json() """

    MAX_INTENTOS = 3
    last_err = None

    for intento in range(1, MAX_INTENTOS + 1):
        try:
            log.info(f"[check_traspaso] Intento {intento} - Payload: {json.dumps(payload)}, URL: {url}")
            resp = requests.post(
                url,
                json=payload,
                timeout=8,
            )

            # Si n8n devuelve 500/502 etc.
            resp.raise_for_status()

            text = (resp.text or "").strip()
            if not text:
                raise ValueError(f"Respuesta vacía (HTTP {resp.status_code})")

            # Intentar parsear JSON
            try:
                data = resp.json()
            except ValueError:
                snippet = text[:200].replace("\n", " ")
                last_err = f"Respuesta no-JSON (HTTP {resp.status_code}): {snippet}"
                raise ValueError(last_err)

            # Validación mínima de formato
            if not isinstance(data, dict):
                last_err = f"Formato inesperado (no dict): {type(data).__name__}"
                raise ValueError(last_err)

            # OK
            return data

        except (requests.RequestException, ValueError) as e:
            last_err = str(e)

            # Si aún quedan intentos, espera un poco (backoff simple con jitter)
            if intento < MAX_INTENTOS:
                base = 0.5 * (2 ** (intento - 1))  # 0.5s, 1s
                time.sleep(base + random.uniform(0, 0.2))
                continue

            #  tras 3 intentos devolver algo “consumible” por el agente
            return {
                "ok": False,
                "disponible": None,
                "telefono": None,
                "fallback_text": f"No he podido comprobar si es posible el traspaso ahora mismo.",
                "error": last_err
            }



#Función obtenerbool en Retell
@tool
def check_traspaso_emergencia():
    """Comprueba si la línea de emergencias está disponible y devuelve si se puede transferir y el teléfono."""
    #writer = get_stream_writer()
    #writer({"intermedia": "Voy a intentar traspasar la llamada."})
    url = WEBHOOK_CHECK_TRASPASO_EMERGENCIA

    ctx = _get_call_ctx()

    call_id = ctx["call_id"] or 0
    from_number = _normalize_tool_phone(ctx["from_number"]) or "unknown"
    to_number = _normalize_tool_phone(ctx["to_number"] or SERVICE_DID) or SERVICE_DID

    payload = {
        "call": {
            "call_id": call_id,
            "to_number": to_number,
            "from_number": from_number,
        }
    }

    MAX_INTENTOS = 3
    last_err = None

    for intento in range(1, MAX_INTENTOS + 1):
        try:
            resp = requests.post(
                url,
                json=payload,
                timeout=8,
            )

            # Si n8n devuelve 500/502/etc.
            resp.raise_for_status()

            text = (resp.text or "").strip()
            if not text:
                raise ValueError(f"Respuesta vacía (HTTP {resp.status_code})")

            # Intentar parsear JSON
            try:
                data = resp.json()
            except ValueError:
                snippet = text[:200].replace("\n", " ")
                last_err = f"Respuesta no-JSON (HTTP {resp.status_code}): {snippet}"
                raise ValueError(last_err)

            # Validación mínima de formato
            if not isinstance(data, dict):
                last_err = f"Formato inesperado (no dict): {type(data).__name__}"
                raise ValueError(last_err)

            # OK
            return data

        except (requests.RequestException, ValueError) as e:
            last_err = str(e)

            # Reintentos con backoff exponencial + jitter
            if intento < MAX_INTENTOS:
                base = 0.5 * (2 ** (intento - 1))  # 0.5s, 1s
                time.sleep(base + random.uniform(0, 0.2))
                continue

            # Fallback estructurado para el agente
            return {
                "ok": False,
                "disponible": None,
                "telefono": None,
                "fallback_text": "No he podido comprobar si es posible el traspaso de emergencia ahora mismo.",
                "error": last_err,
            }


#Simulación
@tool
def traspasar_llamada(num):
    """Efectúa el traspaso de la llamada al número 'num' y devuelve un mensaje informativo."""
    #print(f" Simulando traspaso de llamada al {num}...")

    # Si estamos en entorno con PBX y hay backend registrado → transferir de verdad
    backend = _backend_var.get()
    if backend is not None and hasattr(backend, "handle_transfer"):
        try:
            backend.handle_transfer(num)
        except Exception as e:
            #print(f"[TOOL] Error en handle_transfer: {e}")
            None

    return { "respuesta" : f"Voy a intentar traspasar la llamada a {num}"}

#Simulación
@tool
def colgar_llamada():
    """Finaliza la conversación colgando la llamada cuando el usuario no tiene intención de seguir hablando."""
    writer = get_stream_writer()
    writer({"intermedias": "Hasta luego."})
    #print(" Simulando colgado de llamada (fin de conversación).")

    backend = _backend_var.get()
    if backend is not None and hasattr(backend, "colgar"):
        try:
            backend.colgar()
        except Exception as e:
            #print(f"[TOOL] Error en hangup backend: {e}")
            None

    return { "respuesta" : "<Mensaje natural para acabar con la llamada>" }


TOOLS = [traspasar_llamada, colgar_llamada, check_traspaso, check_hora, check_traspaso_emergencia, comprobar_comunidad]

TOOLS_BY_NAME = {t.name: t for t in TOOLS}
