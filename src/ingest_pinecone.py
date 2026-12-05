import logging
import os
from pathlib import Path

from dotenv import load_dotenv
from langchain_community.document_loaders.csv_loader import CSVLoader
from langchain_openai import OpenAIEmbeddings
from langchain_pinecone import PineconeVectorStore
from langchain_text_splitters import RecursiveCharacterTextSplitter
from pinecone import Pinecone, ServerlessSpec

load_dotenv()

logger = logging.getLogger(__name__)


def _resolve_csv_path() -> Path:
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


def _infer_motor(content_lower: str) -> str:
    if "mssql" in content_lower:
        return "mssql"
    if "oracle" in content_lower:
        return "oracle"
    if "db2" in content_lower:
        return "db2"
    if "postgres" in content_lower or "23505" in content_lower:
        return "postgres"
    if "mysql" in content_lower or "1062" in content_lower:
        return "mysql"
    return "desconocido"


def inicializar_ingesta_pinecone() -> PineconeVectorStore:
    """Ingesta dberrors.csv con chunking, metadatos de motor y embeddings en Pinecone."""
    api_key = os.getenv("PINECONE_API_KEY")
    index_name = os.getenv("PINECONE_INDEX_NAME")
    namespace_name = os.getenv("PINECONE_NAMESPACE")
    cloud = os.getenv("PINECONE_CLOUD")
    region = os.getenv("PINECONE_REGION")
    embedding_model = os.getenv("OPENAI_EMBEDDING_MODEL")
    embedding_dimension = int(os.getenv("PINECONE_DIMENSION"))

    if not api_key or not index_name or not namespace_name:
        raise ValueError(
            "Faltan variables de configuración obligatorias en .env: "
            "PINECONE_API_KEY, PINECONE_INDEX_NAME y PINECONE_NAMESPACE."
        )

    pc = Pinecone(api_key=api_key)

    existing_indexes = [idx.name for idx in pc.list_indexes()]
    if index_name not in existing_indexes:
        logger.info(
            "Creando índice Serverless '%s' en Pinecone (%s/%s, dim=%d)...",
            index_name,
            cloud,
            region,
            embedding_dimension,
        )
        pc.create_index(
            name=index_name,
            dimension=embedding_dimension,
            metric="cosine",
            spec=ServerlessSpec(cloud=cloud, region=region),
        )

    csv_path = _resolve_csv_path()
    logger.info("Leyendo archivo CSV desde: %s", csv_path)
    loader = CSVLoader(
        file_path=str(csv_path),
        csv_args={"delimiter": ",", "quotechar": '"'},
    )
    documentos = loader.load()

    chunk_size = int(os.getenv("RAG_CHUNK_SIZE", "600"))
    chunk_overlap = int(os.getenv("RAG_CHUNK_OVERLAP", "60"))
    text_splitter = RecursiveCharacterTextSplitter.from_tiktoken_encoder(
        encoding_name="cl100k_base",
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
    )
    chunks = text_splitter.split_documents(documentos)
    logger.info("Se generaron %d chunks optimizados.", len(chunks))

    for i, chunk in enumerate(chunks):
        chunk.metadata["chunk_id"] = i
        chunk.metadata["source"] = csv_path.name
        chunk.metadata["motor"] = _infer_motor(chunk.page_content.lower())

    embeddings = OpenAIEmbeddings(model=embedding_model)
    logger.info(
        "Subiendo vectores a Pinecone (índice='%s', namespace='%s', modelo='%s')...",
        index_name,
        namespace_name,
        embedding_model,
    )
    vectorstore = PineconeVectorStore.from_documents(
        documents=chunks,
        embedding=embeddings,
        index_name=index_name,
        namespace=namespace_name,
    )
    logger.info("Ingesta en Pinecone completada con éxito.")
    return vectorstore


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    inicializar_ingesta_pinecone()