"""草稿套图准备：保护人工内容、预设直出/主 AI 规划、缺图 SKU 补画与原生图片批次复用。"""

from __future__ import annotations

from copy import deepcopy
from uuid import NAMESPACE_URL, uuid4, uuid5

from erp_web.product_model.draft_image_model import draft_image_refs_from_pool
from erp_web.product_model.image_preparation import image_bindings, image_content_fingerprint, image_preparation_status
from erp_web.release_guard import release_guard
from erp_web.runtime_units.image_pool import append_images_to_product_pool
from erp_web.runtime_units.market_capability_support import assert_target_mutable
from erp_web.schemas.image_capabilities import DraftImagesPrepareResult, MissingSkuFactItem
from erp_web.schemas.image_sets import MAX_IMAGE_SET_REFERENCES
from erp_web.schemas.requests import RequestValidationError
from erp_web.services import image_set_service, image_translate_service
from erp_web.services.ai_model_errors import safe_model_error_text
from erp_web.services.ai_run_cancellation import check_cancellation
from erp_web.services.capability_errors import BusinessCapabilityError
from erp_web.services.image_batch_service import run_image_batch
from erp_web.services.operation_availability import ImageDesktopRequired, require_model_platform


def _common_references(app_dir, product, draft):
    pool = {item["id"]: item for item in product.get("source", {}).get("image_pool", [])}
    refs = draft.get("images") or []

    def usable(item):
        path = image_set_service.reference_path(app_dir, item)
        return path is not None and 0 < path.stat().st_size <= image_translate_service.MAX_PROVIDER_IMAGE_BYTES

    if refs:
        refs = [ref for ref in refs if ref["asset_id"] in pool and usable(pool[ref["asset_id"]])]
    else:
        sku_assets = {row.get("image_asset_id") for row in product.get("sku_items", [])}
        sku_assets.update(asset for _, asset in image_bindings(product, draft, selected_only=False)["skus"])
        candidates = [item for item in pool.values()
                      if item["id"] not in sku_assets and not item.get("is_sku") and not item.get("sku")
                      and (not item.get("platforms") or draft["platform"] in item["platforms"])
                      and usable(item)]
        refs = draft_image_refs_from_pool({"source": {"image_pool": candidates}}, draft["platform"])

    # 每种用途先选一张，余下名额按草稿顺序补齐。
    by_role = {}
    extras = []
    for ref in refs:
        item = pool[ref["asset_id"]]
        role = ref["role"]
        if role in by_role:
            extras.append(item)
        else:
            by_role[role] = item
    primary = [by_role.pop("main")] if "main" in by_role else []
    return [*primary, *by_role.values(), *extras][:MAX_IMAGE_SET_REFERENCES]


def _generation_inputs(product, draft, reference_ids):
    # 同一素材 ID 可以重新导入。只保护本批真正使用的素材、目标和已选规格。
    selected = {row["sku_id"] for row in draft.get("sku_items", []) if row.get("selected")}
    active = {sku["id"] for sku in product.get("sku_items", []) if sku["id"] in selected and sku.get("active", True)}
    locations = {
        item["id"]: (item.get("path") or item.get("local_path"), item.get("content_sha256"))
        for item in product.get("source", {}).get("image_pool", []) if item["id"] in reference_ids
    }
    return image_content_fingerprint(product, draft), draft.get("platform"), draft.get("language"), active, locations


def _load(products, draft_id):
    draft = products.draft_record(draft_id)
    if not draft:
        raise BusinessCapabilityError("DRAFT_NOT_FOUND", "草稿不存在。")
    return products.load_product_from_index(draft["product_id"], ""), draft


LARGE_IMAGE_BATCH_THRESHOLD = 20


def _response(
    draft_id,
    fingerprint,
    status,
    message,
    batch=None,
    *,
    synthesized_sku_count=0,
    missing_skus=None,
    planned_count=0,
):
    return DraftImagesPrepareResult(
        draft_id=draft_id, status=status, fingerprint=fingerprint, message=message,
        batch_id=batch.conversation_id if batch else "",
        planned_count=planned_count or (len(batch.items) if batch else 0),
        generated_count=sum(item.status == "success" for item in batch.items) if batch else 0,
        failed_count=sum(item.status == "failed" for item in batch.items) if batch else 0,
        synthesized_sku_count=synthesized_sku_count,
        missing_skus=list(missing_skus or []),
    )


