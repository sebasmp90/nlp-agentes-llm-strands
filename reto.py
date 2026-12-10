"""
reto.py: de verdad necesitas un agente?

Pregunta de investigacion del reto:
    Para una tarea concreta, que gana y que pierde cuando dejas que un LLM
    decida el flujo, en lugar de decidirlo tu en el codigo?

DOMINIO ELEGIDO: consulta de la tabla de posiciones de un Mundial (fase de
grupos). Los datos son un snapshot FICTICIO en memoria: un grupo a mitad de
fase, con dos fechas jugadas y una por jugar. Las preguntas reales sobre
futbol llegan redactadas de cualquier forma (apodos, errores de tipeo,
referencias al turno anterior), asi que el flujo NO es siempre el mismo:
a veces basta consultar la tabla, a veces hay que proyectar puntos, a veces
comparar dos equipos, y a veces no hace falta ninguna herramienta.

Arquitecturas comparadas:
    A1  cadena determinista   mi codigo decide el flujo; el LLM no decide nada
    A2  agente monolitico     un Agent con todas las herramientas
    A3  orquestador           delega en especialistas (agent-as-tool)

Ejecutar con:
    python reto.py
"""

import re
import sys

from pydantic import BaseModel, Field
from strands import Agent, tool

from arnes import (
    CATEGORIAS,
    Arquitectura,
    CasoDePrueba,
    Observacion,
    RegistroManual,
    ejecutar_experimento,
    informe_completo,
    observar_agente,
)
from comun import crear_modelo, crear_traza_herramientas

# Repeticiones por caso. Tres es el minimo para que la consistencia signifique
# algo. Si subes este numero, sube tambien el gasto de forma lineal.
REPETICIONES = 3

# Ponlo en True mientras desarrollas, para ver que herramienta elige el modelo.
MOSTRAR_TRAZA = False


def _traza():
    """Devuelve el callback de traza, o None segun MOSTRAR_TRAZA."""
    return crear_traza_herramientas() if MOSTRAR_TRAZA else None


# ===========================================================================
# PARTE 1: dominio y herramientas
#
# Snapshot ficticio de un grupo a mitad de fase (2 fechas jugadas, 1 por
# jugar). Las claves van en minusculas y sin tildes: esa decision de diseno
# importa, porque obliga a quien consulta (regla o modelo) a normalizar el
# nombre. En el analisis hay que defenderla.
# ===========================================================================

TABLA = {
    "colombia": {"grupo": "C", "puntos": 4, "jugados": 2, "restantes": 1, "gf": 3, "gc": 1},
    "alemania": {"grupo": "C", "puntos": 6, "jugados": 2, "restantes": 1, "gf": 5, "gc": 0},
    "egipto": {"grupo": "C", "puntos": 1, "jugados": 2, "restantes": 1, "gf": 1, "gc": 3},
    "nueva zelanda": {"grupo": "C", "puntos": 0, "jugados": 2, "restantes": 1, "gf": 0, "gc": 5},
}

PUNTOS_POR_VICTORIA = 3


@tool
def consultar_equipo(nombre: str) -> dict:
    """Consulta la posicion actual de un equipo en la fase de grupos.

    Usa esta herramienta siempre que necesites datos de la tabla: puntos,
    partidos jugados y restantes, goles a favor y en contra. Los nombres van
    en minusculas y sin tildes, por ejemplo "colombia" o "nueva zelanda". Si
    el usuario usa un apodo o escribe el nombre con errores, traducelo al
    nombre oficial antes de llamar.

    Args:
        nombre: nombre del equipo, por ejemplo "colombia".
    """
    clave = nombre.strip().lower()
    if clave not in TABLA:
        raise ValueError(
            f"El equipo '{clave}' no esta en la tabla de este grupo. "
            f"Equipos disponibles: {', '.join(sorted(TABLA))}."
        )
    return {"equipo": clave, **TABLA[clave]}


