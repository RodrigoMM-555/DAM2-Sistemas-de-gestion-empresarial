#!/usr/bin/env python3

import os
import json
import time
import argparse
from pathlib import Path

import requests
import chromadb

from comun_rag import (
    TOP_K,
    SISTEMA_RAG,
    sha256,
    fragmentos_markdown,
    construir_contexto,
    mensaje_usuario_rag
)

# ============================================================
# CONFIGURATION
# ============================================================

BASE = Path(__file__).resolve().parent

INPUT_DIR = BASE / "recursos" / "001-markdown"
OUTPUT_DIR = BASE / "recursos" / "004-rag"

OLLAMA_URL = "http://localhost:11434"

EMBEDDING_MODEL = "bge-m3"
CHAT_MODEL = "rodrigo"

COLLECTION_NAME = "rodrigo_knowledge"

# El tamaño de los fragmentos y TOP_K están en comun_rag.py.

BATCH_SIZE = 16

MAX_RETRIES = 5
TIMEOUT = 300

os.environ["ANONYMIZED_TELEMETRY"] = "False"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

session = requests.Session()

# ============================================================
# UTILITIES
# ============================================================

def title(text):

    print("\n" + "=" * 70)
    print(text)
    print("=" * 70, flush=True)


# ============================================================
# OLLAMA API
# ============================================================

def ollama_request(endpoint, payload):

    for attempt in range(1, MAX_RETRIES + 1):

        try:

            response = session.post(
                OLLAMA_URL + endpoint,
                json=payload,
                timeout=TIMEOUT
            )

            response.raise_for_status()

            return response.json()

        except (
            requests.RequestException,
            ValueError
        ) as error:

            print(
                f"Ollama error "
                f"{attempt}/{MAX_RETRIES}: {error}",
                flush=True
            )

            if attempt == MAX_RETRIES:
                raise

            time.sleep(attempt * 2)


def generate_embeddings(texts):

    response = ollama_request(
        "/api/embed",
        {
            "model": EMBEDDING_MODEL,
            "input": texts,
            "truncate": False,
            "keep_alive": "30m"
        }
    )

    embeddings = response["embeddings"]

    if len(embeddings) != len(texts):

        raise RuntimeError(
            "Incorrect number of embeddings returned"
        )

    return embeddings


def check_ollama():

    title("CHECKING OLLAMA")

    response = session.get(
        OLLAMA_URL + "/api/tags",
        timeout=15
    )

    response.raise_for_status()

    models = {
        model["name"]: model
        for model in response.json()["models"]
    }

    embedding_name = EMBEDDING_MODEL

    if ":" not in embedding_name:
        embedding_name += ":latest"

    if embedding_name not in models:

        raise RuntimeError(
            f"Embedding model not installed.\n"
            f"Execute: ollama pull {EMBEDDING_MODEL}"
        )

    digest = models[embedding_name].get("digest", "")

    print("Ollama connection: OK")
    print(f"Embedding model: {EMBEDDING_MODEL}")
    print(f"Chat model: {CHAT_MODEL}")

    return digest


# ============================================================
# CHROMADB
# ============================================================

def open_database(model_digest):

    client = chromadb.PersistentClient(
        path=str(OUTPUT_DIR / "chromadb")
    )

    # Different embedding models or model revisions
    # must not share the same vector collection.

    signature = sha256(
        EMBEDDING_MODEL + ":" + model_digest
    )[:12]

    collection_name = (
        COLLECTION_NAME + "_" + signature
    )

    collection = client.get_or_create_collection(
        name=collection_name,
        embedding_function=None,
        metadata={
            "hnsw:space": "cosine",
            "embedding_model": EMBEDDING_MODEL,
            "embedding_digest": model_digest
        }
    )

    print(f"Collection: {collection_name}")
    print(f"Existing chunks: {collection.count():,}")

    return collection


# ============================================================
# MARKDOWN PROCESSING
# ============================================================