def _reusable_batch_items(store, product, draft_id: str, fingerprint: str, plan) -> dict:
    """若同草稿同指纹的上一次未完成批次中已有部分成功页且参数一致，则直接复用不再重画。"""
    previous = store.latest_for_draft(draft_id)
    if (
        previous is None
        or previous.preparation_fingerprint != fingerprint
        or previous.image_set is None
        or store.blocks_changes(previous)
    ):
        return {}
    # 上一批已全部成功时（用户显式要求重做），不复用旧结果。
    if not any(item.status != "success" or item.outcome_unknown for item in previous.items):
        return {}
    prev_plan = previous.image_set
    if (
        prev_plan.style != plan.style
        or prev_plan.user_prompt != plan.user_prompt
        or prev_plan.preset_id != plan.preset_id
        or prev_plan.aspect_ratio != plan.aspect_ratio
    ):
        return {}
    pool_ids = {item["id"] for item in product.get("source", {}).get("image_pool", []) if item.get("id")}
    prev_pages = {page.key: page for page in prev_plan.pages}
    cur_pages = {page.key: page for page in plan.pages}
    retained = {}
    for item in previous.items:
        if item.status != "success" or item.outcome_unknown or not item.result_asset_ids:
            continue
        if item.result_asset_ids[0] not in pool_ids:
            continue
        prev_page = prev_pages.get(item.source_id)
        cur_page = cur_pages.get(item.source_id)
        if prev_page is None or cur_page is None:
            continue
        if (
            prev_page.source_image_ids == cur_page.source_image_ids
            and prev_page.prompt == cur_page.prompt
            and prev_page.visual_description == cur_page.visual_description
            and prev_page.sku_source_mode == cur_page.sku_source_mode
        ):
            retained[item.source_id] = item
    return retained


