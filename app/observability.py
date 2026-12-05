import logging
import os
from urllib.parse import urlparse

from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)


def _set_env_if_present(key: str, value: str | None) -> None:
    if value is not None and value.strip() != "":
        os.environ[key] = value.strip()


def _resolve_phoenix_register_kwargs(
    endpoint: str,
    project_name: str,
    api_key: str,
) -> dict[str, object]:
    kwargs: dict[str, object] = {
        "project_name": project_name,
        "endpoint": endpoint,
    }

    parsed = urlparse(endpoint)
    if parsed.port == 6006 or "/v1/traces" in parsed.path:
        kwargs["protocol"] = "http/protobuf"

    if api_key:
        kwargs["api_key"] = api_key

    return kwargs


def setup_observability() -> None:
    """Configura trazabilidad con Arize Phoenix (y LangSmith si está definido)."""
    phoenix_endpoint = os.getenv("PHOENIX_COLLECTOR_ENDPOINT", "").strip()
    phoenix_project = os.getenv("PHOENIX_PROJECT_NAME", "sql-errors-multi-agent").strip()
    phoenix_api_key = os.getenv("PHOENIX_API_KEY", "").strip()

    if phoenix_endpoint:
        _set_env_if_present("PHOENIX_COLLECTOR_ENDPOINT", phoenix_endpoint)
        _set_env_if_present("PHOENIX_PROJECT_NAME", phoenix_project)
        _set_env_if_present("PHOENIX_API_KEY", phoenix_api_key)
        try:
            from phoenix.otel import register

            register_kwargs = _resolve_phoenix_register_kwargs(
                endpoint=phoenix_endpoint,
                project_name=phoenix_project,
                api_key=phoenix_api_key,
            )
            tracer_provider = register(**register_kwargs)  # type: ignore[arg-type]

            try:
                from openinference.instrumentation.langchain import LangChainInstrumentor

                LangChainInstrumentor().instrument(tracer_provider=tracer_provider)
            except ImportError:
                logger.warning(
                    "Falta 'openinference-instrumentation-langchain'; "
                    "se registró Phoenix pero no se instrumentó LangChain automáticamente."
                )

            logger.info(
                "Observabilidad Arize Phoenix activa (proyecto=%s, endpoint=%s).",
                phoenix_project,
                phoenix_endpoint,
            )
        except ImportError:
            logger.warning(
                "PHOENIX_COLLECTOR_ENDPOINT está definido (%s), pero 'arize-phoenix-otel' "
                "no está instalado en el entorno.",
                phoenix_endpoint,
            )
        except Exception as exc:
            logger.warning("No se pudo inicializar Arize Phoenix: %s", exc)

    _set_env_if_present("LANGSMITH_TRACING", os.getenv("LANGSMITH_TRACING"))
    _set_env_if_present("LANGSMITH_ENDPOINT", os.getenv("LANGSMITH_ENDPOINT"))
    _set_env_if_present("LANGSMITH_API_KEY", os.getenv("LANGSMITH_API_KEY"))
    _set_env_if_present("LANGSMITH_PROJECT", os.getenv("LANGSMITH_PROJECT"))
    if os.getenv("LANGSMITH_TRACING", "").lower() == "true":
        logger.info("Observabilidad LangSmith habilitada.")