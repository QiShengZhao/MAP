"""本地联调用 Mock LLM（OpenAI 兼容 chat/completions）。

按 user 消息关键词返回不同业务 JSON，用于在无真实模型网关时
端到端验证 Workflow 编排链路（agent -> condition -> mcp tool）。

用法：
    python scripts/mock_llm.py            # 监听 9001
    OPENAI_BASE_URL=http://127.0.0.1:9001/v1 OPENAI_API_KEY=sk-mock
"""
import json
import asyncio

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

app = FastAPI(title="mock-llm", version="1.0.0")


def _pick_reply(text: str) -> str:
    if "复核" in text or "采购计划" in text:
        return json.dumps({
            "approved": True,
            "purchase_plan": [
                {"product": "304不锈钢M6螺丝(100颗)", "supplier": "深圳华强北电子",
                 "qty": 15, "eta_days": 7},
                {"product": "304不锈钢M8螺母(200颗)", "supplier": "深圳华强北电子",
                 "qty": 20, "eta_days": 10},
            ],
            "summary": "复核通过：M6螺丝/M8螺母按建议量下单。",
        }, ensure_ascii=False)
    if "库存充足确认" in text:
        return json.dumps({
            "sufficient": True,
            "summary": "其余商品库存充足，无需补货。",
        }, ensure_ascii=False)
    # 默认：补货分析专员输出
    return json.dumps({
        "urgent_count": 2,
        "need_replenish": True,
        "summary": "发现2款商品低于安全库存（M6螺丝/M8螺母），建议补货。",
    }, ensure_ascii=False)


@app.post("/v1/chat/completions")
async def chat(request: Request):
    body = await request.json()
    messages = body.get("messages", [])
    user_text = " ".join(
        m.get("content", "") for m in messages if m.get("role") == "user")
    reply = _pick_reply(user_text)
    model = body.get("model", "gpt-4o")

    async def sse():
        # 按 OpenAI 流式协议：先 content chunk，再 finish，再 usage，最后 [DONE]
        yield f"data: {json.dumps({'id': 'mock-1', 'object': 'chat.completion.chunk', 'model': model, 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': reply}, 'finish_reason': None}]}, ensure_ascii=False)}\n\n"
        yield f"data: {json.dumps({'id': 'mock-1', 'object': 'chat.completion.chunk', 'model': model, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]}, ensure_ascii=False)}\n\n"
        yield f"data: {json.dumps({'id': 'mock-1', 'object': 'chat.completion.chunk', 'model': model, 'choices': [], 'usage': {'prompt_tokens': 300, 'completion_tokens': 120, 'total_tokens': 420}}, ensure_ascii=False)}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(sse(), media_type="text/event-stream")


@app.get("/healthz")
async def healthz():
    return {"ok": True}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=9001, log_level="warning")
