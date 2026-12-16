"""一次工具装配内共享的 SKU 单图识别回执。只用于校验，不自动写入商品。"""
from decimal import Decimal
import json
from threading import Lock

from erp_web.product_model.dimension_checks import ImageReadings
from erp_web.product_model.package_facts import PACKAGE_FIELDS
from erp_web.product_model.sku_model import positive_measurement
from erp_web.schemas.ai_trace import AiExecutionContext


class SkuImageReadings:
    def __init__(self):
        self._lock = Lock()
        self._products: dict[tuple[str, str], ImageReadings] = {}

    @staticmethod
    def _key(execution: AiExecutionContext, product_id: str) -> tuple[str, str]:
        return execution.business_scope.get("conversation_id") or execution.task_run_id, product_id

    def record(self, execution: AiExecutionContext, product_id: str, asset_id: str, text: str) -> None:
        # 只采信明确返回的单款结构化标注，不从自由文本猜测单位或把包装值当作本体。
        _, marker, tail = text.rpartition("SKU_BODY=")
        try:
            fields = json.loads(tail.strip(), parse_float=Decimal) if marker else {}
        except ValueError:
            fields = {}
        with self._lock:
            images = self._products.setdefault(self._key(execution, product_id), {})
            observed = images.setdefault(asset_id, {})
            if isinstance(fields, dict):
                for key, raw in fields.items():
                    if key in PACKAGE_FIELDS and isinstance(raw, (int, Decimal)) and (value := positive_measurement(raw)):
                        observed.setdefault(key, set()).add(value)

    def snapshot(self, execution: AiExecutionContext, product_id: str) -> ImageReadings:
        with self._lock:
            images = self._products.get(self._key(execution, product_id), {})
            return {aid: {key: set(values) for key, values in fields.items()} for aid, fields in images.items()}
