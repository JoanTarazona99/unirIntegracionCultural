# Estado del proyecto y lista de tareas

Actualizado: 2026-12-10 (segunda versión). Documento de continuidad: resume lo verificado y lo pendiente. No sustituye al código ni a los tests.

## Alcance de la propuesta (módulo de recomendaciones procedimentales)

Módulo que clasifica el tipo de trámite, usa el perfil del estudiante, genera pasos con documentos, plazos, organismo y fuente oficial, verifica evidencias y se abstiene o pide aclaración cuando no hay base suficiente.

## Estado por etapa del plan

| Etapa | Estado | Evidencia |
|---|---|---|
| 1. Tipos de trámite prioritarios | Parcial | Categorías en feedback: visa, registration, enrollment, housing, migration, other. Falta confirmar con el tutor. |
| 2. Estructura de recomendaciones | Hecha | Esquema con pasos, plazo, avisos, información faltante y preguntas de aclaración. |
| 3. Clasificación del trámite | Hecha | Consulta de prueba clasificada como visa. |
| 4. Generación de pasos | Bloqueada por defecto diagnosticado | Con la demo, la generación devuelve abstained con 0 pasos. Causa medida en B11 (ver abajo). |
| 5. Verificación de evidencias por paso | Hecha como control | La abstención se comporta de forma fail-closed. Sin caso que la supere. |
| 6. Integración con el perfil | Parcial | La API acepta profile y context y pide datos faltantes. Sin respuesta que varíe según perfil. |
| 7. 20-30 escenarios de prueba | Sin demostrar | |
| 8. Evaluación de calidad | Parcial | Backend de feedback probado (200, duplicado 409, persistencia). Sin evaluación con usuarios. |
| 9. Texto de la tesis | Pendiente | |
| 10. Revisión final y defensa | Pendiente | |

## Demo Docker (línea B)

Verificado el 2026-12-10 en entorno local:

- Imagen backend de 329 MB, sin torch ni sentence_transformers. BM25 (rank_bm25) está instalado.
- Puerto enlazado a 127.0.0.1:8000, modo keyword, scheduler desactivado.
- /health responde 200; /api/procedural con consulta incompleta devuelve needs_clarification.
- Feedback: envío 200, duplicado 409, resumen 0 a 1.
- Persistencia: total_feedbacks 1 tras recrear el contenedor con el volumen intacto.
- Consultas con contexto (Colombia, visa de estudiante): abstained, retrieval_mode adaptive_weighted_rrf, 0 pasos, warnings vacío.

## Diagnóstico B11 (2026-12-10)

Objetivo: lograr una respuesta complete para registro migratorio.

Medido en el contenedor:

- La recuperación clásica devuelve 11 resultados con evidencia suficiente (score 0.934).
- La recuperación adaptativa devuelve 5 fragmentos por BM25; dense devuelve 0 (no disponible en la imagen).
- Los fragmentos renderizados traen source_url, título e id, pero su campo relevance vale aproximadamente 0.0159-0.0164 (puntuación RRF por rango).
- ProcedureGenerator exige confianza >= 0.5 en todos los pasos; con esos valores devuelve abstained, insufficient_step_evidence, 0 pasos y sin advertencias.

Conclusión: el defecto está en el uso de una puntuación de ranking RRF como confianza de evidencia. Es estructural: un valor basado en rango no puede alcanzar 0.5 con la configuración por defecto. Los tests existentes no lo detectan porque usan fixtures con relevance 0.9 o evidence_confidence fijo.

Riesgo asociado: los tres primeros fragmentos recuperados para la consulta de registro migratorio fueron prórroga de visa, tarjeta de migración y apertura de cuenta bancaria. Corregir solo el umbral produciría pasos mezclados de trámites distintos. Hace falta además filtrar la evidencia por tipo de trámite.

Hallazgo de empaquetado: la imagen demo no contiene source_acquisition_orchestrator.py (Dockerfile.demo copia una lista explícita y .dockerignore lo excluye). Rompe /api/search y el chat (ModuleNotFoundError en search_and_generate); no afecta al flujo procedural.

Corrección a la descripción previa del registro de fuentes: las cuatro entradas de data/source_registry.json no están simplemente inactivas; su estado es stale (mvd_foreigners, 7 fallos) o unreachable, sin versión activa ni descarga exitosa, y sus URLs son páginas de inicio. La rehidratación solo carga fuentes con estado active, así que el corpus efectivo es el del código (44 secciones).

### Límites conocidos

1. La recuperación es BM25 léxico con canal dense vacío.
2. La salida de red del contenedor no está bloqueada; solo la entrada se limita a loopback.
3. Con el código actual no se demostró una respuesta complete (defecto de confianza descrito arriba).
4. El registro de fuentes no aporta evidencia activa (ver corrección arriba).
5. Defectos previos: asyncio.run dentro de un event loop en la inicialización de la base de datos (cae a memoria) y fallo del reranker por el argumento language.
6. Los mensajes del warmer no prueban carga real de pesos.
7. /api/search y chat no funcionan en la imagen demo (módulo ausente).

## Tareas pendientes

### Línea B (demo)

- B08: documentar comandos y límites de la demo.
- B10 (opcional): job de CI que solo construya la imagen.
- B11: demostrar el camino complete con registro migratorio. Diagnóstico hecho; falta la corrección.
- B12: decidir qué hacer con el feedback ficticio del volumen.
- B13 (opcional): limpieza de la imagen alpine y del archivo de entorno local.
- B14: separar la confianza de evidencia de la puntuación de ranking en generator.py y su integración en procedural_service.py, con prueba que use recuperación y renderizado adaptativo reales. Requiere autorización de edición.
- B15: filtrar la evidencia por tipo de trámite antes de generar pasos (evita mezclar visa, banco y migración). Requiere diseño y autorización.
- B16: incluir source_acquisition_orchestrator.py en .dockerignore y Dockerfile.demo, y comprobar la importación en imagen reconstruida. Requiere autorización de edición y reconstrucción.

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

1. B14 y B15: corregir confianza y filtrado por tipo de trámite, con prueba integrada.
2. B16: empaquetado, en commit separado.
3. Repetir la consulta de registro migratorio hasta obtener complete con citas válidas.
4. Construir los 20-30 escenarios de la etapa 7, incluidos los que deben abstenerse.
5. Evaluar (etapa 8).

## Reglas de trabajo acordadas

- Las autorizaciones de edición, build/red, arranque, volúmenes, eliminación y commit/push son separadas.
- No eliminar el volumen unirintegracioncultural_demo_feedback.
- No modificar main.py, enhanced_rag.py, llm_module.py, Dockerfiles ni CI existentes sin autorización explícita.
- No inferir el estado de Git: pedir git status actualizado.
- Actualizar este documento al cerrar cada tarea o grupo de tareas, con confirmación previa.
