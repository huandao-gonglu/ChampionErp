"""按已登记的风险点统计用例覆盖，可关联单次实验，不混用不同版本的证据。"""

from collections import Counter, defaultdict
from html import escape

import yaml

from .experiments import (
    HERE,
    ROOT,
    dataset_snapshot,
    engine_hash,
    experiment_path,
    fingerprint,
    load_cases,
    read,
    save,
)


def matrix_rows(matrix, catalog, selected):
    rows, seen = [], set()
    for group, targets in matrix.items():
        for target, ids in targets.items():
            if not isinstance(ids, list) or len(set(ids)) != len(ids) or set(ids) - catalog.keys():
                raise ValueError(f"场景 {group} / {target} 的用例编号重复或未登记")
            seen.update(ids)
            rows.append({"group": group, "target": target, "cases": [key for key in ids if key in selected]})
    if missing := catalog.keys() - seen:
        raise ValueError("缺少场景映射 " + "、".join(sorted(missing)))
    return rows


def evidence(directory, catalog):
    manifest = read(directory / "manifest.json")
    summary = read(directory / "summary.json")
    dataset = dataset_snapshot(catalog)
    if (
        manifest["evaluator"] != engine_hash()
        or manifest["tariff"] != fingerprint(read(HERE / "fixtures/tariff.json"))
        or any(dataset.get(k) != v for k, v in manifest["dataset"].items())
    ):
        raise ValueError("评估器、费率或用例已变化，旧实验不能标记当前覆盖")
    scheduled = {(j["case"], j["number"], a) for j in manifest["plan"] for a in j["order"]}
    if len(scheduled) != sum(len(j["order"]) for j in manifest["plan"]):
        raise ValueError("计划中存在重复任务")
    planned = Counter(key for key, _, _ in scheduled)
    results = defaultdict(Counter)
    for row in summary["runs"]:
        key = row["case"]
        task = (key, row["number"], row["arm"])
        if (
            task not in scheduled
            or key not in manifest["dataset"]
            or row["input_hash"] != fingerprint(dataset[key])
        ):
            raise ValueError("实验结果与计划或用例不一致")
        scheduled.remove(task)
        results[key][row["status"]] += 1
    return {
        "id": manifest["id"],
        "mode": manifest["mode"],
        "versions": manifest["versions"],
        "planned": planned,
        "results": dict(results),
    }


def measure(suite="extended", experiment=None):
    catalog = load_cases("extended")[1]
    cases = catalog if suite == "extended" else load_cases(suite)[1]
    matrix = yaml.safe_load((HERE / "matrix.yaml").read_text())
    rows = matrix_rows(matrix, catalog, cases)
    trial = evidence(experiment_path(experiment), catalog) if experiment else {}
    results = trial.get("results", {})
    states = {}
    for key, (case, _) in cases.items():
        planned = trial.get("planned", {}).get(key, 0)
        counts = results.get(key, {})
        states[key] = {
            "critical": case.metadata.critical,
            "planned": planned,
            "completed": sum(counts.values()),
            "passed": counts.get("通过", 0),
            "counts": counts,
        }
    return {
        "suite": suite,
        "trial": {k: trial[k] for k in ("id", "mode", "versions") if k in trial},
        "cases": states,
        "rows": rows,
        "targets": len(rows),
        "covered": sum(bool(r["cases"]) for r in rows),
        "executed": sum(bool(s["completed"]) for s in states.values()),
        "passed": sum(s["planned"] > 0 and s["passed"] == s["planned"] for s in states.values()),
    }


