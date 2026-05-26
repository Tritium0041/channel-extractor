# Channel Extractor

本地 Web 工具，用于批量提取公开 YouTube 频道的视频字幕，生成中文整理稿，并进一步蒸馏为面向 AI agent 的 `Patchouli handbook`。

## 运行

```bash
uv venv --python 3.12 .venv
source .venv/bin/activate
uv pip install -e '.[dev]'
uvicorn channel_extractor.main:app --reload
```

浏览器打开 `http://127.0.0.1:8000`。

`patchouli-handbook` 已经作为 PyPI 依赖安装，不需要本地 sibling repo。OpenAI 配置和 LLM 并发数都可以在首页填写并保存；如果你更习惯环境变量，也可以继续使用下面的变量作为默认值。

## 配置

```bash
cp .env.example .env
```

- `OPENAI_API_KEY`：OpenAI 或兼容服务 API key
- `OPENAI_MODEL`：整理和 handbook 生成使用的模型
- `OPENAI_BASE_URL`：可选，OpenAI 兼容服务地址
- `CHANNEL_EXTRACTOR_DATA_DIR`：运行数据目录，默认是 `data/`
- `CHANNEL_EXTRACTOR_SUMMARY_VIDEO_WORKERS`：并行整理视频数量，默认 `4`
- `CHANNEL_EXTRACTOR_TRANSCRIPT_RETRY_ATTEMPTS`：字幕提取重试次数，默认 `2`
- `CHANNEL_EXTRACTOR_SUMMARY_RETRY_ATTEMPTS`：LLM 整理重试次数，默认 `2`
- `CHANNEL_EXTRACTOR_RETRY_BACKOFF_SECONDS`：重试退避秒数，默认 `1.0`

## 功能

- 批量枚举公开频道视频并提取字幕
- 用 LLM 生成结构化中文整理稿
- 对已整理视频并行执行摘要生成
- 基于频道整理结果构建递进披露的 Patchouli handbook
- 输出薄入口 `entry_skill/SKILL.md`，用于引导 agent 先读目录再按需展开条目

## 输出目录

- `data/app.db`：任务与视频状态
- `data/jobs/<job_id>/channel.json`：频道信息
- `data/jobs/<job_id>/videos.json`：视频清单
- `data/jobs/<job_id>/raw/<video_id>.json`：原始字幕
- `data/jobs/<job_id>/clean/<video_id>.json`：结构化整理结果
- `data/jobs/<job_id>/clean/<video_id>.md`：Markdown 整理稿
- `data/jobs/<job_id>/handbook/manifest.json`：handbook 路由元数据与构建信息
- `data/jobs/<job_id>/handbook/GUIDE.md`：handbook 使用协议与维护说明
- `data/jobs/<job_id>/handbook/INDEX.md`：全书入口页
- `data/jobs/<job_id>/handbook/categories/<category_slug>/CATEGORY.md`：分类页
- `data/jobs/<job_id>/handbook/categories/<category_slug>/<entry_slug>.md`：条目页
- `data/jobs/<job_id>/handbook/references/glossary.md`：术语表
- `data/jobs/<job_id>/handbook/references/source_index.md`：来源索引
- `data/jobs/<job_id>/handbook/evidence/<video_id>.md`：证据页
- `data/jobs/<job_id>/handbook/entry_skill/SKILL.md`：薄入口 skill
- `data/jobs/<job_id>/export/*.zip`：导出压缩包

## API

- `POST /api/jobs/{job_id}/build-handbook`：生成 Patchouli handbook
- `POST /api/jobs/{job_id}/distill-skill`：兼容旧调用，内部映射到 handbook 生成

## 测试

```bash
source .venv/bin/activate
python -m pytest -q
```

## 发布前检查

```bash
uv run --isolated --with '.[dev]' python -m pytest -q
uv run --isolated --with 'patchouli-handbook>=0.1.0' python - <<'PY'
import patchouli_handbook

required = [
    "HandbookBuilder",
    "HandbookBlueprint",
    "render_manifest",
    "normalize_blueprint",
]
missing = [name for name in required if not hasattr(patchouli_handbook, name)]
if missing:
    raise SystemExit(f"missing patchouli_handbook exports: {missing}")
print("patchouli-handbook import check passed")
PY
```
