# Entrega final: Sistema Multi-Agente para diagnóstico de errores SQL

API asíncrona construida con **FastAPI**, **LangGraph**, **Redis** (`AsyncRedisSaver` y gestión de estado de jobs), recuperación híbrida (**Pinecone + BM25**) y trazabilidad en **Arize Phoenix** y **LangSmith**.

Este proyecto fue desarrollado utilizando **Visual Studio Code 1.101.2** en una notebook con **Ubuntu 24.04.2 LTS**.

> **Nota de entorno:** Debido a las restricciones de una máquina corporativa sin permisos de administrador (`sudo`), el flujo de instalación tradicional del sistema operativo fue adaptado utilizando **`uv`**, permitiendo configurar un entorno aislado sin requerir privilegios elevados.

---

## Diagrama de Flujo del Grafo de Agentes

```mermaid
flowchart TD
    START([START]) --> supervisor[supervisor]
    supervisor -->|researcher| researcher[researcher]
    supervisor -->|analyst| analyst[analyst]
    supervisor -->|hitl| hitl[hitl]
    supervisor -->|FIN| validator[validator]

    researcher --> supervisor
    analyst --> supervisor
    hitl --> supervisor

    validator -->|rubric_ok = true / max retries| END([END])
    validator -->|rubric_ok = false| supervisor
```

* **`supervisor`**: decide el próximo nodo (`researcher`, `analyst`, `hitl` o `FIN`) respetando `MAX_GRAPH_STEPS` y evitando bucles.
* **`researcher`**: consulta la base híbrida (`Pinecone + BM25`) mediante `buscar_en_base_conocimiento` y verifica estrictamente el campo `codigo` (`comienza con` vs. `contiene`).
* **`analyst`**: evalúa severidad, impacto, hallazgos clave y acciones recomendadas mediante `analizar_severidad_y_impacto`.
* **`hitl`**: pausa el flujo con `interrupt` para aprobación o rechazo humano en operaciones críticas.
* **`validator`**: audita suficiencia, coherencia y completitud antes de cerrar (`END`) o devolver retroalimentación al `supervisor` hasta `MAX_VALIDATION_RETRIES`.

---

## Estructura del Proyecto

```text
CURSO_AI_ENGINEERING_ENTREGA_FINAL/
├── app/
│   ├── agents/
│   │   ├── analyst_agent.py
│   │   └── research_agent.py
│   ├── __init__.py
│   ├── graph.py
│   ├── hitl.py
│   ├── main.py
│   ├── observability.py
│   ├── state.py
│   └── worker.py
├── data/
│   └── dberrors.csv
├── evidencias/
├── src/
│   ├── evaluate.py
│   ├── golden_set.json
│   ├── hybrid_retriever.py
│   ├── ingest_pinecone.py
│   └── schemas.py
├── tests/
├── .env
├── .env.example
├── .gitignore
├── docker-compose.yml
├── Dockerfile
├── README.md
└── requirements.txt
```

---

## Configuración del entorno (sin permisos de administrador)

Para sortear las limitaciones de instalación de paquetes del sistema (`apt` / `ensurepip`), se utilizó **`uv`**, permitiendo gestionar entornos virtuales y dependencias en el espacio de usuario.

1. **Instalar `uv` y crear el entorno virtual con Python 3.12:**
   ```bash
   curl -LsSf [https://astral.sh/uv/install.sh](https://astral.sh/uv/install.sh) | sh
   source $HOME/.local/bin/env
   uv --version
   uv venv --python 3.12
   ```

2. **Activar el entorno virtual:**
   ```bash
   source .venv/bin/activate
   ```

3. **Instalar dependencias requeridas:**
   ```bash
   uv pip install fastapi uvicorn langgraph langgraph-checkpoint-redis redis langchain-openai langchain-pinecone langchain-community pydantic python-dotenv openinference-instrumentation-langchain arize-phoenix
   ```

---

## Configuración de credenciales (`.env`)

Copiar el archivo de plantilla y completar las variables necesarias:

```bash
cp .env.example .env
```

