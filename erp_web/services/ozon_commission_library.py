"""Ozon 导出专用费率库。映射保存表中类型身份，费率始终读取当前版本。"""
from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import re
from threading import Lock

from erp_web.schemas.ozon_template_export import OzonCommissionCommand, OzonCommissionQuery, OzonCommissionView
from erp_web.services.ozon_commission_tariffs import OzonCommissionTariffs, commission_name
from erp_web.stores.ozon_commission_store import OzonCommissionStore


def _today():
    return datetime.now(timezone(timedelta(hours=3))).date().isoformat()


def band_label(lower, upper):
    return f"{lower}–{upper}" if upper is not None else f"≥{lower}"


def _key_id(key):
    return sha256(json.dumps(key, ensure_ascii=False).encode()).hexdigest()


def _same_type(item, category_id, type_id):
    return item["category_id"] == category_id and item["type_id"] == type_id


class CommissionIndex:
    """每个原表版本只创建一次只读索引，名称精确匹配与关键词检索分离。"""

    def __init__(self, table: OzonCommissionTariffs):
        self.table = table
        self.bands = [band_label(lo, hi) for _, lo, hi in table.bands]
        self.keys = {}
        self.by_name = {}
        self.terms = {}
        for key, names in table.names.items():
            self.keys[_key_id(key)] = key
            for label in ("name_ru", "name_zh", "name_en"):
                name = commission_name(names[label])
                if name:
                    self.by_name.setdefault(name, set()).add(key)
            self.terms[key] = commission_name(" ".join(names.values()))

    def candidate(self, key):
        rates = [row["brand"] + " · " + " / ".join(f"{r * 100:g}%" for r in row["rates"])
                 for row in self.table.rows[key]]
        return {"id": _key_id(key), **self.table.names[key], "rates": rates}

    def search(self, q: str):
        term = commission_name(q)
        exact = self.by_name.get(term, set())
        return sorted((key for key, text in self.terms.items() if term in text),
                      key=lambda key: (key not in exact, key))

    def shortlist(self, name: str, title: str):
        # AI 仅接触有界的官方候选和名称，不接收费率、货号、成本、店铺或凭据。
        words = set(re.findall(r"[a-zа-яё0-9]{4,}", commission_name(title)))
        name = commission_name(name)
        fragments = {name[i:i + 2] for i in range(len(name) - 1)} | set(name)
        exact = self.by_name.get(name, set())

        # 中俄译名不同的类型可能完全没有共同汉字，单独保留按俄文标题命中的候选。
        def type_score(key):
            text = self.terms[key]
            return (key in exact, sum(len(x) ** 2 for x in fragments if x in text))

        def title_score(key):
            names = self.table.names[key]
            labels = (key[0], commission_name(names["name_en"]))
            return max(sum(len(w) for w in words if w in label) / max(len(label), 1) for label in labels)

        by_type = sorted(self.terms, key=type_score, reverse=True)
        by_title = sorted(self.terms, key=title_score, reverse=True)
        first = [key for key in by_type[:40] if any(type_score(key))]
        second = [key for key in by_title[:20] if title_score(key)]
        return list(dict.fromkeys(first + second))


