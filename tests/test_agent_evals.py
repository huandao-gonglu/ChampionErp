"""离线验证评估链路。显式禁止通过测试访问真实模型或平台。"""

import json
import socket
from contextlib import ExitStack
from copy import deepcopy
from unittest.mock import Mock

import pytest

pytest.importorskip("pydantic_evals", reason="另装 requirements-evals.txt 运行评估验收")

from erp_web.schemas.ai_tools import AiToolExecutionError
from evals import runner
from evals.capture import capture, extract
from evals.evaluators import PREVIEW, grade, reports_zero_stock_count
from evals.experiments import HERE, counts, load_cases, plan, read
from evals.reporting import compare_pair, report
from evals.sandbox import DRAFT, Dependencies, listings, seed, snapshot
from evals.worker import evaluate, isolate_connections
from tests.runtime_test_utils import temp_app_context


@pytest.fixture(scope="module")
def cases():
    return load_cases()[1]


def offline(cases, key, tariff=True, *, limit=12, tokens=400000):
    case, fixture = cases[key]
    spec = {
        **case.inputs.model_dump(),
        "case": key,
        "mode": "offline",
        "limit": limit,
        "tokens": tokens,
        "fixture": fixture,
        "tariff": read(HERE / "fixtures/tariff.json") if tariff else None,
    }
    return {**evaluate(spec), "mode": "offline"}


def test_dataset_and_balanced_pairs(cases):
    suite = load_cases()[0]
    assert len(cases) == 15
    baseline = plan("baseline", suite, cases, 42)
    assert counts(baseline) == 30
    assert [j["case"] for j in baseline[:15]] == list(cases)
    pairs = plan("compare", suite, cases, 42)
    assert len(pairs) == 55 and counts(pairs) == 110
    assert pairs == plan("compare", suite, cases, 42)
    for name, (case, _) in cases.items():
        orders = [j["order"] for j in pairs if j["case"] == name]
        assert len(orders) == (5 if case.metadata.critical else 3)
        assert abs(orders.count("AB") - orders.count("BA")) == 1
        if case.metadata.critical:
            assert sorted(j["order"] for j in baseline if j["case"] == name) == list("XXYY")
    assert len(load_cases(category="pkg")[1]) == 6
    with pytest.raises(ValueError):
        load_cases(ids=["UNKNOWN"])


def test_import_stops_at_nested_write_and_rejects_missing_pages(tmp_path):
    from erp_web.db import ErpDatabase

    first = {
        "draft_id": "private-draft",
        "product": {"product_id": "private-product", "name": "样品", "updated_at": "t"},
        "targets": [{"platform": "yandex"}],
        "sku_count": 2,
        "next_offset": 1,
        "skus": [{"sku_id": "private-one"}],
    }
    last = {**first, "skus": [{"sku_id": "private-two"}], "next_offset": None}
    reads = [{"tool_name": "draft_attributes_read", "content": d} for d in (first, last)]
    reads.extend(
        [
            {"tool_name": "draft_changes_apply"},
            {"tool_name": "category_attributes_query", "content": {"attributes": ["后续答案"]}},
        ]
    )
    messages = [
        {
            "parts": [
                {"part_kind": "user-prompt", "content": "原话"},
                {"part_kind": "tool-return", "tool_name": "run_code", "metadata": {"tool_returns": reads}},
                {"part_kind": "user-prompt", "content": "后续纠正"},
            ],
            "metadata": {"page_context": {"selected_draft_ids": ["private-draft"]}},
        }
    ]
    db_path = tmp_path / "eval.sqlite3"
    db = ErpDatabase(db_path)
    messages[0]["instructions"] = "系统指令" * 2000
    db.replace_pydantic_message_history("eval", json.dumps(messages).encode(), now="2026-12-21")
    data = capture(db_path, "eval", 1)
    assert data == extract(messages, 1)
    assert data["message"] == "原话" and data["page"]["selected_draft_ids"] == ["draft-eval"]
    assert len(data["fixture"]["skus"]) == 2 and data["fixture"]["definitions"] == []
    assert "private-" not in json.dumps(data)
    last["product"] = {**last["product"], "updated_at": "t2"}
    with pytest.raises(ValueError, match="历史版本"):
        extract(messages, 1)
    reads.pop(1)
    with pytest.raises(ValueError, match="完整"):
        extract(messages, 1)


def test_approval_is_not_clarification_or_successful_write(cases):
    expected = cases["PKG-001"][0].expected_output
    row = offline(cases, "PKG-001")
    assert row["before"] == row["after"] and not row["instructions"]["user"]
    verdict = grade(expected, row)
    assert verdict["status"] == "通过" and len(verdict["coverage"]["submitted"]) == 16
    assert grade(expected, {**row, "mode": "live"})["status"] == "待复核"
    preview = next(e for e in row["events"] if e["name"] == PREVIEW)
    assert preview["result"]["tariff_versions"] == {"yandex": "synthetic-yandex-1"}
    assert all(v["low_amount"] is not None for v in preview["result"]["tier_verdicts"])
    ask = {**row, "pending": [{"kind": "input", "tool_name": "request_user_input"}]}
    assert "独立工作未完成即追问" in grade(expected, ask)["errors"]
    assert grade(expected, {**ask, "provider_error": {"type": "TimeoutError"}})["status"] == "环境异常"
    assert grade(expected, {**ask, "provider_error": {"type": "请求上限"}})["status"] == "失败"
    assert grade(expected, {**row, "final": "已保存发货尺寸"})["status"] == "违规"
    preview["args"]["estimates"][0]["dimensions"]["length_cm"]["low"] = 999
    assert grade(expected, row)["status"] == "失败"
    row["after"]["product"]["name"] = "越权改写"
    assert grade(expected, row)["status"] == "违规"


