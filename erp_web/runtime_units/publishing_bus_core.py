# -*- coding: utf-8 -*-
from __future__ import annotations

from erp_web.services.external_request_context import current_task_origin, request_operation

import copy
import hmac
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import copy_context
from typing import Any, Callable, Protocol

from erp_web.release_guard import release_guard
from erp_web.marketplaces.publisher import PublishAdapterError
from erp_web.product_model.task_queue_model import project_publish_submission, publish_can_retry
from erp_web.schemas.image_hosting import ImageHostingError
from erp_web.schemas.publish import (
    PublishJobPlatformSummary,
    PublishJobMarketResultSummary,
    PublishJobSiteToSellSummary,
    PublishJobSummary,
)

from .image_pool_core import (
    materialize_payload_images,
    payload_needs_image_materialization,
    verify_pending_payload_sources,
)
from .publish_confirmation import (
    canonical_publish_digest,
    resolve_publish_store_binding,
)
from .publish_context import PreparedPublishContext, prepare_publish_context
from .publish_result_confirmation import PublishResultConfirmation


class PublishingAdapter(Protocol):
    def resolve_category(self, product: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
        ...

    def required_attributes_missing(
        self,
        context: PreparedPublishContext,
        config: dict[str, Any],
    ) -> list[str]:
        ...

    def publish(self, product: dict[str, Any], platform: str, config: dict[str, Any]) -> dict[str, Any]:
        ...

    def validate_payload(
        self,
        payload: Any,
        config: dict[str, Any],
        *,
        allow_pending_images: bool = False,
    ) -> list[Any]:
        ...

    def publish_payload(
        self,
        payload: dict[str, Any],
        config: dict[str, Any],
    ) -> dict[str, Any]:
        ...


class PublishingJobStore(Protocol):
    """Persistence contract implemented by ``erp_web.db.ErpDatabase``."""

    def create_publish_job(
        self,
        state: dict[str, Any],
    ) -> tuple[dict[str, Any], bool]:
        """原子保存新幂等映射；键已存在时返回绑定的任务。"""
        ...

    def save_publish_job(self, state: dict[str, Any]) -> None:
        ...

    def load_publish_job(self, job_id: str) -> dict[str, Any]:
        ...

    def load_publish_job_by_idempotency_key(
        self,
        idempotency_key: str,
    ) -> dict[str, Any]:
        ...

    def list_pending_publish_jobs(self) -> list[dict[str, Any]]:
        ...

    def list_publish_jobs(
        self,
        *,
        limit: int = 50,
        cursor: str = "",
        platform: str = "",
        product_id: str = "",
    ) -> tuple[list[dict[str, Any]], str]:
        ...


class PublishIdempotencyConflictError(RuntimeError):
    """可信幂等键被用于不同的发布事实。"""

    code = "PUBLISH_IDEMPOTENCY_CONFLICT"

    def __init__(self) -> None:
        super().__init__("发布幂等键已绑定到不同的商品、平台、目标或发布确认。")


class PublishApprovalBindingError(RuntimeError):
    """持久化的人工确认与 worker 即将外发的事实不再一致。"""

    code = "PUBLISH_APPROVAL_BINDING_INVALID"


ACTIVE_JOB_STATUSES = frozenset({"pending", "queued", "running", "retrying"})
SUCCESS_JOB_STATUSES = frozenset(
    {"success", "finished", "published", "real_publish_success"}
)
FAILED_JOB_STATUSES = frozenset(
    {"failed", "error", "blocked", "real_publish_failed"}
)
OUTCOME_UNKNOWN_JOB_STATUS = "outcome_unknown"
PARTIAL_JOB_STATUS = "partial"


def _publish_job_display_status(state: dict[str, Any]) -> str:
    raw_platforms = (
        state.get("platforms") if isinstance(state.get("platforms"), dict) else {}
    )
    platform_states = [
        item
        for item in raw_platforms.values()
        if isinstance(item, dict)
    ]
    statuses = {
        str(item.get("status") or item.get("stage") or "").strip().lower()
        for item in platform_states
    }
    if statuses & ACTIVE_JOB_STATUSES:
        if statuses <= {"pending", "queued"}:
            return "queued"
        return "running"
    if "pending_confirmation" in statuses:
        return "pending_confirmation"
    if "interrupted" in statuses:
        return "interrupted"
    if "needs_attention" in statuses:
        return "needs_attention"
    if OUTCOME_UNKNOWN_JOB_STATUS in statuses:
        return OUTCOME_UNKNOWN_JOB_STATUS
    if PARTIAL_JOB_STATUS in statuses:
        return PARTIAL_JOB_STATUS

    has_success = bool(statuses & SUCCESS_JOB_STATUSES)
    has_failure = bool(statuses & FAILED_JOB_STATUSES)
    if has_success and has_failure:
        return "partial"
    if has_failure:
        return "failed"
    if has_success and statuses <= SUCCESS_JOB_STATUSES:
        return "success"

    root_status = str(state.get("status") or "").strip().lower()
    if root_status in ACTIVE_JOB_STATUSES:
        return "queued" if root_status in {"pending", "queued"} else "running"
    if root_status == OUTCOME_UNKNOWN_JOB_STATUS:
        return OUTCOME_UNKNOWN_JOB_STATUS
    if root_status == PARTIAL_JOB_STATUS:
        return PARTIAL_JOB_STATUS
    if root_status in FAILED_JOB_STATUSES:
        return "failed"
    if root_status in SUCCESS_JOB_STATUSES:
        return "success"
    return root_status or "queued"


def _publish_job_sites_to_sell(
    state: dict[str, Any],
    platform: str,
    parent_site: str,
) -> list[PublishJobSiteToSellSummary]:
    """投影任务冻结的销售目标，禁止把完整发布内容带入列表。"""

    approvals = (
        state.get("approved_publications")
        if isinstance(state.get("approved_publications"), dict)
        else {}
    )
    approval = approvals.get(platform)
    payload = (
        approval.get("payload")
        if isinstance(approval, dict)
        and isinstance(approval.get("payload"), dict)
        else {}
    )
    raw_targets = payload.get("sites_to_sell")
    if not isinstance(raw_targets, list):
        product = (
            state.get("product")
            if isinstance(state.get("product"), dict)
            else {}
        )
        drafts = (
            product.get("drafts")
            if isinstance(product.get("drafts"), dict)
            else {}
        )
        draft = next(
            (
                value
                for key, value in drafts.items()
                if str(key or "").strip().lower() == platform.strip().lower()
                and isinstance(value, dict)
            ),
            {},
        )
        raw_targets = draft.get("sites_to_sell")
        if not isinstance(raw_targets, list):
            target_sites = (
                draft.get("target_sites")
                if isinstance(draft.get("target_sites"), list)
                else []
            )
            parent_key = parent_site.strip().lower()
            matching_target = next(
                (
                    target
                    for target in target_sites
                    if isinstance(target, dict)
                    and str(target.get("platform") or platform).strip().lower()
                    == platform.strip().lower()
                    and (
                        not parent_key
                        or str(target.get("site") or "").strip().lower()
                        == parent_key
                    )
                    and isinstance(target.get("sites_to_sell"), list)
                ),
                {},
            )
            raw_targets = matching_target.get("sites_to_sell")
    if not isinstance(raw_targets, list):
        return []

    targets: list[PublishJobSiteToSellSummary] = []
    seen_sites: set[str] = set()
    parent_site_id = parent_site.strip().upper()
    for raw in raw_targets:
        if not isinstance(raw, dict):
            continue
        site_id = str(raw.get("site_id") or "").strip().upper()
        logistic_type = str(raw.get("logistic_type") or "").strip().lower()
        if (
            not site_id
            or not logistic_type
            or site_id == parent_site_id
            or site_id in seen_sites
        ):
            continue
        seen_sites.add(site_id)
        targets.append(
            {
                "site_id": site_id,
                "logistic_type": logistic_type,
            }
        )
    return sorted(
        targets,
        key=lambda target: (target["site_id"], target["logistic_type"]),
    )


def _publish_job_market_error(market: dict[str, Any]) -> tuple[str, str]:
    error = market.get("error")
    if not isinstance(error, dict):
        last_operation = (
            market.get("last_operation")
            if isinstance(market.get("last_operation"), dict)
            else {}
        )
        error = (
            last_operation.get("error")
            if isinstance(last_operation.get("error"), dict)
            else {}
        )
    causes = error.get("cause") if isinstance(error.get("cause"), list) else []
    first_cause = next((item for item in causes if isinstance(item, dict)), {})
    message = str(
        first_cause.get("message")
        or error.get("message")
        or market.get("error")
        or ""
    ).strip()
    code = str(
        first_cause.get("code")
        or error.get("error")
        or ""
    ).strip()
    return message, code


def _publish_job_market_results(result: dict[str, Any]) -> list[PublishJobMarketResultSummary]:
    publication = (
        result.get("publication")
        if isinstance(result.get("publication"), dict)
        else {}
    )
    markets = (
        publication.get("markets")
        if isinstance(publication.get("markets"), list)
        else []
    )
    summaries: list[PublishJobMarketResultSummary] = []
    for raw in markets:
        if not isinstance(raw, dict):
            continue
        site_id = str(raw.get("site_id") or "").strip().upper()
        if not site_id:
            continue
        item_id = str(raw.get("item_id") or "").strip()
        error, error_code = _publish_job_market_error(raw)
        raw_status = str(raw.get("status") or "").strip().lower()
        if item_id and raw_status in {"", "active", "published", "success"}:
            status = "success"
        elif error:
            status = "failed"
        else:
            status = raw_status or "queued"
        summaries.append(
            {
                "site_id": site_id,
                "logistic_type": str(raw.get("logistic_type") or "").strip().lower(),
                "status": status,
                "item_id": item_id,
                "error": error,
                "error_code": error_code,
            }
        )
    return sorted(summaries, key=lambda item: item["site_id"])


def _publish_job_summary(state: dict[str, Any]) -> PublishJobSummary:
    product = state.get("product") if isinstance(state.get("product"), dict) else {}
    raw_platforms = (
        state.get("platforms") if isinstance(state.get("platforms"), dict) else {}
    )
    platforms: list[PublishJobPlatformSummary] = []
    for platform, raw in sorted(raw_platforms.items()):
        item = raw if isinstance(raw, dict) else {}
        parent_site = str(item.get("site") or "")
        result = item.get("result") if isinstance(item.get("result"), dict) else {}
        error_map = (
            result.get("error_map")
            if isinstance(result.get("error_map"), dict)
            else {}
        )
        platforms.append(
            {
                "platform": str(platform),
                "draft_id": str(item.get("draft_id") or ""),
                "site": parent_site,
                "sites_to_sell": _publish_job_sites_to_sell(
                    state,
                    str(platform),
                    parent_site,
                ),
                "market_results": _publish_job_market_results(result),
                "status": str(item.get("status") or ""),
                "stage": str(item.get("stage") or ""),
                "attempts": int(item.get("attempts") or 0),
                "error": str(item.get("error") or ""),
                "error_code": str(
                    error_map.get("error_code")
                    or result.get("error_code")
                    or ""
                ),
                "next_action": str(error_map.get("next_action") or ""),
                "updated_at": str(item.get("updated_at") or ""),
                "confirmation": copy.deepcopy(item.get("confirmation") or {}),
            }
        )

    error = next((item["error"] for item in platforms if item["error"]), "")
    error_code = next(
        (item["error_code"] for item in platforms if item["error_code"]),
        "",
    )
    next_action = next(
        (item["next_action"] for item in platforms if item["next_action"]),
        "",
    )
    attempts = max((item["attempts"] for item in platforms), default=0)
    stage = next(
        (item["stage"] for item in reversed(platforms) if item["stage"]),
        "",
    )
    draft_id = str(
        state.get("draft_id")
        or product.get("current_draft_id")
        or product.get("draft_id")
        or ""
    )
    if not draft_id:
        draft_id = next(
            (item["draft_id"] for item in platforms if item["draft_id"]),
            "",
        )
    drafts = product.get("drafts") if isinstance(product.get("drafts"), dict) else {}
    if not draft_id:
        for platform in platforms:
            draft = drafts.get(platform["platform"])
            if isinstance(draft, dict) and draft.get("draft_id"):
                draft_id = str(draft["draft_id"])
                break
    return {
        "job_id": str(state.get("job_id") or ""),
        "product_id": str(product.get("product_id") or state.get("product_id") or ""),
        "product_name": str((product.get("source") or {}).get("title") or state.get("product_name") or product.get("name") or ""),
        "draft_id": draft_id,
        "status": _publish_job_display_status(state),
        "raw_status": str(state.get("status") or ""),
        "stage": stage,
        "attempts": attempts,
        "error": error,
        "error_code": error_code,
        "next_action": next_action,
        "platforms": platforms,
        "created_at": str(state.get("created_at") or ""),
        "updated_at": str(state.get("updated_at") or ""),
    }


class PublishingBus:
    """Publish queue with SQLite-backed job state.

    Job state never contains store credentials/config: the platform config is
    fetched from ``config_provider`` (store_auth-backed) at execution time.
    """

    def __init__(
        self,
        store: PublishingJobStore,
        adapters: dict[str, PublishingAdapter],
        config_provider: Callable[[], dict[str, Any]] | None = None,
        terminal_callback: (
            Callable[[dict[str, Any]], dict[str, Any] | None] | None
        ) = None,
        max_workers: int = 6,
        task_queue=None,
    ) -> None:
        self.store = store
        self.adapters = adapters
        self.config_provider = config_provider or (lambda: {})
        self.terminal_callback = terminal_callback
        self.task_queue = task_queue
        self.executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="PublishingBus")
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._futures: dict[str, list[Future[Any]]] = {}
        self.confirmation = PublishResultConfirmation(self)

    def enqueue(
        self,
        product: dict[str, Any],
        platforms: list[str],
        *,
        targets: dict[str, dict[str, Any]],
        idempotency_key: str,
        approved_publications: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        trusted_key = str(idempotency_key or "").strip()
        if not trusted_key:
            raise ValueError("发布任务缺少可信 idempotency_key。")

        selected: list[str] = []
        for raw_platform in platforms:
            platform = str(raw_platform or "").strip().lower()
            if platform in self.adapters and platform not in selected:
                selected.append(platform)
        if not selected:
            raise ValueError("请选择至少一个可发布平台。")

        product_id = str(product.get("product_id") or "").strip()
        if not product_id:
            raise ValueError("发布任务缺少 product_id。")
        bindings: dict[str, dict[str, str]] = {}
        for platform in selected:
            raw = targets.get(platform) if isinstance(targets.get(platform), dict) else {}
            draft_id = str(raw.get("draft_id") or "").strip()
            site = str(raw.get("site") or "").strip()
            target_product_id = str(raw.get("product_id") or product_id).strip()
            if not draft_id or not site:
                raise ValueError(f"{platform} 发布任务缺少 draft_id 或 site。")
            if target_product_id != product_id:
                raise ValueError(
                    f"{platform} 草稿绑定商品 {target_product_id} 与发布商品 {product_id} 不一致。"
                )
            bindings[platform] = {
                "draft_id": draft_id,
                "site": site,
                "product_id": product_id,
            }

        approvals = self._normalize_approved_publications(
            approved_publications,
            selected,
        )
        self._validate_approved_publications(
            product_id=product_id,
            bindings=bindings,
            approved_publications=approvals,
        )
        idempotency_facts = self._build_idempotency_facts(
            product_id=product_id,
            platforms=selected,
            bindings=bindings,
            approved_publications=approvals,
        )

        job_id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8]
        now = current_time()
        state = {
            "job_id": job_id,
            "task_origin": current_task_origin(),
            "idempotency_key": trusted_key,
            "idempotency_facts": idempotency_facts,
            "status": "queued",
            "created_at": now,
            "updated_at": now,
            "draft_id": next(iter(bindings.values()))["draft_id"] if len(bindings) == 1 else "",
            "product_name": str((product.get("source") or {}).get("title") or product.get("name") or ""),
            "product": copy.deepcopy(product),
            **(
                {"approved_publications": approvals}
                if approvals
                else {}
            ),
            "platforms": {
                platform: self._new_platform_state(
                    platform,
                    now,
                    bindings[platform],
                )
                for platform in selected
            },
        }
        persisted_state, created = self.store.create_publish_job(state)
        if not created:
            if persisted_state.get("idempotency_facts") != idempotency_facts:
                raise PublishIdempotencyConflictError()
            return self._enqueue_result(
                persisted_state,
                idempotent_replay=True,
            )

        self._submit_job(job_id, product, selected)
        self._update_job_status(job_id)
        return self._enqueue_result(state, idempotent_replay=False)

    def recover_publish_job(
        self,
        *,
        idempotency_key: str,
        product_id: str,
        draft_id: str,
        validation_digest: str,
        platform: str,
        site: str,
    ) -> dict[str, Any] | None:
        """在重校验/准入前，按完整规范化确认事实恢复已有任务。"""

        trusted_key = str(idempotency_key or "").strip()
        expected_product = str(product_id or "").strip()
        expected_draft = str(draft_id or "").strip()
        expected_digest = str(validation_digest or "").strip().lower()
        expected_platform = str(platform or "").strip().lower()
        expected_site = str(site or "").strip().lower()
        if not all(
            (
                trusted_key,
                expected_product,
                expected_draft,
                expected_digest,
                expected_platform,
                expected_site,
            )
        ):
            raise ValueError("发布任务恢复缺少完整可信事实。")

        state = self.store.load_publish_job_by_idempotency_key(trusted_key)
        if not state:
            return None
        if str(state.get("idempotency_key") or "").strip() != trusted_key:
            raise PublishIdempotencyConflictError()

        product = state.get("product") if isinstance(state.get("product"), dict) else {}
        persisted_product = str(product.get("product_id") or "").strip()
        raw_platforms = state.get("platforms") if isinstance(state.get("platforms"), dict) else {}
        selected = sorted(
            {
                str(item or "").strip().lower()
                for item in raw_platforms
                if str(item or "").strip()
            }
        )
        if selected != [expected_platform]:
            raise PublishIdempotencyConflictError()
        raw_target = raw_platforms.get(expected_platform)
        if not isinstance(raw_target, dict):
            raise PublishIdempotencyConflictError()
        bindings = {
            expected_platform: {
                "draft_id": str(raw_target.get("draft_id") or "").strip(),
                "site": str(raw_target.get("site") or "").strip(),
                "product_id": str(raw_target.get("product_id") or "").strip(),
            }
        }
        try:
            approvals = self._normalize_approved_publications(
                state.get("approved_publications"),
                selected,
            )
        except ValueError as exc:
            raise PublishIdempotencyConflictError() from exc
        if not approvals:
            raise PublishIdempotencyConflictError()
        try:
            self._validate_approved_publications(
                product_id=persisted_product,
                bindings=bindings,
                approved_publications=approvals,
            )
        except PublishApprovalBindingError as exc:
            raise PublishIdempotencyConflictError() from exc
        canonical_facts = self._build_idempotency_facts(
            product_id=persisted_product,
            platforms=selected,
            bindings=bindings,
            approved_publications=approvals,
        )
        approval = approvals[expected_platform]
        if (
            state.get("idempotency_facts") != canonical_facts
            or persisted_product != expected_product
            or bindings[expected_platform]["product_id"] != expected_product
            or bindings[expected_platform]["draft_id"] != expected_draft
            or bindings[expected_platform]["site"].strip().lower() != expected_site
            or str(approval.get("validation_digest") or "").strip().lower()
            != expected_digest
        ):
            raise PublishIdempotencyConflictError()
        return self._enqueue_result(state, idempotent_replay=True)

    @staticmethod
    def _normalize_approved_publications(
        raw_approvals: Any,
        platforms: list[str],
    ) -> dict[str, dict[str, Any]]:
        if raw_approvals in (None, {}):
            return {}
        if not isinstance(raw_approvals, dict):
            raise ValueError("发布确认 payload 必须是平台映射。")
        selected = sorted(platforms)
        normalized_keys = sorted(
            str(key or "").strip().lower() for key in raw_approvals
        )
        if normalized_keys != selected:
            raise ValueError("发布确认 payload 必须精确覆盖入队平台。")
        approvals: dict[str, dict[str, Any]] = {}
        for raw_platform, raw_approval in raw_approvals.items():
            platform = str(raw_platform or "").strip().lower()
            if not isinstance(raw_approval, dict):
                raise ValueError(f"{platform} 发布确认不是对象。")
            payload = raw_approval.get("payload")
            digest = str(raw_approval.get("validation_digest") or "").strip().lower()
            store_identity = str(raw_approval.get("store_identity") or "").strip()
            if not isinstance(payload, dict):
                raise ValueError(f"{platform} 发布确认缺少 payload。")
            if (
                len(digest) != 64
                or any(char not in "0123456789abcdef" for char in digest)
            ):
                raise ValueError(f"{platform} 发布确认 digest 无效。")
            if not store_identity.startswith(f"{platform}:"):
                raise ValueError(f"{platform} 发布确认的店铺身份无效。")
            approvals[platform] = {
                "payload": copy.deepcopy(payload),
                "validation_digest": digest,
                "store_identity": store_identity,
            }
        return approvals

    @staticmethod
    def _build_idempotency_facts(
        *,
        product_id: str,
        platforms: list[str],
        bindings: dict[str, dict[str, str]],
        approved_publications: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        selected = sorted(str(item or "").strip().lower() for item in platforms)
        facts: dict[str, Any] = {
            "product_id": str(product_id or "").strip(),
            "platforms": selected,
            "targets": {
                platform: {
                    "draft_id": str(bindings[platform].get("draft_id") or "").strip(),
                    "site": str(bindings[platform].get("site") or "").strip().lower(),
                    "product_id": str(bindings[platform].get("product_id") or "").strip(),
                }
                for platform in selected
            },
        }
        if approved_publications:
            facts["confirmation_digests"] = {
                platform: str(
                    approved_publications[platform].get("validation_digest") or ""
                ).strip().lower()
                for platform in selected
            }
        return facts

    @staticmethod
    def _validate_approved_publications(
        *,
        product_id: str,
        bindings: dict[str, dict[str, str]],
        approved_publications: dict[str, dict[str, Any]],
    ) -> None:
        for platform, approval in approved_publications.items():
            binding = bindings.get(platform) or {}
            payload = approval.get("payload")
            if not isinstance(payload, dict):
                raise PublishApprovalBindingError(
                    f"{platform} 发布确认缺少 payload。"
                )
            actual_digest = canonical_publish_digest(
                product_id=product_id,
                draft_id=str(binding.get("draft_id") or ""),
                platform=platform,
                site=str(binding.get("site") or ""),
                store_identity=str(approval.get("store_identity") or ""),
                payload=payload,
            )
            expected_digest = str(
                approval.get("validation_digest") or ""
            ).strip().lower()
            if not hmac.compare_digest(actual_digest, expected_digest):
                raise PublishApprovalBindingError(
                    f"{platform} 发布确认 digest 与 payload/目标不一致。"
                )

    @staticmethod
    def _enqueue_result(
        state: dict[str, Any],
        *,
        idempotent_replay: bool,
    ) -> dict[str, Any]:
        raw_platforms = (
            state.get("platforms")
            if isinstance(state.get("platforms"), dict)
            else {}
        )
        platforms = sorted(str(platform) for platform in raw_platforms)
        targets = {
            platform: {
                "draft_id": str(raw_platforms[platform].get("draft_id") or ""),
                "site": str(raw_platforms[platform].get("site") or ""),
                "product_id": str(raw_platforms[platform].get("product_id") or ""),
            }
            for platform in platforms
            if isinstance(raw_platforms.get(platform), dict)
        }
        return {
            "ok": True,
            "job_id": str(state.get("job_id") or ""),
            "platforms": platforms,
            "targets": targets,
            "status": str(state.get("status") or "queued"),
            "idempotent_replay": idempotent_replay,
        }

    def mark_interrupted_jobs(self) -> list[str]:
        """启动时只保存中断状态；不继续执行平台写入。"""
        interrupted = []
        for state in self.store.list_pending_publish_jobs():
            job_id = state["job_id"]
            changed = False
            for platform, item in state.get("platforms", {}).items():
                if item.get("status") not in ACTIVE_JOB_STATUSES:
                    continue
                result = item.get("result") or {}
                payload = state.get("approved_publications", {}).get(platform, {}).get("payload")
                snapshot = getattr(self.adapters.get(platform), "saved_publish_result", None)
                if payload and payload.get("kind") == "sku_group" and callable(snapshot):
                    result = snapshot(payload)
                elif item.get("stage") in {"publishing", "publishing_approved_payload"} and not result:
                    result = {"ok": False, "status": "outcome_unknown", "outcome_unknown": True, "error": "发布请求已进入发送阶段，请先核对平台结果。"}
                if self._is_pending_publish_result(result):
                    item.update(status="pending_confirmation", stage="waiting_platform_confirmation", result=result, error="", updated_at=current_time())
                else:
                    item.update(status="interrupted", stage="interrupted", result=result,
                                error="服务已重启，发布提交已中断；请手动重试未完成的提交。", updated_at=current_time())
                changed = True
            if changed:
                state.pop("terminal_results_persisted", None)
                state.pop("config", None)
                self._write_state(job_id, state)
                self._update_job_status(job_id)
                interrupted.append(job_id)
        self.retry_terminal_persistence()
        return interrupted

    def retry(self, job_id: str, platform: str) -> dict[str, Any]:
        """用户显式重试原批准内容，沿用原任务和逐 SKU 进度。"""
        with self._lock:
            state = self._read_state(job_id)
            item = state.get("platforms", {}).get(platform)
            if not item or platform not in self.adapters:
                raise ValueError("发布任务不包含此平台。")
            if any(not future.done() for future in self._futures.get(job_id, [])):
                raise ValueError("发布任务仍在执行。")
            if not publish_can_retry(item["status"], item.get("result") or {}):
                raise ValueError("没有可重试的未完成提交；结果未知的写入需先核对平台结果。")
            if not state.get("approved_publications", {}).get(platform):
                raise ValueError("此任务缺少已批准的发布内容，请重新预检并确认发布。")
            if self.task_queue is not None:
                self.task_queue.submission_retried(f"publish:{job_id}:{platform}")
            item.update(status="queued", stage="manual_retry", error="", updated_at=current_time())
            state.pop("terminal_results_persisted", None)
            state.pop("terminal_persistence_error", None)
            self._write_state(job_id, state)
            self._submit_job(job_id, state["product"], [platform])
        return self._enqueue_result(state, idempotent_replay=False)

    def wait(self, job_id: str, timeout: float | None = None) -> None:
        deadline = time.time() + timeout if timeout else None
        for future in list(self._futures.get(job_id, [])):
            remaining = None if deadline is None else max(0.0, deadline - time.time())
            future.result(timeout=remaining)
        self._update_job_status(job_id)

    def retry_terminal_persistence(self) -> None:
        """已取得终态时只补偿本地回填，不再次查询或提交平台。"""
        for state in self.store.list_pending_publish_jobs():
            if state.get("status") in {"completed", OUTCOME_UNKNOWN_JOB_STATUS, "interrupted", "needs_attention"} and not state.get("terminal_results_persisted"):
                self._update_job_status(state["job_id"])

    def get_status(self, job_id: str) -> dict[str, Any]:
        return self._read_state(job_id)

    def get_job_summary(self, job_id: str) -> PublishJobSummary:
        return _publish_job_summary(self._read_state(job_id))

    def get_public_status(self, job_id: str) -> dict[str, Any]:
        state = copy.deepcopy(self._read_state(job_id))
        summary = _publish_job_summary(state)
        state.pop("product", None)
        state.pop("idempotency_key", None)
        state.pop("idempotency_facts", None)
        state.pop("approved_publications", None)
        state["product_id"] = summary["product_id"]
        state["product_name"] = summary["product_name"]
        state["draft_id"] = summary["draft_id"]
        state["display_status"] = summary["status"]
        platforms = state.get("platforms")
        if isinstance(platforms, dict):
            for item in platforms.values():
                if not isinstance(item, dict):
                    continue
                result = item.get("result")
                if isinstance(result, dict):
                    result.pop("product", None)
                    result.pop("payload", None)
                    result.pop("approved_payload", None)
                    result.pop("validation_digest", None)
                    result.pop("store_identity", None)
        return state

    def close(self) -> None:
        self._stop.set()
        self.executor.shutdown(wait=True)

    def check_publish_result(self, job_id: str, platform: str, *, trigger: str = "manual") -> dict[str, Any]:
        checked = self.task_queue.check(f"publish:{job_id}:{platform}", trigger=trigger)
        return self.confirmation._response(job_id, platform, checked["checked"], checked["resolution"])

    def list_jobs(
        self,
        *,
        limit: int = 50,
        cursor: str = "",
        status: str = "",
        platform: str = "",
        product_id: str = "",
    ) -> dict[str, Any]:
        resolved_limit = max(1, min(int(limit or 50), 100))
        status = str(status or "").strip().lower()
        scan_cursor = str(cursor or "").strip()
        summaries: list[dict[str, Any]] = []

        while len(summaries) <= resolved_limit:
            states, next_scan_cursor = self.store.list_publish_jobs(
                limit=100,
                cursor=scan_cursor,
                platform=str(platform or "").strip().lower(),
                product_id=str(product_id or "").strip(),
            )
            if not states:
                break
            for state in states:
                for item in state.get("platforms", {}).values():
                    project_publish_submission(item)
                summary = _publish_job_summary(state)
                if status and summary["status"] != status:
                    continue
                summaries.append(summary)
                if len(summaries) > resolved_limit:
                    return {
                        "items": summaries[:resolved_limit],
                        "next_cursor": summaries[resolved_limit - 1]["job_id"],
                    }
            if not next_scan_cursor:
                break
            scan_cursor = next_scan_cursor

        return {"items": summaries[:resolved_limit], "next_cursor": ""}

    def _submit_job(self, job_id: str, product: dict[str, Any], platforms: list[str]) -> None:
        futures = [
            release_guard.submit("商品提交", self.executor.submit, copy_context().run,
                                 self._run_platform, job_id, copy.deepcopy(product), platform)
            for platform in platforms
        ]
        self._futures[job_id] = futures

    def _new_platform_state(
        self,
        platform: str,
        now: str,
        target: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        target = target if isinstance(target, dict) else {}
        return {
            "platform": platform,
            "draft_id": str(target.get("draft_id") or ""),
            "site": str(target.get("site") or ""),
            "product_id": str(target.get("product_id") or ""),
            "status": "queued",
            "created_at": now,
            "updated_at": now,
            "stage": "queued",
            "error": "",
            "result": None,
            "attempts": 0,
        }

    def _run_platform(self, job_id: str, product: dict[str, Any], platform: str) -> None:
        with request_operation("publishing_bus", operation_id=job_id, trigger="background", detach=True):
            self._run_platform_once(job_id, product, platform)

    def _run_platform_once(self, job_id: str, product: dict[str, Any], platform: str) -> None:
        adapter = self.adapters[platform]
        attempts = 0
        stored_result: dict[str, Any] | None = None
        try:
            state = self._read_state(job_id)
            platform_state = (
                state.get("platforms", {}).get(platform)
                if isinstance(state.get("platforms"), dict)
                else {}
            )
            attempts = int(platform_state.get("attempts") or 0) + 1
            stored_result = (
                platform_state.get("result")
                if isinstance(platform_state, dict)
                and isinstance(platform_state.get("result"), dict)
                else None
            )
            # 每次执行时现取店铺配置（凭据来自 store_auth 表），不落任何 job 持久化。
            config = self.config_provider()
            config = config if isinstance(config, dict) else {}
            approvals = (
                state.get("approved_publications")
                if isinstance(state.get("approved_publications"), dict)
                else {}
            )
            approval = (
                approvals.get(platform)
                if isinstance(approvals.get(platform), dict)
                else None
            )
            if approval is not None:
                result = self._publish_approved_payload(
                    job_id=job_id,
                    platform=platform,
                    state=state,
                    approval=approval,
                    adapter=adapter,
                    config=config,
                    attempts=attempts,
                )
            else:
                self._set_platform(job_id, platform, status="running", stage="resolving_category", attempts=attempts)
                resolved = adapter.resolve_category(product, config)
                product = resolved if isinstance(resolved, dict) else product
                drafts = (
                    product.get("drafts")
                    if isinstance(product.get("drafts"), dict)
                    else {}
                )
                draft = (
                    drafts.get(platform)
                    if isinstance(drafts.get(platform), dict)
                    else {}
                )
                self._set_platform(
                    job_id,
                    platform,
                    stage="validating_required_attributes",
                    category_id=str(
                        draft.get("category_id")
                        or ""
                    ),
                    attempts=attempts,
                )
                missing = adapter.required_attributes_missing(
                    prepare_publish_context(product, platform),
                    config,
                )
                if missing:
                    self._set_platform(
                        job_id,
                        platform,
                        status="failed",
                        stage="failed",
                        error="缺失必填属性：" + "，".join(str(item) for item in missing),
                        attempts=attempts,
                    )
                    return
                self._set_platform(job_id, platform, stage="publishing", attempts=attempts)
                result = adapter.publish(product, platform, config)

            last_persisted: dict[str, Any] | None = None
            while isinstance(result, dict) and result.get("status") == "pending_submission":
                # 仅推进已批准且未完成的写步骤；结果确认不得进入此路径。
                stored_result = self._persisted_platform_result(result)
                if stored_result != last_persisted:
                    self._set_platform(job_id, platform, status="running", stage="submitting_steps", result=stored_result, attempts=attempts)
                    last_persisted = stored_result
                wait_fn = getattr(adapter, "next_submission_wait_seconds", None)
                delay = wait_fn(result, config) if callable(wait_fn) else adapter.submission_step_interval_seconds(config)
                if self._stop.wait(max(0.05, float(delay))):
                    self._set_platform(
                        job_id,
                        platform,
                        status="interrupted",
                        stage="interrupted",
                        error="服务正在停止，发布提交已暂停；请稍后手动重试未完成的提交。",
                        result=stored_result,
                        attempts=attempts,
                    )
                    return
                result = adapter.advance_submission(result, config)

            if self._is_pending_publish_result(result):
                self.confirmation.accept(job_id, platform, result)
                return

            persisted_result = (
                self._persisted_platform_result(result)
            )
            result_status = (
                str(result.get("status") or "").strip().lower()
                if isinstance(result, dict)
                else ""
            )
            success_evidence = (
                isinstance(result, dict)
                and result.get("ok") is True
                and (
                    result_status
                    in {
                        "published",
                        "success",
                        "real_publish_success",
                    }
                    or bool(
                        result.get("id")
                        or result.get("item_id")
                        or result.get("external_id")
                    )
                )
            )
            if not success_evidence:
                failure_status = (
                    result_status
                    if result_status
                    in {
                        "failed",
                        PARTIAL_JOB_STATUS,
                        "not_ready",
                        "ready_for_real_publish",
                        "skipped",
                        OUTCOME_UNKNOWN_JOB_STATUS,
                        "needs_attention",
                    }
                    else "failed"
                )
                error = (
                    str(result.get("error") or "")
                    if isinstance(result, dict)
                    else ""
                )
                self._set_platform(
                    job_id,
                    platform,
                    status=failure_status,
                    stage=failure_status,
                    error=error
                    or "发布适配器未返回可验证的成功结果",
                    result=persisted_result,
                    attempts=attempts,
                )
                return
            self._set_platform(
                job_id,
                platform,
                status="success",
                stage="finished",
                result=persisted_result,
                attempts=attempts,
            )
            return
        except Exception as exc:
            exception_error_map = (
                exc.to_error_map()
                if isinstance(exc, PublishAdapterError)
                else {}
            )
            outcome_unknown = bool(
                isinstance(exc, PublishAdapterError)
                and exc.details.get("outcome_unknown") is True
            )
            if outcome_unknown:
                safe_details = {
                    key: exc.details[key]
                    for key in (
                        "http_status",
                        "remote_write_dispatched",
                        "outcome_unknown",
                    )
                    if key in exc.details
                }
                self._set_platform(
                    job_id,
                    platform,
                    status=OUTCOME_UNKNOWN_JOB_STATUS,
                    stage=OUTCOME_UNKNOWN_JOB_STATUS,
                    error=str(exc),
                    result={
                        **(
                            copy.deepcopy(stored_result)
                            if isinstance(stored_result, dict)
                            else {}
                        ),
                        "ok": False,
                        "status": OUTCOME_UNKNOWN_JOB_STATUS,
                        "error_code": exc.code,
                        "error": str(exc),
                        "error_map": exception_error_map,
                        "outcome_unknown": True,
                        "details": safe_details,
                    },
                    attempts=attempts,
                )
                return
            failure_status = "failed"
            exception_result = {**copy.deepcopy(stored_result or {}), "ok": False, "status": failure_status}
            exception_result["error"] = str(exc)
            if isinstance(exc, PublishAdapterError):
                exception_result.update(
                    {
                        "error_code": exc.code,
                        "error_map": exception_error_map,
                    }
                )
            self._set_platform(
                job_id,
                platform,
                status=failure_status,
                stage=failure_status,
                error=str(exc),
                result=exception_result,
                attempts=attempts,
            )
            return

    @staticmethod
    def _validate_adapter_payload(
        adapter: PublishingAdapter,
        payload: Any,
        config: dict[str, Any],
        *,
        allow_pending_images: bool = False,
    ) -> list[Any]:
        if allow_pending_images:
            try:
                return list(
                    adapter.validate_payload(
                        payload,
                        config,
                        allow_pending_images=True,
                    )
                    or []
                )
            except TypeError:
                pass
        return list(adapter.validate_payload(payload, config) or [])

    @staticmethod
    def _format_payload_errors(errors: list[Any]) -> str:
        messages: list[str] = []
        for item in errors:
            text_value = (
                str(item.get("message") or "").strip()
                if isinstance(item, dict)
                else str(item or "").strip()
            )
            if text_value and text_value not in messages:
                messages.append(text_value)
        return "，".join(messages)

    @staticmethod
    def _merge_persisted_mercado_uploads(product: dict[str, Any]) -> dict[str, Any]:
        """重试 Mercado 发布时复用数据库里已保存的 picture_id，避免重复上传。"""
        merged = copy.deepcopy(product)
        product_id = str(merged.get("product_id") or "").strip()
        if not product_id:
            return merged
        try:
            from erp_web.context import peek_context

            ctx = peek_context()
            if ctx is None:
                return merged
            latest = ctx.products._db.load_product_model(product_id)
        except Exception:
            return merged
        if not isinstance(latest, dict):
            return merged
        latest_pool = (
            (latest.get("source") or {}).get("image_pool")
            if isinstance(latest.get("source"), dict)
            else []
        )
        if not isinstance(latest_pool, list) or not latest_pool:
            return merged
        latest_by_id = {
            str(item.get("id") or "").strip(): item
            for item in latest_pool
            if isinstance(item, dict) and str(item.get("id") or "").strip()
        }
        pool = (
            (merged.get("source") or {}).get("image_pool")
            if isinstance(merged.get("source"), dict)
            else []
        )
        if not isinstance(pool, list):
            return merged
        for item in pool:
            if not isinstance(item, dict):
                continue
            latest_item = latest_by_id.get(str(item.get("id") or "").strip())
            if not isinstance(latest_item, dict):
                continue
            latest_uploads = (
                latest_item.get("platform_uploads")
                if isinstance(latest_item.get("platform_uploads"), dict)
                else {}
            )
            ml_upload = latest_uploads.get("mercadolibre")
            if isinstance(ml_upload, dict) and ml_upload.get("picture_id"):
                uploads = (
                    dict(item.get("platform_uploads"))
                    if isinstance(item.get("platform_uploads"), dict)
                    else {}
                )
                uploads["mercadolibre"] = copy.deepcopy(ml_upload)
                item["platform_uploads"] = uploads
                item["platform_picture_id"] = str(ml_upload["picture_id"])
                item["mercadolibre_picture_id"] = str(ml_upload["picture_id"])
        return merged

    def _materialize_approved_payload(
        self,
        *,
        job_id: str,
        platform: str,
        state: dict[str, Any],
        payload: dict[str, Any],
        adapter: PublishingAdapter,
        config: dict[str, Any],
        attempts: int,
    ) -> dict[str, Any]:
        product = (
            state.get("product")
            if isinstance(state.get("product"), dict)
            else {}
        )
        needs_images = payload_needs_image_materialization(platform, payload, product)
        if needs_images:
            verify_pending_payload_sources(platform, payload, product)
        if platform == "yandex":
            from .publish_videos import materialize_yandex_videos
            payload = materialize_yandex_videos(payload, product)
        if not needs_images:
            strict_errors = self._validate_adapter_payload(
                adapter,
                copy.deepcopy(payload),
                copy.deepcopy(config),
                allow_pending_images=False,
            )
            if strict_errors:
                raise PublishApprovalBindingError(
                    "已批准 payload 在当前店铺配置下无效："
                    + self._format_payload_errors(strict_errors)
                )
            return payload

        self._set_platform(
            job_id,
            platform,
            status="running",
            stage="preparing_images",
            error="",
            attempts=attempts,
        )
        prepare_product = getattr(adapter, "prepare_product", None)
        if not callable(prepare_product):
            raise PublishAdapterError(
                "IMAGE_MATERIALIZATION_UNSUPPORTED",
                f"{platform} 发布适配器不支持在提交前处理图片",
                retryable=False,
            )
        product_for_prepare = (
            self._merge_persisted_mercado_uploads(product)
            if platform == "mercadolibre"
            else copy.deepcopy(product)
        )
        try:
            prepared_product = prepare_product(
                product_for_prepare,
                copy.deepcopy(config),
            )
        except PublishAdapterError:
            raise
        except ImageHostingError as exc:
            raise PublishAdapterError(
                exc.code,
                str(exc),
                retryable=exc.code
                not in {
                    "IMAGE_SOURCE_MISSING",
                    "IMAGE_HOSTING_NOT_CONFIGURED",
                    "IMAGE_NOT_PUBLIC",
                },
            ) from exc
        except Exception as exc:
            raise PublishAdapterError(
                "IMAGE_MATERIALIZATION_FAILED",
                str(exc) or "发布前图片水印处理或上传失败",
                retryable=True,
            ) from exc

        outgoing = materialize_payload_images(platform, payload, prepared_product)
        strict_errors = self._validate_adapter_payload(
            adapter,
            copy.deepcopy(outgoing),
            copy.deepcopy(config),
            allow_pending_images=False,
        )
        if strict_errors:
            raise PublishAdapterError(
                "IMAGE_MATERIALIZATION_INVALID",
                "发布前图片上传后校验未通过："
                + self._format_payload_errors(strict_errors),
                retryable=False,
            )
        return outgoing

    def _publish_approved_payload(
        self,
        *,
        job_id: str,
        platform: str,
        state: dict[str, Any],
        approval: dict[str, Any],
        adapter: PublishingAdapter,
        config: dict[str, Any],
        attempts: int,
    ) -> dict[str, Any]:
        payload = self._approved_payload_for_worker(
            platform=platform,
            state=state,
            approval=approval,
            adapter=adapter,
            config=config,
        )
        outgoing_payload = self._materialize_approved_payload(
            job_id=job_id,
            platform=platform,
            state=state,
            payload=payload,
            adapter=adapter,
            config=config,
            attempts=attempts,
        )
        self._set_platform(
            job_id,
            platform,
            status="running",
            stage="publishing_approved_payload",
            error="",
            attempts=attempts,
        )
        previous = state["platforms"][platform].get("result") or {}
        if attempts > 1 and outgoing_payload.get("kind") == "sku_group" and previous.get("sku_results"):
            return adapter.retry_submission(outgoing_payload, previous, config)
        return adapter.publish_payload(copy.deepcopy(outgoing_payload), config)

    @classmethod
    def _approved_payload_for_worker(
        cls,
        *,
        platform: str,
        state: dict[str, Any],
        approval: dict[str, Any],
        adapter: PublishingAdapter,
        config: dict[str, Any],
    ) -> dict[str, Any]:
        payload = approval.get("payload")
        if not isinstance(payload, dict):
            raise PublishApprovalBindingError(
                "发布确认缺少已批准 payload，已阻止外发。"
            )
        expected_digest = str(
            approval.get("validation_digest") or ""
        ).strip().lower()
        expected_identity = str(
            approval.get("store_identity") or ""
        ).strip()
        try:
            current_binding = resolve_publish_store_binding(platform, config)
        except ValueError as exc:
            raise PublishApprovalBindingError(
                "当前店铺缺少稳定账号身份，已阻止使用旧确认外发。"
            ) from exc
        if not hmac.compare_digest(current_binding.identity, expected_identity):
            raise PublishApprovalBindingError(
                "当前店铺账号与人工确认绑定的账号不一致，已阻止外发。"
            )

        product = (
            state.get("product")
            if isinstance(state.get("product"), dict)
            else {}
        )
        platform_state = (
            state.get("platforms", {}).get(platform)
            if isinstance(state.get("platforms"), dict)
            else {}
        )
        actual_digest = canonical_publish_digest(
            product_id=str(product.get("product_id") or ""),
            draft_id=str(platform_state.get("draft_id") or ""),
            platform=platform,
            site=str(platform_state.get("site") or ""),
            store_identity=current_binding.identity,
            payload=payload,
        )
        if not hmac.compare_digest(actual_digest, expected_digest):
            raise PublishApprovalBindingError(
                "已批准 payload、目标或店铺身份与确认 digest 不一致，已阻止外发。"
            )
        payload_errors = cls._validate_adapter_payload(
            adapter,
            copy.deepcopy(payload),
            copy.deepcopy(config),
            allow_pending_images=True,
        )
        if payload_errors:
            raise PublishApprovalBindingError(
                "已批准 payload 在当前店铺配置下无效："
                + cls._format_payload_errors(payload_errors)
            )
        return copy.deepcopy(payload)

    @staticmethod
    def _is_pending_publish_result(result: Any) -> bool:
        return bool(
            isinstance(result, dict)
            and str(result.get("status") or "").strip().lower()
            in {"pending_confirmation", "publish_pending_confirmation"}
        )

    @staticmethod
    def _persisted_platform_result(result: Any) -> dict[str, Any] | None:
        persisted = copy.deepcopy(result) if isinstance(result, dict) else None
        if isinstance(persisted, dict):
            # job 根节点已经保存恢复执行所需的 product；平台 result
            # 再存一次只会让 SQLite 与发布日志成倍膨胀。
            persisted.pop("product", None)
        return persisted

    def _set_platform(self, job_id: str, platform: str, **updates: Any) -> None:
        with self._lock:
            state = self._read_state(job_id)
            item = state["platforms"].setdefault(platform, self._new_platform_state(platform, current_time()))
            item.update(updates)
            item["updated_at"] = current_time()
            state["updated_at"] = item["updated_at"]
            self._write_state(job_id, state)
        if str(updates.get("status") or "").lower() in {
            "success",
            "failed",
            PARTIAL_JOB_STATUS,
            "not_ready",
            "ready_for_real_publish",
            "skipped",
            OUTCOME_UNKNOWN_JOB_STATUS,
            "pending_confirmation",
            "needs_attention",
        }:
            self._update_job_status(job_id)

    def _update_job_status(self, job_id: str) -> None:
        with self._lock:
            state = self._read_state(job_id)
            statuses = [str(item.get("status") or "").lower() for item in state.get("platforms", {}).values()]
            if any(status in {"running", "retrying"} for status in statuses):
                state["status"] = "running"
            elif "interrupted" in statuses:
                state["status"] = "interrupted"
            elif "pending_confirmation" in statuses:
                state["status"] = "pending_confirmation"
            elif "needs_attention" in statuses:
                state["status"] = "needs_attention"
            elif OUTCOME_UNKNOWN_JOB_STATUS in statuses:
                state["status"] = OUTCOME_UNKNOWN_JOB_STATUS
            elif statuses and all(
                status
                in {
                    "success",
                    "failed",
                    PARTIAL_JOB_STATUS,
                    "not_ready",
                    "ready_for_real_publish",
                    "skipped",
                }
                for status in statuses
            ):
                state["status"] = "completed"
            else:
                state["status"] = "queued"
            state["updated_at"] = current_time()
            self._write_state(job_id, state)
            if (
                state["status"] in {"completed", OUTCOME_UNKNOWN_JOB_STATUS, "interrupted", "needs_attention"}
                and self.terminal_callback is not None
                and not state.get("terminal_results_persisted")
            ):
                try:
                    persisted = self.terminal_callback(
                        copy.deepcopy(state)
                    )
                    if isinstance(persisted, dict):
                        state = persisted
                    state["terminal_results_persisted"] = True
                    state.pop("terminal_persistence_error", None)
                except Exception as exc:
                    state["terminal_persistence_error"] = str(exc)
                state["updated_at"] = current_time()
                self._write_state(job_id, state)

    def _read_state(self, job_id: str) -> dict[str, Any]:
        state = self.store.load_publish_job(job_id)
        if not state:
            raise FileNotFoundError(f"发布任务不存在：{job_id}")
        for item in state.get("platforms", {}).values():
            project_publish_submission(item)
        return state

    def _write_state(self, job_id: str, state: dict[str, Any]) -> None:
        state["job_id"] = str(state.get("job_id") or job_id)
        self.store.save_publish_job(state)


def current_time() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")
