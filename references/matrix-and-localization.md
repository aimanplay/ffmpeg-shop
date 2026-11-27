# SKU 矩阵裂变、多语种音画对齐与合规去重规范

## 1. 矩阵结构：Hook × Body × CTA × Locale × Platform

跨境投流测品（TikTok Ads / Meta Ads）不是剪一条完美视频，而是以最低边际算力批量生产**结构化可归因的变体矩阵**：

* **Hook（0–3s）**：决定 3 秒留存率（Thumbstop Rate），高频测试痛点切入、视觉反差、开箱冲击。
* **Body（3–15s）**：核心商品演示/Before-After/材质细节，**跨变体高度复用**，在 `ecom_matrix.py` 中通过 `body_cache_key` 追踪复用率。
* **CTA（结尾 3–5s）**：按渠道定制行动号召（TikTok Shop 指向左下角小黄车；Meta Ads 指向底部 Shop Now；Amazon 仅做品牌收口不提折扣）。
* **Locale（站点本土化）**：同步替换配音（VO）、字幕（SRT）、价格/币种贴片（`$ / £ / € / ฿`）、字体文件（`--font-file`）。

### 标准投放文件命名规范

所有矩阵产物默认遵循统一可解析命名，便于回传广告 BI 系统做素材级 ROAS 归因：

```text
{sku_id}_{locale}_{platform}_{hook_id}_{body_id}_{cta_id}_{hash6}.mp4
# 示例：
MGDK01_en-US_tiktok-shop_H1_B1_C1_a93f1c.mp4
MGDK01_es-MX_meta-ads-4x5_H2_B1_C1_7d04b2.mp4
```

## 2. 多语种音画时长自适应对齐（Audio-Driven Retiming）

一套英语（en-US）18 秒素材翻译成西班牙语（es-MX）、德语（de-DE）或泰语（th-TH）后，新配音时长通常波动 **±15%–35%**。直接硬替换音轨会导致画面播完声音还没完，或者声音结束画面干播。

`single_pass.py` 与 `ecom_matrix.py` 采用**三段式安全对齐策略**（默认安全变速区间 `0.85x – 1.20x`）：

| 视频时长 / 新配音时长比值 (`ratio`) | 自动触发策略 | 执行逻辑 | 是否触发人工提示 |
|---|---|---|---|
| `0.98 – 1.02` | `exact` | 原速直出，末尾微裁对齐 | 否 |
| `0.85 – 1.20` | `speed_stretch` | 视频通过 `setpts` 平滑变速贴合配音，画质自然无鬼畜 | 否 |
| `< 0.85`（配音明显更长） | `slow_plus_freeze_tail` | 画面安全放慢上限锁定 `0.85x`，差额自动在 CTA 尾帧用 `tpad=stop_mode=clone` 延帧承接，并输出 `warning` 建议补充 B-roll | **是（WARN）** |
| `> 1.20`（配音明显更短） | `fast_plus_trim_tail` | 画面安全加速上限锁定 `1.20x`，按配音总长裁齐尾段，并输出 `warning` | **是（WARN）** |

## 3. 合规素材差异化与元数据清理（`--dedup`）

跨境矩阵投放同一 SKU 的多条变体时，最常见的问题是“不同 Hook 复用同一段 Body，或同一素材跨账户微调后因容器指纹/特征过于接近被算法降权”。

`ecom_matrix.py --dedup none|light|standard` 采用**确定性（按 `variant_id` 哈希）且不破坏商品保真度**的差异化参数：

| 档位 | 容器元数据清理 | 变速微调 | 画幅微缩放 | 亮度/对比度微调 | 适用场景 |
|---|---|---|---|---|---|
| `none` | `-map_metadata -1` | 1.000x | 1.000x | 0 | Amazon 详情页 / 品牌官方母版 |
| `light`（默认） | `-map_metadata -1` | ±1.5% | 1.000–1.015x | ±1.2% | TikTok Shop / Meta Ads 常规测品矩阵 |
| `standard` | `-map_metadata -1` | ±3.0% | 1.000–1.025x | ±2.0% | 大批量多账户放量赛马（结合换 Hook + 换 BGM） |

> **商品保真原则**：`zoom_factor` 严格限制在 `≤ 1.025x`、色温/曝光不做破坏性偏移，绝不导致服装/美妆商品色差或包装被裁切。

## 4. ERP / PIM CSV 批量接入字段说明

使用 `python3 scripts/ecom_matrix.py --csv templates/sku-feed.csv --dry-run --json` 时，CSV 表头约定如下：

* **必填列**：`sku_id`, `locale`, `platform`, `body_src`
* **推荐列**：`hook_id`, `hook_src`, `hook_dur_s`, `body_id`, `body_dur_s`, `cta_id`, `orig_price`, `deal_price`, `badge`, `cta_headline`, `cta_text`, `voiceover`, `voiceover_dur_s`, `srt`, `music`, `font_file`