def prepare_draft_images(request, *, context, operation_key="", handoff_fingerprint=""):
    products = context.products
    draft_id = request.draft_id
    store = context.image_batches
    batch_id = "draft_image_prepare_" + (uuid5(NAMESPACE_URL, operation_key).hex if operation_key else uuid4().hex)
    with store.lock, products.mutation_scope({"draft_id": draft_id}):
        product, draft = _load(products, draft_id)
        for target in [draft, *draft.get("target_sites", [])]:
            assert_target_mutable(target)
        recorded = store.preparation(batch_id, arguments=request.model_dump_json())
        if recorded:
            return recorded
        state = image_preparation_status(product, draft)
        fingerprint = state["fingerprint"]
        if handoff_fingerprint and handoff_fingerprint != fingerprint:
            raise BusinessCapabilityError("DRAFT_IMAGES_CHANGED", "交接后草稿图片已变化，请重新核对需要生成的图片。")
        if (request.decision != "auto" or request.confirm_large_batch) and request.expected_fingerprint != fingerprint:
            raise BusinessCapabilityError("DRAFT_IMAGES_CHANGED", "当前图片与确认时不一致，请重新读取图片状态后决定。")
        previous_job = store.latest_preparation(draft_id)
        if previous_job and previous_job.status == "queued":
            if request.decision == "auto" and previous_job.fingerprint == fingerprint:
                return previous_job
            raise BusinessCapabilityError("DRAFT_IMAGES_BUSY", "草稿有套图任务正在处理，请先核对原批次。")
        if request.decision == "auto" and state["status"] in {"kept", "generated"}:
            return _response(draft_id, fingerprint, state["status"], "继续使用当前图片，内容准备无需重复执行；发布资源仍需独立检查。")
        if request.decision == "auto" and state["status"] == "needs_confirmation":
            return _response(draft_id, fingerprint, "needs_confirmation", "当前图片有手动修改或已有加工结果。请确认保留当前图片，还是重新生成共用主图和 SKU 整套图片；默认保留，其他草稿准备可继续。")
        context.image_batches.assert_draft_idle(draft_id)
        if request.decision == "keep":
            _, error, _ = products.save_draft_content(
                {"draft_id": draft_id, "updated_at": draft["updated_at"]},
                image_preparation={"mode": "kept", "fingerprint": fingerprint},
            )
            if error:
                raise BusinessCapabilityError("DRAFT_SAVE_FAILED", error["error"])
            return _response(draft_id, fingerprint, "kept", "已采用当前图片；后续仅检查上传、水印与发布链接。")
        if (request.decision == "auto" and previous_job and previous_job.fingerprint == fingerprint
                and previous_job.status == "failed"):
            return previous_job
        previous = context.image_batches.latest_for_draft(draft_id)
        if request.decision == "auto" and previous and previous.preparation_fingerprint == fingerprint:
            return _response(draft_id, fingerprint, "failed", "已有本组图片的套图任务，请核对原结果或明确重做；不会自动重新生成或计费。", batch=previous)

        config = context.config.load_app_config()
        try:
            require_model_platform(config, "image.translate", require_model=True)
        except ImageDesktopRequired as exc:
            raise ImageDesktopRequired(str(exc), fingerprint=fingerprint) from None
        except RequestValidationError as exc:
            raise BusinessCapabilityError(exc.error_code, str(exc)) from None

        sources = _common_references(context.paths.app_dir, product, draft)
        if request.mode == "preset_direct" and not sources:
            return _response(draft_id, fingerprint, "needs_selection", "没有可用的共用参考图，请采集或上传一张可读取且不超过 20 MB 的商品图。")
        if request.mode == "custom_plan" and not request.custom_pages:
            raise BusinessCapabilityError("IMAGE_PLAN_PAGES_REQUIRED", "custom_plan 模式需要提供由 AI 策划的 custom_pages 逐页方案。")

        if request.scope == "common_only":
            all_sku_ids: list[str] = []
            effective_specs = []
        else:
            inspection = image_set_service.inspect_draft_sku_images(context.paths.app_dir, product, draft)
            covered_by_specs = {sid for spec in request.sku_visual_specs for sid in spec.sku_ids}
            uncovered_ambiguous = [
                MissingSkuFactItem(
                    group_key=group["group_key"],
                    sku_ids=group["sku_ids"],
                    names=group["names"],
                    options_summary=group["options_summary"],
                    candidate_reference_ids=group["candidate_reference_ids"],
                )
                for group in inspection["missing_needs_visual_fact"]
                if any(sid not in covered_by_specs for sid in group["sku_ids"])
            ]
            if uncovered_ambiguous and not request.skip_ambiguous_missing_skus:
                names = "、".join(name for item in uncovered_ambiguous for name in item.names[:3])
                return _response(
                    draft_id,
                    fingerprint,
                    "needs_sku_visual_facts",
                    f"以下已选 SKU 缺少独立原图且规格名不足以确认外观（{names}）。请先用 product_image_read 查看商品来源原图，再用 sku_visual_specs 传入外观描述与基准参考图 ID 重新提交；若原图与资料均无法确认，请向用户询问。",
                    missing_skus=uncovered_ambiguous,
                )

            bindings = image_bindings(product, draft)
            # 已绑独立原图的 SKU + 事实明确可自动合成的缺图 SKU，均纳入同批套图。
            bound_sku_ids = [sid for sid, asset in bindings["skus"] if asset]
            auto_missing_sku_ids = [
                sid
                for group in inspection["missing_with_facts"]
                for sid in group["sku_ids"]
                if sid not in covered_by_specs
            ]
            all_sku_ids = list(dict.fromkeys([*bound_sku_ids, *auto_missing_sku_ids]))
            effective_specs = list(request.sku_visual_specs)
        try:
            if request.mode == "custom_plan":
                plan = image_set_service.build_custom_image_set(
                    app_dir=context.paths.app_dir,
                    config=config,
                    product=product,
                    draft=draft,
                    custom_pages=list(request.custom_pages),
                    sku_ids=all_sku_ids,
                    sku_visual_specs=effective_specs,
                    preset_id=request.preset_id,
                    style=request.style,
                    prompt=request.prompt,
                    include_missing_skus=request.scope != "common_only",
                )
            else:
                plan = image_set_service.build_preset_image_set(
                    app_dir=context.paths.app_dir,
                    config=config,
                    product=product,
                    draft=draft,
                    sources=sources,
                    sku_ids=all_sku_ids,
                    sku_visual_specs=effective_specs,
                    preset_id=request.preset_id,
                    common_strategy=request.common_strategy,
                    count=request.count,
                    prompt=request.prompt,
                    include_missing_skus=request.scope != "common_only",
                )
        except ValueError as exc:
            raise BusinessCapabilityError("IMAGE_SET_PLAN_INVALID", str(exc)) from None

        synthesized_count = sum(1 for page in plan.pages if page.scope == "sku" and page.sku_source_mode == "synthesized")
        if len(plan.pages) > LARGE_IMAGE_BATCH_THRESHOLD and not request.confirm_large_batch:
            common_n = sum(1 for page in plan.pages if page.scope != "sku")
            sku_n = len(plan.pages) - common_n
            return _response(
                draft_id,
                fingerprint,
                "needs_confirmation",
                (
                    f"该草稿套图规模较大，共 {len(plan.pages)} 张（共用主图 {common_n} 张 + SKU 图 {sku_n} 张），"
                    f"超过单次自动提交上限（{LARGE_IMAGE_BATCH_THRESHOLD} 张）。"
                    f"请向用户确认：仅生成共用主图（传 scope='common_only'），或明确确认全量生成（传 confirm_large_batch=true 与 expected_fingerprint）。"
                ),
                synthesized_sku_count=synthesized_count,
                planned_count=len(plan.pages),
            )

        retained_items = _reusable_batch_items(store, product, draft_id, fingerprint, plan)
        pending_count = len(plan.pages) - len(retained_items)
        reuse_note = f"，复用上次已完成 {len(retained_items)} 张、待补画 {pending_count} 张" if retained_items else ""
        summary_msg = (
            f"套图已按预设直出提交（共 {len(plan.pages)} 张，含 {synthesized_count} 张缺图 SKU 规格合成图{reuse_note}），可以继续准备其他资料。"
            if synthesized_count
            else f"套图已提交（共 {len(plan.pages)} 张{reuse_note}），可以继续准备其他资料。"
        )
        queued = DraftImagesPrepareResult(
            draft_id=draft_id, status="queued", batch_id=batch_id,
            fingerprint=fingerprint, message=summary_msg,
            planned_count=len(plan.pages),
            synthesized_sku_count=synthesized_count,
        )
        store.start_preparation(queued, request.model_dump_json())

    def generate():
        try:
            result = _generate(
                request, context, product, draft, plan, fingerprint, batch_id, config,
                synthesized_count, retained_items=retained_items,
            )
        except Exception as exc:
            result = _response(
                draft_id, fingerprint, "failed",
                safe_model_error_text(str(exc)) or "图片准备失败。",
                batch=store.get(batch_id),
                synthesized_sku_count=synthesized_count,
                planned_count=len(plan.pages),
            )
        store.finish_preparation(result.model_copy(update={"batch_id": batch_id}))

    try:
        release_guard.start_thread("图片批次", "draft-image-prepare", generate)
    except Exception:
        store.finish_preparation(queued.model_copy(update={"status": "failed", "message": "套图任务未能启动。"}))
        raise
    return queued


