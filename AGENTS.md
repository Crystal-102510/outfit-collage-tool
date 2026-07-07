# AGENTS.md

本文件是本项目后续修改前必须先阅读和维护的要求文档。任何涉及代码、配置、模板、接口、字段、运行流程或用户可见说明的改动，都先更新对应文档，再改实现。

## 项目目标

本项目是一个“服装 / 配饰图片自动抠图并生成白底穿搭拼图”的 Demo。它要证明四件事：

1. 用户可以上传单品图或整张全身照。
2. 系统可以把图片处理成可排版的透明抠图。
3. 用户可以像填写表格一样，把多组上衣 / 下装 / 鞋子 / 包配饰 / 帽子批量上传。
4. 系统可以通过本地 Web 工作台生成单组或批量结果图，并允许调整槽位位置和大小比例。

当前定位是流程验证和第三方演示，不是生产级图像质量版本。复杂背景、精细抠图、强类别识别、批量队列稳定性等能力属于后续升级点。

## 修改前必须遵守的流程

每次改动按以下顺序执行：

1. 先阅读本文件，确认当前功能、实现逻辑和不能破坏的约定。
2. 判断这次改动影响哪个模块和哪些用户可见行为。
3. 先更新对应文档：
   - 修改开发规则、模块边界、实现逻辑：更新 `AGENTS.md`。
   - 修改使用方式、运行命令、对外演示说明：更新 `README.md`。
   - 修改飞书字段、状态流或权限要求：更新 `README.md` 的飞书工作流部分；内容变多后再拆到 `docs/feishu-workflow.md`。
   - 修改模板结构、槽位含义或排版规则：更新 `AGENTS.md` 的模板部分；对外需要说明时同步更新 `README.md`。
4. 文档改完后，再改代码、配置、模板或其他文件。
5. 改完后按“验收检查”运行对应验证。

不要为了小改动创建过多文档。优先维护一个清晰的 `AGENTS.md` 和一个面向使用者的 `README.md`；只有当某个模块说明明显变长时，再拆分到 `docs/`。

## 现有功能与实现逻辑

### 1. 批量单品 Demo

入口文件：`make_outfit_demo.py`

当前流程：

1. 从 `source_images/` 读取演示图片，跳过 `EXCLUDE_FROM_DEMO` 中不适合首版展示的素材。
2. 用 `open_rgb()` 读取并转为 RGB。
3. 用 `remove_light_background()` 去背景，优先使用 rembg(U2Net)，如果当前 Python 环境无法导入 rembg，则降级到边缘背景色估计，生成 RGBA 抠图。
4. 用 `trim_alpha()` 裁掉透明边缘。
5. 用 `infer_kind()` 根据文件名和图片比例推断类别：`top`、`bottom`、`cap`、`bag`、`shoe`、`accessory`。
6. 把抠图写入 `cutouts/`。
7. 生成输入合集图 `output/source_contact_sheet.jpg`。
8. 按固定槽位 `SLOTS` 合成白底穿搭图 `output/outfit_collage_demo.png`。
9. 生成浏览器展示页 `demo.html` 和审计文件 `output/manifest.json`。

注意：`remove_light_background()` 的本地兜底只适合白底 / 浅底商品图。rembg 或阿里云后端不可用时，不要把本地兜底描述成生产级抠图能力。

### 2. 本地 Web 工作台

入口文件：`web_app.py`

运行方式：

```bash
python3 web_app.py
```

访问地址：

```text
http://127.0.0.1:5057
```

现有页面包含三条生成路径：

1. 上传整张全身照，调用 `/api/segment` 自动分件并合成。
2. 按固定槽位上传单品图，调用 `/api/generate` 抠图并合成。
3. 按表格行批量上传多组单品图，调用 `/api/batch` 为每一行生成一张白底穿搭图，并打包下载全部结果。

计划增加一条 A/B Test 评估路径，但当前尚未上线到 `web_app.py`：

