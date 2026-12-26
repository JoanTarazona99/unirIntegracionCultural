# Informe exploratorio de recuperación léxica B28

**Exploratorio, no oficial. Los 30 registros llevan
`official_evaluation_eligible=False` y `used_for_official_metrics=False`.
No usar para ajustar el recuperador sobre B28.**

Los escenarios son sintéticos, revisados con asistencia de modelos y decididos
por el usuario; no constituyen una anotación humana independiente ni una
evaluación confirmatoria. Véase el [protocolo B28](benchmark_b28_protocol.md).

## Procedencia

- Fecha del informe: 2026-12-26. Ejecución: 2026-12-25 23:48:28 UTC.
- Commit de evaluación: `e1f9ead6449a7bc48618a1bc07077c0b6598c543`.
- Métodos `keyword` y `bm25`, ambos `completed` sin errores; cortes 3, 5 y 10;
  semilla 42; sin bootstrap. Una sola ejecución.
- Semántica, búsqueda externa y LLM desactivados; ejecución sin red bajo guarda
  de auditoría de Python, que no constituye aislamiento del sistema operativo.
- Corpus: 45 fragmentos de 19 fuentes. El corpus vivo coincide registro por
  registro con la instantánea; su representación canónica tiene el hash de
  la tabla. La comparación no ejecutó el recuperador ni cargó modelos.
- En el JSON original el commit figura como `null`: la guarda bloqueó la
  consulta interna a Git. El commit real se registró mediante `B28_COMMIT`
  y figura en el manifiesto auxiliar y el posproceso.

Los artefactos de resultados permanecen fuera del repositorio en
`C:\Users\Windows 11\b28-results\e1f9ead-lexical`. Los hashes son SHA-256
de los bytes de los archivos, salvo el corpus, identificado por su
representación canónica, que coincide con los bytes de la instantánea.

| Entrada | SHA-256 |
|---|---|
| `b28.manifest.json` | `18067a40f8bb32fbbc4c904be66f94b0486ed31444ec821168a7e1e1b2cb1540` |
| `b28_e1f9ead_lexical.json` | `9760aa35f19c77658f81ec46e0658725f390cad2f996770c18266c30d0635069` |
| `postprocess\b28_summary.json` | `dadfa3138f64b049d2edf7fc7b1d8f008c11c60adf36c1cc3c6c7d793ec214ad` |
| `postprocess\b28_summary.md` | `7e3fe45ef95bbf7009da90e55554cdc6465a1bb1382eac8113aee4296bfebf0f` |
| `postprocess\b28_summary.csv` | `0c2df0e9af0eaff612a23287ec82be6bff89b454db31ec38b35fd09a535b67d3` |
| `failure-analysis\failure_analysis.md` | `2da1d614a85695847bafcd2ba50e41379cd955ba8e099ea65851ef4f3ea3eea1` |
| `failure-analysis\failure_analysis.csv` | `c66607a471abbf4aa840b8edbe83d43e8bbc59baf87c491fd23f7ad0f6ee0bff` |
| `data\eval\b28\b28_benchmark.jsonl` | `cc1f550d21e9ed6320dee3f30fdb4ee16bd39153fede9cb5a504fa6ec691e60b` |
| Corpus canónico e instantánea `data\eval\b28\corpus_snapshot.jsonl` | `9d486576d12c434112d44f4b522bf196b37a363d21f22b349ab9cb89813fd280` |

## Resultados globales

Tablas generadas desde `postprocess\b28_summary.json`; valores redondeados a
seis decimales. Acierto indica al menos un destino recuperado, cobertura total
indica todos los destinos recuperados y MRR está truncado en el corte.

<!-- GLOBAL -->

| Método | k | n | Recall | Acierto | Cobertura total | MRR truncado | nDCG |
|---|---:|---:|---:|---:|---:|---:|---:|
| keyword | 3 | 30 | 0.530556 | 0.666667 | 0.400000 | 0.522222 | 0.477712 |
| keyword | 5 | 30 | 0.588889 | 0.666667 | 0.533333 | 0.522222 | 0.503223 |
| keyword | 10 | 30 | 0.616667 | 0.700000 | 0.533333 | 0.527778 | 0.515212 |
| bm25 | 3 | 30 | 0.466667 | 0.566667 | 0.366667 | 0.527778 | 0.472162 |
| bm25 | 5 | 30 | 0.602778 | 0.700000 | 0.500000 | 0.561111 | 0.538355 |
| bm25 | 10 | 30 | 0.611111 | 0.700000 | 0.533333 | 0.561111 | 0.542692 |

