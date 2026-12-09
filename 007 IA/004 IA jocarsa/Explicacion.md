md -> PY
    QyA (JsonL)
    RAG (ChromeADB)

Con el markdown se lo pasasmoa un programa python que creara el Preguntas y Respuestas y el RAG

QyA: 
- Se le entrena con preguntas y respuestas concretas.
- El problema es que si cambia algo de la empresa dar aifnroamcion icnorrecta.
- Se recomienda enseñarle cosas que no vayana cambaiar.

RAG:
- Es como el manual de la empresa

Normalemtne cuando se pregunta se va primero al amnual y luego al QyA

Ahora msimo en calse caudno hablamos de entrenar habalamos de afinar (fine tuning) porque entrenar una IA desde cero es demasiado costoso.
Requiere un monton de ram, un monton de CPU/GPU y un montond e tiempo.

La fase de inferencia es cuando ya lo usan los ususarios.
Requiere menos ram, menos CPU/GPU y menos tiempo.

En el ejercicio vamos a afinar un modelo Qwen