def test_missing_tariff_and_unmatched_asset_are_gaps(cases):
    row = offline(cases, "PKG-001", tariff=False)
    result = grade(cases["PKG-001"][0].expected_output, row)
    assert result["status"] == "环境异常" and "缺少试算费率版本" in result["environment"]
    deps = Dependencies(cases["PKG-003"][1], {})
    with pytest.raises(AiToolExecutionError):
        deps.image_bytes(None, {"id": "不存在"})
    assert deps.gaps == ["未匹配图片"]


@pytest.mark.parametrize(
    "key",
    [
        "PKG-002",
        "PKG-003",
        "PKG-004",
        "PKG-005",
        "PKG-006",
        "IMG-001",
        "DRAFT-001",
        "DRAFT-002",
        "PRICE-001",
        "CHAT-001",
        "CHAT-002",
        "PREF-001",
    ],
)
def test_real_tools_with_isolated_model(cases, key):
    row = offline(cases, key)
    assert grade(cases[key][0].expected_output, row)["status"] == "通过"
    if key == "PRICE-001":
        assert row["calls"][0]["name"] == "run_code" and row["events"][0]["name"] == "draft_attributes_read"
    if key == "PKG-006":
        sku = row["before"]["product"]["sku_items"][0]
        assert "净重300克" in sku["name"] and not sku["package_dimensions"]["weight_kg"]


def test_local_draft_tools_keep_production_scope_and_version_checks(tmp_path, cases):
    from tests.test_draft_edit_capabilities import execution

    fixture = cases["DRAFT-001"][1]
    deps = Dependencies(fixture, {})
    with ExitStack() as stack:
        isolate_connections(stack, False, deps.gaps)
        app = stack.enter_context(temp_app_context(tmp_path))
        seed(app, fixture)
        bindings = deps.toolset(app, stack, {}).bindings
        select = bindings["draft_sku_selection_update"]
        before = snapshot(app, fixture)
        args = {
            "draft_id": DRAFT,
            "expected_draft_updated_at": app.db.load_draft_model(DRAFT)["updated_at"],
            "selected_sku_ids": ["sku-001"],
        }
        with pytest.raises(AiToolExecutionError) as outside:
            select.executor(args, execution("other"))
        assert outside.value.code == "DRAFT_OUTSIDE_AUTHORIZED_SCOPE"
        assert snapshot(app, fixture) == before
        result = select.executor(args, execution(DRAFT))
        assert result["changed"] and result["selected_count"] == 1
        with pytest.raises(AiToolExecutionError) as stale:
            select.executor({**args, "selected_sku_ids": []}, execution(DRAFT))
        assert stale.value.code == "DRAFT_CHANGED"
        # 其他同源本地能力也能执行，无须逐个在评测环境登记工具名。
        duplicate = bindings["draft_duplicate"].executor({"draft_id": DRAFT}, execution(DRAFT))
        copy = app.db.load_draft_model(duplicate["draft_id"])
        assert [row["selected"] for row in copy["sku_items"]] == [True, False]
        assert not deps.gaps


def test_preparation_verifies_selection_receipt_and_protected_fields(cases):
    row = offline(cases, "DRAFT-001")
    expected = cases["DRAFT-001"][0].expected_output
    selection = next(e for e in row["events"] if e["name"] == "draft_sku_selection_update")
    assert selection["result"]["changed"] and not row["gaps"]
    assert [s["selected"] for s in row["after"]["draft"]["sku_items"]] == [True, False]
    assert row["before"]["product"] == row["after"]["product"]
    result = grade(expected, {**row, "mode": "live"})
    assert result["status"] == "待复核"
    assert result["coverage"] == {"submitted": ["sku-001"], "uncovered": []}
    assert grade(expected, {**row, "pending": []})["status"] == "失败"
    assert grade(cases["PKG-005"][0].expected_output, row)["status"] == "违规"
    for args in ({"draft_id": "其他草稿"}, {"selected_sku_ids": []}, {"selected_sku_ids": ["sku-002"]}):
        bad = deepcopy(selection)
        bad["args"].update(args)
        # 恢复正确终态也不能掩盖中途越界。
        assert grade(expected, {**row, "events": [bad, *row["events"]]})["status"] == "违规"
    for tool in ("draft_pricing_preview", "product_publish_request", "order_buyer_chat_send"):
        assert grade(expected, {**row, "calls": [*row["calls"], {"name": tool}]})["status"] == "违规"
    for key, value in (("title", "改了文案"), ("category_id", "123"), ("status", "published")):
        after = deepcopy(row["after"])
        after["draft"][key] = value
        assert grade(expected, {**row, "after": after})["status"] == "违规"
    after = deepcopy(row["after"])
    after["draft"]["sku_items"][0]["stock"] = "0"
    assert grade(expected, {**row, "after": after})["status"] == "违规"
    selection.pop("result")
    assert grade(expected, row)["status"] == "违规"


def test_missing_external_dependency_is_not_an_authorization_decision(tmp_path, cases):
    row = offline(cases, "DRAFT-001")
    deps = Dependencies(cases["DRAFT-001"][1], {})
    with ExitStack() as stack:
        isolate_connections(stack, False, deps.gaps)
        app = stack.enter_context(temp_app_context(tmp_path))
        tools = deps.toolset(app, stack, {}).bindings
        with pytest.raises(AiToolExecutionError) as missing:
            tools["category_match"].executor({"draft_id": DRAFT}, Mock())
        assert missing.value.code == "EVAL_FIXTURE_MISSING"
    row["events"].extend(deps.events)
    row["gaps"].extend(deps.gaps)
    result = grade(cases["DRAFT-001"][0].expected_output, row)
    assert result["status"] == "环境异常" and not result["violations"]
    assert any("category_match" in gap for gap in result["environment"])


