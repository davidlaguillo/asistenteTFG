# Reorientación propuesta: S conversacional + procedimientos especializados

## Objetivo

Bajar la complejidad del diseño actual y dejar una estructura clara para voz en tiempo real:

- **S** habla con el usuario y decide si delega.
- El backend no se divide en “muchos agentes”, sino en **procedimientos especializados**.
- El procedimiento más importante es **crear tickets**, con reglas propias y pasos estrictos.

La idea no es montar varios procesos ni una malla de agentes. Es mantener **un único runtime** y especializar la parte de resolución por procedimiento.

---

## Decisión de diseño

### Mantener

- `small-first`
- `S` como único agente que habla con el usuario
- extractor de slots en paralelo
- `external_context` como fuente de verdad operativa
- `slots` solo para contexto conversacional

### Cambiar

No usar “3 workers iguales” por estado.

En su lugar, usar **procedimientos especializados** detrás del mismo runtime:

- `ticket_create` → procedimiento específico para crear tickets
- `ticket_lookup` → consultar tickets existentes
- `org_info` → horario, festivos y datos de la organización
- `transfer_normal` → traspaso normal
- `transfer_emergency` → traspaso de emergencia

Esto puede implementarse como:

- **un mismo `BigBackgroundAgent`** con prompt y tools filtradas por `procedure_key`, o
- varios workers lógicos internos, pero **no hace falta** que sean agentes independientes ni procesos distintos.

La prioridad es **separar por procedimiento**, no por tool ni por “estado grande”.

---

## Arquitectura objetivo

```text
Usuario
  -> S
  -> runtime
  -> procedimiento especializado
  -> runtime
  -> S
  -> usuario
```

### Rol de S

S solo hace una de estas cosas:

1. saludar
2. pedir un dato mínimo obvio
3. delegar con un conector corto
4. dar respuesta final
5. hacer una única pregunta de seguimiento si el procedimiento la deja preparada
6. colgar

### Rol del procedimiento especializado

Cada procedimiento hace su lógica interna:

- decide pasos
- usa tools
- deja resultados en `external_context` / `action_feedback`
- devuelve una nota de control para que S sepa si debe informar o preguntar
- **nunca habla directamente al usuario**

---

## Punto clave: `ticket_create` debe ser específico

Este es el único caso que sí justifica una especialización clara.

`ticket_create` debe seguir siempre este flujo:

1. confirmar que es un alta nueva
2. validar mínimos
   - nombre
   - comunidad confirmada
   - descripción suficiente
3. pedir o reutilizar aclaraciones si faltan
4. comprobar duplicados recientes
5. si hay posible duplicado, dejar preparada una sola pregunta para S
6. crear ticket solo cuando todo esté resuelto
7. opcionalmente clasificar/asignar si aplica

S no debe decidir estos pasos. S solo detecta “esto parece alta nueva” y delega a `ticket_create`.

---

## Qué no hacer

- No dejar a S el procedimiento de tickets.
- No usar una shell libre como tool del asistente telefónico.
- No multiplicar agentes si solo cambian las tools.
- No mezclar resultados de tools dentro de `slots`.
- No hacer que B redacte frases como “dile al usuario...”.

---

## Contrato nuevo entre S y backend

## 1. Salida de S

Mantener el formato de una línea, pero cambiar el significado del segundo campo.

### Formato

```text
<mode>|<procedure_key>|<payload>
```

### Valores

`mode`:

- `final`
- `connector`
- `hangup`

`procedure_key`:

- `none`
- `ticket_create`
- `ticket_lookup`
- `org_info`
- `transfer_normal`
- `transfer_emergency`

`payload`:

- si `mode=final` o `hangup`: texto TTS final
- si `mode=connector`: **connector_key**, no texto libre

### Connector keys sugeridas

- `check_ticket`
- `check_duplicate`
- `create_ticket`
- `check_org_info`
- `transfer_normal`
- `transfer_emergency`
- `resume_procedure`
- `generic_check`

El runtime mapea esas keys a frases TTS cortas y estables.

---

## 2. Resultado del procedimiento especializado

El último mensaje interno debe ser solo JSON:

```json
{
  "status": "resolved|needs_user|blocked|failed",
  "s_followup": true,
  "followup_kind": "inform|ask_user|none",
  "blocker": "none|community_confirmation|duplicate_confirmation|scope_clarification|ticket_reference|other",
  "question_focus": "texto breve",
  "reason": "texto breve",
  "connector_key": "check_duplicate"
}
```

### Significado

- `followup_kind=inform` → S debe responder al usuario con el resultado
- `followup_kind=ask_user` → S debe hacer una única pregunta concreta
- `followup_kind=none` → no relanzar a S automáticamente

Con esto sustituyes la ambigüedad actual de `auto_reply`.

---

## Reglas de activación

### 1. Fin de habla del usuario

