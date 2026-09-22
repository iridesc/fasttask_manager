"""验证 fasttask_manager 对「任务结果外置到对象存储」的适配。

依赖一个已运行的 FastTask 服务。若服务端启用了结果外置
（RESULT_TYPE=S3/AUTO 且 RESULT_AUTO_TO_S3_SIZE 设得较小），
脚本会完整验证自动下载路径；否则只验证内联路径并给出提示。

验证的默认行为（resolve_result 默认 True）：``check`` 始终返回完整响应，
任务成功且结果外置时 ``result`` 会被替换成下载并解析后的真实结果。

用法：
    export FASTTASK_HOST=127.0.0.1
    export FASTTASK_PORT=19800
    export FASTTASK_PROTOCOL=http
    export FASTTASK_TASK=get_circle_area
    export FASTTASK_PARAMS='{"r": 2}'
    export FASTTASK_AUTH_USER=admin          # 可选
    export FASTTASK_AUTH_PASSWD=passwd       # 可选
    python test_object_storage_result.py
"""

import asyncio
import json
import os
import sys
import time

from fasttask_manager import Manager
from fasttask_manager import AsyncManager

HOST = os.environ.get("FASTTASK_HOST", "127.0.0.1")
PORT = int(os.environ.get("FASTTASK_PORT", "9001"))
PROTOCOL = os.environ.get("FASTTASK_PROTOCOL", "https")
TASK = os.environ.get("FASTTASK_TASK", "get_circle_area")
PARAMS = json.loads(os.environ.get("FASTTASK_PARAMS", '{"r": 2}'))
CHECK_GAP = int(os.environ.get("FASTTASK_CHECK_GAP", "1"))
LOCAL_FILE = "/tmp/fasttask_manager_result_selftest.json"

failures = []


def section(title):
    print(f"\n{'=' * 62}\n{title}\n{'=' * 62}")


def check(name, cond, detail=""):
    print(f"  {'✅' if cond else '❌'} {name}{'' if cond else f'  -> {detail}'}")
    if not cond:
        failures.append(name)


def manager_kwargs():
    return {
        "protocol": PROTOCOL,
        "port": PORT,
        "auth_user": os.environ.get("FASTTASK_AUTH_USER", ""),
        "auth_passwd": os.environ.get("FASTTASK_AUTH_PASSWD", ""),
        "verify_ssl": os.environ.get("FASTTASK_VERIFY_SSL", "False") == "True",
        "simple_error_log": False,
        "log_prefix": "selftest:",
    }


def looks_like_reference(value):
    """外置结果的引用对象形如 {size_bytes, sha256, url, expires_at}。"""
    return (
        isinstance(value, dict)
        and "url" in value
        and "sha256" in value
        and "expires_at" in value
    )


def wait_success(manager, result_id, timeout=60, resolve_result=False):
    """轮询到任务结束，默认返回未解析的原始响应（便于观察 result_type）。"""
    deadline = time.time() + timeout
    latest = None
    while time.time() < deadline:
        latest = manager.check(TASK, result_id, resolve_result=resolve_result)
        if latest["state"] in ("SUCCESS", "FAILURE", "REVOKED"):
            return latest
        time.sleep(CHECK_GAP)
    raise AssertionError(f"任务超时: {latest}")


# --------------------------------------------------------------------------- #
section("同步 Manager")
m = Manager(HOST, **manager_kwargs())
print(f"  目标: {PROTOCOL}://{HOST}:{PORT}  task={TASK} params={PARAMS}")

section("1. check 原始响应包含 result_type")
created = m.create_task(TASK, PARAMS)
check("create_task 返回 id", bool(created.get("id")), created)
result_id = created["id"]
immediate = m.check(TASK, result_id)
check(
    "任务未结束时 check 仍返回完整响应",
    isinstance(immediate, dict) and "state" in immediate,
    immediate,
)
resp = wait_success(m, result_id)
check("响应包含 result_type 字段", "result_type" in resp, sorted(resp))
check("state=SUCCESS", resp["state"] == "SUCCESS", resp)
offloaded = resp["result_type"] == "s3"
print(f"  result_type = {resp['result_type']}"
      f"{'（结果已外置，将验证自动下载）' if offloaded else '（结果内联）'}")

