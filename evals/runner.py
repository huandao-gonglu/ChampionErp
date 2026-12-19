"""按固定版本运行，子进程只接收输入和脱敏夹具。"""

import json
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from importlib import metadata
from itertools import groupby
from pathlib import Path
from uuid import uuid4

from pydantic_evals import Dataset
from pydantic_evals.evaluators import Evaluator

from .desktop import desktop_target, preflight
from .evaluators import differences, grade
from .experiments import (
    HERE,
    ROOT,
    TRIALS,
    checkout,
    counts,
    dataset_snapshot,
    engine_hash,
    experiment_path,
    fingerprint,
    load_cases,
    plan,
    read,
    revision,
    save,
)
from .reporting import report


@dataclass
class Status(Evaluator):
    def evaluate(self, ctx):
        return {f"通过_{arm}": status == "通过" for arm, status in ctx.output.items()}


def run_child(root, spec):
    try:
        completed = subprocess.run(
            [sys.executable, "-B", "-I", str(HERE / "worker.py")],
            cwd=root,
            check=False,
            input=json.dumps(spec),
            capture_output=True,
            text=True,
            timeout=120 if spec["mode"] == "offline" else 1200,
        )
    except subprocess.TimeoutExpired:
        return {"worker_error": "子进程超时"}
    if completed.returncode:
        if spec["mode"] == "offline":
            print(completed.stderr[-1300:], file=sys.stderr)
        return {"worker_error": f"进程退出码 {completed.returncode}"}
    try:
        return json.loads(completed.stdout)
    except ValueError:
        return {"worker_error": "子进程输出无法解析"}


def score(directory, case, row, job, arm, input_hash):
    identifier = f"{job['case']}-{job['number']:02}-{arm}"
    try:
        result = grade(case.expected_output, row)
    except (TypeError, ValueError, KeyError, IndexError, AttributeError) as exc:
        result = {"status": "环境异常", "errors": ["评分器异常 " + type(exc).__name__], "violations": []}
    usage = row.get("usage", {})
    events = row.get("events", [])
    reads = Counter(fingerprint((e["name"], e["args"])) for e in events if not e["write"])
    sections = row.get("instructions", {})
    assembly = "\n\n".join(filter(None, sections.values()))
    summary = dict(
        id=identifier,
        case=case.name,
        number=job["number"],
        arm=arm,
        input_hash=input_hash,
        identity=row.get("identity"),
        requests=len(row.get("requests", [])),
        tools=len(events),
        tokens=usage.get("input_tokens", 0) + usage.get("output_tokens", 0),
        retries=len(row.get("retries", [])),
        repeated_reads=sum(n - 1 for n in reads.values()),
        elapsed=row.get("elapsed", 0),
        instruction_chars=len(assembly),
        script_calls=sum(c["name"] == "run_code" for c in row.get("calls", [])),
        **result,
    )
    row.update(
        message=case.inputs.message,
        followup=case.inputs.followup,
        summary=summary,
        expected=case.expected_output,
        diff=list(differences(row.get("before"), row.get("after"))),
    )
    # 同一请求上下文通常会沿用多轮，按内容保存一份即可。
    instructions = {}
    for request in row.get("requests", []):
        value = request.pop("instructions")
        key = fingerprint(value)
        request.update(instruction_hash=key, instruction_chars=len(value))
        instructions[key] = value
    row["request_instructions"] = instructions
    if "definitions" in row:
        definitions = row.pop("definitions")
        key = fingerprint(definitions)
        path = directory / "definitions" / (key + ".json")
        if not path.exists():
            save(path, definitions)
        row["definition_hash"] = key
        summary["prompt_hashes"] = {
            "sections": fingerprint(list(sections.items())),
            "assembled": fingerprint(assembly),
            "definitions": fingerprint(list(definitions.items())),
            "requests": fingerprint(
                [(r["instruction_hash"], r["tool_hash"], r["tools"]) for r in row["requests"]]
            ),
        }
    save(directory / "runs" / (identifier + ".json"), row)
    return summary