1. 上传同一张单品图，选择它所属槽位。
2. 调用待实现的 `/api/ab-test`，后端同时生成本地抠图结果和阿里云抠图结果。
3. 返回源图、本地抠图、阿里云抠图、两边统计指标和 manifest，供人工判断哪个边缘更完整、更少缺角。
4. 如果没有阿里云凭证或不允许付费调用，接口必须返回明确错误，不自动降级成“伪阿里云结果”。

页面还包含“版式调整”控件。用户可以选择一个槽位，调整该槽位的 x、y、宽、高。所有生成路径都会把当前版式作为 `layout` JSON 一起提交；后端基于 `templates/basic_cleanfit.json` 生成临时模板，不直接改模板文件。

`/api/generate` 的逻辑：

1. 为本次运行创建 `web_runs/<run_id>/`。
2. 接收上传文件，或在 `use_sample=1` 时复制 `SAMPLE_SOURCES` 中的内置样例。
3. 对每个槽位调用 `process_web_cutout()` 生成抠图。
4. 加载 `基础模板A`，再应用可选的 `layout` 槽位覆盖。
5. 调用 `compose_result()` 生成 `result.png`。
6. 写入 `manifest.json`。
7. 返回 `run_id`、`item_count` 和结果图 URL。

`/api/segment` 的逻辑：

1. 接收一个名为 `fullbody` 的全身照文件。
2. 调用 `build_segmenter()` 自动选择分件后端。
3. 调用 `segment_fullbody()` 输出各槽位抠图。
4. 加载 `基础模板A`，再应用可选的 `layout` 槽位覆盖。
5. 调用 `compose_result()` 生成结果图。
6. 返回使用的后端、识别到的单品类别和结果图 URL。

`/api/batch` 的逻辑：

1. 接收字段名形如 `group-<index>-<slot>` 的多组上传文件。
2. 每个非空行单独创建 `web_runs/<run_id>/group_<n>/`。
3. 对该行中的每个槽位调用 `process_web_cutout()` 生成抠图。
4. 加载 `基础模板A`，再应用可选的 `layout` 槽位覆盖。
5. 为每个非空行生成 `result.png`。
6. 在本次运行目录写入总 `manifest.json`。
7. 生成 `results.zip`，包含每一组结果图，返回批量结果列表和打包下载地址。

待实现的 `/api/ab-test` 逻辑：

1. 接收一个名为 `image` 的上传文件，以及 `slot` 字段。
2. 保存原图到 `web_runs/<run_id>/source/`。
3. 调用 `process_local_image()` 生成 `local.png`。
4. 检查 `has_aliyun_credentials()`；没有凭证时返回清晰错误，避免用户误以为已比较阿里云。
5. 使用 `AliyunClothSegmenter` 和 `cutout_single_item()` 生成 `aliyun.png`。
6. 为两张抠图计算宽高、非透明像素面积、透明边界框等基础指标。
7. 写入 `manifest.json`，返回源图和两张结果图 URL。

### 3. 全身照自动分件

入口文件：`segment_fullbody.py`

这个模块负责把一张穿搭全身照拆成可进入排版流程的单品抠图。输出是 `dict[str, Path]`，键名必须能对应模板槽位。

当前支持两个后端：

1. `AliyunClothSegmenter`
   - 当环境变量 `ALIBABA_CLOUD_ACCESS_KEY_ID` 和 `ALIBABA_CLOUD_ACCESS_KEY_SECRET` 存在时启用。
   - 兼容旧变量 `ALIYUN_ACCESS_KEY_ID` 和 `ALIYUN_ACCESS_KEY_SECRET`；官方变量优先，但占位值不会被当成有效凭证。
   - 调用阿里云视觉智能开放平台的服饰分割能力 `SegmentCloth`。
   - 返回带透明通道的服饰抠图，并通过 `SLOT_FOR_CLOTH_CLASS` 映射到 `top`、`bottom`、`shoe`、`bag`、`cap`。
