"""Gateway pipeline: AUTH -> CAP -> FORWARD -> LOG -> RESPOND.

401: unknown key (nothing logged, no provider call). 429: team over its daily cap (logged
with cost 0 and rejected=true, no provider call). Response bodies are OpenAI-compatible and
unchanged; gateway metadata travels in X-Gateway-* headers. Logging runs after the response.
"""
import asyncio
import logging
import time
import uuid
from pathlib import Path
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import BackgroundTasks, Depends, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .auth import Team, require_team
from .caps import seconds_until_reset, tracker
from .config import settings
from .db import dispose_engine
from .errors import GatewayError, error_body
from .logger import build_row, log_request, preview, prompt_hash
from .pricing import PRICES, compute_cost, estimate_cost
from .provider import DEFAULT_GROQ_MODEL, GEMINI_MODEL, complete
from .tokens import count_messages_tokens


log = logging.getLogger("gateway")


async def auto_backfill_loop():
    """Free hosting wipes local files on restart, so do not wait for a human: retry spilled rows every N s."""
    from backfill import run_backfill   # root-level module, imported lazily
    spill = Path(settings.spillover_path)
    while True:
        await asyncio.sleep(settings.auto_backfill_seconds)
        try:
            if spill.exists() or Path(str(spill) + ".processing").exists():
                res = await run_backfill()
                log.info("auto-backfill: %s", res)
        except Exception as e:
            log.warning("auto-backfill failed: %r", e)


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(auto_backfill_loop()) if settings.auto_backfill_seconds > 0 else None
    yield
    if task:
        task.cancel()
    await dispose_engine()


app = FastAPI(title="CostGate Gateway", version="0.3.0", lifespan=lifespan)

SUPPORTED_MODELS = sorted(m for m in PRICES if m != "mock")


@app.exception_handler(GatewayError)
async def gateway_error_handler(request: Request, exc: GatewayError):
    return JSONResponse(status_code=exc.status, content=error_body(exc.code, exc.message), headers=exc.headers)


class Message(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    model: str | None = None
    messages: list[Message] = Field(min_length=1)
    max_tokens: int | None = Field(default=None, ge=1, le=4096)
    temperature: float | None = Field(default=None, ge=0, le=2)
    stream: bool = False


@app.get("/health")
async def health():
    return {"status": "ok", "mock_llm": settings.mock_llm, "provider_chain": settings.chain}


@app.post("/v1/chat/completions")
async def chat_completions(req: ChatRequest, request: Request, response: Response,
                           background: BackgroundTasks, team: Team = Depends(require_team)):
    if req.stream:
        raise GatewayError(400, "streaming_unsupported", "Streaming is not supported in the MVP; send stream=false.")
    requested = req.model or team.default_model or DEFAULT_GROQ_MODEL
    if requested not in SUPPORTED_MODELS:
        raise GatewayError(400, "unknown_model", f"Unknown model {requested!r}. Supported: {SUPPORTED_MODELS}")

    feature = request.headers.get("x-feature")
    messages = [m.model_dump() for m in req.messages]
    p_hash = prompt_hash(messages)
    p_preview = preview(messages)

    # 2. CAP: checked before any provider call, so a rejected request costs nothing
    estimate = estimate_cost(
        [requested] + ([GEMINI_MODEL] if "gemini" in settings.chain else []),
        count_messages_tokens(messages), req.max_tokens or settings.default_max_tokens)
    reservation, spend = await tracker.reserve(team.name, team.daily_cap_usd, estimate)
    if reservation is None:
        background.add_task(log_request, build_row(
            team=team.name, feature=feature, model=requested, prompt_tokens=0, completion_tokens=0,
            latency_ms=0, cost_usd=0.0, prompt_hash_value=p_hash, prompt_preview=p_preview, rejected=True))
        msg = (f"Daily spending cap of ${team.daily_cap_usd:.4f} reached for team '{team.name}' "
               f"(${spend:.6f} spent today, UTC). Requests resume at 00:00 UTC.")
        return JSONResponse(
            status_code=429, content=error_body("daily_cap_reached", msg, "cap_exceeded"),
            headers={"Retry-After": str(seconds_until_reset()), "X-Gateway-Rejected": "true"},
            background=background)

    # 3. FORWARD
    cost = 0.0
    try:
        result = await complete(messages, requested, req.max_tokens, req.temperature)
        cost = compute_cost(result.model, result.prompt_tokens, result.completion_tokens)
    finally:
        tracker.settle(reservation, cost)   # also releases the hold if the request is cancelled

    # 4. LOG (after the response is sent)
    background.add_task(log_request, build_row(
        team=team.name, feature=feature, model=result.model, prompt_tokens=result.prompt_tokens,
        completion_tokens=result.completion_tokens, latency_ms=result.latency_ms, cost_usd=cost,
        prompt_hash_value=p_hash, prompt_preview=p_preview, degraded=result.degraded))

    # 5. RESPOND
    response.headers["X-Gateway-Team"] = team.name
    response.headers["X-Gateway-Provider"] = result.provider
    response.headers["X-Gateway-Model"] = result.model
    response.headers["X-Gateway-Degraded"] = str(result.degraded).lower()
    response.headers["X-Gateway-Cost-USD"] = f"{cost:.6f}"
    response.headers["X-Gateway-Latency-Ms"] = str(result.latency_ms)
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex[:24]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": result.model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": result.text}, "finish_reason": "stop"}],
        "usage": {
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "total_tokens": result.prompt_tokens + result.completion_tokens,
        },
    }
