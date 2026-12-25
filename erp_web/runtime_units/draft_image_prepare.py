"""草稿套图准备：保护人工内容、预设直出/主 AI 规划、缺图 SKU 补画与原生图片批次复用。"""

from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from uuid import NAMESPACE_URL, uuid4, uuid5

from erp_web.product_model.bundle_model import is_bundle_sku
from erp_web.product_model.draft_image_model import draft_image_refs_from_pool, normalize_draft_image_refs
from erp_web.product_model.image_preparation import (
    evaluate_image_set_batch, image_batch_source, image_bindings, image_content_fingerprint, image_preparation_status,
)
from erp_web.release_guard import release_guard
from erp_web.runtime_units.image_pool import append_images_to_product_pool
from erp_web.runtime_units.market_capability_support import assert_target_mutable
from erp_web.schemas.image_capabilities import (
    DraftImageSetApplyRequest,
    DraftImageSetApplyResult,
    DraftImagesPrepareResult,
    MissingSkuFactItem,
)
from erp_web.schemas.image_sets import MAX_IMAGE_SET_REFERENCES
from erp_web.schemas.requests import RequestValidationError
from erp_web.services import image_set_service, image_translate_service
from erp_web.services.ai_model_errors import safe_model_error_text
from erp_web.services.ai_run_cancellation import check_cancellation
from erp_web.services.capability_errors import BusinessCapabilityError
from erp_web.services.external_request_context import request_operation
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
    # 生成期间可能发生组合重配、子件换图或规格更名，不能将旧画面应用到新规格。
    relevant = active | {
        component["sku_id"] for sku in product.get("sku_items", []) if sku["id"] in active
        for component in sku.get("bundle_components") or ()
    }
    facts = {
        sku["id"]: (sku.get("name"), sku.get("options"), sku.get("bundle_components"), sku.get("image_asset_id"))
        for sku in product.get("sku_items", []) if sku["id"] in relevant
    }
    return image_content_fingerprint(product, draft), draft.get("platform"), draft.get("language"), active, locations, facts


def _load(products, draft_id):
    draft = products.draft_record(draft_id)
    if not draft:
        raise BusinessCapabilityError("DRAFT_NOT_FOUND", "草稿不存在。")
    return products.load_product_from_index(draft["product_id"], ""), draft


LARGE_IMAGE_BATCH_THRESHOLD = 20
MAX_AUTO_IMAGE_BATCH_THRESHOLD = 60


def auto_image_batch_threshold(bundle_sku_page_count: int) -> int:
    """基础上限 20 张 + 组合 SKU 图张数动态上调，并以 60 张兜底。"""
    return min(
        MAX_AUTO_IMAGE_BATCH_THRESHOLD,
        LARGE_IMAGE_BATCH_THRESHOLD + max(0, int(bundle_sku_page_count)),
    )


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
        or bool(prev_plan.allow_main_image_text) != bool(plan.allow_main_image_text)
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


def _batch_confirmation(request, fingerprint):
    """仅补图的确认须绑定原范围，不能被整套重绘沿用或把已核准复用的图改为付费生成。"""
    if request.scope != "sku_only":
        return fingerprint
    scope = request.model_dump_json(exclude={"expected_fingerprint", "confirm_large_batch", "decision"})
    return sha256(f"{fingerprint}:{scope}".encode()).hexdigest()


def _check_bundle_images(request, product, groups, missing_ids):
    """同款多件装的原图可能已展示整盒。核实后直接绑定，不能根据起订量猜画面。"""
    skus = {sku["id"]: sku for sku in product.get("sku_items", [])}
    checks = {check.sku_id: check for check in request.sku_source_checks}
    reuse = {}
    pending = []
    for group in groups:
        if not group.get("is_bundle"):
            continue
        for sid in group["sku_ids"]:
            components = skus[sid].get("bundle_components") or []
            if sid not in missing_ids or len(components) != 1:
                continue
            component = components[0]
            asset = skus.get(component["sku_id"], {}).get("image_asset_id")
            if not asset or asset not in group["candidate_reference_ids"]:
                continue
            quantity = int(component["quantity"])
            check = checks.pop(sid, None)
            if not check:
                pending.append(MissingSkuFactItem(
                    group_key=group["group_key"], sku_ids=[sid], names=[skus[sid].get("name") or sid],
                    options_summary=f"核对子件原图是否已展示 {quantity} 份。{group['options_summary']}",
                    candidate_reference_ids=[asset],
                ))
            elif check.asset_id != asset or (check.reuse and check.shown_quantity != quantity):
                raise BusinessCapabilityError("SKU_SOURCE_MISMATCH", "子件原图或画面数量与当前组合不符，请重新核对。")
            elif check.reuse:
                reuse[sid] = asset
    if checks:
        raise BusinessCapabilityError("SKU_SOURCE_MISMATCH", "原图复用仅适用于本草稿已选、启用、缺图的同款组合。")
    return reuse, pending


