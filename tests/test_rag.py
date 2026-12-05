import pytest
from langchain_core.documents import Document
from src.hybrid_retriever import RAGSystem

def test_rag_system_mocked(mocker):
    # Mockear PineconeVectorStore para evitar conexión real a la nube
    mocker.patch("src.hybrid_retriever.PineconeVectorStore")
    mocker.patch("src.hybrid_retriever.OpenAIEmbeddings")
    
    # Mockear el método retrieve del EnsembleRetriever o simular documentos devueltos
    mock_docs = [
        Document(page_content="MSSQL 2627: Violation of PRIMARY KEY constraint", metadata={"motor": "mssql"}),
        Document(page_content="ORACLE ORA-00942: table or view does not exist", metadata={"motor": "oracle"})
    ]
    
    mocker.patch("src.hybrid_retriever.EnsembleRetriever.invoke", return_value=mock_docs)

    rag = RAGSystem()
    resultados = rag.retrieve("Error SQL Server")

    assert len(resultados) <= 5
    assert any("2627" in doc.page_content for doc in resultados)
    print("✅ Test automatizado con mocks ejecutado con éxito.")