2. `LocalBandSegmenter`
   - 没有阿里云配置时自动兜底。
   - 使用本地快速去背景得到人物轮廓，再按垂直比例切成 `top`、`bottom`、`shoe`。
   - 这个方案只用于流程可点击演示，结果粗糙是预期行为。

同一个槽位检测到多个结果时，当前逻辑保留透明区域面积最大的那个。

单品上传一般不直接使用 `SegmentCloth` 的服饰类别 mask。`POST /api/generate` 和 `POST /api/batch` 在有阿里云配置时默认调用 `AliyunCommoditySegmenter`，也就是商品分割 `SegmentCommodity`，因为单品图的目标是保留完整商品轮廓；但 `cap` / 帽子槽位例外，必须走实测效果最好的 `AliyunFoodSegmenter`，也就是阿里云 `SegmentFood`。这个接口语义上不是帽子专用，但在当前草帽 + 模特局部素材中能保留帽子并去掉脸/头发，优于 `SegmentCommodity` / `SegmentCommonImage` / `SegmentCloth(hat)`。帽子结果只对 `SegmentFood` 返回图做透明边缘裁剪，不再额外增加下方窄残留清理或其他规则，避免把真实帽檐误裁掉。帽子槽位不能使用 `SegmentCommodity`、`SegmentCloth` 或 `__foreground__` 整图前景兜底；如果阿里云模式下 `SegmentFood` 没有初始化，必须立即报“后端配置错误”，不能继续换用其他阿里云模型。`/api/status` 要暴露手动单品各槽位的实际阿里云路由，帽子必须显示为 `aliyun-food`，用于发现运行中服务和源码不一致的问题。如果 `SegmentFood` 没有返回非空结果，就明确报错让用户换图，而不是生成带脸的结果。`SegmentCommodity` 的接口分辨率限制更小，调用前会把传给阿里云的临时图片等比缩到 1999x1999 以内，原始上传文件仍保留在 `web_runs/<run_id>/.../sources/`。阿里云 SDK 上传临时 OSS、调用 `imageseg.cn-shanghai.aliyuncs.com`、下载临时结果图时都可能遇到短暂的 SSL EOF、502/503 或连接中断；这些情况要每次重建 SDK client 并重试，默认重试 5 次，也可用 `ALIYUN_SEGMENT_RETRIES` 临时调高。多次重试后仍失败时，Web 工作台必须明确反馈失败，不自动改用本地结果，避免把低质量兜底结果混进阿里云模式。修改 `process_web_cutout()` 或手动单品后端路由时，必须运行 `python3 -m unittest test_web_cutout_routing.py`，验证帽子不会回退到 `SegmentCloth` / `SegmentCommodity`。

### 4. 飞书风格任务流

入口文件：`feishu_outfit_worker.py`

这个 worker 有两个后端：

1. `MockBackend`
   - 读取 `mock_tasks.json`。
   - 把处理后的记录写入 `mock_tasks.processed.json`。
   - 附件路径可以是相对项目目录的本地路径。
2. `FeishuBackend`
   - 使用飞书开放平台接口读取多维表格记录。
   - 下载附件、上传结果图、更新字段。
   - 需要 `FEISHU_APP_ID`、`FEISHU_APP_SECRET`、`FEISHU_APP_TOKEN`、`FEISHU_TABLE_ID`。

任务处理流程：

1. 读取 `状态 = 待处理` 的记录。
2. 把状态更新为 `处理中`，备注写入“正在抠图并合成结果图”。
3. 从上衣、下装、鞋子、包/配饰、帽子字段中提取第一个附件。
4. 下载或复制附件到本地运行目录。
5. 调用 `process_local_image()` 生成每个槽位的抠图。
6. 调用 `compose_result()` 使用模板合成结果图。
7. 上传结果图或写入本地模拟附件。
8. 更新 `结果图`、`状态 = 已完成`、`备注`。
9. 出错时尽量更新 `状态 = 失败` 和错误备注。

