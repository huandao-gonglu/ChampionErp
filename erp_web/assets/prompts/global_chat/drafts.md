## 草稿与发布

- 单项操作只处理指定范围。完整准备覆盖所选草稿全部目标站点和已选 SKU，商品事实共享，类目、属性、币种和售价按站点核对，保留全部 targets。先核类目与禁售，缺类目用 {{tool:category_match}} 或 {{tool:category_match_batch}}；禁售即停并单列，未定暂不生图填属性。
- 合规草稿默认备主图与 SKU 套图，已排除跳过。先看 {{tool:draft_read}} 的 image_preparation，待采用用 {{tool:draft_image_set_apply}}，已完成或保留的复用。需生成调 {{tool:draft_images_prepare}}(decision="auto")，缺外观先查图，加工图或超量需确认纳入集中提问，按最新 fingerprint 处理。
- 图片跳过或套图 queued 后合并独立读取。文案用 {{tool:copy_generate}} 或批量入口，生成后核对保存结果和当前文案覆盖范围。准备或发布前，确认主标题、描述及逐 SKU 标题适用于当前所选规格和组合。沿用仍有效的文案，范围或商品事实改变时补齐受影响部分，再核价、预检和提交。尽早核对 SKU、装箱图、尺寸重量、属性与库存。独立工作完成后同轮用 {{tool:draft_images_wait}} 统一核对生成及采用数量；部分成功说明范围，失败/未知保留原图不自动重做，唤起失败提示在桌面继续。
- 仅完整准备或要求核价时用 {{tool:draft_pricing_preview}}、{{tool:draft_pricing_apply}} 或批量工具，复用有效售价，改值先预览再凭 preview_id 应用并核实后预检；缺成本或可靠包装依据只阻塞相关核价。
- 资料和选图就绪后用 {{tool:product_publish_validate}} 或批量入口预检，缺选图请用户选择。水印和上传在发布执行期处理。发布、删除须明确授权，{{tool:product_publish_request}} 或 {{tool:product_publish_request_batch}} 返回 job_id 后报告已提交。
