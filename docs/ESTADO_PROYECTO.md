# Estado del proyecto y lista de tareas

Actualizado: 2026-12-12 (sexta versión). Documento de continuidad: resume lo verificado y lo pendiente. No sustituye al código ni a los tests.

## Alcance de la propuesta (módulo de recomendaciones procedimentales)

Módulo que clasifica el tipo de trámite, usa el perfil del estudiante, genera pasos con documentos, plazos, organismo y fuente oficial, verifica evidencias y se abstiene o pide aclaración cuando no hay base suficiente.

## Estado por etapa del plan

| Etapa | Estado | Evidencia |
|---|---|---|
| 1. Tipos de trámite prioritarios | Parcial | Categorías en feedback: visa, registration, enrollment, housing, migration, other. Falta confirmar con el tutor. |
| 2. Estructura de recomendaciones | Hecha | Esquema con pasos, plazo, avisos, información faltante y preguntas de aclaración. |
| 3. Clasificación del trámite | Hecha | Consulta de prueba clasificada como visa. |
| 4. Generación de pasos | Parcial | Control de admisión implementado (20bb45d). Texto de registro corregido (abeb10f). Fuente de KubSU para registro añadida al corpus v2 (b470af9) y revisada en el mapa (c09ae2c). Primera respuesta complete con el mapa real, solo en generación directa y con consulta en ruso (ver B18). Con consultas en español el sistema se abstiene: la relevancia es 0,0 y la sección no llega a los primeros candidatos (B17). |
| 5. Verificación de evidencias por paso | Hecha como control | Puerta fail-closed: un fragmento solo es admisible si el mapa lo marca revisado. Un caso la supera: KubSU con consulta en ruso. |
| 6. Integración con el perfil | Parcial | La API acepta profile y context y pide datos faltantes. Sin perfil, el servicio devuelve needs_clarification antes de recuperar. Sin respuesta que varíe según perfil. |
| 7. 20-30 escenarios de prueba | Sin demostrar | |
| 8. Evaluación de calidad | Parcial | Backend de feedback probado (200, duplicado 409, persistencia). Sin evaluación con usuarios. |
| 9. Texto de la tesis | Pendiente | |
| 10. Revisión final y defensa | Pendiente | |

## Demo Docker (línea B)

Verificado el 2026-12-10 en entorno local, con la imagen construida antes del commit 20bb45d:

- Imagen backend de 329 MB, sin torch ni sentence_transformers. BM25 (rank_bm25) está instalado.
- Puerto enlazado a 127.0.0.1:8000, modo keyword, scheduler desactivado.
- /health responde 200; /api/procedural con consulta incompleta devuelve needs_clarification.
- Feedback: envío 200, duplicado 409, resumen 0 a 1.
- Persistencia: total_feedbacks 1 tras recrear el contenedor con el volumen intacto.
- Consultas con contexto (Colombia, visa de estudiante): abstained, retrieval_mode adaptive_weighted_rrf, 0 pasos, warnings vacío.

## Diagnóstico B11 (2026-12-10)

Objetivo: lograr una respuesta complete para registro migratorio.

Medido en el contenedor (imagen anterior a 20bb45d):

- La recuperación clásica devuelve 11 resultados con evidencia suficiente (score 0.934).
- La recuperación adaptativa devuelve 5 fragmentos por BM25; dense devuelve 0 (no disponible en la imagen).
- Los fragmentos renderizados traen source_url, título e id, pero su campo relevance vale aproximadamente 0.0159-0.0164 (puntuación RRF por rango).
- El generador original exigía confianza >= 0.5 en todos los pasos; con esos valores devolvía abstained, insufficient_step_evidence, 0 pasos y sin advertencias.

Causa: uso de una puntuación de ranking RRF como confianza de evidencia. Es estructural: un valor basado en rango no puede alcanzar 0.5 con la configuración por defecto. Los tests anteriores no lo detectaban porque usaban fixtures con relevance 0.9 o evidence_confidence fijo.

Hallazgo de empaquetado: la imagen demo no contiene source_acquisition_orchestrator.py (Dockerfile.demo copia una lista explícita y .dockerignore lo excluye). Rompe /api/search y el chat (ModuleNotFoundError en search_and_generate); no afecta al flujo procedural.

Corrección a la descripción previa del registro de fuentes: las cuatro entradas de data/source_registry.json tienen estado stale (mvd_foreigners, 7 fallos) o unreachable, sin versión activa ni descarga exitosa, y sus URLs son páginas de inicio. La rehidratación solo carga fuentes con estado active, así que el corpus efectivo es el del código (44 secciones hasta b470af9, 45 después).

