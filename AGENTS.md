# Visión General del Proyecto
Lucia MCP es un asistente telefónico en tiempo real para administración de fincas que combina
Asterisk/ARI, Deepgram para STT, una arquitectura `small-first` para la lógica conversacional,
varias integraciones TTS y acceso a herramientas MCP de Secretia para operar sobre tickets y
datos de comunidades. El punto de entrada principal es `main.py`, que orquesta la llamada,
transcribe la voz, coordina el turno (`small` conversacional + extractor de slots + `resolver`
grande con tools), carga herramientas MCP y reproduce la respuesta por `media_ws` o por
archivos de sonido clásicos. Además, el runtime puede exponer un panel web de depuración en
tiempo real (`debug_panel/`) con FastAPI + WebSocket para seguir llamadas activas, timeline
funcional y trazas técnicas por `call_id`.

## Estructura del Repositorio
- `.env`: configuración runtime y secretos del servicio; `main.py` la carga explícitamente.
- `.venv/`: entorno virtual principal del proyecto.
- `.venv.bad-20260323/`: copia antigua del entorno virtual; trátala como histórico local.
- `=0.9.2`: artefacto suelto de instalación/descarga; no forma parte del runtime principal.
- `AGENTS.md`: guía operativa del repo para agentes y cambios futuros.
- `audios/`: volcados RTP opcionales (`.pcm` y `.wav`) cuando `DUMP_AUDIO=1`.
- `common/`: módulos compartidos de costes, callbacks LLM y utilidades genéricas.
- `config.yaml`: configuración auxiliar/legacy; no se observa cargada por `main.py` actual.
- `core/`: núcleo conversacional, estado, tools locales y carga de MCP.
- `data/`: definición de estados y prompts por estado usados por el agente.
- `debug_panel/`: panel web de debug en tiempo real, hub en memoria, API FastAPI y assets web nativos.
- `deepgram_conversation.py`: runtime o flujo antiguo/auxiliar de conversación, útil como referencia.
- `logs/`: trazas, métricas, costes y dumps históricos de ejecución.
- `main.py`: runtime principal ARI/Deepgram/TTS/MCP para producción.
- `main.py.bak_20260219`: backup antiguo del runtime principal.
- `main.py.pre_tts_ws_bak`: backup previo a la integración del TTS por WebSocket/media WS.
- `mensaje_legal/`: audios legales o introducciones WAV usados por flujos auxiliares.
- `models/`: modelos locales de voz/TTS de apoyo o experimentación.
- `recordings/`: grabaciones WAV históricas de llamadas o pruebas.
- `requirements.txt`: dependencias Python pinneadas del proyecto.
- `scripts/`: utilidades manuales para pruebas, gráficas RMS y análisis de costes.
- `teclado_bg.wav`: audio de fondo auxiliar usado en llamada.
- `tests/`: suite `unittest` ligera para validar componentes nuevos, incluido el panel debug.
- `tmp/`: ficheros temporales de audio generados en pruebas o conversiones.
- `tts/`: API TTS del proyecto y proveedores concretos (Qwen3, Inworld, ElevenLabs, Cartesia, etc.).

Archivos y submódulos importantes:
- `common/costes.py`: contabilidad de coste STT/TTS/LLM y exportación de métricas económicas.
- `common/llm_cost.py`: callback LangChain para capturar uso de tokens y registrar coste.
- `common/utils.py`: helpers genéricos compartidos, como temporización de bloques.
- `core/agent.py`: implementa la arquitectura de agentes actual (`small`, `slot extractor` y `big resolver`), compone prompts y filtra tools por estado.
- `core/agent_model.py`: define modelos LLM, contratos tipados como `SmallTurnOutput`, `SlotPatch`, `ResolutionPacket` y acciones diferidas.
- `core/run_turn.py`: orquestador de turno `small-first`; hace bootstrap inicial, lanza slots en paralelo y coordina `resolver` + respuesta final.
- `core/tools.py`: tools locales de llamada y backend para efectos como transferir o colgar.
- `core/mcp_auth.py`: autenticación contra Secretia MCP.
- `core/mcp_loader.py`: carga y envuelve herramientas MCP permitidas para el agente.
- `core/state_manager.py`: resuelve `states.yaml` y carga prompts desde disco.
- `core/summary_log.py`: logger resumido para seguir una llamada sin el ruido completo de `conversation.log`.
- `debug_panel/hub.py`: bus en memoria de snapshots/eventos live por `call_id`.
- `debug_panel/server.py`: servidor FastAPI/WebSocket embebible desde `main.py`.
- `debug_panel/templates/index.html`: UI del panel debug sin build step.
- `debug_panel/static/*`: JS/CSS nativos del panel.
- `data/states.yaml`: mapa estado -> prompt y definición base del flujo conversacional.
- `data/prompts/co-star.txt`: prompt marco compartido entre estados.
- `data/prompts/*.txt`: prompts específicos para `saludo`, `registro_incidencia`, `horario_traspaso` y `emergencia`.
- `tts/tts.py`: punto de entrada TTS, selector de proveedor y modos buffered/streaming.
- `tts/tts_qwen3tts.py`: integración Qwen3 TTS por HTTP y WebSocket.
- `tts/tts_inworld.py`: integración Inworld TTS buffered/streaming; es una de las rutas activas actuales por streaming HTTP.
- `tts/tts_elevenlabs.py`: integración ElevenLabs.
- `scripts/prueba_llm.py`: prueba manual del LLM fuera del runtime telefónico.
- `scripts/plot_rms.py`: visualización de CSVs RMS cuando se habilita `RMS_DUMP`.
- `scripts/costes_fijo.py` y `scripts/costes_informe.py`: utilidades de cálculo e informe de costes.

