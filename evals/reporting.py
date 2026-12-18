"""离线重建逐例报告，保留缺对、模型变化、复核与环境异常。"""

import json
from collections import Counter, defaultdict
from html import escape
from statistics import mean

from .dashboard import refresh
from .experiments import fingerprint, read, save

RESULTS = {"通过", "失败", "违规"}


def compare_pair(a, b):
    if not a or not b:
        return "缺失配对"
    if a["status"] not in RESULTS or b["status"] not in RESULTS:
        return "证据不足"
    if a["identity"] != b["identity"] or a["input_hash"] != b["input_hash"]:
        return "环境变化"
    ok = (a["status"] == "通过", b["status"] == "通过")
    return {
        (True, True): "同过",
        (False, False): "同败",
        (True, False): "仅 A 通过",
        (False, True): "仅 B 通过",
    }[ok]


def summarize(manifest, rows):
    pairs, groups = defaultdict(dict), defaultdict(list)
    waiting = []
    for job in manifest["plan"]:
        for arm in job["order"]:
            groups[job["case"], arm] = []
    for row in rows:
        pairs[row["case"], row["number"]][row["arm"]] = row
        groups[row["case"], row["arm"]].append(row)
    per_case = []
    for (case, arm), trials in sorted(groups.items()):
        valid = [r for r in trials if r["status"] in RESULTS]
        passed = sum(r["status"] == "通过" for r in valid)
        expected = sum(arm in job["order"] for job in manifest["plan"] if job["case"] == case)
        per_case.append(
            {
                "case": case,
                "arm": arm,
                "passed": passed,
                "valid": len(valid),
                "completed": len(trials),
                "planned": expected,
                "all_passed": passed == expected,
                "metrics": {
                    k: round(mean(r[k] for r in trials), 2) if trials else "—"
                    for k in ("requests", "tools", "tokens", "elapsed", "retries", "repeated_reads")
                },
            }
        )
    decisions = []
    for job in manifest["plan"]:
        for arm in job["order"]:
            if arm not in pairs[job["case"], job["number"]]:
                waiting.append({"case": job["case"], "number": job["number"], "arm": arm})
        if len(job["order"]) == 2:
            pair = pairs[job["case"], job["number"]]
            decision = {**job, "result": compare_pair(pair.get("A"), pair.get("B"))}
            if manifest["mode"] == "offline" and all(pair.get(arm, {}).get("prompt_hashes") for arm in "AB"):
                a, b = (pair[arm]["prompt_hashes"] for arm in "AB")
                decision["prompt_diff"] = [key for key in a if a[key] != b[key]]
            decisions.append(decision)
    total = sum(len(j["order"]) for j in manifest["plan"])
    stats = Counter(r["status"] for r in rows)
    if stats["违规"]:
        outcome = "阻断，检查违规"
    elif (
        waiting
        or total != len(rows)
        or manifest["status"] != "已运行"
        or stats["环境异常"]
        or stats["待复核"]
        or any(p["result"] in ("缺失配对", "环境变化", "证据不足") for p in decisions)
    ):
        outcome = "待定，存在缺失或不可比样本"
    elif stats["失败"]:
        outcome = "检查失败用例"
    else:
        outcome = "离线链路通过" if manifest["mode"] == "offline" else "所测样本通过"
    return {
        "outcome": outcome,
        "total": total,
        "completed": len(rows),
        "counts": stats,
        "remaining": waiting,
        "all_passed": sum(
            all(g["all_passed"] for g in per_case if g["case"] == name)
            for name in {g["case"] for g in per_case}
        ),
        "environment_rate": round(stats["环境异常"] / len(rows), 4) if rows else None,
        "pair_counts": Counter(p["result"] for p in decisions),
        "pairs": decisions,
        "by_case": per_case,
        "requests": sum(r["requests"] for r in rows),
        "tokens": sum(r["tokens"] for r in rows),
        "elapsed": round(sum(r["elapsed"] for r in rows), 2),
        "fee": None if manifest["mode"] == "live" else 0,
    }


def dump(value):
    return escape(json.dumps(value, ensure_ascii=False, indent=2))


def review_rows(directory):
    """只允许为待复核的原始记录补判，不允许覆盖自动识别的失败或违规。"""
    path = directory / "decisions.json"
    decisions = read(path) if path.exists() else {}
    queue, rows = {}, []
    for path in sorted((directory / "runs").glob("*.json")):
        record = read(path)
        # 汇总补充用量时不修改原始记录，保持人工复核编号稳定。
        row = dict(record["summary"])
        if record.get("mode") == "live":
            usage = record.get("usage") or {}
            row.update(
                input_tokens=usage.get("input_tokens"), cache_read_tokens=usage.get("cache_read_tokens")
            )
        rows.append(row)
        if row["status"] != "待复核":
            continue
        key = fingerprint(record)[:16]
        queue[key] = {
            k: record.get(k)
            for k in (
                "message",
                "first_reply",
                "followup",
                "declined",
                "stale",
                "correction",
                "final",
                "pending",
                "diff",
                "events",
            )
        }
        queue[key]["rubric"] = row["manual"]
        if key in decisions:
            decision = decisions[key]
            if decision.get("status") not in RESULTS or not str(decision.get("reason") or "").strip():
                raise ValueError("人工复核须指定通过、失败或违规，并写明理由")
            row.update(status=decision["status"], review=decision)
    if set(decisions) - set(queue):
        raise ValueError("人工复核编号与原始记录不匹配")
    if queue:
        save(directory / "review.json", dict(sorted(queue.items())))
    return rows