def process_markdown(path):

    source = path.relative_to(
        INPUT_DIR
    ).as_posix()

    text = path.read_text(
        encoding="utf-8-sig"
    )

    # El troceado vive en comun_rag para que 002 qa.py genere
    # los ejemplos de entrenamiento con los mismos fragmentos.

    records = {}

    for fragment in fragmentos_markdown(text, source):

        records[fragment["id"]] = {
            "id": fragment["id"],
            "document": fragment["document"],
            "metadata": {
                "company": "Rodrigo",
                "source": source,
                "section": fragment["section"],
                "chunk": fragment["chunk"],
                "characters": len(fragment["text"]),
                "content_hash": sha256(fragment["text"])
            }
        }

    return records


# ============================================================
# EXISTING DATABASE RECORDS
# ============================================================

def get_existing_records(collection):

    existing = {}

    offset = 0
    limit = 1000

    while True:

        result = collection.get(
            limit=limit,
            offset=offset,
            include=["metadatas"]
        )

        ids = result["ids"]

        if not ids:
            break

        for chunk_id, metadata in zip(
            ids,
            result["metadatas"]
        ):

            existing[chunk_id] = metadata

        offset += len(ids)

        if len(ids) < limit:
            break

    return existing


# ============================================================
# INCREMENTAL INDEXING
# ============================================================

def index_documents(collection):

    title("SCANNING MARKDOWN DOCUMENTS")

    if not INPUT_DIR.exists():

        raise RuntimeError(
            f"Input directory not found: {INPUT_DIR}"
        )

    files = sorted(
        INPUT_DIR.rglob("*.md")
    )

    if not files:

        raise RuntimeError(
            "No Markdown files found. "
            "Existing database has been preserved."
        )

    all_records = {}

    for path in files:

        records = process_markdown(path)

        all_records.update(records)

        print(
            f"{path.name}: "
            f"{len(records):,} chunks"
        )

    existing = get_existing_records(collection)

    existing_ids = set(existing)
    current_ids = set(all_records)

    new_ids = current_ids - existing_ids

    obsolete_ids = existing_ids - current_ids

    unchanged_ids = current_ids & existing_ids

    pending = [
        record
        for chunk_id, record in all_records.items()
        if chunk_id in new_ids
    ]

    title("INDEXING PLAN")

    print(f"Markdown files: {len(files):,}")
    print(f"Total chunks: {len(all_records):,}")
    print(f"Unchanged chunks: {len(unchanged_ids):,}")
    print(f"New chunks: {len(new_ids):,}")
    print(f"Obsolete chunks: {len(obsolete_ids):,}")

    total = len(pending)
    started = time.time()

    # --------------------------------------------------------
    # Generate embeddings only for new chunks.
    # --------------------------------------------------------

    for start in range(0, total, BATCH_SIZE):

        batch = pending[
            start:start + BATCH_SIZE
        ]

        documents = [
            record["document"]
            for record in batch
        ]

        embeddings = generate_embeddings(
            documents
        )

        collection.upsert(
            ids=[
                record["id"]
                for record in batch
            ],
            documents=documents,
            embeddings=embeddings,
            metadatas=[
                record["metadata"]
                for record in batch
            ]
        )

        completed = start + len(batch)

        percentage = completed / total * 100

        elapsed = time.time() - started

        speed = completed / max(
            elapsed, 0.001
        )

        remaining = (
            total - completed
        ) / max(speed, 0.001)

        print(
            f"[{percentage:6.2f}%] "
            f"{completed:,}/{total:,} | "
            f"{speed:.2f} chunks/s | "
            f"ETA: {remaining:.0f}s",
            flush=True
        )

    # --------------------------------------------------------
    # Update metadata if a chunk changed position,
    # without recalculating its embedding.
    # --------------------------------------------------------

    metadata_updates = [
        all_records[chunk_id]
        for chunk_id in unchanged_ids
        if existing[chunk_id]
        != all_records[chunk_id]["metadata"]
    ]

    for start in range(
        0,
        len(metadata_updates),
        BATCH_SIZE
    ):

        batch = metadata_updates[
            start:start + BATCH_SIZE
        ]

        collection.update(
            ids=[
                record["id"]
                for record in batch
            ],
            metadatas=[
                record["metadata"]
                for record in batch
            ]
        )

    # --------------------------------------------------------
    # Delete obsolete chunks only after successful indexing.
    # --------------------------------------------------------

    obsolete = list(obsolete_ids)

    for start in range(
        0,
        len(obsolete),
        500
    ):

        collection.delete(
            ids=obsolete[start:start + 500]
        )

    # --------------------------------------------------------
    # Save indexing statistics.
    # --------------------------------------------------------

    statistics = {
        "embedding_model": EMBEDDING_MODEL,
        "collection": collection.name,
        "documents": len(files),
        "chunks": collection.count(),
        "new_chunks": len(new_ids),
        "unchanged_chunks": len(unchanged_ids),
        "deleted_chunks": len(obsolete_ids),
        "updated_metadata": len(metadata_updates),
        "elapsed_seconds": round(
            time.time() - started, 2
        ),
        "updated_at": time.strftime(
            "%Y-%m-%d %H:%M:%S"
        )
    }

    (OUTPUT_DIR / "statistics.json").write_text(
        json.dumps(
            statistics,
            ensure_ascii=False,
            indent=2
        ),
        encoding="utf-8"
    )

    title("INDEXING COMPLETED")

    print(
        f"Total stored chunks: "
        f"{collection.count():,}"
    )

    print(f"Database: {OUTPUT_DIR / 'chromadb'}")


