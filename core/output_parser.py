#output_parser.py
from langchain_openai import AzureChatOpenAI
import os, json, re


llm = AzureChatOpenAI(
    azure_endpoint=os.getenv("AZURE_OPENAI_ENDPOINT3"),
    deployment_name=os.getenv("AZURE_OPENAI_DEPLOYMENT3"),
    openai_api_key=os.getenv("AZURE_OPENAI_API_KEY3"),
    openai_api_version=os.getenv("AZURE_OPENAI_API_VERSION3"),
    temperature=0.0,
)


def extraer_json(texto: str):
    """
    Extrae el primer bloque JSON válido dentro de un texto.
    Devuelve un diccionario o lanza excepción si no se encuentra JSON.
    """
    # Busca un bloque que empiece por '{' y termine por '}'
    match = re.search(r"\{[\s\S]*\}", texto)
    if not match:
        raise ValueError("No se encontró JSON en el texto.")

    json_str = match.group(0)

    try:
        return json.loads(json_str)
    except Exception as e:
        raise ValueError(f"JSON inválido: {e}")


def corregir_respuesta(
    ultimo_estado: str,
    slots_actuales: dict,
    historial,
    respuesta_invalida: str
):
    prompt = f"""
    Eres un validador de JSON para un sistema de diálogo.

    Tu tarea es REPARAR la siguiente salida defectuosa producida por otro LLM,
    que debía generar un JSON válido pero falló.

    =====================================================
    ÚLTIMO ESTADO DEL AGENTE:
    {ultimo_estado}

    SLOTS ACTUALES (información recopilada hasta ahora):
    {json.dumps(slots_actuales, ensure_ascii=False, indent=2)}

    MENSAJE DEL USUARIO:
    \"\"\"{historial}\"\"\"

    RESPUESTA FALLIDA DEL LLM PRINCIPAL:
    \"\"\"{respuesta_invalida}\"\"\"
    =====================================================

    Debes producir exclusivamente un JSON *correcto* con esta estructura:

    {{
    "estado_actual": "<estado actual>",
    "slots": {{ <diccionario de variables extraídas> }},
    "respuesta": "<respuesta textual para el usuario>"
    }}

    REQUISITOS IMPORTANTES:
    - NO añadas explicaciones ni texto fuera del JSON.
    - Si no puedes determinar un slot nuevo, déjalo vacío.
    - Si la respuesta del LLM principal tenía información útil, extráela.
    - Si el estado no es claro, mantén el ultimo_estado original en estado_actual.
    - No incluyas tool calls; eso lo decide el LLM principal.

    Sobre los slots:
    - Los slots antiguos no los modifiques y deja la última versión de los que había, a no ser que alguno deba ser cambiado en el último turno.
    - Slots debe ser un objeto JSON, sin más objetos anidados, ejemplo:
        "slots" : {{'nombre': 'Pedro', 'direccion': 'Calle libertad número 85'}}
    - Las entidades que puedes meter en slots, aparte de dejar las que ya estaban, son: nombre y direccion.

    Devuelve SOLO el JSON.
    """

    result = llm.invoke(prompt)

    return extraer_json(result.content)