def _generate(
    request, context, product, draft, plan, fingerprint, batch_id, config, synthesized_count, *, retained_items=None,
):
    products = context.products
    draft_id = request.draft_id
    check_cancellation()
    reference_ids = {rid for page in plan.pages for rid in page.source_image_ids}
    inputs = _generation_inputs(product, draft, reference_ids)
    pages = {page.key: page for page in plan.pages}

    def process(source):
        result = image_set_service.generate_page(
            app_dir=context.paths.app_dir, config=config, product=product, draft=draft,
            plan=plan, page=pages[source["id"]],
        )
        for item in result.get("imagePoolItems", []):
            item["raw"] = {**item.get("raw", {}), "image_content_actor": "agent"}
        return result

    def persist(result):
        with products.mutation_scope({"product_id": product["product_id"]}):
            latest, _ = _load(products, draft_id)
            products.save_product(append_images_to_product_pool(latest, result["imagePoolItems"]))

    def before_create():
        check_cancellation()
        with products.mutation_scope({"draft_id": draft_id}):
            latest_product, latest = _load(products, draft_id)
            for target in [latest, *latest.get("target_sites", [])]:
                assert_target_mutable(target)
            if _generation_inputs(latest_product, latest, reference_ids) != inputs:
                raise BusinessCapabilityError("DRAFT_IMAGES_CHANGED", "草稿图片在准备期间已更新，未启动图片生成，请重新读取。")
            context.image_batches.assert_draft_idle(draft_id)

    has_pending = any(page.key not in (retained_items or {}) for page in plan.pages)
    workers = image_translate_service.check_batch_connection(context.paths.app_dir, config) if has_pending else 1
    slot_scope = image_translate_service.batch_slot_scope(context.paths.app_dir, config)
    check_cancellation()
    run_image_batch(
        store=context.image_batches, app_dir=context.paths.app_dir,
        product_id=product["product_id"], draft_id=draft_id, request_id=batch_id,
        prompt=f"为草稿生成共用主图和 SKU 套图：{plan.style}",
        sources=[{"id": page.key} for page in plan.pages], process=process, persist=persist,
        image_set=plan, retained_items=retained_items, preparation_fingerprint=fingerprint,
        before_create=before_create, max_workers=workers, slot_scope=slot_scope,
    )
    batch = context.image_batches.get(batch_id)
    if any(item.status != "success" or item.outcome_unknown for item in batch.items):
        reason = next((item.error for item in batch.items if item.error), "")
        return _response(
            draft_id, fingerprint, "failed",
            f"套图未全部生成，已保留当前图片。{reason}",
            batch=batch, synthesized_sku_count=synthesized_count,
        )
    check_cancellation()
    with context.image_batches.lock, products.mutation_scope({"draft_id": draft_id}):
        check_cancellation()
        latest_product, latest = _load(products, draft_id)
        for target in [latest, *latest.get("target_sites", [])]:
            assert_target_mutable(target)
        if _generation_inputs(latest_product, latest, reference_ids) != inputs:
            return _response(
                draft_id, fingerprint, "failed",
                "图片在生成期间已变化，生成结果已保留在素材池，未替换当前图片。",
                batch=batch, synthesized_sku_count=synthesized_count,
            )
        changed = deepcopy(latest)
        results = {item.source_id: item.result_asset_ids[0] for item in batch.items}
        common_pages = [page for page in plan.pages if page.scope == "common"]
        if common_pages:
            changed["images"] = [
                {"asset_id": results[page.key], "role": page.role, "order": index}
                for index, page in enumerate(common_pages)
            ]
        sku_assets = {sid: results[page.key] for page in plan.pages if page.scope == "sku" for sid in page.sku_ids}
        for row in changed["sku_items"]:
            if row["sku_id"] in sku_assets:
                row.setdefault("overrides", {})["image_asset_id"] = sku_assets[row["sku_id"]]
        prepared = image_content_fingerprint(latest_product, changed)
        _, error, _ = products.save_draft_content(changed, image_preparation={
            "mode": "generated", "fingerprint": prepared, "batch_id": batch_id,
        })
        if error:
            raise BusinessCapabilityError("DRAFT_SAVE_FAILED", error["error"])
    fingerprint = prepared
    note = (
        f"已生成并采用共用主图及 SKU 套图（其中 {synthesized_count} 张由商品基准图按规格事实合成，建议核对外观），原图保留在素材池；发布资源仍需独立准备。"
        if synthesized_count
        else "已生成并采用共用主图及 SKU 套图，原图保留在素材池；发布资源仍需独立准备。"
    )
    return _response(draft_id, fingerprint, "generated", note, batch=batch, synthesized_sku_count=synthesized_count)