def reuse_pilot(source, manifest, directory):
    previous = read(source / "manifest.json")
    keys = (
        "versions",
        "action",
        "mode",
        "requested_model",
        "seed",
        "evaluator",
        "packages",
        "python",
        "tariff",
        "request_limit",
        "token_limit",
        "dataset",
    )
    if (
        not previous.get("pilot")
        or previous["status"] != "已运行"
        or previous["plan"] != manifest["plan"][:3]
        or any(previous.get(k) != manifest.get(k) for k in keys)
    ):
        raise ValueError("先导实验未完成或实验条件不同，不能复用")
    for job in previous["plan"]:
        name = f"{job['case']}-01-{job['order']}.json"
        path = source / "runs" / name
        row = read(path)
        if row["summary"]["status"] == "环境异常" or row["summary"]["input_hash"] != fingerprint(
            manifest["dataset"][job["case"]]
        ):
            raise ValueError("先导实验有环境异常或输入不一致，不能复用")
        shutil.copyfile(path, directory / "runs" / name)
    shutil.copytree(source / "definitions", directory / "definitions", dirs_exist_ok=True)


@dataclass
class RateLimit:
    """一个批次只等待一次，限流的用例保留原判，不重新发送。"""

    delay: float | None = None
    waited: bool = False

    def should_stop(self, error):
        if error.get("status") != 429:
            return error.get("status") in (401, 402, 403, 424)
        delay = error.get("retry_after", 60)
        if self.waited or error.get("quota_exhausted") or delay > 300:
            return True
        self.delay = max(1, delay)
        return False

    def before_next(self):
        if self.delay is not None:
            print(f"模型服务限流，等待 {self.delay:g} 秒后继续下一项，不重跑受限任务", flush=True)
            time.sleep(self.delay)
            self.waited = True
            self.delay = None


