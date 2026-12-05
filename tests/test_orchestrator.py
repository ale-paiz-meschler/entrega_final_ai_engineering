import os
import sys
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from dotenv import load_dotenv
from langchain_core.messages import AIMessage, HumanMessage

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

load_dotenv(dotenv_path=ROOT_DIR / ".env")
os.environ.setdefault("OPENAI_API_KEY", "test-key-for-unit-tests")
os.environ.setdefault("PINECONE_INDEX_NAME", "test-sql-errors-index")

from app.agents.analyst_agent import ImpactAssessment, build_impact_tool
from app.graph import (
    RubricValidation,
    SupervisorDecision,
    build_graph,
    route_after_validation,
    route_from_supervisor,
    supervisor_node,
    validate_before_end_node,
)
from app.state import MultiAgentState


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_supervisor_node_structured_routing_to_hitl() -> None:
    state: MultiAgentState = {
        "messages": [HumanMessage(content="Ejecutar borrado de tablas en producción")],
        "next_step": "",
        "step_count": 0,
        "rubric_ok": False,
        "validation_feedback": "",
    }
    mock_decision = SupervisorDecision(
        next_step="hitl",
        reasoning="Operación crítica sobre producción que requiere aprobación humana.",
    )
    mock_sup = MagicMock()
    mock_sup.ainvoke = AsyncMock(return_value=mock_decision)

    with patch("app.graph.structured_supervisor_llm", mock_sup):
        result = await supervisor_node(state)

    assert result["next_step"] == "hitl"
    assert result["step_count"] == 1
    mock_sup.ainvoke.assert_awaited_once()


@pytest.mark.anyio
async def test_supervisor_node_includes_validation_feedback() -> None:
    state: MultiAgentState = {
        "messages": [HumanMessage(content="Analizá el cuello de botella en la API")],
        "next_step": "",
        "step_count": 1,
        "rubric_ok": False,
        "validation_feedback": "Falta indicar severidad y acciones de mitigación.",
    }
    mock_decision = SupervisorDecision(
        next_step="analyst",
        reasoning="Se requiere análisis de severidad y mitigación para cumplir la rúbrica.",
    )
    mock_sup = MagicMock()
    mock_sup.ainvoke = AsyncMock(return_value=mock_decision)

    with patch("app.graph.structured_supervisor_llm", mock_sup):
        result = await supervisor_node(state)
        called_messages = mock_sup.ainvoke.call_args[0][0]

    assert result["next_step"] == "analyst"
    assert result["step_count"] == 2
    assert "Falta indicar severidad y acciones de mitigación." in called_messages[0].content


@pytest.mark.anyio
async def test_validator_rejects_when_rubric_fails_and_loops_to_supervisor() -> None:
    state: MultiAgentState = {
        "messages": [
            HumanMessage(content="Explicá el impacto de un deadlock en SQL"),
            AIMessage(content="Ocurre cuando dos procesos se bloquean."),
        ],
        "next_step": "FIN",
        "step_count": 2,
        "rubric_ok": False,
        "validation_feedback": "",
    }
    mock_validation = RubricValidation(
        sufficient=False,
        coherent=True,
        complete=False,
        feedback="Falta detallar prevención, detección y ejemplo práctico.",
    )
    mock_val = MagicMock()
    mock_val.ainvoke = AsyncMock(return_value=mock_validation)

    with patch("app.graph.validator_llm", mock_val):
        updated = await validate_before_end_node(state)

    assert updated["rubric_ok"] is False
    assert "prevención" in updated["validation_feedback"]
    assert route_from_supervisor({"next_step": "FIN"}) == "FIN"
    assert route_after_validation(updated) == "supervisor"


@pytest.mark.anyio
async def test_validator_approves_when_rubric_passes_and_goes_to_end() -> None:
    state: MultiAgentState = {
        "messages": [
            HumanMessage(content="Explicá el impacto de un deadlock en SQL"),
            AIMessage(content="Diagnóstico completo con causas, prevención y mitigación."),
        ],
        "next_step": "FIN",
        "step_count": 3,
        "rubric_ok": False,
        "validation_feedback": "Falta detallar prevención...",
    }
    mock_validation = RubricValidation(
        sufficient=True,
        coherent=True,
        complete=True,
        feedback="",
    )
    mock_val = MagicMock()
    mock_val.ainvoke = AsyncMock(return_value=mock_validation)

    with patch("app.graph.validator_llm", mock_val):
        updated = await validate_before_end_node(state)

    assert updated["rubric_ok"] is True
    assert updated["validation_feedback"] == ""
    assert route_after_validation(updated) == "END"


@pytest.mark.anyio
async def test_analyst_impact_tool_returns_structured_assessment() -> None:
    fake_llm = MagicMock()
    structured_mock = MagicMock()
    expected = ImpactAssessment(
        severity="ALTO",
        impact_summary="Afecta la disponibilidad del checkout y latencia de pagos.",
        key_findings=["Pool de conexiones saturado", "Timeouts en consultas sin índice"],
        recommended_actions=["Agregar índice compuesto", "Ajustar tamaño y timeout del pool"],
    )
    structured_mock.ainvoke = AsyncMock(return_value=expected)
    fake_llm.with_structured_output.return_value = structured_mock

    tool_fn = build_impact_tool(fake_llm)
    output = await tool_fn.ainvoke({"descripcion_error": "Timeouts intermitentes en checkout"})

    fake_llm.with_structured_output.assert_called_once_with(ImpactAssessment)
    assert output["severity"] == "ALTO"
    assert len(output["key_findings"]) == 2
    assert len(output["recommended_actions"]) == 2


@pytest.mark.anyio
async def test_graph_end_to_end_research_and_validation_flow() -> None:
    async def fake_hitl_node(state: MultiAgentState) -> dict[str, Any]:
        return {"step_count": state.get("step_count", 0) + 1}

    sup_calls = 0

    async def fake_sup_ainvoke(*_args: Any, **_kwargs: Any) -> SupervisorDecision:
        nonlocal sup_calls
        if sup_calls == 0:
            sup_calls += 1
            return SupervisorDecision(
                next_step="researcher",
                reasoning="Falta investigar el error SQL.",
            )
        return SupervisorDecision(
            next_step="FIN",
            reasoning="Ya se obtuvo la información necesaria.",
        )

    async def fake_val_ainvoke(*_args: Any, **_kwargs: Any) -> RubricValidation:
        return RubricValidation(
            sufficient=True,
            coherent=True,
            complete=True,
            feedback="",
        )

    mock_sup = MagicMock()
    mock_sup.ainvoke.side_effect = fake_sup_ainvoke

    mock_val = MagicMock()
    mock_val.ainvoke.side_effect = fake_val_ainvoke

    with (
        patch("app.graph.human_approval_node", side_effect=fake_hitl_node),
        patch("app.graph.structured_supervisor_llm", mock_sup),
        patch("app.graph.validator_llm", mock_val),
    ):
        compiled = build_graph()
        final_state = await compiled.ainvoke(
            {
                "messages": [HumanMessage(content="Investigá error 2627 en SQL Server")],
                "next_step": "",
                "step_count": 0,
                "rubric_ok": False,
                "validation_feedback": "",
            },
            config={"recursion_limit": 15},
        )

    assert final_state["rubric_ok"] is True
    assert len(final_state["messages"]) >= 1