import logging
import os

from dotenv import load_dotenv
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.redis.aio import AsyncRedisSaver
from redis.asyncio import Redis

from app.graph import build_graph

load_dotenv()

logger = logging.getLogger(__name__)
REDIS_URL: str = os.getenv("REDIS_URL", "redis://localhost:6379/0")


def _is_paused_for_approval(state_snapshot: object) -> bool:
    next_nodes = getattr(state_snapshot, "next", None) or ()
    tasks = getattr(state_snapshot, "tasks", None) or ()
    has_interrupts = any(bool(getattr(task, "interrupts", None)) for task in tasks)
    return bool(next_nodes) or has_interrupts


async def run_agent_task(job_id: str, prompt: str) -> None:
    """Ejecuta el grafo multi-agente en segundo plano y actualiza el estado del job en Redis."""
    redis_client = Redis.from_url(REDIS_URL)
    try:
        await redis_client.hset(f"job:{job_id}", mapping={"status": "RUNNING"})

        async with AsyncRedisSaver.from_conn_string(REDIS_URL) as checkpointer:
            compiled_graph = build_graph(checkpointer=checkpointer)
            config = {
                "configurable": {"thread_id": job_id},
                "recursion_limit": 15,
            }
            initial_state = {
                "messages": [HumanMessage(content=prompt)],
                "next_step": "",
                "step_count": 0,
                "task_completed": False,
                "rubric_ok": False,
                "validation_feedback": "",
                "validation_retries": 0,
            }

            async for _ in compiled_graph.astream(
                initial_state,
                config,
                stream_mode="values",
            ):
                pass

            state_snapshot = await compiled_graph.aget_state(config)
            if _is_paused_for_approval(state_snapshot):
                await redis_client.hset(
                    f"job:{job_id}",
                    mapping={"status": "PAUSED_FOR_APPROVAL"},
                )
            else:
                await redis_client.hset(
                    f"job:{job_id}",
                    mapping={"status": "DONE"},
                )

    except Exception as exc:
        error_msg = str(exc)
        if "Index already exists" in error_msg:
            logger.warning(
                "Concurrencia tolerada: índice ya existente en job %s. Marcando DONE.",
                job_id,
            )
            await redis_client.hset(f"job:{job_id}", mapping={"status": "DONE"})
        else:
            logger.error(
                "Error en background worker para job %s: %s",
                job_id,
                error_msg,
            )
            await redis_client.hset(
                f"job:{job_id}",
                mapping={"status": "FAILED", "error": error_msg},
            )
    finally:
        await redis_client.aclose()