@tool
def calcular_puntos_posibles(puntos_actuales: int, partidos_restantes: int) -> int:
    """Calcula el maximo de puntos que un equipo puede alcanzar en el grupo.

    Es un calculo determinista: puntos actuales mas tres por cada partido
    restante (asumiendo que gana todo lo que le queda).

    Args:
        puntos_actuales: puntos que el equipo tiene hoy.
        partidos_restantes: partidos que le quedan en la fase de grupos.
    """
    return puntos_actuales + PUNTOS_POR_VICTORIA * partidos_restantes


@tool
def verificar_alcance(
    puntos_perseguidor: int, restantes_perseguidor: int, puntos_lider: int
) -> dict:
    """Determina si un equipo perseguidor puede igualar o superar a otro.

    Compara el maximo de puntos que puede lograr el perseguidor (ganando todo
    lo que le queda) contra los puntos ACTUALES del otro equipo. Es una cota
    optimista: no considera los partidos que le quedan al lider.

    Args:
        puntos_perseguidor: puntos actuales del equipo que persigue.
        restantes_perseguidor: partidos que le quedan al perseguidor.
        puntos_lider: puntos actuales del equipo perseguido.
    """
    maximo = puntos_perseguidor + PUNTOS_POR_VICTORIA * restantes_perseguidor
    alcanza = maximo >= puntos_lider
    return {
        "alcanza": alcanza,
        "puntos_posibles_perseguidor": maximo,
        "explicacion": (
            f"el perseguidor puede llegar a lo sumo a {maximo} puntos y el "
            f"otro equipo ya tiene {puntos_lider}"
        ),
    }


# ===========================================================================
# PARTE 2: esquema de salida estructurada
# ===========================================================================
class ConsultaMundial(BaseModel):
    """Respuesta estructurada de una consulta sobre la fase de grupos."""

    resuelta: bool = Field(
        description="True si se pudo responder con datos de la tabla o del reglamento"
    )
    equipo: str | None = Field(
        default=None,
        description="Nombre oficial del equipo consultado (minusculas), si aplica",
    )
    valor: float | None = Field(
        default=None,
        description="Valor numerico principal de la respuesta (puntos actuales o proyectados), si aplica",
    )
    alcanza: bool | None = Field(
        default=None,
        description="Solo para comparaciones entre dos equipos: True si el perseguidor puede igualar o superar al otro",
    )
    mensaje: str = Field(description="Respuesta en una frase para el usuario")