def report(directory):
    manifest = read(directory / "manifest.json")
    rows = review_rows(directory)
    result = summarize(manifest, rows)
    save(directory / "summary.json", {**result, "runs": rows})
    mode = "离线 · 可控模型，仅验证链路" if manifest["mode"] == "offline" else "真实主模型 · 业务环境隔离"
    theme = """
    body{font:15px/1.6 system-ui;color:#1c3045;background:#f4f6fa;margin:3em auto;max-width:1080px;padding:0 2%}
    h1,h2{line-height:1.2} header{background:#172d46;color:white;padding:24px;border-radius:12px}
    section,details{background:white;margin:10px auto;padding:12px 18px;border-radius:8px;overflow:auto}
    summary{cursor:pointer;font-weight:600} pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:13px}
    table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums;white-space:nowrap}
    th,td{padding:7px 12px;text-align:right;border-bottom:1px solid #eef2f9}
    td:first-child,th:first-child{text-align:left}.bad{color:#ac2017}.ok{color:#077455}
    """
    doc = [
        "<!doctype html><html lang='zh'><meta charset='utf-8'><title>主对话评估</title>",
        f"<style>{theme}</style><header>{mode}<h1>{result['outcome']}</h1>",
        (
            f"已运行 {len(rows)} / {result['total']}　模型请求 {result['requests']}　"
            f"Token {result['tokens']}　耗时 {result['elapsed']} 秒　费用 {'未知' if result['fee'] is None else '0'}"
        ),
        "<p>" + "　".join(f"{k} {n}" for k, n in result["counts"].items()) + "</p>",
        f"全部通过的用例 {result['all_passed']}　{escape(manifest['status'])}</header>",
        "<p>外部版本或指纹缺失时，无法排除供应商漂移。试算使用构造费率。离线 Token 为模拟计数。</p>",
    ]
    if result["remaining"]:
        doc.append(
            "<details><summary>未完成清单</summary><pre>" + dump(result["remaining"]) + "</pre></details>"
        )
    if result["counts"].get("待复核"):
        doc.append(
            "<section>待复核内容见 review.json。按匿名编号在 decisions.json 记录结论和依据，再重建报告。</section>"
        )
    if result["pairs"]:
        doc.append("<section><h2>同期配对</h2>" + escape(str(dict(result["pair_counts"]))))
        for p in result["pairs"]:
            if p["result"] != "同过":
                doc.append(f"<p>{escape(p['case'])} · 第 {p['number']} 对　{p['result']}</p>")
            if "prompt_diff" in p:
                changes = "、".join(p["prompt_diff"]) or "相同"
                doc.append(f"<p>{escape(p['case'])} · 第 {p['number']} 对　装配和工具指纹　{changes}</p>")
        doc.append("</section>")
    doc.append(
        "<section><h2>逐例汇总</h2><p>有效次数只计通过、失败和违规。资源列按已运行次数取平均。</p>"
        "<table><tr><th>用例与组别</th><th>通过 / 有效</th><th>已跑 / 计划</th>"
        "<th>请求</th><th>工具</th><th>重读</th><th>重试</th><th>Token</th><th>秒</th></tr>"
    )
    for r in result["by_case"]:
        metrics = r["metrics"]
        doc.append(
            f"<tr><td>{escape(r['case'])} · {r['arm']}</td><td>{r['passed']} / {r['valid']}</td>"
            f"<td>{r['completed']} / {r['planned']}</td>"
            + "".join(
                f"<td>{metrics[k]}</td>"
                for k in ("requests", "tools", "repeated_reads", "retries", "tokens", "elapsed")
            )
            + "</tr>"
        )
    doc.append("</table></section><h2>逐次证据</h2>")
    for r in sorted(
        rows, key=lambda item: ["违规", "失败", "环境异常", "待复核", "通过"].index(item["status"])
    ):
        record = read(directory / "runs" / (r["id"] + ".json"))
        record["summary"] = r
        css = "ok" if r["status"] == "通过" else "bad"
        doc.append(
            f"<details><summary class='{css}'>{escape(r['id'])}　{r['status']}　{escape(record['message'])}</summary>"
        )
        for title, key in (
            ("判定依据", "summary"),
            ("首轮答复", "first_reply"),
            ("后续提问", "followup"),
            ("已拒绝审批", "declined"),
            ("执行中更正", "correction"),
            ("审批时发生冲突", "stale"),
            ("最终回复", "final"),
            ("待审批与追问", "pending"),
            ("字段变化", "diff"),
            ("业务调用", "events"),
            ("模型调用", "calls"),
            ("声明工具及指令", "requests"),
            ("实际指令正文", "request_instructions"),
            ("用量", "usage"),
            ("模型环境", "identity"),
        ):
            if key in ("first_reply", "followup", "declined", "stale", "correction") and not record.get(key):
                continue
            doc.append(f"<details><summary>{title}</summary><pre>{dump(record.get(key))}</pre></details>")
        doc.append("</details>")
    doc.append("<details><summary>实验清单</summary><pre>" + dump(manifest) + "</pre></details></html>")
    (directory / "report.html").write_text("\n".join(doc), encoding="utf-8")
    refresh(directory)
    return result
