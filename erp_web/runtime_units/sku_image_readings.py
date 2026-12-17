"""SKU 单图精读回执。跨轮只从服务端原生工具结果恢复，不从用户文字或脚本输出提取。"""
from collections.abc import Callable, Iterable
from decimal import Decimal
import hashlib
import json
import re
from threading import Lock
from typing import NamedTuple

from pydantic import TypeAdapter, ValidationError

from erp_web.product_model.common import SOURCE_IMAGE_ORIGINS, explicit_dimension_triplet
from erp_web.product_model.dimension_checks import ImageReadings, product_spec_assets
from erp_web.product_model.package_facts import EDGE_FIELDS, PACKAGE_FIELDS, dimension_group_key
from erp_web.product_model.sku_model import positive_measurement
from erp_web.schemas.ai_trace import AiExecutionContext
from erp_web.schemas.image_capabilities import ProductImageReadResult
from erp_web.schemas.product_facts import Measurement, ProductSkuFactsUpdateRequest


_SIZE_LABELS = TypeAdapter(list[dict[str, Measurement]])


class _Detail(NamedTuple):
    text: str
    version: str
    matches: dict[str, dict[str, float]]


def match_size_labels(product: dict, text: str) -> dict[str, dict[str, float]]:
    """原图提供本体数值。仅用各款原始申报交叉核对归属，不从包装补边。"""
    labels = [line.removeprefix("SKU_SIZES=") for line in text.splitlines() if line.startswith("SKU_SIZES=")]
    if len(labels) != 1:
        return {}
    try:
        sizes = _SIZE_LABELS.validate_json(labels[0])
    except ValidationError:
        return {}
    if not 2 <= len(sizes) <= len(product["sku_items"]):
        return {}
    axes = tuple(sorted(sizes[0]))
    if len(axes) < 2 or not set(axes).issubset(EDGE_FIELDS):
        return {}
    by_size = {}
    for size in sizes:
        if tuple(sorted(size)) != axes:
            return {}
        key = tuple(Decimal(str(size[k])) for k in axes)
        if key in by_size:
            return {}
        by_size[key] = size
    matched = {}
    covered = set()
    for sku in product["sku_items"]:
        snapshot = sku.get("source_snapshot") or {}
        identity = ("source_sku_id", "source_spec_id", "source_offer_id", "image_asset_id")
        if sku.get("bundle_components") or any(snapshot.get(k) and snapshot[k] != sku.get(k) for k in identity):
            continue
        if not (snapshot.get("source_sku_id") or snapshot.get("source_spec_id")
                or (snapshot.get("name") and snapshot["name"] == sku.get("name"))):
            continue
        declared = snapshot.get("supplier_package_dimensions") or snapshot.get("package_dimensions") or {}
        key = tuple(positive_measurement(declared.get(k)) for k in axes)
        if key not in by_size:
            continue
        existing = sku.get("product_dimensions") or {}
        if all(positive_measurement(existing.get(k)) in (None, value) for k, value in zip(axes, key)):
            covered.add(key)
            matched[sku["id"]] = by_size[key]
    return matched if len(covered) == len(sizes) else {}


def image_evidence_key(product: dict, item: dict, *, data: bytes | None = None, digest: str | None = None) -> str:
    """只认与原图内容一致的精读结果。改文案、价格不影响规格，换图、换款、重新绑定会失效。"""
    if digest is None:
        digest = item.get("content_sha256")
    if (not digest or item.get("origin") not in SOURCE_IMAGE_ORIGINS | {"local_upload"}
            or item.get("derived_from_id") or item.get("status") in {"empty", "failed", "error", "pending"}
            or (data is not None and hashlib.sha256(data).hexdigest() != digest)):
        return ""
    variants = [
        [row.get(k) for k in ("id", "name", "options", "image_asset_id", "bundle_components")]
        for row in product["sku_items"]
    ]
    payload = [product["product_id"], item["id"], digest, item.get("usage"), variants]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _mentions_model(text: str, model: str) -> bool:
    return bool(re.search(r"(?<![A-Za-z0-9_-])" + re.escape(model) + r"(?![A-Za-z0-9_-])", text))


