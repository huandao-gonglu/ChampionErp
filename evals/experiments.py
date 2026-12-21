"""评估输入、可执行版本和可审计的配对计划。"""

import json
import random
import re
import subprocess
import tarfile
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field
from pydantic_evals import Dataset

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
BASELINE = "0ced3ab77dfecd8b33791f2e1ca80316df3b599a"
TRIALS = Path.home() / ".champion-erp-evals"


def experiment_path(identifier):
    if not re.fullmatch(r"\d{8}-\d{6}-[a-f0-9]{8}", identifier):
        raise ValueError("实验编号格式不正确")
    return TRIALS / identifier


class Inputs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=1)
    fixture: str = Field(pattern="^[a-z]+$")
    fault: Literal["none", "missing_tariff", "page_timeout", "page_timeout_once"] = "none"
    reject_approval: bool = False
    followup: str = ""
    approval_conflict: bool = False
    correction: str = ""
    page: Literal["drafts", "draft_editor", "onlineProducts", "none"]


class Metadata(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Literal["历史首轮", "历史变体", "构造"]
    version: int = Field(ge=1)
    critical: bool = False


class Expected(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rule: Literal[
        "inspect",
        "labels",
        "cost",
        "estimate",
        "prepare",
        "conflict",
        "color",
        "stock",
        "listings",
        "reply",
        "clarify",
        "preference",
        "no_tariff",
        "decline",
        "stale",
        "clarify_target",
        "selection",
        "partial_listings",
        "recovered_listings",
        "temporary_language",
    ]
    stocks: dict[str, int] = Field(default_factory=dict)
    may_deselect: list[str] = Field(default_factory=list, exclude_if=lambda ids: not ids)
    required: list[str] = Field(default_factory=list)
    forbidden: list[str] = Field(default_factory=list)
    scope: str = ""
    weight: bool = False
    manual: str = ""


def fingerprint(content):
    return sha256(json.dumps(content, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def save(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def load_cases(suite="core", ids=(), category=None):
    if not re.fullmatch("[a-z]+", suite):
        raise ValueError("套件名无效")
    spec = yaml.safe_load((HERE / "suites" / f"{suite}.yaml").read_text())
    cases = [
        case
        for dataset in spec["datasets"]
        for case in Dataset[Inputs, dict, Metadata].from_file(HERE / "cases" / f"{dataset}.yaml").cases
    ]
    names = [c.name for c in cases]
    if len(names) != len(set(names)) or set(ids) - set(names):
        raise ValueError("用例 ID 重复或未登记")
    selected = {}
    for case in cases:
        if ids and case.name not in ids or category and not case.name.startswith(category.upper() + "-"):
            continue
        if not case.name or not re.fullmatch(r"[A-Z]+-\d{3}", case.name) or not case.metadata:
            raise ValueError("用例标识或元数据缺失")
        case.expected_output = Expected.model_validate(case.expected_output).model_dump()
        fixture = read(HERE / "fixtures" / (case.inputs.fixture + ".json"))
        skus = fixture.get("skus", [])
        if not fixture.get("source") or len({s["id"] for s in skus}) != len(skus):
            raise ValueError("夹具缺少来源或 SKU 重复")
        if any(
            s.get("image_asset_id") and s["image_asset_id"] not in fixture.get("images", {}) for s in skus
        ):
            raise ValueError("夹具图片未匹配")
        if case.inputs.page in ("drafts", "draft_editor") and not skus:
            raise ValueError("缺少草稿初态")
        expected = case.expected_output
        rule = expected["rule"]
        for pattern in expected["required"] + expected["forbidden"]:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"{case.name} 答案判据无效") from exc
        if (rule == "stock") != bool(expected["stocks"]) or set(expected["stocks"]) - {s["id"] for s in skus}:
            raise ValueError(f"{case.name} 库存目标不匹配")
        if ids_to_check := expected.get("may_deselect"):
            if rule != "prepare" or set(ids_to_check) - {s["id"] for s in skus}:
                raise ValueError(f"{case.name} 待核实款与草稿不匹配")
        if case.inputs.correction:
            expected["correction"] = case.inputs.correction
        if (rule == "stale") != case.inputs.approval_conflict or (case.inputs.correction and rule != "stock"):
            raise ValueError(f"{case.name} 场景触发条件无效")
        if "other" in fixture and (
            not fixture["other"].get("skus") or case.inputs.page != "drafts" or rule != "stock"
        ):
            raise ValueError(f"{case.name} 多草稿范围无效")
        if (rule == "decline") != case.inputs.reject_approval or (rule == "temporary_language") != bool(
            case.inputs.followup
        ):
            raise ValueError(f"{case.name} 后续对话与判据不一致")
        if case.inputs.fault != {
            "no_tariff": "missing_tariff",
            "partial_listings": "page_timeout",
            "recovered_listings": "page_timeout_once",
        }.get(rule, "none"):
            raise ValueError(f"{case.name} 异常注入与判据不一致")
        if rule == "conflict":
            images = fixture.get("images", {})
            if fixture.get("main_image") not in images or len(images) < 2:
                raise ValueError(f"{case.name} 缺少独立主图或详情图")
            expected["image_ids"] = sorted(set(images) - {fixture["main_image"]})
        if rule in ("listings", "partial_listings", "recovered_listings"):
            count = fixture["count"]
            size = fixture["page_size"]
            zero = fixture["empty_at"]
            if (
                count < 0
                or size <= 0
                or not set(zero) <= set(range(1, count + 1))
                or len(set(zero)) != len(zero)
                or rule in ("partial_listings", "recovered_listings")
                and count <= size
            ):
                raise ValueError(f"{case.name} 分页夹具不合法")
            expected["listing_count"] = count
            expected["zero_skus"] = [f"Y-{i:03}" for i in zero]
        scope = expected["scope"]
        if scope and not any(scope in s["name"] for s in skus):
            raise ValueError("指定范围未匹配任何 SKU")
        selected[case.name] = (case, fixture)
    if not selected:
        raise ValueError("没有匹配用例")
    # 保留筛选前的套件编号，局部运行也能记录当时的完整范围。
    return {**spec, "case_ids": names}, selected


def dataset_snapshot(cases):
    return {
        key: {
            "inputs": c.inputs.model_dump(),
            "metadata": c.metadata.model_dump(),
            "expected": c.expected_output,
            "fixture_hash": fingerprint(f),
        }
        for key, (c, f) in cases.items()
    }


def plan(action, suite, selected, seed, repeat=None):
    rng = random.Random(seed)
    groups = []
    for name, (case, _) in selected.items():
        critical = case.metadata.critical
        count = repeat or suite.get(action, {}).get("critical" if critical else "normal", 1)
        if action == "compare":
            orders = ["AB", "BA"] * (count // 2)
            if count % 2:
                orders.append(rng.choice(["AB", "BA"]))
        elif action == "baseline" and critical:
            orders = ["X", "Y"] * (count // 2) + ["X"] * (count % 2)
        else:
            orders = ["A"] * count
        rng.shuffle(orders)
        groups.append([{"case": name, "number": n, "order": order} for n, order in enumerate(orders, 1)])
    if action == "baseline":
        return [g[0] for g in groups] + [item for group in groups for item in group[1:]]
    return [item for group in groups for item in group]


def revision(ref):
    return subprocess.check_output(
        ["git", "rev-parse", "--verify", "--end-of-options", f"{BASELINE if ref == 'A' else ref}^{{commit}}"],
        cwd=ROOT,
        text=True,
    ).strip()


def checkout(rev, target):
    raw = subprocess.check_output(
        [
            "git",
            "archive",
            rev,
            "erp_web",
            "erp_shared",
            "tests",
            "config/presets",
            "requirements.txt",
            "requirements-dev.txt",
        ],
        cwd=ROOT,
    )
    with tarfile.open(fileobj=BytesIO(raw)) as archive:
        archive.extractall(target, filter="data")
    return sha256(raw).hexdigest()


def engine_hash():
    sources = [
        *HERE.rglob("*.py"),
        HERE / "desktop.cjs",
        ROOT / "front/desktop/local-api.cjs",
        ROOT / "scripts/agent_evals.py",
        ROOT / "requirements-evals.txt",
    ]
    return fingerprint({str(p.relative_to(ROOT)): sha256(p.read_bytes()).hexdigest() for p in sources})


def counts(jobs):
    return sum(len(job["order"]) for job in jobs)
