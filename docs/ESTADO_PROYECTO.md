# Estado del proyecto y lista de tareas

Actualizado: 2026-12-10. Documento de continuidad: resume lo verificado y lo pendiente. No sustituye al código ni a los tests.

## Alcance de la propuesta (módulo de recomendaciones procedimentales)

Módulo que clasifica el tipo de trámite, usa el perfil del estudiante, genera pasos con documentos, plazos, organismo y fuente oficial, verifica evidencias y se abstiene o pide aclaración cuando no hay base suficiente.

## Estado por etapa del plan

| Etapa | Estado | Evidencia |
|---|---|---|
| 1. Tipos de trámite prioritarios | Parcial | Categorías en feedback: visa, registration, enrollment, housing, migration, other. Falta confirmar con el tutor. |
| 2. Estructura de recomendaciones | Hecha | Esquema con pasos, plazo, avisos, información faltante y preguntas de aclaración. |
| 3. Clasificación del trámite | Hecha | Consulta de prueba clasificada como visa. |
| 4. Generación de pasos | Parcial | Con el corpus actual la demo devolvió abstained con 0 pasos. |
| 5. Verificación de evidencias por paso | Hecha como control | La abstención citó insufficient_step_evidence e invalid_or_missing_citations. Sin caso que la supere. |
| 6. Integración con el perfil | Parcial | La API acepta profile y context y pide datos faltantes. Sin respuesta que varíe según perfil. |
| 7. 20-30 escenarios de prueba | Sin demostrar | |
| 8. Evaluación de calidad | Parcial | Backend de feedback probado (200, duplicado 409, persistencia). Sin evaluación con usuarios. |
| 9. Texto de la tesis | Pendiente | |
| 10. Revisión final y defensa | Pendiente | |

## Demo Docker (línea B)

Verificado el 2026-12-10 en entorno local:

- Imagen backend de 329 MB, sin torch ni sentence_transformers.
- Puerto enlazado a 127.0.0.1:8000, modo keyword, scheduler desactivado.
- /health responde 200; /api/procedural con consulta incompleta devuelve needs_clarification.
- Feedback: envío 200, duplicado 409, resumen 0 a 1.
- Persistencia: total_feedbacks 1 tras recrear el contenedor con el volumen intacto.
- Consulta con contexto (Colombia, visa de estudiante): abstained, retrieval_mode adaptive_weighted_rrf, 0 pasos.

### Límites conocidos

1. La recuperación es BM25 léxico con canal dense vacío.
2. La salida de red del contenedor no está bloqueada; solo la entrada se limita a loopback.
3. Con el corpus actual no se demostró una respuesta complete.
4. El registro de fuentes tiene cuatro entradas inactivas y sin versión activa.
5. Defectos previos: asyncio.run dentro de un event loop en la inicialización de la base de datos (cae a memoria) y fallo del reranker por el argumento language.
6. Los mensajes del warmer no prueban carga real de pesos.

## Tareas pendientes

### Línea B (demo)

- B08: documentar comandos y límites de la demo.
- B10 (opcional): job de CI que solo construya la imagen.
- B11: demostrar el camino complete con una consulta con fuentes oficiales activas.
- B12: decidir qué hacer con el feedback ficticio del volumen.
- B13 (opcional): limpieza de la imagen alpine y del archivo de entorno local.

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

1. Elegir una consulta realista (por ejemplo, registro migratorio) y cargar sus fuentes oficiales como versión activa hasta obtener complete con citas válidas.
2. Construir los 20-30 escenarios de la etapa 7, incluidos los que deben abstenerse.
3. Evaluar (etapa 8).

## Reglas de trabajo acordadas

- Las autorizaciones de edición, build/red, arranque, volúmenes, eliminación y commit/push son separadas.
- No eliminar el volumen unirintegracioncultural_demo_feedback.
- No modificar main.py, enhanced_rag.py, llm_module.py, Dockerfiles ni CI existentes sin autorización explícita.
- No inferir el estado de Git: pedir git status actualizado.
