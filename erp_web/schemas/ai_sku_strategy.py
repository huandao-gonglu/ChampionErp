"""主对话 SKU 经营策略模型、版本化模板与指令渲染。

策略决定销售方案，不改变工具审批模式（ask/auto/full）或业务权限。
"""

from __future__ import annotations

from typing import Any, Literal, TypedDict, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

AiSkuStrategyMode = Literal["as_is", "value_first", "profit_first", "custom"]
AI_SKU_STRATEGY_MODES = ("as_is", "value_first", "profit_first", "custom")
AI_SKU_STRATEGY_TEMPLATE_VERSION = "v3"
MAX_CUSTOM_STRATEGY_CHARS = 1000

STRATEGY_LABELS: dict[AiSkuStrategyMode, str] = {
    "as_is": "原样上架",
    "value_first": "性价比优先",
    "profit_first": "利润优先",
    "custom": "自定义",
}


class AiSkuStrategyDefault(TypedDict):
    mode: AiSkuStrategyMode
    custom_note: str


def normalize_ai_sku_strategy_mode(value: object = "as_is") -> AiSkuStrategyMode:
    if value not in AI_SKU_STRATEGY_MODES:
        raise ValueError(
            "经营策略只能是 as_is（原样上架）、value_first（性价比优先）、"
            "profit_first（利润优先）或 custom（自定义）。"
        )
    return cast(AiSkuStrategyMode, value)


def normalize_ai_sku_strategy_default(value: object = None) -> AiSkuStrategyDefault:
    if value is None:
        return {"mode": "as_is", "custom_note": ""}
    if not isinstance(value, dict):
        raise ValueError("默认经营策略必须是对象。")
    mode = normalize_ai_sku_strategy_mode(value.get("mode", "as_is"))
    raw_note = value.get("custom_note", "")
    if raw_note is None:
        raw_note = ""
    if not isinstance(raw_note, str):
        raise ValueError("自定义经营策略说明必须是字符串。")
    note = raw_note.strip()
    if len(note) > MAX_CUSTOM_STRATEGY_CHARS:
        raise ValueError(f"自定义经营策略说明不能超过 {MAX_CUSTOM_STRATEGY_CHARS} 字符。")
    return {
        "mode": mode,
        "custom_note": note if mode == "custom" else "",
    }


class AiSkuStrategySelection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: AiSkuStrategyMode = "as_is"
    template_version: str = Field(default=AI_SKU_STRATEGY_TEMPLATE_VERSION, max_length=32)
    custom_note: str = Field(default="", max_length=MAX_CUSTOM_STRATEGY_CHARS)

    @field_validator("custom_note", mode="before")
    @classmethod
    def _clean_note(cls, value: Any) -> str:
        if value is None:
            return ""
        if not isinstance(value, str):
            raise ValueError("自定义经营策略说明必须是字符串。")
        return value.strip()

    @model_validator(mode="after")
    def _normalize_for_mode(self) -> "AiSkuStrategySelection":
        if self.mode != "custom" and self.custom_note:
            object.__setattr__(self, "custom_note", "")
        return self

    def to_message_metadata(self, *, template_version: str = AI_SKU_STRATEGY_TEMPLATE_VERSION) -> dict[str, str]:
        return {
            "mode": self.mode,
            "template_version": template_version,
            "custom_note": self.custom_note if self.mode == "custom" else "",
        }


_VALUE_FIRST_RULES = (
    "以下仅用于 SKU 经营优化或整套准备。查询、单项修改、仅清洗或仅试算守原范围，试算不改商品或草稿。"
    "以用户指定的款式、数量和排除项为准。\n"
    "1. 按草稿对齐全部目标和已选启用 SKU，读完分页。查 ERP 组合用 product.skus 的 is_bundle 和 bundle_components，与原厂套装分开计数。"
    "先分清适配、用途、规格、套装清单、计价和起订单位。"
    "单件不能直拍但同款按倍数可买时，先用实际起订倍数构造同款组合候选再决定勾选，核实单件与整盒的成本、库存、毛重口径，"
    "不可重复乘件数。数量、兼容性或实发内容不明先核实，勿直接拼装或把全取消当完成。\n"
    "2. 每个可替代组对照现售规格、合理的小包装和多件装。低货值轻小耗材主动试同款补充装及原厂套装，"
    "比较运费摊薄和跳档前后的合理倍数。不同消耗配比按实际用途比较，不能按零件总数比单价。"
    "长度、容量等密集规格按相同材质、宽度、颜色等分组逐档比较。耐用品、不同适配尺寸及有独立场景的单件可保留，不强凑组合，不给 SPU 设统一 SKU 上限。\n"
    "3. 缺包装先查本款来源、原图及可比装箱事实，允许估算时用 temp_package 给出有依据的区间，仅供试算。"
    "仅因本体长于包装、装法不明或同值存疑不得覆盖申报。无合理区间或结果可能反转时保留原方案，明确待核实项，继续其余组。\n"
    "4. 每个候选填 comparison_group、comparable_units 和 comparable_unit_label。同卡不等于可比，按实际同卡选仓后的市场、币种和组评估。"
    "以最小可购档为基准，逐档算多付金额、多得数量和单位降幅。优先选平均单件售价最低的可行方案，均价同等优先低总价。"
    "小幅加价就能大幅增量时复核小档需求。精简正常在售小包装须有报价证明价值被覆盖且无独立用途，不能只看单价。\n"
    "5. 生文生图前按目标清单逐份核对已试算、有据无需组合、受阻三类结果，不能只检查工具返回的草稿。"
    "看 unsubmitted_sku_count 或 unsubmitted_sku_ids，超限按可比组分批，按原 SKU 合并覆盖。"
    "子件入组不代表原销售单位已比较。只试一档、排除或缺报价不能证明最优。遗漏先补算，不能比较的说明依据。"
    "授权核价后用 draft.pricing 的逐款已存售价与利润率复核。若排序变化，先查差异再下结论。\n"
    "收尾逐份简报原选→现选、新增与取消数、保留或调整理由。列明关键档总价、每单位价、加价换得数量、节省比例和利润率，"
    "区分正式报价与估算。未改、未试算和受阻草稿也逐份交代，不能用资料齐全或预检通过代替经营结论。"
)


