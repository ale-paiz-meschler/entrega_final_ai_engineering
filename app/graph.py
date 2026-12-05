import logging
import os
from typing import Any, Literal

from dotenv import load_dotenv
from langchain_core.messages import SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from app.agents.analyst_agent import get_analyst_agent
from app.agents.research_agent import get_research_agent
from app.hitl import human_approval_node
from app.state import MultiAgentState

load_dotenv()

logger = logging.getLogger(__name__)

MODEL_NAME: str = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
MAX_STEPS: int = int(os.getenv("MAX_GRAPH_STEPS", "9"))
MAX_VALIDATION_RETRIES: int = int(os.getenv("MAX_VALIDATION_RETRIES", "1"))


class SupervisorDecision(BaseModel):
    next_step: Literal["researcher", "analyst", "hitl", "FIN"] = Field(
        description="Próximo nodo a ejecutar o 'FIN' cuando el trabajo cumpla los criterios."
    )
    reasoning: str = Field(
        description="Justificación breve de la decisión de ruteo."
    )


class RubricValidation(BaseModel):
    sufficient: bool = Field(
        description="¿La información responde con datos concretos y suficientes a lo pedido?"
    )
    coherent: bool = Field(
        description="¿Es consistente y no contradice el contexto ni los pasos previos?"
    )
    complete: bool = Field(
        description="¿Cubre todos los aspectos solicitados por el usuario o aclara explícitamente si no hay coincidencias?"
    )
    feedback: str = Field(
        description="Qué falta o qué hay que corregir si no aprueba la rúbrica."
    )


llm = ChatOpenAI(model=MODEL_NAME, temperature=0)
structured_supervisor_llm = llm.with_structured_output(SupervisorDecision)
validator_llm = llm.with_structured_output(RubricValidation)

researcher_compiled = get_research_agent(llm)
analyst_compiled = get_analyst_agent(llm)

SUPERVISOR_PROMPT = (
    "Eres el Supervisor estricto de un flujo multi-agente de análisis e investigación "
    "de errores de bases de datos SQL.\n"
    f"REGLA DE PARADA ANTIBUCLE (CRÍTICO): Si el contador de pasos (step_count) es mayor o igual a {MAX_STEPS}, "
    "o si ya se ejecutó 'researcher' y no se encontraron coincidencias exactas tras un reintento, "
    "debes responder 'FIN'.\n"
    "Si ya se obtuvieron errores de la base de conocimiento y aún no fueron evaluados por 'analyst', "
    "enruta a 'analyst' antes de 'FIN'.\n"
    "Si recibiste feedback de validación previa indicando que faltó buscar de nuevo, enruta a 'researcher' "
    "una sola vez como máximo; si ya reintentaste o sigue sin haber coincidencias exactas, cerrá con 'FIN'.\n"
    "Si la tarea involucra operaciones críticas o de alto impacto, enruta a 'hitl'.\n\n"
    "Especialistas disponibles:\n"
    "1. 'researcher': Para buscar información técnica y errores SQL.\n"
    "2. 'analyst': Para procesar y analizar la severidad y el impacto de todos los códigos devueltos.\n"
    "3. 'hitl': Para aprobación humana obligatoria.\n"
    "4. 'FIN': Cuando ya se cuenta con lo necesario para cerrar o no hay más búsquedas útiles por hacer.\n"
    "Si ya existe una APROBACIÓN HUMANA OTORGADA en los mensajes para la operación actual, no vuelvas a enrutar a 'hitl'; avanzá con 'researcher', 'analyst' o 'FIN'.\n"
    "Si la operación fue RECHAZADA por el operador humano, no vuelvas a enrutar a 'hitl'; respondé 'FIN' para cerrar la tarea."
)


async def run_researcher(state: MultiAgentState) -> dict[str, Any]:
    logger.info("[Nodo Investigador] Ejecutando búsqueda técnica...")
    response = await researcher_compiled.ainvoke(state)
    return {
        "messages": response["messages"],
        "step_count": state.get("step_count", 0) + 1,
    }


async def run_analyst(state: MultiAgentState) -> dict[str, Any]:
    logger.info("[Nodo Analista] Ejecutando análisis técnico...")
    response = await analyst_compiled.ainvoke(state)
    return {
        "messages": response["messages"],
        "step_count": state.get("step_count", 0) + 1,
    }


