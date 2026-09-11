"""execution/shadow_eval.py：影子评估钩子本身（不依赖真实 model_router）。

配合 runner.py 里的 `if settings.LOOP_ENGINE_SHADOW_ENABLED:` 门控——
默认关闭时这段代码根本不会被求值（见该文件的插入点：整段调用包在
这个 if 分支里），这里单独验证被调用时的行为：正常产出对比日志、
异常被完全吞掉不外抛。
"""
from thor.execution.shadow_eval import shadow_evaluate_run


class _FakeChatResult:
    def __init__(self, content="ok", tool_calls=(), cost_usd=0.01):
        self.content = content
        self.tool_calls = tool_calls
        self.cost_usd = cost_usd


class _FakeRouter:
    def __init__(self, result):
        self._result = result

    async def chat(self, model, messages, tools, **kwargs):
        return self._result


def _history():
    return [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u"},
        {"role": "assistant", "content": "answer"},
    ]


async def test_shadow_evaluate_run_completes_without_raising(monkeypatch):
    import thor.llm_runtime.model_router as model_router_mod
    monkeypatch.setattr(model_router_mod.ModelRouter, "get",
                        staticmethod(lambda: _FakeRouter(_FakeChatResult())))

    # 不应抛出——即便下游一切正常，函数本身也不对调用方返回任何需要
    # 处理的结果（fire-and-forget 语义）。
    await shadow_evaluate_run(tenant_id="t1", run_id="r1", history=_history(),
                              tools=[], model="deepseek-chat",
                              tenant_token="tok")


async def test_shadow_evaluate_run_swallows_router_failure(monkeypatch):
    """核心安全属性：下游任何失败都不能外抛，不依赖日志捕获断言——
    caplog 在全量测试套件里对第三方 logger 的传播行为不稳定
    （可能被其他用例的全局 logging 配置影响），真正要保证的是
    "不抛异常"这条，直接靠函数正常返回来验证。"""
    import thor.llm_runtime.model_router as model_router_mod

    class _BoomRouter:
        async def chat(self, *a, **k):
            raise RuntimeError("gateway down")

    monkeypatch.setattr(model_router_mod.ModelRouter, "get",
                        staticmethod(lambda: _BoomRouter()))

    await shadow_evaluate_run(
        tenant_id="t1", run_id="r1", history=_history(), tools=[],
        model="deepseek-chat", tenant_token="tok")  # 不抛异常即通过


async def test_shadow_evaluate_run_logs_comparison_summary(monkeypatch):
    import thor.llm_runtime.model_router as model_router_mod
    logged = {}

    class _CapturingLogger:
        def info(self, msg, *args, **kwargs):
            logged["msg"] = msg % args if args else msg

        def warning(self, *a, **k):
            logged["warning"] = True

    monkeypatch.setattr(model_router_mod.ModelRouter, "get",
                        staticmethod(lambda: _FakeRouter(_FakeChatResult(
                            content="agreed", cost_usd=0.02))))
    monkeypatch.setattr("thor.execution.shadow_eval.log", _CapturingLogger())

    await shadow_evaluate_run(
        tenant_id="t1", run_id="r1", history=_history(), tools=[],
        model="deepseek-chat", tenant_token="tok")
    assert "warning" not in logged
    assert "shadow_eval run=r1" in logged.get("msg", "")