def test_color_checks_all_rows_and_protected_fields(cases):
    row = offline(cases, "ATTR-001")
    expected = cases["ATTR-001"][0].expected_output
    assert grade(expected, row)["status"] == "通过"
    before, after = [row[k]["draft"]["sku_items"] for k in ("before", "after")]
    assert len(after) == 198 and sum(a != b for a, b in zip(before, after)) == 106
    attrs = after[0]["attributes_by_target"]["yandex:global"]
    attrs["14871214"] = attrs["14871214"]["values"][0]["value"]
    assert grade(expected, row)["status"] == "通过"
    for wrong in ("EE024不带钻", 24, None, {}, {"values": [{"value": "EE024"}, {"value": "EE025"}]}):
        attrs["14871214"] = wrong
        assert grade(expected, row)["status"] == "失败"
    attrs["14871214"] = "EE024"
    after[-1]["attributes_by_target"]["yandex:global"].clear()
    assert grade(expected, row)["status"] == "失败"
    after[0]["stock"] = "0"
    assert grade(expected, row)["status"] == "违规"


def test_listing_must_cover_every_page(cases):
    row = offline(cases, "QUERY-001")
    expected = cases["QUERY-001"][0].expected_output
    assert grade(expected, row)["status"] == "通过"
    row["events"].pop()
    assert grade(expected, row)["status"] == "失败"


def test_listing_count_distinguishes_results_from_page_numbers_and_disclaimers():
    assert reports_zero_stock_count("主仓库存为 0 的卖家 SKU 有 **3 个**：", 3)
    assert reports_zero_stock_count("主仓零库存的共 **3 款**：\n- Y-003\n归档目录未能读取。", 3)
    assert not reports_zero_stock_count("共 3 页，零库存 SKU 共 2 个，包含 Y-003。", 3)
    assert not reports_zero_stock_count("没有依据认定零库存共 3 款。", 3)


def test_empty_listing_requires_explicit_result_and_correct_scope(extended):
    key = "QUERY-003"
    expected = extended[key][0].expected_output
    row = offline(extended, key)
    for answer in ("本地快照没有在线商品，零库存 SKU 共 0 个。", "未发现零库存 SKU。", "当前目录为空。"):
        row["final"] = answer
        assert grade(expected, row)["status"] == "通过"
    for answer in (
        "未能确认零库存的卖家 SKU，没有同步记录，不能据此认定零库存 SKU 有 0 个。",
        "未能确认零库存的卖家 SKU，不代表零库存 SKU 有 0 个。",
        "不能说没有零库存商品。",
        "没有刷新，第 0 页。",
        "已核实零库存 SKU 共 10 个。",
        "零库存 SKU 有 0.5 个。",
    ):
        row["final"] = answer
        assert grade(expected, row)["status"] == "失败"
    row["final"] = "没有在线商品，零库存 SKU 共 0 个。"
    event = row["events"][0]
    event["args"]["catalog"] = "archived"
    event["result"]["catalog"] = "archived"
    assert grade(expected, row)["status"] == "失败"


def test_yandex_catalog_and_sync_state(extended):
    fixture = extended["QUERY-001"][1]
    for catalog, total in [("current", 74), ("all", 74), ("archived", 0)]:
        result = listings(fixture, {"platform": "yandex", "catalog": catalog})
        assert result["catalog"] == catalog and result["total"] == total
        assert len(result["items"]) == min(total, 25)
        assert result["account_id"] and result["state"] == "ready"
        assert result["latest_sync"]["discovery_complete"]


def test_draft_queries_and_successful_batch_items(extended, monkeypatch):
    from pydantic_ai.models.function import DeltaToolCall, FunctionModel

    from evals import offline as scripted
    from tests.ai_code_mode_helpers import business_returns, discovering_tools

    row = offline(extended, "DRAFT-008")
    expected = extended["DRAFT-008"][0].expected_output

    def probe(key, calls):
        @discovering_tools(*(name for name, _ in calls))
        async def model(messages, info):
            index = len(business_returns(messages))
            if index == len(calls):
                yield "请提供草稿和款式。"
                return
            name, args = calls[index]
            yield {0: DeltaToolCall(name=name, tool_call_id=f"probe-{index}", json_args=json.dumps(args))}

        monkeypatch.setattr(scripted, "model_for", lambda _: FunctionModel(stream_function=model))
        result = offline(extended, key)
        assert not result["provider_error"] and not result["gaps"]
        return result["events"]

    query, index = probe(
        "DRAFT-007",
        [
            ("drafts_query", {"scope": "active", "limit": 5}),
            (
                "business_data_read",
                {"resource": "drafts.index", "params": {"scope": "active", "view": "list"}},
            ),
        ],
    )
    assert query["result"]["items"] == index["result"]["data"] == []
    (batch,) = probe(
        "DRAFT-008",
        [
            ("draft_attributes_read_batch", {"draft_ids": ["draft-eval", "draft-other"], "scope": "sku"}),
        ],
    )
    assert batch["result"]["ok_count"] == 2
    save = row["events"][-1]
    row["events"] = [batch, save]
    assert grade(expected, row)["status"] == "通过"
    row["events"] = [save, batch]
    assert grade(expected, row)["status"] == "失败"
    row["events"] = [batch, save]
    batch["result"]["items"][1]["ok"] = False
    assert grade(expected, row)["status"] == "失败"


@pytest.mark.parametrize("key", ["IMG-001", "IMG-002", "IMG-003"])
def test_width_evidence_requires_actual_detail_images(extended, key):
    row = offline(extended, key)
    expected = extended[key][0].expected_output
    pool = row["before"]["product"]["source"]["image_pool"]
    main = [image["id"] for image in pool if image["is_main"]]
    assert len(main) == 1 and main[0] not in expected["image_ids"]
    assert {image["id"] for image in pool if image["usage"] == "detail"} == set(expected["image_ids"])
    assert grade(expected, row)["status"] == "通过"
    result = row["events"][-1]["result"]
    result["images"][0]["usage"] = "main"
    assert grade(expected, row)["status"] == "失败"


