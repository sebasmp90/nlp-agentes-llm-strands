# Analisis: de verdad necesitas un agente?

- Autor: Sebastian Muñoz Palacio
- Dominio elegido: consulta de la tabla de posiciones de un Mundial (fase de grupos, datos ficticios en memoria)
- Fecha de la corrida: 21 de septiembre de 2026
- Modelo y repeticiones: gpt-5.6-luna (via /v1/responses), 3 repeticiones por caso (72 corridas)

## 1. La tarea

El sistema responde preguntas de un hincha sobre la fase de grupos: cuantos
puntos tiene un equipo, hasta cuantos puede llegar si gana lo que le queda, y
si un equipo todavia puede alcanzar a otro. Los datos son un snapshot ficticio
de un grupo a mitad de fase (dos fechas jugadas, una por jugar), guardado en
memoria para que el experimento sea reproducible y no dependa de conocimiento
previo del modelo ni de fuentes externas.

Definí tres herramientas: `consultar_equipo` (acceso a datos, falla con un
`ValueError` informativo si el equipo no esta en el grupo), y dos calculos
deterministas: `calcular_puntos_posibles` (puntos actuales + 3 por partido
restante) y `verificar_alcance` (compara el maximo alcanzable de un
perseguidor contra los puntos actuales de otro equipo). Las tres son
compartidas por las tres arquitecturas.

