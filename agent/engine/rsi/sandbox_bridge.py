"""L-D 沙箱桥：给 ``code_path.SandboxReport`` 提供一份「真的跑过」的证词。

``engine/rsi/code_path.py`` 的模块 docstring 讲得很清楚：沙箱怎么起、怎么
跑、怎么收日志是 runtime 层的事，``code_path.py`` 自己不 import
``app.runtime`` 下任何东西，只核验调用方交上来的 ``SandboxReport`` 这份
证词本身站不站得住。本模块就是那个「接线层」——真正调用真实沙箱后端，
在里面跑一遍候选工具的单测，把结果诚实地翻译成 ``SandboxReport``，交给
``apply_tool_code_change``。

**后端能力探测（这条桥存在的直接原因）**：``app.runtime.sandbox_local``
在模块顶层 ``import resource``——这是 Unix-only 标准库模块，Windows 上
一 import 就抛 ``ModuleNotFoundError``，压根起不来（本机开发环境就是
Windows）。``sandbox_factory.get_sandbox_backend()`` 默认配置
``SANDBOX_BACKEND=local``，在 Windows 上直接调用会被这个 import 错误打断。
本桥在真正起沙箱前先探测能力：

- 探测成功（Linux CI 上是 ``sandbox_local``，若配置了 docker/k8s 则是
  对应后端）——通过 ``SandboxBackend`` 协议（``ensure``/``put_file``/
  ``exec``/``get_file``/``terminate``）把候选源码+测试写进沙箱、跑
  ``pytest --junitxml``、读回结构化的 JUnit XML 解析出真实的
  tests_run/failures，``sandbox_backend`` 字段如实记录 ``handle.backend``
  （``"local"``/``"docker"``/...）。
- 探测失败（Windows 上 import 失败，或压根没配置任何后端）——**不是**
  假装通过，是降级到「用一个独立的 pytest 子进程做隔离」：在系统临时
  目录起一个全新进程跑 ``python -m pytest``，同样解析真实的 JUnit XML。
  这依然是真实执行（真的起了一个独立进程、真的跑了 pytest、真的解析了
  它的真实退出码与测试计数），只是隔离手段从「沙箱后端」降级成「操作
  系统子进程」，``sandbox_backend`` 如实标注为 ``"subprocess"``，不冒充
  ``"local"``——报告必须诚实说明自己是哪条路径跑出来的。

**绝不允许没跑就报 passed**：后端起不来、``pytest`` 命令跑不动、
``--junitxml`` 产出的报告文件读不到或解析不出测试计数——这些异常路径
一律落到 ``SandboxReport(passed=False, tests_run=0, ...)``，把真实的
stdout/stderr 尾巴塞进 ``log_excerpt`` 供人复核，不允许吞掉异常后编一个
``passed=True``。``tests_run``/``passed`` 只可能来自对 JUnit XML 里
``tests``/``failures``/``errors`` 属性的直接读取，不靠正则啃人类可读的
摘要行去猜。

**本模块不判断改动允不允许上线**——那是 ``code_path.apply_tool_code_change``
的事，本模块只回答「这次候选源码的单测真的跑过了吗、结果是什么」。同
``code_path.py`` 的边界：不注册工具、不碰真实工具表。
"""
from __future__ import annotations

import asyncio
import shlex
import shutil
import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

from agent.engine.contracts import ContractError
from agent.engine.rsi.code_path import SandboxReport

_LOG_TAIL_CHARS = 4000


def _tail(stdout: str, stderr: str) -> str:
    """把 stdout/stderr 拼成一份不至于把提案描述撑爆的证据摘录——保留
    末尾（pytest 的失败详情/汇总行都在末尾），不是掐头去尾丢信息。"""
    combined = (stdout or "") + (("\n" + stderr) if stderr else "")
    combined = combined.strip() or "(no output)"
    return combined[-_LOG_TAIL_CHARS:]


