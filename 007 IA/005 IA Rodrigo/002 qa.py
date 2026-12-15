#!/usr/bin/env python3
"""
Genera el dataset de entrenamiento a partir de RODRIGO.md.

Fases (todas se pueden interrumpir y continuar donde se quedaron):

  1. base            Preguntas y respuestas de cada fragmento del Markdown.
  2. variantes       Cada pregunta base reformulada de varias formas
                     (formal, coloquial, sin nombre, "¿tienes...?") y con
                     faltas de ortografía, para que el modelo aprenda el
                     dato y no una frase concreta.
  3. sin_respuesta   Preguntas cuya respuesta NO está en el Markdown, con
                     respuesta "no lo sé". Se comprueban con búsqueda +
                     un juez para no meter preguntas que sí tienen respuesta.
                     Así el modelo aprende a no inventar.
  4. rag             Ejemplos con el mismo formato que usa "004 rag.py":
                     fragmentos recuperados + pregunta -> respuesta que cita
                     [FUENTE n]. Así el modelo aprende a usar el contexto.
  5. conversaciones  Preguntas de seguimiento ("¿y cómo se llaman?").

Uso:
    python3 "002 qa.py"                       # todas las fases
    python3 "002 qa.py" --fases variantes rag # solo algunas
"""

import re
import sys
import json
import time
import random
import hashlib
import argparse
import unicodedata
from pathlib import Path

import requests

from comun_rag import (
    TOP_K,
    SISTEMA_RAG,
    fragmentos_markdown,
    construir_contexto,
    mensaje_usuario_rag,
    similitud_coseno
)

# ============================================================
# CONFIGURACIÓN
# ============================================================

BASE = Path(__file__).resolve().parent

ENTRADA = BASE / "recursos" / "001-markdown"
SALIDA = BASE / "recursos" / "002-jsonl"
SALIDA_AMPLIADA = SALIDA / "ampliado"

OLLAMA = "http://localhost:11434"
MODELO = "qwen2.5:7b"
MODELO_EMBEDDING = "bge-m3"

# Fragmentos pequeños: con 4000 caracteres el modelo solo preguntaba
# por los datos principales y se dejaba muchos detalles.
TAMANO_FRAGMENTO = 1000
SOLAPAMIENTO = 150
PREGUNTAS_POR_FRAGMENTO = 12

VARIANTES_POR_PREGUNTA = 6
ERRATAS_POR_PREGUNTA = 2
PREGUNTAS_POR_TEMA = 10
SEGUIMIENTOS_POR_FRAGMENTO = 3

# Porcentaje de ejemplos nuevos (nunca las preguntas base) que se
# reservan para evaluar: el modelo no los ve al entrenar.
PORCENTAJE_EVALUACION = 10

MAX_REINTENTOS = 5

FASES = [
    "base",
    "variantes",
    "sin_respuesta",
    "rag",
    "conversaciones"
]

# Temas sobre los que el Markdown no dice nada (se verifica cada
# pregunta generada, así que si alguno sí aparece se descarta).
TEMAS_SIN_RESPUESTA = [
    "su familia: padres, hermanos, abuelos y primos",
    "pareja y relaciones sentimentales",
    "dinero: sueldo, ahorros, cuenta bancaria y gastos",
    "salud: alergias, enfermedades y medicamentos",
    "datos de contacto: dirección exacta, teléfono, DNI y correo",
    "aspecto físico: altura, peso, color de pelo y de ojos",
    "religión, ideas políticas y a quién vota",
    "deportes que practica y equipos de fútbol",
    "películas, directores y libros favoritos",
    "viajes y destinos de vacaciones",
    "coches, motos y vehículos propios",
    "redes sociales como Instagram, TikTok o X",
    "notas y calificaciones concretas de sus asignaturas",
    "nombres de sus amigos y compañeros",
    "instrumentos musicales que toca",
    "cantantes y grupos de música favoritos",
    "comidas que no le gustan",
    "miedos y fobias",
    "lenguajes y tecnologías concretos como Rust, Go, C++, Unity o React",
    "certificaciones de empresas como AWS, Cisco o Microsoft",
    "premios, concursos y hackathones",
    "idiomas como francés, alemán, italiano o chino",
    "tatuajes, piercings y estilo de ropa",
    "su rutina de mañana y a qué hora se levanta",
    "trabajos con sueldo en empresas de programación"
]

RESPUESTAS_SIN_DATOS = [
    "No tengo información sobre eso. Los datos que conozco de Rodrigo no lo incluyen.",
    "No dispongo de ese dato sobre Rodrigo, así que prefiero no inventarlo.",
    "Esa información no aparece en lo que sé de Rodrigo.",
    "No lo sé: no tengo datos sobre eso de Rodrigo.",
    "No consta en la información que tengo sobre Rodrigo."
]

