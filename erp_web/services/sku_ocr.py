"""个人空间内的原图 OCR 缓存，按当前商品关联投影，不修改商品或草稿。"""
from pathlib import Path
from tempfile import NamedTemporaryFile
import unicodedata

from pydantic import TypeAdapter, ValidationError

from erp_web.product_model.ocr_candidates import ocr_candidates
from erp_web.schemas.sku_ocr import (
    OCR_VERSION, LineInput, OcrLine, OcrReceipts, SkuOcrQuery, SkuOcrResult, SkuOcrRow,
)
from erp_web.services.image_media_service import file_content_sha256
from erp_web.services.image_source import source_image_path
from erp_web.services.local_urls import file_url
from erp_web.services.sku_originals import SkuOriginals, is_original


_LINES = TypeAdapter(list[LineInput])


class SkuOcrCache:
    def __init__(self, paths):
        self.originals = SkuOriginals(paths)
        self._root = paths.app_dir
        self._images = paths.images_dir.resolve()
        self._cache = paths.cache_dir / "sku-ocr" / OCR_VERSION

    def _file(self, digest: str) -> Path:
        return self._cache / digest[:2] / (digest + ".json")

    def _read(self, digest: str) -> list[OcrLine] | None:
        try:
            lines = _LINES.validate_json(self._file(digest).read_bytes())
            return [line.model_dump() for line in lines]
        except (OSError, ValidationError):
            return None

    def _originals(self, product: dict, wanted: set[str]) -> dict[str, tuple[str, Path]]:
        pool = {}
        for item in product["source"]["image_pool"]:
            aid = item.get("id")
            if aid in wanted:
                # ID 重复时拒绝猜测归属。
                pool[aid] = item if aid not in pool else None
        found = {}
        for aid, item in pool.items():
            if not item or not is_original(item):
                continue
            try:
                local = source_image_path(self._root, item)
                path = local or self.originals.cached(item)
                if (path and path.is_relative_to(self._images)
                        and path.suffix.lower() in {".jpg", ".jpeg", ".webp", ".png"}
                        and 0 < path.stat().st_size <= 32 * 1024 * 1024):
                    digest = file_content_sha256(path)
                    if local or not item.get("content_sha256") or item["content_sha256"] == digest:
                        found[aid] = (digest, path)
            except (OSError, ValueError):
                continue
        return found

    @staticmethod
    def _bindings(product: dict) -> dict[str, str]:
        return {row["id"]: row.get("image_asset_id") or "" for row in product["sku_items"]
                if not row.get("bundle_components")}

    def rows(self, product: dict, *, include_urls=False, query: SkuOcrQuery | None = None) -> list[SkuOcrRow]:
        bindings = self._bindings(product)
        if query is not None and query.sku_ids is not None:
            selected = query.selected_sku_ids(bindings)
            bindings = {sid: aid for sid, aid in bindings.items() if sid in selected}
        originals = self._originals(product, set(bindings.values()) - {""})
        cached = {}
        rows = []
        for sid, aid in bindings.items():
            row: SkuOcrRow = dict(sku_id=sid, asset_id=aid, sha256="", image_url="",
                                 status="unavailable", match_text="", lines=[], candidates={})
            rows.append(row)
            if aid not in originals:
                continue
            digest, path = originals[aid]
            row["sha256"] = digest
            if digest not in cached:
                cached[digest] = self._read(digest)
            lines = cached[digest]
            if lines is None:
                row["status"] = "pending"
                if include_urls:
                    row["image_url"] = file_url(path, v=digest[:12])
            else:
                # 仅供比对跨行款名。数值仍按独立原文行及置信度判读，不能拼接相邻数字。
                text = unicodedata.normalize("NFKC", "".join(line["text"] for line in lines))
                row.update(status="ready" if lines else "empty", match_text="".join(text.split()),
                           lines=lines, candidates=ocr_candidates(lines))
        return rows

    def save(self, product: dict, request: OcrReceipts) -> None:
        bindings = self._bindings(product)
        originals = self._originals(product, {item.asset_id for item in request.items})
        for item in request.items:
            if (product["product_id"] != request.product_id or bindings.get(item.sku_id) != item.asset_id
                    or item.asset_id not in originals or originals[item.asset_id][0] != item.sha256):
                raise ValueError("SKU 关联或原图内容已变更，请重新读取商品。")
        for item in request.items:
            path = self._file(item.sha256)
            path.parent.mkdir(parents=True, exist_ok=True)
            # 只持久化源文字。派生参数始终按当前规则重新解释。
            temp = NamedTemporaryFile(dir=path.parent, delete=False)
            pending = Path(temp.name)
            try:
                with temp:
                    temp.write(_LINES.dump_json(item.lines))
                pending.replace(path)
            finally:
                pending.unlink(missing_ok=True)


def product_ocr(context, request) -> SkuOcrResult:
    product = context.products.find_indexed_product(request.product_id, include_drafts=False)
    if not product:
        raise FileNotFoundError("商品不存在")
    return {"version": OCR_VERSION, "product_id": request.product_id, "updated_at": product["updated_at"],
            "rows": context.sku_ocr.rows(product, include_urls=request.include_urls, query=request)}
