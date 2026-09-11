"""3I4 数据质量常态化。

质量规则是声明式的，规则执行不依赖 Doris/PG，调用方只需提供本次检查的
观测值。这让调度器、迁移期 shadow check 和单元测试共用完全相同的判定逻辑。
结果由 :class:`QualityStore` 保留在进程内作为轻量适配器；生产部署可用
``append``/``list`` 接到现有平台表或指标仓，而无需改变规则契约。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Iterable, Mapping


class RuleType(StrEnum):
    FRESHNESS = "freshness"
    COMPLETENESS = "completeness"
    CONSISTENCY = "consistency"
    UNIQUENESS = "uniqueness"


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


@dataclass(frozen=True)
class DQRule:
    """一个可序列化的 DQ 规则。

    ``threshold`` 的含义按规则类型解释：及时性为最大延迟秒数，完整性为
    最小覆盖率，一致性为允许的相对差异，唯一性为允许的重复数。
    """

    rule_id: str
    table: str
    kind: RuleType | str
    threshold: float = 0.0
    severity: Severity | str = Severity.CRITICAL
    description: str = ""
    enabled: bool = True

    def __post_init__(self) -> None:
        if not self.rule_id or not self.table:
            raise ValueError("rule_id and table are required")
        if float(self.threshold) < 0:
            raise ValueError("threshold must be non-negative")
        RuleType(self.kind)
        Severity(self.severity)


@dataclass(frozen=True)
class DQCheck:
    rule_id: str
    table: str
    kind: str
    passed: bool
    actual: float | None
    expected: float | None
    severity: str
    message: str
    checked_at: datetime


@dataclass(frozen=True)
class QualityResult:
    table: str
    score: float
    status: str
    checks: tuple[DQCheck, ...]
    alerts: tuple[dict[str, Any], ...]
    checked_at: datetime

    @property
    def failed(self) -> tuple[DQCheck, ...]:
        return tuple(c for c in self.checks if not c.passed)

    def public(self) -> dict[str, Any]:
        return {
            "table": self.table,
            "score": self.score,
            "status": self.status,
            "checks": [c.__dict__ | {"checked_at": c.checked_at.isoformat()} for c in self.checks],
            "alerts": list(self.alerts),
            "checked_at": self.checked_at.isoformat(),
        }


def _as_number(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _freshness(observation: Mapping[str, Any], threshold: float,
               now: datetime) -> tuple[bool, float, str]:
    raw = observation.get("last_loaded_at", observation.get("observed_at"))
    if raw is None:
        return False, float("inf"), "missing last_loaded_at"
    if isinstance(raw, str):
        raw = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if not isinstance(raw, datetime):
        return False, float("inf"), "last_loaded_at is not a datetime"
    if raw.tzinfo is None:
        raw = raw.replace(tzinfo=timezone.utc)
    current = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    delay = max(0.0, (current - raw).total_seconds())
    return delay <= threshold, delay, f"delay={delay:.0f}s (max={threshold:.0f}s)"


def _evaluate(rule: DQRule, observation: Mapping[str, Any], checked_at: datetime) -> DQCheck:
    kind = RuleType(rule.kind)
    threshold = float(rule.threshold)
    if kind is RuleType.FRESHNESS:
        passed, actual, message = _freshness(observation, threshold, checked_at)
        expected = threshold
    elif kind is RuleType.COMPLETENESS:
        expected_rows = _as_number(observation.get("expected_rows", observation.get("source_rows")))
        actual_rows = _as_number(observation.get("actual_rows", observation.get("target_rows")))
        actual = 1.0 if expected_rows == 0 and actual_rows == 0 else actual_rows / expected_rows if expected_rows else 0.0
        # completeness threshold is a ratio, with a convenient 0..100 input accepted.
        required = threshold / 100 if threshold > 1 else threshold
        passed = actual >= required
        expected = required
        message = f"coverage={actual:.4f} (min={required:.4f})"
    elif kind is RuleType.CONSISTENCY:
        left = _as_number(observation.get("source_total", observation.get("left_total")))
        right = _as_number(observation.get("target_total", observation.get("right_total")))
        denominator = max(abs(left), abs(right), 1.0)
        actual = abs(left - right) / denominator
        passed = actual <= threshold
        expected = threshold
        message = f"relative_delta={actual:.6f} (max={threshold:.6f})"
    else:
        actual = _as_number(observation.get("duplicate_count", observation.get("duplicates")))
        passed = actual <= threshold
        expected = threshold
        message = f"duplicates={actual:.0f} (max={threshold:.0f})"
    severity = str(Severity(rule.severity).value)
    return DQCheck(rule.rule_id, rule.table, kind.value, passed, actual, expected,
                    severity, message, checked_at)


def quality_score(checks: Iterable[DQCheck]) -> float:
    """按失败严重度扣分；没有规则时返回 100，避免空表被误判为坏。"""
    rows = tuple(checks)
    if not rows:
        return 100.0
    weights = {Severity.INFO.value: 5.0, Severity.WARNING.value: 20.0,
               Severity.CRITICAL.value: 40.0}
    score = 100.0 - sum(weights.get(c.severity, 40.0) for c in rows if not c.passed) / len(rows)
    return round(max(0.0, min(100.0, score)), 2)


def run_quality_checks(table: str, observations: Mapping[str, Any],
                       rules: Iterable[DQRule], *, now: datetime | None = None) -> QualityResult:
    checked_at = now or datetime.now(timezone.utc)
    selected = tuple(r for r in rules if r.table == table and r.enabled)
    checks = tuple(_evaluate(r, observations, checked_at) for r in selected)
    score = quality_score(checks)
    failed = tuple(c for c in checks if not c.passed)
    status = "critical" if any(c.severity == Severity.CRITICAL.value for c in failed) else "warning" if failed else "healthy"
    alerts = tuple({"rule_id": c.rule_id, "table": table, "severity": c.severity,
                    "message": c.message, "created_at": checked_at.isoformat()} for c in failed)
    return QualityResult(table, score, status, checks, alerts, checked_at)


CORE_TABLES = ("ods_orders", "ods_order_items", "ods_products", "ods_inventory",
               "ods_analytics_events", "fact_outcomes", "dws_sku_daily",
               "dws_tenant_daily", "dws_channel_daily")


def default_rules() -> tuple[DQRule, ...]:
    rules: list[DQRule] = []
    for table in CORE_TABLES:
        rules.extend((
            DQRule(f"{table}.freshness", table, RuleType.FRESHNESS, 86400, Severity.WARNING, "同步延迟不超过 24 小时"),
            DQRule(f"{table}.completeness", table, RuleType.COMPLETENESS, .99, Severity.CRITICAL, "分层行数覆盖率不低于 99%"),
            DQRule(f"{table}.consistency", table, RuleType.CONSISTENCY, .01, Severity.CRITICAL, "跨层金额相对差异不超过 1%"),
            DQRule(f"{table}.uniqueness", table, RuleType.UNIQUENESS, 0, Severity.CRITICAL, "主键不得重复"),
        ))
    return tuple(rules)


class QualityStore:
    """可替换的结果仓适配器；默认进程内存储使本地/测试无需数据库。"""

    def __init__(self, rules: Iterable[DQRule] | None = None) -> None:
        self.rules = tuple(rules or default_rules())
        self._results: list[QualityResult] = []

    def add_rule(self, rule: DQRule) -> None:
        self.rules = tuple(r for r in self.rules if r.rule_id != rule.rule_id) + (rule,)

    def run(self, table: str, observations: Mapping[str, Any], *, now: datetime | None = None) -> QualityResult:
        result = run_quality_checks(table, observations, self.rules, now=now)
        self._results.append(result)
        return result

    def latest(self, table: str | None = None) -> list[QualityResult]:
        latest: dict[str, QualityResult] = {}
        for result in self._results:
            latest[result.table] = result
        values = list(latest.values())
        return [r for r in values if table is None or r.table == table]

    def alerts(self, table: str | None = None) -> list[dict[str, Any]]:
        return [a for r in self.latest(table) for a in r.alerts]


quality_store = QualityStore()

