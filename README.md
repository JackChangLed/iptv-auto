# iptv-auto

每日自动更新的中文 IPTV 直播源（**纯 HLS** + **EPG 节目预告** + **台标**），由 GitHub Actions 驱动，零服务器成本。

## 订阅地址

- **GitHub Raw（当前可用）**：`https://raw.githubusercontent.com/JackChangLed/iptv-auto/main/out/iptv-live.m3u`
- **GitHub Pages（需先在仓库 Settings → Pages → Source 选 GitHub Actions 启用）**：`https://jackchangled.github.io/iptv-auto/iptv-live.m3u`
- **EPG**：`https://epg.112114.xyz/pp.xml.gz`（已写入 M3U 头部 `url-tvg`）
- 统计页（Pages 启用后）：`https://jackchangled.github.io/iptv-auto/`；raw 版统计：`https://raw.githubusercontent.com/JackChangLed/iptv-auto/main/out/stats.json`

## 特点

- 每日北京时间 **04:30** 自动更新（GitHub Actions `cron: '30 20 * * *'`），也支持手动 `workflow_dispatch`。
- 7 个分组：`香港热门`、`台湾频道`、`澳门频道`、`凤凰频道`、`央视频道`、`卫视频道`、`其他频道`。
- 每个频道最多 4 条线路（优先不同主机），线路名带 `备用N`。
- 只保留纯 HLS：并发实测 HTTP 200/206 + 正文以 `#EXTM3U` 开头，过滤 `#EXT-X-ENDLIST` 点播/占位流与广告占位名。
- 头部写入 `url-tvg` / `x-tvg-url`（实测 200 且含 CCTV、翡翠台等中文节目），每条频道带 `tvg-id` / `tvg-name` / `tvg-logo`，台标逐个校验，失效时回退 `epg.112114.xyz/logo/{频道}.png`。
  - 注：112114 EPG 数据源自身缺少 `CCTV1` 的节目单，其余 CCTV / 卫视 / 翡翠台 / 澳视系可对上 `tvg-id`。
- 用户种子 `seeds/user-seed.m3u`（239 条 / 115 频道，在家里 iStoreOS 实测）优先保留；海外机房测不到的种子线路，每频道实测不足 2 条时用原种子线路托底。

## 数据来源

- `seeds/user-seed.m3u`：用户实测种子（115 频道 / 239 条）
- 公开源（均为活跃维护、实测 HTTP 200，拉取失败自动重试 3 次）：
  - `iptv-zb-zy`：`ANOKO1122/iptv-zb-zy` → `output/ipv4/result.m3u`
  - `siumiu-hk`：siumiu1968 的 `hk_channels_merged_v2.m3u` Gist
  - `cs3306/IPTV-Sources` → `data/output/iptv_collection.m3u`（只取央视/卫视/港澳台分组）
  - `xJEYDAin/iptv-scraper` → `output/hk_merged.m3u`（过滤 TVB 子串污染）

## 目录

```
.github/workflows/update.yml   # 每日 04:30 (Asia/Shanghai) 定时 + 手动触发
scripts/update.py              # 拉取 → 归并 → 并发测活 → 归类 → 写 m3u/stats/index
scripts/verify.py              # 抽检 5 条线路返回 #EXTM3U
seeds/user-seed.m3u            # 用户实测种子
out/iptv-live.m3u              # 生成的直播源（订阅地址）
out/stats.json                 # 每轮统计明细
out/index.html                 # GitHub Pages 首页
```

## 本地运行

```bash
python3 scripts/update.py   # 只依赖 Python 3 标准库，约 1–3 分钟
python3 scripts/verify.py
```

## 备注

- 本仓库只做生成与展示，目前**未**改动 Cloudflare Worker / KV `iptv_full_m3u`；如需把结果同步到 `https://sub.jetbrightevent.com/31ae2517e56717506219f5338b6671936057acd40b977dd2.m3u`，可在后续加同步步骤。
