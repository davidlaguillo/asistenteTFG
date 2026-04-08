# core/agent_model.py
from typing import Any, Dict, Literal, Optional

import os
from dotenv import load_dotenv
from langchain.agents import AgentState
from langchain_openai import AzureChatOpenAI, ChatOpenAI
from pydantic import BaseModel, Field
from typing_extensions import NotRequired

from common.llm_cost import LLMUsageCostCallback


load_dotenv()

S_ESTADOS_VALIDOS = Literal["saludo", "conversacion"]
PROCEDURES_VALIDAS = Literal[
    "none",
    "ticket_create",
    "ticket_lookup",
    "org_info",
    "transfer_normal",
    "transfer_emergency",
]
SMALL_MODOS_VALIDOS = Literal["final", "connector", "hangup"]
MODELOS_VALIDOS = Literal["primary", "secondary"]

cb = [LLMUsageCostCallback()]


class LuciaOutput(BaseModel):
    estado_actual: Literal["saludo", "conversacion"] = Field(
        description="estado persistente del small agent"
    )
    slots: Dict[str, Any] = Field(
        default_factory=dict,
        description="variables de control extraidas durante la conversacion",
    )
    respuesta: str = Field(description="respuesta textual natural a dar al usuario")


class LuciaState(AgentState):
    estado_actual: NotRequired[str]
    s_state: NotRequired[str]
    slots: NotRequired[dict]
    modelo_activo: NotRequired[str]
    respuesta: NotRequired[str]
    fase: NotRequired[str]
    saludo_ya_hecho: NotRequired[bool]

    external_context: NotRequired[dict[str, Any]]
    action_feedback: NotRequired[dict[str, Any]]

    var_temp_raw: NotRequired[str]
    var_temp_meta: NotRequired[dict[str, Any]]
    last_consumed_var_temp_job_id: NotRequired[str | None]
    pending_b_job: NotRequired[dict[str, Any] | None]


# ======================
# MODELO PRIMARY
# ======================
azure = AzureChatOpenAI(
    azure_endpoint=os.getenv("AZURE_OPENAI_ENDPOINT"),
    deployment_name=os.getenv("AZURE_OPENAI_DEPLOYMENT"),
    openai_api_key=os.getenv("AZURE_OPENAI_API_KEY"),
    openai_api_version=os.getenv("AZURE_OPENAI_API_VERSION"),
    temperature=0.2,
    callbacks=cb,
)

# ======================
# MODELO SECONDARY
# ======================
llm_base_secondary = AzureChatOpenAI(
    azure_endpoint=os.getenv("AZURE_OPENAI_ENDPOINT2"),
    deployment_name=os.getenv("AZURE_OPENAI_DEPLOYMENT2"),
    openai_api_key=os.getenv("AZURE_OPENAI_API_KEY2"),
    openai_api_version=os.getenv("AZURE_OPENAI_API_VERSION2"),
    temperature=0.2,
    callbacks=cb,
)


openai = ChatOpenAI(
    model=os.getenv("OPENAI_MODEL"),
    api_key=os.getenv("OPENAI_API_KEY"),
    base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1"),
    temperature=0.2,
    callbacks=cb,
)

llm_base_primary = openai


class SmallDirective(BaseModel):
    mode: SMALL_MODOS_VALIDOS = Field(description="modo de salida del modelo S")
    procedure_key: PROCEDURES_VALIDAS = Field(
        default="none",
        description="procedimiento especializado al que delegar en B",
    )
    payload: str = Field(
        default="",
        description="texto natural a decir al usuario segun el modo",
    )


class SlotPatch(BaseModel):
    slot_patch: Dict[str, Any] = Field(
        default_factory=dict,
        description="patch de slots extraidos del turno",
    )


class BJobState(BaseModel):
    job_id: str = Field(description="id unico del trabajo lanzado para B")
    source_turn_id: int = Field(description="turno que originó el trabajo")
    procedure_key: Literal[
        "ticket_create",
        "ticket_lookup",
        "org_info",
        "transfer_normal",
        "transfer_emergency",
    ] = Field(
        description="procedimiento especializado de B"
    )
    status: Literal[
        "scheduled",
        "running",
        "waiting_write_commit",
        "completed",
        "failed",
        "cancelled",
    ] = Field(default="scheduled", description="estado del trabajo de B")
    started: bool = Field(default=False)
    finished: bool = Field(default=False)
    consumed: bool = Field(default=False)


class LuciaSmallState(LuciaState):
    trigger_kind: NotRequired[str]


class LuciaBState(LuciaState):
    procedure_key: NotRequired[str]
    b_job_id: NotRequired[str]
    source_turn_id: NotRequired[int]
    write_gate: NotRequired[Any]
