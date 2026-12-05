import logging
from typing import Any

from langchain_core.messages import AIMessage
from langgraph.types import interrupt
from pydantic import BaseModel

from app.state import MultiAgentState

logger = logging.getLogger(__name__)


class ApprovalDecision(BaseModel):
    approved: bool = False


def human_approval_node(state: MultiAgentState) -> dict[str, Any]:
    """Pausa la ejecución del grafo cuando se requiere aprobación humana (HITL)."""
    logger.info("Tarea identificada como CRÍTICA. Pausando ejecución para revisión humana.")

    messages = state.get("messages", [])
    last_message = messages[-1] if messages else None
    current_summary = (
        last_message.get("content", "")
        if isinstance(last_message, dict)
        else getattr(last_message, "content", "")
    )

    raw_approval = interrupt(
        {
            "question": "¿Aprueba la ejecución de la herramienta con alto impacto transaccional?",
            "current_summary": current_summary,
        }
    )

    decision = ApprovalDecision.model_validate(
        raw_approval if isinstance(raw_approval, dict) else {}
    )

    if decision.approved:
        logger.info("Aprobación humana recibida. Continuando flujo.")
        return {
            "task_completed": False,
            "messages": [
                AIMessage(
                    content=(
                        "APROBACIÓN HUMANA OTORGADA para la operación crítica solicitada. "
                        "Continuar con el flujo de investigación/análisis o cierre sin volver a pedir HITL "
                        "salvo que surja una nueva acción crítica distinta."
                    )
                )
            ],
        }

    logger.info("Rechazado por el operador humano. Abortando tarea.")
    return {
        "task_completed": True,
        "next_step": "FIN",
        "messages": [
            AIMessage(
                content="Operación RECHAZADA por el operador humano. No ejecutar cambios críticos y finalizar."
            )
        ],
    }