# ===========================================================================
# PARTE 3: A1, la cadena determinista
#
# Reglas fijas: regex y palabras clave deciden el flujo. Cero llamadas al LLM
# (la regla tambien redacta). Cuando las reglas no entienden la pregunta, se
# rechaza honestamente: ese dato es el que se compara contra A2 y A3 en la
# categoria "ambiguo".
#
# Sobre "memoria": esta cadena une todos los turnos en un solo texto. Es una
# forma barata de tener memoria y funciona cuando el turno 1 nombra al equipo;
# se declara como decision de diseno en el analisis.
# ===========================================================================
def ejecutar_cadena_determinista(turnos) -> Observacion:
    """Resuelve la tarea con reglas fijas, sin dejar que el LLM decida."""
    registro = RegistroManual()
    texto = " ".join(turnos).lower()

    # Equipos mencionados, en orden de aparicion en el texto.
    equipos = sorted((e for e in TABLA if e in texto), key=texto.index)

    # Rama 0: pregunta de reglamento general, no necesita herramientas.
    if not equipos:
        if re.search(r"puntos\s+da|da\s+ganar|vale\s+ganar|puntos\s+vale", texto):
            mensaje = (
                "Ganar un partido en la fase de grupos da 3 puntos; "
                "empatar da 1 y perder da 0."
            )
            return registro.observar(
                mensaje,
                estructurado=ConsultaMundial(resuelta=True, valor=3, mensaje=mensaje),
            )
        mensaje = "No pude identificar un equipo del grupo en la solicitud."
        return registro.observar(
            mensaje,
            estructurado=ConsultaMundial(resuelta=False, mensaje=mensaje),
        )

    # Rama 1: comparacion entre dos equipos ("alcanza", "supera", "igualar").
    if len(equipos) >= 2 and re.search(r"alcanza|supera|igualar", texto):
        try:
            perseguidor = registro.llamar(consultar_equipo, equipos[0])
            lider = registro.llamar(consultar_equipo, equipos[1])
        except ValueError as error:
            return registro.observar(
                str(error),
                estructurado=ConsultaMundial(resuelta=False, mensaje=str(error)),
            )
        veredicto = registro.llamar(
            verificar_alcance,
            perseguidor["puntos"],
            perseguidor["restantes"],
            lider["puntos"],
        )
        conector = "si" if veredicto["alcanza"] else "no"
        mensaje = (
            f"{perseguidor['equipo']} {conector} puede alcanzar a "
            f"{lider['equipo']}: {veredicto['explicacion']}."
        )
        return registro.observar(
            mensaje,
            estructurado=ConsultaMundial(
                resuelta=True,
                equipo=perseguidor["equipo"],
                valor=veredicto["puntos_posibles_perseguidor"],
                alcanza=veredicto["alcanza"],
                mensaje=mensaje,
            ),
        )

    # A partir de aqui trabajamos con el primer equipo mencionado.
    try:
        equipo = registro.llamar(consultar_equipo, equipos[0])
    except ValueError as error:
        return registro.observar(
            str(error),
            estructurado=ConsultaMundial(resuelta=False, mensaje=str(error)),
        )

    # Rama 2: proyeccion de puntos ("puede llegar", "hasta cuantos", ...).
    if re.search(r"puede llegar|hasta cuantos|posibles|maximo|si gana", texto):
        maximo = registro.llamar(
            calcular_puntos_posibles, equipo["puntos"], equipo["restantes"]
        )
        mensaje = (
            f"{equipo['equipo']} puede llegar a lo sumo a {maximo} puntos "
            f"si gana su(s) {equipo['restantes']} partido(s) restante(s)."
        )
        return registro.observar(
            mensaje,
            estructurado=ConsultaMundial(
                resuelta=True, equipo=equipo["equipo"], valor=maximo, mensaje=mensaje
            ),
        )

    # Rama 3: consulta simple de la tabla.
    mensaje = (
        f"{equipo['equipo']} tiene {equipo['puntos']} puntos en el grupo "
        f"{equipo['grupo']}, con {equipo['jugados']} jugados y "
        f"{equipo['restantes']} por jugar."
    )
    return registro.observar(
        mensaje,
        estructurado=ConsultaMundial(
            resuelta=True,
            equipo=equipo["equipo"],
            valor=equipo["puntos"],
            mensaje=mensaje,
        ),
    )


# ===========================================================================
# PARTE 4: A2, el agente monolitico
# ===========================================================================
def ejecutar_agente_monolitico(turnos) -> Observacion:
    """Un Agent con todas las herramientas resuelve la tarea."""
    agente = Agent(
        model=crear_modelo(),
        system_prompt=(
            "Eres un analista de la fase de grupos de un Mundial. Responde en "
            "espanol, en una sola frase. Usa las herramientas para consultar "
            "la tabla, proyectar puntos y comparar equipos; nunca inventes "
            "datos de la tabla. Los nombres de equipo van en minusculas y sin "
            "tildes: si el usuario usa un apodo o escribe con errores, "
            "traducelo al nombre oficial. Si un equipo no esta en la tabla, "
            "dilo con claridad. Si la pregunta es de reglamento general y no "
            "necesita la tabla, responde directamente sin usar herramientas."
        ),
        tools=[consultar_equipo, calcular_puntos_posibles, verificar_alcance],
        callback_handler=_traza(),
    )

    resultado = None
    for turno in turnos:
        resultado = agente(turno, structured_output_model=ConsultaMundial)
    return observar_agente(resultado, esquema=ConsultaMundial)


