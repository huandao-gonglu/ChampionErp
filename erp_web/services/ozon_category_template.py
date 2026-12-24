"""读取官方 XLSX 元数据，仅替换商品数据区，保留模板字典、校验和隐藏页。"""
from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
import io
import json
import posixpath
import re
import zipfile
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree as ET

from erp_web.schemas.ozon_template_export import OzonExportTemplate, OzonExportTemplateAttribute

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS = {"m": MAIN}
MAX_FILE_BYTES = 3 * 1024 * 1024
MAX_DESCRIBE_OPTIONS = 120

# 由基础字段或专用合规/媒体逻辑管理，不参与 AI 自动补全。
NON_AI_ATTRIBUTE_IDS = frozenset({
    "4191",   # 简介：直接复用 Yandex 原文描述
    "4381",   # 批次号
    "10098",  # 颜色样本（图片链接）
    "11254",  # JSON富内容
    "22232",  # 欧亚经济联盟的HS编码（关务合规）
    "22390",  # 组合成类似的产品
    "23249",  # 统一计量单位中的商品数量（白俄法定计量）
    "23536",  # 需要标记代码（诚实标签合规）
})
NON_AI_VALUE_TYPES = frozenset({"ImageURL", "URL"})


@dataclass(frozen=True)
class TemplateAttribute:
    column: str
    attr_id: str
    name: str
    value_type: str
    required: bool
    is_collection: bool
    max_value_count: int
    options: tuple[str, ...]
    option_lookup: dict[str, str]
    is_oversized: bool
    description: str
    ai_fillable: bool


def decode_template(value: str) -> bytes:
    try:
        data = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("模板文件编码无效，请重新选择 XLSX 文件") from exc
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("模板文件不能超过 3 MB")
    return data


def _xml(data: bytes) -> ET.Element:
    if b"<!DOCTYPE" in data.upper():
        raise ValueError("模板 XML 格式不受支持")
    return ET.fromstring(data)


def _extract_lookup_options(attr: dict) -> tuple[tuple[str, ...], dict[str, str]]:
    lookup = attr.get("LookupData")
    raw_values = lookup.get("Values") if isinstance(lookup, dict) else None
    if not isinstance(raw_values, dict):
        return (), {}
    ordered_ids = lookup.get("OrderedValueIDs") if isinstance(lookup, dict) else None
    options: list[str] = []
    seen_exact: set[str] = set()
    lookup_map: dict[str, str] = {}

    def _add(item: object) -> None:
        if not isinstance(item, dict):
            return
        raw_text = str(item.get("Value") or "")
        trimmed = raw_text.strip()
        if not trimmed or raw_text in seen_exact:
            return
        seen_exact.add(raw_text)
        options.append(raw_text)
        lookup_map.setdefault(trimmed.casefold(), raw_text)

    if isinstance(ordered_ids, list) and ordered_ids:
        for vid in ordered_ids:
            _add(raw_values.get(str(vid)))
    for item in raw_values.values():
        _add(item)
    return tuple(options), lookup_map


