import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.data import Dataset
from app.store import Store
from app.tools import Context, run_tool


class FakeLLM:
    """Plays back a fixed list of replies, so agent tests are fast and repeatable."""
    model = "fake"

    def __init__(self, *replies):
        self.replies = list(replies)
        self.prompts = []

    def chat(self, messages, tools=None):
        self.prompts.append((messages, tools))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def status(self):
        return True, True


def say(text):
    return {"role": "assistant", "content": text}


def call(name, /, **arguments):
    return {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": name, "arguments": arguments}}]}


@pytest.fixture(scope="session")
def dataset():
    return Dataset()  # always the real files


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "test.db")


@pytest.fixture
def tool(dataset, store):
    """Run a tool directly: tool("get_building", name="Tower 1") -> (ok, text)."""
    def run(tool_name, /, message="", facts=None, **arguments):
        return run_tool(Context(dataset, store, "t", message, {} if facts is None else facts), tool_name, arguments)
    return run