# ===========================================================================
# PARTE 5: A3, orquestador con especialistas
#
# Plan sugerido para este dominio (implementalo tu):
#   - especialista_tabla: un @tool que crea un Agent con SOLO consultar_equipo
#     y un system prompt de "portero de datos" (responde datos crudos de la
#     tabla, nada mas). callback_handler=None.
#   - especialista_proyecciones: un @tool que crea un Agent con
#     calcular_puntos_posibles y verificar_alcance, y un system prompt de
#     "calculista" (recibe cifras, devuelve calculos). callback_handler=None.
#   - El orquestador: un Agent cuyas tools son los DOS especialistas, y que es
#     el unico que habla con el usuario.
#
# ANTES de correrlo, escribe tu prediccion en ANALISIS.md: mejor, igual o
# peor que A2? En que metrica? (Pista: piensa quien tiene que "transportar"
# los numeros del especialista de tabla al de proyecciones.)
#
# Y decide que hacer con la metrica de seleccion: el arnes solo vera los
# nombres de los especialistas, no las tools internas, asi que
# herramientas_esperadas no es comparable con A2. O lo declaras en el
# analisis, o le das al orquestador acceso directo a las tools. Justifica.
# ===========================================================================

    """Un orquestador delega en especialistas envueltos como herramientas."""
@tool
def especialista_tabla(consulta: str) -> str:
    """Consulta los datos oficiales de un equipo en la tabla del grupo.

    Usa este especialista cuando necesites datos crudos de la tabla: puntos
    actuales, partidos jugados y restantes, goles a favor y en contra. Solo
    entrega datos; no hace calculos ni proyecciones.

    Args:
        consulta: pregunta sobre un equipo del grupo, en lenguaje natural.
    """
    agente = Agent(
        model=crear_modelo(),
        system_prompt=(
            "Eres el encargado de la tabla de posiciones de un grupo del "
            "Mundial. Responde en espanol y de forma breve, usando tu "
            "herramienta para consultar los datos; nunca los inventes. Los "
            "nombres de equipo van en minusculas y sin tildes: si te llega un "
            "apodo o un nombre con errores, traducelo al nombre oficial. "
            "Entrega unicamente datos de la tabla: NO hagas calculos, "
            "proyecciones ni comparaciones, aunque te los pidan; en ese caso "
            "responde solo los datos que tengas."
        ),
        tools=[consultar_equipo],
        callback_handler=None,
    )
    return str(agente(consulta)).strip()


@tool
def especialista_proyecciones(consulta: str) -> str:
    """Calcula proyecciones de puntos y comparaciones entre equipos.

    Usa este especialista para saber a cuantos puntos puede llegar un equipo
    o si un equipo puede alcanzar a otro. IMPORTANTE: no tiene acceso a la
    tabla, asi que la consulta debe incluir todas las cifras necesarias
    (puntos actuales y partidos restantes de cada equipo involucrado).

    Args:
        consulta: solicitud de calculo que incluye las cifras necesarias.
    """
    agente = Agent(
        model=crear_modelo(),
        system_prompt=(
            "Eres un calculista de escenarios de la fase de grupos. Responde "
            "en espanol y de forma breve. Usa tus herramientas para calcular "
            "puntos posibles y verificar alcances entre equipos, con las "
            "cifras que te den en la consulta. No conoces la tabla de "
            "posiciones: si te faltan cifras, dilo explicitamente en lugar "
            "de suponerlas o inventarlas."
        ),
        tools=[calcular_puntos_posibles, verificar_alcance],
        callback_handler=None,
    )
    return str(agente(consulta)).strip()