def _parse_junit_summary(xml_bytes: bytes) -> tuple[int, int]:
    """返回 ``(tests_run, failed_or_errored)``，直接读 JUnit XML 的
    ``<testsuite>`` 属性（``tests``/``failures``/``errors``），不用正则去
    猜人类可读的摘要行——不同 pytest 版本的摘要措辞会变，属性名不会。

    根节点可能是 ``<testsuite>``（旧格式）或 ``<testsuites>`` 包一层（新
    版 pytest 默认），两种都兼容。"""
    root = ET.fromstring(xml_bytes)
    suite = root if root.tag == "testsuite" else root.find("testsuite")
    if suite is None:
        raise ValueError("junit xml missing <testsuite> element")
    tests = int(suite.get("tests", "0"))
    failures = int(suite.get("failures", "0"))
    errors = int(suite.get("errors", "0"))
    return tests, failures + errors


def _probe_backend():
    """尝试拿到一个真实沙箱后端；探测失败（比如 Windows 上
    ``sandbox_local`` 的 ``import resource`` 直接炸掉）返回 ``None``，
    不是异常——调用方据此决定要不要降级到子进程隔离。"""
    try:
        from agent.llm_runtime.sandbox_factory import get_sandbox_backend
        return get_sandbox_backend()
    except Exception:
        return None


def _python_command_for_backend(backend) -> str:
    """Return the backend-local Python command for bridge-owned pytest.

    The local development backend exposes the invoking Python executable so tests
    run with the environment that supplied pytest.  Docker/Kubernetes
    backends intentionally fall back to ``python3`` inside their image; a
    host virtualenv path must never be sent into a production container.
    """
    executable = getattr(backend, "python_executable", None)
    return shlex.quote(str(executable)) if executable else "python3"


async def _run_via_backend(
        backend, tenant_id: str, session_id: str,
        source_files: dict[str, str], test_files: dict[str, str],
        timeout: int) -> SandboxReport:
    """通过真实 ``SandboxBackend`` 协议跑一遍 pytest（Linux CI 上的
    真实路径：``sandbox_local``/``sandbox_docker``）。"""
    handle = await backend.ensure(tenant_id, session_id)
    try:
        for rel_path, content in {**source_files, **test_files}.items():
            await backend.put_file(handle, rel_path,
                                   content.encode("utf-8"))

        report_name = f"sandbox_bridge_report_{uuid.uuid4().hex[:8]}.xml"
        test_paths = " ".join(sorted(test_files))
        python_command = _python_command_for_backend(backend)
        command = (f"{python_command} -m pytest {test_paths} "
                  f"--junitxml={report_name} -q")
        exec_result = await backend.exec(handle, command, timeout=timeout)
        log_excerpt = _tail(exec_result.stdout, exec_result.stderr)

        try:
            xml_bytes = await backend.get_file(handle, report_name)
        except Exception:
            # 报告文件没产出（pytest 起都没起来、命令超时被杀等）——
            # 没有证据支持「跑过」，如实报 0 测试、不通过。
            return SandboxReport(passed=False, tests_run=0,
                                 log_excerpt=log_excerpt,
                                 sandbox_backend=handle.backend)

        try:
            tests_run, bad = _parse_junit_summary(xml_bytes)
        except Exception as exc:
            return SandboxReport(
                passed=False, tests_run=0,
                log_excerpt=f"{log_excerpt}\n(junit xml parse failed: {exc})",
                sandbox_backend=handle.backend)

        passed = (tests_run >= 1 and bad == 0
                 and exec_result.exit_code == 0)
        return SandboxReport(passed=passed, tests_run=tests_run,
                             log_excerpt=log_excerpt,
                             sandbox_backend=handle.backend)
    finally:
        await backend.terminate(handle)