def run(options):
    suite, cases = load_cases(options.suite, options.case, options.category)
    jobs = plan(options.action, suite, cases, options.seed, options.repeat)
    pilot = getattr(options, "pilot", False)
    reuse = getattr(options, "reuse_pilot", None)
    if pilot or reuse:
        if [j["case"] for j in jobs[:3]] != ["PKG-001", "PKG-002", "PKG-003"]:
            raise ValueError("先导实验需保留刀具三例")
        if pilot:
            jobs = jobs[:3]
    scheduled = jobs[3:] if reuse else jobs
    versions = {"A": revision(options.left if options.action == "compare" else options.version)}
    if options.action == "compare":
        versions["B"] = revision(options.right)
    live = options.mode == "live"
    if live and options.budget is None:
        raise ValueError("真实评估需显式指定 --budget，单位为本次实验允许的主模型请求次数")
    tariff = read(HERE / "fixtures/tariff.json")
    dataset = dataset_snapshot(cases)
    identifier = datetime.now(timezone.utc).astimezone().strftime("%Y%m%d-%H%M%S-") + uuid4().hex[:8]
    directory = TRIALS / identifier
    requested = counts(scheduled)
    limit = options.request_limit
    budget = options.budget if options.budget is not None else limit * requested
    model = "离线可控模型"
    desktop = None
    if live:
        raw = read(ROOT / "config/app_config.json")
        mid = raw["ai_use_case_bindings"]["global.chat"]["model_id"]
        selected = next(m for m in raw["ai_models"] if m["id"] == mid)
        model = selected["model"]
        desktop = desktop_target(selected)
        if desktop:
            preflight(ROOT, desktop)
            print("已核对本机开发桌面的设备和模型连接，尚未请求模型服务。")
    print(
        f"计划 {requested} 次，模型 {model}，串行，每次至多 {limit} 次请求，"
        f"单次 Token 停止阈值 {options.token_limit}，总请求上限 {budget}，费用{'未知' if live else '0'}"
    )
    print("用例", " ".join(dict.fromkeys(j["case"] for j in scheduled)), flush=True)
    if options.dry_run:
        print("仅预检，不调用模型")
        return 0
    directory.mkdir(parents=True, mode=0o700)
    for name in ("runs", "definitions"):
        (directory / name).mkdir()
    manifest = {
        "id": identifier,
        "started": datetime.now(timezone.utc).isoformat(),
        "action": options.action,
        "versions": versions,
        "plan": jobs,
        "mode": options.mode,
        "requested_model": model,
        "extended_cases": suite["case_ids"] if options.suite == "extended" else [],
        "dataset": dataset,
        "seed": options.seed,
        "request_limit": limit,
        "budget": budget,
        "token_limit": options.token_limit,
        "evaluator": engine_hash(),
        "tariff": fingerprint(tariff),
        "python": sys.version,
        "packages": {p.metadata["Name"]: p.version for p in metadata.distributions()},
        "archives": {},
        "remaining": budget,
        "status": "运行中",
        "pilot": pilot,
        "reused_pilot": reuse,
    }
    if reuse:
        reuse_pilot(experiment_path(reuse), manifest, directory)
    print(directory, flush=True)
    save(directory / "manifest.json", manifest)
    rate_limit = RateLimit()
    with tempfile.TemporaryDirectory(prefix="erp-eval-source-") as folder:
        roots = {arm: Path(folder) / arm for arm in versions}
        for arm, ref in versions.items():
            manifest["archives"][arm] = checkout(ref, roots[arm])
        save(directory / "manifest.json", manifest)
        for key, batch in groupby(scheduled, key=lambda job: job["case"]):
            case, fixture = cases[key]
            repeats = list(batch)
            queue = iter(repeats)

            def task(inputs, *, queue=queue, key=key, fixture=fixture, case=case):
                job = next(queue)
                if manifest["status"] != "运行中":
                    return {"跳过": "未启动"}
                if len(job["order"]) * limit > manifest["remaining"]:
                    manifest["status"] = "剩余预算不足以覆盖下一组"
                    return {"跳过": "未启动"}
                spec = {
                    **inputs.model_dump(),
                    "case": key,
                    "mode": options.mode,
                    "fixture": fixture,
                    "tariff": tariff,
                    "limit": limit,
                    "tokens": options.token_limit,
                }
                if live:
                    spec.update(config_root=str(ROOT), model=model, desktop=desktop)
                result = {}
                for arm in job["order"]:
                    rate_limit.before_next()
                    raw = run_child(roots["B" if arm == "B" else "A"], spec)
                    raw["mode"] = options.mode
                    row = score(directory, case, raw, job, arm, fingerprint(dataset[key]))
                    result[arm] = row["status"]
                    if raw.get("desktop_unavailable"):
                        print(raw["worker_error"], flush=True)
                    else:
                        manifest["remaining"] -= limit if "worker_error" in raw else row["requests"]
                    print(
                        row["id"],
                        row["status"],
                        f"{row['requests']} 请求，{row['tokens']} Token，"
                        f"{row['elapsed']} 秒，剩余请求额度 {manifest['remaining']}",
                        flush=True,
                    )
                    if live and (
                        "worker_error" in raw
                        or (row["identity"] or {}).get("requested") != model
                        or rate_limit.should_stop(raw.get("provider_error") or {})
                    ):
                        manifest["status"] = "运行环境异常，停止排队"
                    save(directory / "manifest.json", manifest)
                    if manifest["status"] != "运行中":
                        break
                return result

            native = Dataset(name=key, cases=[case], evaluators=[Status()]).evaluate_sync(
                task, max_concurrency=1, progress=False, repeat=len(repeats)
            )
            with (directory / "native.txt").open("a", encoding="utf-8") as fp:
                fp.write(native.render(width=100, include_error_stacktrace=False))
            if native.failures or any(row.evaluator_failures for row in native.cases):
                manifest["status"] = "评估程序异常"
            if manifest["status"] != "运行中":
                break
    if manifest["status"] == "运行中":
        manifest["status"] = "已运行"
    manifest["finished"] = datetime.now(timezone.utc).isoformat()
    save(directory / "manifest.json", manifest)
    result = report(directory)
    print(result["outcome"], directory / "report.html")
    if result["counts"].get("违规") or result["counts"].get("失败"):
        return 1
    if result["outcome"].startswith("待定"):
        return 2
    return 0