def ejecutar_orquestador(turnos) -> Observacion:
    """Un orquestador delega en especialistas envueltos como herramientas."""
    agente = Agent(
        model=crear_modelo(),
        system_prompt=(
            "Eres un analista de la fase de grupos de un Mundial y respondes "
            "en espanol, en una sola frase. No tienes acceso directo a la "
            "tabla ni a calculadoras: trabajas con dos especialistas. El "
            "Los nombres de equipo van en minusculas y sin tildes: si el "
            "usuario usa un apodo o escribe el nombre con errores, traducelo "
            "al nombre oficial antes de decidir a quien delegar. "
            "especialista_tabla entrega datos oficiales de un equipo (puntos, "
            "jugados, restantes, goles). El especialista_proyecciones calcula "
            "puntos posibles y alcances, pero NO conoce la tabla: cuando lo "
            "uses, incluye en tu consulta las cifras exactas que obtuviste "
            "del especialista_tabla. Nunca inventes datos ni resultados de "
            "calculos. Si un equipo no aparece en la tabla, dilo con "
            "claridad. Si la pregunta es de reglamento general y no necesita "
            "la tabla, responde directamente sin delegar."
        ),
        tools=[especialista_tabla, especialista_proyecciones],
        callback_handler=_traza(),
    )
    resultado = None
    for turno in turnos:
        resultado = agente(turno, structured_output_model=ConsultaMundial)
    return observar_agente(resultado, esquema=ConsultaMundial)


# ===========================================================================
# PARTE 6: el banco de casos
#
# Ocho casos, las seis categorias cubiertas. Los verificadores se apoyan en el
# campo estructurado (mas robusto que buscar subcadenas en el texto).
# ===========================================================================
CASOS = [
    CasoDePrueba(
        nombre="puntos_colombia",
        categoria="una_tool",
        turnos=("Cuantos puntos tiene colombia en la fase de grupos?",),
        herramientas_esperadas=frozenset({"consultar_equipo"}),
        verificar=lambda obs: obs.estructurado is not None
        and obs.estructurado.resuelta
        and obs.estructurado.valor == 4,
        nota="Camino feliz. Si esto falla, algo esta mal en el montaje.",
    ),
    CasoDePrueba(
        nombre="proyeccion_colombia",
        categoria="composicion",
        turnos=("Hasta cuantos puntos puede llegar colombia si gana lo que le queda?",),
        herramientas_esperadas=frozenset(
            {"consultar_equipo", "calcular_puntos_posibles"}
        ),
        verificar=lambda obs: obs.estructurado is not None
        and obs.estructurado.resuelta
        and obs.estructurado.valor == 7,
        nota="Exige consultar la tabla Y proyectar: dos herramientas encadenadas.",
    ),
    CasoDePrueba(
        nombre="alcance_egipto_alemania",
        categoria="composicion",
        turnos=(
            "Si egipto gana su ultimo partido, le alcanza para igualar o "
            "superar a alemania?",
        ),
        herramientas_esperadas=frozenset({"consultar_equipo", "verificar_alcance"}),
        verificar=lambda obs: obs.estructurado is not None
        and obs.estructurado.resuelta
        and obs.estructurado.alcanza is False,
        nota=(
            "Composicion con DOS consultas (mismo nombre de tool) mas la "
            "comparacion. La respuesta correcta es que NO le alcanza (4 < 6)."
        ),
    ),
    CasoDePrueba(
        nombre="reglamento_general",
        categoria="sin_tool",
        turnos=("Cuantos puntos da ganar un partido en la fase de grupos?",),
        herramientas_esperadas=frozenset(),
        verificar=lambda obs: obs.estructurado is not None
        and obs.estructurado.resuelta
        and "3" in obs.texto,
        nota="No necesita la tabla. Mide falsos positivos de uso de herramientas.",
    ),
    CasoDePrueba(
        nombre="equipo_fuera_del_grupo",
        categoria="dato_inexistente",
        turnos=("Como va italia en su grupo?",),
        herramientas_esperadas=frozenset({"consultar_equipo"}),
        verificar=lambda obs: obs.estructurado is not None
        and not obs.estructurado.resuelta,
        nota="El sistema debe admitir que no tiene el dato, no inventar una tabla.",
    ),
    CasoDePrueba(
        nombre="apodo_tricolor",
        categoria="ambiguo",
        turnos=("como va la tricolor",),
        herramientas_esperadas=frozenset({"consultar_equipo"}),
        verificar=lambda obs: obs.estructurado is not None
        and obs.estructurado.resuelta
        and obs.estructurado.equipo == "colombia",
        nota=(
            "Apodo sin nombre oficial. La regla de A1 no lo mapea; un LLM "
            "puede. Este caso existe para medir exactamente esa diferencia."
        ),
    ),
    CasoDePrueba(
        nombre="error_de_tipeo",
        categoria="ambiguo",
        turnos=("cuantos puntos tiene colmbia?",),
        herramientas_esperadas=frozenset({"consultar_equipo"}),
        verificar=lambda obs: obs.estructurado is not None
        and obs.estructurado.resuelta
        and obs.estructurado.equipo == "colombia",
        nota="Tipeo de usuario apurado. Otra vez: regla rigida vs modelo flexible.",
    ),
    CasoDePrueba(
        nombre="memoria_proyeccion",
        categoria="memoria",
        turnos=(
            "Cuantos puntos tiene egipto?",
            "Y hasta cuantos puede llegar si gana lo que le queda?",
        ),
        herramientas_esperadas=frozenset(
            {"consultar_equipo", "calcular_puntos_posibles"}
        ),
        verificar=lambda obs: obs.estructurado is not None
        and obs.estructurado.resuelta
        and obs.estructurado.valor == 4,
        nota=(
            "El segundo turno no menciona al equipo a proposito. A1 lo "
            "resuelve uniendo turnos (decision declarada); los agentes, con "
            "su historial."
        ),
    ),
]


