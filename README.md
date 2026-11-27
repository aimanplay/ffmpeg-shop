# ffmpeg-shop

**跨境电商专用本地 FFmpeg 视频剪辑、高转化带货组件与 SKU 矩阵批产 Skill**（基于 `ffmpeg-skill` 深度迭代优化，纯 Python 3.10+ 标准库 + 本地 FFmpeg 6.1+，零云端生图/生视频 API 费用）。

## 相比通用 `ffmpeg-skill` 的 3 大核心升级

1. **数据驱动 SKU 矩阵裂变 + 多语种音画对齐（`scripts/ecom_matrix.py`）**
   - 支持 JSON 清单（`Hook × Body × CTA × Locale × Platform` 笛卡尔积）与 ERP/PIM CSV 批量驱动；
   - 内置广告违禁词、Amazon 专有禁区词（外部 URL/促销价）与多国币种一致性前置门禁；
   - 自动追踪 `body_cache_key` 复用率，并按安全调速窗口（`0.85x–1.20x` + 尾帧延展）对齐不同语种配音；
   - 内置确定性、不伤商品保真度的 `--dedup none|light|standard` 差异化策略与标准归因命名。

2. **跨境电商专属平台规范/安全区 + 高转化带货组件（`scripts/ecom_platforms.py` & `scripts/ecom_overlay.py`）**
   - 覆盖 10 大跨境电商与投流渠道：`tiktok-shop`（底部 32% 避让小黄车）、`tiktok-spark`、`meta-ads-4x5`、`meta-reels-ads`（底部 35%）、`amazon-listing`、`amazon-sbv`（6–45s / ≥1Mbps / 48kHz）、`shopee-card`（≤30MB）、`lazada-card`、`temu-card`、`shopify-pdp`（≤20MB）；
   - 提供纯 FFmpeg 渲染的 4 类高转化原子组件：`before-after`（左右/上下分屏 & 滑动擦除）、`price-tag`（原价划线 + 现价 + 折扣角标）、`social-proof`（星级 + 销量背书条）、`cta-endcard`（自动对齐小黄车/Shop Now 引导卡）。

3. **单次 Filtergraph 编译 + 多画幅扇出 + Headless 中台契约（`scripts/single_pass.py`）**
   - 将裁剪、拼接、焦点裁切、音画对齐、字幕、带货组件、音频闪避与响度合并编译为单条 `ffmpeg -filter_complex` 管线，做到**一次解码、一次编码**，避免多阶段重编导致高客单价商品画质发糊；
   - 支持单工程一次解码同时扇出 `9:16 + 4:5 + 1:1` 多平台成片；
   - 支持 `--progress-jsonl` 实时进度事件流、`--threads` / `--hw` 资源控制，可直接嵌入 ERP/PIM/n8n/Celery 异步任务队列。

## 目录结构

```text
ffmpeg-shop/
├── SKILL.md
├── README.md
├── scripts/
│   ├── ecom_platforms.py   # 10大跨境平台规范表、安全区像素/ASS计算与上架前质检
│   ├── ecom_overlay.py     # Before/After、划线价角标、好评背书条、CTA引导卡
│   ├── single_pass.py      # 单次 Filtergraph 编译、多画幅扇出与 JSONL 进度流执行器
│   └── ecom_matrix.py      # JSON/CSV SKU 矩阵裂变、多语种对齐、合规则门禁与并发调度
├── templates/
│   ├── sku-matrix.json     # Hook × Body × CTA × 多语种矩阵示例
│   ├── ecom-project.json   # 单次编译 + 3端多画幅扇出项目示例
│   └── sku-feed.csv        # ERP/PIM 导出 CSV 批产示例
└── references/
    ├── ecom-platforms-and-safezones.md
    ├── matrix-and-localization.md
    └── single-pass-and-headless.md
```

## 快速验证（无需视频素材，零副作用试跑）

```bash
# 1. 查看 10 大跨境电商渠道规范与安全区
python3 scripts/ecom_platforms.py --list
python3 scripts/ecom_platforms.py --safe-zone tiktok-shop --json

# 2. 试跑带货视觉组件（输出安全区定位与 filtergraph）
python3 scripts/ecom_overlay.py --template price-tag demo.mp4 --orig "$42.99" --deal "$29.99" --badge "30% OFF" --platform tiktok-shop --dry-run --json
python3 scripts/ecom_overlay.py --template before-after --before old.mp4 --after new.mp4 --layout wipe --platform tiktok-shop --dry-run --json

# 3. 试跑单次 Filtergraph 编译 + 3端多画幅扇出
python3 scripts/single_pass.py templates/ecom-project.json --dry-run --json

# 4. 试跑 SKU 矩阵裂变（JSON 与 CSV 两种模式）
python3 scripts/ecom_matrix.py --manifest templates/sku-matrix.json --dedup light --dry-run --json
python3 scripts/ecom_matrix.py --csv templates/sku-feed.csv --dry-run --json
```
