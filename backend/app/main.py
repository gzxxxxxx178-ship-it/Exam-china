from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import router
from app.api.personal import router as personal_router
from app.api.imports import router as import_router
from app.config import PROJECT_ROOT, get_settings
from app.services.collection import lifespan


app = FastAPI(title=get_settings().app_name, version="0.11.0", lifespan=lifespan)
app.include_router(router)
app.include_router(personal_router)
app.include_router(import_router)
frontend = PROJECT_ROOT / "frontend"
app.mount("/static", StaticFiles(directory=frontend / "src"), name="static")


@app.get("/", include_in_schema=False)
def home() -> FileResponse:
    return FileResponse(frontend / "index.html", headers={"Cache-Control": "no-cache"})