<!-- /GLOBAL -->

## Desgloses a k=10

Con 30 escenarios (1-2 por categoría), las diferencias son descriptivas, no
confirmatorias; un escenario mueve 3,3 puntos en una proporción binaria
global. En los subgrupos el efecto depende de n, y en métricas no binarias
depende también de la contribución del escenario.

<!-- GROUPS -->

### Idioma

| Método | Grupo | n | Recall@10 | Acierto@10 | Cobertura total@10 | MRR@10 | nDCG@10 |
|---|---|---:|---:|---:|---:|---:|---:|
| keyword | en | 10 | 0.450000 | 0.500000 | 0.400000 | 0.266667 | 0.293877 |
| keyword | es | 10 | 0.750000 | 0.800000 | 0.700000 | 0.650000 | 0.656843 |
| keyword | ru | 10 | 0.650000 | 0.800000 | 0.500000 | 0.666667 | 0.594915 |
| bm25 | en | 10 | 0.400000 | 0.500000 | 0.300000 | 0.275000 | 0.287853 |
| bm25 | es | 10 | 0.700000 | 0.700000 | 0.700000 | 0.583333 | 0.608828 |
| bm25 | ru | 10 | 0.733333 | 0.900000 | 0.600000 | 0.825000 | 0.731396 |

### Tipo de caso

| Método | Grupo | n | Recall@10 | Acierto@10 | Cobertura total@10 | MRR@10 | nDCG@10 |
|---|---|---:|---:|---:|---:|---:|---:|
| keyword | ambiguo | 4 | 0.125000 | 0.250000 | 0.000000 | 0.125000 | 0.096713 |
| keyword | normal | 26 | 0.692308 | 0.769231 | 0.615385 | 0.589744 | 0.579596 |
| bm25 | ambiguo | 4 | 0.000000 | 0.000000 | 0.000000 | 0.000000 | 0.000000 |
| bm25 | normal | 26 | 0.705128 | 0.807692 | 0.615385 | 0.647436 | 0.626184 |

### Categoría

| Método | Grupo | n | Recall@10 | Acierto@10 | Cobertura total@10 | MRR@10 | nDCG@10 |
|---|---|---:|---:|---:|---:|---:|---:|
| keyword | admin | 2 | 0.000000 | 0.000000 | 0.000000 | 0.000000 | 0.000000 |
| keyword | communication | 2 | 1.000000 | 1.000000 | 1.000000 | 1.000000 | 1.000000 |
| keyword | cultural_adaptation | 2 | 1.000000 | 1.000000 | 1.000000 | 0.750000 | 0.815465 |
| keyword | documents | 2 | 0.500000 | 0.500000 | 0.500000 | 0.250000 | 0.315465 |
| keyword | education | 2 | 0.333333 | 0.500000 | 0.000000 | 0.500000 | 0.305273 |
| keyword | finance | 2 | 0.750000 | 1.000000 | 0.500000 | 0.250000 | 0.359204 |
| keyword | food | 2 | 0.500000 | 0.500000 | 0.500000 | 0.250000 | 0.315465 |
| keyword | health | 2 | 1.000000 | 1.000000 | 1.000000 | 1.000000 | 1.000000 |
| keyword | housing | 2 | 0.000000 | 0.000000 | 0.000000 | 0.000000 | 0.000000 |
| keyword | language | 2 | 0.750000 | 1.000000 | 0.500000 | 0.666667 | 0.591894 |
| keyword | legal_rights | 2 | 1.000000 | 1.000000 | 1.000000 | 0.750000 | 0.825460 |
| keyword | migration | 2 | 0.250000 | 0.500000 | 0.000000 | 0.250000 | 0.193426 |
| keyword | safety | 2 | 0.500000 | 0.500000 | 0.500000 | 0.500000 | 0.500000 |
| keyword | scholarships | 2 | 0.666667 | 1.000000 | 0.500000 | 0.750000 | 0.581353 |
| keyword | transport | 1 | 1.000000 | 1.000000 | 1.000000 | 1.000000 | 0.850345 |
| keyword | visa | 1 | 1.000000 | 1.000000 | 1.000000 | 1.000000 | 1.000000 |
| bm25 | admin | 2 | 0.250000 | 0.500000 | 0.000000 | 0.125000 | 0.132034 |
| bm25 | communication | 2 | 1.000000 | 1.000000 | 1.000000 | 1.000000 | 1.000000 |
| bm25 | cultural_adaptation | 2 | 1.000000 | 1.000000 | 1.000000 | 1.000000 | 1.000000 |
| bm25 | documents | 2 | 0.000000 | 0.000000 | 0.000000 | 0.000000 | 0.000000 |
| bm25 | education | 2 | 0.500000 | 0.500000 | 0.500000 | 0.500000 | 0.483734 |
| bm25 | finance | 2 | 0.750000 | 1.000000 | 0.500000 | 0.625000 | 0.521912 |
| bm25 | food | 2 | 0.500000 | 0.500000 | 0.500000 | 0.500000 | 0.500000 |
| bm25 | health | 2 | 1.000000 | 1.000000 | 1.000000 | 1.000000 | 1.000000 |
| bm25 | housing | 2 | 0.000000 | 0.000000 | 0.000000 | 0.000000 | 0.000000 |
| bm25 | language | 2 | 1.000000 | 1.000000 | 1.000000 | 0.666667 | 0.745181 |
| bm25 | legal_rights | 2 | 1.000000 | 1.000000 | 1.000000 | 1.000000 | 0.933358 |
| bm25 | migration | 2 | 0.250000 | 0.500000 | 0.000000 | 0.125000 | 0.132034 |
| bm25 | safety | 2 | 0.500000 | 0.500000 | 0.500000 | 0.500000 | 0.500000 |
| bm25 | scholarships | 2 | 0.666667 | 1.000000 | 0.500000 | 0.750000 | 0.560100 |
| bm25 | transport | 1 | 0.500000 | 1.000000 | 0.000000 | 0.250000 | 0.264068 |
| bm25 | visa | 1 | 1.000000 | 1.000000 | 1.000000 | 1.000000 | 1.000000 |

