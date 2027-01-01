# Deployment Guide

Complete deployment guide for the Warehouse Operational Assistant.

## Table of Contents

- [Quick Start](#quick-start)
- [Prerequisites](#prerequisites)
- [Environment Configuration](#environment-configuration)
- [NVIDIA NIMs Deployment & Configuration](#nvidia-nims-deployment--configuration)
- [Deployment Options](#deployment-options)
- [Post-Deployment Setup](#post-deployment-setup)
- [Access Points](#access-points)
- [Monitoring & Maintenance](#monitoring--maintenance)
- [Troubleshooting](#troubleshooting)

## Quick Start

### Setup Options

**Option 1: Interactive Jupyter Notebook Setup (Recommended for First-Time Users)**

📓 **[MAIW v2 Getting Started (canonical)](notebooks/MAIW_v2_Getting_Started.ipynb)**

The canonical developer notebook walks through the full end-to-end journey — environment
validation, Warehouse World generation, scenario activation, Copilot interaction, SOP-driven
agent execution, governance, outcome observation, and the Model Gateway Evaluation Lab.

**Legacy setup notebook** (still valid for infrastructure-only setup):
📓 [`notebooks/setup/complete_setup_guide.ipynb`](notebooks/setup/complete_setup_guide.ipynb)
This infrastructure-focused notebook provides automated environment validation, API key
configuration, database setup, user creation, and service health checks. Use it if you only
need the infrastructure layer without the full MAIW v2 developer journey.

**To use the canonical notebook:**
1. Open `notebooks/MAIW_v2_Getting_Started.ipynb` in Jupyter Lab/Notebook
2. Follow the interactive cells step by step
3. The notebook will guide you through the complete MAIW v2 developer journey

**Option 2: Command-Line Setup (For Experienced Users)**

### Full Stack with Docker Compose

This sets up the full stack: databases, the four MCP servers, the API and the UI.
To try MAIW without databases, the [README Quickstart](README.md#quickstart) (Demo
Mode) is faster.

```bash
# 1. Clone repository
git clone  https://github.com/NVIDIA-AI-Blueprints/Multi-Agent-Intelligent-Warehouse.git
cd Multi-Agent-Intelligent-Warehouse

# 2. Verify Node.js version (recommended before setup)
./scripts/setup/check_node_version.sh

# 3. Setup environment (creates env/ and installs requirements.txt)
./scripts/setup/setup_environment.sh
# Then install the MAIW packages (editable) into the same venv — setup_environment.sh
# does not, and the API (maiw_api) cannot start without them:
source env/bin/activate
pip install -e packages/maiw-contracts -e packages/maiw-mcp -e packages/maiw-state \
    -e packages/maiw-models -e packages/maiw-skills -e packages/maiw-decision \
    -e packages/maiw-execution -e packages/maiw-agents -e packages/maiw-world \
    -e apps/api

# 4. Configure environment variables (REQUIRED before starting services)
# Create .env file for Docker Compose (recommended location)
cp .env.example deploy/compose/.env
# Or create in project root: cp .env.example .env
# Edit with your values: nano deploy/compose/.env

# 5. Start the Docker Compose dev stack
# dev_up.sh starts the FULL stack in deploy/compose/docker-compose.dev.yaml:
# datastores, the four MCP servers, the backend API (:8001), the frontend
# (:3001, production build) and nginx (:3000) — all bound to 127.0.0.1.
./scripts/setup/dev_up.sh

# 6. Run database migrations
source env/bin/activate

# Load environment variables from .env file (REQUIRED before running migrations)
# This ensures $POSTGRES_PASSWORD is available for the psql commands below
# If .env is in deploy/compose/ (recommended):
set -a && source deploy/compose/.env && set +a
# OR if .env is in project root:
# set -a && source .env && set +a

# Docker Compose: Using Docker Compose (Recommended - no psql client needed)
docker compose -f deploy/compose/docker-compose.dev.yaml exec -T timescaledb psql -U warehouse -d warehouse < data/postgres/000_schema.sql
docker compose -f deploy/compose/docker-compose.dev.yaml exec -T timescaledb psql -U warehouse -d warehouse < data/postgres/001_equipment_schema.sql
docker compose -f deploy/compose/docker-compose.dev.yaml exec -T timescaledb psql -U warehouse -d warehouse < data/postgres/002_document_schema.sql
docker compose -f deploy/compose/docker-compose.dev.yaml exec -T timescaledb psql -U warehouse -d warehouse < data/postgres/004_inventory_movements_schema.sql
docker compose -f deploy/compose/docker-compose.dev.yaml exec -T timescaledb psql -U warehouse -d warehouse < scripts/setup/create_model_tracking_tables.sql


# 7. Generate demo data (optional but recommended)
python scripts/data/quick_demo_data.py

# 8. Generate historical demand data for forecasting (optional, required for Forecasting page)
python scripts/data/generate_historical_demand.py

# 9. (Optional) Install RAPIDS GPU acceleration for forecasting
# ⚡ GPU Acceleration: Enables 10-100x faster forecasting with NVIDIA GPUs
# Requirements:
#   - NVIDIA GPU with CUDA 12.x support
#   - CUDA Compute Capability 7.0+ (Volta, Turing, Ampere, Ada, Hopper)
#   - 16GB+ GPU memory recommended
#   - Python 3.11+ (required)
#
# Installation:
./scripts/setup/install_rapids.sh
#
# Or manually:
# pip install --extra-index-url=https://pypi.nvidia.com cudf-cu12 cuml-cu12
#
# Verify installation:
# python -c "import cudf, cuml; print('✅ RAPIDS installed successfully')"
#
# Note: If RAPIDS is not installed, forecasting will use CPU fallback with XGBoost GPU support
#       The system automatically detects GPU availability and uses it when available

# 10-11. The Compose stack from step 5 already serves the API (:8001) and the UI
# (:3001). To run the API and UI from the host instead (hot reload), first stop
# the containers that hold those ports, then start both from the host:
docker compose -f deploy/compose/docker-compose.dev.yaml stop backend frontend nginx

# 10. Start API server
./scripts/start_server.sh

# 11. Start frontend (in another terminal)
cd src/ui/web
npm install
npm start
```

**Access:**
- Frontend: http://localhost:3001 (opens the `/demo` shell; the UI has no login screen)
- API: http://localhost:8001
- API Docs: http://localhost:8001/docs

### Demo Mode with the container images

The API and UI images (`Dockerfile.backend`, `Dockerfile.frontend`) run Demo
Mode on their own: no databases, MCP servers or sandbox. The containers do not
read `.env`, so export the key in the shell that runs `docker run`; `-e
NVIDIA_API_KEY` without a value copies it from that shell and keeps it off the
command line.

```bash
docker build -f Dockerfile.backend -t maiw-backend .
docker build -f Dockerfile.frontend -t maiw-frontend .
docker network create maiw-demo

# Enter the key at a hidden prompt (not echoed, not saved to history)
read -rsp 'NVIDIA API key: ' NVIDIA_API_KEY && echo && export NVIDIA_API_KEY

docker run -d --name maiw-backend --network maiw-demo -p 127.0.0.1:8001:8001 \
  -e NVIDIA_API_KEY \
  -e MAIW_DEPLOYMENT_PROFILE=demo -e MAIW_DEMO_MODE=true \
  -e MAIW_SANDBOX_MODE=disabled -e MAIW_PERSISTENCE_MODE=memory \
  maiw-backend
docker run -d --name maiw-frontend --network maiw-demo -p 127.0.0.1:3001:8080 \
  -e MAIW_API_UPSTREAM=http://maiw-backend:8001 \
  maiw-frontend
```

Open http://localhost:3001 once `curl -s http://127.0.0.1:8001/api/v1/ready`
reports `"status":"READY"` and `"profile":"demo"`. Then:

- **Another UI port.** The frontend container serves on 8080, and nginx proxies
  `/api/` to `MAIW_API_UPSTREAM`. If you publish it on a port other than 3000 or
  3001, add that origin to `CORS_ORIGINS` for the API (for example
  `-e CORS_ORIGINS=http://localhost:3011`); otherwise every action fails with
  `403 CROSS_ORIGIN_REQUEST_FORBIDDEN`.
- **Changing the key.** A container reads its environment when it is created:
  export the new key, then remove and recreate `maiw-backend`.
- **Clean up:** `docker rm -f maiw-frontend maiw-backend && docker network rm maiw-demo`.

The README [troubleshooting table](README.md#troubleshooting) covers the common
failures.

## Prerequisites

### For Docker Deployment
- Docker 20.10+
- Docker Compose 2.0+
- 8GB+ RAM
- 20GB+ disk space

### Common Prerequisites
- Python 3.11+ (for local development)
- **Node.js 20.19.0+** and npm (for frontend)
  - **Minimum**: Node.js 20.19.0 (the build loads ES-module-only packages with `require()`)
  - **Recommended**: Node.js 22, the version CI and the frontend image use

### GPU Acceleration Prerequisites (Optional but Recommended)
For **10-100x faster forecasting** with NVIDIA RAPIDS cuML:
- **NVIDIA GPU** with CUDA 12.x support
- **CUDA Compute Capability 7.0+** (Volta, Turing, Ampere, Ada, Hopper architectures)
- **16GB+ GPU memory** (recommended for large datasets)
- **32GB+ system RAM** (recommended)
- **NVIDIA GPU drivers** (latest recommended)
- **CUDA Toolkit 12.0+** (if not using Docker)

**Note**: GPU acceleration is **optional**. The system works perfectly on CPU-only systems with automatic fallback.
  - **Note**: Node.js 18 and Node.js 20 before 20.19 fail the frontend build with `ERR_REQUIRE_ESM`
- Git
- PostgreSQL client (`psql`) - Required for running database migrations
  - **Ubuntu/Debian**: `sudo apt-get install postgresql-client`
  - **macOS**: `brew install postgresql` or `brew install libpq`
  - **Windows**: Install from [PostgreSQL downloads](https://www.postgresql.org/download/windows/)
  - **Alternative**: Use Docker (see the [Complete Setup Guide](notebooks/setup/complete_setup_guide.ipynb) notebook)

## Environment Configuration

### Required Environment Variables

**⚠️ Important:** For Docker Compose deployments, the `.env` file location matters!

Docker Compose looks for `.env` files in this order:
1. Same directory as the compose file (`deploy/compose/.env`)
2. Current working directory (project root `.env`)

**Recommended:** Create `.env` in the same directory as your compose file for consistency:

```bash
# Option 1: In deploy/compose/ (recommended for Docker Compose)
cp .env.example deploy/compose/.env
nano deploy/compose/.env  # or your preferred editor

# Option 2: In project root (works if running commands from project root)
cp .env.example .env
nano .env  # or your preferred editor
```

**Note:** If you use `docker compose -f deploy/compose/docker-compose.dev.yaml`, Docker Compose will:
- First check for `deploy/compose/.env`
- Then check for `.env` in your current working directory
- Use the first one it finds

For consistency, we recommend placing `.env` in `deploy/compose/` when using Docker Compose.

**Critical Variables:**

```bash
# Database Configuration
POSTGRES_USER=warehouse
POSTGRES_PASSWORD=changeme  # Change in production!
POSTGRES_DB=warehouse
DB_HOST=localhost
DB_PORT=5435

ENVIRONMENT=production  # Set to 'production' for production deployments

# Vector Database (Milvus)
MILVUS_HOST=localhost
MILVUS_PORT=19530
MILVUS_USER=root
MILVUS_PASSWORD=Milvus

# Redis
REDIS_HOST=localhost
REDIS_PORT=6379

# Kafka
KAFKA_BOOTSTRAP_SERVERS=localhost:9092

# CORS (for frontend access)
CORS_ORIGINS=http://localhost:3001,http://localhost:3000
```

**⚠️ Security Notes:**
- The blueprint has no user login, so there are no user accounts or passwords to set. Governed writes need `MAIW_OPERATOR_WRITE_TOKEN` (see [docs/api/README.md](docs/api/README.md#authentication)).
- Always use strong, unique passwords in production
- Never commit `.env` files to version control

See [docs/secrets.md](docs/secrets.md) for detailed security configuration.

## NVIDIA NIMs Deployment & Configuration

The Warehouse Operational Assistant uses **NVIDIA NIMs (NVIDIA Inference Microservices)** for AI-powered capabilities including LLM inference, embeddings, document processing, and content safety. All NIMs use **OpenAI-compatible API endpoints**, allowing for flexible deployment options.

**Configuration Method:** All NIM endpoint URLs and API keys are configured via **environment variables**. The NeMo Guardrails SDK additionally uses Colang (`.co`) and YAML (`.yml`) configuration files for guardrails logic, but these files reference environment variables for endpoint URLs and API keys.

### NIMs Overview

The system uses the following NVIDIA NIMs:

| NIM Service | Model | Purpose | Environment Variable | Default Endpoint |
|-------------|-------|---------|---------------------|------------------|
| **LLM Service** | Nemotron 3.5 Lightning (`nvidia/nemotron-3.5-lightning-30b-a3b`) and Nemotron 3 Ultra (`nvidia/nemotron-3-ultra-550b-a55b`), routed by ModelGateway; Nemotron 3 Super for self-hosted NIMs only (hosted endpoint retired 2026-10-19) | Language models for chat, reasoning, and generation | `LLM_NIM_URL` | `https://integrate.api.nvidia.com/v1` |
| **Embedding Service** | `nvidia/nemotron-3-embed-1b` (2048-dim multimodal) | Semantic search embeddings for RAG | `EMBEDDING_NIM_URL` | `https://integrate.api.nvidia.com/v1` |
| **NeMo Retriever** | NeMo Retriever | Document preprocessing and structure analysis | `NEMO_RETRIEVER_URL` | `https://integrate.api.nvidia.com/v1` |
| **NeMo OCR** | NeMoRetriever-OCR-v1 | Intelligent OCR with layout understanding | `NEMO_OCR_URL` | `https://integrate.api.nvidia.com/v1` |
| **Small LLM** | Multimodal VL model (runtime-configured via `NEMOTRON_OMNI_API_KEY`) | Structured data extraction and entity recognition | `NEMOTRON_OMNI_URL` | `https://integrate.api.nvidia.com/v1` |
| **Large LLM Judge** | Routed by ModelGateway at HIGH reasoning → Nemotron 3 Ultra (`nvidia/nemotron-3-ultra-550b-a55b`) by default | Quality validation and confidence scoring | `LLM_NIM_URL` | `https://integrate.api.nvidia.com/v1` |
| **NeMo Guardrails** | NeMo Guardrails | Content safety and compliance validation | `RAIL_API_URL` | `https://integrate.api.nvidia.com/v1` |

### Deployment Options

NIMs can be deployed in three ways:

#### Option 1: Cloud Endpoints (Recommended for Quick Start)

Use NVIDIA-hosted cloud endpoints for immediate deployment without infrastructure setup.

**For the LLM (Nemotron 3.5 Lightning + Nemotron 3 Ultra, routed by ModelGateway):**
- **Endpoint**: `https://integrate.api.nvidia.com/v1`
- **Use Case**: Production deployments, quick setup
- **Configuration**: Set `LLM_NIM_URL=https://integrate.api.nvidia.com/v1`

**For Other NIMs:**
- **Endpoint**: `https://integrate.api.nvidia.com/v1`
- **Use Case**: Production deployments, quick setup
- **Configuration**: Set respective environment variables (e.g., `EMBEDDING_NIM_URL=https://integrate.api.nvidia.com/v1`)

**Environment Variables:**
```bash
# NVIDIA API Key (required for all cloud endpoints)
NVIDIA_API_KEY=your-nvidia-api-key-here

# LLM Service (Lightning + Nemotron 3.5 Super, Ultra as fallback, routed by ModelGateway - NVIDIA public cloud)
LLM_NIM_URL=https://integrate.api.nvidia.com/v1

# Embedding Service (uses integrate.api.nvidia.com)
EMBEDDING_NIM_URL=https://integrate.api.nvidia.com/v1

# Document Processing NIMs (all use integrate.api.nvidia.com)
NEMO_RETRIEVER_URL=https://integrate.api.nvidia.com/v1
NEMO_OCR_URL=https://integrate.api.nvidia.com/v1
NEMOTRON_OMNI_URL=https://integrate.api.nvidia.com/v1
LLM_NIM_URL=https://integrate.api.nvidia.com/v1

# NeMo Guardrails
RAIL_API_URL=https://integrate.api.nvidia.com/v1
RAIL_API_KEY=your-nvidia-api-key-here  # Falls back to NVIDIA_API_KEY if not set
```

#### Option 2: Self-Hosted NIMs (Recommended for Production)

Deploy NIMs on your own infrastructure for data privacy, cost control, and custom requirements.

**Benefits:**
- **Data Privacy**: Keep sensitive data on-premises
- **Cost Control**: Avoid per-request cloud costs
- **Custom Requirements**: Full control over infrastructure and configuration
- **Low Latency**: Reduced network latency for on-premises deployments

**Deployment Steps:**

1. **Deploy NIMs on your infrastructure** (using NVIDIA NGC containers):
   ```bash
   # Example: Deploy LLM NIM on port 8000
   docker run --gpus all -p 8000:8000 \
     nvcr.io/nim/nvidia/nemotron-3-super-120b-a12b:latest
   
   # Example: Deploy Embedding NIM on port 8001
   docker run --gpus all -p 8001:8001 \
     nvcr.io/nvidia/nim/nemotron-3-embed-1b:latest
   ```

2. **Configure environment variables** to point to your self-hosted endpoints:
   ```bash
   # Self-hosted LLM NIM
   # Security: Use HTTPS for production deployments. HTTP is only acceptable for localhost/development.
   # MAIW_NIM_BASE_URL overrides LLM_NIM_URL for ModelGateway inference. The NIM must serve
   # the approved model ID of every enabled role; the default Super model is the hosted
   # Nemotron 3.5 Super, so select the self-hosted Nemotron 3 Super ID explicitly.
   MAIW_NIM_BASE_URL=https://your-nim-host:8000/v1  # Use https:// for production
   NEMOTRON_SUPER_MODEL=nvidia/nemotron-3-super-120b-a12b  # self-hosted Super
   # MAIW_NIM_API_KEY=...       # overrides NVIDIA_API_KEY for this LLM endpoint, if it needs auth
   
   # Self-hosted Embedding NIM
   EMBEDDING_NIM_URL=https://your-nim-host:8001/v1  # Use https:// for production
   
   # Self-hosted Document Processing NIMs
   NEMO_RETRIEVER_URL=https://your-nim-host:8002/v1  # Use https:// for production
   NEMO_OCR_URL=https://your-nim-host:8003/v1  # Use https:// for production
   NEMOTRON_OMNI_URL=https://your-nim-host:8005/v1  # Use https:// for production
   
   # Self-hosted NeMo Guardrails
   RAIL_API_URL=https://your-nim-host:8007/v1  # Use https:// for production
   
   # API Key (if your self-hosted NIMs require authentication)
   NVIDIA_API_KEY=your-api-key-here
   ```

3. **Verify connectivity**:
   ```bash
   # Test LLM endpoint
   # Security: Use HTTPS for production. HTTP is only acceptable for localhost/development.
   curl -X POST https://your-nim-host:8000/v1/chat/completions \
     -H "Authorization: Bearer $NVIDIA_API_KEY" \
     -H "Content-Type: application/json" \
     -d '{"model":"nvidia/nemotron-3-super-120b-a12b","messages":[{"role":"user","content":"test"}]}'
   
   # Test Embedding endpoint
   # Security: Use HTTPS for production. HTTP is only acceptable for localhost/development.
   curl -X POST https://your-nim-host:8001/v1/embeddings \
     -H "Authorization: Bearer $NVIDIA_API_KEY" \
     -H "Content-Type: application/json" \
     -d '{"model":"nvidia/nemotron-3-embed-1b","input":"test"}'  # multimodal embedding — current
   ```

**Important Notes:**
- All NIMs use **OpenAI-compatible API endpoints** (`/v1/chat/completions`, `/v1/embeddings`, etc.)
- Self-hosted NIMs can be accessed via HTTP/HTTPS endpoints in the same fashion as cloud endpoints
- Ensure your self-hosted NIMs are accessible from the Warehouse Operational Assistant application
- For production, use HTTPS and proper authentication/authorization

#### Option 3: Hybrid Deployment

Mix cloud and self-hosted NIMs based on your requirements:

```bash
# Use cloud for LLM (Lightning + Nemotron 3.5 Super, Ultra as fallback, routed by ModelGateway)
LLM_NIM_URL=https://integrate.api.nvidia.com/v1

# Use self-hosted for embeddings (for data privacy)
# Security: Use HTTPS for production. HTTP is only acceptable for localhost/development.
EMBEDDING_NIM_URL=https://your-nim-host:8001/v1

# Use cloud for document processing
NEMO_RETRIEVER_URL=https://integrate.api.nvidia.com/v1
NEMO_OCR_URL=https://integrate.api.nvidia.com/v1
```

### Configuration Details

#### LLM Service Configuration

```bash
# Required: API endpoint (cloud or self-hosted)
# Security: Use HTTPS for production. HTTP is only acceptable for localhost/development.
LLM_NIM_URL=https://integrate.api.nvidia.com/v1  # or https://your-nim-host:8000/v1 (use https:// for production)

# Optional: NOT used by ModelGateway dispatch (each role is served by its approved
# model ID; see NEMOTRON_<ROLE>_MODEL in .env.example). If set, it must name an
# approved model.
# LLM_MODEL=nvidia/nemotron-3.5-lightning-30b-a3b

# Required: API key (same key works for all NVIDIA endpoints)
NVIDIA_API_KEY=your-nvidia-api-key-here

# Optional: Generation parameters
LLM_TEMPERATURE=0.1
LLM_MAX_TOKENS=2000
LLM_TOP_P=1.0
LLM_FREQUENCY_PENALTY=0.0
LLM_PRESENCE_PENALTY=0.0

# Optional: Client timeout (seconds)
LLM_CLIENT_TIMEOUT=120

# Optional: Caching
LLM_CACHE_ENABLED=true
LLM_CACHE_TTL_SECONDS=300
```

#### Embedding Service Configuration

```bash
# Required: API endpoint (cloud or self-hosted)
# Security: Use HTTPS for production. HTTP is only acceptable for localhost/development.
EMBEDDING_NIM_URL=https://integrate.api.nvidia.com/v1  # or https://your-nim-host:8001/v1 (use https:// for production)

# Required: API key
NVIDIA_API_KEY=your-nvidia-api-key-here
```

#### NeMo Guardrails Configuration

```bash
# Required: API endpoint (cloud or self-hosted)
# Security: Use HTTPS for production. HTTP is only acceptable for localhost/development.
RAIL_API_URL=https://integrate.api.nvidia.com/v1  # or https://your-nim-host:8007/v1 (use https:// for production)

# Required: API key (falls back to NVIDIA_API_KEY if not set)
RAIL_API_KEY=your-nvidia-api-key-here

# Optional: Guardrails implementation mode
USE_NEMO_GUARDRAILS_SDK=false  # Set to 'true' to use SDK with Colang (recommended)
GUARDRAILS_USE_API=true  # Set to 'false' to use pattern-based fallback
GUARDRAILS_TIMEOUT=10  # Timeout in seconds
```

### Getting NVIDIA API Keys

1. **Sign up** for NVIDIA API access at [NVIDIA API Portal](https://build.nvidia.com/)
2. **Generate API key** from your account dashboard
3. **Set environment variable**: `NVIDIA_API_KEY=your-api-key-here`

**Note:** Use a single NVIDIA API key for all services at `https://integrate.api.nvidia.com/v1`.

### Verification

After configuring NIMs, verify they are working:

```bash
# Test LLM endpoint
curl -X POST $LLM_NIM_URL/chat/completions \
  -H "Authorization: Bearer $NVIDIA_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"nvidia/nemotron-3.5-lightning-30b-a3b","messages":[{"role":"user","content":"Hello"}]}'

# Check every enabled model binding against the provider (as preflight does)
python scripts/lib/check_model_config.py --provider-probe

# Test Embedding endpoint
curl -X POST $EMBEDDING_NIM_URL/embeddings \
  -H "Authorization: Bearer $NVIDIA_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"nvidia/nemotron-3-embed-1b","input":"test"}'

# Check application health (includes NIM connectivity)
curl http://localhost:8001/api/v1/health
```

### Troubleshooting NIMs

**Common Issues:**

1. **Authentication Errors (401/403)**:
   - Verify `NVIDIA_API_KEY` is set correctly
   - Ensure API key has access to the requested models
   - Check API key hasn't expired

2. **Connection Timeouts**:
   - Verify NIM endpoint URLs are correct
   - Check network connectivity to endpoints
   - Increase `LLM_CLIENT_TIMEOUT` if needed
   - For self-hosted NIMs, ensure they are running and accessible

3. **Model Not Found (404)**:
   - Run `python scripts/lib/check_model_config.py --provider-probe` to see which enabled role's model the endpoint does not serve
   - A `WARN … could not verify` line (HTTP 429 or 5xx after retries) is a rate limit or provider-side error, not a missing model; rerun the probe later
   - On the hosted endpoint, Super (retired 2026-10-19) and Nano (retired 2026-09-01) return 404/410; keep them disabled
   - For self-hosted NIMs, the NIM must serve the approved model ID (e.g., `nvidia/nemotron-3.5-lightning-30b-a3b`)

4. **Rate Limiting (429)**:
   - Reduce request frequency
   - Implement request queuing/retry logic
   - Consider self-hosting for higher throughput

**For detailed NIM deployment guides, see:**
- [NVIDIA NIM Documentation](https://docs.nvidia.com/nim/)
- [NVIDIA NGC Containers](https://catalog.ngc.nvidia.com/containers?filters=&orderBy=scoreDESC&query=nim)

## Deployment Options

### Jupyter Notebook Options

**Canonical MAIW v2 developer journey:**
📓 **[MAIW v2 Getting Started](notebooks/MAIW_v2_Getting_Started.ipynb)**

Covers the full 17-step end-to-end journey — Warehouse World, Copilot, agents, governance,
Model Gateway Evaluation Lab. Recommended starting point.

**Infrastructure-focused setup:**
📓 **[Complete Setup Guide](notebooks/setup/complete_setup_guide.ipynb)**

Automated environment validation, API key configuration, database setup, user creation,
demo data generation, and service health checks. Use for infrastructure-only setup tasks.

## Post-Deployment Setup

### Database Migrations

After deployment, run database migrations:

```bash
# Docker (development - using timescaledb service)
docker compose -f deploy/compose/docker-compose.dev.yaml exec timescaledb psql -U warehouse -d warehouse -f /docker-entrypoint-initdb.d/000_schema.sql

# Or from host using psql
PGPASSWORD=${POSTGRES_PASSWORD:-changeme} psql -h localhost -p 5435 -U warehouse -d warehouse -f data/postgres/000_schema.sql
```

**Required migration files:**
- `data/postgres/000_schema.sql`
- `data/postgres/001_equipment_schema.sql`
- `data/postgres/002_document_schema.sql`
- `data/postgres/004_inventory_movements_schema.sql`
- `scripts/setup/create_model_tracking_tables.sql`

The blueprint has no user login, so there are no users to create. The `users`
table is the worker roster; `scripts/data/quick_demo_data.py` fills it with
demo workers.

### Verify Deployment

```bash
# Health check
curl http://localhost:8001/api/v1/health

# Readiness (200 = ready, 503 NOT_READY lists failed_components)
curl http://localhost:8001/api/v1/ready

# API version
curl http://localhost:8001/api/v1/version
```

`/api/v1/version` identifies the build. `version` is the release (`2.1.1`) on a
release tag; otherwise it carries the commits since that release as SemVer build
metadata (`2.1.1+43.g18f2d6d`, `.dirty` with uncommitted changes) and `build`
is `development`. `commit` is the full commit. From source it comes from `git`; the
Compose image has no `.git`, so `scripts/setup/dev_up.sh` passes it in as build
arguments. An image built some other way reports `0.0.0+unknown` unless
`MAIW_BUILD_DESCRIBE` (output of `git describe --tags --match 'v[0-9]*' --long --dirty`)
and `GIT_SHA` are passed as build arguments. `MAIW_APP_VERSION` overrides the version
(reported as `build: declared`).

## Access Points

Once deployed, access the application at:

- **Frontend UI**: http://localhost:3001 (opens the `/demo` shell; no UI login screen)
- **API Server**: http://localhost:8001
- **API Documentation**: http://localhost:8001/docs
- **Health Check**: http://localhost:8001/api/v1/health
- **Readiness**: http://localhost:8001/api/v1/ready

### Default Credentials

**⚠️ Change these in production!**

- **Database**: `warehouse` / `changeme` (or `POSTGRES_PASSWORD`)
- **Grafana** (optional monitoring stack): `admin` / the `GRAFANA_ADMIN_PASSWORD` you set (required, no default)

## Monitoring & Maintenance

### Health Checks

The application provides multiple health check endpoints:

- `/api/v1/live` - Liveness (process alive)
- `/api/v1/ready` - Readiness (503 `NOT_READY` with `failed_components`)
- `/api/v1/health` - Comprehensive health with service status
- `/api/v1/health/simple` - Simple health for frontend

### Prometheus Metrics

The v2 API (`maiw_api.app:app`) serves Prometheus metrics at
`GET /api/v1/metrics`: `http_requests_total` and
`http_request_duration_seconds`, labelled by method, route template (for
example `/api/v1/procedures/{procedure_id}`; `unmatched` for unknown paths) and
status, plus `warehouse_system_info` (release version, git SHA, environment).
The endpoint is unauthenticated, like the health endpoints, so keep the API on
the trusted host or network.

```bash
curl -s http://localhost:${MAIW_API_PORT}/api/v1/metrics | grep http_requests_total
```

### Monitoring Stack (optional)

`deploy/compose/docker-compose.monitoring.yaml` adds Prometheus, Grafana,
Alertmanager, node-exporter, cAdvisor and the PostgreSQL and Redis exporters
next to the dev stack. Prometheus and the database exporters join the dev
stack's Compose network (`compose_default`; set `MAIW_COMPOSE_NETWORK` if yours
differs) and scrape the API as `backend:8001`, so start the dev stack first.

```bash
# deploy/compose/.env must set GRAFANA_ADMIN_PASSWORD (no default) and POSTGRES_PASSWORD
echo "GRAFANA_ADMIN_PASSWORD=$(openssl rand -hex 16)" >> deploy/compose/.env
./scripts/setup/setup_monitoring.sh
```

- Grafana: `http://localhost:3030` (`MAIW_GRAFANA_PORT`; user `admin`) with the
  **MAIW - Overview** dashboard: service status, API request rate, latency and
  status codes, host CPU and memory, database connections and Redis memory.
- Prometheus: `http://localhost:9090` (Status → Targets shows each scrape).
- Alertmanager: `http://localhost:9093`. Alerts cover the API (down, 5xx rate,
  p95 latency), PostgreSQL, Redis, Milvus and the host. No notifications are
  sent until you add a receiver to `monitoring/alertmanager/alertmanager.yml`.

The stack monitors the platform, not warehouse operations: the API exports no
business metrics (tasks, safety, equipment). Images are pinned by tag and
digest.

### Database Maintenance

**Regular maintenance tasks:**

```bash
# Weekly VACUUM (development)
docker compose -f deploy/compose/docker-compose.dev.yaml exec timescaledb psql -U warehouse -d warehouse -c "VACUUM ANALYZE;"

# Or from host
PGPASSWORD=${POSTGRES_PASSWORD:-changeme} psql -h localhost -p 5435 -U warehouse -d warehouse -c "VACUUM ANALYZE;"

# Monthly REINDEX
docker compose -f deploy/compose/docker-compose.dev.yaml exec timescaledb psql -U warehouse -d warehouse -c "REINDEX DATABASE warehouse;"
# Or from host
PGPASSWORD=${POSTGRES_PASSWORD:-changeme} psql -h localhost -p 5435 -U warehouse -d warehouse -c "REINDEX DATABASE warehouse;"
```

### Backup and Recovery

**Database backup:**

```bash
# Create backup (development)
docker compose -f deploy/compose/docker-compose.dev.yaml exec timescaledb pg_dump -U warehouse warehouse > backup_$(date +%Y%m%d).sql

# Or from host
PGPASSWORD=${POSTGRES_PASSWORD:-changeme} pg_dump -h localhost -p 5435 -U warehouse warehouse > backup_$(date +%Y%m%d).sql

# Restore backup
docker compose -f deploy/compose/docker-compose.dev.yaml exec -T timescaledb psql -U warehouse warehouse < backup_20240101.sql
# Or from host
PGPASSWORD=${POSTGRES_PASSWORD:-changeme} psql -h localhost -p 5435 -U warehouse warehouse < backup_20240101.sql
```

## Troubleshooting

### Common Issues

#### Node.js Version Error: "Cannot find module 'node:path'"

**Symptom:**
```
Error: Cannot find module 'node:path'
Error [ERR_REQUIRE_ESM]: require() of ES Module .../node_modules/domutils/...
Failed to compile.
[eslint] Cannot read config file
```

**Cause:**
- Node.js version is too old (below 20.19.0)
- The build tools load ES-module-only packages (such as `domutils` and `css-what`) with `require()`, which needs Node.js 20.19.0+

**Solution:**
1. Check your Node.js version:
   ```bash
   node --version
   ```

2. If version is below 20.19.0, upgrade Node.js:
   ```bash
   # Using nvm (recommended)
   nvm install 22
   nvm use 22
   
   # Or download from https://nodejs.org/
   ```

3. Verify the version:
   ```bash
   node --version  # Should show v20.19.0 or later (v22 recommended)
   ```

4. Clear node_modules and reinstall:
   ```bash
   cd src/ui/web
   rm -rf node_modules package-lock.json
   npm install
   ```

5. Run the version check script:
   ```bash
   ./scripts/setup/check_node_version.sh
   ```

**Prevention:**
- Always check Node.js version before starting: `./scripts/setup/check_node_version.sh`
- Use `.nvmrc` file: `cd src/ui/web && nvm use`
- Ensure CI/CD uses Node.js 20+

#### Frontend Port 3001 Not Accessible From Another Machine

**By design.** `npm start` (the development server) and every published
Compose port bind to `127.0.0.1`, so they are reachable only from the host
itself. Docker otherwise publishes ports on every host interface, which would
expose the database, Redis, MinIO and the MCP domain servers (whose write tools
trust the decision IDs their caller sends) to the network.

**To use the UI from your workstation**, tunnel to the host instead of opening
ports:

```bash
ssh -L 3001:127.0.0.1:3001 -L 8001:127.0.0.1:8001 <user>@<server>
# then open http://localhost:3001 on your workstation
```

Keep the local port numbers. The API refuses state-changing requests from a
browser page whose origin is not in `CORS_ORIGINS` (by default `localhost` and
`127.0.0.1` on ports 3000 and 3001), so other web pages open in the same
browser cannot upload documents or send writes to it. If you tunnel the UI to
a different local port, add that origin (for example `http://localhost:8080`)
to `CORS_ORIGINS`.

**To publish deliberately**, only behind your own authentication and TLS:

- Development server: `HOST=0.0.0.0 npm start` (with
  `MAIW_UI_OPERATOR_WRITE_TOKEN` set, anyone who reaches this server can
  perform governed equipment writes).
- Compose: set `MAIW_PUBLISH_ADDRESS=0.0.0.0` in `deploy/compose/.env`. This
  widens only nginx (3000), the frontend (3001) and the API (8001); datastores
  and the MCP domain servers stay on `127.0.0.1` with no override.

**Other causes:** a port conflict (`ss -tlnp | grep 3001`) or a firewall
blocking the port after you have published it deliberately.

#### Port Already in Use

```bash
# Docker
docker compose -f deploy/compose/docker-compose.dev.yaml down
# Or change ports in deploy/compose/docker-compose.dev.yaml
```

#### Database Connection Errors

```bash
# Check database status (development)
docker compose -f deploy/compose/docker-compose.dev.yaml ps timescaledb

# Test connection
docker compose -f deploy/compose/docker-compose.dev.yaml exec timescaledb psql -U warehouse -d warehouse -c "SELECT 1;"
# Or from host
PGPASSWORD=${POSTGRES_PASSWORD:-changeme} psql -h localhost -p 5435 -U warehouse -d warehouse -c "SELECT 1;"
```

#### Application Won't Start

```bash
# Check logs
docker compose -f deploy/compose/docker-compose.dev.yaml logs backend

# Verify environment variables
docker compose -f deploy/compose/docker-compose.dev.yaml exec backend env | grep -E "DB_|PG|POSTGRES_"
```

#### Module Not Found Errors

```bash
# Rebuild Docker images
docker compose -f deploy/compose/docker-compose.dev.yaml build --no-cache

# Host venv: reinstall dependencies and the MAIW packages (README "Quickstart" step 2)
pip install -r requirements.txt
pip install -e packages/maiw-contracts -e packages/maiw-mcp -e packages/maiw-state \
    -e packages/maiw-models -e packages/maiw-skills -e packages/maiw-decision \
    -e packages/maiw-execution -e packages/maiw-agents -e packages/maiw-world \
    -e apps/api
```

### Performance Tuning

**Database optimization:**

```sql
-- Analyze tables
ANALYZE;

-- Check slow queries
SELECT query, mean_time, calls 
FROM pg_stat_statements 
ORDER BY mean_time DESC 
LIMIT 10;
```

**Scaling:** the reference deployment is single-node; the Compose `backend`
service has a fixed `container_name` and published port, so it cannot be
scaled with `--scale`.

## GPU Acceleration with RAPIDS

### Overview

The forecasting system supports **NVIDIA RAPIDS cuML** for GPU-accelerated demand forecasting, providing **10-100x performance improvements** over CPU-only execution.

### Key Benefits

- **🚀 10-100x Faster Training**: GPU-accelerated model training with cuML
- **⚡ Real-Time Inference**: Sub-second predictions for large datasets
- **🔄 Automatic Fallback**: Seamlessly falls back to CPU if GPU unavailable
- **📊 Full Model Support**: Random Forest, Linear Regression, SVR via cuML; XGBoost via CUDA
- **🎯 Zero Code Changes**: Works automatically when RAPIDS is installed

### Installation

#### Quick Install (Recommended)

```bash
# Activate virtual environment
source env/bin/activate

# Run installation script
./scripts/setup/install_rapids.sh
```

#### Manual Installation

```bash
# Activate virtual environment
source env/bin/activate

# Install RAPIDS cuDF and cuML
pip install --extra-index-url=https://pypi.nvidia.com cudf-cu12 cuml-cu12
```

#### Verify Installation

```bash
python -c "import cudf, cuml; print('✅ RAPIDS installed successfully')"
```

### Usage

Once installed, RAPIDS is **automatically detected and used** when:
1. GPU is available and CUDA is properly configured
2. Training is run with the forecasting scripts (e.g. `python scripts/forecasting/rapids_gpu_forecasting.py`). The v2 API mounts the training and forecasting routes read-only, so training cannot be started from the Forecasting page.
3. The system will show: `🚀 GPU acceleration: ✅ Enabled (RAPIDS cuML)`

### Performance Metrics

With RAPIDS enabled, you can expect:
- **Training Time**: 10-100x faster than CPU-only
- **Inference Speed**: Sub-second predictions for 38+ SKUs
- **Memory Efficiency**: Optimized GPU memory usage
- **Scalability**: Linear scaling with additional GPUs

### Troubleshooting

**GPU not detected?**
- Verify NVIDIA drivers: `nvidia-smi`
- Check CUDA version: `nvcc --version` (should be 12.0+)
- Ensure GPU has compute capability 7.0+

**RAPIDS installation failed?**
- Check Python version (3.11+ required)
- Verify CUDA toolkit is installed
- Try manual installation: `pip install --extra-index-url=https://pypi.nvidia.com cudf-cu12 cuml-cu12`

**System falls back to CPU?**
- This is normal if GPU is unavailable
- CPU fallback still works with XGBoost GPU support
- Check logs for: `⚠️ RAPIDS cuML not available - checking for XGBoost GPU support...`

### Additional Resources

- **Detailed RAPIDS Setup**: [docs/forecasting/RAPIDS_SETUP.md](docs/forecasting/RAPIDS_SETUP.md)
- **RAPIDS Documentation**: https://rapids.ai/
- **NVIDIA cuML**: https://docs.rapids.ai/api/cuml/stable/

## Additional Resources

- **Security Guide**: [docs/secrets.md](docs/secrets.md)
- **API Documentation**: http://localhost:8001/docs (when running)
- **Architecture**: [README.md](README.md)
- **RAPIDS Setup Guide**: [docs/forecasting/RAPIDS_SETUP.md](docs/forecasting/RAPIDS_SETUP.md)

## Support

- **Issues**: [GitHub Issues](https://github.com/NVIDIA-AI-Blueprints/Multi-Agent-Intelligent-Warehouse/issues)
- **Documentation**: [docs/](docs/)
- **Main README**: [README.md](README.md)