def _save_sku_images(products, product, draft, assets):
    """仅合入缺失的 SKU 覆盖，保留已经核定的共用图决策，不把补图当作整套完成。"""
    bound = dict(image_bindings(product, draft)["skus"])
    if any(sid not in bound or bound[sid] for sid in assets):
        raise BusinessCapabilityError("DRAFT_IMAGES_CHANGED", "补图目标已有图片或已取消勾选，未替换任何图片。")
    changed = deepcopy(draft)
    for row in changed["sku_items"]:
        if row["sku_id"] in assets:
            row.setdefault("overrides", {})["image_asset_id"] = assets[row["sku_id"]]
    state = image_preparation_status(product, draft)
    fingerprint = image_content_fingerprint(product, changed)
    preparation = {}
    if state["status"] in {"kept", "generated"}:
        preparation = {**draft["image_preparation"], "fingerprint": fingerprint}
    _, error, _ = products.save_draft_content(changed, image_preparation=preparation)
    if error:
        raise BusinessCapabilityError("DRAFT_SAVE_FAILED", error["error"])
    return fingerprint


def prepare_draft_images(request, *, context, operation_key="", handoff_fingerprint=""):
    products = context.products
    draft_id = request.draft_id
    store = context.image_batches
    sku_only = request.scope == "sku_only"
    reuse = {}
    arguments = request.model_dump_json()
    batch_id = "draft_image_prepare_" + (uuid5(NAMESPACE_URL, operation_key).hex if operation_key else uuid4().hex)
    with store.lock, products.mutation_scope({"draft_id": draft_id}):
        product, draft = _load(products, draft_id)
        for target in [draft, *draft.get("target_sites", [])]:
            assert_target_mutable(target)
        recorded = store.preparation(batch_id, arguments=arguments)
        if recorded:
            return recorded
        state = image_preparation_status(product, draft)
        fingerprint = state["fingerprint"]
        if handoff_fingerprint and handoff_fingerprint != fingerprint:
            raise BusinessCapabilityError("DRAFT_IMAGES_CHANGED", "交接后草稿图片已变化，请重新核对需要生成的图片。")
        expected = _batch_confirmation(request, fingerprint) if request.confirm_large_batch else fingerprint
        if (request.decision != "auto" or request.confirm_large_batch) and request.expected_fingerprint != expected:
            raise BusinessCapabilityError("DRAFT_IMAGES_CHANGED", "当前图片与确认时不一致，请重新读取图片状态后决定。")
        previous_job = store.latest_preparation(draft_id)
        if previous_job and previous_job.status == "queued":
            if request.decision == "auto" and previous_job.fingerprint == fingerprint:
                # 防止同一草稿的整套任务被误认作本次仅补图的回执。
                try:
                    return store.preparation(previous_job.batch_id, arguments=arguments)
                except RequestValidationError:
                    pass
            raise BusinessCapabilityError("DRAFT_IMAGES_BUSY", "草稿有套图任务正在处理，请先核对原批次。")
        if not sku_only and request.decision == "auto" and state["status"] in {"kept", "generated"}:
            return _response(draft_id, fingerprint, state["status"], "继续使用当前图片，内容准备无需重复执行；发布资源仍需独立检查。")
        if not sku_only and request.decision == "auto" and state["status"] == "needs_confirmation":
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
        pending_set = pending_image_set_summary(store, product, draft)
        if request.decision == "auto" and pending_set and pending_set["terminal"] and pending_set["source"] == "manual":
            manual_batch = store.get(pending_set["batch_id"])
            return _response(
                draft_id,
                fingerprint,
                "needs_confirmation",
                (
                    f"该草稿已有手动生成的套图（批次 {pending_set['batch_id']}，"
                    f"成功 {pending_set['success']}/{pending_set['total']} 张），尚未应用到草稿。"
                    "可直接调用 draft_image_set_apply 将已生成套图应用到草稿，或向用户确认保留现图 / 重新生成；不会自动重新生成或计费。"
                ),
                batch=manual_batch,
            )

        sources = [] if sku_only else _common_references(context.paths.app_dir, product, draft)
        if not sku_only and request.mode == "preset_direct" and not sources:
            return _response(draft_id, fingerprint, "needs_selection", "没有可用的共用参考图，请采集或上传一张可读取且不超过 20 MB 的商品图。")
        if request.mode == "custom_plan" and not request.custom_pages:
            raise BusinessCapabilityError("IMAGE_PLAN_PAGES_REQUIRED", "custom_plan 模式需要提供由 AI 策划的 custom_pages 逐页方案。")

        if request.scope == "common_only":
            all_sku_ids: list[str] = []
            effective_specs = []
        else:
            inspection = image_set_service.inspect_draft_sku_images(context.paths.app_dir, product, draft)
            covered_by_specs = {sid for spec in request.sku_visual_specs for sid in spec.sku_ids}
            bindings = image_bindings(product, draft)
            bound_sku_ids = {sid for sid, asset in bindings["skus"] if asset}
            missing_groups = inspection["missing_with_facts"] + inspection["missing_needs_visual_fact"]
            missing_ids = {sid for group in missing_groups for sid in group["sku_ids"]}
            if sku_only:
                # 失效或本机读不到的已有绑定也要保护，不能误判为授权替换。
                missing_ids -= bound_sku_ids
                if not covered_by_specs <= missing_ids:
                    raise BusinessCapabilityError("SKU_IMAGE_SCOPE_INVALID", "外观描述只能包含已选、启用且未绑定图片的 SKU。")
                reuse, pending = _check_bundle_images(request, product, inspection["missing_with_facts"], missing_ids)
                if covered_by_specs.intersection(reuse):
                    raise BusinessCapabilityError("SKU_IMAGE_SCOPE_INVALID", "同款 SKU 不能同时复用原图和指定合成。")
                if pending:
                    return _response(
                        draft_id, fingerprint, "needs_sku_visual_facts",
                        "先用 product_image_read 核对子件原图的型号、件数与配件，按 sku_source_checks 逐款回传。"
                        "符合时 reuse=true 并填 shown_quantity，否则 reuse=false 再合成。无需重做共用图。",
                        missing_skus=pending,
                    )
            needs_facts = missing_ids - covered_by_specs
            uncovered_ambiguous = [
                MissingSkuFactItem(
                    group_key=group["group_key"],
                    sku_ids=[sid for sid in group["sku_ids"] if sid in needs_facts],
                    names=group["names"],
                    options_summary=group["options_summary"],
                    candidate_reference_ids=group["candidate_reference_ids"],
                )
                for group in inspection["missing_needs_visual_fact"]
                if any(sid in needs_facts for sid in group["sku_ids"])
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

            auto_missing_sku_ids = [
                sid
                for group in inspection["missing_with_facts"]
                for sid in group["sku_ids"]
                if sid in needs_facts and sid not in reuse
            ]
            all_sku_ids = auto_missing_sku_ids if sku_only else list(dict.fromkeys([*sorted(bound_sku_ids), *auto_missing_sku_ids]))
            effective_specs = list(request.sku_visual_specs)
            if sku_only and not all_sku_ids and not effective_specs:
                if reuse:
                    fingerprint = _save_sku_images(products, product, draft, reuse)
                return DraftImagesPrepareResult(
                    draft_id=draft_id, status="kept", fingerprint=fingerprint, reused_sku_count=len(reuse),
                    message=f"已复用 {len(reuse)} 款原图，无需生成。共用图和已有 SKU 图保持不变。",
                    missing_skus=uncovered_ambiguous,
                )
        config = context.config.load_app_config()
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

        if sku_only:
            planned = {sid for page in plan.pages for sid in page.sku_ids}
            if any(page.scope != "sku" for page in plan.pages) or planned != set(all_sku_ids) | covered_by_specs:
                raise BusinessCapabilityError("SKU_IMAGE_SCOPE_INVALID", "生成计划与待补图 SKU 范围不一致，未提交。")
        synthesized_count = sum(1 for page in plan.pages if page.scope == "sku" and page.sku_source_mode == "synthesized")
        bundle_sku_ids = {
            str(sku.get("id") or "")
            for sku in product.get("sku_items", [])
            if is_bundle_sku(sku)
        }
        common_n = sum(1 for page in plan.pages if page.scope != "sku")
        bundle_sku_n = sum(
            1 for page in plan.pages
            if page.scope == "sku" and any(sid in bundle_sku_ids for sid in page.sku_ids)
        )
        regular_sku_n = len(plan.pages) - common_n - bundle_sku_n
        threshold = auto_image_batch_threshold(bundle_sku_n)
        if len(plan.pages) > threshold and not request.confirm_large_batch:
            breakdown = (
                f"共用主图 {common_n} 张 + 普通 SKU 图 {regular_sku_n} 张 + 组合 SKU 图 {bundle_sku_n} 张"
                if bundle_sku_n
                else f"共用主图 {common_n} 张 + SKU 图 {regular_sku_n} 张"
            )
            limit_note = (
                f"单次自动提交兜底上限（{MAX_AUTO_IMAGE_BATCH_THRESHOLD} 张）"
                if threshold >= MAX_AUTO_IMAGE_BATCH_THRESHOLD
                else f"单次自动提交上限（{threshold} 张，基础 {LARGE_IMAGE_BATCH_THRESHOLD} 张 + 组合 SKU {bundle_sku_n} 张）"
                if bundle_sku_n
                else f"单次自动提交上限（{threshold} 张）"
            )
            dedup_hint = (
                "请先核查普通 SKU 是否存在同外观/同原图未去重导致的重复生成；"
                if common_n + regular_sku_n > LARGE_IMAGE_BATCH_THRESHOLD
                else ""
            )
            action = (
                "仅确认补缺失 SKU 图，保留 sku_only 和原参数，传 confirm_large_batch=true，expected_fingerprint 用本次返回的 fingerprint。"
                if sku_only else
                "请向用户确认仅生成共用主图（传 scope='common_only'）或全量生成（传 confirm_large_batch=true 与 expected_fingerprint）。"
            )
            return _response(
                draft_id,
                _batch_confirmation(request, fingerprint),
                "needs_confirmation",
                f"共 {len(plan.pages)} 张（{breakdown}），超过{limit_note}。{dedup_hint}{action}",
                synthesized_sku_count=synthesized_count,
                planned_count=len(plan.pages),
            )

        try:
            require_model_platform(config, "image.translate", require_model=True)
        except ImageDesktopRequired as exc:
            raise ImageDesktopRequired(str(exc), fingerprint=fingerprint) from None
        except RequestValidationError as exc:
            raise BusinessCapabilityError(exc.error_code, str(exc)) from None
        retained_items = _reusable_batch_items(store, product, draft_id, fingerprint, plan)
        pending_count = len(plan.pages) - len(retained_items)
        reuse_note = f"，复用上次已完成 {len(retained_items)} 张、待补画 {pending_count} 张" if retained_items else ""
        summary_msg = (
            f"套图已按预设直出提交（共 {len(plan.pages)} 张，含 {synthesized_count} 张缺图 SKU 规格合成图{reuse_note}），可以继续准备其他资料。"
            if synthesized_count
            else f"套图已提交（共 {len(plan.pages)} 张{reuse_note}），可以继续准备其他资料。"
        )
        if sku_only:
            summary_msg = f"仅补缺图，提交 {len(plan.pages)} 张{reuse_note}，另有 {len(reuse)} 款将复用原图。保留共用图及已有 SKU 图。"
        queued = DraftImagesPrepareResult(
            draft_id=draft_id, status="queued", batch_id=batch_id,
            fingerprint=fingerprint, message=summary_msg,
            planned_count=len(plan.pages),
            synthesized_sku_count=synthesized_count,
        )
        store.start_preparation(queued, arguments)

    def generate():
        # 后台套图任务独立于触发它的单轮 AI 对话或 HTTP 请求生命周期：
        # 必须剥离父 request_operation 的 deadline_at 与外部请求上限，
        # 避免多草稿长耗时生图撞上对话总超时而集体熔断；账号空间与桌面连接上下文仍经 copy_context 保留。
        with request_operation(
            "draft_image_prepare",
            operation_id=batch_id,
            trigger="background",
            detach=True,
        ):
            try:
                result = _generate(
                    request, context, product, draft, plan, fingerprint, batch_id, config,
                    synthesized_count, reuse=reuse, retained_items=retained_items,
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
    request, context, product, draft, plan, fingerprint, batch_id, config, synthesized_count, *, reuse, retained_items=None,
):
    products = context.products
    draft_id = request.draft_id
    check_cancellation()
    reference_ids = {rid for page in plan.pages for rid in page.source_image_ids}
    reference_ids.update(reuse.values())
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
        prompt=("仅补缺失 SKU 图：" if request.scope == "sku_only" else "为草稿生成共用主图和 SKU 套图：") + plan.style,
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
        results = {item.source_id: item.result_asset_ids[0] for item in batch.items}
        sku_assets = {sid: results[page.key] for page in plan.pages if page.scope == "sku" for sid in page.sku_ids}
        if request.scope == "sku_only":
            fingerprint = _save_sku_images(products, latest_product, latest, {**reuse, **sku_assets})
            return _response(
                draft_id, fingerprint, "generated",
                f"已为 {len(sku_assets)} 款应用新图，复用 {len(reuse)} 款原图。共用图及已有 SKU 图未改动，请核对合成图外观。",
                batch=batch, synthesized_sku_count=synthesized_count,
            ).model_copy(update={"reused_sku_count": len(reuse)})
        changed = deepcopy(latest)
        common_pages = [page for page in plan.pages if page.scope == "common"]
        if common_pages:
            changed["images"] = [
                {"asset_id": results[page.key], "role": page.role, "order": index}
                for index, page in enumerate(common_pages)
            ]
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


def pending_image_set_summary(image_batches, product: dict, draft: dict) -> dict | None:
    """返回当前草稿尚未完全应用或仍在生成的最新套图摘要；已应用或无可应用页时返回 None。"""
    if image_batches is None:
        return None
    draft_id = str(draft.get("draft_id") or "").strip()
    if not draft_id:
        return None
    batch = image_batches.latest_image_set_for_draft(draft_id)
    if batch is None or batch.image_set is None:
        return None
    info = evaluate_image_set_batch(product, draft, batch)
    if info["already_applied"]:
        return None
    if info["terminal"] and info["applicable_count"] == 0:
        return None
    return {
        "batch_id": info["batch_id"],
        "source": info["source"],
        "terminal": info["terminal"],
        "total": info["total"],
        "success": info["success"],
        "failed": info["failed"],
        "unknown_count": info["unknown_count"],
        "applicable_common_count": info["applicable_common_count"],
        "applicable_sku_count": info["applicable_sku_count"],
        "already_applied": False,
    }


def _batch_list_summary(product: dict, draft: dict, batch) -> dict:
    info = evaluate_image_set_batch(product, draft, batch)
    return {
        "batch_id": info["batch_id"],
        "draft_id": info["batch_draft_id"],
        "source": info["source"],
        "created_at": info["created_at"],
        "terminal": info["terminal"],
        "total": info["total"],
        "success": info["success"],
        "failed": info["failed"],
        "unknown_count": info["unknown_count"],
        "already_applied": info["already_applied"],
        "applicable_common_count": info["applicable_common_count"],
        "applicable_sku_count": info["applicable_sku_count"],
    }


def inspect_draft_image_set(context, draft_id: str, *, batch_id: str = "") -> dict:
    """读取草稿最近一次（或指定）已生成套图批次的完整页面、应用状态与同商品可用批次列表。"""
    draft = context.products.draft_record(draft_id)
    if not draft:
        raise ValueError("草稿不存在")
    product = context.products.load_product_from_index(draft["product_id"], "")
    latest_any = context.image_batches.latest_for_draft(draft_id)
    draft_busy = bool(latest_any and context.image_batches.blocks_changes(latest_any))
    if batch_id:
        batch = context.image_batches.get(batch_id)
        if not batch or batch.image_set is None or batch.product_id != product["product_id"]:
            raise ValueError("未找到属于当前商品的指定套图批次")
    else:
        batch = context.image_batches.latest_image_set_for_draft(draft_id)
    draft_batches = [
        _batch_list_summary(product, draft, row)
        for row in context.image_batches.list_image_sets_for_draft(draft_id, limit=10)
    ]
    product_batches = [
        _batch_list_summary(product, draft, row)
        for row in context.image_batches.list_image_sets_for_product(product["product_id"], limit=10)
        if row.draft_id != draft_id
    ]
    base = {
        "draft_id": draft_id,
        "product_id": product["product_id"],
        "updated_at": str(draft.get("updated_at") or ""),
        "draft_busy": draft_busy,
        "has_image_set": batch is not None,
        "batches": draft_batches,
        "product_batches": product_batches,
    }
    if batch is None:
        return {
            **base,
            "batch_id": "",
            "batch_draft_id": "",
            "source": "",
            "created_at": "",
            "style": "",
            "preset_id": "",
            "aspect_ratio": "",
            "terminal": True,
            "total": 0,
            "completed": 0,
            "queued": 0,
            "running": 0,
            "success": 0,
            "failed": 0,
            "unknown_count": 0,
            "already_applied": False,
            "applicable_common_count": 0,
            "applicable_sku_count": 0,
            "applicable_count": 0,
            "unselected_sku_pages": [],
            "pages": [],
        }
    evaluated = evaluate_image_set_batch(product, draft, batch)
    return {**base, **evaluated, "updated_at": str(draft.get("updated_at") or "")}


def apply_draft_image_set(
    request: DraftImageSetApplyRequest,
    *,
    context,
) -> DraftImageSetApplyResult:
    """将已生成（手动工作台或对话）套图批次应用到草稿的共用主图和 SKU 图片覆盖。"""
    products = context.products
    store = context.image_batches
    draft_id = request.draft_id

    with store.lock, products.mutation_scope({"draft_id": draft_id}):
        product, draft = _load(products, draft_id)
        for target in [draft, *draft.get("target_sites", [])]:
            assert_target_mutable(target)
        try:
            store.assert_draft_idle(draft_id)
        except RequestValidationError as exc:
            raise BusinessCapabilityError(exc.error_code or "DRAFT_IMAGES_BUSY", str(exc)) from None

        if request.batch_id:
            batch = store.get(request.batch_id)
            if not batch or batch.image_set is None:
                raise BusinessCapabilityError("IMAGE_SET_NOT_FOUND", f"未找到套图批次：{request.batch_id}")
            if batch.product_id != product["product_id"]:
                raise BusinessCapabilityError("IMAGE_SET_BATCH_MISMATCH", "指定套图批次不属于当前草稿对应的商品。")
            if store.blocks_changes(batch):
                raise BusinessCapabilityError("DRAFT_IMAGES_BUSY", "指定套图批次仍在生成中，请等任务结束后再应用。")
        else:
            batch = store.latest_image_set_for_draft(draft_id)
            if not batch or batch.image_set is None:
                raise BusinessCapabilityError(
                    "IMAGE_SET_NOT_FOUND",
                    "当前草稿没有已生成的套图批次；请先在工作台或对话中生成套图，或通过 draft.image_set 查看同商品其他草稿的套图批次。",
                )

        plan = batch.image_set
        source = image_batch_source(batch)
        pages_by_key = {page.key: page for page in plan.pages}
        items_by_key = {item.source_id: item for item in batch.items}
        pool_ids = {
            str(item.get("id") or "")
            for item in product.get("source", {}).get("image_pool", [])
            if isinstance(item, dict) and item.get("id") and str(item.get("status") or "").lower() != "empty"
        }
        selected_sku_ids = {row["sku_id"] for row in draft.get("sku_items", []) if row.get("selected")}

        if request.page_keys:
            requested_keys = list(dict.fromkeys(request.page_keys))
            unknown_keys = [key for key in requested_keys if key not in pages_by_key]
            if unknown_keys:
                raise BusinessCapabilityError(
                    "IMAGE_SET_PAGE_NOT_FOUND",
                    f"套图批次中不存在页面：{', '.join(unknown_keys)}",
                )
            selected_pages = [pages_by_key[key] for key in requested_keys]
            if request.scope == "common_only" and any(page.scope != "common" for page in selected_pages):
                raise BusinessCapabilityError("IMAGE_SET_SCOPE_CONFLICT", "scope=common_only 时不能传入 SKU 页面。")
            if request.scope == "sku_only" and any(page.scope != "sku" for page in selected_pages):
                raise BusinessCapabilityError("IMAGE_SET_SCOPE_CONFLICT", "scope=sku_only 时不能传入共用主图页面。")
            not_ready = []
            for page in selected_pages:
                item = items_by_key.get(page.key)
                if not item or item.status != "success" or item.outcome_unknown or not item.result_asset_ids:
                    not_ready.append(page.key)
            if not_ready:
                raise BusinessCapabilityError(
                    "IMAGE_SET_PAGE_NOT_READY",
                    f"指定的套图页面未生成成功，无法应用：{', '.join(not_ready)}",
                )
            candidate_pages = selected_pages
            skipped_page_keys: list[str] = []
        else:
            if request.scope == "common_only":
                scoped_pages = [page for page in plan.pages if page.scope == "common"]
            elif request.scope == "sku_only":
                scoped_pages = [page for page in plan.pages if page.scope == "sku"]
            else:
                scoped_pages = list(plan.pages)
            if not scoped_pages:
                raise BusinessCapabilityError("IMAGE_SET_NO_APPLICABLE_PAGES", "该套图批次在指定范围内没有可应用的页面。")
            succeeded_pages = []
            failed_details = []
            skipped_page_keys = []
            for page in scoped_pages:
                item = items_by_key.get(page.key)
                if item and item.status == "success" and not item.outcome_unknown and item.result_asset_ids:
                    succeeded_pages.append(page)
                else:
                    skipped_page_keys.append(page.key)
                    failed_details.append({
                        "key": page.key,
                        "title": page.title,
                        "scope": page.scope,
                        "status": item.status if item else "failed",
                        "outcome_unknown": bool(item.outcome_unknown) if item else False,
                        "error": item.error if item else "缺少生成结果",
                    })
            if not succeeded_pages:
                raise BusinessCapabilityError(
                    "IMAGE_SET_NO_APPLICABLE_PAGES",
                    "该套图批次没有已成功生成的图片可应用。",
                )
            if failed_details and not request.allow_partial:
                raise BusinessCapabilityError(
                    "IMAGE_SET_PARTIAL",
                    (
                        f"套图批次 {batch.conversation_id} 有 {len(failed_details)} 页未生成成功"
                        f"（已成功 {len(succeeded_pages)} 页）。请向用户确认是否仅应用已成功页面（传 allow_partial=true 或指定 page_keys）。"
                    ),
                    details={
                        "batch_id": batch.conversation_id,
                        "success_page_keys": [page.key for page in succeeded_pages],
                        "failed_pages": failed_details,
                    },
                )
            candidate_pages = succeeded_pages

        results: dict[str, str] = {}
        missing_assets: list[str] = []
        for page in candidate_pages:
            asset_id = items_by_key[page.key].result_asset_ids[0]
            if asset_id not in pool_ids:
                missing_assets.append(page.title or page.key)
            else:
                results[page.key] = asset_id
        if missing_assets:
            raise BusinessCapabilityError(
                "IMAGE_SET_ASSET_MISSING",
                f"以下套图页面对应的生成素材已不在商品素材池中，无法应用：{'、'.join(missing_assets)}",
            )

        applied_common_pages = [page for page in candidate_pages if page.scope == "common"]
        applied_sku_pages = []
        sku_assets: dict[str, str] = {}
        skipped_sku_ids: list[str] = []
        unselected_pages: list[str] = []

        for page in candidate_pages:
            if page.scope != "sku":
                continue
            active_skus = [sid for sid in page.sku_ids if sid in selected_sku_ids]
            missing_skus = [sid for sid in page.sku_ids if sid not in selected_sku_ids]
            if missing_skus:
                if not request.allow_partial:
                    unselected_pages.append(page.key)
                    skipped_sku_ids.extend(missing_skus)
                    continue
                skipped_sku_ids.extend(missing_skus)
                if not active_skus:
                    skipped_page_keys.append(page.key)
                    continue
            if not active_skus:
                unselected_pages.append(page.key)
                continue
            applied_sku_pages.append(page)
            for sid in active_skus:
                sku_assets[sid] = results[page.key]

        skipped_sku_ids = list(dict.fromkeys(skipped_sku_ids))
        if unselected_pages and not request.allow_partial:
            raise BusinessCapabilityError(
                "IMAGE_SET_SKU_NOT_SELECTED",
                (
                    "部分套图 SKU 页面对应的规格已取消勾选或不在当前草稿中，尚未应用图片。"
                    "请先确认规格勾选，或传 allow_partial=true / 指定 page_keys 仅应用仍勾选的规格。"
                ),
                details={
                    "batch_id": batch.conversation_id,
                    "affected_page_keys": unselected_pages,
                    "unselected_sku_ids": skipped_sku_ids,
                },
            )
        if not applied_common_pages and not applied_sku_pages:
            raise BusinessCapabilityError("IMAGE_SET_NO_APPLICABLE_PAGES", "指定范围内没有可应用到当前草稿的套图页面。")

        changed = deepcopy(draft)
        if applied_common_pages:
            changed["images"] = normalize_draft_image_refs([
                {
                    "asset_id": results[page.key],
                    "role": "main" if index == 0 else ("detail" if page.role == "main" else page.role),
                    "order": index,
                }
                for index, page in enumerate(applied_common_pages)
            ])
        if sku_assets:
            for row in changed.get("sku_items", []):
                if row["sku_id"] in sku_assets:
                    row.setdefault("overrides", {})["image_asset_id"] = sku_assets[row["sku_id"]]

        prepared = image_content_fingerprint(product, changed)
        all_batch_succeeded = all(
            item.status == "success" and not item.outcome_unknown and bool(item.result_asset_ids)
            for item in batch.items
        )
        plan_has_sku = any(page.scope == "sku" for page in plan.pages)
        mark_prepared = (
            all_batch_succeeded
            and not skipped_sku_ids
            and bool(applied_common_pages)
            and (not plan_has_sku or bool(applied_sku_pages))
        )
        next_image_prep = (
            {"mode": "generated", "fingerprint": prepared, "batch_id": batch.conversation_id}
            if mark_prepared
            else {}
        )

        existing_images = normalize_draft_image_refs(draft.get("images"))
        images_changed = changed.get("images") != existing_images
        skus_changed = changed.get("sku_items") != draft.get("sku_items")
        existing_prep = draft.get("image_preparation") or {}
        prep_changed = (existing_prep != next_image_prep) if mark_prepared else (bool(existing_prep) and (images_changed or skus_changed))

        applied_page_keys = [page.key for page in applied_common_pages] + [page.key for page in applied_sku_pages]
        applied_sku_ids = list(sku_assets.keys())
        if not images_changed and not skus_changed and not prep_changed:
            saved_draft = draft
            was_changed = False
        else:
            saved_result, error, _ = products.save_draft_content(
                changed,
                image_preparation=next_image_prep if (mark_prepared or images_changed or skus_changed) else None,
            )
            if error:
                raise BusinessCapabilityError("DRAFT_SAVE_FAILED", error["error"])
            saved_draft = saved_result.get("draft") if isinstance(saved_result, dict) else changed
            was_changed = True

        status_info = image_preparation_status(product, saved_draft)
        parts = []
        if applied_common_pages:
            parts.append(f"共用主图 {len(applied_common_pages)} 张")
        if applied_sku_pages:
            parts.append(f"SKU 图 {len(applied_sku_pages)} 张（覆盖 {len(applied_sku_ids)} 个规格）")
        summary_target = "、".join(parts)
        if not was_changed:
            message = f"该套图批次（{summary_target}）已在当前草稿生效，无需重复写入。"
        elif skipped_page_keys or skipped_sku_ids:
            message = f"已应用部分套图到草稿（{summary_target}），原图仍保留在素材池；存在跳过页面或未勾选规格，请按需核对。"
        else:
            message = f"已将套图应用到草稿（{summary_target}），原图保留在素材池；发布资源（水印与上传）仍需独立预检或发布时自动完成。"

        return DraftImageSetApplyResult(
            draft_id=draft_id,
            product_id=product["product_id"],
            batch_id=batch.conversation_id,
            source=source,
            changed=was_changed,
            updated_at=str(saved_draft.get("updated_at") or ""),
            applied_common_count=len(applied_common_pages),
            applied_sku_count=len(applied_sku_pages),
            applied_sku_ids=applied_sku_ids,
            applied_page_keys=applied_page_keys,
            skipped_page_keys=list(dict.fromkeys(skipped_page_keys)),
            skipped_sku_ids=skipped_sku_ids,
            image_preparation_status=str(status_info.get("status") or ""),
            fingerprint=str(status_info.get("fingerprint") or prepared),
            message=message,
        )
