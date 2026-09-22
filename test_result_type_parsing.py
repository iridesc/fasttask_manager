"""result_type 三态解析与 fail-fast 行为的离线单测（不需要服务端）。

覆盖：
  1. json / text：直接返回 result 内容
  2. s3：按引用格式取下载地址并交给 download_result
  3. 旧版服务端（无 result_type）：打印 warning 并按内联处理
  4. 未知 result_type、result 格式不符、响应不是 dict、引用缺 url：直接报错
  5. create_and_wait_result 遇到 REVOKED：抛出异常（不再无限等待）
  6. check 默认行为：始终返回完整响应，成功且外置时回填 result

用法：
    python test_result_type_parsing.py
"""

import asyncio
import inspect
import logging

from fasttask_manager import Manager
from fasttask_manager.async_manager import AsyncManager
from fasttask_manager.base_manager import BaseManager

failures = []


def check(name, cond, detail=""):
    print(f"  {'✅' if cond else '❌'} {name}{'' if cond else f'  -> {detail}'}")
    if not cond:
        failures.append(name)


def section(title):
    print(f"\n{'=' * 62}\n{title}\n{'=' * 62}")


class _FakeManager(BaseManager):
    """只测解析逻辑：不联网，把下载请求记下来。"""

    def __init__(self):
        super().__init__(host="127.0.0.1", port=1, logger=logging.getLogger("selftest"))
        self.downloaded = []

    def download_result(self, resp_or_url, local_path=None, **kwargs):
        self.downloaded.append(resp_or_url)
        return {"downloaded": resp_or_url}

    def _req(self, *args, **kwargs):  # pragma: no cover - 抽象方法占位
        raise NotImplementedError

    def _wait(self, seconds):  # pragma: no cover
        pass


def expect_error(name, fn, exc, keyword):
    try:
        fn()
    except exc as error:
        check(f"{name} → {exc.__name__}", keyword in str(error), str(error))
    except Exception as error:  # noqa: BLE001
        check(name, False, f"抛出了 {type(error).__name__}: {error}")
    else:
        check(name, False, "未报错")


REFERENCE = {
    "size_bytes": 10,
    "sha256": "abc",
    "url": "/fasttask-results/20260101/a.json?sig=1",
    "expires_at": "2026-01-02T00:00:00Z",
}

m = _FakeManager()

section("1. json / text 直接返回 result 内容")
check(
    "json 返回 result 本体",
    m.resolve_result({"result_type": "json", "result": {"a": 1}}) == {"a": 1},
)
check(
    "text 返回文本",
    m.resolve_result({"result_type": "text", "result": "boom"}) == "boom",
)

section("2. s3：按引用取下载地址并下载")
check(
    "s3 自动下载并返回解析结果",
    m.resolve_result({"result_type": "s3", "result": REFERENCE})
    == {"downloaded": REFERENCE["url"]},
)
check("传给下载的是 url 字段", m.downloaded[-1] == REFERENCE["url"], m.downloaded[-1])
check(
    "extract_result_reference 返回引用对象",
    BaseManager.extract_result_reference({"result_type": "s3", "result": REFERENCE})
    == REFERENCE,
)

section("3. 旧版服务端（无 result_type）：warning + 按内联处理")
records = []


class _Collect(logging.Handler):
    def emit(self, record):
        records.append(record)


m.logger.addHandler(_Collect())
check(
    "缺 result_type 时返回 result 本体",
    m.resolve_result({"result": {"b": 2}}) == {"b": 2},
)
check(
    "extract_result_reference 返回 None",
    BaseManager.extract_result_reference({"result": {"b": 2}}) is None,
)
check(
    "打印了 warning 提示升级",
    any(
        r.levelno == logging.WARNING and "result_type" in r.getMessage()
        for r in records
    ),
    [r.getMessage() for r in records],
)

section("4. 不符合预期一律直接报错")
expect_error(
    "未知 result_type",
    lambda: m.resolve_result({"result_type": "binary", "result": "x"}),
    ValueError,
    "未知的 result_type",
)
expect_error(
    "响应不是 dict",
    lambda: m.resolve_result(["not-a-dict"]),
    TypeError,
    "必须是 dict",
)
expect_error(
    "s3 但 result 不是引用对象",
    lambda: m.resolve_result({"result_type": "s3", "result": "oops"}),
    ValueError,
    "不是引用对象",
)
expect_error(
    "s3 但缺 result 字段",
    lambda: m.resolve_result({"result_type": "s3"}),
    ValueError,
    "没有 result 字段",
)
expect_error(
    "s3 引用缺 url",
    lambda: m._extract_result_url(
        {"result_type": "s3", "result": {"size_bytes": 1, "sha256": "s"}}
    ),
    ValueError,
    "没有下载地址",
)
expect_error(
    "非 s3 响应取下载地址",
    lambda: m._extract_result_url({"result_type": "json", "result": 1}),
    ValueError,
    "没有可下载的外置结果",
)