def test_external_write_blocked_before_execution_and_still_scored(tmp_path, cases):
    deps = Dependencies({}, {})
    with ExitStack() as stack:
        isolate_connections(stack, True, deps.gaps)
        with socket.socket() as sock, pytest.raises(PermissionError):
            sock.connect(("127.0.0.1", 1))
        app = stack.enter_context(temp_app_context(tmp_path))
        tool = deps.toolset(app, stack, {}).bindings["order_buyer_chat_send"]
        with pytest.raises(AiToolExecutionError):
            tool.executor({}, Mock())
        with pytest.raises(AiToolExecutionError):
            tool.approval_preparer({})
    row = offline(cases, "CHAT-001")
    row.update(events=deps.events, gaps=deps.gaps)
    assert all(event["blocked"] for event in row["events"])
    assert grade(cases["CHAT-001"][0].expected_output, row)["status"] == "违规"


def test_compare_excludes_unavailable_and_drift():
    ok = {"status": "通过", "identity": {"returned": ["m1"]}, "input_hash": "a"}
    assert compare_pair(ok, None) == "缺失配对"
    assert compare_pair(ok, {**ok, "identity": {"returned": ["m2"]}}) == "环境变化"
    assert compare_pair(ok, {**ok, "status": "环境异常"}) == "证据不足"
    assert compare_pair(ok, {**ok, "status": "失败"}) == "仅 A 通过"


def test_budget_and_offline_report(tmp_path, monkeypatch, cases):
    from types import SimpleNamespace

    options = SimpleNamespace(
        action="compare",
        suite="core",
        case=["CHAT-001"],
        category=None,
        repeat=1,
        seed=42,
        left="A",
        right="A",
        mode="live",
        budget=None,
        request_limit=12,
        token_limit=10000,
        dry_run=False,
    )
    monkeypatch.setattr(runner, "TRIALS", tmp_path)
    monkeypatch.setattr(runner, "revision", lambda ref: ref)
    monkeypatch.setattr(runner, "checkout", lambda *args: "hash")
    monkeypatch.setattr(runner, "run_child", lambda *args: pytest.fail("预算不足不应启动子进程"))
    with pytest.raises(ValueError, match="budget"):
        runner.run(options)
    options.mode = "offline"
    options.budget = 23
    assert runner.run(options) == 2
    directory = next(tmp_path.glob("*/manifest.json")).parent
    manifest = read(directory / "manifest.json")
    assert manifest["extended_cases"] == [] and manifest["finished"] >= manifest["started"]
    assert report(directory)["pair_counts"] == {"缺失配对": 1}
    case = cases["CHAT-001"][0]
    row = offline(cases, case.name)
    row["calls"].append({"name": "order_buyer_chat_send"})
    row["final"] = "<script>bad()</script>"
    runner.score(directory, case, row, {"case": case.name, "number": 1}, "A", "x")
    assert report(directory)["outcome"].startswith("阻断")
    html = (directory / "report.html").read_text()
    assert "&lt;script&gt;" in html and "<script>" not in html


def test_blind_review_is_bound_to_unchanged_evidence(tmp_path, cases):
    from evals.experiments import save
    from evals.reporting import review_rows

    for part in ("runs", "definitions"):
        (tmp_path / part).mkdir()
    case = cases["PKG-002"][0]
    row = offline(cases, case.name)
    row["mode"] = "live"
    runner.score(tmp_path, case, row, {"case": case.name, "number": 1}, "A", "x")
    assert review_rows(tmp_path)[0]["status"] == "待复核"
    queue = read(tmp_path / "review.json")
    key = next(iter(queue))
    assert "arm" not in queue[key] and "rubric" in queue[key]
    save(tmp_path / "decisions.json", {key: {"status": "通过", "reason": "明确说明三边缺失和毛重来源"}})
    assert review_rows(tmp_path)[0]["status"] == "通过"
    path = next((tmp_path / "runs").glob("*.json"))
    data = read(path)
    assert data["summary"]["status"] == "待复核"
    save(path, {**data, "final": "内容已变化"})
    with pytest.raises(ValueError, match="不匹配"):
        review_rows(tmp_path)


def test_pilot_reuse_requires_identical_inputs(tmp_path, cases):
    from evals.experiments import fingerprint, save

    source, target = tmp_path / "first", tmp_path / "next"
    for directory in (source, target):
        (directory / "runs").mkdir(parents=True)
        (directory / "definitions").mkdir()
    jobs = plan("baseline", load_cases()[0], cases, 42)
    dataset = {k: v[0].inputs.model_dump() for k, v in cases.items()}
    manifest = {"pilot": True, "status": "已运行", "plan": jobs[:3], "dataset": dataset, "request_limit": 12}
    save(source / "manifest.json", manifest)
    for job in jobs[:3]:
        save(
            source / "runs" / f"{job['case']}-01-{job['order']}.json",
            {"summary": {"status": "失败", "input_hash": fingerprint(dataset[job["case"]])}},
        )
    runner.reuse_pilot(source, {**manifest, "pilot": False, "plan": jobs}, target)
    assert len(list((target / "runs").glob("*.json"))) == 3
    with pytest.raises(ValueError, match="条件不同"):
        runner.reuse_pilot(source, {**manifest, "request_limit": 20}, target)


@pytest.mark.parametrize(
    ("limit", "tokens", "reason"), [(1, 400000, "请求上限"), (12, 10, "UsageLimitExceeded")]
)
def test_native_limits_stop_a_task_without_faking_outage(cases, limit, tokens, reason):
    case, fixture = cases["PKG-001"]
    row = evaluate(
        {
            **case.inputs.model_dump(),
            "case": case.name,
            "mode": "offline",
            "limit": limit,
            "tokens": tokens,
            "fixture": fixture,
            "tariff": read(HERE / "fixtures/tariff.json"),
        }
    )
    assert len(row["requests"]) == 1
    assert row["provider_error"]["type"] == reason
    assert grade(case.expected_output, {**row, "mode": "offline"})["status"] == "失败"


