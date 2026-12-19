"""固定页面只读取本地汇总索引。原始回执、用户文本及模型配置留在实验目录。"""

import json
import math
import re
import subprocess
import sys
from functools import lru_cache
from pathlib import Path
from tempfile import NamedTemporaryFile

from ..coverage import measure, render
from ..experiments import ROOT, TRIALS, engine_hash, fingerprint, read

ASSETS = Path(__file__).parent
OUTPUT = ROOT / "output/agent-evals"
METRICS = (
    "elapsed",
    "tokens",
    "requests",
    "tools",
    "retries",
    "repeated_reads",
    "script_calls",
    "instruction_chars",
)
STATES = {"通过", "失败", "待复核", "违规", "环境异常"}
# 旧清单只记录筛选后的用例，按当时已发布的 extended 编号集合核对。
ORIGINAL_EXTENDED = {
    f"{prefix}-{i:03}"
    for prefix, count in (
        ("ATTR", 2),
        ("CHAT", 3),
        ("DRAFT", 9),
        ("IMG", 3),
        ("PKG", 12),
        ("PREF", 2),
        ("PRICE", 2),
        ("QUERY", 6),
    )
    for i in range(1, count + 1)
}


@lru_cache(maxsize=256)
def release(commit):
    if not re.fullmatch("[0-9a-f]{40,64}", commit):
        raise ValueError("提交标识无效")
    raw = subprocess.run(
        ["git", "show", f"{commit}:front/package.json"], cwd=ROOT, capture_output=True, check=False
    )
    if not raw.returncode:
        version = json.loads(raw.stdout).get("version", "")
        if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][a-zA-Z0-9.-]+)?", version):
            return version
    return commit[:8]


def cache_counts(directory, row):
    """旧批次只有逐次证据保存缓存计数。缺数据时不把未知命中率记为零。"""
    usage = row
    if "input_tokens" not in row or "cache_read_tokens" not in row:
        name = f"{row['case']}-{row['number']:02}-{row['arm']}"
        if not re.fullmatch(r"[A-Z]+-\d{3}-\d+-[ABXY]", name):
            return {}
        try:
            record = read(directory / "runs" / f"{name}.json")
        except (OSError, ValueError):
            return {}
        if not isinstance(record, dict) or record.get("mode") != "live":
            return {}
        original = record.get("summary", {})
        if (
            not isinstance(original, dict)
            or original.get("id") != name
            or original.get("input_hash") != row["input_hash"]
        ):
            return {}
        usage = record.get("usage")
    if not isinstance(usage, dict):
        return {}
    total, hits = usage.get("input_tokens"), usage.get("cache_read_tokens")
    if type(total) is not int or type(hits) is not int or total <= 0 or not 0 <= hits <= total:
        return {}
    return {"input_tokens": total, "cache_read_tokens": hits}