## Comandos de Build y Desarrollo
Instalación del entorno:

```bash
cd /opt/lucia_mcp
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
```

Arranque del servicio principal:

```bash
cd /opt/lucia_mcp
. .venv/bin/activate
python3 main.py
```

Arranque del servicio principal con panel de debug:

```bash
cd /opt/lucia_mcp
. .venv/bin/activate
export DEBUG_UI_ENABLED=1
export DEBUG_UI_HOST=127.0.0.1
export DEBUG_UI_PORT=8876
python3 main.py
```

Acceso al panel debug:

```bash
# Desde la misma máquina
http://127.0.0.1:8876/debug

# Desde otra máquina de la red (si el puerto está permitido)
http://<ip_del_servidor>:8876/debug

# O por túnel SSH, usando un puerto local alternativo si hace falta
ssh -N -L 9999:127.0.0.1:8876 <usuario>@<host_ssh>
# luego abrir http://127.0.0.1:9999/debug
```

Comprobación rápida de sintaxis:

```bash
cd /opt/lucia_mcp
python3 -m py_compile main.py deepgram_conversation.py core/*.py common/*.py tts/*.py scripts/*.py
```

Pruebas manuales y depuración local:

```bash
cd /opt/lucia_mcp
. .venv/bin/activate
python3 scripts/prueba_llm.py
python3 scripts/plot_rms.py logs/rms_<call_id>.csv --out grafica.png
```

Pruebas automatizadas:

```bash
python3 -m py_compile main.py deepgram_conversation.py core/*.py common/*.py tts/*.py scripts/*.py

# Panel debug
. .venv/bin/activate
python -m unittest discover -s tests -p 'test_debug_panel.py' -v
```

Lint:

```bash
# > TODO: No hay un comando de lint configurado en el repositorio (ruff/flake8/black no están definidos).
```

Type-check:

```bash
# > TODO: No hay un comando de type-check configurado en el repositorio (mypy/pyright no están definidos).
```

Despliegue:

```bash
# > TODO: El repositorio no incluye manifests de despliegue ni scripts de release documentados.
```

## Estilo y Convenciones de Código
- El código sigue el estilo Python existente: `snake_case` para funciones/variables y
  `PascalCase` para `dataclass` y modelos Pydantic.
- Mantén los nombres de estado alineados con `data/states.yaml`: `saludo`,
  `registro_incidencia`, `horario_traspaso`, `emergencia`.
- Los nombres de tools, claves de `slots` y variables de entorno son interfaces estables; no los
  cambies sin revisar prompts, MCP, webhooks y lógica de transición.
- Agrupa imports por estándar, terceros y locales, siguiendo el patrón ya presente en `main.py`
  y `tts/tts.py`.
- Conserva el idioma del producto en castellano para prompts, respuestas y textos orientados al
  usuario final.
- No hay configuración de formatter o linter versionada en el repo.
  > TODO: Documentar formatter/linter oficial si se adopta uno.
- No hay plantilla de mensajes de commit documentada.
  > TODO: Definir una convención de commits para el equipo.

