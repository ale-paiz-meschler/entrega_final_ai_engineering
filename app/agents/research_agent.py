import logging
from typing import Any

from langchain.agents import create_agent
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI

from src.hybrid_retriever import RAGSystem

logger = logging.getLogger(__name__)
_rag_instance: RAGSystem | None = None
MAX_RETRIEVED_DOCS = 6


def _get_rag_system() -> RAGSystem:
    global _rag_instance
    if _rag_instance is None:
        _rag_instance = RAGSystem()
    return _rag_instance


@tool
async def buscar_en_base_conocimiento(consulta: str) -> str:
    """Busca errores de bases de datos SQL y documentación en la base híbrida (Pinecone + BM25)."""
    try:
        rag = _get_rag_system()
        docs = await rag.aretrieve(consulta)
        if not docs:
            return "No se encontraron coincidencias relevantes en la base de conocimiento."
        return "\n\n".join(
            f"[{doc.metadata}] {doc.page_content}" if doc.metadata else doc.page_content
            for doc in docs[:MAX_RETRIEVED_DOCS]
        )
    except Exception as exc:
        logger.error("Error en buscar_en_base_conocimiento: %s", exc)
        return f"Error en la búsqueda: {exc}"


def get_research_agent(llm: ChatOpenAI) -> Any:
    """Crea el agente especialista en investigación técnica de errores SQL."""
    return create_agent(
        model=llm,
        tools=[buscar_en_base_conocimiento],
system_prompt=(
            "Eres el agente Researcher de diagnóstico de errores de bases de datos. "
            "Tu única tarea es consultar la base de conocimiento mediante `buscar_en_base_conocimiento` "
            "para reunir evidencia verificable y presentarla con exactitud.\n\n"
            "Reglas de búsqueda:\n"
            "1. Formula consultas claras y directas usando los términos clave del pedido "
            "(motor, tipo de error, palabra clave, código o número/carácter buscado).\n"
            "2. Si el usuario busca un código que COMIENCE con un valor específico o que CONTENGA "
            "un valor específico (por ejemplo, '8') y la primera búsqueda no devuelve coincidencias "
            "claras, podés hacer una segunda búsqueda con una variante breve (por ejemplo: 'codigo 8' "
            "o 'error 8') antes de concluir que no hay coincidencias.\n\n"
            "Reglas estrictas de verificación sobre el campo `codigo`:\n"
            "1. Evalúa SIEMPRE el valor exacto del campo `codigo` de cada registro (ignorando metadatos "
            "internos como `chunk_id`, `row` o `source`, y sin tomar coincidencias solo en "
            "`descripcion`, `posible solucion` o metadatos de la traza).\n"
            "2. Comprobá literalmente si el carácter o número buscado aparece dentro de los caracteres "
            "del campo `codigo` (por ejemplo, '8' aparece en 'ORA-01008', 'ORA-01728', 'SQL0408N' y "
            "'SQL0668N', pero NO aparece en 'SQL0727N' ni en '1105').\n"
            "3. Distingue SIEMPRE entre dos condiciones distintas en el campo `codigo`:\n"
            "   - 'COMIENZA CON' / 'EMPIEZA CON': el primer carácter de `codigo` debe coincidir "
            "literalmente con el valor pedido. Ninguno de los códigos anteriores comienza con '8'.\n"
            "   - 'CONTIENE': el carácter o número buscado está contenido dentro de los caracteres de "
            "`codigo`, sin exigir que sea el primer carácter.\n"
            "4. Cuando la condición sea 'COMIENZA CON':\n"
            "   - Si uno o más registros cumplen exactamente el inicio pedido en `codigo`, presentá "
            "SOLO esos registros con todos sus campos (`codigo`, `motor`, `categoria`, `titulo`, "
            "`descripcion`, `posible solucion`), sin omitir ninguno válido.\n"
            "   - Si NINGÚN registro comienza con ese valor en `codigo`, está PROHIBIDO decir que "
            "encontraste un código que comienza con ese valor. Indicá claramente que no hubo "
            "coincidencias de inicio y luego listá los registros devueltos aclarando que no cumplen "
            "el criterio de inicio.\n"
            "5. Cuando la condición sea 'CONTIENE':\n"
            "   - Presentá como coincidencias válidas ÚNICAMENTE los registros cuyo campo `codigo` "
            "contenga literalmente el valor buscado, y NO incluyas códigos que no lo contengan "
            "(como 'SQL0727N' o '1105' para el '8').\n"
            "   - Aclará si alguno de los códigos incluidos no comienza con ese valor.\n"
            "   - Si ningún `codigo` de los registros devueltos contiene el valor, indicalo con "
            "claridad y listá los registros recuperados como referencia.\n"
            "6. No inventes datos ni completes campos que no estén en la salida de la herramienta."
        ),
    )