# ============================================================
# SEMANTIC SEARCH
# ============================================================

def search(collection, question, top_k=TOP_K):

    if collection.count() == 0:
        return []

    embedding = generate_embeddings(
        [question]
    )[0]

    results = collection.query(
        query_embeddings=[embedding],
        n_results=min(
            top_k,
            collection.count()
        ),
        include=[
            "documents",
            "metadatas",
            "distances"
        ]
    )

    records = []

    for document, metadata, distance in zip(
        results["documents"][0],
        results["metadatas"][0],
        results["distances"][0]
    ):

        records.append({
            "document": document,
            "metadata": metadata,
            "distance": distance,
            "similarity": 1 - distance
        })

    return records


# ============================================================
# RAG RESPONSE
# ============================================================

def build_messages(collection, question, history=None):
    """
    Busca los fragmentos y monta los mensajes para el modelo.

    Devuelve (resultados, mensajes). El formato sale de comun_rag,
    el mismo con el que se generan los ejemplos de entrenamiento.
    """

    history = history or []

    # Se busca solo con la pregunta actual: mezclarla con la
    # anterior hacía que "¿tiene mascotas?" recuperase "Estudios".

    results = search(
        collection,
        question
    )

    context = construir_contexto(
        result["document"]
        for result in results
    )

    messages = [
        {
            "role": "system",
            "content": SISTEMA_RAG
        },
        *history[-6:],
        {
            "role": "user",
            "content": mensaje_usuario_rag(
                context,
                question
            )
        }
    ]

    return results, messages


def generate_answer(messages, model=None, show=True):

    payload = {
        "model": model or CHAT_MODEL,
        "stream": True,
        # Qwen3 es un modelo "de razonamiento": sin esto Ollama
        # pone la respuesta en message.thinking y content llega vacío.
        "think": False,
        "keep_alive": "5m",
        "messages": messages,
        "options": {
            "temperature": 0.1,
            "num_ctx": 8192,
            "num_predict": 1024
        }
    }

    answer = ""

    with session.post(
        OLLAMA_URL + "/api/chat",
        json=payload,
        stream=True,
        timeout=TIMEOUT
    ) as response:

        response.raise_for_status()

        for line in response.iter_lines():

            if not line:
                continue

            data = json.loads(line)

            if "error" in data:

                raise RuntimeError(
                    data["error"]
                )

            content = data.get(
                "message", {}
            ).get("content", "")

            answer += content

            if show:
                print(content, end="", flush=True)

    return answer


