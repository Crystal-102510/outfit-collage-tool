# GitHub 发布说明

这份文档给项目维护者看，用来理解一次普通开源发布应该包含什么。

## 一般流程

1. 整理项目结构：只保留源码、示例素材、模板、测试、说明文档和示例配置。
2. 删除生成物：不要上传缓存、运行结果、真实密钥、本机临时文件。
3. 写清楚 README：项目是什么、怎么安装、怎么配置、怎么运行、常见输出在哪里。
4. 从干净目录测试：模拟别人第一次下载项目后的使用路径。
5. 上传 GitHub：初始化 git、提交、创建远程仓库、push。

## 这个项目建议上传的内容

```text
README.md
PUBLISHING.md
AGENTS.md
.gitignore
requirements.txt
web_app.py
segment_fullbody.py
make_outfit_demo.py
feishu_outfit_worker.py
test_web_cutout_routing.py
aliyun_config.example.env
feishu_config.example.env
mock_tasks.json
source_images/
templates/
docs/
```

## 不要上传的内容

```text
aliyun_config.env
feishu_config.env
web_runs/
output/
cutouts/
feishu_runs/
demo.html
__pycache__/
.venv/
.DS_Store
```

## 最小发布命令

如果这个目录已经整理好，可以在项目目录里执行：

```bash
git init
git add .
git status
git commit -m "Initial open source release"
git branch -M main
git remote add origin https://github.com/<your-name>/<repo-name>.git
git push -u origin main
```

执行 `git status` 时，重点检查有没有真实 `.env` 文件、运行结果目录或本机缓存被加入。

## 推荐仓库名

```text
outfit-collage-tool
```

这个名字比 `demo_outfit_collage_demo` 更适合开源：短、英文、能直接说明用途。
