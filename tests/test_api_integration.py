from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import sys
from typing import Any
from unittest.mock import MagicMock, patch

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

os.environ.setdefault("OPENAI_API_KEY", "test-key-for-unit-tests")
os.environ.setdefault("PINECONE_INDEX_NAME", "test-sql-errors-index")

import httpx
import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import MemorySaver

from app.graph import RubricValidation, SupervisorDecision, build_graph
from app.main import app
from app.worker import run_agent_task


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class FakeAsyncRedis:
    """Simulación en memoria de operaciones hash usadas por la API y el worker."""

    def __init__(self, store: dict[str, dict[str, str]]) -> None:
        self._store = store

    async def hset(self, key: str, mapping: dict[str, str]) -> int:
        current = self._store.setdefault(key, {})
        current.update(mapping)
        return len(mapping)

    async def hgetall(self, key: str) -> dict[bytes, bytes]:
        data = self._store.get(key, {})
        return {k.encode(): v.encode() for k, v in data.items()}

    async def aclose(self) -> None:
        return None


@dataclass
class FakeSnapshot:
    next: tuple[str, ...]


def test_build_graph_accepts_memory_checkpointer() -> None:
    checkpointer = MemorySaver()
    compiled = build_graph(checkpointer=checkpointer)
    assert compiled is not None


@pytest.mark.anyio
async def test_api_create_get_and_not_found_job() -> None:
    fake_store: dict[str, dict[str, str]] = {}

    @asynccontextmanager
    async def noop_saver(_url: str) -> AsyncIterator[None]:
        yield None

    with (
        patch("app.main.Redis.from_url", side_effect=lambda _url: FakeAsyncRedis(fake_store)),
        patch("app.main.AsyncRedisSaver.from_conn_string", side_effect=noop_saver),
        patch("app.main.run_agent_task", new=lambda *_args, **_kwargs: None),
    ):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            not_found_res = await client.get("/tasks/inexistente-id")
            assert not_found_res.status_code == 404
            assert not_found_res.json()["detail"] == "Job no encontrado"

            create_res = await client.post(
                "/tasks",
                json={"prompt": "Diagnosticar latencia en Redis"},
            )
            assert create_res.status_code == 202
            body = create_res.json()
            assert body["status"] == "PENDING"
            job_id = body["job_id"]

            status_res = await client.get(f"/tasks/{job_id}")
            assert status_res.status_code == 200
            assert status_res.json()["status"] == "PENDING"
            assert status_res.json()["prompt"] == "Diagnosticar latencia en Redis"


@pytest.mark.anyio
async def test_worker_and_hitl_resume_integration() -> None:
    fake_store: dict[str, dict[str, str]] = {}
    memory_saver = MemorySaver()

    @asynccontextmanager
    async def fake_saver_ctx(_url: str) -> AsyncIterator[MemorySaver]:
        yield memory_saver

    class FakeCompiledGraph:
        def __init__(self, saver: MemorySaver) -> None:
            self.saver = saver

        async def astream(self, _input: Any, _config: dict[str, Any], stream_mode: str = "values"):
            yield {
                "messages": [HumanMessage(content="Ejecutar migración crítica")],
                "step_count": 1,
            }

        async def aget_state(self, _config: dict[str, Any]) -> FakeSnapshot:
            return FakeSnapshot(next=("hitl",))

    def fake_build_graph(checkpointer: Any = None) -> FakeCompiledGraph:
        return FakeCompiledGraph(checkpointer or memory_saver)

    with (
        patch("app.worker.Redis.from_url", side_effect=lambda _url: FakeAsyncRedis(fake_store)),
        patch("app.worker.AsyncRedisSaver.from_conn_string", side_effect=fake_saver_ctx),
        patch("app.worker.build_graph", side_effect=fake_build_graph),
    ):
        await run_agent_task("job-hitl-1", "Ejecutar migración crítica")

    assert fake_store["job:job-hitl-1"]["status"] == "PAUSED_FOR_APPROVAL"

    sup_calls = 0

    async def fake_sup_ainvoke(*_args: Any, **_kwargs: Any) -> SupervisorDecision:
        nonlocal sup_calls
        if sup_calls == 0:
            sup_calls += 1
            return SupervisorDecision(next_step="FIN", reasoning="Listo para validar.")
        return SupervisorDecision(next_step="FIN", reasoning="Aprobado.")

    async def fake_val_ainvoke(*_args: Any, **_kwargs: Any) -> RubricValidation:
        return RubricValidation(sufficient=True, coherent=True, complete=True, feedback="")

    mock_sup = MagicMock()
    mock_sup.ainvoke.side_effect = fake_sup_ainvoke

    mock_val = MagicMock()
    mock_val.ainvoke.side_effect = fake_val_ainvoke

    with (
        patch("app.main.AsyncRedisSaver.from_conn_string", side_effect=fake_saver_ctx),
        patch("app.graph.structured_supervisor_llm", mock_sup),
        patch("app.graph.validator_llm", mock_val),
    ):
        real_graph = build_graph(checkpointer=memory_saver)
        cfg = {"configurable": {"thread_id": "job-hitl-1"}}
        await real_graph.ainvoke(
            {
                "messages": [
                    HumanMessage(content="Ejecutar migración crítica"),
                    AIMessage(content="Plan de migración con rollback verificado."),
                ],
                "next_step": "FIN",
                "step_count": 1,
                "rubric_ok": False,
                "validation_feedback": "",
            },
            config=cfg,
        )

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            approve_res = await client.post(
                "/tasks/job-hitl-1/approve",
                json={"approved": True},
            )
            assert approve_res.status_code == 200
            assert approve_res.json() == {
                "job_id": "job-hitl-1",
                "resumed": True,
                "approved": True,
            }