async def _run_via_subprocess(
        source_files: dict[str, str], test_files: dict[str, str],
        timeout: int) -> SandboxReport:
    """降级路径：没有可用的沙箱后端（典型是本机 Windows 开发环境）时，
    起一个独立的 ``python -m pytest`` 子进程做隔离——这依然是真实执行，
    只是隔离层级从「沙箱后端」降到「操作系统子进程」，``sandbox_backend``
    如实标注为 ``"subprocess"``。"""
    tmp_root = Path(tempfile.mkdtemp(prefix="rsi-sandbox-bridge-"))
    try:
        for rel_path, content in {**source_files, **test_files}.items():
            p = tmp_root / rel_path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")

        report_path = tmp_root / "sandbox_bridge_report.xml"
        test_paths = [str(tmp_root / rel_path)
                      for rel_path in sorted(test_files)]
        cmd = [sys.executable, "-m", "pytest", *test_paths,
              f"--junitxml={report_path}", "-q"]

        try:
            proc = await asyncio.to_thread(
                subprocess.run, cmd, cwd=str(tmp_root),
                capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            out = exc.stdout or ""
            err = exc.stderr or ""
            return SandboxReport(
                passed=False, tests_run=0,
                log_excerpt=_tail(out, f"{err}\n(pytest subprocess timed "
                                       f"out after {timeout}s)"),
                sandbox_backend="subprocess")

        log_excerpt = _tail(proc.stdout, proc.stderr)
        if not report_path.exists():
            return SandboxReport(passed=False, tests_run=0,
                                 log_excerpt=log_excerpt,
                                 sandbox_backend="subprocess")

        try:
            tests_run, bad = _parse_junit_summary(report_path.read_bytes())
        except Exception as exc:
            return SandboxReport(
                passed=False, tests_run=0,
                log_excerpt=f"{log_excerpt}\n(junit xml parse failed: {exc})",
                sandbox_backend="subprocess")

        passed = tests_run >= 1 and bad == 0 and proc.returncode == 0
        return SandboxReport(passed=passed, tests_run=tests_run,
                             log_excerpt=log_excerpt,
                             sandbox_backend="subprocess")
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


async def run_pytest_in_sandbox(
        tool_name: str, *,
        source_files: dict[str, str],
        test_files: dict[str, str],
        timeout: int = 60,
        tenant_id: str = "rsi-sandbox-bridge",
        session_id: str | None = None) -> SandboxReport:
    """给一个 L-D 候选工具的源码+测试跑一遍真实 pytest，产出诚实的
    ``SandboxReport``。

    ``source_files``/``test_files``：相对路径 -> 文件内容（字符串），会被
    原样写进沙箱/临时目录的同一个根目录下——测试文件按标准 pytest 约定
    用 ``import`` 引用同目录下的候选源码（``from <module> import ...``）。

    自动按能力探测选路径：真实沙箱后端可用就用它（``sandbox_backend``
    如实记录后端类型）；不可用就降级到独立子进程（``sandbox_backend=
    "subprocess"``）。两条路径都真的执行 pytest、真的解析 JUnit XML，
    不存在「没跑就报 passed」的第三条路径。

    ``test_files`` 为空直接拒绝——沙箱执行的意义就是跑测试，零测试文件
    的调用是调用方的编程错误，不该悄悄跑出一个 tests_run=0 的报告让人
    误以为「跑过了只是没有测试」（``code_path.SandboxReport`` 构造期本就
    禁止 ``passed=True`` 搭配 ``tests_run=0``，这里在更早的地方就把这类
    误用拦下）。
    """
    if not test_files:
        raise ContractError(
            "run_pytest_in_sandbox requires at least one test file — a "
            "sandbox bridge invocation with nothing to run cannot honestly "
            "produce SandboxReport evidence")

    session_id = session_id or f"{tool_name.replace('.', '-')}-{uuid.uuid4().hex[:8]}"
    backend = _probe_backend()
    if backend is not None:
        return await _run_via_backend(
            backend, tenant_id, session_id, source_files, test_files,
            timeout)
    return await _run_via_subprocess(source_files, test_files, timeout)