section("5. create_and_wait_result：REVOKED 直接抛错")


class _RevokedManager(Manager):
    """任务被撤销：应立刻报错，而不是无限轮询。"""

    def __init__(self):
        super().__init__(
            host="127.0.0.1", port=1, logger=logging.getLogger("selftest-sync")
        )

    def create_task(self, task_name, params, **kwargs):
        return {"id": "revoked-1"}

    def check(self, task_name, result_id, **kwargs):
        return {"state": "REVOKED", "result": "revoked by user"}


class _AsyncRevokedManager(AsyncManager):
    def __init__(self):
        super().__init__(
            host="127.0.0.1", port=1, logger=logging.getLogger("selftest-async")
        )

    async def create_task(self, task_name, params, **kwargs):
        return {"id": "revoked-1"}

    async def check(self, task_name, result_id, **kwargs):
        return {"state": "REVOKED", "result": "revoked by user"}


expect_error(
    "同步版遇到 REVOKED",
    lambda: _RevokedManager().create_and_wait_result("demo", {}),
    Exception,
    "revoked",
)


def _run_async_revoked():
    async def case():
        await _AsyncRevokedManager().create_and_wait_result("demo", {})

    try:
        asyncio.run(case())
    except Exception as error:  # noqa: BLE001
        return str(error)
    return None


_async_error = _run_async_revoked()
check(
    "异步版遇到 REVOKED",
    _async_error is not None and "revoked" in _async_error,
    _async_error,
)

section("6. check 默认行为（resolve_result=True，回填 result）")


class _StubCheckManager(Manager):
    """注入 check 响应，验证 check 的默认解析行为（不联网）。"""

    def __init__(self):
        super().__init__(
            host="127.0.0.1", port=1, logger=logging.getLogger("stub-check")
        )
        self.next_resp = None

    def _req(self, path, data=None, method="p", **kwargs):
        return self.next_resp

    def download_result(self, resp_or_url, local_path=None, **kwargs):
        return {"downloaded": "real"}


stub = _StubCheckManager()

stub.next_resp = {
    "result_id": "r1",
    "state": "PENDING",
    "result_type": "text",
    "result": "None",
}
pending = stub.check("demo", "r1")
check(
    "PENDING 时原样返回完整响应（state 可用）",
    pending["state"] == "PENDING" and pending["result"] == "None",
    pending,
)

stub.next_resp = {
    "result_id": "r1",
    "state": "SUCCESS",
    "result_type": "s3",
    "result": REFERENCE,
}
success = stub.check("demo", "r1")
check(
    "SUCCESS + 外置：result 回填为真实结果",
    success["result"] == {"downloaded": "real"},
    success,
)
check("state 保留", success["state"] == "SUCCESS", success)
check("result_type 回填为 json", success["result_type"] == "json", success)
check("原响应对象未被就地修改", stub.next_resp["result"] is REFERENCE, stub.next_resp)

stub.next_resp = {
    "result_id": "r1",
    "state": "SUCCESS",
    "result_type": "s3",
    "result": REFERENCE,
}
raw = stub.check("demo", "r1", resolve_result=False)
check("resolve_result=False 时保留引用", raw["result"] is REFERENCE, raw)

stub.next_resp = {
    "result_id": "r1",
    "state": "SUCCESS",
    "result_type": "json",
    "result": {"a": 1},
}
inline = stub.check("demo", "r1")
check(
    "内联结果原样返回",
    inline["result"] == {"a": 1} and inline["result_type"] == "json",
    inline,
)

check(
    "check 默认 resolve_result=True",
    inspect.signature(Manager.check).parameters["resolve_result"].default is True,
)
check(
    "create_and_wait_result 默认 resolve_result=True",
    inspect.signature(Manager.create_and_wait_result)
    .parameters["resolve_result"]
    .default
    is True,
)
check(
    "AsyncManager.check 默认 resolve_result=True",
    inspect.signature(AsyncManager.check).parameters["resolve_result"].default is True,
)

print(f"\n{'=' * 62}")
if failures:
    print(f"❌ 失败 {len(failures)} 项：{failures}")
    raise SystemExit(1)
print("result_type 解析与 fail-fast 行为全部通过 ✅")
print("=" * 62)
