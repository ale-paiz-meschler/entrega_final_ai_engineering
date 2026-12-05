from langgraph.graph import MessagesState


class MultiAgentState(MessagesState):
    """Estado compartido extendido con control de flujo y contador de pasos."""
    next_step: str
    step_count: int
    task_completed: bool
    rubric_ok: bool
    validation_feedback: str
    validation_retries: int