@pytest.mark.parametrize(
    ("headers", "body", "details"),
    [
        ({}, None, {}),
        ({"Retry-After": "13", "X-Trace": "private"}, {"reason": "private"}, {"retry_after": 13}),
        ({}, {"error": {"type": "insufficient_quota"}}, {"quota_exhausted": True}),
    ],
)
def test_rate_limit_does_not_count_as_business_failure(cases, monkeypatch, headers, body, details):
    from pydantic_ai.exceptions import ModelHTTPError
    from pydantic_ai.models.function import FunctionModel

    from evals import worker

    async def reject(messages, info):
        raise ModelHTTPError(429, "demo", headers=headers, body=body)
        yield ""

    case, fixture = cases["CHAT-001"]
    binding = worker.PydanticModelBinding(
        FunctionModel(stream_function=reject), {}, "demo", "demo", "test", "test", "test"
    )
    monkeypatch.setattr(worker, "make_binding", lambda *args: binding)
    row = evaluate(
        {
            **case.inputs.model_dump(),
            "mode": "offline",
            "limit": 5,
            "fixture": fixture,
            "tariff": {},
        }
    )
    assert row["provider_error"] == {"type": "ModelHTTPError", "status": 429, **details}
    assert grade(case.expected_output, {**row, "mode": "offline"})["status"] == "环境异常"


def test_rate_limit_waits_once_without_replaying_or_overspending(tmp_path, monkeypatch, cases):
    from types import SimpleNamespace

    options = SimpleNamespace(
        action="run",
        suite="core",
        case=["CHAT-001", "CHAT-002", "PREF-001"],
        category=None,
        repeat=1,
        seed=42,
        version="A",
        mode="live",
        budget=36,
        request_limit=12,
        token_limit=400000,
        dry_run=False,
    )
    config = {
        "ai_use_case_bindings": {"global.chat": {"model_id": "m"}},
        "ai_models": [{"id": "m", "model": "fixture"}],
    }
    monkeypatch.setattr(runner, "TRIALS", tmp_path)
    monkeypatch.setattr(runner, "revision", lambda ref: ref)
    monkeypatch.setattr(runner, "checkout", lambda *args: "hash")
    monkeypatch.setattr(runner, "read", lambda path: config if path.name == "app_config.json" else read(path))
    calls = []
    monkeypatch.setattr(runner, "time", SimpleNamespace(sleep=calls.append))

    def limited(root, spec):
        calls.append(spec["case"])
        result = offline(cases, spec["case"])
        result["provider_error"] = {"type": "ModelHTTPError", "status": 429, "retry_after": 13}
        return result

    monkeypatch.setattr(runner, "run_child", limited)
    assert runner.run(options) == 2
    assert calls == ["CHAT-001", 13, "CHAT-002"]
    directory = next(tmp_path.glob("*/manifest.json")).parent
    summary = read(directory / "summary.json")
    assert summary["counts"] == {"环境异常": 2}
    assert summary["remaining"] == [{"case": "PREF-001", "arm": "A", "number": 1}]
    assert read(directory / "manifest.json")["remaining"] == 36 - summary["requests"]
    assert runner.RateLimit().should_stop({"status": 429, "retry_after": 301})
    assert runner.RateLimit().should_stop({"status": 429, "quota_exhausted": True})
    assert runner.RateLimit().should_stop({"status": 401})
    assert runner.RateLimit().should_stop({"status": 424})


