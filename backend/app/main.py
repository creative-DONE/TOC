from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse
from pathlib import Path
from app.config import settings
from app.db.database import engine, Base, SessionLocal
from app.db.seed_data import seed_factory_data
from app.services.scheduler_service import SchedulerService

# Import all models to ensure registration
from app.models import *
from app.models.factory_models import Machine
from app.models.order_models import Order
from app.models.schedule_models import ProductionSchedule, ScheduleQualityScoreLog
from app.models.tracking_models import BatchExecution

# Import routers
from app.routers import (
    dashboard, orders, machines, materials, manpower, schedule, simulation, disruptions, reports, vessel_planning,
    tracking
)

# Initialize database schema
Base.metadata.create_all(bind=engine)

app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    description="Intelligent TOC-Based Textile Colouring Production Planning & Scheduling Software"
)

# CORS configuration
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include API Routers
app.include_router(dashboard.router)
app.include_router(orders.router)
app.include_router(machines.router)
app.include_router(materials.router)
app.include_router(manpower.router)
app.include_router(schedule.router)
app.include_router(simulation.router)
app.include_router(disruptions.router)
app.include_router(reports.router)
app.include_router(vessel_planning.router)
app.include_router(tracking.router)

# Mount static files
STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

def initialise_new_database(db) -> bool:
    """First start only: sample factory data and the first TOC schedule, so a new install is
    populated out-of-the-box. A database holding any machine, order, schedule or production
    record is left exactly as it is; rebuilding its schedule is a deliberate action
    (POST /api/schedule/generate, or a change made in the app)."""
    in_use = (Machine, Order, ProductionSchedule, ScheduleQualityScoreLog, BatchExecution)
    if any(db.query(model.id).first() for model in in_use):
        return False
    seed_factory_data(db)
    SchedulerService(db).generate_full_schedule()
    return True


@app.on_event("startup")
def startup_event():
    db = SessionLocal()
    try:
        if initialise_new_database(db):
            print("New database: initial TOC production schedule generated.")
        else:
            print("Existing database: saved production schedule left unchanged.")
    except Exception as e:
        print(f"Startup initialization note: {e}")
    finally:
        db.close()

@app.middleware("http")
async def add_no_cache_header(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response

def get_index_html_response():
    template_path = Path(__file__).resolve().parent / "templates" / "index.html"
    if template_path.exists():
        with open(template_path, "r", encoding="utf-8") as f:
            content = f.read()
            return HTMLResponse(
                content=content,
                headers={
                    "Cache-Control": "no-cache, no-store, must-revalidate",
                    "Pragma": "no-cache",
                    "Expires": "0"
                }
            )
    return HTMLResponse("<h1>TOC Textile Scheduler API is Running</h1>")

@app.get("/", response_class=HTMLResponse)
def serve_home():
    return get_index_html_response()

# Support exact ERP path shown in the screenshot footer
@app.get("/AIT/Transactions/FT_vessel_planning.aspx", response_class=HTMLResponse)
def serve_vessel_planning_aspx():
    return get_index_html_response()