字段名默认值在 `FIELD_DEFAULTS` 中定义，也支持通过 `FEISHU_FIELD_<KEY>` 环境变量覆盖。修改字段名或状态语义前，必须先更新文档。

### 5. 模板与排版

模板目录：`templates/`

当前默认模板：

```text
templates/basic_cleanfit.json
```

模板包含：

- `canvas`：画布宽高和背景色。
- `title`：结果图标题。
- `subtitle`：结果图副标题。
- `slots`：每个单品槽位的 `x`、`y`、`w`、`h`。

`compose_result()` 会把每个槽位的抠图等比缩放到对应矩形内，并居中贴到画布上。包包默认槽位要和鞋子保持相近视觉尺寸，横向左右边界与鞋子对齐，且高度留足，避免包包因为等比缩放被高度限制得过小。新增模板时，优先复用现有 JSON 结构，不要先改合成代码。

### 6. 输出目录约定

现有输出目录：

- `cutouts/`：`make_outfit_demo.py` 生成的单品抠图。
- `output/`：批量 Demo 的合集图、最终拼图和 manifest。
- `web_runs/<run_id>/`：Web 工作台单组生成的源图、抠图、结果图和 manifest。
- `web_runs/<run_id>/group_<n>/`：Web 工作台批量生成时每一行的源图、抠图和结果图。
- `web_runs/<run_id>/results.zip`：批量生成时的全部结果图打包文件。
- `web_runs/<run_id>/ab_test/`：A/B Test 上线后用于保存源图、本地抠图、阿里云抠图和 manifest。
- `feishu_runs/<record_id>/`：飞书风格 worker 每条记录的处理结果。
- `demo.html`：静态演示页。

不要无文档说明地改变这些目录，否则 README、演示路径和已有输出会对不上。

## 改动原则

- 保持“流程先跑通，质量可替换”的 Demo 定位。
- 保持本地无 API 兜底路径可用，尤其是 Web 工作台的可点击演示。
- 不要把密钥、真实 AccessKey、飞书 app_secret 写入仓库文件。
- 开源发布只提交 `*.example.env` 这类示例配置；本机真实 `*.env` 文件必须留在 `.gitignore` 中，不进入仓库。
- 示例配置里的 `your_access_key_id`、`your_access_key_secret` 等占位值必须被代码视为“未配置”，不能触发阿里云模式。
- 修改用户可见文案、命令、字段名、接口路径时，同步更新 README。
- 修改核心处理逻辑时，同步更新本文件的“现有功能与实现逻辑”。
- 修改模板优先改 JSON；只有 JSON 不能表达时，再改合成代码。
- 修改飞书真实接口前，要区分本地 mock 成功和真实飞书成功。
- 如果生产级抠图 API 接入，保留本地 fallback，方便无密钥演示。

## 验收检查

按改动范围选择验证：

```bash
python3 make_outfit_demo.py
```

用于验证批量 Demo、基础抠图、静态 `demo.html`、`output/manifest.json`。

```bash
python3 segment_fullbody.py path/to/fullbody.jpg --out fullbody_cutouts
```

用于验证全身照分件。没有阿里云环境变量时，应自动使用本地兜底后端。

```bash
python3 feishu_outfit_worker.py --backend mock
```

用于验证飞书风格本地任务流。

```bash
python3 web_app.py
```

用于验证 Web 工作台。启动后打开 `http://127.0.0.1:5057`，至少检查样例生成和上传生成其中一条路径。
批量表格模式变更后，还要检查至少两行批量上传可以返回多张结果图和一个 `results.zip`。
A/B Test 变更后，还要检查无阿里云凭证时错误提示清楚；如用户确认允许付费调用，再用真实阿里云跑至少一张图。

如果因为缺少依赖、缺少密钥或没有真实飞书权限无法完整验证，要在交付说明里明确写出来。