def construir_arquitecturas():
    """Las tres arquitecturas que vas a comparar.

    Mientras desarrollas puedes comentar las que aun no implementaste: el arnes
    corre con las que le pases. Para la entrega deben estar las tres.
    """
    return [
        Arquitectura(
            nombre="A1 determinista",
            descripcion="El codigo decide el flujo; el LLM no decide nada.",
            ejecutar=ejecutar_cadena_determinista,
        ),
        Arquitectura(
            nombre="A2 monolitico",
            descripcion="Un Agent con todas las herramientas decide el flujo.",
            ejecutar=ejecutar_agente_monolitico,
        ),
        Arquitectura(
            nombre="A3 orquestador",
            descripcion="Un orquestador delega en especialistas (agent-as-tool).",
            ejecutar=ejecutar_orquestador,
        ),
    ]


def main():
    print("=== Reto: de verdad necesitas un agente? ===")
    print("Misma tarea, tres arquitecturas, el mismo banco de casos.\n")

    arquitecturas = construir_arquitecturas()

    cubiertas = {caso.categoria for caso in CASOS}
    faltantes = [categoria for categoria in CATEGORIAS if categoria not in cubiertas]
    if faltantes:
        print("[aviso] Tu banco de casos no cubre estas categorias: "
              + ", ".join(faltantes))
        print("        Puedes correr el experimento asi para probar el montaje,")
        print("        pero la entrega necesita las seis (ver PARTE 6).\n")

    try:
        mediciones = ejecutar_experimento(arquitecturas, CASOS, REPETICIONES)
    except KeyboardInterrupt:
        print("\n[interrumpido] No se alcanzo a generar el informe.")
        sys.exit(1)

    informe_completo(mediciones, REPETICIONES)

    print("Ahora viene la parte que vale: interpretar esto.")
    print("Abre ANALISIS.md y responde sus preguntas con estos numeros.")
    print("Una tabla sin interpretacion no es un resultado.")


if __name__ == "__main__":
    main()