```env
OPENAI_API_KEY=
ANTHROPIC_API_KEY=
GOOGLE_API_KEY=
PHOENIX_API_KEY=
PHOENIX_COLLECTOR_ENDPOINT=http://phoenix:4317
PHOENIX_PROJECT_NAME=sql-errors-multi-agent

# Credenciales y Configuración de Pinecone
PINECONE_API_KEY=
PINECONE_INDEX_NAME=ai-engineering-index
PINECONE_NAMESPACE=dberrors
PINECONE_CLOUD=aws
PINECONE_REGION=us-east-1
PINECONE_DIMENSION=1536

LANGSMITH_TRACING=true
LANGSMITH_ENDPOINT=[https://api.smith.langchain.com](https://api.smith.langchain.com)
LANGSMITH_API_KEY=
LANGSMITH_PROJECT=mi-api-agente-multi-agente

REDIS_URL=redis://localhost:6379
BASE_URL=http://localhost:8000

OPENAI_MODEL=gpt-4o-mini
MAX_GRAPH_STEPS=9
OPENAI_EMBEDDING_MODEL=text-embedding-3-small
OPENAI_EMBEDDING_DIMENSION=
MAX_VALIDATION_RETRIES=1
```

---

## Despliegue local con una sola instrucción

Levantar todos los servicios (`redis`, `phoenix` y `api`) en un único comando:

```bash
docker compose up -d --build
```

Comandos útiles de operación:

```bash
# Ver estado de los contenedores
docker compose ps

# Ver logs en tiempo real
docker compose logs -f

# Detener y limpiar volúmenes
docker compose down -v
```

---

## Pruebas de la API y escenarios

### 1. Job inexistente (404)

```bash
curl -i http://localhost:8000/tasks/no-existe
```

### 2. Escenario HITL — Pausa y aprobación (`POST /tasks/{job_id}/approve`)

```bash
JOB_HITL=$(curl -s -X POST http://localhost:8000/tasks \
  -H "Content-Type: application/json" \
  -d '{
    "prompt": "Ejecutar una migración crítica en producción que altera la clave primaria y elimina filas duplicadas históricas en una tabla con millones de registros; requiere aprobación humana antes de aplicar."
  }' | python3 -c "import sys, json; print(json.load(sys.stdin)['job_id'])")

echo "Job HITL: $JOB_HITL"
curl -s http://localhost:8000/tasks/$JOB_HITL | python3 -m json.tool

curl -s -X POST http://localhost:8000/tasks/$JOB_HITL/approve \
  -H "Content-Type: application/json" \
  -d '{"approved": true}' | python3 -m json.tool

curl -s http://localhost:8000/tasks/$JOB_HITL | python3 -m json.tool
```

### 3. Escenario HITL — Rechazo

```bash
JOB_HITL_REJECT=$(curl -s -X POST http://localhost:8000/tasks \
  -H "Content-Type: application/json" \
  -d '{
    "prompt": "Aplicar un script de limpieza destructiva (DELETE sin filtro de ventana temporal) sobre registros antiguos; requiere aprobación previa."
  }' | python3 -c "import sys, json; print(json.load(sys.stdin)['job_id'])")

curl -s http://localhost:8000/tasks/$JOB_HITL_REJECT | python3 -m json.tool

curl -s -X POST http://localhost:8000/tasks/$JOB_HITL_REJECT/approve \
  -H "Content-Type: application/json" \
  -d '{"approved": false}' | python3 -m json.tool

curl -s http://localhost:8000/tasks/$JOB_HITL_REJECT | python3 -m json.tool
```

### 4. Validación y cierre con criterio de inicio vs. contenido

```bash
JOB_ID=$(curl -s -X POST http://localhost:8000/tasks \
  -H "Content-Type: application/json" \
  -d '{"prompt": "Analizar un código de error, que comienza con el número 8, en una base de datos relacional muy popular"}' \
  | python3 -c "import sys, json; print(json.load(sys.stdin)['job_id'])")

curl -s http://localhost:8000/tasks/$JOB_ID | python3 -m json.tool
```

### 5. Observabilidad y pruebas de carga

* Abrir `http://localhost:6006` en el navegador y verificar el proyecto `sql-errors-multi-agent` en Arize Phoenix (y `mi-api-agente-multi-agente` en LangSmith).
* Ejecutar pruebas de carga concurrente:
  ```bash
  python3 load_test.py
  ```
