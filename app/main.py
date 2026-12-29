"""The HTTP API: POST /chat, GET /work-orders, GET /health."""
import logging
import threading
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from app.agent import answer_message
from app.data import Dataset
from app.llm import LLM, ModelUnavailable
from app.store import Store

log = logging.getLogger("uvicorn.error")


class ChatRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=400, pattern=r"\S")  # about 100 tokens


class ToolCall(BaseModel):
    name: str
    arguments: dict | list | str
    ok: bool


class ChatResponse(BaseModel):
    session_id: str
    answer: str
    tool_calls: list[ToolCall]


class WorkOrder(BaseModel):
    id: str
    building_id: str
    sop_id: str
    priority: str
    team: str
    summary: str
    session_id: str
    created_at: str


class Health(BaseModel):
    status: str
    model: str
    model_downloaded: bool
    model_loaded: bool


def _warm_up(llm):
    try:
        llm.warm_up()
        log.info("Model %s is loaded", llm.model)
    except Exception as e:  # the API still starts; /health shows model_loaded: false
        log.warning("Model could not be loaded yet: %s", e)


def create_app(llm=None, store=None, dataset=None):
    """Tests pass in a fake model and a temporary database; the real app uses the defaults."""

    @asynccontextmanager
    async def lifespan(app):
        app.state.dataset = dataset or Dataset()  # raises, and so stops the API, if the data is wrong
        app.state.store = store or Store()
        app.state.llm = llm or LLM()
        app.state.lock = threading.Lock()
        if llm is None:
            threading.Thread(target=_warm_up, args=(app.state.llm,), daemon=True).start()
        yield

    app = FastAPI(title="GIFT City Ops Assistant", lifespan=lifespan)

    # Plain 'def' endpoints: FastAPI runs them in threads, so /health answers while /chat is busy.
    @app.post("/chat", response_model=ChatResponse)
    def chat(body: ChatRequest, request: Request):
        s = request.app.state
        started = time.perf_counter()
        try:
            with s.lock:  # one question at a time: the model runs one, and sessions cannot clash
                answer, calls = answer_message(s.llm, s.dataset, s.store, body.session_id, body.message)
        except ModelUnavailable as e:
            log.error("%s", e)
            raise HTTPException(503, "The model server is not available. Check /health and try again.")
        log.info("chat took %.1fs, tools: %s", time.perf_counter() - started,
                 [(c["name"], c["ok"]) for c in calls])
        return {"session_id": body.session_id, "answer": answer, "tool_calls": calls}

    @app.get("/work-orders", response_model=list[WorkOrder])
    def work_orders(request: Request):
        return request.app.state.store.list_work_orders()

    @app.get("/health", response_model=Health)
    def health(request: Request):
        llm = request.app.state.llm
        downloaded, loaded = llm.status()
        return {"status": "ok", "model": llm.model, "model_downloaded": downloaded, "model_loaded": loaded}

    return app


app = create_app()