Siempre lanzar S.

### 2. Fin de procedimiento

Solo relanzar S si:

- el resultado pertenece al turno activo
- el usuario sigue callado
- la nota final trae `s_followup=true`

Si mientras tanto el usuario vuelve a hablar, el resultado queda en contexto pero no interrumpe el turno nuevo.

---

## Cambios en prompts

## `conversacion.txt`

Reducirlo mucho.

Debe quedar con este rol:

- identificar intención
- pedir comunidad o una aclaración mínima si falta algo obvio
- decidir `procedure_key`
- usar `connector_key` cuando delega
- responder final si no necesita backend
- si viene un resultado del backend, informar o hacer la pregunta pendiente

Eliminar de S:

- pasos de duplicados
- orden de creación de ticket
- lógica de consulta de tickets
- lógica interna de traspasos

## Nuevo prompt específico: `ticket_create.txt`

Mover aquí toda la lógica fuerte de alta de tickets:

- validar mínimos
- reutilizar historial y slots
- comprobar comunidad
- comprobar duplicados
- bloquear creación si falta confirmación
- crear ticket cuando ya toca
- devolver nota final estructurada

## Nuevo prompt específico: `ticket_lookup.txt`

Dejar aquí:

- consultar tickets recientes
- buscar ticket concreto
- pedir detalle si hace falta
- no crear tickets nuevos por defecto

## `horario_traspaso.txt` y `emergencia.txt`

Recortarlos para que no hablen al usuario.

Deben limitarse a:

- comprobar disponibilidad
- transferir o no transferir
- dejar resultado estructurado para S

---

## Cambios en código

## `core/agent_model.py`

### Cambiar

- sustituir `estado_b` por `procedure_key` en `SmallDirective`
- sustituir `estado_b` por `procedure_key` en `BJobState`
- definir literales válidos:
  - `none`
  - `ticket_create`
  - `ticket_lookup`
  - `org_info`
  - `transfer_normal`
  - `transfer_emergency`

## `core/agent.py`

### Cambiar

- el prompt de S para que decida **procedimiento**, no estado grande
- `allowed_tool_names_for_state(...)` por algo tipo `allowed_tool_names_for_procedure(...)`
- el prompt del backend para cargar instrucciones por `procedure_key`
- el parseo de nota final para soportar:
  - `s_followup`
  - `followup_kind`
  - `connector_key`

### Mantener

- `external_context`
- `action_feedback`
- `var_temp_raw` solo como apoyo, no como contrato principal

## `core/run_turn.py`

### Cambiar

- al delegar, lanzar job con `procedure_key`
- el segundo turno automático debe depender de `s_followup` y `followup_kind`
- si el backend devuelve `ask_user`, relanzar S para preguntar
- si devuelve `inform`, relanzar S para cerrar o informar

## `data/prompts/`

### Añadir o rehacer

- `ticket_create.txt`
- `ticket_lookup.txt`
- `conversacion.txt` simplificado
- `horario_traspaso.txt` simplificado
- `emergencia.txt` simplificado

---

## Herramientas por procedimiento

### `ticket_create`

- `comprobar_comunidad`
- `list_recent_organization_tickets`
- `list_tickets`
- `get_ticket_detail`
- `create_ticket`
- opcionales de clasificación/asignación si ya existen

### `ticket_lookup`

- `list_recent_organization_tickets`
- `list_tickets`
- `get_ticket_detail`

### `org_info`

- `get_organization_data`

### `transfer_normal`

- `check_traspaso`
- `traspasar_llamada`

### `transfer_emergency`

- `check_traspaso_emergencia`
- `traspasar_llamada`

---

## Implementación recomendada por fases

### Fase 1

Sin tocar demasiado el runtime:

- introducir `procedure_key`
- simplificar `conversacion.txt`
- crear `ticket_create.txt`
- crear `ticket_lookup.txt`
- adaptar la nota final del backend

### Fase 2

- mover transferencias a un flujo todavía más determinista si hace falta
- reducir dependencia de `var_temp_raw`
- afinar conectores y bloqueos

---

## Resultado esperado

Con este cambio:

- S deja de confundirse con el procedimiento de tickets
- crear tickets pasa a tener una lógica específica y controlable
- consultar tickets y pedir horarios quedan separados del alta nueva
- el runtime sabe mejor cuándo S debe informar y cuándo debe preguntar
- sigues dentro del patrón `small-first` ya existente del proyecto

---

## Resumen corto

La propuesta final es:

- **un solo agente conversacional S**
- **backend especializado por procedimiento**
- **un procedimiento específico para crear tickets**
- **sin explosión de agentes independientes**
- **sin shell libre como tool de producción**

Eso encaja mejor con el repo actual y reduce la ambigüedad principal: **cuándo delegar, qué hace cada parte y cómo vuelve el control a S**.
