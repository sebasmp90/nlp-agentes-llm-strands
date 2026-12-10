# ¿De verdad necesitas un agente?

> **English:** Do you really need an agent? The same task solved three ways with Strands Agents (deterministic pipeline, single tool-using agent, orchestrator with specialist agents) and measured over 72 runs. The single agent was the only design to solve every case; the orchestrator doubled latency without improving accuracy.

Reto final del módulo de agentes del curso de Procesamiento de Lenguaje Natural (NLP) de la Maestría en Ciencia de Datos (UPB). La pregunta de investigación es:

> Para una tarea concreta, ¿qué gana y qué pierde un sistema cuando dejas que un LLM decida el flujo, en lugar de decidirlo tú en el código?

Para responderla resolví la misma tarea con tres arquitecturas, las sometí al mismo banco de casos con 3 repeticiones cada uno y medí éxito, latencia, tokens y consistencia. El informe completo, con hipótesis previas, amenazas a la validez y recomendación, está en [`ANALISIS.md`](ANALISIS.md).

## La tarea

Un asistente que responde preguntas de un hincha sobre la fase de grupos de un Mundial: cuántos puntos tiene un equipo, hasta cuántos puede llegar y si todavía puede alcanzar a otro. Los datos son un snapshot ficticio en memoria, así el experimento es reproducible y no depende de lo que el modelo sepa de fútbol.

El flujo cambia según la pregunta. Algunas se resuelven con una consulta, otras exigen consultar y calcular, otras dos consultas y una comparación, y algunas no necesitan herramientas. Además, las preguntas reales llegan con apodos ("la tricolor") o errores de tipeo ("colmbia").

**Herramientas compartidas** (`@tool` de Strands Agents):

| Herramienta | Tipo |
|---|---|
| `consultar_equipo` | Acceso a datos; falla con un error informativo si el equipo no existe |
| `calcular_puntos_posibles` | Cálculo determinista: puntos actuales + 3 por partido restante |
| `verificar_alcance` | Cálculo determinista: ¿el máximo de un equipo supera los puntos de otro? |

Las tres arquitecturas devuelven el mismo esquema Pydantic (`ConsultaMundial`), y cada caso tiene un verificador programático sobre los campos estructurados.

## Las tres arquitecturas

| | Arquitectura | Quién decide el flujo |
|---|---|---|
| A1 | Cadena determinista | Mi código, con reglas y expresiones regulares. No hace ninguna llamada al LLM. |
| A2 | Agente monolítico | Un `Agent` con las tres herramientas. |
| A3 | Orquestador y especialistas | Un orquestador que delega en `especialista_tabla` y `especialista_proyecciones` (agent-as-tool). |

## Resultados

72 corridas (3 arquitecturas × 8 casos × 3 repeticiones), sin errores. Modelo: `gpt-5.6-luna` vía `/v1/responses`.

| Arquitectura | Éxito | Latencia media | Tokens medios | Casos estables |
|---|---|---|---|---|
| A1 determinista | 75% | 0.00 s | 0 | 8/8 |
| A2 monolítico | **100%** | 5.18 s | 2.099 | 8/8 |
| A3 orquestador | 88% | 10.97 s | 1.787* | 8/8 |

\* Subcontado: el arnés solo lee los tokens del orquestador, no los de los especialistas internos.

| Categoría | A1 | A2 | A3 |
|---|---|---|---|
| una_tool, composicion, sin_tool, dato_inexistente, memoria | 100% | 100% | 100% |
| **ambiguo** (apodo y error de tipeo) | **0%** | **100%** | **50%** |

## Conclusión

Toda la diferencia entre arquitecturas está en una sola categoría: la entrada ambigua. Cuando la pregunta tiene una estructura reconocible, las reglas de A1 son tan buenas como un LLM, gratis y en microsegundos. El agente se gana su costo solo cuando hay que interpretar texto mal escrito.

- **A2** fue la única que resolvió el 100%, a cambio de unos 2.000 tokens y 5 segundos por consulta. Es la que llevaría a producción con entrada libre.
- **A3** no mejoró nada respecto a A2. Duplicó la latencia y falló siempre el caso del apodo: el CSV muestra que en esas corridas el orquestador nunca delegó en un especialista. Con tres herramientas y un dominio pequeño, la capa de orquestación solo agregó un modo de fallo nuevo.
- **A1** ganaría si la entrada dejara de ser libre (por ejemplo, un formulario con el equipo elegido de una lista) o si `consultar_equipo` tuviera una tabla explícita de alias.

## Archivos

| Archivo | Qué es |
|---|---|
| [`reto.py`](reto.py) | Dominio, herramientas, esquema, las tres arquitecturas y el banco de casos |
| [`ANALISIS.md`](ANALISIS.md) | Informe: hipótesis, diseño, resultados, interpretación, amenazas a la validez y recomendación |
| [`resultados.csv`](resultados.csv) | Datos crudos de las 72 corridas que respaldan el informe |
| `arnes.py` | Infraestructura de medición del curso (no modificada) |
| `comun.py` | Carga de la clave y creación del modelo (material del curso) |

## Cómo correrlo

```bash
python -m venv .venv
source .venv/bin/activate        # en Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # y pon tu OPENAI_API_KEY dentro del .env
python reto.py
```

La corrida completa son 72 corridas, de las cuales 48 usan el LLM (A1 no gasta tokens). Para desarrollar conviene bajar `REPETICIONES` a 1 en `reto.py`, y `MOSTRAR_TRAZA = True` muestra qué herramienta elige el modelo en cada paso.

El archivo `.env` con la clave está en el `.gitignore` y nunca debe subirse al repositorio.

## Créditos

El enunciado del reto, `arnes.py` y `comun.py` son material del curso de NLP de la Maestría en Ciencia de Datos (UPB).

---

Sebastián Muñoz Palacio · Maestría en Ciencia de Datos, UPB
