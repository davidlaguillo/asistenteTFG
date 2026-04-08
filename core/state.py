# state.py
from typing import Any, Dict
from typing_extensions import NotRequired
from langchain.agents import AgentState

class EstadoLucia(AgentState):
    estado_actual: NotRequired[str]
    slots: NotRequired[Dict[str, Any]]
    modelo_activo: NotRequired[str]