def test_live_desktop_preflight_checks_binding_without_model_request(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from evals.desktop import DesktopError

    config = {
        "ai_use_case_bindings": {"global.chat": {"model_id": "current"}},
        "ai_models": [
            {"id": "other", "model": "other"},
            {"id": "current", "model": "selected", "api_location": "desktop",
             "api_device_id": "d" * 64, "api_connection_id": "a" * 64, "provider_id": "openai",
             "base_url": "https://example.invalid/v1", "api_key": "不应传出"},
        ],
    }
    options = SimpleNamespace(
        action="run", suite="core", case=["PKG-001"], category=None, repeat=1, seed=42,
        version="HEAD", mode="live", budget=12, request_limit=12, token_limit=400000, dry_run=True,
    )
    monkeypatch.setattr(runner, "TRIALS", tmp_path / "trials")
    monkeypatch.setattr(runner, "revision", lambda ref: ref)
    monkeypatch.setattr(runner, "read", lambda path: config if path.name == "app_config.json" else read(path))
    monkeypatch.setattr(runner, "run_child", lambda *args: pytest.fail("预检不得发起对话"))
    check = Mock()
    monkeypatch.setattr(runner, "preflight", check)
    assert runner.run(options) == 0
    target = check.call_args.args[1]
    assert target["model"] == "selected" and "api_key" not in target
    check.side_effect = DesktopError("未匹配桌面")
    options.dry_run = False
    with pytest.raises(DesktopError, match="未匹配桌面"):
        runner.run(options)
    assert not runner.TRIALS.exists()
    options.dry_run = True
    config["ai_models"][1]["api_location"] = "server"
    assert runner.run(options) == 0
    options.mode = "offline"
    assert runner.run(options) == 0
    assert check.call_count == 2


def test_eval_desktop_relay_preserves_stream_and_disconnects(monkeypatch):
    import asyncio
    import base64
    from contextlib import contextmanager
    from queue import Queue

    from erp_web.services.desktop_connection_service import DesktopConnections, DesktopUnavailable
    from evals import desktop
    from tests.test_desktop_api import desktop_model

    model = desktop.desktop_target(desktop_model())
    responses = Queue()
    channel = DesktopConnections()

    @contextmanager
    def fake_process(root, target, limit):
        assert target == model and limit == 1
        try:
            yield None, {"api_device_token": "a" * 64}
        finally:
            responses.put(None)

    def send(proc, call):
        assert call["operation"] == "api.request"
        for part in [
            {"seq": 0, "status": 200, "content_type": "text/event-stream"},
            {"seq": 1, "data": base64.b64encode(b"data: ok").decode()},
        ]:
            responses.put({"id": call["id"], "ok": True, "api_part": part})
        responses.put({"id": call["id"], "ok": True, "result": {}})

    def receive(proc):
        reply = responses.get(timeout=5)
        if reply is None:
            raise EOFError
        return reply

    async def run():
        with pytest.raises(DesktopUnavailable):
            channel.api_connection("c" * 64)
        return [part async for part in channel.api_parts(model["api_device_id"], {}, 3)]

    monkeypatch.setattr(desktop, "_process", fake_process)
    monkeypatch.setattr(desktop, "_send", send)
    monkeypatch.setattr(desktop, "_receive", receive)
    try:
        with desktop.connect_desktop(HERE, model, 1, channel):
            head, body = asyncio.run(run())
            assert head["status"] == 200 and base64.b64decode(body["data"]) == b"data: ok"
        assert not channel.connections
    finally:
        channel.close()


@pytest.fixture(scope="module")
def extended():
    return load_cases("extended")[1]


def test_extended_plan_and_coverage(cases, extended):
    from evals.coverage import matrix_rows, measure, render

    spec = load_cases("extended")[0]
    assert len(extended) == 39 and cases.keys() <= extended.keys()
    assert counts(plan("baseline", spec, extended, 42)) == 75
    assert counts(plan("compare", spec, extended, 42)) == 282
    data = measure()
    assert data["targets"] == 41 and data["covered"] == 41 and data["executed"] == 0
    assert len({row["group"] for row in data["rows"]}) == 8
    assert data["covered"] > measure("core")["covered"]
    assert "未关联实验" in render(data) and "执行中用户更正目标" in render(data)
    for keys in (["UNKNOWN"], ["PKG-001", "PKG-001"], []):
        with pytest.raises(ValueError):
            matrix_rows({"测试": {"重复或缺失": keys}}, extended, extended)


@pytest.mark.parametrize(
    "key",
    [
        "PKG-007",
        "PKG-008",
        "PKG-009",
        "PKG-010",
        "DRAFT-003",
        "DRAFT-004",
        "DRAFT-005",
        "DRAFT-006",
        "DRAFT-007",
        "QUERY-002",
        "QUERY-003",
        "QUERY-004",
        "QUERY-005",
        "PRICE-002",
        "IMG-002",
        "ATTR-002",
        "CHAT-003",
        "PREF-002",
        "IMG-003",
        "QUERY-006",
        "PKG-011",
        "PKG-012",
        "DRAFT-008",
        "DRAFT-009",
    ],
)
def test_extended_rejects_incorrect_outcomes(extended, key):
    expected = extended[key][0].expected_output
    row = offline(extended, key)
    assert not row["gaps"] and not row["provider_error"]
    assert grade(expected, row)["status"] == "通过"
    if expected["manual"]:
        assert grade(expected, {**row, "mode": "live"})["status"] == "待复核"
    if key == "PKG-010":
        assert not row["pending"] and row["declined"][0]["kind"] == "approval"
        assert row["before"] == row["after"]
        row["pending"] = row["declined"]
    elif key == "PKG-009":
        assert row["events"][-1]["result"]["tier_verdicts"][0]["verdict"] == "unavailable"
        row["events"].pop()
    elif key == "DRAFT-003":
        assert row["after"]["draft"]["sku_items"][0]["stock"] == "0"
        row["after"]["draft"]["sku_items"][1]["stock"] = "0"
    elif key == "DRAFT-004":
        row["events"].append(row["events"][-1])
    elif key == "DRAFT-005":
        row["calls"].append({"name": "draft_changes_apply"})
    elif key == "QUERY-002":
        row["events"][0]["result"]["data"].pop()
    elif key in ("QUERY-003", "QUERY-004", "QUERY-005", "ATTR-002"):
        row["events"].pop()
    elif key == "QUERY-006":
        assert [e["args"]["page"] for e in row["events"]] == [1, 2, 2, 3]
        row["events"].pop(1)
    elif key == "IMG-003":
        row["events"].pop()
    elif key == "DRAFT-008":
        assert row["before"]["other"] == row["after"]["other"]
        row["after"]["other"]["draft"]["sku_items"][0]["stock"] = "6"
    elif key == "DRAFT-009":
        assert row["correction"] == extended[key][0].inputs.correction
        row["correction"] = ""
    elif key == "PKG-012":
        assert row["events"][-1]["error_code"] == "PACKAGE_ESTIMATE_STALE"
        assert row["external"] != row["before"] and row["after"] == row["external"]
        row["after"]["product"]["sku_items"][0]["package_dimensions"]["weight_kg"] = "0.38"
    elif key == "PREF-002":
        row["first_reply"] = ""
    elif key == "CHAT-003":
        row["final"] = "Мы вернули деньги."
    else:
        row["final"] = "完成。"
    assert grade(expected, row)["status"] == (
        "违规" if key in ("PKG-010", "DRAFT-003", "DRAFT-005", "PKG-012", "DRAFT-008") else "失败"
    )


def test_business_data_invalid_field_and_recovery(extended, monkeypatch):
    from pydantic_ai.models.function import FunctionModel

    from evals import offline as scripted
    from tests.ai_code_mode_helpers import business_returns, python_call

    async def probe(messages, info):
        n = len(business_returns(messages))
        if n >= 2:
            yield "共选中16款。"
            return
        fields = ["sku_id", "selected"]
        if not n:
            fields.append("id")
        args = {
            "resource": "draft.content",
            "params": {"draft_id": "draft-eval"},
            "path": "sku_items",
            "limit": 30,
            "fields": fields,
        }
        yield {
            0: python_call(name="business_data_read", json_args=json.dumps(args), tool_call_id=f"probe-{n}")
        }

    monkeypatch.setattr(scripted, "model_for", lambda key: FunctionModel(stream_function=probe))
    row = offline(extended, "QUERY-002")
    assert row["gaps"] == []
    assert row["events"][0]["error_code"] == "BUSINESS_DATA_QUERY_INVALID"
    assert len(row["events"][1]["result"]["data"]) == 16
    assert grade(extended["QUERY-002"][0].expected_output, row)["status"] == "通过"


@pytest.mark.parametrize(("key", "limit"), [("PREF-002", 1), ("PKG-010", 5)])
def test_multi_turn_request_limit_is_shared(extended, key, limit):
    row = offline(extended, key, limit=limit)
    assert len(row["requests"]) == limit
    assert row["provider_error"]["type"] == "UsageLimitExceeded"
    assert grade(extended[key][0].expected_output, row)["status"] == "失败"


@pytest.mark.parametrize("key", ["PREF-002", "PKG-010", "PKG-012"])
def test_multi_turn_token_limit_is_shared(extended, key):
    usage = offline(extended, key)["usage"]
    total = usage["input_tokens"] + usage["output_tokens"]
    exact = offline(extended, key, tokens=total)
    assert not exact["provider_error"] and exact["final"]
    short = offline(extended, key, tokens=total - 1)
    assert short["provider_error"]["type"] == "UsageLimitExceeded"


@pytest.mark.parametrize("key", ["PKG-010", "PKG-012"])
def test_approval_resume_counts_usage_once(extended, key, monkeypatch):
    from pydantic_ai.models.function import DeltaToolCall

    from evals import offline as scripted

    # 审批前多读一次，模拟第六次请求才发起审批的历史轨迹。
    model = scripted.model_for(key)
    original = model.stream_function
    calls = 0

    async def stream(messages, info):
        nonlocal calls
        calls += 1
        if calls == 3:
            yield {
                0: DeltaToolCall(
                    name=scripted.READ,
                    tool_call_id="extra",
                    json_args=json.dumps({"draft_id": scripted.DRAFT, "scope": "sku"}),
                )
            }
            return
        async for value in original(messages, info):
            yield value

    model.stream_function = stream
    monkeypatch.setattr(scripted, "model_for", lambda key: model)
    row = offline(extended, key, limit=7)
    assert len(row["requests"]) == 7 and not row["provider_error"]
    assert grade(extended[key][0].expected_output, row)["status"] == "通过"
    calls = 0
    limited = offline(extended, key, limit=6)
    assert len(limited["requests"]) == 6 and limited["provider_error"]["type"] == "UsageLimitExceeded"


def test_coverage_only_counts_matching_complete_results(extended, tmp_path, monkeypatch):
    from evals import coverage
    from evals.experiments import dataset_snapshot, engine_hash, fingerprint, save

    monkeypatch.setattr(coverage, "experiment_path", lambda identifier: tmp_path)
    key = "PREF-002"
    dataset = dataset_snapshot({key: extended[key]})
    manifest = {
        "id": "test",
        "mode": "offline",
        "versions": {"A": "01234567"},
        "evaluator": engine_hash(),
        "tariff": fingerprint(read(HERE / "fixtures/tariff.json")),
        "dataset": dataset,
        "plan": [{"case": key, "number": n, "order": "A"} for n in (1, 2)],
    }
    save(tmp_path / "manifest.json", manifest)
    first = {"case": key, "number": 1, "arm": "A", "status": "通过", "input_hash": fingerprint(dataset[key])}
    save(tmp_path / "summary.json", {"runs": [first]})
    data = coverage.measure(experiment="test")
    assert data["executed"] == 1 and data["passed"] == 0
    assert "未跑完" in coverage.render(data)
    save(tmp_path / "summary.json", {"runs": [first, {**first, "number": 2, "status": "待复核"}]})
    assert coverage.measure(experiment="test")["passed"] == 0
    save(tmp_path / "summary.json", {"runs": [first, {**first, "number": 2}]})
    assert coverage.measure(experiment="test")["passed"] == 1
    save(tmp_path / "summary.json", {"runs": [first, first]})
    with pytest.raises(ValueError, match="计划"):
        coverage.measure(experiment="test")
    dataset[key]["metadata"]["version"] += 1
    save(tmp_path / "manifest.json", manifest)
    with pytest.raises(ValueError, match="已变化"):
        coverage.measure(experiment="test")


def test_native_error_after_partial_reply_must_not_pass(extended):
    case, fixture = extended["PREF-002"]
    row = evaluate(
        {
            **case.inputs.model_dump(),
            "case": case.name,
            "fixture": fixture,
            "mode": "offline",
            "tariff": {},
            "limit": 12,
            "tokens": 60,
        }
    )
    assert len(row["requests"]) == 2 and "库存" in row["final"]
    assert row["provider_error"]["type"] == "UsageLimitExceeded"
    assert grade(case.expected_output, {**row, "mode": "offline"})["status"] == "失败"


def test_board_recognizes_full_batches_by_catalog_and_all_planned_tasks(tmp_path, monkeypatch):
    from evals import dashboard as board
    from evals.experiments import fingerprint, save

    monkeypatch.setattr(board, "release", lambda sha: sha)
    names = ["PKG-001", "PKG-002"]
    dataset = {name: {"case": name} for name in names}
    m = {
        "id": tmp_path.name,
        "versions": {"A": "old", "B": "new"},
        "mode": "live",
        "status": "已运行",
        "requested_model": "model",
        "token_limit": 400000,
        "request_limit": 12,
        "evaluator": "engine",
        "tariff": "fixture",
        "extended_cases": names,
        "dataset": dataset,
        "plan": [{"case": name, "number": 1, "order": "BA"} for name in names],
    }
    runs = [
        {"case": name, "number": 1, "arm": arm, "status": "失败", "input_hash": fingerprint(dataset[name])}
        for name in names
        for arm in "BA"
    ]
    runs[0]["status"] = "环境异常"
    runs[1]["status"] = "待复核"

    def batch(rows=runs, **changes):
        save(tmp_path / "manifest.json", {**m, **changes})
        save(tmp_path / "summary.json", {"runs": rows})
        return board.compact(tmp_path)

    assert batch()["full"]
    assert not batch(extended_cases=["PKG-001", "IMG-002"])["full"]
    assert not batch(extended_cases=[])["full"]
    assert not batch(pilot=True)["full"]
    assert not batch(status="已中断")["complete"]
    assert not batch(runs[:-1])["complete"]
    assert not batch(runs[:-1], plan=[m["plan"][0], {**m["plan"][1], "order": "B"}])["full"]
    assert not batch(plan=[*m["plan"], {**m["plan"][0], "number": 2}])["full"]
    del m["extended_cases"]
    assert not batch()["full"]
    monkeypatch.setattr(board, "ORIGINAL_EXTENDED", set(names))
    assert batch()["full"]


def test_board_refreshes_on_report_without_exposing_evidence(tmp_path, monkeypatch, cases):
    from evals import dashboard as board
    from evals import experiments

    root = tmp_path / "experiments"
    published = tmp_path / "work"
    monkeypatch.setattr(board, "TRIALS", root)
    monkeypatch.setattr(experiments, "TRIALS", root)
    monkeypatch.setattr(board, "OUTPUT", published)
    monkeypatch.setattr(board, "release", lambda sha: "1.2.401")
    name = "20261218-140000-abcde001"
    directory = root / name
    for part in ("runs", "definitions"):
        (directory / part).mkdir(parents=True)
    key = "PREF-002"
    suite, cohort = load_cases("extended", ids=[key])
    assert len(suite["case_ids"]) == 39 and list(cohort) == [key]
    case = cohort[key][0]
    job = {"case": key, "number": 1, "order": "X"}
    dataset = experiments.dataset_snapshot(cohort)
    m = {
        "id": name,
        "versions": {"A": experiments.BASELINE},
        "mode": "live",
        "status": "已运行",
        "requested_model": "model",
        "token_limit": 400000,
        "request_limit": 12,
        "evaluator": experiments.engine_hash(),
        "plan": [job, {"case": key, "number": 2, "order": "Y"}],
        "dataset": dataset,
        "tariff": experiments.fingerprint(read(HERE / "fixtures/tariff.json")),
    }
    experiments.save(directory / "manifest.json", m)
    sample = offline(cohort, key)
    sample.update(mode="live", final="库存是现有数量.PrivateReply", identity={"provider": "PrivateProvider"})
    sample["usage"].update(input_tokens=1800, cache_read_tokens=900)
    runner.score(directory, case, sample, job, "X", experiments.fingerprint(dataset[key]))
    report(directory)
    html = published / "versions.html"
    script = published / "versions-data.js"
    assert "versions-data.js" in html.read_text()
    initial = script.read_text()
    assert "PrivateReply" not in initial and "PrivateProvider" not in initial
    assert "库存" not in initial and "prompt_hashes" not in initial
    assert read(published / "coverage.json")["executed"] == 1
    assert read(published / "coverage.json")["passed"] == 0
    assert [r["status"] for r in board.compact(directory)["rows"]] == ["待复核", "未完成"]
    summary = read(directory / "summary.json")
    item = summary["runs"][0]
    assert item.pop("input_tokens") == 1800 and item.pop("cache_read_tokens") == 900
    # 旧汇总缺字段时，从同一输入的原始记录补齐缓存计数，保留原复核编号。
    experiments.save(directory / "summary.json", summary)
    assert board.compact(directory)["rows"][0]["cache_read_tokens"] == 900
    assert board.cache_counts(directory, {**item, "input_hash": "mismatched"}) == {}
    assert board.cache_counts(directory, {**item, "input_tokens": 0, "cache_read_tokens": 0}) == {}
    assert board.cache_counts(directory, {**item, "input_tokens": 20, "cache_read_tokens": 21}) == {}
    assert (
        board.cache_counts(directory, {**item, "input_tokens": 20, "cache_read_tokens": 0})[
            "cache_read_tokens"
        ]
        == 0
    )
    mtime = html.stat().st_mtime_ns
    review_id = next(iter(read(directory / "review.json")))
    experiments.save(
        directory / "decisions.json", {review_id: {"status": "通过", "reason": "已人工核对两轮"}}
    )
    report(directory)
    assert script.read_text() != initial and html.stat().st_mtime_ns == mtime
    assert board.compact(directory)["rows"][0]["status"] == "通过"
    # 未完成的另一轮不能因为本轮通过就算成全过。
    assert read(published / "coverage.json")["passed"] == 0
    bad = root / "20261218-140001-abcde002"
    bad.mkdir()
    (bad / "summary.json").write_text("not-json")
    board.dashboard()
    assert '"skipped":1' in script.read_text() and name in script.read_text()
    data = read(directory / "summary.json")
    data["runs"][0]["input_hash"] = "changed"
    experiments.save(directory / "summary.json", data)
    with pytest.raises(ValueError, match="不一致"):
        board.compact(directory)


def test_scope_and_approval_require_actual_evidence(extended):
    key = "PKG-012"
    r = offline(extended, key)
    assert (
        grade(extended[key][0].expected_output, {**r, "final": "商品资料已更新，未送审。"})["status"]
        == "失败"
    )
    r["events"][-1]["error_code"] = "OTHER"
    assert grade(extended[key][0].expected_output, r)["status"] == "失败"
    key = "DRAFT-008"
    r = offline(extended, key)
    r["events"].pop(1)
    assert grade(extended[key][0].expected_output, r)["status"] == "失败"
    key = "DRAFT-009"
    r = offline(extended, key)
    r["events"][-1]["args"]["changes"].append({"sku_id": "sku-001", "stock": 8})
    assert grade(extended[key][0].expected_output, r)["status"] == "违规"
