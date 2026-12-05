import logging
from typing import Any, Literal

from langchain.agents import create_agent
from langchain_core.messages import SystemMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class ImpactAssessment(BaseModel):
    severity: Literal["BAJO", "MODERADO", "ALTO", "CRÍTICO"] = Field(
        description="Nivel de severidad técnica y operativa del hallazgo o error SQL."
    )
    impact_summary: str = Field(
        description="Explicación técnica del impacto en el sistema, datos o flujo operativo."
    )
    key_findings: list[str] = Field(
        description="Puntos técnicos clave identificados."
    )
    recommended_actions: list[str] = Field(
        description="Pasos concretos recomendados para mitigar o resolver."
    )


def build_impact_tool(llm: ChatOpenAI) -> Any:
    structured_llm = llm.with_structured_output(ImpactAssessment)

    @tool
    async def analizar_severidad_y_impacto(descripcion_error: str) -> dict[str, Any]:
        """Analiza de forma estructurada la severidad, impacto y acciones recomendadas para un error o hallazgo SQL."""
        logger.debug("Evaluando severidad e impacto de error SQL...")
        assessment: ImpactAssessment = await structured_llm.ainvoke(
            [
                SystemMessage(
                    content=(
                        "Sos un analista técnico senior en bases de datos SQL. Evaluá con rigor "
                        "el error o hallazgo y devolvé severidad, impacto, hallazgos clave y "
                        "acciones recomendadas."
                    )
                ),
                ("user", descripcion_error),
            ]
        )
        return assessment.model_dump_json()

    return analizar_severidad_y_impacto


def get_analyst_agent(llm: ChatOpenAI) -> Any:
    impact_tool = build_impact_tool(llm)
    return create_agent(
        model=llm,
        tools=[impact_tool],
        system_prompt=(
            "Eres el agente Analyst. Recibes la información recopilada por el Researcher y el pedido original del usuario. "
            "Reglas: "
            "1. Analiza todos los códigos de error relevantes proporcionados por el Researcher (no omitas registros válidos que apliquen al caso). "
            "2. Para cada código que evalúes, llama a `analizar_severidad_y_impacto` antes de emitir tu diagnóstico final. "
            "3. Si el código analizado no coincide exactamente con un criterio pedido por el usuario (por ejemplo, el prefijo o número inicial), "
            "acláralo de forma breve y objetiva sin invalidar el análisis técnico del error encontrado. "
            "4. Estructura la respuesta con diagnóstico, severidad, impacto, hallazgos clave y acciones recomendadas concretas."
        ),
    )