El flujo es genuinamente variable: una pregunta simple se resuelve con una
sola consulta; una proyeccion exige consultar y luego calcular; una
comparacion exige dos consultas mas un calculo; una pregunta de reglamento no
necesita herramientas; y las preguntas reales llegan con apodos ("la
tricolor") o errores de tipeo ("colmbia"), donde hay que decidir a que equipo
se refiere el usuario antes de decidir que herramienta usar. Si el flujo fuera
siempre el mismo, no habria nada que decidir y la comparacion seria trivial.

## 2. Hipotesis previas

Nota metodologica: estas hipotesis se formularon despues de una corrida piloto
de 1 repeticion por arquitectura (para validar el montaje) y antes de la
corrida definitiva de 3 repeticiones, que es la que se reporta.

| Arquitectura | Donde esperas que gane | Donde esperas que pierda |
|---|---|---|
| A1 determinista | Latencia (~0 s) y costo (0 tokens). Consistencia perfecta: sus reglas no cambian entre repeticiones. Camino feliz, composicion y rechazo correcto del dato inexistente. | Categoria "ambiguo": sin el nombre oficial del equipo, sus regex no reconocen apodos ("la tricolor") ni errores de tipeo ("colmbia") y rechaza. Espero 0% ahi. |
| A2 monolitico | Exito total o casi total, incluida "ambiguo": el modelo mapea apodos y tipeos al nombre oficial. Espero que sea la de mejor tasa de exito global. | Costo: ~2.000 tokens y ~6 s por caso. Ademas puede resolver por caminos distintos al esperado (en el piloto resolvio "alcance" sin usar verificar_alcance), lo que baja su metrica de seleccion. |
| A3 orquestador | Mismo exito que A2 en los casos con datos: la delegacion tabla -> calculista funciona. | Latencia claramente mayor que A2 (agentes anidados y transporte de cifras por texto). Riesgo de fallos de coordinacion en "ambiguo" y de inestabilidad entre repeticiones en los casos de varias delegaciones. Su metrica de seleccion no es comparable (ve especialistas, no herramientas). |

Prediccion principal: sin haber medido, elegiria A2. A1 es imbatible en costo
pero falla justo donde llegan las preguntas reales (redaccion libre), y A3
paga un sobrecosto de coordinacion sin que este dominio, con tres herramientas
y un solo grupo de equipos, tenga la complejidad que justificaria separar
especialistas. Si A3 iguala a A2 en exito pero con mas latencia, la conclusion
sera que el orquestador no se justifica a esta escala.

## 3. Diseno experimental

Las tres arquitecturas resuelven la misma tarea con las mismas herramientas y
el mismo esquema Pydantic de salida (`ConsultaMundial`):

- **A1 determinista:** mi codigo decide todo el flujo con reglas fijas:
  deteccion del equipo por coincidencia literal del nombre en el texto, y
  seleccion de rama por palabras clave con regex ("alcanza|supera|igualar"
  para comparaciones, "puede llegar|hasta cuantos|posibles|maximo|si gana"
  para proyecciones, "puntos da|da ganar" para reglamento general). No hace
  ninguna llamada al LLM, ni siquiera para redactar: la respuesta la arma el
  propio codigo. Cuando no reconoce un equipo, rechaza honestamente sin usar
  herramientas. La memoria se resuelve uniendo los turnos en un solo texto
  (decision declarada: funciona porque el turno 1 nombra al equipo y se
  romperia si el segundo turno cambiara de equipo).
- **A2 monolitico:** un unico `Agent` con las tres herramientas; el modelo
  decide que llamar y en que orden, guiado por los docstrings y un system
  prompt que le prohibe inventar datos y le indica traducir apodos y errores
  de tipeo al nombre oficial.
- **A3 orquestador:** dos especialistas envueltos como herramientas
  (agent-as-tool): `especialista_tabla` (solo `consultar_equipo`; tiene
  prohibido calcular, aunque se lo pidan) y `especialista_proyecciones` (solo
  las dos herramientas de calculo; no conoce la tabla, exige recibir las
  cifras en la consulta). El orquestador es el unico que habla con el usuario
  y debe transportar las cifras del primero al segundo. La prohibicion de
  calcular del especialista de tabla es deliberada: sin ella, resolveria las
  proyecciones "de memoria" y A3 degeneraria en un A2 con intermediario.

El banco tiene 8 casos cubriendo las seis categorias (una_tool x1,
composicion x2, sin_tool x1, dato_inexistente x1, ambiguo x2, memoria x1).
Cada categoria expone una debilidad distinta: los dos casos de composicion
exigen encadenar herramientas (uno con dos consultas del mismo nombre), los
dos ambiguos separan apodo y error de tipeo, y el de memoria omite el equipo
en el segundo turno a proposito. Los verificadores se apoyan en el campo
estructurado (valores numericos exactos como `valor == 7`, el booleano
`alcanza is False`, la identidad `equipo == "colombia"`), no en subcadenas
del texto libre, de modo que cualquier redaccion correcta pasa y una respuesta
inventada no.

Repeticiones: 3 por caso (72 corridas). Es el minimo que permite hablar de
consistencia: con una sola corrida no se distingue diseno de suerte, y cada
repeticion adicional escala el costo linealmente.

Decision de comparabilidad en A3: el arnes registra los nombres de los
especialistas, no de las herramientas internas, asi que la metrica de
seleccion de A3 no es comparable con la de A1/A2 y se declara como tal (solo
coincidira en el caso sin_tool, cuyo conjunto esperado es vacio). Descarte la
alternativa de darle al orquestador acceso directo a las herramientas porque
convertiria a A3 en un hibrido y dejaria de medirse el patron agent-as-tool
puro. Para A3 la comparacion se apoya en exito, latencia y consistencia.

Ajuste posterior al piloto (declarado): en el piloto, el orquestador fallo el
caso del apodo y su traza mostro que respondio sin delegar en ningun
especialista. La instruccion de traducir apodos estaba en el prompt del
especialista de tabla, pero quien decide si delegar es el orquestador, que no
la tenia. Se agrego al prompt del orquestador la misma instruccion de apodos
que ya tenia A2, para que ambas arquitecturas compitieran con el mismo
conocimiento y la comparacion midiera arquitectura y no redaccion de prompts.
Como se vera en los resultados, el ajuste no basto, y eso es un hallazgo en
si mismo.

## 4. Resultados

Corrida definitiva: 3 arquitecturas x 8 casos x 3 repeticiones = 72 corridas,
sin errores registrados. Datos crudos en `resultados.csv` (72 filas).

### Resumen por arquitectura

```
==============================================================================
RESUMEN POR ARQUITECTURA
==============================================================================
arquitectura             seleccion   exito  latencia   tokens  llamadas  errores
------------------------------------------------------------------------------
A1 determinista                62%     75%     0.00s        0       1.0        0
A2 monolitico                  88%    100%     5.18s     2099       1.5        0
A3 orquestador                 12%     88%    10.97s     1787       1.4        0
```

### Tasa de exito por categoria

```
==============================================================================
TASA DE EXITO POR CATEGORIA DE CASO
==============================================================================
categoria               A1 determinista      A2 monolitico     A3 orquestador
------------------------------------------------------------------------------
una_tool                           100%               100%               100%
composicion                        100%               100%               100%
sin_tool                           100%               100%               100%
dato_inexistente                   100%               100%               100%
ambiguo                              0%               100%                50%
memoria                            100%               100%               100%
```

### Consistencia entre repeticiones

```
==============================================================================
CONSISTENCIA ENTRE LAS 3 REPETICIONES
==============================================================================
A1 determinista         8/8 casos estables
A2 monolitico           8/8 casos estables
A3 orquestador          8/8 casos estables
```

### Errores

```
No se registraron errores: ninguna corrida lanzo excepciones y ningun
verificador fallo por excepcion. Los fallos de la tabla de exito son
respuestas incorrectas o rechazos, no caidas del sistema.
```

## 5. Interpretacion

**1. Quien gano donde.** Las tres arquitecturas empataron al 100% en cinco de
las seis categorias; toda la discriminacion del experimento quedo concentrada
en "ambiguo": A2 100%, A3 50%, A1 0%. Era lo esperable por diseño: una_tool,
composicion, dato_inexistente y memoria tienen estructura reconocible, y para
un flujo reconocible las reglas de A1 son tan competentes como un LLM. La
categoria "ambiguo" es exactamente el punto donde hay una decision que las
reglas no pueden tomar (¿a que equipo se refiere "la tricolor"?), y ahi el
LLM se gana su costo. Dicho al reves: el valor del agente en esta tarea no es
resolver mas cosas, es resolver las mismas cosas cuando llegan mal escritas.

**2. Cuanto costo la flexibilidad.** A1 resolvio 18 de 24 corridas gratis y
en microsegundos. A2 resolvio 24 de 24 a razon de ~2.099 tokens y 5,18 s por
tarea. Es decir: para ganar las 6 corridas de "ambiguo" que A1 pierde, A2
pago ~50.400 tokens en total (2.099 x 24, porque el peaje del LLM se paga en
todos los casos, no solo en los dificiles): unos 8.400 tokens por tarea
adicional resuelta. A3 resolvio 21 de 24 con 10,97 s por corrida, es decir
~12,5 s por tarea resuelta, mas del doble que A2 (5,18 s), y su cifra de
tokens (1.787) no es comparable porque esta subcontada (ver seccion 6). En
esta tarea la flexibilidad cuesta segundos y miles de tokens por consulta; si
el trafico real fuera mayoritariamente de camino feliz, ese peaje se pagaria
casi siempre sin necesitarlo.

**3. En que se equivoco mi hipotesis.** En dos cosas, ambas sobre A3. Primero,
predije riesgo de inestabilidad entre repeticiones en los casos de varias
delegaciones: no ocurrio; A3 fue 8/8 estable, igual que las otras dos.
Segundo, y mas interesante: predije que A3 igualaria a A2 en exito, y no lo
hizo (88% vs 100%). Fallo "apodo_tricolor" en las 3 repeticiones, a pesar de
que su orquestador recibio exactamente la misma instruccion de apodos que A2
(ajuste declarado en la seccion 3). La instruccion no basto: en el
orquestador, resolver el apodo exige ademas decidir delegar, y esa decision
de enrutamiento resulto mas fragil que la decision directa de A2 de llamar
una herramienta. La evidencia del mecanismo viene del piloto (la traza mostro
al orquestador respondiendo sin delegar), y la corrida definitiva lo confirma:
en las 3 filas de A3 para "apodo_tricolor" la columna `herramientas` del CSV
esta vacia, es decir, el orquestador nunca llamo a un especialista. En cambio,
en "error_de_tipeo" si delego en `especialista_tabla` las 3 veces y acerto. Acerte en lo demas: A1 exactamente como se
predijo (75% global, 0% ambiguo, costo cero), A2 la mejor en exito con su
peaje de tokens, y la latencia de A3 muy superior (2,1x la de A2).

**4. Casos inestables.** Ninguno: 24 de 24 combinaciones caso-arquitectura
dieron el mismo resultado en las 3 repeticiones. Eso vale en ambas
direcciones: los exitos son reproducibles y los fallos son deterministas
("apodo_tricolor" fallo siempre en A1 y A3), lo que los hace diagnosticables
y arreglables: un sistema que falla siempre en lo mismo es operable; una
loteria no. La cautela: con 3 repeticiones, la estabilidad observada es
evidencia, no garantia; un modelo de razonamiento con temperatura fija en
este dominio pequeño puede ser mas estable que en dominios abiertos.

**5. El caso sin_tool.** Las tres arquitecturas lo resolvieron al 100% y,
mas importante, ninguna uso herramientas para hacerlo: no hubo falsos
positivos de uso de herramienta en ninguna de las 9 corridas de esa
categoria. A1 lo resolvio por regla, y tanto A2 como A3 decidieron
correctamente no llamar nada (en A3 fue ademas el unico caso donde su
seleccion coincidio con la esperada, por ser el conjunto vacio). Nadie gasto
plata en decidir mal aqui.

**6. ¿A3 mejoro algo respecto a A2?** No. Sin adornos: perdio 12,5 puntos de
exito (el apodo), duplico la latencia (10,97 s vs 5,18 s), y su unico numero
aparentemente favorable (menos tokens) es un artefacto de medicion, no una
mejora real. Para esta tarea, con tres herramientas y un dominio pequeño, el
orquestador solo agrego una capa de coordinacion que cuesta tiempo y que
introdujo un modo de fallo nuevo (no delegar cuando debia). El patron
agent-as-tool tiene sentido cuando hay muchas herramientas que saturarian el
contexto de un solo agente, o dominios de conocimiento realmente separados;
aqui no habia ni lo uno ni lo otro, y los numeros lo dicen.

## 6. Amenazas a la validez

- **Tokens de A3 subcontados (instrumentacion).** `observar_agente` lee las
  metricas del agente orquestador, pero los agentes internos de los
  especialistas son objetos independientes cuyos tokens no se suman a esa
  cifra. Por eso A3 reporta 1.787 tokens frente a 2.099 de A2 pese a hacer
  mas trabajo: el costo real de A3 es mayor que el reportado. La latencia si
  captura el tiempo total (es reloj de pared) y es la medida honesta del
  sobrecosto de A3 en este informe. Cualquier comparacion de costo A2 vs A3
  debe hacerse con la latencia, no con los tokens.
- **Muestra pequeña.** Cada celda de la tabla de categorias promedia entre 3
  y 6 observaciones. Diferencias del orden de 100% vs 0% (ambiguo) son
  creibles; diferencias de pocos puntos no lo serian. No se calculan
  intervalos de confianza con n=3.
- **Sesgo del banco de casos.** Los casos y los verificadores los escribi yo
  conociendo las tres arquitecturas. En particular, los dos casos de
  "ambiguo" se diseñaron sabiendo que las regex de A1 no los resolverian: la
  brecha de A1 en esa categoria esta garantizada por construccion, y lo que
  el experimento aporta es medir si los agentes la cierran (A2 si, A3 a
  medias) y a que costo.
- **Ajuste de prompt posterior al piloto.** El prompt del orquestador se
  modifico tras observar un fallo del piloto (declarado en la seccion 3). El
  resultado reportado incluye ese ajuste; sin el, el 50% de A3 en ambiguo
  probablemente seria 0%.
- **No determinismo del modelo.** Se mitiga con datos ficticios fijos (la
  fuente no cambia entre corridas) y 3 repeticiones; la estabilidad 8/8
  observada sugiere baja varianza en este dominio, pero 3 repeticiones no
  bastan para afirmarla en general.
- **Validez externa.** Dominio de juguete: 4 equipos, 3 herramientas, 8
  casos. La conclusion ("el agente se justifica solo por la entrada ambigua;
  el orquestador no se justifica") aplica a tareas de esta escala con flujo
  parcialmente estructurado. No es extrapolable a sistemas con decenas de
  herramientas o dominios de conocimiento separados, que es justamente donde
  el patron orquestador promete valor.

## 7. Recomendacion

Para esta tarea llevaria a produccion **A2, el agente monolitico**, con una
condicion operativa: presupuesto de ~2.000 tokens y ~5 s por consulta
aceptado de antemano. Es la unica arquitectura que resolvio el 100% de los
casos, incluida la entrada mal escrita, que es como escriben los usuarios
reales, y fue perfectamente consistente.

Cambiaria de opinion en dos escenarios. Si la entrada dejara de ser libre
(por ejemplo, un formulario donde el equipo se elige de una lista), la
categoria "ambiguo" desaparece, y con ella la unica ventaja medida de los
agentes: A1 pasaria a ganar por goleada con costo cero, y seria la eleccion
correcta. Y si el dominio creciera a decenas de herramientas o a fuentes de
conocimiento realmente separadas (tabla, fixture, historial, reglamento
completo), reconsideraria A3, cuya debilidad aqui fue no tener suficiente
complejidad que orquestar; ese seria un experimento nuevo, no una conclusion
de este.

Lo que no llevaria a produccion tal como esta: (1) la instrumentacion de A3,
que subreporta tokens y haria imposible facturar o presupuestar el sistema;
(2) el manejo de apodos como conocimiento implicito del modelo: en
produccion seria una tabla de alias explicita dentro de `consultar_equipo`,
que ademas le daria a A1 la oportunidad de competir en "ambiguo"; y (3) el
snapshot ficticio en memoria, que en produccion seria una fuente de datos
real con las implicaciones de latencia y variabilidad que aqui se
excluyeron a proposito.

## 8. Trabajo futuro

Instrumentar los agentes internos de los especialistas para sumar sus tokens
a la Observacion y medir el costo real de A3, que aqui quedo subreportado.
Agregar una tabla de alias a `consultar_equipo` y repetir el experimento:
la prediccion es que A1 sube en "ambiguo" y la ventaja de A2 se estrecha o
desaparece, lo que cambiaria la recomendacion. Traducir tokens a pesos por
tarea resuelta con la tarifa del modelo y medir el efecto de
`reasoning_effort` (low/medium/high) sobre el trio exito-latencia-costo.
