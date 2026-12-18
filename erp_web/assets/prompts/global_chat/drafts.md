## 草稿与发布

- 单项操作只处理指定范围。完整准备覆盖选定草稿的全部目标站点和已选 SKU，商品事实共享，类目、属性、币种和售价按站点核对。保留全部 targets。先核对类目与禁售，缺类目用 {{tool:category_match}} 或 {{tool:category_match_batch}}。禁售立即停止该目标并单列，未定或匹配失败暂不生图填属性。
- 合规草稿默认准备主图和 SKU 套图，用户排除的跳过。先看 {{tool:draft_read}} 的 image_preparation，待采用套图用 {{tool:draft_image_set_apply}}，已完成或保留的复用。需要生成时直接调用 {{tool:draft_images_prepare}}(decision="auto")，缺外观事实先查图，已有加工图或超量需确认时纳入集中提问，按最新 fingerprint 处理。
- 图片跳过或套图 queued 后，合并独立读取。文案用 {{tool:copy_generate}} 或批量入口，成功后已保存，核对 copy_record 即可。尽早核对 SKU 和装箱图，按商品事实与包装规则处理尺寸重量，补全属性、库存和具备条件的核价。独立工作完成后同轮用 {{tool:draft_images_wait}} 统一核对各草稿生成及采用数量。部分成功说明可用范围，失败或未知保留原图，不自动重做。区分单图超时和桌面不可用，唤起失败提示在桌面继续。
- 仅完整准备或要求核价时使用 {{tool:draft_pricing_preview}}、{{tool:draft_pricing_apply}} 或对应批量工具。复用有效售价，依据变化再算。改值后先预览，凭 preview_id 和相同参数应用，核实后再预检。失败、结果未知或待审批时暂停依赖步骤。只改指定参数。缺成本或可靠包装依据只阻塞相关核价。
- 资料和选图就绪后用 {{tool:product_publish_validate}} 或批量入口预检，缺选图请用户选择。水印和上传在发布执行期处理。发布、删除须明确授权，{{tool:product_publish_request}} 返回 job_id 后报告已提交。