## Notas de Arquitectura
```text
Llamante (PJSIP/Asterisk/VitalPBX)
        |
        v
 main.py / CallSession (ARI WS + HTTP)
        |
        +--> RTP / externalMedia --> Deepgram (STT)
        |           |
        |           v
        |      Transcripciones y VAD
        |
        +--> core/run_turn.py
        |        |
        |        +--> bootstrap inicial (`check_hora` desde Python)
        |        +--> small agent (estado + accion + conector/respuesta)
        |        +--> slot extractor (paralelo)
        |        +--> big resolver (tools/MCP + side effects diferidos)
        |        +--> commit real y segunda pasada del small
        |        +--> core/summary_log.py
        |
        +--> core/agent.py
        |        |
        |        +--> prompts dinamicos por estado
        |        +--> filtrado de tools por estado
        |        +--> normalizacion de tool results a `external_context`
        |        +--> staging de writes/transfer/hangup
        |
        +--> debug_panel/
                 |
                 +--> DebugHub en memoria (snapshots + eventos por `call_id`)
                 +--> FastAPI `/debug` + API `/debug/api/*`
                 +--> WebSocket `/debug/ws`
                 +--> UI nativa HTML/CSS/JS
        |
        +--> tts/stream_tts()
                 |
                 +--> Qwen3 / Inworld / ElevenLabs / Cartesia / otros
                 |
                 +--> media_ws o sound_file --> Asterisk
```

El flujo principal está centrado en `main.py`, que crea una `CallSession` por llamada,
recibe eventos de ARI, manda audio a Deepgram y coordina la máquina de estados `COLLECT /
THINK / SPEAK`. Cuando hay suficiente texto, `core/run_turn.py` ejecuta el flujo `small-first`:
lanza el `small` conversacional, el extractor de slots en paralelo y, si hace falta acción
externa, activa el `big resolver` con tools/MCP. Los side effects reales (`create_ticket`,
`update_ticket_status`, `transfer`, `hangup`) se stagean primero y se ejecutan en el commit real
del turno. La respuesta final al usuario en turnos con write diferida se construye solo con el
resultado real del commit. Después, la respuesta pasa por `tts/stream_tts()`, que selecciona el
proveedor activo y la entrega a Asterisk por `media_ws` o por reproducción clásica con archivos
de sonido. Cuando `DEBUG_UI_ENABLED=1`, `main.py` arranca además un servidor FastAPI embebido y
publica al `DebugHub` tanto los eventos resumidos (`core/summary_log.py`) como la traza técnica
del runtime (`PHASE`, transcripciones live/finales, `THINK_DONE`, `TTS_READY`, `COMMIT`,
background jobs, transferencias, etc.).

Detalles importantes de runtime:
- `check_hora` se ejecuta desde Python al inicio de la llamada en `saludo` y su resultado se
  inyecta en `external_context`; no trae tickets ni sustituye búsquedas MCP de tickets.
- `external_context` es la fuente de verdad para contexto operativo, resultados de tools y
  referencias recientes de tickets (`ticket_reference`, `ticket_candidates`).
- `slots` se reservan para variables conversacionales extraídas del usuario; no deben usarse para
  guardar resultados de MCP o efectos de tools.
- `conversation.log` sigue siendo el log bruto completo; `logs/call_summary.log` resume la llamada
  con menos ruido.
- El panel web de debug no persiste histórico largo; mantiene snapshots y un buffer efímero en
  memoria mientras la llamada está activa y durante un TTL corto tras `CALL_END`.
- El panel expone `GET /debug`, `GET /debug/api/calls`, `GET /debug/api/calls/{call_id}` y
  `WS /debug/ws`.
- Los prompts de estado se cargan desde disco en cada llamada a `get_state_prompt()`, así que un
  cambio en `data/prompts/*.txt` afecta al runtime sin necesidad de reiniciar el servicio.

## Estrategia de Pruebas
- La validación mínima actual es `python3 -m py_compile ...` para detectar errores sintácticos.
- El repositorio incluye una suite `unittest` pequeña para `debug_panel/` en `tests/test_debug_panel.py`.
- La validación funcional real es una smoke test manual con una llamada ARI activa y revisión de
  `logs/conversation.log`, `logs/call_summary.log`, `logs/metrics_global.csv` y, si se habilita,
  `logs/rms_<call_id>.csv`.
- El panel debug se valida manualmente comprobando:
  - que `/debug` carga,
  - que una llamada activa aparece en la lista,
  - que el timeline refleja `USER`, `TURN`, `TOOL_*`, `CALL_END`,
  - y que la traza técnica muestra fases, transcripciones y commits en vivo.
- `scripts/prueba_llm.py` sirve como prueba manual del LLM fuera del runtime telefónico.
- `scripts/plot_rms.py` sirve para inspeccionar dumps RMS cuando `RMS_DUMP=1`.
- `deepgram_conversation.py` puede servir como referencia para comparar comportamientos con un
  flujo antiguo, pero no debe asumirse como el runtime principal actual.
- No se ha encontrado configuración CI en el repositorio.
  > TODO: Documentar o añadir pipeline CI si existe fuera del repo.

## Seguridad y Cumplimiento
- `.env` contiene credenciales reales de Azure/OpenAI, Deepgram, ARI, Secretia MCP y varios TTS;
  no debe modificarse ni compartirse sin autorización explícita.
- `main.py` carga `/opt/lucia_mcp/.env` de forma explícita, así que cualquier cambio de secretos
  se aplica al runtime principal en cuanto se reinicia el servicio.
- Si se habilita `DEBUG_UI_HOST=0.0.0.0`, el panel debug queda expuesto en red; úsalo solo en red
  interna, con controles perimetrales o vía túnel SSH.
- `core/tools.py` y las tools MCP pueden operar sobre datos reales de comunidades y tickets;
  revisa payloads, timeouts y PII antes de ampliar esas integraciones.
- `logs/`, `audios/`, `recordings/` y métricas pueden contener PII operativa; trátalos como datos
  sensibles.
- `requirements.txt` está pinneado, pero el repositorio no documenta escaneo de dependencias.
  > TODO: Definir SCA/dependency scanning y política de actualización.
- No se ha encontrado un fichero `LICENSE` en la raíz.
  > TODO: Documentar licencia y restricciones de uso del proyecto.

## Guardrails para Agentes
- No edites `.env`, `.venv/`, `logs/`, `audios/`, `recordings/` ni los backups `main.py.*` salvo
  petición explícita del usuario.
- Cualquier cambio en `main.py`, `core/tools.py`, `core/mcp_auth.py`, `core/mcp_loader.py`,
  `data/states.yaml`, `data/prompts/*` o `debug_panel/*` debe tratarse como cambio de
  comportamiento de producción y requiere revisión cuidadosa.
- No inventes nuevos estados ni transiciones sin actualizar conjuntamente `core/agent.py`,
  `core/run_turn.py` y `data/states.yaml`.
- No cambies nombres de herramientas, claves de `slots` ni variables de entorno sin evaluar el
  impacto en prompts, MCP, webhooks y métricas.
- No mezcles resultados de tools/MCP dentro de `slots`; si una tool necesita persistencia
  conversacional, debe acabar en `external_context` o `action_feedback`.
- Si tocas la semántica de writes diferidas, revisa siempre el flujo completo:
  `small_1 -> resolver -> pending_commit_actions -> commit real -> small_2`.
- Si cambias prompts de `registro_incidencia`, revisa explícitamente los casos de tickets
  recientes, duplicados y consultas de seguimiento, porque son los puntos más frágiles del flujo.
- Evita borrar artefactos históricos o dumps de audio sin confirmación explícita.
- Respeta los límites prácticos de servicios externos; no dispares tools MCP, webhooks o TTS en
  bucles no acotados.
- Si tocas `debug_panel/`, mantén el panel como observador: no debe introducir side effects sobre
  la llamada salvo que se diseñe explícitamente una consola operativa aparte.

## Puntos de Extensibilidad
- Nuevos proveedores TTS: añádelos en `tts/` y enrútalos desde `tts/tts.py`.
- Nuevas herramientas locales: defínelas en `core/tools.py` y actualiza `TOOLS_POR_ESTADO` en
  `core/agent.py`.
- Nuevas herramientas MCP: amplía la carga controlada en `core/mcp_loader.py` y la autenticación
  en `core/mcp_auth.py`.
- Nuevos estados conversacionales: añádelos en `data/states.yaml`, crea su prompt en
  `data/prompts/` y sincroniza transiciones en `core/agent.py` y `core/run_turn.py`.
- Variables de entorno clave: `TTS_PROVIDER`, `TTS_PROVIDER_MODE`, `TTS_OUTPUT_BACKEND`,
  `DUMP_AUDIO`, `RMS_DUMP`, `ARI_*`, `DG_*`, `MCP_*`, `INWORLD_*`, `QWEN3TTS_*`, `ELEVENLABS_*`,
  `DEBUG_UI_*`.
- Costes y telemetría: se centralizan en `common/costes.py` y en los CSV de `logs/`.
- El panel debug es el punto natural para ampliar observabilidad web: filtros, métricas por turno,
  replay corto, o futuras vistas operativas.
- Los scripts de `scripts/` son el punto natural para tooling manual adicional.

## Lecturas Adicionales
- [main.py](main.py)
- [debug_panel/hub.py](debug_panel/hub.py)
- [debug_panel/server.py](debug_panel/server.py)
- [core/agent.py](core/agent.py)
- [core/run_turn.py](core/run_turn.py)
- [core/tools.py](core/tools.py)
- [core/mcp_auth.py](core/mcp_auth.py)
- [core/mcp_loader.py](core/mcp_loader.py)
- [core/state_manager.py](core/state_manager.py)
- [data/states.yaml](data/states.yaml)
- [data/prompts/](data/prompts)
- [tts/tts.py](tts/tts.py)
- [common/costes.py](common/costes.py)
- [deepgram_conversation.py](deepgram_conversation.py)
- [requirements.txt](requirements.txt)
