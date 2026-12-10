# Estado del proyecto y lista de tareas

Actualizado: 2026-12-10 (tercera versión). Documento de continuidad: resume lo verificado y lo pendiente. No sustituye al código ni a los tests.

## Alcance de la propuesta (módulo de recomendaciones procedimentales)

Módulo que clasifica el tipo de trámite, usa el perfil del estudiante, genera pasos con documentos, plazos, organismo y fuente oficial, verifica evidencias y se abstiene o pide aclaración cuando no hay base suficiente.

## Estado por etapa del plan

| Etapa | Estado | Evidencia |
|---|---|---|
| 1. Tipos de trámite prioritarios | Parcial | Categorías en feedback: visa, registration, enrollment, housing, migration, other. Falta confirmar con el tutor. |
| 2. Estructura de recomendaciones | Hecha | Esquema con pasos, plazo, avisos, información faltante y preguntas de aclaración. |
| 3. Clasificación del trámite | Hecha | Consulta de prueba clasificada como visa. |
| 4. Generación de pasos | Parcial | Control de admisión implementado (commit 20bb45d). Sin respuesta complete todavía: el mapa de evidencia está sin revisar y la sección de registro no llega a los candidatos. |
| 5. Verificación de evidencias por paso | Hecha como control | Puerta fail-closed: un fragmento solo es admisible si el mapa lo marca revisado. Sin caso que la supere. |
| 6. Integración con el perfil | Parcial | La API acepta profile y context y pide datos faltantes. Sin respuesta que varíe según perfil. |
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

Corrección a la descripción previa del registro de fuentes: las cuatro entradas de data/source_registry.json tienen estado stale (mvd_foreigners, 7 fallos) o unreachable, sin versión activa ni descarga exitosa, y sus URLs son páginas de inicio. La rehidratación solo carga fuentes con estado active, así que el corpus efectivo es el del código (44 secciones).

## B14 y B15 implementados (commit 20bb45d)

Decisiones del autor: B14 con opciones A y C como campos separados; B15 con mapa curado.

- source_trust: confianza curada de la fuente, leída de backend/procedural/evidence_map.json. Nunca se deriva del ranking.
- query_relevance: relevancia por fragmento calculada solo con título, contenido y fuente (cobertura de términos de la consulta, entidades y slots del tipo de trámite). La puntuación RRF queda excluida.
- Admisión fail-closed: un fragmento solo es admisible si el mapa lo marca reviewed=true con título, URL y tipo de trámite coincidentes, revisor, justificación, fecha y confianza finita entre 0 y 1, y además source_trust >= 0.5 y query_relevance >= 0.5 (hipótesis sin calibrar).
- evidence_confidence del paso = min(source_trust, query_relevance); source_trust y query_relevance son campos opcionales nuevos del paso.
- Mapa ausente, ilegible o inválido: se registra el motivo y se usa un mapa vacío (el sistema se abstiene, no falla).
- Los fragmentos rechazados generan una advertencia agregada sin contenido ni URLs.
- El evaluador mantiene su umbral de 0.6 sobre el promedio de evidencia de los pasos; no se alinearon los umbrales por falta de calibración.

Medido con BM25 real, k=60, consulta "registro migratorio estudiante extranjero": los cinco candidatos fueron prórroga de visa, tarjeta migratoria, cuenta bancaria y dos de telefonía móvil; ninguno es admisible y el resultado es abstained con no_admissible_evidence_for_procedure_type. La sección "Регистрация по месту пребывания" no aparece entre los candidatos. El fragmento bancario obtuvo la query_relevance más alta (0.83), de modo que la heurística sin el mapa curado no basta.

Pruebas: 76 pasadas por ejecución propia del autor antes del retoque; 85 pasadas según el informe de la herramienta tras el retoque (no re-ejecutadas por el autor).

### Límites conocidos

