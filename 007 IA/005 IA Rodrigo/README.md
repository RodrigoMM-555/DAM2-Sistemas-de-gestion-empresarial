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

1. **Escribir la información**: rellenar `recursos/001-markdown/RODRIGO.md` (sustituir lo que está entre corchetes).
2. **Generar preguntas y respuestas** (usa Ollama con `qwen2.5:7b`):
   ```bash
   ollama pull qwen2.5:7b
   python3 "002 qa.py"
   ```
   Resultado: `recursos/002-jsonl/RODRIGO.jsonl`. Revisarlo y borrar las respuestas incorrectas.
3. **Afinar el modelo** (GPU NVIDIA):
   ```bash
   bash "000 entorno.sh"        # solo la primera vez
   source .venv/bin/activate
   python "003 afinar.py"
   ```
   Elegir un modelo pequeño (p. ej. `Qwen2.5-1.5B-Instruct` o `Qwen3-1.7B`) y el perfil "Equilibrado". Al terminar se crea el modelo `rodrigo` en Ollama.
4. **Probar**:
   ```bash
   ollama run rodrigo "¿Quién es Rodrigo?"
   ```
5. **RAG**:
   ```bash
   bash "000 entornorag.sh"
   ```
