"""py3.7 兼容性门禁：检查客户端代码是否用了 Python 3.8+ 才有的语法 / API。

背景：不少部署环境仍是 Python 3.7（例如 EISA backend 的基础镜像是
python:3.7.16-slim）。一旦用上 3.8+ 语法，`import fasttask_manager` 会在
解析阶段直接 SyntaxError —— 例如 f-string 的调试说明符 `f"{resp=}"`：

    File "fasttask_manager/manager.py", line 277
      File "<fstring>", line 1
        (resp=)
    SyntaxError: invalid syntax

这类问题在本地高版本 Python 上完全看不出来，必须在发布前专门拦一道。

用法：
    python test_py37_compat.py
"""

import ast
import pathlib
import re
import sys

PACKAGE = pathlib.Path(__file__).parent / "fasttask_manager"

PATTERNS = [
    (re.compile(r"""f["'][^"']*\{[^{}]*=\}"""), "f-string 调试说明符 {x=}（Python 3.8+）"),
    (re.compile(r":=(?!=)"), "海象运算符 :=（Python 3.8+）"),
    (
        re.compile(r"\bimportlib\.metadata\b"),
        "importlib.metadata（Python 3.8+，3.7 要用 importlib_metadata）",
    ),
    (re.compile(r":\s*(list|dict|tuple|set)\["), "内置泛型标注 list[...]（Python 3.9+）"),
    (
        re.compile(r"from functools import cached_property"),
        "functools.cached_property（Python 3.8+）",
    ),
    (re.compile(r"^\s*def \w+\([^)]*,\s*/\s*[,)]"), "仅位置参数 /（Python 3.8+）"),
]


def main():
    files = sorted(PACKAGE.rglob("*.py"))
    problems = []

    for path in files:
        source = path.read_text(encoding="utf-8")
        rel = path.relative_to(PACKAGE.parent)

        # 1) 按 3.7 语法解析（能兜住大部分语法层面的新特性）
        try:
            ast.parse(source, feature_version=(3, 7))
        except SyntaxError as error:
            problems.append((rel, error.lineno, f"Python 3.7 无法解析：{error.msg}"))

        # 2) 逐行扫正则（f-string 内部语法不受 feature_version 约束，必须单独查）
        for lineno, line in enumerate(source.splitlines(), 1):
            for pattern, desc in PATTERNS:
                if pattern.search(line):
                    problems.append((rel, lineno, f"{desc}：{line.strip()[:70]}"))

    print(f"扫描 {len(files)} 个文件")
    if problems:
        print(f"❌ 发现 {len(problems)} 处 py3.7 不兼容：")
        for rel, lineno, msg in problems:
            print(f"  {rel}:{lineno}  {msg}")
        return 1

    print("✅ 未发现 Python 3.8+ 语法 / API，兼容 Python 3.7")
    return 0


if __name__ == "__main__":
    sys.exit(main())
