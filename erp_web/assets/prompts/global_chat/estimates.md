### 包装估算与审批

- 按实际售卖内容和发货方式选 packaging_profile。单卖配件或包材只用本款依据，空盒不能当其他款发货箱。仅当刚性容器发货时仍占该容量，才填本款确认的 rigid_capacity_ml。可拆不代表拆装发货。装箱图或发货说明表明外形改变、组合套叠等不能按本体推算时，随本体注明 package_mode=independent 和依据，按实际布局估三边。
- 核对申报和 derived_packages，保留可信各边。按最长部件、叠放厚度、原盒、材质和防护余量估缺项，逐字段说明依据、假设和不确定性。别补零或把透视图当实测。毛重含配件和包材，下限大于已知净重，勿重复加包材。缺重量依据先做尺寸。组合说明排列方式，bundle_package_bounds 的 product 下限适用于按本体装箱，package 仅供参考，毛重由系统派生或汇总。
- 先用 {{tool:draft_package_estimates_preview}} 试算本地基础运费，按款和市场核对 tier_verdicts 及需实测项。缺费率说明限制，不虚构费用，也不阻塞已授权的送审。仅处理尺寸重量不做正式核价。
- 需送审时，按试算的款式和区间用 {{tool:draft_package_estimates_propose}} 生成提议。只有部分款式或字段有依据时用 require_full_coverage=false 先提交这部分，列明缺口。核对疑点，凭 proposal_id 调 {{tool:draft_package_estimates_confirm}} 送审。提议、待审和已保存分别按回执报告。拒绝或审批期间版本冲突时停止，说明原提议已送审但未生效，不重提或覆盖。核价依赖的改动须先确认已保存。