## B14 y B15 implementados (commit 20bb45d)

Decisiones del autor: B14 con opciones A y C como campos separados; B15 con mapa curado.

- source_trust: confianza curada de la fuente, leída de backend/procedural/evidence_map.json. Nunca se deriva del ranking.
- query_relevance: relevancia por fragmento calculada solo con título, contenido y fuente (cobertura de términos de la consulta, entidades y slots del tipo de trámite). La puntuación RRF queda excluida.
- Admisión fail-closed: un fragmento solo es admisible si el mapa lo marca reviewed=true con título, URL y tipo de trámite coincidentes, revisor, justificación, fecha y confianza finita entre 0 y 1, y además source_trust >= 0.5 y query_relevance >= 0.5 (hipótesis sin calibrar).
- evidence_confidence del paso = min(source_trust, query_relevance); source_trust y query_relevance son campos opcionales nuevos del paso.
- Mapa ausente, ilegible o inválido: se registra el motivo y se usa un mapa vacío (el sistema se abstiene, no falla).
- Los fragmentos rechazados generan una advertencia agregada sin contenido ni URLs.
- El evaluador mantiene su umbral de 0.6 sobre el promedio de evidencia de los pasos; no se alinearon los umbrales por falta de calibración. Como la confianza del paso es el mínimo entre source_trust y query_relevance, un source_trust inferior a 0.6 admite el fragmento pero no puede producir una respuesta complete.

Medido con BM25 real, k=60, consulta "registro migratorio estudiante extranjero", antes de B21 y B18: los cinco candidatos fueron prórroga de visa, tarjeta migratoria, cuenta bancaria y dos de telefonía móvil; ninguno es admisible y el resultado es abstained con no_admissible_evidence_for_procedure_type. El fragmento bancario obtuvo la query_relevance más alta (0.83), de modo que la heurística sin el mapa curado no basta.

Pruebas: 76 pasadas por ejecución propia del autor antes del retoque; 85 pasadas según el informe de la herramienta tras el retoque (no re-ejecutadas por el autor).

## B18a: corrección de МВД РФ::0 (commit abeb10f)

Revisión contra la ley 109-ФЗ (art. 20) y la página oficial de KubSU sobre estudiantes extranjeros (consultada el 2026-12-10) encontró errores en el texto del corpus:

- El plazo era "7 días"; la ley fija 7 días laborables desde la llegada al lugar de estancia.
- No constaba que la notificación la presenta la parte receptora (la universidad para residentes del albergue; quien proporciona la vivienda en el resto de casos).
- Mencionaba el УФМС, organismo integrado en el МВД en 2016.
- Incluía "normalmente gratis" y "1-3 días de tramitación" sin fuente.

Corrección aplicada solo en ruso, en cuatro copias (enhanced_rag.py, data/rag_database.json, backend/data/rag_database.json, data/sources_i18n/МВД_РФ__ru.json): 4 archivos, 8 inserciones, 9 eliminaciones. Pruebas según el informe de la herramienta: 60 de procedural y 46 de corpus y recuperación. La prueba separada de 65 consultas (tests/test_multilingual_retrieval.py) es sintética: usa resultados falsos y no carga el corpus, por lo que no depende de este cambio; su resultado no se re-ejecutó.

Efectos conocidos de la corrección:

- deadline_days queda en None para "7 рабочих дней" y el plazo viaja como deadline_text. Es intencionado: el número antiguo se leía como días naturales, lo cual era falso.
- La entrada МВД РФ::0 del mapa sigue sin revisar (reviewed=false). Su URL es una portada (https://мвд.рф).

## B21: fuente nueva de KubSU, opción A (commit b470af9)

El autor eligió la opción A el 2026-12-10 y se implementó el 2026-12-12 (7 archivos, 110 inserciones, 18 eliminaciones).

Lo implementado:

- Fuente "КубГУ (иностранные студенты)" con la URL https://www.kubsu.ru/ru/education/education_of_foreign_citizens y una sección; identificador "КубГУ (иностранные студенты)::0". Añadida en enhanced_rag.py, data/rag_database.json y backend/data/rag_database.json (en este último, metadata con 9 fuentes y 40 secciones). No se creó caché i18n: no es obligatoria para todas las fuentes.
- El corpus pasa a la versión 2 (45 fragmentos). El benchmark queda fijado en los 44 temas y 132 consultas de la versión 1; no se amplía TOPICS porque añadir un tema desplazaría los identificadores (q045 pasaría a q046) y rompería la correspondencia con los resultados versionados.
- generate_records acepta únicamente los identificadores de CORPUS_V2_ADDED_IDS y rechaza cualquier otro extra o ausente. Con 45 identificadores produce exactamente los mismos 132 registros que con 44 (comprobado en memoria).
- Tres tests nuevos (corpus v2 conserva los registros, rechaza extra no declarado, rechaza tema v1 ausente) y nueve tests de conteo actualizados en test_source_acquisition_orchestrator.py.
- Entrada del mapa creada con reviewed=false, source_trust 0.0 y reviewed_by vacío (revisada después; ver B18). No se tocaron data/eval ni los artefactos del benchmark.

Verificación según el informe de la herramienta, sin red, en venv311: 241 pruebas pasadas, 1 fallida y 44 excluidas (marcadas controlled_network). La fallida es tests/test_benchmark_generation.py::test_checked_in_outputs_match_generator_and_manifest_hash: en el equipo del autor el archivo benchmark_extended.jsonl tiene CRLF (git ls-files --eol: i/lf w/crlf; core.autocrlf=true) y, normalizado a LF, su hash coincide con el manifiesto. El fallo es anterior a B21 y no proviene de los datos (en Linux o CI pasaría, por inferencia). No se modificó el archivo.

Correcciones hechas durante la revisión: la línea "copia de todas las páginas" del borrador no estaba respaldada para el registro (la página oficial la menciona solo en la solicitud de prórroga); se cambió a "Pasaporte y su copia". Se añadió que las exenciones por nacionalidad cuentan desde el cruce de la frontera.

Texto vigente de la sección (la tasa de 500 y 1000 rublos procede de la práctica del autor y de dos sitios de asesoría migratoria, no de la página oficial; "primer día laborable" proviene de la página de apoyo de visados de KubSU y de la confirmación del autor, no de la página de registro):

```
КубГУ: постановка иностранных студентов на миграционный учет

ОБЯЗАННОСТЬ: Постановку на учет по месту пребывания выполняет принимающая сторона. Проживающих в общежитии КубГУ ставит на учет университет. Проживающих в съемном жилье ставит на учет лицо, предоставившее жилье.

СРОКИ: Принимающая сторона подает уведомление в МВД в течение 7 рабочих дней со дня прибытия. В КубГУ нужно обратиться в первый рабочий день после приезда.

КУДА ОБРАЩАТЬСЯ: Департамент по международным связям КубГУ, паспортно-визовый сектор (общежитие №5, кабинеты 114 и 115).

ДОКУМЕНТЫ:
1. Паспорт и его копия
2. Миграционная карта и копия
3. Виза (при наличии)
4. Медицинское обследование (для проживания в общежитии)

ГОСПОШЛИНА: 500 руб. за постановку на учет, 1000 руб. при продлении срока пребывания.

ИСКЛЮЧЕНИЯ: Граждане Украины и Беларуси освобождены от постановки на учет в течение 90 дней, Армении, Казахстана и Кыргызстана в течение 30 дней, Таджикистана в течение 15 дней с даты пересечения границы.
```

Datos confirmados por el autor: el departamento responsable es el Departamento de Relaciones Internacionales (albergue nº 5, oficinas 114 y 115); acudir el primer día laborable; la tasa estatal actual es de 500 rublos, y de unos 1000 si se prorroga el plazo. La página de apoyo de visados de KubSU está desactualizada (menciona la ФМС y precios de 2011/2012) y no se usa como fuente de cifras. La página oficial publica el nombre, teléfono y correo de un inspector; no se copian al corpus.

## B18: revisión del fragmento de KubSU y verificación en memoria (commit c09ae2c)

El autor revisó la entrada "КубГУ (иностранные студенты)::0" el 2026-12-12: reviewed=true, reviewed_by "Joan Tarazona", source_trust 0.7 (propuesta del asistente, aceptada por el autor; sin calibrar). El commit toca solo backend/procedural/evidence_map.json (5 inserciones, 5 eliminaciones). Comprobado: el JSON es válido, tiene 45 entradas y no hay enlaces Markdown. El rationale se actualizó a una nota de revisión sin URL.

Verificación en memoria (Python 3.11 de venv311, sin red ni LLM, modo keyword, con guardas contra escritura; no se modificaron archivos), informe de la herramienta de código:

| Consulta | Generación directa | Pasos | query_relevance | evidence_confidence |
|---|---|---|---|---|
| 1. Ruso: registro de estudiantes extranjeros y documentos | complete | 1 | 0,763889 | 0,7 |
| 2. Ruso: registro de un estudiante extranjero en el albergue de KubSU | abstained | 0 | 0,305556 | no emitida |
| 3. Español: ¿Cómo hago el registro migratorio? | abstained | 0 | 0,0 | no emitida |
| 4. Español: registro migratorio estudiante extranjero | abstained | 0 | 0,0 | no emitida |

En la consulta 1 el paso trae el plazo de 7 días laborables, el primer día laborable en KubSU, deadline_days null y cuatro documentos (pasaporte y copia, tarjeta migratoria y copia, visa si existe, examen médico para el albergue). Son datos del corpus, no una verificación externa. Las consultas 2 a 4 abstienen con no_admissible_evidence_for_procedure_type.

Flujo completo (ProceduralService con RAGService real, mediante un adaptador que fuerza keyword y un perfil sintético con país y tipo de visa; sin perfil devuelve needs_clarification antes de recuperar):

- Consulta 3: el fragmento nuevo no está entre los 7 candidatos; abstained, 0 pasos.
- Consulta 4: el fragmento está en la posición 12 de 12 (relevancia keyword 0,3); abstained, 0 pasos.

Limitación: sin el adaptador, ProceduralService elige la ruta adaptativa si recibe RAGService directamente; la verificación reproduce el modo keyword, no el de la demo Docker.

Conclusión: la puerta de admisión y el mapa funcionan para el fragmento revisado. El obstáculo restante es la recuperación y la relevancia entre idiomas (B17), no el mapa.

### Límites conocidos

1. La recuperación es BM25 léxico con canal dense vacío.
2. La salida de red del contenedor no está bloqueada; solo la entrada se limita a loopback.
3. Un fragmento está revisado en el mapa (KubSU, c09ae2c); las otras 44 entradas siguen con reviewed=false y source_trust 0.0 como marcador. Solo se demostró un camino complete, en generación directa con consulta en ruso; con consultas en español y el flujo completo no.
4. query_relevance es léxica y se calcula con la consulta original. Con evidencia en otro idioma (por ejemplo consulta en español y sección de registro en ruso) vale 0,0, medido. Incluso en ruso, una consulta natural sobre el albergue dio 0,31 y se abstuvo: el umbral 0,5 es estricto. Las pruebas de consultas en francés y alemán pasan porque se añadieron esas preguntas al texto del fragmento de prueba; no demuestran funcionamiento entre idiomas.
5. Umbrales 0.5 (admisión por fragmento) y 0.6 (promedio en el evaluador) sin calibrar.
6. Las URL del mapa proceden del corpus y no están verificadas externamente, salvo la de KubSU para extranjeros. La URL kubsu.ru/faq da 404; las otras entradas FAQ no tienen una página que las respalde (la página kubsu.ru/ru/node/38730 trata de albergue y becas para estudiantes en general). La portada e-mfc.ru no respalda МФЦ::0.
7. scripts/generate_procedural_examples.py no pasa la consulta al generador y ahora se abstendrá.
8. /api/search y chat no funcionan en la imagen demo (módulo ausente).
9. Defectos previos: asyncio.run dentro de un event loop en la inicialización de la base de datos (cae a memoria) y fallo del reranker por el argumento language.
10. Los mensajes del warmer no prueban carga real de pesos.
11. Las traducciones de sources_i18n (ar, en, es, fr, vi, zh) de МВД РФ::0 conservan el texto antiguo. El endpoint devuelve la caché si existe, sin comprobar hash ni fecha.
12. data/procedural/examples/migration_registration.json conserva el plazo antiguo y su manifiesto guarda el SHA-256 del JSON canónico del ejemplo. test_procedural_examples.py no compara el ejemplo con el corpus, por lo que no detecta la desactualización.
13. Cinco consultas de data/eval/benchmark.jsonl apuntan a МВД РФ::0 y algunas notas conservan el plazo antiguo o el УФМС. Los resultados de evaluación versionados registran commit, hash del benchmark y 44 chunks, pero no el hash del contenido del corpus: son válidos para el corpus que evaluaron, no para el modificado.
14. La prueba de 65 consultas es una simulación de fusión de rankings con datos sintéticos; describirla en la tesis como prueba del mecanismo, no como evaluación de recuperación sobre el corpus real.
15. En el equipo Windows del autor (core.autocrlf=true) falla la prueba de hash de benchmark_extended.jsonl por terminaciones CRLF; ver B23.

## Tareas pendientes

### Línea B (demo)

- B08: documentar comandos y límites de la demo.
- B10 (opcional): job de CI que solo construya la imagen.
- B11: demostrar el camino complete con registro migratorio en el flujo completo y con consulta en español. Parcial: demostrado en generación directa con consulta en ruso. Depende de B17.
- B12: decidir qué hacer con el feedback ficticio del volumen.
- B13 (opcional): limpieza de la imagen alpine y del archivo de entorno local.
- B14: HECHO (20bb45d). Confianza separada en source_trust y query_relevance.
- B15: HECHO (20bb45d). Mapa curado con filtrado por tipo de trámite.
- B16: incluir source_acquisition_orchestrator.py y backend/procedural/evidence_map.json en .dockerignore y Dockerfile.demo; reconstruir y comprobar importación. Sin esto, una imagen nueva no contendría el mapa (sistema vacío, abstención). Commit separado. Requiere autorización de edición y reconstrucción.
- B17: recuperación y relevancia multilingües. Dos partes medidas. (a) Relevancia: query_relevance vale 0,0 para consultas en español contra la sección en ruso; opciones: calcularla contra variantes de la consulta en el idioma del fragmento. (b) Recuperación: la sección no aparece entre los 7 candidatos de la consulta 3 y ocupa la posición 12 de 12 en la consulta 4; opciones: ampliar top_k antes del filtro, recuperar también con la consulta traducida. Además, evaluar el umbral 0,5 (la consulta 2 en ruso dio 0,31). Requiere diseño y autorización; prioridad alta.
- B18: parcial. HECHO para "КубГУ (иностранные студенты)::0" (c09ae2c). Pendiente, trabajo del autor: МВД РФ::0 y МФЦ::0 siguen sin revisar; FAQ::1 no se revisa (URL 404 y contenido redundante).
- B18a: HECHO (abeb10f). Texto ruso de МВД РФ::0 corregido.
- B19: ejemplo procedimental y script. Actualizar data/procedural/examples/migration_registration.json y recalcular el hash de manifest.json; adaptar scripts/generate_procedural_examples.py al nuevo generador (pasar la consulta). Requiere autorización.
- B20: regenerar las traducciones de МВД РФ::0 (ar, en, es, fr, vi, zh) con backend/scripts/pretranslate_sources.py, que usa Google Translate y requiere red y --force; autorización de red aparte.
- B21: HECHO (b470af9). Fuente nueva de KubSU, corpus v2 y benchmark fijado en v1.
- B22 (opcional): campo de unidad para los plazos (laborables o naturales) en el paso procedimental, si se necesita un valor numérico.
- B23: terminaciones de línea de data/eval. Añadir un .gitattributes que fije LF para data/eval y renormalizar esos archivos, de modo que la prueba de hash pase también en Windows. Commit separado; requiere autorización.

### Línea A (feedback)

- A01: definir el uso (demostración, autoevaluación o evaluación con participantes).
- A02: revisar el recorrido recomendación, valoración y resumen.
- A03 (opcional): interfaz de evaluación.
- A05: ejecutar y analizar la evaluación.

### Auxiliares

- M01: snapshots de test_multilingual_universities.py para CI.
- M02: validar la suite completa.
- M03: warnings de NumPy y python-multipart.
- M04: avisos de Node 20 y migración de ubuntu-latest.
- M07: defecto de asyncio.run en la inicialización de la base de datos.
- M08: reranker no admite el argumento language.
- M09: ejecutar la demo en equipos con RAM limitada.

## Orden propuesto

1. B17: relevancia y recuperación multilingües (prioridad alta).
2. B16: empaquetado, en commit separado.
3. Repetir la consulta de registro migratorio en el flujo completo hasta obtener complete con citas válidas (B11).
4. B23, B19, B20, B18 para МВД РФ::0 y МФЦ::0, y los 20-30 escenarios de la etapa 7, incluidos los que deben abstenerse.
5. Evaluar (etapa 8).

## Reglas de trabajo acordadas

- Las autorizaciones de edición, build/red, arranque, volúmenes, eliminación y commit/push son separadas. Las comprobaciones de red de URL requieren autorización explícita.
- No eliminar el volumen unirintegracioncultural_demo_feedback.
- No modificar main.py, enhanced_rag.py, llm_module.py, Dockerfiles ni CI existentes sin autorización explícita.
- No sobrescribir artefactos versionados de data/eval ni regenerar el benchmark sin autorización explícita.
- No inferir el estado de Git: pedir git status actualizado.
- Ningún fragmento se marca reviewed=true sin revisión humana del autor.
- Al pegar instrucciones al asistente de código, las URL pueden convertirse en enlaces Markdown dentro del texto; comprobar con grep '](http' en los archivos editados.
- Actualizar este documento al cerrar cada tarea o grupo de tareas, con confirmación previa.