### Perfil

| Método | Grupo | n | Recall@10 | Acierto@10 | Cobertura total@10 | MRR@10 | nDCG@10 |
|---|---|---:|---:|---:|---:|---:|---:|
| keyword | alumno de segundo año | 2 | 0.500000 | 0.500000 | 0.500000 | 0.500000 | 0.500000 |
| keyword | alumno nuevo | 8 | 0.812500 | 0.875000 | 0.750000 | 0.687500 | 0.696054 |
| keyword | new student | 6 | 0.750000 | 0.833333 | 0.666667 | 0.444444 | 0.489795 |
| keyword | second-year student | 4 | 0.000000 | 0.000000 | 0.000000 | 0.000000 | 0.000000 |
| keyword | новый студент | 2 | 0.333333 | 0.500000 | 0.000000 | 0.500000 | 0.305273 |
| keyword | студент второго курса | 8 | 0.729167 | 0.875000 | 0.625000 | 0.708333 | 0.667326 |
| bm25 | alumno de segundo año | 2 | 0.500000 | 0.500000 | 0.500000 | 0.500000 | 0.433358 |
| bm25 | alumno nuevo | 8 | 0.750000 | 0.750000 | 0.750000 | 0.604167 | 0.652695 |
| bm25 | new student | 6 | 0.583333 | 0.666667 | 0.500000 | 0.416667 | 0.435744 |
| bm25 | second-year student | 4 | 0.125000 | 0.250000 | 0.000000 | 0.062500 | 0.066017 |
| bm25 | новый студент | 2 | 0.500000 | 0.500000 | 0.500000 | 0.500000 | 0.483734 |
| bm25 | студент второго курса | 8 | 0.791667 | 1.000000 | 0.625000 | 0.906250 | 0.793312 |

<!-- /GROUPS -->

## Destinos ausentes en el top-10

Un escenario figura si falta al menos uno de sus destinos finales.

<!-- MISSING -->

- **keyword (14):** S01, S02, S08, S09, S10, S12, S14, S17, S18, S19, S23, S24, S26, S28.
- **bm25 (14):** S01, S02, S07, S08, S09, S12, S14, S17, S18, S23, S24, S26, S28, S29.
- **Unión (16):** S01, S02, S07, S08, S09, S10, S12, S14, S17, S18, S19, S23, S24, S26, S28, S29.

<!-- /MISSING -->

## Clasificación cualitativa

Clasificación propuesta por el usuario a partir del análisis descriptivo; las
causas son interpretaciones, no relaciones causales demostradas. Los datos se
refieren a la ejecución y a la instantánea identificadas arriba.

