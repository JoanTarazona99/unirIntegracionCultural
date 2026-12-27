# Lanzador para la evaluación exploratoria multilingüe

Este lanzador no autoriza una evaluación. El candidato y el SHA de ejecución
requieren aprobaciones separadas. B28 y B29-c no forman parte del flujo.

El inventario del modelo debe existir y haber sido aceptado antes de ejecutar.
Es un JSON UTF-8 con rutas relativas al directorio explícito del snapshot,
separadas por `\` (escritas como `\\` en JSON), y SHA-256 en minúsculas:

```json
{
  "schema_version": 1,
  "files": {
    "config.json": "<sha256>",
    "1_Pooling\\config.json": "<sha256>",
    "model.safetensors": "<sha256>"
  }
}
```

El ejemplo no es un inventario completo. Debe enumerar exactamente todos los
archivos; el lanzador rechaza entradas ausentes o adicionales, hashes distintos,
enlaces y puntos de unión. Comprueba la ruta original local, sus antepasados y
descendientes, y rechaza componentes `..` y puntos de redirección. Si no puede
inspeccionar un directorio, aborta. El SHA-256 del archivo de inventario se
proporciona por separado. `--accept-model-inventory` expresa su aceptación
explícita; el lanzador no genera ni acepta automáticamente su propia referencia.

La comprobación de hashes no vuelve inmutable el directorio: sus archivos o
rutas pueden cambiar entre la verificación y su carga. Es necesario proteger el
snapshot frente a modificaciones concurrentes mediante controles externos.

Tras las aprobaciones, con el intérprete neuronal dedicado y un árbol limpio,
la forma de invocación es:

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
& 'C:\venvs\unirIntegracionCultural\venv-rag-eval-probe\Scripts\python.exe' `
  backend\eval\run_multilingual_60.py `
  --candidate '<ruta-absoluta-candidato>' --candidate-sha256 '<sha256>' `
  --snapshot '<ruta-absoluta-instantanea>' --snapshot-sha256 '<sha256>' `
  --model-snapshot '<directorio-absoluto-modelo>' `
  --model-inventory '<ruta-absoluta-inventario>' --model-inventory-sha256 '<sha256>' `
  --accept-model-inventory --approved-execution-sha '<sha-completo-aprobado>' `
  --output '<directorio-final-nuevo-fuera-del-repositorio>'
```

La orden no se ha ejecutado con el candidato ni el modelo reales. El programa
comprueba el intérprete, `main`, HEAD, limpieza y hashes. Desactiva la
inicialización semántica de la biblioteca, reconstruye una sola vez el corpus
y compara los bytes canónicos con la instantánea antes de construir cualquier
recuperador. Usa esos mismos fragmentos y la ruta explícita del modelo para
`keyword`, `bm25`, `dense` y `hybrid`, con corte 10, sin reranker ni bootstrap.

La publicación requiere cuatro resultados completos, 60 IDs únicos por
método, 20 por idioma, activación densa y ausencia de fallback observado. Se
crea `<directorio-final>.staging` únicamente si ambas rutas están disponibles.
Se validan los seis artefactos y se renombra el directorio en Windows sin
reemplazar un destino existente. Un fallo conserva el staging diagnóstico,
si llegó a crearse, sin publicar el destino final.

Las trazas persistidas incluyen IDs, etiquetas, rankings y métricas, pero no
el texto de las consultas. La retención de esas trazas sigue sujeta a la
aprobación del flujo de evaluación. El resultado registra las limitaciones
exploratorias y las banderas de inelegibilidad oficial.

Se establecen variables offline y se bloquean interfaces de red de Python. Un
evento bloqueado provoca una señal fatal, no un error recuperable de consulta:
no se inicia otra consulta ni otro método y no se publica el resultado. Si un
componente captura incluso esa señal, se comprueba de nuevo al recuperar el
control; no se garantiza interrumpir código que no lo devuelva.
Esto no prueba aislamiento de procesos nativos ni del sistema. El resultado
indica que la actividad de red a nivel del sistema no está verificada y no
afirma `network_attempts=0`. Las pruebas con simulaciones no demuestran
disponibilidad del modelo, inferencia real ni éxito de una evaluación.