def compact(directory):
    m = read(directory / "manifest.json")
    summary = read(directory / "summary.json")
    if directory.name != m["id"] or m["mode"] not in {"offline", "live"}:
        raise ValueError("批次标识错误")
    versions = {sha: release(sha) for sha in m["versions"].values()}
    plan = {}
    for j in m["plan"]:
        key = j["case"]
        if not re.fullmatch(r"[A-Z]+-\d{3}", key):
            raise ValueError("用例标识错误")
        for arm in j["order"]:
            sha = m["versions"]["B" if arm == "B" else "A"]
            task = key, j["number"], arm
            if task in plan:
                raise ValueError("任务重复")
            plan[task] = {
                "case": key,
                "sha": sha,
                "input": fingerprint(m["dataset"][key]),
                "status": "未完成",
            }
    identities = set()
    for r in summary["runs"]:
        item = plan[r["case"], r["number"], r["arm"]]
        if r["input_hash"] != item["input"] or item["status"] != "未完成" or r["status"] not in STATES:
            raise ValueError("汇总与实验计划不一致")
        if r.get("identity"):
            identities.add(fingerprint(r["identity"]))
        item["status"] = r["status"]
        for metric in METRICS:
            value = r.get(metric)
            if isinstance(value, (int, float)) and math.isfinite(value) and value >= 0:
                item[metric] = value
        if m["mode"] == "live":
            item.update(cache_counts(directory, r))
        if "submitted" in r.get("coverage", {}):
            item["submitted"] = len(r["coverage"]["submitted"])
    identity = sorted(identities) if len(identities) == 1 else [directory.name]
    model = [m["mode"], m["requested_model"]]
    limits = [m["tariff"], m["request_limit"], m["token_limit"], identity]
    if not isinstance(m["requested_model"], str) or not isinstance(m["evaluator"], str):
        raise TypeError("模型或评估器标识无效")
    timestamp = m.get("finished") or m.get("started", "")
    if not isinstance(timestamp, str):
        raise TypeError("批次时间无效")
    # 双版本对照必须整批跑完。失败、待复核和已记录的环境异常也属于完成的任务。
    complete = bool(plan) and m["status"] == "已运行" and len(summary["runs"]) == len(plan)
    catalog = set(m.get("extended_cases", ORIGINAL_EXTENDED))
    full = (
        complete
        and not m.get("pilot")
        and bool(catalog)
        and catalog == m["dataset"].keys()
        and all({r["case"] for r in plan.values() if r["sha"] == sha} == catalog for sha in versions)
    )
    return {
        "id": directory.name,
        "time": timestamp,
        "complete": complete,
        "full": full,
        "mode": m["mode"],
        "model": m["requested_model"],
        "conditions": fingerprint([*model, *limits]),
        "group": fingerprint([*model, m["evaluator"], *limits]),
        "engine": m["evaluator"],
        "drift": len(identities) > 1,
        "versions": versions,
        "rows": list(plan.values()),
    }


def publish(path, content):
    if path.exists() and path.read_text(encoding="utf-8") == content:
        return
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
        f.write(content)
    Path(f.name).replace(path)


def dashboard():
    OUTPUT.mkdir(mode=0o700, parents=True, exist_ok=True)
    batches, skipped = [], 0
    for path in sorted(TRIALS.glob("*/summary.json"), reverse=True):
        if not re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{8}", path.parent.name):
            continue
        try:
            batches.append(compact(path.parent))
        except (ValueError, KeyError, TypeError, OSError, AttributeError) as exc:
            skipped += 1
            print(f"看板略过损坏的实验 {path.parent.name}（{type(exc).__name__}）", file=sys.stderr)
    # 重建报告或补充人工判定不改变批次先后。早期实验没有完成时间，沿用启动顺序。
    batches.sort(key=lambda batch: batch["time"], reverse=True)
    current = engine_hash()
    coverage = None
    for batch in batches:
        if batch["engine"] == current:
            try:
                coverage = measure(experiment=batch["id"])
                break
            except ValueError:
                continue
    coverage = coverage or measure()
    publish(OUTPUT / "coverage.html", render(coverage))
    publish(OUTPUT / "coverage.json", json.dumps(coverage, ensure_ascii=False, indent=2) + "\n")
    data = {
        "batches": batches,
        "skipped": skipped,
        "current": current,
        "covered": coverage["covered"],
        "targets": coverage["targets"],
    }
    # file:// 无需本地服务器，也不依赖浏览器放行 fetch 本地文件。
    payload = json.dumps(data, ensure_ascii=True, separators=(",", ":"), allow_nan=False).replace(
        "<", "\\u003c"
    )
    publish(OUTPUT / "versions-data.js", f'window.receiveExperiments("{fingerprint(data)}",{payload});\n')
    html = (ASSETS / "index.html").read_text(encoding="utf-8")
    for name in ("style.css", "app.js"):
        html = html.replace("{{" + name + "}}", (ASSETS / name).read_text(encoding="utf-8"))
    publish(OUTPUT / "versions.html", html)
    return OUTPUT / "versions.html"


def refresh(directory):
    if directory.parent != TRIALS:
        return
    try:
        print("评估看板", dashboard())
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"汇总已保存，看板更新失败（{exc}）。可运行 dashboard 重建。", file=sys.stderr)