class SkuImageReadings:
    def __init__(self, history: Callable[[str], Iterable[ProductImageReadResult]] | None = None,
                 digest: Callable[[dict], str] | None = None):
        self._history = history
        self._digest = digest
        self._lock = Lock()
        self._products: dict[tuple[str, str], ImageReadings] = {}
        self._flat_pack: dict[tuple[str, str], set[str]] = {}
        self._packages: dict[tuple[str, str], dict[str, dict[tuple[str, ...], str]]] = {}
        self._unbound: dict[tuple[str, str], dict[str, _Detail]] = {}

    @staticmethod
    def _key(execution: AiExecutionContext, product_id: str) -> tuple[str, str]:
        return execution.business_scope.get("conversation_id") or execution.task_run_id, product_id

    def note_unbound(self, execution: AiExecutionContext, product_id: str, asset_id: str, text: str, *,
                     product: dict | None = None) -> dict[str, dict[str, float]]:
        # 只约束本轮从多规格详情图引用的数据。用户下一轮确认的独立资料仍可按 reference 提交。
        matches = match_size_labels(product, text) if product else {}
        with self._lock:
            self._unbound.setdefault(self._key(execution, product_id), {})[asset_id] = _Detail(
                text, product["updated_at"] if product else "", matches,
            )
        return matches

    def _check_references(
        self, execution: AiExecutionContext, request: ProductSkuFactsUpdateRequest, load_product: Callable[[str], dict],
    ) -> None:
        sources = [c for c in request.changes if c.dimension_source and c.dimension_source.kind == "reference"]
        if not sources:
            return
        with self._lock:
            details = self._unbound.get(self._key(execution, request.product_id), {}).copy()
        if not details:
            return
        product = load_product(request.product_id)
        if product.get("updated_at") != request.expected_updated_at:
            return
        rows = {s["id"]: s for s in product["sku_items"]}
        groups = {}
        for change in sources:
            group = dimension_group_key(rows.get(change.sku_id, {})) or change.sku_id
            for pair in change.product_dimensions.model_dump(exclude_unset=True).items():
                groups.setdefault(pair, set()).add(group)
        for change in sources:
            basis = change.product_dimension_basis or ""
            cited = [detail for aid, detail in details.items() if aid in basis]
            repeated = any(len(groups[pair]) > 1 for pair in change.product_dimensions.model_dump(exclude_unset=True).items())
            if not cited and not repeated:
                continue
            row = rows.get(change.sku_id, {})
            if any(detail.matches for detail in cited):
                fields = change.product_dimensions.model_dump(exclude_unset=True)
                if (len(cited) != 1 or cited[0].version != product["updated_at"]
                        or change.name is not None or change.options is not None
                        or not fields.items() <= cited[0].matches.get(change.sku_id, {}).items()):
                    raise ValueError("本款与详情图核对结果不符，仅可按 SKU_MATCHES 保存本款明确标注的本体边长。")
                continue
            labels = [row.get("name"), *(value for key, value in (row.get("options") or {}).items()
                                         if key.lower() in {"型号", "规格型号", "model"})]
            if not any(isinstance(label, str) and label and _mentions_model(basis, label) and _mentions_model(detail.text, label)
                       for detail in cited for label in labels):
                raise ValueError(
                    "未绑定详情图不能改用 reference 跨规格套填。规格表须逐款列明对应型号，依据中注明图号与完整型号。"
                    "否则先保存本款有依据的字段，再按组请用户确认适用范围。"
                )

    def record(
        self, execution: AiExecutionContext, product_id: str, asset_id: str, text: str, *, spec_image: bool = False,
    ) -> None:
        # 只采信明确返回的单款结构化标注，不从自由文本猜测单位或把包装值当作本体。
        lines = [line.strip() for line in text.splitlines()]
        _, marker, tail = text.rpartition("SKU_BODY=")
        labels = [line.removeprefix("SKU_PACKAGE=").strip() for line in lines if line.startswith("SKU_PACKAGE=")]
        for label in labels:
            values = explicit_dimension_triplet(label)
            if not values:
                continue
            with self._lock:
                packages = self._packages.setdefault(self._key(execution, product_id), {})
                packages.setdefault(asset_id, {})[tuple(values.values())] = label
        try:
            body = "\n".join(line for line in tail.splitlines() if not line.strip().startswith("SKU_PACKAGE="))
            fields = json.loads(body.strip(), parse_float=Decimal) if marker else {}
        except ValueError:
            fields = {}
        self.record_fields(execution, product_id, asset_id, fields, spec_image=spec_image,
                           flat_pack="PACKING=flat_pack" in lines)

    def record_fields(self, execution: AiExecutionContext, product_id: str, asset_id: str, fields: dict, *,
                      spec_image: bool = False, flat_pack: bool = False) -> None:
        with self._lock:
            scope = self._key(execution, product_id)
            if flat_pack:
                self._flat_pack.setdefault(scope, set()).add(asset_id)
            images = self._products.setdefault(scope, {})
            observed = images.setdefault(asset_id, {})
            if isinstance(fields, dict):
                # 详情图可能有承重宣传或对照物，只认可商品自身的标注和实际称重读数。
                for key, raw in fields.items():
                    if key == "weight_kg" and spec_image and fields.get("weight_source") not in ("product_label", "scale_readout"):
                        continue
                    if key in PACKAGE_FIELDS and type(raw) in (int, float, Decimal) and (value := positive_measurement(raw)):
                        observed.setdefault(key, set()).add(value)

    def for_write(
        self, execution: AiExecutionContext, request: ProductSkuFactsUpdateRequest,
        load_product: Callable[[str], dict],
    ) -> tuple[ImageReadings, set[str], dict[str, str]]:
        pid = request.product_id
        self._check_references(execution, request, load_product)
        readings = self.snapshot(execution, pid)
        packing = self.flat_pack_assets(execution, pid)
        packages = self.package_labels(execution, pid)
        cid = execution.business_scope.get("conversation_id")
        if not self._history or not cid or not any(c.product_dimensions or c.package_image_asset_id for c in request.changes):
            return readings, packing, packages
        # 历史回执只补充本轮未精读的图。用副本复核，避免旧快照进入下一次写入。
        prior = []
        for result in self._history(cid):
            if result.product_id != pid:
                continue
            scanned = set(result.scanned_asset_ids)
            for choice in result.images:
                aid = choice.asset_id
                if aid in readings or aid not in scanned:
                    continue
                measurement = result.measurements.get(aid)
                if measurement and measurement.evidence_key:
                    prior.append((aid, measurement.evidence_key, measurement.body))
                elif result.evidence_key and len(result.images) == 1 and result.scanned_asset_ids == [aid]:
                    prior.append((aid, result.evidence_key, result.content))
        if not prior:
            return readings, packing, packages
        product = load_product(pid)
        # Store 在写锁内会再次核对这一版本及图片归属。
        if product.get("product_id") != pid or product.get("updated_at") != request.expected_updated_at:
            return readings, packing, packages
        images = {item["id"]: item for item in product["source"]["image_pool"]}
        shared = product_spec_assets(product)
        restored = SkuImageReadings()
        for aid, key, content in prior:
            item = images.get(aid)
            if not item or key != image_evidence_key(product, item, digest=self._digest(item) if self._digest else None):
                continue
            if isinstance(content, dict):
                restored.record_fields(execution, pid, aid, content, spec_image=aid in shared)
            else:
                restored.record(execution, pid, aid, content, spec_image=aid in shared)
        readings.update(restored.snapshot(execution, pid))
        packing.update(restored.flat_pack_assets(execution, pid))
        packages.update(restored.package_labels(execution, pid))
        return readings, packing, packages

    def package_labels(self, execution: AiExecutionContext, product_id: str) -> dict[str, str]:
        """整组三边取自同一回执。同图多次精读有分歧时不自动挑选。"""
        with self._lock:
            labels = self._packages.get(self._key(execution, product_id), {})
            return {aid: next(iter(values.values())) for aid, values in labels.items() if len(values) == 1}

    def flat_pack_assets(self, execution: AiExecutionContext, product_id: str) -> set[str]:
        with self._lock:
            return set(self._flat_pack.get(self._key(execution, product_id), ()))

    def snapshot(self, execution: AiExecutionContext, product_id: str) -> ImageReadings:
        with self._lock:
            images = self._products.get(self._key(execution, product_id), {})
            return {aid: {key: set(values) for key, values in fields.items()} for aid, fields in images.items()}