def rag_answer(collection, question, history=None):

    results, messages = build_messages(
        collection,
        question,
        history
    )

    if not results:

        return (
            "No hay información indexada "
            "en la base de conocimiento."
        )

    print("\nRetrieved sources:")

    for index, result in enumerate(results, 1):

        print(
            f"  [{index}] "
            f"{result['metadata']['section']} | "
            f"Similarity: {result['similarity']:.3f}"
        )

    print("\nRodrigo IA: ", end="", flush=True)

    answer = generate_answer(messages)

    print("\n")

    return answer


# ============================================================
# INTERACTIVE SEMANTIC SEARCH
# ============================================================

def interactive_search(collection):

    title("SEMANTIC SEARCH")

    print("Type 'exit' to finish.")

    while True:

        question = input(
            "\nSearch: "
        ).strip()

        if question.lower() in (
            "exit", "quit", "salir"
        ):
            break

        if not question:
            continue

        results = search(
            collection,
            question
        )

        for index, result in enumerate(results, 1):

            metadata = result["metadata"]

            print("\n" + "-" * 70)

            print(f"Result: {index}")
            print(f"Source: {metadata['source']}")
            print(f"Section: {metadata['section']}")

            print(
                f"Similarity: "
                f"{result['similarity']:.4f}"
            )

            print("-" * 70)

            print(result["document"])


# ============================================================
# INTERACTIVE RAG CHAT
# ============================================================

def interactive_chat(collection):

    title("RODRIGO RAG ASSISTANT")

    print(f"Chat model: {CHAT_MODEL}")
    print(f"Embedding model: {EMBEDDING_MODEL}")
    print(f"Knowledge chunks: {collection.count():,}")

    print("\nCommands:")
    print("  /clear  - Clear conversation")
    print("  /exit   - Exit")

    history = []

    while True:

        question = input(
            "\nYou: "
        ).strip()

        if question.lower() in (
            "/exit", "exit", "salir"
        ):
            break

        if question == "/clear":

            history.clear()

            print("Conversation cleared.")

            continue

        if not question:
            continue

        try:

            answer = rag_answer(
                collection,
                question,
                history
            )

            history.extend([
                {
                    "role": "user",
                    "content": question
                },
                {
                    "role": "assistant",
                    "content": answer
                }
            ])

            history = history[-6:]

        except Exception as error:

            print(f"\nError: {error}")


# ============================================================
# MAIN
# ============================================================

def main():

    global CHAT_MODEL
    global EMBEDDING_MODEL

    parser = argparse.ArgumentParser(
        description="Rodrigo local ChromaDB RAG"
    )

    parser.add_argument(
        "--index",
        action="store_true",
        help="Create or update the RAG index"
    )

    parser.add_argument(
        "--search",
        action="store_true",
        help="Interactive semantic search"
    )

    parser.add_argument(
        "--chat",
        action="store_true",
        help="Interactive RAG chat"
    )

    parser.add_argument(
        "--model",
        default=CHAT_MODEL,
        help="Ollama chat model"
    )

    parser.add_argument(
        "--embedding",
        default=EMBEDDING_MODEL,
        help="Ollama embedding model"
    )

    args = parser.parse_args()

    CHAT_MODEL = args.model
    EMBEDDING_MODEL = args.embedding

    digest = check_ollama()

    collection = open_database(digest)

    # Default action: create or update the index.

    # Siempre se sincroniza el índice con el Markdown:
    # los fragmentos que no han cambiado no se recalculan.

    index_documents(collection)

    if args.search:

        interactive_search(collection)

    if args.chat:

        interactive_chat(collection)


if __name__ == "__main__":

    try:

        main()

    except KeyboardInterrupt:

        print("\nProcess interrupted.")
        print("Previously stored chunks are preserved.")

    except Exception as error:

        print(f"\nERROR: {error}")
        raise