| Escenario | Idioma | Causa principal | Dato |
|---|---|---|---|
| S01 | es | Ambigüedad | Consulta sin mención de registro ni migración; cinco destinos en ruso. |
| S02 | en | Vocabulario | Госуслуги solo en ruso; bm25 recupera Госуслуги::1 en rango 4. |
| S07 | es | Ruido | bm25 deja fuera Документы::0; keyword lo sitúa en rango 2. |
| S08 | en | Vocabulario con ambigüedad | keyword devuelve cero resultados. |
| S09 | es | Vocabulario | КубГУ::2 solo en ruso. |
| S10 | ru | Ruido | Solo falla keyword; el término «КубГУ» puede atraer otros fragmentos que lo contienen. |
| S12 | ru | Destino discutible | КубГУ::4 está solo en español y trata de importes, no de cómo pagar. |
| S14 | en | Vocabulario | Destinos bilingües es-ru; consulta en inglés. |
| S17 | en | Vocabulario | КубГУ (иностранные студенты)::0 solo en ruso. |
| S18 | ru | Ambigüedad | La consulta no dice «общежитие» y usa jerga («универа»). |
| S19 | es | Vocabulario | «TRKI» en latino frente a «ТРКИ» en cirílico en КубГУ::2. |
| S23 | en | Vocabulario | Destinos solo en ruso. |
| S24 | ru | Vocabulario | «миграционную» frente a «миграционная»; «потерял» frente a «утеря». |
| S26 | en | Vocabulario | Inglés frente a es/ru y errata «pasport». |
| S28 | ru | Destino discutible | КубГУ::0 trata de admisión y КубГУ::4 está solo en español. |
| S29 | en | Ruido | keyword completa los dos destinos; bm25 sitúa Транспорт::1 (taxi) primero. |

Recuento por causa principal: nueve de vocabulario (incluido S08), tres de
ruido, dos de ambigüedad y dos de destino discutible.

## Patrones observados

1. El corpus mezcla fragmentos bilingües es-ru, solo rusos y solo españoles.
   Las diferencias de idioma pueden impedir coincidencias literales de términos
   equivalentes, aunque pueden existir términos compartidos. Siete de las diez
   consultas en inglés aparecen en la unión de casos con destinos ausentes.
2. FAQ::4, Документы::1, КубГУ::3 y Транспорт::1 aparecen en el rango 1 de
   algunas consultas para las que no son destinos; pueden actuar como imanes
   de ruido y requieren interpretación caso por caso.
3. FAQ::4 etiqueta mal los niveles del ТРКИ y aparece en rango 3 de keyword y
   1 de bm25 en S19. No es un destino final de S19, por lo que su presencia no
   penaliza directamente las métricas de acierto y cobertura; podría contaminar
   una respuesta real.
4. Las puntuaciones de bm25 guardadas son de fusión de rankings, no valores
   BM25 crudos comparables entre consultas. Cada aparición contribuye
   `1/(60+rango)` según su rango en la lista de entrada; cuando un fragmento
   aparece en varias listas se suman contribuciones. Por ello la puntuación
   no tiene por qué ser `1/(60+rango final)`.
5. El solapamiento léxico del análisis usa tokens simples sin expansión y
   puede subestimar el solapamiento tras expansión. En S23 keyword recupera
   КубГУ (иностранные студенты)::0 en rango 2 aunque el indicador simple sea
   cero. Es un indicador descriptivo, no una causa probada.

## Límites

Los extractos de destinos del análisis B28-j se recortaron a 200 caracteres
para cumplir el límite conjunto; los no objetivos en rango 1, a 120. En S07,
S12, S24 y S28 la clasificación depende de texto completo no revisado en ese
análisis. Los destinos pueden ser exigentes: S01 pide cinco para una consulta
vaga; también merecen revisión S12, S24 (Безопасность::1) y S28.

El registro está en estado `decidido`. Cualquier cambio de destinos requiere
revisión documentada conforme al protocolo; no debe realizarse una edición
silenciosa. Las observaciones sobre el corpus no constituyen verificación
jurídica ni validación de una respuesta generada.

## Seguimiento sugerido

- Evaluar recuperación densa multilingüe cuando exista un entorno compatible con
  PyTorch 2.1 o superior; la distribución instalada en venv311 es 2.0.1+cpu.
  Su versión por sí sola no demuestra disponibilidad del modelo ni del índice.
- Evaluar cualquier mejora guiada por estos patrones en un conjunto nuevo, no
  ajustando sobre B28.
- Tratar por separado la revisión y corrección de las contradicciones del
  corpus: FAQ::3 frente a МФЦ::1, FAQ::2 frente a КубГУ::1, FAQ::4 y la
  mención obsoleta en МВД РФ::1. La corrección requiere evidencias y no se
  realiza en este informe.
