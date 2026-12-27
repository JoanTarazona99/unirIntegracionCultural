# Lanzador exploratorio de 30 consultas

Este flujo no aprueba el candidato ni autoriza su ejecucion. Requiere una
aprobacion separada del candidato, inventario del modelo y SHA de ejecucion.
No modifica el lanzador de 60 consultas ni la CLI historica.

El lanzador recibe las mismas opciones que el lanzador de 60, mas `--protocol`
y `--protocol-sha256`, ambos obligatorios. El inventario debe estar aceptado
por separado y el modelo debe encontrarse en una ruta local explicita. Los
archivos de entrada, el corpus reconstruido y el inventario se comprueban antes
de evaluar; el corpus se compara byte a byte antes de cargar recuperadores.

El preflight de contexto de este flujo requiere la rama
`feature/neural-retrieval-evaluation`, un SHA completo aprobado que coincida
con HEAD, el indice y el arbol limpios, y el interprete neuronal dedicado.
La excepcion de usar `main` corresponde solo al flujo separado de 60 consultas.
Este control de rama y contexto no aprueba el candidato, el inventario ni la
ejecucion. Es independiente del requisito de red: para 30 se deben contar los
intentos a nivel del sistema y abortar ante cualquiera; las variables offline
y la guardia Python no demuestran `network_attempts=0`.

Valida 30 consultas, diez familias trilingues y las cuotas de categoria, tipo
y relacion. Para `joint_requirements`, cada parte debe asociarse a exactamente
un ID y la union de los IDs de las partes debe ser el conjunto etiquetado.
Cada metodo requiere 30 trazas unicas y 10 por idioma. Se exige activacion
densa en `dense` y `hybrid`, cero fallback observado y ausencia de reranker.

El JSON incluye `protocol_scoring` y sus resultados por consulta, idioma,
familia, categoria, tipo y relacion. `success_at_10` es distinto de Recall@10:
una alternativa basta, mientras que una respuesta conjunta exige todos los IDs.
Los resultados familiares incluyen las tres variantes, recuento y promedio,
sin convertirlos en tres intenciones independientes ni fijar un umbral de exito
familiar. Las metricas convencionales se conservan por separado. El JSON y los
cinco artefactos habituales se escriben y validan en staging antes de publicar;
el CSV de trazas se contrasta campo por campo y en orden con la proyeccion
del informe validado, incluidas cabecera, filas y claves unicas;
el resultado no contiene el texto de las consultas ni de los fragmentos. Si
falla la escritura o validacion puede quedar staging diagnostico, sin publicar
el directorio final.

La guardia bloquea interfaces Python concretas, no demuestra aislamiento de
red del sistema ni de codigo nativo. La verificacion de hashes no garantiza la
inmutabilidad de los archivos entre verificacion y carga. La retencion de
trazas y cualquier ejecucion real requieren aprobaciones adicionales.