class OzonCategoryTemplate:
    """从工作簿的类目元数据、表头和类型字典解析导出字段。"""

    def __init__(self, data: bytes):
        self.data = data
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                entries = archive.infolist()
                if (len(entries) > 2000 or sum(e.file_size for e in entries) > 48 * 1024 * 1024
                        or len({e.filename for e in entries}) != len(entries)):
                    raise ValueError("模板文件过大或包含重复文件")
                self.parts = {e.filename: archive.read(e) for e in entries}
            if any("vbaproject" in name.lower() for name in self.parts):
                raise ValueError("请使用无宏的官方 XLSX 类目模板")
            strings = _xml(self.parts.get("xl/sharedStrings.xml", f'<sst xmlns="{MAIN}"/>'.encode()))
            self.strings = ["".join(t.text or "" for t in item.findall(".//m:t", NS)) for item in strings]
            workbook = _xml(self.parts["xl/workbook.xml"])
            relationships = _xml(self.parts["xl/_rels/workbook.xml.rels"])
            targets = {r.get("Id"): posixpath.normpath(posixpath.join("xl", r.get("Target", "")))
                       if not r.get("Target", "").startswith("/") else r.get("Target", "").lstrip("/")
                       for r in relationships}
            sheets = {s.get("name"): targets[s.get(f"{{{REL}}}id")] for s in workbook.find("m:sheets", NS)}
            configs = self._cells(sheets["configs"])
            config = {configs.get(f"A{i}", ""): configs.get(f"B{i}", "") for i in range(1, 30)}
            chunks = self._cells(sheets["info"])
            raw_info = "".join(v for _, v in sorted(chunks.items(), key=lambda pair: _column_number(pair[0])))
            self.info = json.loads(base64.b64decode(raw_info, validate=True))
            self.category_id = config["DESCRIPTION_CATEGORY_ID"]
            self.currency = config["CURRENCY"]
            self.first_row = int(config["PRODUCTS_FIRST_DATA_ROW_INDEX"])
            self.title_row = int(config["PRODUCTS_TITLE_ROW_INDEX"])
            self.path = sheets[self.info["additional_column_by_name"]["list_name"]]
            cells = self._cells(self.path)
            headers = {ref.removesuffix(str(self.title_row)): value.strip() for ref, value in cells.items()
                       if re.fullmatch(rf"[A-Z]+{self.title_row}", ref) and value.strip()}
            self.headers = {col: title.rstrip("*").strip() for col, title in headers.items()}
            self.columns = {name: col for col, name in self.headers.items()}
            required = {col for col, title in headers.items() if title.endswith("*")}
            self.styles = {re.sub(r"\d+$", "", c.get("r", "")): c.get("s")
                           for c in _xml(self.parts[self.path]).findall(f'm:sheetData/m:row[@r="{self.first_row}"]/m:c', NS)}
            offer_col = self.info["additional_column_by_name"]["offer_id"]
            if any(ref.startswith(self.columns[offer_col]) and re.fullmatch(self.columns[offer_col]+r"\d+", ref)
                   and int(re.search(r"\d+$", ref).group()) >= self.first_row and value for ref, value in cells.items()):
                raise ValueError("请上传空白类目模板，避免覆盖已有商品")
            self._read_fields(required, cells)
        except (KeyError, IndexError, TypeError, AttributeError, RuntimeError, ValueError, zipfile.BadZipFile, ET.ParseError) as exc:
            if isinstance(exc, ValueError) and not isinstance(exc, (binascii.Error, ET.ParseError, json.JSONDecodeError)):
                raise
            raise ValueError("无法读取 Ozon 官方类目模板，请重新下载空白 XLSX 模板") from exc

    def _cells(self, path: str) -> dict[str, str]:
        result = {}
        for cell in _xml(self.parts[path]).findall("m:sheetData/m:row/m:c", NS):
            value = cell.findtext("m:v", default="", namespaces=NS)
            if cell.get("t") == "s":
                value = self.strings[int(value)]
            elif cell.get("t") == "inlineStr":
                value = "".join(t.text or "" for t in cell.findall("m:is//m:t", NS))
            result[cell.get("r", "")] = value
        return result

    def _read_fields(self, required: set[str], cells: dict[str, str]) -> None:
        self.category = self.info["name"].strip()
        if not self.category or not self.category_id.strip():
            raise ValueError("模板缺少类目信息，请重新下载官方类目模板")
        if self.currency != "CNY":
            raise ValueError("当前支持 CNY 模板，请下载人民币模板；不会自动换汇")
        if not 0 < self.title_row < self.first_row:
            raise ValueError("模板未标明有效的表头和商品起始行")

        names = self.info["additional_column_by_name"]
        attributes = self.info["attributes"]
        brand = attributes.get("85", {})
        self.no_brand = names.get("no_brand", "").strip()
        self.brand_values = {str(v["Value"]) for v in brand.get("LookupData", {}).get("Values", {}).values()}
        self.brand_dictionary_complete = bool(self.brand_values) and not brand.get("IsOversized", False)
        self.promotion_no = names.get("promotion_no", "")
        self.promotion_yes = names.get("promotion_yes", "")
        common = {"offer_id": "offer_id", "title": "name", "price": "price", "barcode": "barcode",
                  "weight_g": "weight", "width_mm": "width", "height_mm": "height", "length_mm": "depth",
                  "main_image": "picture", "images": "pictures", "type": "desc_type", "review_promo": "review_promo"}
        labels = {key: names.get(source) for key, source in common.items()}
        labels.update(brand=brand.get("Name"), model=attributes.get("9048", {}).get("Name"))
        self.field_columns = {key: self.columns[label] for key, label in labels.items() if label in self.columns}
        if "review_promo" in self.field_columns and not self.promotion_no:
            raise ValueError("模板缺少关闭加速评价收集的选项")
        # 同时读取星号和隐藏属性。部分模板只在元数据里声明必填。
        for attr_id, attr in attributes.items():
            if attr.get("IsRequired"):
                column = self.columns.get(attr.get("LongName")) or self.columns.get(attr.get("Name"))
                if attr_id == "8229":
                    column = self.field_columns.get("type", column)
                if not column:
                    raise ValueError(f"模板中的必填属性“{attr.get('Name') or attr_id}”缺少对应表头")
                required.add(column)

        raw_types = attributes.get("8229", {}).get("LookupData", {}).get("Values", {})
        self.type_ids: dict[str, str] = {}
        type_options: list[str] = []
        ambiguous_types: set[str] = set()
        if isinstance(raw_types, dict):
            for raw_key, item in raw_types.items():
                if not isinstance(item, dict):
                    continue
                value = str(item.get("Value") or "").strip()
                if not value:
                    continue
                type_options.append(value)
                raw_id = item.get("ID")
                type_id = str(raw_id if raw_id not in (None, "") else raw_key).strip()
                if type_id and value not in ambiguous_types:
                    if value in self.type_ids and self.type_ids[value] != type_id:
                        # 同名不同 ID 时不把第一条当作确定的佣金映射。
                        ambiguous_types.add(value)
                        del self.type_ids[value]
                    else:
                        self.type_ids[value] = type_id
        self.type_options = list(dict.fromkeys(type_options))
        type_col = self.field_columns.get("type")
        default = cells.get(f"{type_col}{self.first_row}", "").strip()
        self.product_type = default if default and (not self.type_options or default in self.type_options) else ""
        if not self.product_type and len(self.type_options) == 1:
            self.product_type = self.type_options[0]

        known = {col: key for key, col in self.field_columns.items()}
        self.required_fields = {known.get(col, col): name for col, name in self.headers.items() if col in required}
        self.extra_fields = {col: self.headers[col] for col in self.headers if col in required and col not in known}
        optional = {"variant": "颜色名称", "size_cm": "长度，厘米"}
        self.optional_columns = {key: self.columns[name] for key, name in optional.items()
                                 if name in self.columns and self.columns[name] not in required}
        # 多种类型可以逐 SKU 选择；单一类型或官方预填值直接用于预览。
        if type_col and (len(self.type_options) > 1 or not self.product_type):
            self.extra_fields["type"] = self.headers[type_col]

        # 解析主工作表上所有可写模板属性（必填 + 选填），保留完整字典与约束供规则映射、AI 补全和人工编辑使用。
        parsed_attrs: dict[str, TemplateAttribute] = {}
        for attr_id, attr in attributes.items():
            if not isinstance(attr, dict):
                continue
            attr_id_str = str(attr_id)
            column = self.columns.get(attr.get("LongName")) or self.columns.get(attr.get("Name"))
            if not column or column in known:
                continue
            value_type = str(attr.get("Type") or "String")
            is_collection = bool(attr.get("IsCollection"))
            max_count = int(attr.get("MaxValueCount") or 0)
            options, option_lookup = _extract_lookup_options(attr)
            is_oversized = bool(attr.get("IsOversized"))
            raw_label = attr.get("Label")
            description = str(raw_label.get("Value") if isinstance(raw_label, dict) else "").strip()
            ai_fillable = (
                attr_id_str not in NON_AI_ATTRIBUTE_IDS
                and value_type not in NON_AI_VALUE_TYPES
            )
            parsed_attrs[column] = TemplateAttribute(
                column=column,
                attr_id=attr_id_str,
                name=self.headers[column],
                value_type=value_type,
                required=column in required,
                is_collection=is_collection,
                max_value_count=max_count,
                options=options,
                option_lookup=option_lookup,
                is_oversized=is_oversized,
                description=description,
                ai_fillable=ai_fillable,
            )
        # 兼容极简模板中仅在表头带 * 声明必填、未出现在 info.attributes 中的列。
        for column, name in self.extra_fields.items():
            if column == "type" or column in parsed_attrs:
                continue
            parsed_attrs[column] = TemplateAttribute(
                column=column,
                attr_id="",
                name=name,
                value_type="String",
                required=True,
                is_collection=False,
                max_value_count=0,
                options=(),
                option_lookup={},
                is_oversized=False,
                description="",
                ai_fillable=True,
            )
        self.attributes: dict[str, TemplateAttribute] = dict(
            sorted(parsed_attrs.items(), key=lambda pair: _column_number(pair[0]))
        )
        self.attributes_by_id: dict[str, TemplateAttribute] = {
            item.attr_id: item for item in self.attributes.values() if item.attr_id
        }
        self.writable_template_keys: frozenset[str] = frozenset(self.extra_fields) | frozenset(self.attributes)

        self.extra_numeric = {}
        for column, attr in self.attributes.items():
            if attr.value_type in {"Integer", "Decimal"} and not attr.is_collection:
                self.extra_numeric[column] = attr.value_type

    def validate_attribute_value(self, column: str, raw_value: str, *, strict_dictionary: bool = False) -> tuple[str, str]:
        """校验并规范化模板属性值，返回 (规范化值, 错误信息)。"""
        attr = self.attributes.get(column)
        if attr is None:
            return raw_value.strip(), ""
        text = raw_value.strip()
        if not text:
            return "", ""
        if attr.value_type in {"Integer", "Decimal"} and not attr.is_collection:
            try:
                num = Decimal(text)
                valid = num.is_finite() and (attr.value_type != "Integer" or num == num.to_integral_value())
            except InvalidOperation:
                valid = False
            if not valid:
                return text, attr.name + ("须为整数" if attr.value_type == "Integer" else "须为数字")
            formatted = format(num, "f")
            if "." in formatted:
                formatted = formatted.rstrip("0").rstrip(".")
            return formatted, ""
        if attr.value_type == "Boolean":
            lowered = text.casefold()
            if lowered in {"да", "yes", "true", "是", "1"}:
                return "Да", ""
            if lowered in {"нет", "no", "false", "否", "0"}:
                return "Нет", ""
            return text, f"{attr.name}须为“Да”或“Нет”"
        if attr.options:
            parts = [part.strip() for part in re.split(r"[;；\n]+", text) if part.strip()] if attr.is_collection else [text]
            matched: list[str] = []
            invalid: list[str] = []
            for part in parts:
                canonical = attr.option_lookup.get(part.casefold())
                if canonical is not None:
                    if canonical not in matched:
                        matched.append(canonical)
                else:
                    invalid.append(part)
            if invalid and (strict_dictionary or (not attr.is_oversized and not attr.is_collection)):
                return text, f"{attr.name}包含不在模板字典中的选项：{', '.join(invalid[:3])}"
            if matched:
                if attr.is_collection:
                    if attr.max_value_count > 0:
                        matched = matched[:attr.max_value_count]
                    if invalid:
                        # 非严格模式下保留字典匹配项 + 手动项
                        for part in invalid:
                            if attr.max_value_count <= 0 or len(matched) < attr.max_value_count:
                                matched.append(part)
                    return ";".join(matched), ""
                return matched[0], ""
        return text, ""

    def describe(self) -> OzonExportTemplate:
        attr_list: list[OzonExportTemplateAttribute] = [
            {
                "column": attr.column,
                "attr_id": attr.attr_id,
                "name": attr.name,
                "value_type": attr.value_type,
                "required": attr.required,
                "is_collection": attr.is_collection,
                "max_value_count": attr.max_value_count,
                "options": list(attr.options[:MAX_DESCRIBE_OPTIONS]),
                "options_total": len(attr.options),
                "ai_fillable": attr.ai_fillable,
                "description": attr.description[:240],
            }
            for attr in self.attributes.values()
        ]
        return {
            "category": self.category,
            "category_id": self.category_id,
            "type_ids": self.type_ids,
            "currency": self.currency,
            "required_fields": list(self.required_fields.values()),
            "extra_fields": self.extra_fields,
            "type_options": self.type_options if "type" in self.extra_fields else [],
            "attributes": attr_list,
        }

    def fill(self, rows: list[dict[str, str]]) -> bytes:
        source = self.parts[self.path].decode("utf-8")
        match = re.search(r"<sheetData\b[^>]*>(.*?)</sheetData>", source, re.S)
        if match is None:
            raise ValueError("模板数据区格式不受支持")
        headers = [m.group() for m in re.finditer(r'<row\b[^>]*\br="(\d+)"[^>]*>.*?</row>', match[1], re.S)
                   if int(m[1]) < self.first_row]
        if len(headers) != self.first_row - 1:
            raise ValueError("模板说明行不完整")
        data_rows = []
        numeric = {"price", "weight_g", "width_mm", "height_mm", "length_mm", "size_cm"}
        # 按列字母去重：优先使用 field_columns 与 attributes，兼容旧合成模板的 optional_columns。
        col_to_key: dict[str, str] = {}
        for key, col in self.optional_columns.items():
            col_to_key[col] = key
        for col in self.attributes:
            col_to_key[col] = col
        for col in self.extra_fields:
            if col != "type":
                col_to_key[col] = col
        for key, col in self.field_columns.items():
            col_to_key[col] = key
        if "№" in self.columns:
            col_to_key[self.columns["№"]] = "sequence"
        ordered_columns = sorted(((key, col) for col, key in col_to_key.items()), key=lambda pair: _column_number(pair[1]))
        for index, fields in enumerate(rows, self.first_row):
            row = ET.Element("row", {"r": str(index)})
            values = {**fields, "review_promo": self.promotion_no, "sequence": str(index - self.first_row + 1)}
            for key, column in ordered_columns:
                value = values.get(key, "")
                if not value:
                    continue
                attrs = {"r": f"{column}{index}"}
                if self.styles.get(column):
                    attrs["s"] = self.styles[column]
                cell = ET.SubElement(row, "c", attrs)
                if key in numeric or key in self.extra_numeric or key == "sequence":
                    ET.SubElement(cell, "v").text = str(Decimal(value))
                else:
                    cell.set("t", "inlineStr")
                    ET.SubElement(ET.SubElement(cell, "is"), "t", {"xml:space": "preserve"}).text = value
            data_rows.append(ET.tostring(row, encoding="unicode"))
        replacement = "<sheetData>" + "".join(headers + data_rows) + "</sheetData>"
        changed = source[:match.start()] + replacement + source[match.end():]
        last_row = self.first_row + len(rows) - 1
        changed = re.sub(r'(<dimension\b[^>]*ref="[A-Z]+\d+:[A-Z]+)\d+("[^>]*>)', lambda m: m[1]+str(last_row)+m[2], changed)
        changed = re.sub(r'(<autoFilter\b[^>]*ref="[A-Z]+\d+:[A-Z]+)\d+("[^>]*>)', lambda m: m[1]+str(last_row)+m[2], changed)
        workbook = self.parts["xl/workbook.xml"].decode("utf-8")
        workbook = re.sub(r'(<definedName\b(?=[^>]*localSheetId="0")(?=[^>]*name="_xlnm._FilterDatabase")[^>]*>)([^<]*)(</definedName>)',
                          lambda m: m[1]+re.sub(r'(\$[A-Z]+\$)\d+$', lambda v: v[1]+str(last_row), m[2])+m[3], workbook)
        output = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(self.data)) as original, zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for entry in original.infolist():
                content = changed.encode("utf-8") if entry.filename == self.path else workbook.encode("utf-8") if entry.filename == "xl/workbook.xml" else self.parts[entry.filename]
                archive.writestr(entry, content)
        return output.getvalue()


def _column_number(reference: str) -> int:
    result = 0
    for letter in re.sub(r"\d+$", "", reference):
        result = result * 26 + ord(letter) - ord("A") + 1
    return result


__all__ = ["OzonCategoryTemplate", "TemplateAttribute", "decode_template"]
