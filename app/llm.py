"""The only file that talks to the model server (Ollama). Swap the server by changing this file."""
import os

import httpx

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
MODEL = os.getenv("MODEL", "qwen3.5:2b-q4_K_M")
CONTEXT_TOKENS = 4096
ANSWER_TOKENS = 400
TIMEOUT = httpx.Timeout(float(os.getenv("LLM_TIMEOUT", "300")), connect=5)  # seconds; CPU is slow


class ModelUnavailable(Exception):
    """The model server is down, too slow, or does not have the model."""


class MalformedToolCall(Exception):
    """The server could not parse the tool call the model wrote."""


class LLM:
    def __init__(self, url=OLLAMA_URL, model=MODEL):
        self.model = model
        self.http = httpx.Client(base_url=url, timeout=TIMEOUT)
        self.options = {
            "temperature": 0,  # same question, same answer (as far as possible)
            "num_ctx": CONTEXT_TOKENS,
            "num_predict": ANSWER_TOKENS,
        }
        if os.getenv("NUM_GPU"):  # NUM_GPU=0 forces CPU, to measure what a CPU-only laptop would see
            self.options["num_gpu"] = int(os.environ["NUM_GPU"])

    def chat(self, messages, tools=None):
        """One model call. Returns the message dict: 'content' and maybe 'tool_calls'."""
        body = {"model": self.model, "messages": messages, "stream": False, "think": False,
                "keep_alive": -1, "options": self.options}
        if tools:
            body["tools"] = tools
        try:
            reply = self.http.post("/api/chat", json=body)
        except httpx.HTTPError as e:
            raise ModelUnavailable(f"Model server did not answer ({type(e).__name__})") from e
        if reply.status_code == 500 and any(w in reply.text.lower() for w in ("pars", "xml", "syntax")):
            raise MalformedToolCall(reply.text[:200])
        if reply.status_code != 200:
            raise ModelUnavailable(f"Model server returned {reply.status_code}: {reply.text[:200]}")
        return reply.json()["message"]

    def warm_up(self):
        """Load the model into memory with the same options used for real questions."""
        self.http.post("/api/generate", json={
            "model": self.model, "keep_alive": -1, "options": self.options, "stream": False,
        }).raise_for_status()

    def status(self):
        """(downloaded, loaded). Never raises, so /health always answers."""
        try:
            on_disk = self.http.get("/api/tags", timeout=3).json().get("models", [])
            in_memory = self.http.get("/api/ps", timeout=3).json().get("models", [])
        except (httpx.HTTPError, ValueError):
            return False, False
        return tuple(any(m["name"] == self.model for m in models) for models in (on_disk, in_memory))
