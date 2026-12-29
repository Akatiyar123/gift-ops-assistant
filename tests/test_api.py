import pytest
from fastapi.testclient import TestClient

from app.llm import LLM, ModelUnavailable
from app.main import create_app
from conftest import FakeLLM, call, say


@pytest.fixture
def client(dataset, store):
    def make(llm):
        return TestClient(create_app(llm=llm, store=store, dataset=dataset))
    return make


def test_chat(client):
    with client(FakeLLM(call("get_building", name="GIFT-D1"), say("Vikram Desai manages it."))) as c:
        reply = c.post("/chat", json={"session_id": "s", "message": "Who manages GIFT-D1?"})
    assert reply.status_code == 200
    assert reply.json() == {"session_id": "s", "answer": "Vikram Desai manages it.", "tool_calls": [
        {"name": "get_building", "arguments": {"name": "GIFT-D1"}, "ok": True}]}


@pytest.mark.parametrize("body", [{}, {"session_id": "s"}, {"session_id": "s", "message": "   "},
                                  {"session_id": "s", "message": "x" * 401}, {"session_id": "", "message": "hi"}])
def test_bad_requests(client, body):
    with client(FakeLLM()) as c:
        assert c.post("/chat", json=body).status_code == 422


def test_model_down_gives_503_but_health_answers(client):
    with client(FakeLLM(ModelUnavailable("down"))) as c:
        assert c.post("/chat", json={"session_id": "s", "message": "hi"}).status_code == 503
    with client(LLM(url="http://127.0.0.1:9")) as c:  # nothing listens here
        assert c.post("/chat", json={"session_id": "s", "message": "hi"}).status_code == 503
        assert c.get("/health").json()["model_loaded"] is False


def test_work_orders_shape(client):
    with client(FakeLLM(call("create_work_order", building="GIFT-D1", sop_id="SOP-H02"))) as c:
        assert c.get("/work-orders").json() == []
        c.post("/chat", json={"session_id": "s", "message": "Raise a work order for GIFT-D1 chilled water"})
        order, = c.get("/work-orders").json()
    assert set(order) == {"id", "building_id", "sop_id", "priority", "team", "summary", "session_id", "created_at"}
