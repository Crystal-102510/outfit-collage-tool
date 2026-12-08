# Outfit Collage Tool

本项目是一个本地运行的穿搭拼图工具：上传服装、鞋包、帽子或整张全身照，自动抠图并生成白底穿搭图。

它不是线上网站，不需要买域名，也不需要部署服务器。使用者下载代码后，在自己电脑上运行 `python3 web_app.py`，浏览器打开本地地址即可使用。

![工作台截图：点“使用样例”后自动抠图并生成白底穿搭图](docs/images/workbench-screenshot.png)

**三步跑起来**（已在 Python 3.12 下验证）：

```bash
git clone https://github.com/Crystal-102510/outfit-collage-tool.git && cd outfit-collage-tool
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
python3 web_app.py   # 打开 http://127.0.0.1:5057 ，点“使用样例”
```

> 首次生成时会自动下载本地抠图模型（约 1GB），需要等几分钟；之后再用就很快。

生成结果示例：

![Workbench preview](docs/images/workbench-preview.png)

## 功能

- 上传一张全身照，自动拆分上衣、下装、鞋子、包、帽子
- 按槽位上传单品图，生成一张白底穿搭图
- 批量上传多组单品，每组生成一张图
- 在页面里调整每个槽位的位置和大小
- 无 API Key 时使用本地抠图流程
- 配置阿里云 AccessKey 后，可切换到阿里云视觉智能开放平台抠图

## 快速开始

建议先用虚拟环境安装依赖：

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python3 web_app.py
```

然后打开：

```text
http://127.0.0.1:5057
```

进入页面后，可以先点“使用样例”确认工具能正常生成图片。

## 配置阿里云 API Key

不配置 API Key 也可以运行，只是会使用本地抠图方案。要使用阿里云抠图，复制示例配置：

```bash
cp aliyun_config.example.env aliyun_config.env
```

然后把 `aliyun_config.env` 里的占位值换成自己的阿里云 RAM 用户 AccessKey：

```bash
export ALIBABA_CLOUD_ACCESS_KEY_ID=your_access_key_id
export ALIBABA_CLOUD_ACCESS_KEY_SECRET=your_access_key_secret
```

再启动：

```bash
python3 web_app.py
```

代码会自动读取项目目录下的 `aliyun_config.env`。真实的 `aliyun_config.env` 已在 `.gitignore` 中，不要提交到 GitHub。

## 项目结构

```text
outfit-collage-tool/
  README.md                    使用说明
  requirements.txt             Python 依赖
  web_app.py                   本地 Web 工作台入口
  segment_fullbody.py          全身照分件和阿里云抠图后端
  make_outfit_demo.py          静态 Demo 生成脚本
  feishu_outfit_worker.py      飞书/本地 mock 任务流，可选
  test_web_cutout_routing.py   路由和配置测试
  aliyun_config.example.env    阿里云配置示例
  feishu_config.example.env    飞书配置示例，可选
  source_images/               内置样例图片
  templates/                   拼图版式模板
  docs/                        说明图片和发布说明
```

运行后会生成这些目录或文件，它们不需要提交到 GitHub：

```text
web_runs/
output/
cutouts/
feishu_runs/
demo.html
*.env
__pycache__/
.venv/
```

## 测试

```bash
python3 -m unittest test_web_cutout_routing.py
python3 -c "import segment_fullbody; print(segment_fullbody.web_backend_name(), segment_fullbody.has_aliyun_credentials())"
```

如果没有配置真实阿里云 Key，第二条命令应该输出：

```text
local False
```

## 是否需要做成 Skill

当前不建议把它只做成 Skill。

Skill 更适合给 Codex、Claude Code 这类 AI 助手使用，作用是告诉 AI “怎么调用这个项目”。但普通用户真正需要的是一个能打开、能上传图片、能下载结果的工具。所以这个项目目前保留成本最低、最容易理解的形态：

```text
下载 GitHub 项目 -> 安装依赖 -> 运行本地 Web 工具 -> 浏览器使用
```

以后如果要让 AI 助手自动帮用户批量处理图片，可以再额外加一个 Skill，但它应该作为辅助入口，而不是替代这个本地工具。

## 可选：静态 Demo

如果只想生成一张静态示例图：

```bash
python3 make_outfit_demo.py
```

脚本会重新生成 `cutouts/`、`output/` 和 `demo.html`。

## 可选：飞书任务流

飞书功能不是使用本工具的必要条件。只想本地上传图片生成穿搭图，可以忽略这一部分。

本地 mock 测试：

```bash
python3 feishu_outfit_worker.py --backend mock
```

真实飞书配置请参考 `feishu_config.example.env`，不要把真实 `FEISHU_APP_SECRET` 提交到仓库。
