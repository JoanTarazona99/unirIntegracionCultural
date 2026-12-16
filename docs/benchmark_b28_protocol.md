# B28: protocolo de escenarios sintéticos

Este conjunto es exploratorio: los escenarios son sintéticos y no sustituyen
consultas reales de estudiantes. La revisión de los modelos no es anotación
humana independiente; la decisión final corresponde a una sola persona, el
usuario. No se convierte en el benchmark oficial ni modifica B3 o reviewed_114.
No incluye casos negativos; su evaluación queda para un posible B28b.

## Alcance y reparto

Se preparan 30 escenarios con al menos un fragmento relevante cada uno:
10 por idioma y entre uno y cuatro por categoría. Un caso ambiguo admite más
de una lectura, pero tiene fragmentos relevantes claros. La comprobación de
esa condición requiere revisión; no se deduce automáticamente del esquema.

| Categoría | es | en | ru |
|---|---:|---:|---:|
| admin | 1 | 1 | 0 |
| communication | 1 | 0 | 1 |
| cultural_adaptation | 0 | 1 | 1 |
| documents | 1 | 1 | 0 |
| education | 1 | 0 | 1 |
| finance | 0 | 1 | 1 |
| food | 1 | 1 | 0 |
| health | 1 | 0 | 1 |
| housing | 0 | 1 | 1 |
| language | 1 | 1 | 0 |
| legal_rights | 1 | 0 | 1 |
| migration | 0 | 1 | 1 |
| safety | 1 | 1 | 0 |
| scholarships | 1 | 0 | 1 |
| transport | 0 | 1 | 0 |
| visa | 0 | 0 | 1 |
| **Total** | **10** | **10** | **10** |

Se proponen cuatro casos ambiguos: admin en es, documents en en, housing en ru
y migration en en; los demás serían normales. Es una planificación, no una
afirmación de que existan consultas o anotaciones.

## Instantánea

La instantánea `data/eval/b28/corpus_snapshot.jsonl` reproduce la biblioteca
medida en una copia aislada de 809c6e9. Su manifiesto registra el SHA-256,
el commit, la fecha, los fragmentos y los caracteres de contenido. Se construyó
con la guarda original y sin excepciones, cargando `chunks.py` por ruta: no se
importaron torch, sentence_transformers, transformers ni requests. Todos los
IDs relevantes de reviewed_114 estaban presentes. Las herramientas de uso
habitual y sus pruebas leen la instantánea, no reconstruyen la biblioteca.
El script `backend/eval/generate_b28_snapshot.py` conserva la lógica del generador y se ejecuta solo en una copia aislada con la guarda.
Una instantánea no prueba que el corpus siga igual en commits posteriores.

## Revisión

1. Gemini 4 Neon genera propuestas a partir del paquete de generación y del
   corpus completo. El usuario guarda el prompt exacto y registra su SHA-256,
   el modelo y la fecha. Los perfiles son sintéticos.
2. Claude Sonnet 5.5 recibe un paquete ciego con consultas, instrucciones y el
   corpus, sin categoría, tipo ni propuesta del generador.
   El usuario guarda el prompt exacto y registra su hash, modelo y fecha.
3. Solo si hay desacuerdo, Grok 4.7 puede recibir consulta, corpus y ambas
   propuestas. Se guardan el prompt y su hash, modelo y fecha. Alternativamente,
   el usuario puede decidir sin desempate registrando su motivo. El usuario decide
   los fragmentos finales, tanto si acepta una propuesta como si escoge otra lista válida.

Los paquetes miden como máximo 60.000 caracteres cada uno. Si se dividen por
fuente, hay que revisar **todos** antes de emitir una propuesta: el programa
muestra también el SHA-256 de la concatenación de los paquetes en orden. Los
prompts exactos deben archivarse fuera de los resultados del sistema y mantenerse
disponibles para auditar sus hashes. No se registran perfiles o consultas reales.

## Registro e importación

`b28_scenarios.jsonl` es el registro maestro; el archivo
`b28_scenarios.template.jsonl` está vacío y no contiene escenarios de ejemplo.
Se importa una lista JSON de objetos; los registros nuevos necesitan
`scenario_id`, `language`, `category`, `case_type`, `profile`, `query_text`,
`generator_model`, `generator_date`, `generator_intended_targets` y
`generator_prompt_sha256`. El usuario añade el hash del paquete exacto a la
respuesta del generador antes de importarla. Las fechas usan `AAAA-MM-DD` y
los hashes son SHA-256 hexadecimales en minúsculas.
El campo `profile` es texto sintético no vacío.

