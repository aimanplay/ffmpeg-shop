# 跨境电商平台规格、安全区与上架红线速查表

> 所有参数均已代码化在 `scripts/ecom_platforms.py` 中，可随时通过 `python3 scripts/ecom_platforms.py --list --json` 或 `--safe-zone <platform> --json` 精确读取。

## 1. 跨境电商核心渠道规格表

| 渠道 (`--platform`) | 别名 | 推荐分辨率 / 比例 | 时长范围 (黄金区间) | 体积上限 | 底部安全区 | 右侧安全区 | 关键过审/转化硬约束 |
|---|---|---|---|---|---|---|---|
| `tiktok-shop` | `tkshop`, `tiktok` | 1080×1920 (`9:16`) | 5–180s (15–60s) | 500 MB | **32%** (614px) | **16%** (173px) | 左下角小黄车商品锚点卡 + 文案极高，严禁在底部 32% 放字幕或价格贴片 |
| `tiktok-spark` | `spark` | 1080×1920 (`9:16`) | 5–60s (9–35s) | 500 MB | **30%** (576px) | **16%** (173px) | 底部有 Sponsored 广告 CTA 按钮，前 3 秒必须非黑帧直出痛点/产品 |
| `meta-ads-4x5` | `meta`, `meta-4x5`, `fb-feed` | 1080×1350 (`4:5`) | 3–240s (15–45s) | 4 GB | **18%** (243px) | **5%** (54px) | 移动端信息流黄金占比，底部紧贴 Shop Now 条；默认静音播放需硬字幕 |
| `meta-reels-ads` | `meta-reels`, `reels-ads` | 1080×1920 (`9:16`) | 3–90s (15–30s) | 4 GB | **35%** (672px) | **15%** (162px) | Meta 官方安全区最严：顶部 14%、底部 35%、右侧 15% |
| `amazon-listing` | `amazon`, `amz` | 1920×1080 (`16:9`) | 5–180s (30–90s) | 500 MB | **10%** (108px) | **5%** (96px) | **禁黑边、禁首帧黑屏、禁外部网址、禁限时促销价格与竞品贬低** |
| `amazon-sbv` | `amz-sbv`, `sbv` | 1920×1080 (`16:9`) | **6–45s** (15–30s) | 500 MB | **14%** (151px) | **12%** (230px) | 严格要求 `>= 1 Mbps` 码率、**48 kHz** 音频、右下角避让静音按钮、无促销语 |
| `shopee-card` | `shopee` | 1080×1080 (`1:1`) | **10–60s** (15–45s) | **30 MB** | **15%** (162px) | **5%** (54px) | 体积卡死 30 MB，建议 CRF 23 或显式码率控制；东南亚站点注意泰/越/印尼字体 |
| `lazada-card` | `lazada` | 1080×1080 (`1:1`) | 5–60s (15–45s) | 100 MB | **14%** (151px) | **5%** (54px) | 1:1 或 9:16 清晰展示产品核心卖点，去第三方平台水印 |
| `temu-card` | `temu` | 1080×1440 (`3:4`) | 5–60s (15–45s) | **50 MB** | **18%** (259px) | **5%** (54px) | 推荐 3:4 或 1:1，体积 ≤ 50 MB，严禁残留 TikTok/抖音/淘宝水印 |
| `shopify-pdp` | `shopify`, `dtc` | 1080×1080 (`1:1`) | 3–60s (10–30s) | **20 MB** | **5%** (54px) | **5%** (54px) | 重移动端首屏加载（LCP），强制开启 `-movflags +faststart` |

## 2. 为什么不能直接套用普通 TikTok 的安全区？

普通 `ffmpeg-skill` 中 `tiktok` 的 `bottom` 为 `0.22`（约 422px），适用于纯内容账号；但 **TikTok Shop 带货视频** 在左下角挂载小黄车商品卡片后，遮挡高度会上移到 `580–615px`（占 1920px 的 **30%–32%**）。

* `ecom_platforms.py --safe-zone tiktok-shop --json` 会直接返回：
  * 像素安全框 `safe_rect_px`（供 `ecom_overlay.py` 和 `single_pass.py` 定位价格贴片、好评条、CTA 卡片）；
  * 288 网格下的 `ass_margins_288.margin_v_bottom = 92`（供 `libass` / `caption.py` 自动把硬字幕抬升到小黄车正上方）。

## 3. 常见拒审红线（已内置 `ecom_matrix.py` 前置预检）

1. **夸大功效 / 医疗宣称**：`100% cure`、`100% guaranteed`、`miracle`、`instant cure`、`weight loss before and after`。
2. **Amazon 专有禁区**：在 `amazon-listing` / `amazon-sbv` 文案或贴片中出现 `www.` / `.com` 外部导流链接，或出现 `50% OFF`、`Limited Time`、`Flash Sale`、具体价格数字。
3. **跨站点币种/度量衡错配**：美区出现 `£/€`、英区出现 `$`、东南亚站点未配置泰/越/印尼语 TTF 字体导致渲染豆腐块（`□□□`）。
4. **技术黑洞**：iPhone HDR/Dolby Vision 未转 SDR `bt709` 导致上传发灰、4:2:2 或 10-bit 像素格式导致移动端无法播放、首帧黑屏导致前 3 秒完播率雪崩。
