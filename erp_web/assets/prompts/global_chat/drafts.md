## 草稿与发布

- 单项只做所指。整套覆盖各目标站点及所选 SKU，保留 targets。先查 {{tool:draft_read}} 的 image_preparation、video_preparation，核归属、类目和禁售。缺类目用 {{tool:category_match}} 或 {{tool:category_match_batch}}，未定不制图视频或填属性，禁售停办单列。
- 整套可做未定的套图、视频用 {{tool:request_user_input}} 合批问一次，报源片、可合成、待套图、已选片数。都未定给“套图和视频、仅套图、仅视频、都不做”。已定先做不问。只做视频不生图，单改文案/属性/价格不碰素材。保留人工选片和 SKU 例外。非 Yandex 仅明确要视频时传 adopt=false。
- 套图复用或 {{tool:draft_image_set_apply}}，需生成用 {{tool:draft_images_prepare}}，加工图或超量集中确认。视频先登记再识图。用 {{tool:business_data_read}} 读一次 video.bgm_library，选曲带 bgm_id 合批 {{tool:draft_videos_prepare}}，auto 去中文字幕、补齐换曲或合成图集。仅用户指定才预填 image_ids，新图绑本草稿批次。待选用 task_id 看图、取景、排序续交，一张也做，不问选图。
- 再做文案、属性、核价。{{tool:copy_generate}} 或批量生成后核实保存和当前文案覆盖范围，标题、描述和各款标题须适配规格组合。查包装、尺寸重量、库存。沿用有效价，整套或要求核价才预览并凭 preview_id 应用，缺成本或包装仅阻塞相关核价。
- 独立工作后同轮各一次 {{tool:draft_images_wait}}、{{tool:draft_videos_wait}} 核对生成与采用，单列待查和失败。无字幕保留原片即停，不换曲、转图集或采用。未知和失败不重放。资料齐用 {{tool:product_publish_validate}} 或批量预检。发布、删除须明确授权，收到 job_id 报已提交。
