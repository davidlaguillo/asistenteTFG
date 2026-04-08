#prueba.py
from pydantic import BaseModel, Field
from typing import Dict, Optional, Union, Literal, Any
from langchain_openai import AzureChatOpenAI, ChatOpenAI
import os
from dotenv import load_dotenv 
from langchain_core.messages import SystemMessage, HumanMessage
import json

load_dotenv()


ESTADOS_VALIDOS = Literal["saludo", "registro_incidencia", "horario_traspaso", "emergencia"]
MODELOS_VALIDOS = Literal["primary", "secondary"]

class LuciaOutput(BaseModel):
    estado_actual: Literal["saludo","registro_incidencia","horario_traspaso","emergencia"] = Field(description="Siguiente estado de la conversación")
    slots: Dict[str, Any] = Field(description="Variables importantes extraidas de la conversación como el nombre del cliente y la direccion de la comunidad")
    respuesta: str = Field(description="Respuesta textual para darle al cliente")



# ======================
# MODELO PRIMARY
# ======================
llm_base_primary = AzureChatOpenAI(
    azure_endpoint=os.getenv("AZURE_OPENAI_ENDPOINT"),
    deployment_name=os.getenv("AZURE_OPENAI_DEPLOYMENT"),
    openai_api_key=os.getenv("AZURE_OPENAI_API_KEY"),
    openai_api_version=os.getenv("AZURE_OPENAI_API_VERSION"),
    temperature=0.2,
)

model = llm_base_primary.with_structured_output(LuciaOutput, method="json_mode")
""" json_model = llm_base_primary.bind(response_format={"type": "json_object"})
ai_msg = json_model.invoke(
    ""
) """

msgs = [
  SystemMessage(content=
    "Devuelve SOLO un JSON válido con estas claves exactas: "
    "estado_actual (saludo|registro_incidencia|horario_traspaso|emergencia), "
    "slots (objeto), respuesta (string). No uses otras claves."
  ),
  HumanMessage(content="Hola quiero hacerte una consulta"),
]



llm = AzureChatOpenAI(
    azure_endpoint=os.getenv("AZURE_OPENAI_ENDPOINT3"),
    deployment_name=os.getenv("AZURE_OPENAI_DEPLOYMENT3"),
    openai_api_key=os.getenv("AZURE_OPENAI_API_KEY3"),
    openai_api_version=os.getenv("AZURE_OPENAI_API_VERSION3"),
    temperature=0.0,
)

print(llm.invoke("hola"))
