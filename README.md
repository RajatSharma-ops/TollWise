# TollWise MVP

**TollWise** calculates exact route options and payable toll fees between any origin and destination, evaluating official **NHAI Annual Pass** eligibility for private non-commercial cars.

---

## 🚀 How It Works

1. **User Input**: User submits `origin`, `destination`, and `annual_pass: true | false` via the web application or REST API.
2. **Route Provider (TollGuru)**: TollWise queries the TollGuru API to retrieve all route alternatives (e.g. 3 routes for Delhi → Jaipur), including distance, duration, toll plazas, and standard fees.
3. **Plaza Matching**: Each toll plaza is normalized and evaluated independently against the cached Rajmargyatra NHAI Annual Pass dataset (`data/eligible_toll_plazas.json`), loaded once into memory at FastAPI startup.
4. **Payable Toll Calculation**:
   - `COVERED`: Plaza confidently matched with NHAI dataset ➔ Payable fee = **₹0** (when `annual_pass: true`).
   - `NOT_COVERED`: Plaza confidently determined not covered ➔ Payable fee = **Standard TollGuru Fee**.
   - `UNKNOWN`: Plaza match cannot be established confidently ➔ Payable fee = **Standard TollGuru Fee** *(Never treated as COVERED)*.
5. **Multi-Route Response**: TollWise preserves **all route alternatives** (does not select or filter down to a single route) and returns calculated totals, savings, per-toll statuses, and Google Maps navigation URLs for each route.

---

## 📁 Project Architecture & Structure

```
TollWise/
├── data/
│   ├── README.md                   # Instructions for dataset ingestion & refresh
│   └── eligible_toll_plazas.json   # Persisted Rajmargyatra eligible plazas dataset (generated)
├── frontend/                   # React + Vite Frontend Web App
│   ├── public/                 # Static assets
│   ├── src/                    # Components (RouteShow, Ticket, SearchBar, etc.)
│   ├── .dockerignore           # Frontend Docker ignore rules
│   ├── .env.example            # Frontend environment variables template
│   ├── Dockerfile              # Frontend multi-stage build (Node → Nginx)
│   ├── nginx.conf              # Nginx config with API reverse proxy to backend
│   ├── package.json            # Node.js dependencies & scripts
│   └── vite.config.ts          # Vite configuration with API proxying to backend
├── src/                        # FastAPI Backend Application
│   ├── annual_pass/            # Feature: Annual Pass JSON loading & plaza evaluation
│   │   ├── __init__.py
│   │   ├── controller.py       # In-memory index loader & strict plaza matching logic
│   │   ├── dtos.py             # Status enums (COVERED, NOT_COVERED, UNKNOWN)
│   │   ├── models.py           # Eligible plaza & dataset metadata schemas
│   │   └── router.py           # GET /annual-pass/status endpoint
│   ├── routes/                 # Feature: Route search & toll orchestration
│   │   ├── __init__.py
│   │   ├── controller.py       # Orchestrates TollGuru response & Annual Pass evaluation
│   │   ├── dtos.py             # RouteSearchRequest & RouteSearchResponse schemas
│   │   ├── models.py           # Internal route & toll domain data containers
│   │   └── router.py           # POST /routes/search endpoint
│   ├── scripts/                # Manual management commands
│   │   ├── __init__.py
│   │   ├── fetch_rajmargyatra.mjs      # Browser-based Rajmargyatra UI fetcher
│   │   └── update_eligible_plazas.py   # Explicit dataset ingestion & atomic JSON writer
│   ├── utils/                  # Shared Utilities
│   │   ├── __init__.py
│   │   ├── text_normalizer.py  # Plaza name string normalizer
│   │   └── tollguru_client.py  # Async HTTP client for TollGuru API v2
│   └── __init__.py
├── tests/
│   └── test_nhai_eligibility.py # Mocked unit & API contract tests
├── docker/
│   └── Dockerfile              # Container build definition
├── .dockerignore               # Docker ignore rules
├── .env                        # Local environment variables (TOLLGURU_API_KEY, NHAI_PDF_PATH)
├── .env.example                # Template environment variables
├── .gitignore                  # Git ignore rules
├── docker-compose.yml          # Docker compose orchestration
├── main.py                     # FastAPI app entry point (root)
├── README.md                   # Project documentation
└── requirements.txt            # Minimal Python dependencies
```