def render(data):
    trial, cases, rows = data["trial"], data["cases"], data["rows"]
    total, covered = data["targets"], data["covered"]
    mode = {"live": "真实主模型", "offline": "离线可控模型"}.get(trial.get("mode"), "未关联实验")
    version = " · ".join(f"{k} {v[:8]}" for k, v in trial.get("versions", {}).items())
    note = {
        "live": "待复核、异常及未完成的重复任务均不计为全过。",
        "offline": "仅验证执行链路和评分器，无法推断真实模型效果。",
    }.get(trial.get("mode"), "可关联一次实验查看逐例结果。")
    groups = defaultdict(list)
    for row in rows:
        groups[row["group"]].append(row)
    chart, table, gaps = [], [], []
    for group, items in groups.items():
        n = sum(bool(item["cases"]) for item in items)
        chart.append(
            f'<div class="bar"><span>{escape(group)}</span><div><i style="width:{100 * n / len(items):.1f}%"></i></div><b>{n} / {len(items)}</b></div>'
        )
        for item in items:
            badges = []
            for key in item["cases"]:
                case = cases[key]
                color, label = "", ""
                if case["planned"]:
                    color = "good" if case["passed"] == case["planned"] else "warn"
                    label = f" {case['passed']}/{case['planned']}"
                    for status, num in case["counts"].items():
                        if status != "通过":
                            label += f" {escape(status)}×{num}"
                    if case["planned"] > case["completed"]:
                        label += " 未跑完"
                elif trial:
                    label = " 未测"
                star = "★ " if case["critical"] else ""
                badges.append(f'<span class="chip {color}">{star}{escape(key)}{label}</span>')
            title = escape(item["target"])
            if not badges:
                gaps.append(f"<li>{title}</li>")
                badges.append('<span class="chip warn">缺用例</span>')
            table.append(f"<tr><td>{escape(group)}</td><td>{title}</td><td>{' '.join(badges)}</td></tr>")
    metrics = [
        ("已有用例的检查点", f"{covered} / {total}"),
        ("黄金用例", str(len(cases))),
        ("已执行用例", str(data["executed"]) if trial else "—"),
        ("计划内全部通过", str(data["passed"]) if trial else "—"),
    ]
    cards = "".join(f"<div><small>{name}</small><strong>{value}</strong></div>" for name, value in metrics)
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>主对话 · 场景覆盖</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;background:#f5f7f9;color:#152941;font:14px/1.6 system-ui,sans-serif;font-variant-numeric:tabular-nums}}
main{{max-width:1080px;margin:auto;padding:30px 22px}}h1,h2,ul,p{{margin:0}}h1{{font-size:28px}}h2{{font-size:17px;margin-bottom:12px}}
p,small{{color:#546778}}small{{font-size:13px}}section,article{{background:white;border:1px solid #e0e6ed;border-radius:14px;padding:22px}}
section,.grid{{margin-top:16px}}.stats,.grid{{display:grid;gap:16px;grid-template-columns:repeat(4,1fr)}}.grid{{grid-template-columns:1.65fr 1fr}}
strong{{display:block;font-size:28px;line-height:1.3}}.bar{{display:grid;align-items:center;grid-template-columns:94px 1fr 44px;gap:12px;margin:8px 0}}
.bar div{{background:#e5ebf1;border-radius:6px;overflow:hidden}}i{{display:block;height:10px;background:#087d78}}.bar b{{font-size:13px;text-align:right}}
ul{{padding-left:20px}}li{{margin:10px 0}}li::marker{{color:#c57416}}table{{width:100%;border-collapse:collapse;text-align:left}}
td,th{{padding:10px 5px;border-bottom:1px solid #e6ebef}}th{{color:#52657b;font-size:13px}}td:first-child{{color:#52657b;width:16%}}td:nth-child(2){{width:33%}}
.chip{{display:inline-block;background:#edf2f8;color:#314867;margin:2px 0;font:12px/1.6 ui-monospace,monospace;border-radius:5px;padding:3px 7px}}
.good{{background:#e1f4ee;color:#08615d}}.warn{{background:#fff0de;color:#944c0a}}
@media(max-width:720px){{main{{padding:16px 10px}}section,article{{padding:14px}}.stats{{grid-template-columns:repeat(2,1fr)}}.grid{{grid-template-columns:1fr}}td,th{{font-size:12px}}}}
</style><main><h1>主对话 · 场景覆盖</h1>
<p>{escape(data["suite"])}　{mode}　{escape(version)}　{escape(trial.get("id", ""))}</p>
<section class="stats">{cards}</section><section style="margin-top:8px;padding:10px 18px"><p>{note}</p></section>
<div class="grid"><article><h2>各维度已建用例的检查点</h2>{"".join(chart)}</article>
<article><h2>待补场景 · {total - covered}</h2><ul>{"".join(gaps)}</ul>{"" if gaps else "<p>当前清单的每个检查点都已关联用例。是否通过请查看下方任务记录。</p>"}</article></div>
<section><h2>检查点与用例</h2><p>★ 关键用例　数字为通过次数 / 计划次数。一个用例可以验证多个检查点。</p>
<table><thead><tr><th>维度</th><th>检查点</th><th>用例与结果</th></tr></thead><tbody>{"".join(table)}</tbody></table></section></main></html>"""


def write_coverage(suite, experiment):
    data = measure(suite, experiment)
    directory = ROOT / "output/agent-evals"
    directory.mkdir(parents=True, exist_ok=True)
    save(directory / "coverage.json", data)
    path = directory / "coverage.html"
    path.write_text(render(data), encoding="utf-8")
    print(f"{len(data['cases'])} 个用例，覆盖 {data['covered']}/{data['targets']} 个检查点", path)
