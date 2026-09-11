import asyncio, inspect, json, logging, math, random, time
from collections.abc import Mapping
from dataclasses import dataclass, field
from map_platform.config import settings
from map_platform.redis_client import redis_client
from agent.llm_runtime.model_provider import ModelResult, ToolCall
from agent.llm_runtime.model_stats import SharedProviderStats

log = logging.getLogger("model-router")

class AllProvidersFailed(Exception): pass

class CircuitBreaker:
    """closed -> open(冷却) -> half_open -> closed"""
    def __init__(self, fail_threshold=4, cooldown=30.0):
        self.fail_threshold, self.cooldown = fail_threshold, cooldown
        self.failures, self.opened_at, self.state = 0, 0.0, "closed"

    def allow(self):
        if self.state == "open":
            if time.monotonic() - self.opened_at >= self.cooldown:
                self.state = "half_open"
                return True
            return False
        return True

    def record_success(self):
        self.failures, self.state = 0, "closed"

    def record_failure(self):
        self.failures += 1
        if self.state == "half_open" or self.failures >= self.fail_threshold:
            self.state, self.opened_at = "open", time.monotonic()

@dataclass
class ProviderConfig:
    name: str
    type: str
    api_key: str
    base_url: str = ""
    models: list = field(default_factory=list)
    model_map: dict = field(default_factory=dict)
    priority: int = 1
    weight: int = 10
    timeout: float = 120.0

class OpenAIAdapter:
    """OpenAI / Azure / vLLM 等 OpenAI 兼容端点"""
    def __init__(self, cfg: ProviderConfig):
        from openai import AsyncOpenAI
        self.cfg = cfg
        self.breaker = CircuitBreaker()
        self.client = AsyncOpenAI(api_key=cfg.api_key,
                                  base_url=cfg.base_url or None,
                                  timeout=cfg.timeout)

    def supports(self, model):
        return model in self.cfg.models or model in self.cfg.model_map

    def real_model(self, model):
        return self.cfg.model_map.get(model, model)

    async def chat(self, model, messages, tools, on_delta, api_key=None) -> ModelResult:
        kwargs = dict(model=self.real_model(model), messages=messages,
                      stream=True, stream_options={"include_usage": True})
        if tools:
            kwargs["tools"] = tools
        client = self.client
        if api_key and api_key != self.cfg.api_key:
            # 租户令牌：按请求新建客户端（new-api 按令牌计费/限模型）
            from openai import AsyncOpenAI
            client = AsyncOpenAI(api_key=api_key,
                                 base_url=self.cfg.base_url or None,
                                 timeout=self.cfg.timeout)
        stream = await client.chat.completions.create(**kwargs)
        result, partial = ModelResult(), {}
        async for chunk in stream:
            if chunk.usage:
                result.usage = {"prompt": chunk.usage.prompt_tokens,
                                "completion": chunk.usage.completion_tokens}
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta.content:
                result.content += delta.content
                if on_delta:
                    await on_delta(delta.content)
            for tc in delta.tool_calls or []:
                p = partial.setdefault(tc.index,
                                       {"id": tc.id or "", "name": "", "args": ""})
                if tc.id: p["id"] = tc.id
                if tc.function and tc.function.name:
                    p["name"] += tc.function.name
                if tc.function and tc.function.arguments:
                    p["args"] += tc.function.arguments
        for p in partial.values():
            try:
                args = json.loads(p["args"]) if p["args"] else {}
            except json.JSONDecodeError:
                args = {"_raw": p["args"]}
            result.tool_calls.append(ToolCall(p["id"], p["name"], args))
        return result