RESPUESTAS_SIN_DATOS_RAG = [
    "La documentación recuperada no incluye esa información, así que no puedo responderlo sin inventar.",
    "No aparece en la documentación recuperada. No tengo ese dato sobre Rodrigo.",
    "Las fuentes recuperadas no mencionan nada sobre eso, por lo que no tengo esa información."
]

SALIDA.mkdir(parents=True, exist_ok=True)
SALIDA_AMPLIADA.mkdir(parents=True, exist_ok=True)

ARCHIVO_PROGRESO = SALIDA / "progreso.json"
ARCHIVO_PROGRESO_AMPLIADO = SALIDA_AMPLIADA / "progreso.json"

sesion = requests.Session()

# ============================================================
# PROGRESO PERSISTENTE
# ============================================================

def cargar_json(archivo):

    try:
        return json.loads(archivo.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def guardar_json(archivo, datos):

    temporal = archivo.with_suffix(".tmp")

    temporal.write_text(
        json.dumps(datos, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )

    temporal.replace(archivo)


progreso = cargar_json(ARCHIVO_PROGRESO)
progreso_ampliado = cargar_json(ARCHIVO_PROGRESO_AMPLIADO)


def hecho(clave):

    return clave in progreso_ampliado


def marcar(clave, valor=True):

    progreso_ampliado[clave] = valor
    guardar_json(ARCHIVO_PROGRESO_AMPLIADO, progreso_ampliado)

# ============================================================
# UTILIDADES
# ============================================================

def titulo(texto):

    print("\n" + "=" * 70)
    print(texto)
    print("=" * 70, flush=True)


def calcular_hash(texto):

    return hashlib.sha256(
        texto.encode("utf-8")
    ).hexdigest()


def normalizar(texto):

    texto = texto.lower().strip()
    texto = re.sub(r"[^\w\s]", "", texto)
    texto = re.sub(r"\s+", " ", texto)

    return texto


def grupo_de(pregunta):
    """Identificador de la pregunta base de la que sale un ejemplo."""

    return calcular_hash(normalizar(pregunta))[:16]


def es_evaluacion(texto):
    """Reparto estable (siempre igual) entre entrenamiento y evaluación."""

    return int(calcular_hash(texto)[:8], 16) % 100 < PORCENTAJE_EVALUACION


def leer_jsonl(archivo):

    registros = []

    if not archivo.exists():
        return registros

    with archivo.open("r", encoding="utf-8") as f:

        for linea in f:

            try:
                registros.append(json.loads(linea))
            except json.JSONDecodeError:
                continue

    return registros


class Escritor:
    """Añade registros a un JSONL evitando preguntas repetidas."""

    def __init__(self, archivo, existentes):

        self.archivo = archivo
        self.existentes = existentes
        self.nuevos = 0

    def escribir(self, registro, pregunta=None):

        if pregunta is not None:

            clave = normalizar(pregunta)

            if not clave or clave in self.existentes:
                return False

            self.existentes.add(clave)

        with self.archivo.open("a", encoding="utf-8") as f:
            f.write(json.dumps(registro, ensure_ascii=False) + "\n")

        self.nuevos += 1

        return True

# ============================================================
# CONSULTAS A OLLAMA
# ============================================================

def ollama(endpoint, datos, timeout=600):

    for intento in range(1, MAX_REINTENTOS + 1):

        try:

            respuesta = sesion.post(
                OLLAMA + endpoint,
                json=datos,
                timeout=timeout
            )

            respuesta.raise_for_status()

            return respuesta.json()

        except (requests.RequestException, ValueError) as error:

            print(
                f"  Error Ollama {intento}/{MAX_REINTENTOS}: {error}",
                flush=True
            )

            if intento == MAX_REINTENTOS:
                raise

            time.sleep(intento * 2)


def chat_json(sistema, prompt, temperatura=0.2, num_predict=4096):
    """Pide una respuesta JSON al modelo. Devuelve None si falla."""

    datos = {
        "model": MODELO,
        "stream": False,
        "format": "json",
        "keep_alive": "30m",
        "messages": [
            {"role": "system", "content": sistema},
            {"role": "user", "content": prompt}
        ],
        "options": {
            "temperature": temperatura,
            "num_ctx": 8192,
            "num_predict": num_predict
        }
    }

    for intento in range(1, MAX_REINTENTOS + 1):

        try:

            contenido = ollama("/api/chat", datos)["message"]["content"]

            return json.loads(contenido)

        except (json.JSONDecodeError, KeyError, TypeError) as error:

            print(
                f"  Respuesta no válida {intento}/{MAX_REINTENTOS}: {error}",
                flush=True
            )

            time.sleep(intento)

    return None


def embeddings(textos):

    vectores = []

    for inicio in range(0, len(textos), 16):

        respuesta = ollama(
            "/api/embed",
            {
                "model": MODELO_EMBEDDING,
                "input": textos[inicio:inicio + 16],
                "keep_alive": "30m"
            }
        )

        vectores.extend(respuesta["embeddings"])

    return vectores


def comprobar_modelos():

    titulo("COMPROBANDO OLLAMA")

    respuesta = sesion.get(OLLAMA + "/api/tags", timeout=15)
    respuesta.raise_for_status()

    instalados = {
        modelo["name"]
        for modelo in respuesta.json()["models"]
    }

    for modelo in (MODELO, MODELO_EMBEDDING):

        nombre = modelo if ":" in modelo else modelo + ":latest"

        if nombre not in instalados:
            raise RuntimeError(
                f"Falta el modelo {modelo}. Ejecuta: ollama pull {modelo}"
            )

        print(f"Modelo disponible: {modelo}")

# ============================================================
# BÚSQUEDA (IGUAL QUE EN 004 rag.py)
# ============================================================

class Buscador:
    """
    Recupera fragmentos como lo hace 004 rag.py (mismo troceado,
    mismo modelo de embeddings, similitud coseno), pero en memoria,
    sin ChromaDB, para construir ejemplos de entrenamiento realistas.
    """

    def __init__(self, archivos):

        self.fragmentos = []

        for archivo in archivos:

            source = archivo.relative_to(ENTRADA).as_posix()

            self.fragmentos.extend(
                fragmentos_markdown(
                    archivo.read_text(encoding="utf-8-sig"),
                    source
                )
            )

        print(f"Calculando embeddings de {len(self.fragmentos)} fragmentos...")

        self.vectores = embeddings(
            [f["document"] for f in self.fragmentos]
        )

    def buscar(self, pregunta, top_k=TOP_K):

        vector = embeddings([pregunta])[0]

        puntuados = sorted(
            zip(self.vectores, self.fragmentos),
            key=lambda par: similitud_coseno(vector, par[0]),
            reverse=True
        )

        return [
            fragmento["document"]
            for _, fragmento in puntuados[:top_k]
        ]


SISTEMA_JUEZ = """
Eres un evaluador estricto de datasets.

Recibes fuentes numeradas, una pregunta y, a veces, la respuesta
esperada. Indica qué fuentes contienen la información necesaria para
responder a la pregunta (y, si se da, para obtener esa respuesta).

- Cuenta una fuente solo si contiene el dato de forma explícita.
- Si ninguna fuente permite responder, devuelve una lista vacía.
- Devuelve solo JSON: {"fuentes": [números de fuente]}
""".strip()


def juzgar(contexto, pregunta, respuesta=None, total=TOP_K):
    """Devuelve la lista de fuentes que responden, o None si falla."""

    prompt = f"{contexto}\n\nPREGUNTA: {pregunta}\n"

    if respuesta:
        prompt += f"RESPUESTA ESPERADA: {respuesta}\n"

    datos = chat_json(SISTEMA_JUEZ, prompt, temperatura=0.0, num_predict=200)

    if not isinstance(datos, dict) or not isinstance(datos.get("fuentes"), list):
        return None

    fuentes = set()

    for valor in datos["fuentes"]:

        try:
            numero = int(valor)
        except (TypeError, ValueError):
            continue

        if 1 <= numero <= total:
            fuentes.add(numero)

    return sorted(fuentes)


def ejemplo_rag(contexto, pregunta, respuesta):

    return [
        {"role": "system", "content": SISTEMA_RAG},
        {"role": "user", "content": mensaje_usuario_rag(contexto, pregunta)},
        {"role": "assistant", "content": respuesta}
    ]

# ============================================================
# FASE 1: PREGUNTAS BASE
# ============================================================

def fragmentar(texto):

    inicio = 0

    while inicio < len(texto):

        final = min(inicio + TAMANO_FRAGMENTO, len(texto))

        # Intentar cortar al final de un párrafo.
        if final < len(texto):

            corte = texto.rfind(
                "\n\n",
                inicio + TAMANO_FRAGMENTO // 2,
                final
            )

            if corte != -1:
                final = corte

        fragmento = texto[inicio:final].strip()

        if fragmento:
            yield fragmento

        if final >= len(texto):
            break

        inicio = max(inicio + 1, final - SOLAPAMIENTO)


SISTEMA_BASE = """
Eres un especialista en generación de datasets de entrenamiento
para modelos de inteligencia artificial.

Tu objetivo es transformar la información personal de Rodrigo
(su biografía, estudios, experiencia, proyectos, habilidades y gustos)
en preguntas y respuestas de máxima utilidad.

REGLAS OBLIGATORIAS:

1. Utiliza exclusivamente la información proporcionada.
2. No inventes información, fechas, datos ni opiniones.
3. Cada pregunta debe mencionar explícitamente a Rodrigo.
4. Si se habla de un proyecto, tecnología o centro, menciona su nombre exacto.
5. Cada pregunta debe entenderse de forma independiente.
6. Cada respuesta debe entenderse de forma independiente.
7. Evita referencias como "él", "esta persona",
   "el proyecto anterior" o "según el documento".
8. Genera preguntas variadas, naturales y útiles.
9. Pregunta por TODOS los datos del fragmento, también los detalles
   pequeños (nombres, fechas, cifras, lugares).
10. No generes preguntas redundantes.
11. Escribe en español.
12. Las respuestas deben ser completas, precisas y autocontenidas.
13. Si no hay suficiente información, genera menos preguntas.
14. Devuelve exclusivamente un objeto JSON válido.

FORMATO:

{
    "qa": [
        {
            "question": "Pregunta sobre Rodrigo",
            "answer": "Respuesta completa",
            "product": "Tema concreto (proyecto, tecnología...) o Rodrigo",
            "category": "Categoría temática"
        }
    ]
}
""".strip()


def fase_base(archivo):

    texto = archivo.read_text(encoding="utf-8")
    fragmentos = list(fragmentar(texto))
    documento = str(archivo.relative_to(ENTRADA))

    destino = SALIDA / archivo.relative_to(ENTRADA).with_suffix(".jsonl")
    destino.parent.mkdir(parents=True, exist_ok=True)

    existentes = {
        normalizar(r.get("question", ""))
        for r in leer_jsonl(destino)
    }

    escritor = Escritor(destino, existentes)

    titulo(f"FASE 1/5: PREGUNTAS BASE ({documento})")

    print(f"Fragmentos: {len(fragmentos)}")
    print(f"Preguntas existentes: {len(existentes)}")

    for indice, fragmento in enumerate(fragmentos, 1):

        identificador = calcular_hash(documento + "\n" + fragmento)
        porcentaje = indice / len(fragmentos) * 100

        if identificador in progreso:
            print(f"[{porcentaje:6.2f}%] {indice}/{len(fragmentos)} | Ya procesado")
            continue

        print(f"[{porcentaje:6.2f}%] {indice}/{len(fragmentos)} | Generando...", flush=True)

        prompt = (
            f"DOCUMENTO DE ORIGEN: {documento}\n\n"
            f"Genera hasta {PREGUNTAS_POR_FRAGMENTO} preguntas y respuestas "
            f"a partir del siguiente fragmento.\n\nCONTENIDO:\n\n{fragmento}"
        )

        datos = chat_json(SISTEMA_BASE, prompt)

        if not isinstance(datos, dict) or not isinstance(datos.get("qa"), list):
            print("  Fragmento pendiente por error")
            continue

        nuevas = 0

        for dato in datos["qa"]:

            if not isinstance(dato, dict):
                continue

            pregunta = str(dato.get("question", "")).strip()
            respuesta = str(dato.get("answer", "")).strip()

            if not pregunta or not respuesta:
                continue

            if "rodrigo" not in pregunta.lower():
                continue

            registro = {
                "question": pregunta,
                "answer": respuesta,
                "company": "Rodrigo",
                "product": str(dato.get("product", "Rodrigo")).strip() or "Rodrigo",
                "category": str(dato.get("category", "general")).strip(),
                "source": documento,
                "chunk": indice,
                "source_hash": identificador,
                "tipo": "base"
            }

            if escritor.escribir(registro, pregunta):
                nuevas += 1
                print(f"  + {pregunta}", flush=True)

        progreso[identificador] = {
            "documento": documento,
            "fragmento": indice,
            "preguntas": nuevas
        }

        guardar_json(ARCHIVO_PROGRESO, progreso)

        print(f"  OK | {nuevas} nuevas | Total: {len(existentes)}", flush=True)

    return destino

# ============================================================
# FASE 2: REFORMULACIONES Y ERRATAS
# ============================================================

SISTEMA_VARIANTES = """
Reformulas preguntas en español para un dataset de entrenamiento.

Debes escribir otras formas de hacer EXACTAMENTE la misma pregunta,
de modo que la respuesta original siga siendo correcta.

- No cambies lo que se pregunta ni añadas detalles nuevos.
- No incluyas la respuesta en la pregunta.
- Devuelve solo JSON: {"preguntas": ["...", "..."]}
""".strip()


SISTEMA_VALIDAR = """
Compruebas reformulaciones de preguntas para un dataset.

Recibes una pregunta original, su respuesta y una lista numerada de
reformulaciones. Una reformulación es válida solo si:

- Pregunta exactamente lo mismo que la original: la respuesta sigue
  siendo correcta y completa para ella.
- No es más general ni más concreta que la original.
- No contiene la respuesta ni la da por supuesta.

Es válido (no lo penalices) hablarle a Rodrigo de tú ("¿cuándo
terminarás...?"), no decir su nombre, abreviar nombres (DAM) o
cambiar el orden de las palabras.

Devuelve solo JSON: {"validas": [números de las reformulaciones válidas]}
""".strip()


def palabras_clave(texto):
    """Números y palabras con mayúscula (nombres propios, siglas...)."""

    return {
        p.lower()
        for p in re.findall(r"\b\w+\b", texto)
        if p.isdigit() or (p[0].isupper() and len(p) > 2)
    }


def filtra_respuesta(pregunta, variante, respuesta):
    """
    True si la variante "chiva" la respuesta: contiene un número o
    nombre propio que está en la respuesta pero no en la pregunta.
    Ej.: "¿terminarás antes del verano de 2027?" -> 2027.
    """

    nuevas = palabras_clave(variante) - palabras_clave(pregunta) - {"rodrigo"}

    return bool(nuevas & palabras_clave(respuesta))


def validar_variantes(pregunta, respuesta, variantes):

    lista = "\n".join(
        f"{i}. {v}" for i, v in enumerate(variantes, 1)
    )

    datos = chat_json(
        SISTEMA_VALIDAR,
        f"PREGUNTA ORIGINAL: {pregunta}\n"
        f"RESPUESTA: {respuesta}\n\n"
        f"REFORMULACIONES:\n{lista}",
        temperatura=0.0,
        num_predict=200
    )

    if not isinstance(datos, dict) or not isinstance(datos.get("validas"), list):
        return None

    validas = set()

    for valor in datos["validas"]:
        try:
            validas.add(int(valor))
        except (TypeError, ValueError):
            continue

    return [v for i, v in enumerate(variantes, 1) if i in validas]


def quitar_tildes(texto):

    return "".join(
        c for c in unicodedata.normalize("NFD", texto)
        if unicodedata.category(c) != "Mn" or c == "̃"  # conserva la ñ
    ).replace("ñ", "ñ")


def con_erratas(texto, rnd):
    """Simula cómo escribe la gente con prisa: sin tildes, sin ¿, con typos."""

    texto = texto.lower()

    if rnd.random() < 0.8:
        texto = quitar_tildes(texto)

    if rnd.random() < 0.7:
        texto = re.sub(r"[¿¡]", "", texto)

    if rnd.random() < 0.3:
        texto = re.sub(r"\bque\b", "q", texto)

    palabras = texto.split()

    for _ in range(rnd.randint(1, 2)):

        candidatas = [
            i for i, p in enumerate(palabras)
            if len(p) > 3 and p.isalpha()
        ]

        if not candidatas:
            break

        i = rnd.choice(candidatas)
        p = palabras[i]
        j = rnd.randrange(len(p) - 1)

        if rnd.random() < 0.5:
            # Intercambiar dos letras seguidas: "mascotas" -> "amscotas".
            p = p[:j] + p[j + 1] + p[j] + p[j + 2:]
        else:
            # Comerse una letra: "nació" -> "naco".
            p = p[:j] + p[j + 1:]

        palabras[i] = p

    return " ".join(palabras)


def fase_variantes(base, destino):

    titulo("FASE 2/5: REFORMULACIONES Y ERRATAS")

    existentes = {
        normalizar(r.get("question", ""))
        for archivo in (SALIDA.rglob("*.jsonl"))
        for r in leer_jsonl(archivo)
        if "question" in r
    }

    escritor = Escritor(destino, existentes)

    for indice, registro in enumerate(base, 1):

        pregunta = registro["question"]
        respuesta = registro["answer"]
        grupo = grupo_de(pregunta)
        clave = "variantes:" + grupo

        if hecho(clave):
            continue

        print(f"[{indice / len(base) * 100:6.2f}%] {pregunta}", flush=True)

        prompt = (
            # No se le pasa la respuesta: si la conoce, tiende a
            # colarla en la pregunta ("¿usa GitHub Pages?").
            f"PREGUNTA ORIGINAL: {pregunta}\n\n"
            f"Escribe {VARIANTES_POR_PREGUNTA} formas distintas de hacer la "
            f"misma pregunta, una de cada estilo:\n"
            f"1. Formal, con el nombre de Rodrigo.\n"
            f"2. Coloquial y corta, SIN decir \"Rodrigo\" (ej.: \"¿tiene mascotas?\").\n"
            f"3. En segunda persona, como si hablaras con Rodrigo (ej.: \"¿tienes mascotas?\").\n"
            f"4. Con sinónimos u otro orden de palabras.\n"
            f"5. Muy corta, de 2 a 5 palabras.\n"
            f"6. Indirecta (ej.: \"Dime...\", \"Me gustaría saber...\").\n"
        )

        datos = chat_json(SISTEMA_VARIANTES, prompt, temperatura=0.6, num_predict=800)

        variantes = []

        if isinstance(datos, dict) and isinstance(datos.get("preguntas"), list):
            variantes = [
                str(v).strip()
                for v in datos["preguntas"]
                if str(v).strip()
            ]

        if not variantes:
            print("  Pendiente por error")
            continue

        descartadas = [
            v for v in variantes
            if filtra_respuesta(pregunta, v, respuesta)
        ]

        variantes = [v for v in variantes if v not in descartadas]

        validas = validar_variantes(pregunta, respuesta, variantes) if variantes else []

        if validas is None:
            print("  Pendiente por error")
            continue

        for v in descartadas + [v for v in variantes if v not in validas]:
            print(f"  - descartada: {v}")

        variantes = validas

        rnd = random.Random(grupo)

        erratas = [
            con_erratas(rnd.choice([pregunta] + variantes), rnd)
            for _ in range(ERRATAS_POR_PREGUNTA)
        ]

        for tipo, lista in (("variante", variantes), ("erratas", erratas)):

            for texto in lista:

                if escritor.escribir(
                    {
                        "question": texto,
                        "answer": respuesta,
                        "grupo": grupo,
                        "tipo": tipo,
                        "eval": es_evaluacion(texto)
                    },
                    texto
                ):
                    print(f"  + {texto}", flush=True)

        marcar(clave)

    print(f"\nNuevas reformulaciones: {escritor.nuevos}")

# ============================================================
# FASE 3: PREGUNTAS SIN RESPUESTA
# ============================================================

SISTEMA_SIN_RESPUESTA = """
Generas preguntas en español que alguien podría hacer sobre una
persona llamada Rodrigo, un estudiante de programación de 20 años
de Valencia.

- Mezcla preguntas con el nombre de Rodrigo, sin el nombre
  ("¿tiene novia?") y en segunda persona ("¿cuánto cobras?").
- Preguntas naturales, cortas y variadas.
- Devuelve solo JSON: {"preguntas": ["...", "..."]}
""".strip()


def fase_sin_respuesta(buscador, destino, destino_rag):

    titulo("FASE 3/5: PREGUNTAS SIN RESPUESTA")

    existentes = {
        normalizar(r.get("question", ""))
        for archivo in (SALIDA.rglob("*.jsonl"))
        for r in leer_jsonl(archivo)
        if "question" in r
    }

    escritor = Escritor(destino, existentes)
    escritor_rag = Escritor(destino_rag, set())

    for numero, tema in enumerate(TEMAS_SIN_RESPUESTA, 1):

        clave_tema = "sin_respuesta:" + calcular_hash(tema)[:16]

        if hecho(clave_tema):
            continue

        print(f"\n[{numero}/{len(TEMAS_SIN_RESPUESTA)}] Tema: {tema}", flush=True)

        datos = chat_json(
            SISTEMA_SIN_RESPUESTA,
            f"Escribe {PREGUNTAS_POR_TEMA} preguntas sobre Rodrigo "
            f"relacionadas con: {tema}.",
            temperatura=0.8,
            num_predict=1000
        )

        if not isinstance(datos, dict) or not isinstance(datos.get("preguntas"), list):
            print("  Pendiente por error")
            continue

        for pregunta in datos["preguntas"]:

            pregunta = str(pregunta).strip()

            if not pregunta or normalizar(pregunta) in existentes:
                continue

            # Comprobar con la misma búsqueda del RAG que de verdad
            # no hay respuesta. Si el juez encuentra alguna fuente,
            # la pregunta se descarta.
            documentos = buscador.buscar(pregunta)
            contexto = construir_contexto(documentos)
            fuentes = juzgar(contexto, pregunta, total=len(documentos))

            if fuentes is None or fuentes:
                print(f"  - descartada (tiene respuesta o error): {pregunta}")
                continue

            rnd = random.Random(pregunta)
            eval_ = es_evaluacion(pregunta)

            if escritor.escribir(
                {
                    "question": pregunta,
                    "answer": rnd.choice(RESPUESTAS_SIN_DATOS),
                    "grupo": "sin-" + grupo_de(pregunta),
                    "tipo": "sin_respuesta",
                    "eval": eval_
                },
                pregunta
            ):
                # La misma pregunta, en formato RAG: el contexto
                # recuperado no la responde.
                escritor_rag.escribir({
                    "messages": ejemplo_rag(
                        contexto,
                        pregunta,
                        rnd.choice(RESPUESTAS_SIN_DATOS_RAG)
                    ),
                    "grupo": "sin-" + grupo_de(pregunta),
                    "tipo": "rag_sin_respuesta",
                    "eval": eval_
                })

                print(f"  + {pregunta}", flush=True)

        marcar(clave_tema)

    print(f"\nNuevas preguntas sin respuesta: {escritor.nuevos}")

# ============================================================
# FASE 4: EJEMPLOS RAG
# ============================================================

def fase_rag(base, variantes, buscador, destino_rag):

    titulo("FASE 4/5: EJEMPLOS EN FORMATO RAG")

    # Cada pregunta base y, además, una reformulación por grupo,
    # para que el modelo vea el formato RAG con preguntas variadas.
    por_grupo = {}

    for registro in variantes:
        if registro.get("tipo") == "variante" and not registro.get("eval"):
            por_grupo.setdefault(registro["grupo"], []).append(registro)

    elementos = []

    for registro in base:

        grupo = grupo_de(registro["question"])
        elementos.append((registro["question"], registro["answer"], grupo))

        if por_grupo.get(grupo):
            variante = random.Random(grupo).choice(por_grupo[grupo])
            elementos.append((variante["question"], registro["answer"], grupo))

    escritor = Escritor(destino_rag, set())
    descartados = 0

    for indice, (pregunta, respuesta, grupo) in enumerate(elementos, 1):

        clave = "rag:" + calcular_hash(normalizar(pregunta))[:16]

        if hecho(clave):
            continue

        print(f"[{indice / len(elementos) * 100:6.2f}%] {pregunta}", flush=True)

        documentos = buscador.buscar(pregunta)
        contexto = construir_contexto(documentos)
        fuentes = juzgar(contexto, pregunta, respuesta, total=len(documentos))

        if fuentes is None:
            print("  Pendiente por error")
            continue

        if not fuentes:
            # La búsqueda no ha traído el dato: no se enseña a
            # responder "de memoria" en formato RAG.
            descartados += 1
            print("  - descartada: la búsqueda no recupera la respuesta")
            marcar(clave, "sin fuentes")
            continue

        citas = " ".join(f"[FUENTE {n}]" for n in fuentes)

        escritor.escribir({
            "messages": ejemplo_rag(contexto, pregunta, f"{respuesta} {citas}"),
            "grupo": grupo,
            "tipo": "rag",
            "eval": es_evaluacion("rag:" + pregunta)
        })

        print(f"  + fuentes {fuentes}", flush=True)

        marcar(clave)

    print(f"\nNuevos ejemplos RAG: {escritor.nuevos}")
    print(f"Descartados (la búsqueda no encuentra el dato): {descartados}")

# ============================================================
# FASE 5: CONVERSACIONES
# ============================================================

SISTEMA_SEGUIMIENTO = """
Conviertes preguntas en preguntas de seguimiento de una conversación
en español.

Recibes una pregunta y su respuesta, y una segunda pregunta. Reescribe
la segunda como continuación natural de la conversación: sin repetir
el nombre de Rodrigo y con expresiones como "¿y...?", "¿eso...?" o
"¿desde cuándo?" cuando tenga sentido. Debe seguir preguntando lo mismo.

Solo tiene sentido si las dos preguntas tratan del mismo tema
(el mismo proyecto, la misma afición, los mismos estudios...).
Si no es así, "relacionadas" es false y "seguimiento" va vacío.

Devuelve solo JSON: {"relacionadas": true/false, "seguimiento": "..."}
""".strip()


def fase_conversaciones(base, destino):

    titulo("FASE 5/5: CONVERSACIONES")

    # Se emparejan preguntas del mismo fragmento y del mismo tema
    # ("product"), para que el seguimiento tenga sentido.
    por_tema = {}

    for registro in base:
        por_tema.setdefault(
            (
                registro.get("source"),
                registro.get("chunk"),
                normalizar(registro.get("product", ""))
            ),
            []
        ).append(registro)

    escritor = Escritor(destino, set())

    for registros in por_tema.values():

        pares = list(zip(registros, registros[1:]))[:SEGUIMIENTOS_POR_FRAGMENTO]

        for primero, segundo in pares:

            clave = "conv:" + calcular_hash(
                primero["question"] + "\n" + segundo["question"]
            )[:16]

            if hecho(clave):
                continue

            datos = chat_json(
                SISTEMA_SEGUIMIENTO,
                f"PREGUNTA 1: {primero['question']}\n"
                f"RESPUESTA 1: {primero['answer']}\n"
                f"PREGUNTA 2: {segundo['question']}",
                temperatura=0.5,
                num_predict=200
            )

            if not isinstance(datos, dict):
                continue

            seguimiento = str(datos.get("seguimiento", "")).strip()

            if datos.get("relacionadas") is True and seguimiento:

                escritor.escribir({
                    "messages": [
                        {"role": "user", "content": primero["question"]},
                        {"role": "assistant", "content": primero["answer"]},
                        {"role": "user", "content": seguimiento},
                        {"role": "assistant", "content": segundo["answer"]}
                    ],
                    "grupo": grupo_de(segundo["question"]),
                    "tipo": "conversacion",
                    "eval": es_evaluacion(clave)
                })

                print(f"  {primero['question']}\n    -> {seguimiento}", flush=True)

            marcar(clave)

    print(f"\nNuevas conversaciones: {escritor.nuevos}")

# ============================================================
# RESUMEN
# ============================================================

def resumen():

    titulo("RESUMEN DEL DATASET")

    total = 0
    evaluacion = 0
    tipos = {}

    for archivo in sorted(SALIDA.rglob("*.jsonl")):

        for registro in leer_jsonl(archivo):

            tipo = registro.get("tipo", "base")
            tipos[tipo] = tipos.get(tipo, 0) + 1
            total += 1
            evaluacion += bool(registro.get("eval"))

    for tipo, cantidad in sorted(tipos.items()):
        print(f"  {tipo:20s} {cantidad:6,}")

    print(f"  {'TOTAL':20s} {total:6,}")
    print(f"\nReservados para evaluación: {evaluacion:,}")
    print(f"Para entrenamiento: {total - evaluacion:,}")

# ============================================================
# PROGRAMA PRINCIPAL
# ============================================================

def main():

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])

    parser.add_argument(
        "--fases",
        nargs="+",
        choices=FASES,
        default=FASES,
        help="Fases a ejecutar (por defecto, todas)"
    )

    argumentos = parser.parse_args()

    if not ENTRADA.exists():
        print(f"No existe la carpeta: {ENTRADA}")
        return

    archivos = sorted(ENTRADA.rglob("*.md"))

    if not archivos:
        print("No se han encontrado documentos Markdown.")
        return

    comprobar_modelos()

    buscador = None

    for archivo in archivos:

        nombre = archivo.relative_to(ENTRADA).with_suffix("")
        destino_base = SALIDA / nombre.with_suffix(".jsonl")

        def destino(fase):
            ruta = SALIDA_AMPLIADA / f"{nombre}.{fase}.jsonl"
            ruta.parent.mkdir(parents=True, exist_ok=True)
            return ruta

        if "base" in argumentos.fases:
            fase_base(archivo)

        base = [
            r for r in leer_jsonl(destino_base)
            if r.get("question") and r.get("answer")
        ]

        if "variantes" in argumentos.fases:
            fase_variantes(base, destino("variantes"))

        if {"sin_respuesta", "rag"} & set(argumentos.fases) and buscador is None:
            titulo("PREPARANDO BÚSQUEDA")
            buscador = Buscador(archivos)

        if "sin_respuesta" in argumentos.fases:
            fase_sin_respuesta(buscador, destino("sin_respuesta"), destino("rag"))

        if "rag" in argumentos.fases:
            fase_rag(
                base,
                leer_jsonl(destino("variantes")),
                buscador,
                destino("rag")
            )

        if "conversaciones" in argumentos.fases:
            fase_conversaciones(base, destino("conversaciones"))

    resumen()

    print(f"\nDatasets disponibles en: {SALIDA}")
    print("Revisa los JSONL y borra las líneas incorrectas antes de entrenar.")


if __name__ == "__main__":

    try:
        main()

    except KeyboardInterrupt:

        print("\nProcesamiento interrumpido.")
        print("El progreso se ha conservado.")
        print("Ejecuta nuevamente el script para continuar.")
        sys.exit(1)
