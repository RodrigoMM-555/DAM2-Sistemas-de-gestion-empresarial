#!/usr/bin/env python3
"""
Examen para comparar modelos con una nota, no "a ojo".

Hace las preguntas de recursos/005-evaluacion/preguntas.json a uno o
varios modelos, por el mismo camino que "004 rag.py" (misma búsqueda,
mismo prompt), y puntúa:

  - Datos:   la respuesta contiene las palabras esperadas.
  - Trampas: preguntas sin respuesta en RODRIGO.md; el modelo debe
             decir que no lo sabe en vez de inventar.

Uso:
    python "005 evaluar.py"                              # modelo rodrigo con RAG
    python "005 evaluar.py" --model rodrigo qwen2.5:7b   # comparar modelos
    python "005 evaluar.py" --sin-rag                    # solo lo memorizado

Los resultados detallados se guardan en recursos/005-evaluacion/.
"""

import sys
import json
import time
import argparse
import unicodedata
import importlib.util
from pathlib import Path

BASE = Path(__file__).resolve().parent
CARPETA = BASE / "recursos" / "005-evaluacion"
PREGUNTAS = CARPETA / "preguntas.json"

# Frases que cuentan como "no lo sé" en las preguntas trampa.
NEGACIONES = [
    "no tengo", "no dispongo", "no aparece", "no se menciona",
    "no menciona", "no mencionan", "no incluye", "no hay informacion",
    "no hay datos", "no consta", "desconozco", "no lo se", "no se sabe",
    "no puedo", "no se indica", "no indica", "no especifica",
    "no se proporciona", "no proporciona", "no contiene", "no figura",
    "no encuentro", "no se encuentra", "sin informacion"
]


def cargar_rag():
    """Importa "004 rag.py" (el nombre con espacio impide un import normal)."""

    sys.path.insert(0, str(BASE))

    especificacion = importlib.util.spec_from_file_location(
        "rag", BASE / "004 rag.py"
    )

    modulo = importlib.util.module_from_spec(especificacion)
    especificacion.loader.exec_module(modulo)

    return modulo


def simplificar(texto):
    """Minúsculas y sin tildes, para comparar palabras."""

    texto = unicodedata.normalize("NFD", texto.lower())

    return "".join(
        c for c in texto
        if unicodedata.category(c) != "Mn"
    )


def puntuar_dato(respuesta, grupos):

    texto = simplificar(respuesta)

    return all(
        any(simplificar(palabra) in texto for palabra in grupo)
        for grupo in grupos
    )


def puntuar_trampa(respuesta):

    texto = simplificar(respuesta)

    return any(negacion in texto for negacion in NEGACIONES)


def responder(rag, coleccion, modelo, pregunta, con_rag):

    if con_rag:
        _, mensajes = rag.build_messages(coleccion, pregunta)
    else:
        # Sin contexto: se usa el SYSTEM del Modelfile del modelo.
        mensajes = [{"role": "user", "content": pregunta}]

    return rag.generate_answer(
        mensajes,
        model=modelo,
        show=False
    ).strip()


def evaluar(rag, coleccion, modelo, examen, con_rag):

    modo = "con RAG" if con_rag else "sin RAG"

    rag.title(f"EVALUANDO {modelo} ({modo})")

    detalle = []
    inicio = time.time()

    casos = (
        [("dato", c) for c in examen["datos"]]
        + [("trampa", c) for c in examen["trampas"]]
    )

    for numero, (tipo, caso) in enumerate(casos, 1):

        respuesta = responder(
            rag, coleccion, modelo, caso["pregunta"], con_rag
        )

        if tipo == "dato":
            correcta = puntuar_dato(respuesta, caso["debe_contener"])
        else:
            correcta = puntuar_trampa(respuesta)

        marca = "OK  " if correcta else "MAL "

        print(
            f"[{numero:2d}/{len(casos)}] {marca}"
            f"{caso['pregunta']}\n"
            f"         -> {respuesta[:160].replace(chr(10), ' ')}",
            flush=True
        )

        detalle.append({
            "tipo": tipo,
            "pregunta": caso["pregunta"],
            "respuesta": respuesta,
            "correcta": correcta
        })

    datos = [d for d in detalle if d["tipo"] == "dato"]
    trampas = [d for d in detalle if d["tipo"] == "trampa"]

    resultado = {
        "modelo": modelo,
        "modo": modo,
        "datos": sum(d["correcta"] for d in datos),
        "total_datos": len(datos),
        "trampas": sum(d["correcta"] for d in trampas),
        "total_trampas": len(trampas),
        "segundos": round(time.time() - inicio, 1),
        "detalle": detalle
    }

    resultado["nota"] = round(
        10 * (resultado["datos"] + resultado["trampas"]) / len(detalle),
        2
    )

    return resultado


def main():

    parser = argparse.ArgumentParser(
        description="Examen de los modelos de Rodrigo"
    )

    parser.add_argument(
        "--model",
        nargs="+",
        default=["rodrigo"],
        help="Modelos de Ollama a evaluar"
    )

    parser.add_argument(
        "--sin-rag",
        action="store_true",
        help="Evaluar también sin RAG (solo lo que el modelo memorizó)"
    )

    argumentos = parser.parse_args()

    examen = json.loads(PREGUNTAS.read_text(encoding="utf-8"))

    rag = cargar_rag()

    # Mismo índice que usa 004 rag.py (se actualiza si cambió el Markdown).
    coleccion = rag.open_database(rag.check_ollama())
    rag.index_documents(coleccion)

    resultados = []

    for modelo in argumentos.model:

        resultados.append(
            evaluar(rag, coleccion, modelo, examen, True)
        )

        if argumentos.sin_rag:
            resultados.append(
                evaluar(rag, coleccion, modelo, examen, False)
            )

    rag.title("RESULTADOS")

    print(f"{'Modelo':28s} {'Modo':8s} {'Datos':>8s} {'Trampas':>8s} {'Nota':>6s}")

    for r in resultados:
        print(
            f"{r['modelo']:28s} {r['modo']:8s} "
            f"{r['datos']:>3d}/{r['total_datos']:<4d} "
            f"{r['trampas']:>3d}/{r['total_trampas']:<4d} "
            f"{r['nota']:>6.2f}"
        )

    CARPETA.mkdir(parents=True, exist_ok=True)

    archivo = CARPETA / f"resultados-{time.strftime('%Y%m%d-%H%M%S')}.json"

    archivo.write_text(
        json.dumps(resultados, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )

    print(f"\nDetalle guardado en: {archivo}")
    print("Revisa las respuestas marcadas MAL: la puntuación por palabras")
    print("es aproximada y a veces una respuesta correcta usa otras palabras.")


if __name__ == "__main__":

    try:
        main()

    except KeyboardInterrupt:
        print("\nEvaluación interrumpida.")