class AnthropicAdapter:
    def __init__(self, cfg: ProviderConfig):
        from anthropic import AsyncAnthropic
        self.cfg = cfg
        self.breaker = CircuitBreaker()
        self.client = AsyncAnthropic(api_key=cfg.api_key, timeout=cfg.timeout)

    def supports(self, model):
        return model in self.cfg.models or model in self.cfg.model_map

    def real_model(self, model):
        return self.cfg.model_map.get(model, model)

    @staticmethod
    def _convert(messages, tools):
        system, out = "", []
        for m in messages:
            if m["role"] == "system":
                system += m["content"] + "\n"
            elif m["role"] == "tool":
                out.append({"role": "user", "content": [{
                    "type": "tool_result", "tool_use_id": m["tool_call_id"],
                    "content": str(m["content"])}]})
            elif m["role"] == "assistant" and m.get("tool_calls"):
                blocks = []
                if m.get("content"):
                    blocks.append({"type": "text", "text": m["content"]})
                for tc in m["tool_calls"]:
                    blocks.append({"type": "tool_use", "id": tc["id"],
                                   "name": tc["function"]["name"],
                                   "input": json.loads(
                                       tc["function"]["arguments"] or "{}")})
                out.append({"role": "assistant", "content": blocks})
            else:
                out.append({"role": m["role"], "content": m["content"] or ""})
        a_tools = [{"name": t["function"]["name"],
                    "description": t["function"].get("description", ""),
                    "input_schema": t["function"]["parameters"]}
                   for t in (tools or [])]
        return system.strip(), out, a_tools

    async def chat(self, model, messages, tools, on_delta) -> ModelResult:
        system, msgs, a_tools = self._convert(messages, tools)
        result = ModelResult()
        async with self.client.messages.stream(
                model=self.real_model(model), max_tokens=8192,
                system=system or None, messages=msgs,
                tools=a_tools or None) as stream:
            async for event in stream:
                if event.type == "content_block_delta" and \
                        getattr(event.delta, "type", "") == "text_delta":
                    result.content += event.delta.text
                    if on_delta:
                        await on_delta(event.delta.text)
            final = await stream.get_final_message()
        result.usage = {"prompt": final.usage.input_tokens,
                        "completion": final.usage.output_tokens}
        for block in final.content:
            if block.type == "tool_use":
                result.tool_calls.append(
                    ToolCall(block.id, block.name, block.input or {}))
        return result

ADAPTERS = {"openai": OpenAIAdapter, "openai_compatible": OpenAIAdapter,
            "anthropic": AnthropicAdapter}