---

## 🛠️ Setup & Installation

### 1. Prerequisites
- Python 3.10+
- Node.js 20+ and npm
- TollGuru API Key (Get from [TollGuru API Docs](https://tollguru.com/toll-api-docs))

### 2. Environment Configuration
Copy `.env.example` to `.env` in the root directory and set your TollGuru API key:

```bash
cp .env.example .env
```

Edit `.env`:
```ini
TOLLGURU_API_KEY=your_actual_tollguru_api_key
NHAI_ELIGIBLE_PLAZAS_PATH=data/eligible_toll_plazas.json
HOST=127.0.0.1
PORT=8000
```

### 3. Ingest NHAI Annual Pass Eligible Plazas Dataset (Manual One-Time / Explicit Update)
TollWise does **not** fetch Rajmargyatra data on server startup, on a timer, or during route searches. Instead, run the standalone ingestion command explicitly (requires Node.js 20+ and Google Chrome / Chromium on the machine running the command):

```bash
source venv/bin/activate
python -m src.scripts.update_eligible_plazas
```

This fetches the official eligible toll-plaza list from `https://rajmargyatra.nhai.gov.in/eligible-toll-plazas`, validates and deduplicates by `tollplaza_id`, and atomically writes `data/eligible_toll_plazas.json`.

> **Updating & Restarting:** To refresh the dataset later, re-run `python -m src.scripts.update_eligible_plazas`. A running FastAPI server continues using its already-loaded in-memory dataset until you **restart** the server/container.

### 4. Install Dependencies

#### Backend
```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

#### Frontend
```bash
cd frontend
npm install
```

---

## 🏃 Running the Application

### Option A: Docker (Recommended)

The easiest way to run TollWise is with Docker. Both the backend API and frontend are containerized and orchestrated via Docker Compose.

#### Prerequisites
- [Docker](https://docs.docker.com/get-docker/) & [Docker Compose](https://docs.docker.com/compose/install/)
- A `.env` file in the project root (see [Environment Configuration](#2-environment-configuration))
- Persisted NHAI dataset at `data/eligible_toll_plazas.json` (generated on the host via `python -m src.scripts.update_eligible_plazas` and mounted into `/app/data`)

#### Run with Docker Compose (Full Stack)
```bash
# Build and start both backend + frontend containers
docker compose up --build

# Or run in detached (background) mode
docker compose up --build -d
```
- **Frontend App**: `http://localhost:5173`
- **Backend API**: `http://localhost:8000`
- **Swagger Docs**: `http://localhost:8000/docs`

```bash
# Stop the containers
docker compose down
```

#### Run Individual Containers (Without Compose)

**Backend API only:**
```bash
# Build the backend image
docker build -f docker/Dockerfile -t tollwise-api .

# Run the backend container
docker run -d \
  --name tollwise-api \
  -p 8000:8000 \
  --env-file .env \
  -e HOST=0.0.0.0 \
  -e PORT=8000 \
  -v $(pwd)/data:/app/data \
  --restart unless-stopped \
  tollwise-api
```

**Frontend only:**
```bash
# Build the frontend image
docker build -f frontend/Dockerfile -t tollwise-frontend ./frontend

# Run the frontend container
docker run -d \
  --name tollwise-frontend \
  -p 5173:80 \
  --restart unless-stopped \
  tollwise-frontend
```

> **Note:** When running containers individually, the frontend Nginx config proxies API requests to `http://tollwise-api:8000`. For this to work, both containers must be on the same Docker network:
> ```bash
> docker network create tollwise-net
> docker run -d --name tollwise-api --network tollwise-net -p 8000:8000 --env-file .env -e HOST=0.0.0.0 -v $(pwd)/data:/app/data tollwise-api
> docker run -d --name tollwise-frontend --network tollwise-net -p 5173:80 tollwise-frontend
> ```

---

### Option B: Local Development (Without Docker)

To run the complete application locally, start both the backend and frontend servers:

#### 1. Start the Backend Server (FastAPI)
```bash
# Activate virtual environment if not already activated
source venv/bin/activate

# Run Uvicorn server
uvicorn main:app --reload --host 127.0.0.1 --port 8000
```
- **Base API URL**: `http://127.0.0.1:8000`
- **Interactive Swagger Docs**: `http://127.0.0.1:8000/docs`

#### 2. Start the Frontend Dev Server (Vite)
In a separate terminal window:
```bash
cd frontend
npm run dev
```
- **Frontend App URL**: `http://localhost:5173`
- The dev server automatically proxies `/api/*` HTTP requests to `http://127.0.0.1:8000`.

---

## 📡 API Endpoint Reference

### POST `/routes/search`

- **URL**: `http://127.0.0.1:8000/routes/search`
- **Method**: `POST`
- **Content-Type**: `application/json`

#### Request Body
```json
{
  "origin": "Delhi",
  "destination": "Jaipur",
  "annual_pass": true
}
```

#### Response Example (3 Route Alternatives Returned)
```json
{
  "origin": "Delhi",
  "destination": "Jaipur",
  "annual_pass_applied": true,
  "routes_count": 3,
  "routes": [
    {
      "route_name": "Bandikui Jaipur Expressway",
      "distance_km": 297.68,
      "duration_minutes": 209.33,
      "normal_toll": 615.0,
      "annual_pass_covered_amount": 615.0,
      "payable_toll": 0.0,
      "annual_pass_savings": 615.0,
      "google_maps_url": "https://www.google.com/maps/?saddr=...",
      "tolls": [
        {
          "name": "Ghamroj",
          "normal_fee": 135.0,
          "annual_pass_status": "COVERED",
          "payable_fee": 0.0
        },
        {
          "name": "Main Toll Plaza (Hilalpur)",
          "normal_fee": 330.0,
          "annual_pass_status": "COVERED",
          "payable_fee": 0.0
        }
      ]
    }
  ]
}
```

---

## 💡 Annual Pass Calculation & Matching Statuses

| Status | Definition | Payable Fee when `annual_pass: true` |
| :--- | :--- | :--- |
| **`COVERED`** | Confidently matched with NHAI Annual Pass dataset | **₹0.0** |
| **`NOT_COVERED`** | Confidently determined NOT to be eligible/covered | Standard TollGuru Fee |
| **`UNKNOWN`** | Match cannot be established confidently *(Never treated as COVERED)* | Standard TollGuru Fee |

### Key Business Logic Principles:
- When `annual_pass: false`, all tolls are assigned standard TollGuru fees regardless of dataset matching.
- When `annual_pass: true`, eligibility is checked plaza-by-plaza.
- For routes where all toll plazas match the NHAI dataset, the total payable toll becomes **₹0**.
- TollWise returns **all route alternatives** and does not filter out or hide any route.

---

## ✅ Verification & Testing Status

| Component / Feature | Status | Notes |
| :--- | :--- | :--- |
| **Backend API (FastAPI)** | **VERIFIED** | Successfully responds on `http://127.0.0.1:8000` |
| **Frontend UI (Vite + React)** | **VERIFIED** | Interactive route search app running at `http://localhost:5173` |
| **TollGuru API Integration** | **VERIFIED** | Successfully queries TollGuru v2 origin-destination API |
| **Multi-Route Alternatives** | **VERIFIED** | Preserves and returns all route alternatives for search requests |
| **Distance & Duration Parsing** | **VERIFIED** | Correctly parses numeric values from text/metric objects |
| **Annual Pass OFF (`annual_pass: false`)** | **VERIFIED** | Standard TollGuru fees returned for all plazas |
| **Annual Pass ON (`annual_pass: true`)** | **VERIFIED** | Covered plazas set to ₹0 fee, non-covered plazas retain standard fee |
| **Rajmargyatra JSON Dataset Ingestion & Caching** | **VERIFIED** | Explicitly ingested to `data/eligible_toll_plazas.json` and cached in memory at startup |
| **Automated Unit & Contract Tests** | **VERIFIED** | `python -m unittest discover -s tests -v` (15 mocked tests passing) |
