import asyncio
import logging
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from langchain_community.document_loaders.csv_loader import CSVLoader
from langchain_community.retrievers import BM25Retriever
from langchain_core.documents import Document
from langchain_openai import OpenAIEmbeddings
from langchain_pinecone import PineconeVectorStore
from langchain_text_splitters import RecursiveCharacterTextSplitter

load_dotenv()

logger = logging.getLogger(__name__)

# Importación segura de EnsembleRetriever compatible con distintas versiones de LangChain
try:
    from langchain.retrievers import EnsembleRetriever
except ImportError:
    from langchain_core.retrievers import BaseRetriever
    from pydantic import Field

    class EnsembleRetriever(BaseRetriever):  # type: ignore[no-redef]
        retrievers: list[Any] = Field(...)
        weights: list[float] = Field(...)

        def _get_relevant_documents(
            self,
            query: str,
            *,
            run_manager: Any = None,
        ) -> list[Document]:
            doc_scores: dict[str, dict[str, Any]] = {}
            for retriever, weight in zip(self.retrievers, self.weights):
                docs = retriever.invoke(query)
                for rank, doc in enumerate(docs):
                    score = weight * (1.0 / (rank + 1))
                    if doc.page_content in doc_scores:
                        doc_scores[doc.page_content]["score"] += score
                    else:
                        doc_scores[doc.page_content] = {"doc": doc, "score": score}

            sorted_docs = sorted(
                doc_scores.values(),
                key=lambda item: item["score"],
                reverse=True,
            )
            return [item["doc"] for item in sorted_docs[:10]]


def _resolve_db_errors_csv() -> Path:
    env_csv = os.getenv("DB_ERRORS_CSV_PATH")
    if env_csv:
        candidate = Path(env_csv)
        if candidate.exists():
            return candidate

    base_dir = Path(__file__).resolve().parent
    for candidate in (
        base_dir.parent / "data" / "dberrors.csv",
        base_dir.parent / "dberrors.csv",
        Path("dberrors.csv"),
    ):
        if candidate.exists():
            return candidate

    raise FileNotFoundError("No se encontró dberrors.csv en data/ ni en el directorio raíz.")


class RAGSystem:
    """Sistema RAG híbrido (Pinecone + BM25) Top-5 para errores de bases de datos SQL."""

    def __init__(self) -> None:
        self.index_name: str | None = os.getenv("PINECONE_INDEX_NAME")
        self.namespace_name: str | None = os.getenv("PINECONE_NAMESPACE")
        embedding_model: str = os.getenv("OPENAI_EMBEDDING_MODEL")

        if not self.index_name:
            raise ValueError("Falta la variable de entorno PINECONE_INDEX_NAME.")

        embeddings = OpenAIEmbeddings(model=embedding_model)
        vectorstore = PineconeVectorStore.from_existing_index(
            index_name=self.index_name,
            embedding=embeddings,
            namespace=self.namespace_name,
        )
        self.vector_retriever = vectorstore.as_retriever(search_kwargs={"k": 10})

        csv_path = _resolve_db_errors_csv()
        loader = CSVLoader(
            file_path=str(csv_path),
            csv_args={"delimiter": ",", "quotechar": '"'},
        )
        docs = loader.load()

        chunk_size = int(os.getenv("RAG_CHUNK_SIZE", "600"))
        chunk_overlap = int(os.getenv("RAG_CHUNK_OVERLAP", "60"))
        text_splitter = RecursiveCharacterTextSplitter.from_tiktoken_encoder(
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )
        chunk_docs = text_splitter.split_documents(docs)

        self.bm25_retriever = BM25Retriever.from_documents(chunk_docs)
        self.bm25_retriever.k = 10

        self.ensemble_retriever = EnsembleRetriever(
            retrievers=[self.bm25_retriever, self.vector_retriever],
            weights=[0.4, 0.6],
        )

    def retrieve(self, query: str) -> list[Document]:
        """Recupera de forma síncrona el Top-5 de documentos combinados."""
        return self.ensemble_retriever.invoke(query)

    async def aretrieve(self, query: str) -> list[Document]:
        """Recupera de forma asíncrona sin bloquear el event loop."""
        return await asyncio.to_thread(self.retrieve, query)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    logger.info("Inicializando RAGSystem desde el módulo híbrido...")
    rag_system = RAGSystem()
    resultados = rag_system.retrieve("Error 2627 SQL Server")
    logger.info(
        "RAGSystem cargado con éxito. Documentos recuperados en Top-5: %d",
        len(resultados),
    )