@dataclass(frozen=True)
class CommissionSnapshot:
    revision: int
    state: dict
    index: CommissionIndex | None
    today: str
    error: str = ""

    def mapping(self, category_id, type_id):
        return next((item for item in self.state["mappings"] if _same_type(item, category_id, type_id)), None)

    def resolve(self, category_id, type_id, name, cached):
        if not self.index:
            raise ValueError(self.error or "尚无佣金表，请更新或导入")
        index = self.index
        saved = self.mapping(category_id, type_id)
        if saved:
            key = index.keys.get(saved["candidate_id"])
            if not key:
                raise ValueError("已确认的类型在当前佣金表中不存在，请重新确认映射")
            method = "已确认映射"
        elif cached:
            path = cached.get("path_original") or []
            key = (commission_name(cached.get("name_original")), commission_name(path[-2]) if len(path) >= 2 else "")
            if key not in index.table.rows:
                raise ValueError("本地类目与佣金表不一致，请确认映射")
            method = "类目缓存"
        else:
            matches = index.by_name.get(commission_name(name), set())
            if not matches:
                raise ValueError(f"「{name}」未精确匹配，请在佣金库确认映射")
            if len(matches) > 1:
                # 只有全部候选均为同一套通用费率，才能在不猜类目的情况下合并。
                rules = {(commission_name(row["brand"]), tuple(row["rates"]))
                         for k in matches for row in index.table.rows[k]}
                if len(rules) != 1 or next(iter(rules))[0] != "all":
                    raise ValueError(f"「{name}」有多种佣金规则，请在佣金库确认映射")
                method = "同名同费率"
            else:
                method = "名称精确匹配"
            key = min(matches)
        names = index.table.names[key]
        description = f"{names['name_ru']} · {names['category_ru']}"
        if method == "同名同费率":
            description = f"{name} · 全部候选费率一致"
        return {"type_id": type_id, "description_category_id": category_id,
                "name_original": names["name_ru"], "path_original": [names["category_ru"], names["name_ru"]]}, (
                    f"{method} · {description}")

    def corrections(self, category_id, type_id, shop, brand):
        if not shop:
            return {}
        return {item["band"]: item for item in self.state["corrections"]
                if _same_type(item, category_id, type_id) and item["shop"] == shop
                and commission_name(item["brand"]) == commission_name(brand)
                and item["valid_from"] <= self.today <= item["valid_until"]}