_VALUE_FIRST_QUANTITY_RULES = (
    "数量档验收（仅经营优化或整套准备）：逐款区分可补充耗材、耐用品、不同适配和不同配比套装。"
    "对滤网、尘袋、抹布等低货值轻小耗材，首批就用 pack_multipliers（如 [2,4]，按实际消耗、起订和运费档选倍数）"
    "或显式候选比较同款补充装。原厂一包多件按实际可比量展开。同卡组显式纳入拟保留档，如 a 和 a_x2，调整后重核选仓。"
    "unsubmitted_sku_count=0 仅表示已提交。逐市场检查 quantity_count，只有一档的耗材必须补算或逐组说明缺货、装箱等具体障碍，"
    "优先复核 shipping_above_cost_ids，不能将不同适配或混合套装充作同款数量档。"
    "逐档看 quantity_steps。review_smaller 表示大档总价不高，或加价不超10%且增量至少50%。"
    "逐组给出小档的独立用途证据和去留结论。证据不足或估算会反转时保留待核，禁止自动删款。"
    "多稿合批，脚本仅回传差异、缺口、异常与关键报价，按需展开。"
)


def sku_strategy_instructions(strategy: dict[str, Any] | None) -> str:
    """生成本条任务消息绑定的经营策略指令（不修改 UserPromptPart 原文，不授予额外权限）。"""
    if not isinstance(strategy, dict):
        return ""
    try:
        mode = normalize_ai_sku_strategy_mode(strategy.get("mode", "as_is"))
    except ValueError:
        return ""
    version = str(strategy.get("template_version") or AI_SKU_STRATEGY_TEMPLATE_VERSION).strip()
    custom_note = str(strategy.get("custom_note") or "").strip() if mode == "custom" else ""
    label = STRATEGY_LABELS[mode]
    lines = [
        f"本任务经营策略（随发起消息固定，模板版本 {version}）：{label}（{mode}）。",
        "优先级：本条消息中的明确要求 > 本经营策略 > 兼容的个人长期补充偏好。",
        "策略仅决定销售方案（清洗与套装设计），不改变审批权限（ask/auto/full）或核价利润率参数；"
        "所有策略都必须先执行二元 SKU 清洗：仅针对“能否直拍成交”的可售性证据不足（如无法判断是否定制、赠品、补差价或起订受限）"
        "才暂取消勾选并列入待核实清单；正常可售且有库存的现货若仅存在包装尺寸/毛重缺失、存疑或“包装毛重小于原图净重”等警告，"
        "属于后续包装估算与称重核实范畴，不得在清洗阶段因此取消勾选（试算时可用 temp_package 估算并在结果中提醒核实）。",
    ]
    comparison_rules = (
        "允许精简成本、包装、起订、实物图与关键属性全同的纯名称重复规格（颜色/尺码/容量/材质差异不算重复），"
        "并调整销售单位。结合实际用途、消耗周期、储存条件、原厂包装与起订约束确定合理购买范围（不设全局金额上限，不为摊薄运费无限加件）；"
        "当商品标题或系列本身属于套装、但来源 SKU 按不同器型或配件拆卖时，优先评估同花色/同系列的互补功能套装（并对照平台套装类目表达能力与变体字段），与单品多件装一并比较，不只局限拆单品草稿。"
        "对高频消耗品（如一次性手套、海绵、袋装耗材），除比较供应商现有包装档外，还应主动试算将最大原厂包按合理囤货倍数（如 ×2）拼包是否显著降单价。"
        "先核对平台合卡表达能力（Mercado 传统模式拦截多 SKU 合卡，User Products 可用自定义规格；Ozon/Yandex 须有合卡属性与变体字段，不编造差异值）。"
        "主动清除免审批试算前置阻塞：草稿缺类目或需对比单品/套装类目时，试算可传 target_category_ids 临时查佣金，确认方案后直接调用 category_match 落类目；"
        "若主档采集净重/本体尺寸明显粗糙统一且原图或 OCR 已有明确单件数值，在优化范围内直接先用 product_sku_facts_update 修正待组合子件本体事实（或试算时传 temp_package 注明依据），不得因缺类目或未核实采集净重停手。"
        "调用 draft_bundle_pricing_simulate_batch（多草稿务必合批，单草稿用 draft_bundle_pricing_simulate）在同一口径下比较候选（3包×10张按30张算，同类容量按每100ml/100g，功能互补按完整套比，临时尺寸区间仅留试算记录；"
        "先排除亏损、缺货、不可达方案，检查运费跳档前后；Yandex 同卡保留 2 个及以上 SKU 时须传入 co_publish_groups 校验统一选仓与运费变化）。"
        "批量处理多份草稿时，若 draft_attributes_read_batch 返回 duplicate_product_groups（多份草稿指向同一商品 product_id），"
        "须显式向用户确认是否重复或分开定位，不得静默按两套不一致方案分别修改；若多份草稿在首轮即确认缺可靠发货毛重等阻断事实，应尽早一次性经 request_user_input 询问，不要先空跑多轮文案/预检再提问。"
    )
    gradient_rule = (
        "同组通常保留 1～3 个有明确价值的梯度；取消单件装须有可验证依据（亏损、低于平台起售额、运费占比畸高或被同组更优梯度完全覆盖）。"
    )
    if mode == "as_is":
        lines.append(
            "策略要求：清洗后保留原有正常销售单位与选择。可提示套装机会，但不得主动创建组合 SKU、"
            "精简正常规格或取消正常单件装。"
        )
    elif mode == "value_first":
        # 续接已发起的旧任务时保留该条消息绑定的经营策略。
        if version == "v1":
            lines.append(f"策略要求：{comparison_rules}保留平均单件售价最低的可行方案。{gradient_rule}")
        else:
            lines.append(f"策略要求：{comparison_rules}{gradient_rule}\n{_VALUE_FIRST_RULES}")
            if version != "v2":
                lines.append(_VALUE_FIRST_QUANTITY_RULES)
    elif mode == "profit_first":
        lines.append(
            f"策略要求：{comparison_rules}"
            "优先保留单件利润（订单利润÷可比单位数）最高的可行方案，同分取件数少者；不得调整定价参数，也不要把单笔订单利润当作销量或总利润预测。"
            f"{gradient_rule}"
        )
    else:
        lines.append(
            "策略要求：按下方自定义说明执行，未涉及的部分沿用原样上架（不主动创建套装或取消正常单件）。"
        )
        if custom_note:
            lines.append(f"用户自定义说明：{custom_note}")
        else:
            lines.append("用户未填写具体自定义说明，当前按原样上架保守执行。")
    lines.append(
        "执行收尾：解读试算时须区分跨档与同档价差——仅 crosses_tier=true 表示估算区间跨运费渠道或发布仓；若 crosses_tier=false 但 estimate_needs_review=true，"
        "表示仍在同一渠道内仅估算价差超过 1%，不得误说成跨运费档。若 draft_bundle_pricing_simulate / draft_bundle_pricing_simulate_batch 或 co_publish_groups 因外部请求上限（如 AI_EXTERNAL_REQUEST_BUDGET）"
        "或其他错误失败，不得静默沿用旧试算结果继续落库，必须如实报告受阻项。预检通过但仍存在 NEED_REVIEW_ATTRIBUTES 等属性待复核警告时，应优先核对清理或在最终汇报中明确列出。新建组合 SKU 后若变体检查冲突，优先为组合补齐继承自子件的可区分字段（如颜色/款式名），"
        "不要仅取消勾选把未使用的孤儿组合留在主档；确需放弃时向用户说明并通过 draft_bundle_sku_delete 审批清理。批处理多份草稿并在中途发起 request_user_input 后，"
        "恢复完成时必须在最终回复一次性汇总本任务修改过的全部草稿结果（各自保留/取消数量、新建组合、未处理项及待重做项），不得只汇报刚才提问的那一份。"
        "修改历史草稿勾选后明确列出需重做的正式报价、新组合尺寸、sku_titles/copy_warnings 文案与套装图。仅试算任务零写入。"
    )
    return "\n".join(lines)


__all__ = [
    "AI_SKU_STRATEGY_MODES",
    "AI_SKU_STRATEGY_TEMPLATE_VERSION",
    "AiSkuStrategyDefault",
    "AiSkuStrategyMode",
    "AiSkuStrategySelection",
    "MAX_CUSTOM_STRATEGY_CHARS",
    "STRATEGY_LABELS",
    "normalize_ai_sku_strategy_default",
    "normalize_ai_sku_strategy_mode",
    "sku_strategy_instructions",
]
