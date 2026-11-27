# 单次 Filtergraph 编译、多画幅扇出与 Headless 中台集成契约

## 1. 为什么电商视频必须用单次 Filtergraph 编译（Single-Pass）？

传统逐阶段 CLI 串联（如 `cut -> join -> fit -> caption -> overlay -> loudness -> export`）每个阶段都会落盘一个 MP4 并做一次有损 H.264 重编码：

* **画质劣化**：4–5 次串联重编码会明显抹平服装面料纹理、美妆妆效细节与商品包装小字；
* **算力浪费**：多遍解码 + 编码 + 磁盘读写，在批量产出 100+ 变体时耗时和服务器费用翻 2–4 倍。

`scripts/single_pass.py` 将整条链路编译为**单条 `ffmpeg -filter_complex` 图**：

```text
[Clip0..N] -> trim/setpts/fps -> concat -> [vtimed] (audio_sync + dedup eq)
                                              │
                 ┌────────────────────────────┼────────────────────────────┐
                 ▼                            ▼                            ▼
       [tiktok-shop 9:16]             [meta-ads-4x5 4:5]          [shopee-card 1:1]
       crop(focus_x/y)                crop(focus_x/y)             crop(focus_x/y)
       subtitles(MarginV=92)          subtitles(MarginV=52)       subtitles(MarginV=43)
       price_tag + proof + cta        price_tag + proof + cta     price_tag + proof + cta
       -> 1x H.264 + AAC 48kHz        -> 1x H.264 + AAC 48kHz     -> 1x H.264 + AAC 48kHz
```

* 同一套源素材**一次解码**，利用 `split=N` 扇出多个平台画幅，每个分支独立绑定对应平台的安全区坐标、字幕 `MarginV`、价格贴片与码率策略，**仅编码一次**。
* 所有输出强制附带 `-pix_fmt yuv420p`、BT.709 色彩标签、`-ar 48000 -ac 2`、`-movflags +faststart` 与 `-map_metadata -1`。

## 2. 商品主体焦点保留（`focus_x` / `focus_y`）

横屏 16:9 实拍转 9:16 竖屏或 4:5 信息流时，居中裁切会丢掉 55%–70% 的横向画面。在 `clips[]` 或 `outputs[]` 中显式设置焦点坐标：

* `focus_x`：`0.0`（最左）~ `0.5`（居中）~ `1.0`（最右）
* `focus_y`：`0.0`（最上）~ `0.5`（居中）~ `1.0`（最下）
* 如不确定主体位置，先用底层 `ffmpeg-skill/scripts/look.py --tiles 3x2` 抽帧肉眼/视觉模型定位后再填入 `focus_x` / `focus_y`。

## 3. Headless 中台异步队列集成契约

面向自研素材中台、n8n、Celery / BullMQ / K8s Job Worker 接入时的推荐调用方式：

```bash
python3 scripts/single_pass.py project.json \
  --hw auto \
  --threads 4 \
  --progress-jsonl \
  --overwrite
```

### 标准 JSONL 进度事件（stdout 实时流式输出）

```json
{"event": "progress", "status": "continue", "percent": 34.2, "out_time_s": 6.293, "fps": "94.5", "speed": "3.15x", "elapsed_s": 2.01}
{"event": "progress", "status": "end", "percent": 100.0, "out_time_s": 18.4, "fps": "96.1", "speed": "3.20x", "elapsed_s": 5.75}
```

### 生产环境工程建议

1. **云存储解耦（S3 / OSS / R2）**：Worker 收到任务 JSON 后先将 URL 资产并发拉取至本地 NVMe `/tmp/job_<id>/`，改写路径后调用 `single_pass.py` / `ecom_matrix.py`，成片通过 `ecom_platforms.py --check` 校验 PASS 后再回传对象存储并清理临时目录。
2. **并发与硬件槽位隔离**：
   * CPU 容器：每个容器固定 `--threads 4`，通过 `--jobs` 控制并发为 `floor(vCPU / 4)`；
   * GPU 节点（NVENC / VideoToolbox）：使用 `--hw nvenc` 或 `--hw videotoolbox`，注意消费级 NVIDIA 显卡并发编码会话上限，建议用队列信号量限制单卡同时渲染任务数。
3. **两步校验闭环**：先跑 `--dry-run --json` 校验路径、预检门禁（违禁词/币种/音画对齐告警）与编译出的 filtergraph，确认 `ok: true` 后再去掉 `--dry-run` 真正烧算力。