1. La recuperación es BM25 léxico con canal dense vacío.
2. La salida de red del contenedor no está bloqueada; solo la entrada se limita a loopback.
3. Con el código actual no se demostró una respuesta complete: el mapa de evidencia tiene las 44 entradas sin revisar (reviewed=false, source_trust 0.0 como marcador).
4. query_relevance es léxica y se calcula con la consulta original. Con evidencia en otro idioma (por ejemplo consulta en español y sección de registro en ruso) será baja. Las pruebas de consultas en francés y alemán pasan porque se añadieron esas preguntas al texto del fragmento de prueba; no demuestran funcionamiento entre idiomas.
5. Umbrales 0.5 (admisión por fragmento) y 0.6 (promedio en el evaluador) sin calibrar.
6. Las URL del mapa proceden del corpus y no están verificadas externamente. Una comprobación realizada por la herramienta de código informó 404 para kubsu.ru/faq y fallos de acceso en otras; el resultado depende del cliente (kubsu.ru respondió en otra consulta), por lo que no cuenta como verificación.
7. scripts/generate_procedural_examples.py no pasa la consulta al generador y ahora se abstendrá; no se adaptó por estar fuera del alcance autorizado.
8. /api/search y chat no funcionan en la imagen demo (módulo ausente).
9. Defectos previos: asyncio.run dentro de un event loop en la inicialización de la base de datos (cae a memoria) y fallo del reranker por el argumento language.
10. Los mensajes del warmer no prueban carga real de pesos.

## Tareas pendientes

### Línea B (demo)

- B08: documentar comandos y límites de la demo.
- B10 (opcional): job de CI que solo construya la imagen.
- B11: demostrar el camino complete con registro migratorio. Depende de B17 y B18.
- B12: decidir qué hacer con el feedback ficticio del volumen.
- B13 (opcional): limpieza de la imagen alpine y del archivo de entorno local.
- B14: HECHO (20bb45d). Confianza separada en source_trust y query_relevance.
- B15: HECHO (20bb45d). Mapa curado con filtrado por tipo de trámite.
- B16: incluir source_acquisition_orchestrator.py y backend/procedural/evidence_map.json en .dockerignore y Dockerfile.demo; reconstruir y comprobar importación. Sin esto, una imagen nueva no contendría el mapa (sistema vacío, abstención). Commit separado. Requiere autorización de edición y reconstrucción.
- B17: recuperación y relevancia multilingües. La sección de registro no llega a los candidatos con consulta en español y query_relevance se calcula con la consulta original. Opciones a evaluar: ampliar top_k antes del filtro, recuperar también con la consulta traducida y calcular la relevancia contra las variantes de consulta. Requiere diseño y autorización.
- B18: revisión humana del mapa de evidencia para registro migratorio: confirmar con la fuente oficial plazo, documentos y organismo antes de marcar reviewed=true y fijar source_trust. Trabajo del autor.
- B19: adaptar scripts/generate_procedural_examples.py al nuevo generador. Fuera del alcance anterior; requiere autorización.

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

1. B18 en paralelo con B17: curar el mapa y resolver la recuperación multilingüe.
2. B16: empaquetado, en commit separado.
3. Repetir la consulta de registro migratorio hasta obtener complete con citas válidas.
4. B19 y los 20-30 escenarios de la etapa 7, incluidos los que deben abstenerse.
5. Evaluar (etapa 8).

## Reglas de trabajo acordadas

- Las autorizaciones de edición, build/red, arranque, volúmenes, eliminación y commit/push son separadas. Las comprobaciones de red de URL requieren autorización explícita.
- No eliminar el volumen unirintegracioncultural_demo_feedback.
- No modificar main.py, enhanced_rag.py, llm_module.py, Dockerfiles ni CI existentes sin autorización explícita.
- No inferir el estado de Git: pedir git status actualizado.
- Ningún fragmento se marca reviewed=true sin revisión humana del autor.
- Actualizar este documento al cerrar cada tarea o grupo de tareas, con confirmación previa.