async def supervisor_node(state: MultiAgentState) -> dict[str, Any]:
    current_steps = state.get("step_count", 0)
    logger.info("[Nodo Supervisor] Paso actual %d/%d. Evaluando ruta...", current_steps, MAX_STEPS)

    if state.get("task_completed"):
        logger.info("Tarea marcada como completada/abortada tras decisión humana. Cerrando (FIN).")
        return {"next_step": "FIN", "step_count": current_steps + 1}

    if current_steps >= MAX_STEPS:
        logger.info("Límite de pasos alcanzado. Forzando cierre (FIN).")
        return {"next_step": "FIN", "step_count": current_steps + 1}

    feedback = state.get("validation_feedback", "")
    extra = f"\nFeedback de validación previa a corregir: {feedback}" if feedback else ""

    decision: SupervisorDecision = await structured_supervisor_llm.ainvoke(
        [SystemMessage(content=SUPERVISOR_PROMPT + extra)] + state["messages"]
    )
    logger.info("Supervisor decide: %s (%s)", decision.next_step, decision.reasoning)
    return {"next_step": decision.next_step, "step_count": current_steps + 1}


async def validate_before_end_node(state: MultiAgentState) -> dict[str, Any]:
    retries = state.get("validation_retries", 0)

    if state.get("task_completed") or state.get("step_count", 0) >= MAX_STEPS:
        logger.info("Cerrando validación sin reintentar (task_completed o MAX_STEPS).")
        return {"rubric_ok": True, "validation_feedback": ""}

    if retries >= MAX_VALIDATION_RETRIES:
        logger.info(
            "Máximo de reintentos de validación alcanzado (%d/%d). Aprobando cierre.",
            retries,
            MAX_VALIDATION_RETRIES,
        )
        return {"rubric_ok": True, "validation_feedback": ""}

    validation: RubricValidation = await validator_llm.ainvoke(
        [
            SystemMessage(
                content=(
                    "Evaluá el estado actual con esta rúbrica:\n"
                    "1. Suficiencia: la información responde con datos concretos o explica claramente por qué no hubo coincidencias.\n"
                    "2. Coherencia: no hay contradicciones internas ni con el prompt del usuario "
                    "(si se pidió un código con un prefijo/número inicial y no aparece en la base, debe aclararse con transparencia).\n"
                    "3. Completitud: los registros relevantes devueltos fueron considerados o se aclaró la ausencia de coincidencias.\n"
                    "No rechaces solo porque no existan registros que cumplan el criterio si ya se consultó la base y se explicó con claridad."
                )
            )
        ]
        + state["messages"]
    )
    passed = validation.sufficient and validation.coherent and validation.complete
    return {
        "rubric_ok": passed,
        "validation_feedback": "" if passed else validation.feedback,
        "validation_retries": retries if passed else retries + 1,
    }


def route_from_supervisor(state: MultiAgentState) -> str:
    return state.get("next_step", "FIN")


def route_after_validation(state: MultiAgentState) -> Literal["END", "supervisor"]:
    return "END" if state.get("rubric_ok") else "supervisor"


def build_graph(checkpointer: Any = None) -> Any:
    """Construye y compila el StateGraph inyectando el checkpointer."""
    workflow = StateGraph(MultiAgentState)

    workflow.add_node("supervisor", supervisor_node)
    workflow.add_node("researcher", run_researcher)
    workflow.add_node("analyst", run_analyst)
    workflow.add_node("hitl", human_approval_node)
    workflow.add_node("validator", validate_before_end_node)

    workflow.add_edge(START, "supervisor")

    workflow.add_conditional_edges(
        "supervisor",
        route_from_supervisor,
        {
            "researcher": "researcher",
            "analyst": "analyst",
            "hitl": "hitl",
            "FIN": "validator",
        },
    )

    workflow.add_conditional_edges(
        "validator",
        route_after_validation,
        {
            "END": END,
            "supervisor": "supervisor",
        },
    )

    workflow.add_edge("researcher", "supervisor")
    workflow.add_edge("analyst", "supervisor")
    workflow.add_edge("hitl", "supervisor")

    return workflow.compile(checkpointer=checkpointer)