Una actualización identifica el registro mediante `scenario_id` y añade los
campos de la etapa: `blind_reviewer_model`, `blind_reviewer_date`,
`blind_reviewer_targets`, `blind_reviewer_prompt_sha256`, `agreement` y
`review_status="revisado"`, tanto si hay acuerdo como si no. En un desacuerdo
revisado, el desempate y el motivo pueden permanecer pendientes. Para decidir
un desacuerdo se requiere o bien un motivo escrito por el usuario en
`disagreement_reason`, o bien los cinco campos `tiebreak_model`,
`tiebreak_date`, `tiebreak_targets`, `tiebreak_prompt_sha256` y
`tiebreak_reason` (motivo del modelo, distinto del motivo del usuario). Para decidir,
se añaden `final_targets`,
`final_decision_by="usuario"`, `final_decision_date` y
`review_status="decidido"`. Los targets son
listas no vacías de IDs únicos de la instantánea. Los modelos de las etapas
deben ser distintos. Los campos ausentes de etapas futuras permanecen nulos.
Los valores ya registrados no se sustituyen; una decisión final es inmutable.
`borrador` contiene únicamente la propuesta del generador; `revisado` incorpora
la revisión ciega y `decidido` incorpora la decisión final del usuario.

Desde la raíz, con el intérprete configurado del proyecto:

```powershell
venv311\Scripts\python.exe backend\eval\b28.py validate
venv311\Scripts\python.exe backend\eval\b28.py packet generation --output-dir <directorio-nuevo>
venv311\Scripts\python.exe backend\eval\b28.py import <respuesta.json>
venv311\Scripts\python.exe backend\eval\b28.py packet blind --scenario-id <id> --output-dir <directorio-nuevo>
venv311\Scripts\python.exe backend\eval\b28.py packet blind --all-scenarios --output-dir <directorio-nuevo>
venv311\Scripts\python.exe backend\eval\b28.py packet tiebreak --scenario-id <id> --output-dir <directorio-nuevo>
venv311\Scripts\python.exe backend\eval\b28.py packet tiebreak --all-scenarios --output-dir <directorio-nuevo>
venv311\Scripts\python.exe backend\eval\b28.py export
```

Los paquetes no se sobrescriben. El importador rechaza lotes inválidos sin
modificar el maestro y compara consultas mediante NFKC, casefold y espacios
normalizados con el conjunto extendido, reviewed_114 y el propio B28. El
exportador exige 30 decisiones, la distribución de idiomas y los límites por
categoría; no sobrescribe un benchmark existente. Incluye la procedencia dentro
de `metadata`, que el cargador conserva, y marca los registros como no elegibles
para métricas oficiales. No ejecuta el recuperador.
El paquete conjunto de desempate incluye solo desacuerdos revisados, ordenados
por `scenario_id`, y alterna las propuestas A/B entre generador y revisor.

Tras una evaluación autorizada, `backend/eval/b28_postprocess.py` procesa el
informe JSON guardado, sin ejecutar recuperación. Exige `B28_COMMIT` con el
hash completo, un informe con corte de al menos 10 y métodos completados;
verifica los hashes y el registro antes de escribir en un directorio nuevo
fuera de `data/eval/b28`. Ejemplo:

```powershell
venv311\Scripts\python.exe backend\eval\b28_postprocess.py --results-dir <resultados> --output-dir <directorio-nuevo>
```

La salida contiene JSON, CSV y Markdown exploratorios; «ausente» significa
que el destino no aparece en el ranking guardado, no en todo el corpus.

## Contradicciones detectadas en el corpus

Observaciones comunicadas por Grok 4.7 durante el desempate y comprobadas contra
el texto de los fragmentos el 2026-12-15, salvo donde se indica discrepancia parcial:

- **S21 — discrepancia parcial (alcance distinto entre ГУВМ::2 y МВД РФ::2).** МВД РФ::2 dice máximo 20 h semanales durante clases; ГУВМ::2 dice que se puede trabajar sin patente solo en la propia universidad o en vacaciones. Fuente: desempate Grok 4.7.
- **S30 — comprobada contra el texto de los fragmentos el 2026-12-15.** El plazo de antelación (20 días frente a 1 mes) y el lugar de trámite (universidad frente a МФЦ) no coinciden entre ГУВМ::1 y МВД РФ::1. МВД РФ::1 menciona УФМС, nombre obsoleto. Fuente: desempate Grok 4.7.
- **S18 — comprobada contra el texto de los fragmentos el 2026-12-15.** Toque de queda 23:00-07:00 (FAQ::2) frente a 23:00-06:00 (КубГУ::1). Costo 150-300 (FAQ::2) frente a 200-300 (КубГУ::1). Fuente: desempate Grok 4.7.
- **S19 — comprobada contra el texto de los fragmentos el 2026-12-15.** FAQ::4 tiene los niveles del ТРКИ mal etiquetados. Fuente: desempate Grok 4.7.
- **S16 — comprobada contra el texto de los fragmentos el 2026-12-15.** FAQ::3 (póliza de pago, 5000-8000 руб.) contradice a МФЦ::1 (ОМС gratis, 1 día). Fuente: desempate Grok 4.7.

## Congelación

Una vez que el usuario decide los 30 escenarios, el conjunto se congela y no
se usa para ajustar el sistema. Se evalúa una sola vez tras esa decisión; las
herramientas de preparación no ejecutan esa evaluación ni pueden impedir por
sí solas una ejecución posterior. La ausencia de casos negativos impide medir
rechazo de consultas sin respuesta. La revisión final por una sola persona limita
la independencia y no permite estimar acuerdo entre personas.
