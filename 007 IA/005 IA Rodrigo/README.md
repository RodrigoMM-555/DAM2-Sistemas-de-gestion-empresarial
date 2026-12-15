# IA que sabe sobre Rodrigo

Mismo proceso que en `004 IA jocarsa`, pero con información personal en vez de la de la empresa.

```
RODRIGO.md  ──>  002 qa.py  ──>  preguntas y respuestas (JSONL)  ──>  003 afinar.py  ──>  modelo "rodrigo" en Ollama
     │                                                                                          │
     └──────────────────────────────>  004 rag.py (ChromaDB + bge-m3)  <────────────────────────┘
```

- **Q&A + afinado (fine tuning)**: se afina un modelo Qwen con LoRA usando preguntas y respuestas sobre mí. Sirve para datos que no cambian (estudios, gustos...).
- **RAG**: el documento se trocea y se guarda en ChromaDB; al preguntar se buscan los trozos relevantes y se le pasan al modelo. Es como "el manual".

## Pasos

1. **Escribir la información** en `recursos/001-markdown/RODRIGO.md`.
2. **Generar el dataset** (usa Ollama con `qwen2.5:7b` y `bge-m3`; tarda horas, se puede cortar y continuar):
   ```bash
   ollama pull qwen2.5:7b && ollama pull bge-m3
   .venv-rag/bin/python "002 qa.py"
   ```
   Genera cinco tipos de ejemplos:

   | Fase | Archivo | Para qué sirve |
   |---|---|---|
   | base | `002-jsonl/RODRIGO.jsonl` | Una pregunta por cada dato del Markdown |
   | variantes | `ampliado/RODRIGO.variantes.jsonl` | La misma pregunta dicha de 6 formas y con faltas: el modelo aprende el dato, no la frase |
   | sin_respuesta | `ampliado/RODRIGO.sin_respuesta.jsonl` | Preguntas que no están en el Markdown → "no lo sé": no inventa |
   | rag | `ampliado/RODRIGO.rag.jsonl` | Fragmentos recuperados + pregunta → respuesta con [FUENTE n]: aprende a usar el contexto |
   | conversaciones | `ampliado/RODRIGO.conversaciones.jsonl` | Preguntas de seguimiento ("¿y cómo se llaman?") |

   Las reformulaciones y preguntas sin respuesta se validan automáticamente (filtro + juez), pero conviene revisar los JSONL.
   Un 10 % de los ejemplos nuevos llevan `"eval": true`: no se usan para entrenar, sino para medir si el modelo generaliza.
3. **Afinar el modelo** (GPU NVIDIA):
   ```bash
   bash "000 entorno.sh"        # solo la primera vez
   .venv/bin/python "003 afinar.py"
   ```
   Recomendado: `Qwen3-4B`, perfil **Máxima calidad** y cuantización `Q5_K_M` (son las opciones por defecto).
   `Qwen3-8B` da mejores respuestas, pero con 8 GB de VRAM va muy justo; si se queda sin memoria, usar `Qwen3-4B`.
4. **RAG** (chat con búsqueda en el Markdown):
   ```bash
   .venv-rag/bin/python "004 rag.py" --chat
   ```
5. **Evaluar** con un examen fijo (`recursos/005-evaluacion/preguntas.json`): 35 datos y 10 preguntas trampa.
   ```bash
   .venv-rag/bin/python "005 evaluar.py" --model rodrigo qwen2.5:7b --sin-rag
   ```

`comun_rag.py` contiene el troceado y el formato del prompt RAG que usan a la vez `002`, `004` y `005`: así el modelo se entrena con el mismo formato con el que luego se le pregunta.

### Nota de partida (antes del dataset ampliado)

| Modelo | Modo | Datos | Trampas | Nota |
|---|---|---|---|---|
| rodrigo (Qwen3-1.7B, perfil Memorizar) | con RAG | 31/35 | 0/10 | 6.89 |
| rodrigo (Qwen3-1.7B, perfil Memorizar) | sin RAG | 19/35 | 0/10 | 4.22 |
| qwen2.5:7b sin afinar | con RAG | 32/35 | 10/10 | 9.33 |