class OzonCommissionLibrary:
    def __init__(self, store: OzonCommissionStore):
        self.store = store
        self._lock = Lock()
        self._index = None
        self._first_error = ""

    def _install(self, revision, state, content, url="", updated=""):
        table = OzonCommissionTariffs.from_excel(content, file_url=url, updated=updated)
        if table.metadata["effective_from"] < state["active"].get("effective_from", ""):
            raise ValueError("新表生效日期早于当前版本，未覆盖本地佣金表")
        index = CommissionIndex(table)
        state["active"] = {
            "version": table.metadata["file_sha256"], "effective_from": table.metadata["effective_from"],
            "origin": "官方在线" if url else "手动导入", "file_url": url, "document_updated_at": updated,
            "imported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        self.store.save(revision, state, content)
        self._index = index
        self._first_error = ""

    def snapshot(self, *, initialize=False):
        revision, state = self.store.read()
        if not state["active"] and initialize:
            # 同一空间首次下载只进行一次，不持有 SQLite 事务或业务对象锁。
            with self._lock:
                revision, state = self.store.read()
                if not state["active"] and not self._first_error:
                    try:
                        self._install(revision, state, *OzonCommissionTariffs.fetch())
                    except (OSError, ValueError) as exc:
                        self._first_error = f"首次获取官方佣金表失败，请重试更新或导入：{exc}"
                    revision, state = self.store.read()
        active = state["active"]
        if not active:
            return CommissionSnapshot(revision, state, None, _today(), self._first_error)
        index = self._index
        if not index or index.table.metadata["file_sha256"] != active["version"]:
            try:
                table = OzonCommissionTariffs.from_excel(self.store.workbook(active["version"]),
                    file_url=active["file_url"], updated=active["document_updated_at"])
                if table.metadata["file_sha256"] != active["version"]:
                    raise ValueError("本地佣金表校验失败，请重新更新或导入")
                index = self._index = CommissionIndex(table)
            except ValueError as exc:
                return CommissionSnapshot(revision, state, None, _today(), str(exc))
        return CommissionSnapshot(revision, state, index, _today())

    def query(self, request: OzonCommissionQuery) -> OzonCommissionView:
        snap = self.snapshot()
        active, index = snap.state["active"], snap.index
        keys = index.search(request.q) if index else []
        mapping = snap.mapping(request.category_id, request.type_id)
        rules = snap.state["corrections"]
        return {
            "ok": True, "revision": snap.revision, "version": active.get("version", ""),
            "origin": active.get("origin", ""), "effective_from": active.get("effective_from", ""),
            "imported_at": active.get("imported_at", ""),
            "bands": index.bands if index else [],
            "items": [index.candidate(k) for k in keys[request.offset:request.offset + request.limit]] if index else [],
            "total": len(keys), "mapping": mapping["label"] if mapping else "",
            "corrections": [r for r in rules if _same_type(r, request.category_id, request.type_id)
                            and r["shop"] == request.shop],
            "shops": sorted({r["shop"] for r in rules}),
        }

    def execute(self, cmd: OzonCommissionCommand, *, recommend=None):
        revision, state = self.store.read()
        if revision != cmd.revision:
            raise ValueError("佣金资料已变化，请重新读取")
        if cmd.action == "refresh":
            self._install(revision, state, *OzonCommissionTariffs.fetch())
        elif cmd.action == "import":
            self._install(revision, state, base64.b64decode(cmd.xlsx_base64, validate=True))
        else:
            if not cmd.category_id or not cmd.type_id:
                raise ValueError("请先选择模板商品类型")
            snapshot = self.snapshot()
            index = snapshot.index
            if not index or snapshot.revision != revision:
                raise ValueError("请先读取当前有效佣金表")
            if cmd.action == "recommend":
                if not recommend:
                    raise ValueError("未配置 AI 推荐")
                keys = index.shortlist(cmd.type_name, cmd.title)
                if not keys:
                    raise ValueError("没有相近的官方类型，请手动搜索")
                choices = [index.table.names[key] for key in keys]
                ranks = recommend(cmd.type_name, cmd.title, choices)
                items = [index.candidate(keys[i]) for i in dict.fromkeys(ranks) if 0 <= i < len(keys)]
                return {"ok": True, "items": items[:5]}
            if cmd.action in ("map", "unmap"):
                state["mappings"] = [m for m in state["mappings"] if not _same_type(m, cmd.category_id, cmd.type_id)]
                if cmd.action == "map":
                    key = index.keys.get(cmd.candidate_id)
                    if not key:
                        raise ValueError("请从当前官方表选择可用的类型和类目")
                    names = index.table.names[key]
                    state["mappings"].append({"category_id": cmd.category_id, "type_id": cmd.type_id,
                        "candidate_id": cmd.candidate_id, "label": f"{names['name_ru']} · {names['category_ru']}"})
            else:
                self._edit_rule(cmd, state, index)
            self.store.save(revision, state)
        return {"ok": True, "revision": revision + 1}

    @staticmethod
    def _edit_rule(cmd, state, index):
        if not cmd.shop or not cmd.band:
            raise ValueError("请选择目标 Ozon 店铺和价格档")
        rules = [r for r in state["corrections"] if not (
            _same_type(r, cmd.category_id, cmd.type_id) and r["shop"] == cmd.shop
            and commission_name(r["brand"]) == commission_name(cmd.brand) and r["band"] == cmd.band)]
        if cmd.action == "correct":
            if cmd.band not in index.bands or not re.fullmatch(r"\d{1,2}(?:\.\d{1,6})?", cmd.percent):
                raise ValueError("请核对佣金档及费率（0 至小于 100%）")
            if not cmd.evidence:
                raise ValueError("请填写费率核实依据")
            try:
                start, end = date.fromisoformat(cmd.valid_from), date.fromisoformat(cmd.valid_until)
            except ValueError as exc:
                raise ValueError("请填写有效的起止日期") from exc
            if start > end:
                raise ValueError("有效期结束日期不能早于开始日期")
            rules.append({"category_id": cmd.category_id, "type_id": cmd.type_id, "shop": cmd.shop,
                          "brand": cmd.brand, "band": cmd.band, "percent": cmd.percent,
                          "evidence": cmd.evidence, "valid_from": start.isoformat(), "valid_until": end.isoformat()})
        state["corrections"] = rules


__all__ = ["OzonCommissionLibrary", "CommissionSnapshot", "band_label"]
