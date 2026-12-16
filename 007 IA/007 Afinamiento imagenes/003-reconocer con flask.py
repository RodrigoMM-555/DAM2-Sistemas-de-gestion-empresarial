import cv2
import torch
import time
import numpy as np

from flask import Flask, Response
from torch import nn
from torchvision import models

app = Flask(__name__)

# Configuración
UMBRAL = 0.50
TAMANOS = [64, 96, 128, 192, 256, 384]
BATCH_SIZE = 64
INTERVALO = 0.3
MAX_DETECCIONES = 10

# Dispositivo
dispositivo = torch.device(
    "cuda" if torch.cuda.is_available() else "cpu"
)

print("Dispositivo:", dispositivo)

# Cargamos el entrenamiento
datos = torch.load(
    "modelo.pth",
    map_location="cpu",
    weights_only=True
)

categorias = datos["categorias"]

print("Número de categorías:", len(categorias))

# Reconstruimos el modelo
modelo = models.resnet18(weights=None)

modelo.fc = nn.Linear(
    modelo.fc.in_features,
    len(categorias)
)

modelo.load_state_dict(datos["modelo"])
modelo.to(dispositivo)
modelo.eval()

# Normalización en GPU
media = torch.tensor(
    [0.485, 0.456, 0.406],
    device=dispositivo
).view(1, 3, 1, 1)

desviacion = torch.tensor(
    [0.229, 0.224, 0.225],
    device=dispositivo
).view(1, 3, 1, 1)

# Categorías que no representan logos
ignoradas = {
    "otros",
    "otro",
    "sin_logo",
    "background",
    "unknown"
}


def posiciones(longitud, tamano, paso):

    valores = list(
        range(0, longitud - tamano + 1, paso)
    )

    ultimo = longitud - tamano

    if valores and valores[-1] != ultimo:
        valores.append(ultimo)

    return valores


