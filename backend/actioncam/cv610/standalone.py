"""Serve the same React console without importing macOS DJI frameworks."""

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import api
from .capture import BASE


@asynccontextmanager
async def lifespan(app):
    try:
        yield
    finally:
        api.service.close()


app = FastAPI(title="Action Console · CV610", lifespan=lifespan)
app.add_middleware(
    TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"]
)


@app.middleware("http")
async def local(request: Request, call_next):
    origin = request.headers.get("origin")
    if (
        origin
        and origin
        not in (
            "http://" + request.headers.get("host", ""),
            "http://127.0.0.1:8766",
            "http://localhost:8766",
        )
    ) or (
        request.method not in {"GET", "HEAD"}
        and request.headers.get("x-action-console") != "1"
    ):
        return JSONResponse({"detail": "仅接受本机控制台请求"}, 403)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/")
def home(request: Request):
    if request.query_params.get("cv610") != "1":
        return RedirectResponse("/?cv610=1&standalone=1")
    from fastapi.responses import FileResponse

    return FileResponse(BASE / "frontend/dist/index.html")


@app.post("/api/v2/cv610/exit")
def shutdown():
    with api.service.lock:
        if api.service.busy() or api.service.master or api.service.legacy_clock:
            return JSONResponse({"detail": "请结束采集、信标并关闭新版接收"}, 409)
        server = getattr(app.state, "server", None)
        if server is None:
            return JSONResponse({"detail": "请在启动窗口退出"}, 409)
        server.should_exit = True
        return {"stopped": True}


app.include_router(api.router)
app.mount(
    "/", StaticFiles(directory=BASE / "frontend/dist", check_dir=False), name="frontend"
)
