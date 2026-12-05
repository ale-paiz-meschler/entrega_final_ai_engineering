import json
import logging
import os
from pathlib import Path
from typing import Any

from src.hybrid_retriever import RAGSystem

logger = logging.getLogger(__name__)


def _resolve_golden_set_path() -> Path:
    env_path = os.getenv("GOLDEN_SET_PATH")
    if env_path:
        return Path(env_path)

    base_dir = Path(__file__).resolve().parent
    for candidate in (
        base_dir / "golden_set.json",
        base_dir.parent / "golden_set.json",
        Path("golden_set.json"),
    ):
        if candidate.exists():
            return candidate

    return base_dir / "golden_set.json"


def _doc_matches_expected(doc: Any, expected_id: str) -> bool:
    motor = str(getattr(doc, "metadata", {}).get("motor", "")).lower()
    content = str(getattr(doc, "page_content", "")).lower()
    return expected_id == motor or expected_id in content


def ejecutar_evaluacion(k: int = 5) -> dict[str, float | int]:
    """Evalúa Recall@k y Precision@k del sistema RAG híbrido sobre golden_set.json."""
    logger.info("Iniciando evaluación formal del sistema RAG (Top-%d)...", k)

    golden_path = _resolve_golden_set_path()
    try:
        with golden_path.open("r", encoding="utf-8") as f:
            golden_set: list[dict[str, str]] = json.load(f)
    except FileNotFoundError:
        logger.warning("No se encontró el archivo '%s'.", golden_path)
        return {"total": 0, "recall": 0.0, "precision": 0.0}

    if not golden_set:
        logger.warning("El archivo '%s' está vacío.", golden_path)
        return {"total": 0, "recall": 0.0, "precision": 0.0}

    rag = RAGSystem()
    total_preguntas = len(golden_set)
    aciertos_recall = 0
    precisiones_acumuladas = 0.0

    for item in golden_set:
        pregunta = item["pregunta"]
        id_esperado = item["documento_id_esperado"].lower()

        docs_recuperados = rag.retrieve(pregunta)[:k]
        relevantes_en_top_k = sum(
            1 for doc in docs_recuperados if _doc_matches_expected(doc, id_esperado)
        )
        encontrado_recall = relevantes_en_top_k > 0

        if encontrado_recall:
            aciertos_recall += 1
            recall_item = 1.0
        else:
            recall_item = 0.0

        precision_item = (
            relevantes_en_top_k / len(docs_recuperados) if docs_recuperados else 0.0
        )
        precisiones_acumuladas += precision_item

        logger.info(
            "Pregunta='%s' | Recall@%d=%.0f%% | Precision@%d=%.0f%%",
            pregunta,
            k,
            recall_item * 100,
            k,
            precision_item * 100,
        )

    global_recall = (aciertos_recall / total_preguntas) * 100
    global_precision = (precisiones_acumuladas / total_preguntas) * 100

    logger.info(
        "Resumen evaluación RAG -> Total: %d | Recall@%d: %.2f%% | Precision@%d: %.2f%%",
        total_preguntas,
        k,
        global_recall,
        k,
        global_precision,
    )
    return {
        "total": total_preguntas,
        "recall": round(global_recall, 2),
        "precision": round(global_precision, 2),
    }


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    ejecutar_evaluacion()