def reconocer(fotograma):

    alto, ancho = fotograma.shape[:2]

    regiones = []
    imagenes = []
    detecciones = []

    # Recorremos toda la imagen
    for tamano in TAMANOS:

        if tamano > min(alto, ancho):
            continue

        paso = max(16, tamano // 2)

        for y in posiciones(alto, tamano, paso):

            for x in posiciones(ancho, tamano, paso):

                recorte = fotograma[
                    y:y + tamano,
                    x:x + tamano
                ]

                recorte = cv2.resize(
                    recorte,
                    (224, 224)
                )

                recorte = cv2.cvtColor(
                    recorte,
                    cv2.COLOR_BGR2RGB
                )

                imagenes.append(recorte)

                regiones.append(
                    (x, y, tamano, tamano)
                )

    # Procesamos los recortes por lotes
    with torch.inference_mode():

        for inicio in range(
            0, len(imagenes), BATCH_SIZE
        ):

            fin = inicio + BATCH_SIZE

            batch = np.stack(
                imagenes[inicio:fin]
            )

            batch = torch.from_numpy(batch)

            batch = batch.permute(
                0, 3, 1, 2
            )

            batch = batch.to(
                dispositivo,
                dtype=torch.float32
            ) / 255.0

            batch = (
                batch - media
            ) / desviacion

            resultado = modelo(batch)

            probabilidades = torch.softmax(
                resultado,
                dim=1
            )

            confianzas, indices = probabilidades.max(
                dim=1
            )

            confianzas = confianzas.cpu().tolist()
            indices = indices.cpu().tolist()

            for i, (confianza, indice) in enumerate(
                zip(confianzas, indices)
            ):

                categoria = categorias[indice]

                # Descartamos fondos y otros
                if categoria.lower().strip() in ignoradas:
                    continue

                if confianza < UMBRAL:
                    continue

                detecciones.append({
                    "categoria": categoria,
                    "confianza": confianza,
                    "region": regiones[inicio + i]
                })

    # Eliminamos rectángulos superpuestos
    if detecciones:

        cajas = [
            list(d["region"])
            for d in detecciones
        ]

        puntuaciones = [
            d["confianza"]
            for d in detecciones
        ]

        seleccionadas = cv2.dnn.NMSBoxes(
            cajas,
            puntuaciones,
            UMBRAL,
            0.3
        )

        detecciones = [
            detecciones[int(i)]
            for i in np.array(
                seleccionadas
            ).flatten()
        ]

    detecciones.sort(
        key=lambda d: d["confianza"],
        reverse=True
    )

    return (
        detecciones[:MAX_DETECCIONES],
        len(regiones)
    )


def generar_video():

    camara = cv2.VideoCapture(0)

    camara.set(
        cv2.CAP_PROP_FRAME_WIDTH, 640
    )

    camara.set(
        cv2.CAP_PROP_FRAME_HEIGHT, 480
    )

    detecciones = []
    ultimo = 0
    tiempo_inferencia = 0
    regiones = 0

    try:

        while True:

            correcto, fotograma = camara.read()

            if not correcto:
                break

            ahora = time.monotonic()

            # No es necesario reconocer en cada fotograma
            if ahora - ultimo >= INTERVALO:

                inicio = time.monotonic()

                detecciones, regiones = reconocer(
                    fotograma
                )

                tiempo_inferencia = (
                    time.monotonic() - inicio
                )

                ultimo = time.monotonic()

            # Dibujamos todas las detecciones
            for deteccion in detecciones:

                x, y, ancho, alto = deteccion["region"]

                categoria = deteccion["categoria"]
                confianza = deteccion["confianza"]

                texto = (
                    f"{categoria} "
                    f"{confianza * 100:.1f}%"
                )

                color = (0, 255, 0)

                cv2.rectangle(
                    fotograma,
                    (x, y),
                    (x + ancho, y + alto),
                    color,
                    2
                )

                (tw, th), _ = cv2.getTextSize(
                    texto,
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.5,
                    1
                )

                ty = max(th + 6, y)

                cv2.rectangle(
                    fotograma,
                    (x, ty - th - 6),
                    (x + tw + 8, ty),
                    color,
                    -1
                )

                cv2.putText(
                    fotograma,
                    texto,
                    (x + 4, ty - 4),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.5,
                    (0, 0, 0),
                    1
                )

            # Información de diagnóstico
            textos = [
                f"Dispositivo: {dispositivo}",
                f"Regiones: {regiones}",
                f"Detecciones: {len(detecciones)}",
                f"Inferencia: {tiempo_inferencia:.3f}s"
            ]

            for i, texto in enumerate(textos):

                posicion = (10, 20 + i * 20)

                cv2.putText(
                    fotograma,
                    texto,
                    posicion,
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.5,
                    (0, 0, 0),
                    3
                )

                cv2.putText(
                    fotograma,
                    texto,
                    posicion,
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.5,
                    (255, 255, 255),
                    1
                )

            correcto, buffer = cv2.imencode(
                ".jpg",
                fotograma
            )

            if not correcto:
                continue

            yield (
                b"--frame\r\n"
                b"Content-Type: image/jpeg\r\n\r\n"
                + buffer.tobytes()
                + b"\r\n"
            )

    finally:

        camara.release()


@app.route("/video")
def video():

    return Response(
        generar_video(),
        mimetype="multipart/x-mixed-replace; boundary=frame"
    )


@app.route("/")
def index():

    return """
    <!doctype html>
    <html lang="es">
        <head>
            <meta charset="utf-8">
            <title>Reconocimiento de logos</title>
            <style>
                body{
                    background:#111;
                    color:white;
                    font-family:sans-serif;
                    text-align:center;
                    margin:20px;
                }
                img{
                    width:100%;
                    max-width:1280px;
                    border:1px solid #444;
                }
            </style>
        </head>
        <body>
            <h1>Reconocimiento de logos</h1>
            <img src="/video">
        </body>
    </html>
    """


if __name__ == "__main__":

    app.run(
        host="127.0.0.1",
        port=5000,
        threaded=True,
        debug=False
    )