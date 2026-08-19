"""engine/rsi/sandbox_bridge.py：L-D 真实沙箱桥。域无关的最小候选源码/
测试字符串，只验证桥本身——真的起了一个执行环境、真的跑了 pytest、真的
从 JUnit XML 里读出测试计数，不存在「没跑就报 passed」的路径。

本机是 Windows：``app.runtime.sandbox_local`` 顶层 ``import resource`` 在
Windows 上直接 ``ModuleNotFoundError``，所以这里跑的是能力探测之后的
子进程降级路径（``sandbox_backend == "subprocess"``）——Linux CI 上
``SANDBOX_BACKEND`` 默认 ``local`` 会走真实沙箱后端路径，两条路径共用同一
组解析/诚实性断言，用 ``sandbox_backend in {"subprocess", "local", "docker"}``
兼容两边而不是写死其中一条。
"""
import pytest

from agent.engine.contracts import ContractError
from agent.engine.rsi.code_path import SandboxReport
from agent.engine.rsi.sandbox_bridge import (_parse_junit_summary,
                                           _probe_backend,
                                           run_pytest_in_sandbox)

_PASSING_SOURCE = (
    "def add(a, b):\n"
    "    return a + b\n"
)
_PASSING_TEST = (
    "from candidate import add\n"
    "\n"
    "def test_add_two_positive():\n"
    "    assert add(2, 3) == 5\n"
    "\n"
    "def test_add_negative():\n"
    "    assert add(-1, 1) == 0\n"
)
_FAILING_TEST = (
    "from candidate import add\n"
    "\n"
    "def test_add_is_actually_wrong():\n"
    "    assert add(2, 2) == 5\n"
)
_CRASHING_TEST = (
    "raise RuntimeError('collection blows up before any test runs')\n"
)

_RECOGNIZED_BACKENDS = {"subprocess", "local", "docker"}


async def test_passing_candidate_produces_passed_report_with_real_counts():
    report = await run_pytest_in_sandbox(
        "alpha.thing.add",
        source_files={"candidate.py": _PASSING_SOURCE},
        test_files={"test_candidate.py": _PASSING_TEST})
    assert isinstance(report, SandboxReport)
    assert report.passed is True
    assert report.tests_run == 2          # 两个测试函数，真实计数
    assert report.sandbox_backend in _RECOGNIZED_BACKENDS
    assert report.log_excerpt          # 真实证据文本非空


async def test_subprocess_fallback_uses_current_runner_interpreter(monkeypatch):
    """Fallback must use the test runner's Python, not a system ``python3``.

    This specifically exercises the no-backend path used on developer hosts;
    the normal tests above exercise the local backend path.
    """
    monkeypatch.setattr(
        "agent.engine.rsi.sandbox_bridge._probe_backend", lambda: None)
    report = await run_pytest_in_sandbox(
        "alpha.thing.add",
        source_files={"candidate.py": _PASSING_SOURCE},
        test_files={"test_candidate.py": _PASSING_TEST})
    assert report.passed is True
    assert report.tests_run == 2
    assert report.sandbox_backend == "subprocess"


async def test_failing_candidate_produces_honest_failure_not_fake_pass():
    report = await run_pytest_in_sandbox(
        "alpha.thing.add",
        source_files={"candidate.py": _PASSING_SOURCE},
        test_files={"test_candidate.py": _FAILING_TEST})
    assert report.passed is False
    assert report.tests_run == 1          # 跑了，只是没过——不是没跑
    assert "add_is_actually_wrong" in report.log_excerpt


async def test_collection_crash_reports_honest_failure_not_fake_pass():
    """连测试都没能被收集起来——pytest 自己的 JUnit XML 会把这次收集
    失败记成一条 ``errors=1`` 的 testcase（tests=1），不是「什么都没
    跑」；诚实的读法是照实转录这个计数并判 ``passed=False``（``bad>=1``），
    不是编一个 tests_run=0 掩盖「其实收集到了一条、只是它是个错误」。"""
    report = await run_pytest_in_sandbox(
        "alpha.thing.add",
        source_files={"candidate.py": _PASSING_SOURCE},
        test_files={"test_candidate.py": _CRASHING_TEST})
    assert report.passed is False
    assert report.tests_run >= 1
    assert "error" in report.log_excerpt.lower()


async def test_empty_test_files_is_refused():
    with pytest.raises(ContractError, match="at least one test file"):
        await run_pytest_in_sandbox(
            "alpha.thing.add", source_files={"candidate.py": _PASSING_SOURCE},
            test_files={})


def test_probe_backend_never_raises_on_this_machine():
    """能力探测失败必须优雅返回 None，不能把 ImportError 之类的底层异常
    甩给调用方（本机 Windows 上 sandbox_local 的 `import resource` 就会
    失败，这条测试直接验证探测函数吞得住这个）。"""
    backend = _probe_backend()  # 不应抛异常，无论返回 None 还是真实后端
    assert backend is None or hasattr(backend, "ensure")


def test_parse_junit_summary_reads_testsuites_wrapper():
    xml = (b'<?xml version="1.0"?><testsuites>'
          b'<testsuite tests="3" failures="1" errors="0"></testsuite>'
          b'</testsuites>')
    tests_run, bad = _parse_junit_summary(xml)
    assert tests_run == 3
    assert bad == 1


def test_parse_junit_summary_reads_bare_testsuite():
    xml = b'<testsuite tests="2" failures="0" errors="0"></testsuite>'
    tests_run, bad = _parse_junit_summary(xml)
    assert tests_run == 2
    assert bad == 0