class ModelRouter:
    _instance = None

    def __init__(self, registry=None):
        # ``registry`` is injected by the governed rollout wiring.  Keeping it
        # optional preserves the legacy JSON-only behavior for every caller.
        if registry is None and (
                getattr(settings, "MODEL_REGISTRY_ENABLED", False)
                or getattr(settings, "MODEL_ROUTE_POLICY_ENABLED", False)):
            try:
                # Import lazily so the default JSON-only startup path does not
                # construct a database dependency or alter existing boot order.
                from map_platform.db import session_factory
                from agent.governance.model_registry_adapter import RegistryModelResolver
                registry = RegistryModelResolver(
                    session_factory,
                    tenant_id=getattr(settings, "MODEL_REGISTRY_TENANT_ID", ""),
                    env=getattr(settings, "MODEL_REGISTRY_ENV", ""),
                )
            except Exception:  # noqa: BLE001 - gray path must retain fallback
                log.warning("model registry adapter unavailable; using JSON source",
                            exc_info=True)
        self.registry = registry
        self.adapters = []
        for raw in json.loads(settings.MODEL_PROVIDERS_JSON or "[]"):
            cfg = ProviderConfig(**raw)
            self.adapters.append(ADAPTERS[cfg.type](cfg))
        if not self.adapters:
            # 兜底：统一走 NewAPI 网关（容器内优先），不直连外部 LLM。
            # 生产环境请通过 MODEL_PROVIDERS_JSON（Nacos）配置带真实令牌的
            # newapi provider（见 scripts/init_nacos_config.py）。
            self.adapters.append(OpenAIAdapter(ProviderConfig(
                name="newapi-default", type="openai",
                api_key=settings.OPENAI_API_KEY or "sk-newapi",
                base_url=(settings.NEWAPI_BASE_URL
                          or settings.NEWAPI_PUBLIC_URL
                          or settings.OPENAI_BASE_URL),
                # 必须覆盖系统默认模型 gpt-4o（AgentDef.model 默认值/
                # MODEL_ALIASES 指向），否则默认配置下 agent 不可用
                models=["deepseek-chat", "gpt-4o-mini", "gpt-4o"])))
        self.aliases = json.loads(settings.MODEL_ALIASES_JSON or "{}")
        self.pricing = json.loads(settings.MODEL_PRICING_JSON or "{}")
        self.stats = {a.cfg.name: SharedProviderStats(a.cfg.name)
                      for a in self.adapters}

    @classmethod
    def get(cls):
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def estimate_cost_usd(self, provider, model, est_prompt, est_completion):
        price = (self.pricing.get(f"{provider}/{model}")
                 or self.pricing.get(model)
                 or {"prompt": 5.0, "completion": 15.0})
        return (est_prompt * price["prompt"]
                + est_completion * price["completion"]) / 1_000_000

    @staticmethod
    def estimate_tokens(messages):
        chars = sum(len(str(m.get("content") or "")) for m in messages)
        prompt = max(64, chars // 4)
        return prompt, max(128, int(prompt * 0.4))

    async def effective_score(self, adapter, model, est_p, est_c):
        """期望成本/(1-失败率) + 延迟惩罚，越低越优"""
        name = adapter.cfg.name
        cost = self.estimate_cost_usd(name, model, est_p, est_c)
        st = await self.stats[name].get()
        p = min(st["fail_rate"], 0.95)
        latency_penalty = (st["latency_ms"] / 1000.0) \
            * settings.ROUTE_COST_LATENCY_WEIGHT * max(cost, 0.0001)
        return cost / (1 - p) + latency_penalty

    async def _resolve_model(self, model, *, tenant_id=None, env=None):
        """Resolve an alias through Registry only during the opt-in gray path.

        Any unavailable/malformed Registry result falls back to the exact JSON
        alias behavior.  A warning makes the fallback observable without
        changing the request path's failure semantics.
        """
        fallback = self.aliases.get(model, model)
        if not getattr(settings, "MODEL_REGISTRY_ENABLED", False):
            return fallback
        if self.registry is None:
            log.warning("model registry unavailable; using JSON source",
                        extra={"model": model, "source": "MODEL_PROVIDERS_JSON"})
            return fallback
        try:
            from agent.governance.model_registry_adapter import ModelNotAdmittedError

            resolved = self.registry.resolve(
                model,
                tenant_id=tenant_id or getattr(settings, "MODEL_REGISTRY_TENANT_ID", ""),
                env=env or getattr(settings, "MODEL_REGISTRY_ENV", ""),
            )
            if inspect.isawaitable(resolved):
                resolved = await resolved
            if isinstance(resolved, Mapping):
                resolved = (resolved.get("model_ref") or resolved.get("model")
                            or resolved.get("name"))
            if not isinstance(resolved, str) or not resolved.strip():
                log.warning("model registry has no active mapping; using JSON source",
                            extra={"model": model,
                                   "source": "MODEL_PROVIDERS_JSON"})
                return fallback
            resolved = resolved.strip()
            log.debug("model resolved from registry",
                      extra={"model": model, "resolved_model": resolved,
                             "source": "MODEL_REGISTRY"})
            return resolved
        except ModelNotAdmittedError:
            # A migrated model without an admitted ModelVersion must fail
            # closed.  Falling back to JSON here would bypass 3E3-3 eval gates.
            log.error("model registry model is not admitted; refusing JSON fallback",
                      extra={"model": model, "source": "MODEL_REGISTRY"})
            raise
        except Exception:  # noqa: BLE001 - registry is an optional boundary
            log.warning("model registry resolution failed; using JSON source",
                        exc_info=True,
                        extra={"model": model, "source": "MODEL_PROVIDERS_JSON"})
            return fallback

    async def _resolve_route_policy(self, target, *, tenant_id=None, env=None):
        """Read governed provider weights; an enabled broken authority fails closed."""
        if not getattr(settings, "MODEL_ROUTE_POLICY_ENABLED", False):
            return None
        from agent.governance.model_registry_adapter import ModelRoutePolicyUnavailable

        if self.registry is None:
            raise ModelRoutePolicyUnavailable(
                "model route policy authority is enabled but unavailable")
        try:
            resolved = self.registry.resolve_route_policy(
                target,
                tenant_id=tenant_id or getattr(
                    settings, "MODEL_REGISTRY_TENANT_ID", ""),
                env=env or getattr(settings, "MODEL_REGISTRY_ENV", ""),
            )
            if inspect.isawaitable(resolved):
                resolved = await resolved
        except ModelRoutePolicyUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001 - explicit fail-closed boundary
            log.error("model route policy resolution failed",
                      exc_info=True, extra={"target": target})
            raise ModelRoutePolicyUnavailable(
                f"model route policy resolution failed for {target!r}") from exc
        if resolved is None:
            return None
        if not isinstance(resolved, Mapping) or not isinstance(
                resolved.get("weights"), Mapping):
            raise ModelRoutePolicyUnavailable(
                f"model route policy for {target!r} is malformed")
        weights = {}
        for name, raw_weight in resolved["weights"].items():
            try:
                weight = float(raw_weight)
            except (TypeError, ValueError) as exc:
                raise ModelRoutePolicyUnavailable(
                    f"model route policy weight for {name!r} is invalid") from exc
            if not math.isfinite(weight) or weight < 0:
                raise ModelRoutePolicyUnavailable(
                    f"model route policy weight for {name!r} is negative")
            weights[str(name)] = weight
        if not weights or sum(weights.values()) <= 0:
            raise ModelRoutePolicyUnavailable(
                f"model route policy for {target!r} has no positive weights")
        return {**resolved, "weights": weights}

    async def _candidates(self, model, messages, *, route_target=None,
                          tenant_id=None, env=None):
        ok = [a for a in self.adapters
              if a.supports(model) and a.breaker.allow()]
        if not ok:
            return []
        if settings.ROUTE_STRATEGY != "cost":
            result = sorted(ok, key=lambda a: a.cfg.priority)
        else:
            est_p, est_c = self.estimate_tokens(messages)
            scored = []
            for a in ok:
                scored.append((await self.effective_score(
                    a, model, est_p, est_c), a))
            scored.sort(key=lambda x: x[0])
            result = [a for _, a in scored]
            # ε-greedy 探索 only applies when no governed policy overrides the
            # primary route below.
        policy = await self._resolve_route_policy(
            route_target or model, tenant_id=tenant_id, env=env)
        if policy is not None:
            weighted = [(adapter, policy["weights"].get(adapter.cfg.name, 0.0))
                        for adapter in result]
            total = sum(weight for _adapter, weight in weighted if weight > 0)
            if total <= 0:
                raise AllProvidersFailed(
                    f"active route policy {policy.get('policy_id', '')!r} has no "
                    f"eligible provider for model {model!r}")
            point = random.random() * total
            cumulative = 0.0
            primary = weighted[-1][0]
            for adapter, weight in weighted:
                if weight <= 0:
                    continue
                cumulative += weight
                primary = adapter
                if point < cumulative:
                    break
            result = [primary, *(adapter for adapter in result
                                  if adapter is not primary)]
        elif (settings.ROUTE_STRATEGY == "cost" and len(result) > 1
              and random.random() < settings.ROUTE_EXPLORATION_RATE):
            i = random.randint(1, len(result) - 1)
            result[0], result[i] = result[i], result[0]
        return result

    async def chat(self, model, messages, tools, on_delta=None,
                   on_provider=None, tenant_id=None, tenant_token=None,
                   route_target=None, env=None) -> ModelResult:
        requested_model = model
        model = await self._resolve_model(model, tenant_id=tenant_id)
        if tenant_id:
            # 租户模型白名单兜底（管理端策略；配置为空时不限制）
            from agent.api.deps import get_tenant_allowed_models
            allowed = await get_tenant_allowed_models(tenant_id)
            if allowed and model not in allowed:
                raise AllProvidersFailed(
                    f"model {model} not in tenant allowlist")
        candidates = await self._candidates(
            model, messages, route_target=route_target or requested_model,
            tenant_id=tenant_id, env=env)
        if not candidates:
            candidates = [a for a in self.adapters if a.supports(model)]
        if not candidates:
            # 无可服务适配器：给出可诊断的错误（原实现 join 空列表
            # 产生空错误串，故障无从排查）
            raise AllProvidersFailed(
                f"no provider supports model '{model}' "
                f"(adapters: {[a.cfg.name for a in self.adapters]})")
        errors = []
        for adapter in candidates:
            name = adapter.cfg.name
            start = time.monotonic()
            first_ms = [0.0]

            async def timed_delta(text):
                if first_ms[0] == 0:
                    first_ms[0] = (time.monotonic() - start) * 1000
                if on_delta:
                    await on_delta(text)

            try:
                if on_provider:
                    est = self.estimate_cost_usd(
                        name, model, *self.estimate_tokens(messages))
                    await on_provider(name, est)
                result = await asyncio.wait_for(
                    adapter.chat(model, messages, tools, timed_delta,
                                 api_key=tenant_token),
                    timeout=adapter.cfg.timeout + 10)
                adapter.breaker.record_success()
                await self.stats[name].record(True, first_ms[0])
                result.provider = name
                result.cost_usd = self.estimate_cost_usd(
                    name, model, result.usage.get("prompt", 0),
                    result.usage.get("completion", 0))
                return result
            except Exception as e:
                adapter.breaker.record_failure()
                await self.stats[name].record(False)
                errors.append(f"{name}: {type(e).__name__}: {e}")
                log.warning("provider %s failed: %s, failover", name, e)
        raise AllProvidersFailed("; ".join(errors))

    async def routing_table(self, model):
        est_p, est_c = 1000, 400
        out = []
        for a in self.adapters:
            if not a.supports(model):
                continue
            st = await self.stats[a.cfg.name].get()
            out.append({"provider": a.cfg.name, "breaker": a.breaker.state,
                        "score": round(await self.effective_score(
                            a, model, est_p, est_c), 6),
                        **st})
        return sorted(out, key=lambda x: x["score"])

    def supported_models(self) -> list:
        """全部适配器可服务的模型名（用于客户端模型下拉与白名单编辑）。"""
        out: list[str] = []
        for a in self.adapters:
            for m in (a.cfg.models or []):
                if m not in out:
                    out.append(m)
        for alias in (self.aliases or {}):
            if alias not in out:
                out.append(alias)
        return sorted(out)
