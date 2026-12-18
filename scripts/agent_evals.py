"""主对话评估入口，默认不调用付费模型。"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from evals.capture import capture
from evals.coverage import write_coverage
from evals.dashboard import dashboard
from evals.experiments import (
    ROOT,
    TRIALS,
    counts,
    experiment_path,
    load_cases,
    plan,
    save,
)
from evals.reporting import report
from evals.runner import run


def positive(value):
    if int(value) < 1:
        raise argparse.ArgumentTypeError("必须为正整数")
    return int(value)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    extract = actions.add_parser("capture", help="从历史提取一份待复核的脱敏草稿")
    extract.add_argument("--conversation", required=True)
    extract.add_argument("--turn", type=positive, required=True)
    rebuild = actions.add_parser("report", help="从本地证据重建报告")
    rebuild.add_argument("--experiment", required=True)
    actions.add_parser("dashboard", help="同步本地实验索引，打开固定看板无需访问 API")
    coverage = actions.add_parser("coverage", help="生成场景覆盖图表，可关联当前评估器的一次实验")
    coverage.add_argument("--suite", default="extended")
    coverage.add_argument("--experiment", help="实验 ID")
    for name in ("validate", "run", "baseline", "compare"):
        cmd = actions.add_parser(name)
        cmd.add_argument("--suite", default="core")
        cmd.add_argument("--case", action="append", default=[])
        cmd.add_argument("--category", help="用例编号前缀，如 PKG")
        if name == "validate":
            continue
        if name == "baseline":
            selection = cmd.add_mutually_exclusive_group()
            selection.add_argument("--pilot", action="store_true", help="只跑基准首批刀具三例")
            selection.add_argument("--reuse-pilot", help="复用同一条件下的先导实验 ID")
        if name == "compare":
            cmd.add_argument("--left", default="A")
            cmd.add_argument("--right", required=True)
        else:
            cmd.add_argument("--version", default="A", help="A 为重构前代码，其他值使用 Git 提交")
        cmd.add_argument("--mode", choices=("offline", "live"), default="offline")
        cmd.add_argument("--budget", type=positive, help="总主模型请求限额")
        cmd.add_argument("--request-limit", type=positive, default=12)
        cmd.add_argument("--token-limit", type=positive, default=400000)
        cmd.add_argument("--repeat", type=positive)
        cmd.add_argument("--seed", type=int, default=42)
        cmd.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.action == "capture":
        from uuid import uuid4

        data = capture(ROOT / "erp.sqlite3", args.conversation, args.turn)
        TRIALS.mkdir(parents=True, exist_ok=True)
        path = TRIALS / f"capture-{uuid4().hex}.json"
        save(path, data)
        print("待人工复核", path)
    elif args.action == "report":
        directory = experiment_path(args.experiment)
        print(report(directory)["outcome"], directory / "report.html")
    elif args.action == "dashboard":
        print(dashboard())
    elif args.action == "coverage":
        write_coverage(args.suite, args.experiment)
    elif args.action == "validate":
        suite, cases = load_cases(args.suite, args.case, args.category)
        print(
            f"通过 {len(cases)} 个用例，基准 {counts(plan('baseline', suite, cases, 42))} 次，"
            f"对照 {counts(plan('compare', suite, cases, 42))} 次"
        )
    else:
        return run(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (FileNotFoundError, ValueError) as error:
        sys.exit(str(error))