if offloaded:
    reference = resp["result"]
    check("引用包含预签名 url", bool(reference.get("url")), reference)
    check(
        "引用只含四个字段（size_bytes / sha256 / url / expires_at）",
        set(reference) == {"size_bytes", "sha256", "url", "expires_at"},
        sorted(reference),
    )

    section("2. check 默认自动下载并回填 result（仍是完整响应）")
    default_resp = m.check(TASK, result_id)
    check(
        "仍是完整响应（state 可用于判断）",
        default_resp.get("state") == "SUCCESS",
        default_resp,
    )
    check(
        "result 已是真实结果而非引用",
        not looks_like_reference(default_resp["result"]),
        default_resp["result"],
    )
    check(
        "result_type 已回填为 json",
        default_resp["result_type"] == "json",
        default_resp["result_type"],
    )
    check(
        "result_id 等字段保持",
        default_resp.get("result_id") == resp.get("result_id"),
        default_resp,
    )
    check(
        "与显式 resolve_result=True 一致",
        m.check(TASK, result_id, resolve_result=True)["result"]
        == default_resp["result"],
    )
    raw_resp = m.check(TASK, result_id, resolve_result=False)
    check(
        "resolve_result=False 时保留引用",
        looks_like_reference(raw_resp["result"]),
        raw_resp["result"],
    )
    resolved = default_resp["result"]

    section("3. download_result 显式下载")
    downloaded = m.download_result(resp)
    check("传响应可下载并解析", downloaded == resolved, downloaded)
    check("传预签名 URL 也可下载", m.download_result(reference["url"]) == resolved)

    if os.path.exists(LOCAL_FILE):
        os.remove(LOCAL_FILE)
    local_path = m.download_result(resp, local_path=LOCAL_FILE)
    check("落盘返回文件路径", local_path == LOCAL_FILE, local_path)
    check("文件存在", os.path.exists(LOCAL_FILE))
    with open(LOCAL_FILE) as handle:
        check("文件内容可解析且一致", json.load(handle) == resolved)
    os.remove(LOCAL_FILE)

    section("4. create_and_wait_result 自动解析（默认行为）")
    waited = m.create_and_wait_result(TASK, PARAMS, check_gap=CHECK_GAP)
    check("返回真实结果而非引用", not looks_like_reference(waited), waited)
    check("与显式下载结果一致", waited == resolved, waited)

    section("5. resolve_result=False 时保留原始行为")
    raw_waited = m.create_and_wait_result(
        TASK, PARAMS, check_gap=CHECK_GAP, resolve_result=False
    )
    check("返回引用对象（兼容旧行为）", looks_like_reference(raw_waited), raw_waited)
else:
    print("\n  ⚠️  当前服务未启用结果外置，跳过 s3 相关用例。")
    print("     如需完整验证，请在服务端设置 RESULT_TYPE=AUTO 且")
    print("     RESULT_AUTO_TO_S3_SIZE=1 后重跑本脚本。")

# --------------------------------------------------------------------------- #
section("6. run：同步执行的返回同样遵循外置规则")
run_resp = m.run(TASK, PARAMS)
print(f"  state={run_resp['state']} result_type={run_resp.get('result_type')}")
check("state=SUCCESS", run_resp["state"] == "SUCCESS", run_resp)
if run_resp.get("result_type") == "s3":
    # 服务端在 AUTO 模式下结果超过阈值时，同步执行同样会外置并返回引用
    resolved_run = m.resolve_result(run_resp)
    check(
        "外置时能取到真实结果",
        not looks_like_reference(resolved_run),
        resolved_run,
    )
else:
    check(
        "内联时直接返回真实结果",
        not looks_like_reference(run_resp["result"]),
        run_resp["result"],
    )

# --------------------------------------------------------------------------- #
section("7. 异步 AsyncManager")


async def async_suite():
    am = AsyncManager(HOST, **manager_kwargs())
    created = await am.create_task(TASK, PARAMS)
    check("create_task 返回 id", bool(created.get("id")), created)
    result_id = created["id"]

    deadline = time.time() + 60
    resp = None
    while time.time() < deadline:
        # 用 resolve_result=False 观察服务端原始形态
        resp = await am.check(TASK, result_id, resolve_result=False)
        if resp["state"] in ("SUCCESS", "FAILURE", "REVOKED"):
            break
        await asyncio.sleep(CHECK_GAP)
    check("state=SUCCESS", resp and resp["state"] == "SUCCESS", resp)

    if not (resp and resp["result_type"] == "s3"):
        check("异步内联结果解析", not looks_like_reference(resp["result"]), resp["result"])
        return

    default_resp = await am.check(TASK, result_id)
    check(
        "异步默认回填 result（仍是完整响应）",
        default_resp.get("state") == "SUCCESS",
        default_resp,
    )
    check(
        "异步 result 已是真实结果",
        not looks_like_reference(default_resp["result"]),
        default_resp["result"],
    )
    check(
        "与同步结果一致", default_resp["result"] == m.check(TASK, result_id)["result"]
    )

    if os.path.exists(LOCAL_FILE):
        os.remove(LOCAL_FILE)
    local_path = await am.download_result(resp, local_path=LOCAL_FILE)
    check("异步落盘返回文件路径", local_path == LOCAL_FILE, local_path)
    check("异步落盘文件存在", os.path.exists(LOCAL_FILE))
    os.remove(LOCAL_FILE)

    waited = await am.create_and_wait_result(TASK, PARAMS, check_gap=CHECK_GAP)
    check("异步 create_and_wait_result 返回真实结果", not looks_like_reference(waited), waited)


asyncio.run(async_suite())

# --------------------------------------------------------------------------- #
print(f"\n{'=' * 62}")
if failures:
    print(f"❌ 失败 {len(failures)} 项：{failures}")
    print("=" * 62)
    sys.exit(1)
print("fasttask_manager 结果外置适配验收全部通过 ✅")
print("=" * 62)
