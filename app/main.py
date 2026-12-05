from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging
import os
import uuid

from dotenv import load_dotenv
from fastapi import BackgroundTasks, FastAPI, HTTPException, status
from langgraph.checkpoint.redis.aio import AsyncRedisSaver
from langgraph.types import Command
from pydantic import BaseModel, Field
from redis.asyncio import Redis

from app.graph import build_graph
from app.observability import setup_observability
from app.worker import run_agent_task

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)

REDIS_URL: str = os.getenv("REDIS_URL", "redis://localhost:6379")


class TaskRequest(BaseModel):
    prompt: str = Field(..., min_length=1)


class TaskAcceptedResponse(BaseModel):
    job_id: str
    status: str


class ApprovalRequest(BaseModel):
    approved: bool


class ApprovalResponse(BaseModel):
    job_id: str
    resumed: bool
    approved: bool


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Inicializa y verifica los índices del checkpointer en Redis al arrancar."""
    logger.info("Inicializando checkpointer de Redis en %s...", REDIS_URL)
    try:
        async with AsyncRedisSaver.from_conn_string(REDIS_URL) as saver:
            await saver.setup()
        logger.info("Índices de LangGraph en Redis listos y operativos.")
    except Exception as exc:
        if "Index already exists" in str(exc):
            logger.info("Los índices de Redis ya existían previamente.")
        else:
            logger.warning("Aviso durante la inicialización del checkpointer: %s", exc)

    yield
    logger.info("Apagando aplicación FastAPI.")


setup_observability()
app = FastAPI(
    title="API Multi-Agente con LangGraph y Redis",
    version="1.0",
    lifespan=lifespan,
)


@app.post("/tasks", status_code=status.HTTP_202_ACCEPTED, response_model=TaskAcceptedResponse)
async def create_task(
    payload: TaskRequest,
    background_tasks: BackgroundTasks,
) -> TaskAcceptedResponse:
    """Recibe una tarea, inicializa su estado en Redis y la ejecuta en segundo plano."""
    job_id = str(uuid.uuid4())
    redis_client = Redis.from_url(REDIS_URL)
    try:
        await redis_client.hset(
            f"job:{job_id}",
            mapping={"status": "PENDING", "prompt": payload.prompt},
        )
    finally:
        await redis_client.aclose()

    background_tasks.add_task(run_agent_task, job_id, payload.prompt)
    return TaskAcceptedResponse(job_id=job_id, status="PENDING")


@app.get("/tasks/{job_id}")
async def get_task_status(job_id: str) -> dict[str, str]:
    """Consulta el estado actual de un trabajo desde Redis."""
    redis_client = Redis.from_url(REDIS_URL)
    try:
        job_data = await redis_client.hgetall(f"job:{job_id}")
    finally:
        await redis_client.aclose()

    if not job_data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Job no encontrado",
        )

    return {
        (k.decode() if isinstance(k, bytes) else str(k)): (
            v.decode() if isinstance(v, bytes) else str(v)
        )
        for k, v in job_data.items()
    }


@app.post("/tasks/{job_id}/approve", response_model=ApprovalResponse)
async def approve_task(job_id: str, payload: ApprovalRequest) -> ApprovalResponse:
    """Reanuda la ejecución de un grafo pausado en HITL usando AsyncRedisSaver."""
    config = {"configurable": {"thread_id": job_id}}
    redis_client = Redis.from_url(REDIS_URL)
    try:
        async with AsyncRedisSaver.from_conn_string(REDIS_URL) as checkpointer:
            app_graph = build_graph(checkpointer=checkpointer)
            async for _ in app_graph.astream(
                Command(resume={"approved": payload.approved}),
                config,
                stream_mode="values",
            ):
                pass

            state_snapshot = await app_graph.aget_state(config)
            next_nodes = getattr(state_snapshot, "next", None) or ()
            tasks = getattr(state_snapshot, "tasks", None) or ()
            has_interrupts = any(
                bool(getattr(task, "interrupts", None)) for task in tasks
            )

            if next_nodes or has_interrupts:
                await redis_client.hset(
                    f"job:{job_id}",
                    mapping={"status": "PAUSED_FOR_APPROVAL"},
                )
            else:
                await redis_client.hset(
                    f"job:{job_id}",
                    mapping={"status": "DONE"},
                )
    finally:
        await redis_client.aclose()

    return ApprovalResponse(
        job_id=job_id,
        resumed=True,
        approved=payload.approved,
    )