<p align="center">
  <img src="assets/logo.png" width="112" alt="US Stock Crash Monitor logo">
</p>

<h1 align="center">US Stock Crash Monitor</h1>

<p align="center">面向长期定投的标普500双轴六因子风险面板，让评分、数据来源与主要驱动一目了然。</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square" alt="Python 3.10 or later">
  <img src="https://img.shields.io/badge/Streamlit-1.52%2B-FF4B4B?style=flat-square" alt="Streamlit 1.52 or later">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-65C6B0?style=flat-square" alt="MIT license"></a>
  <img src="https://img.shields.io/badge/Version-2.0-243844?style=flat-square" alt="Version 2.0">
</p>

<p align="center"><b>简体中文</b> · <a href="README_EN.md">English</a> · <a href="docs/UI_REDESIGN.md">界面设计说明</a> · <a href="docs/FEATURE_OPTIONS.md">功能路线</a></p>

## 项目简介

**US Stock Crash Monitor** 将估值、信用、美债、技术面与市场情绪整合为单一 0–100 风险评分，用于观察标普500（VOO）的风险结构与变化。

项目基于 **Python、Streamlit 和 Plotly** 构建。面板完整展示每个读数的数据来源、观测日期、过期状态、内部双轴读数以及加权、缺失阻尼与压力托底的精确算术分解。

**当前版本：v2.0 · 双轴六因子模型（长期定投） / 浅色界面 / VOO** ｜ [English](README_EN.md) ｜ [项目优化记录](docs/2026-10-10-project-review.md) ｜ [待选新增功能](docs/FEATURE_OPTIONS.md)

评分衡量规则模型中的风险信号，不是未来崩盘概率。历史压力对比使用近似情景参数，不是回测。

## 核心功能

- **单一总分与内部双轴**：面板保留单一 0–100 总分，内部由 **脆弱度（过热，默认 40%）** 与 **危机压力（默认 60%）** 合成，并将校准后的 45 / 65 档位连续单调映射至 `<60 / 60–<80 / ≥80` 展示标尺（面向长期定投，不损排序精度）。
- **连续分段线性评分**：六个因子均采用连续分段线性插值，消除旧版硬阈值跳变。
- **40年信用历史与扩阔速度**：使用 FRED `BAA10Y` 自 1986 年起的完整扩展历史分位，并融合 63 个交易日利差扩阔速度；高收益债 3 年 OAS 仅作参考展示，不再以短期分位进入主评分。
- **美债 18 个月倒挂记忆**：结合 FRED `T10Y2Y` 近 18 个月历史，区分「倒挂后解挂」与无倒挂的良性平坦曲线。
- **多级自动降级与过期检查**：GuruFocus 失败时自动回退至 `^W5000 / FRED GDP`，Multpl 失败时按 `baseline_history.json` 与 S&P 500 价格缩放估算，无 FRED key 时使用离线 40 年分位锚点；全部来源携带结构化 `as_of` 日期并按阈值标记超期。
- **本地历史趋势与情景对比**：按行情日期、模型版本、权重与信用口径原子写入 CSV；历史情景统一采用 40 年基线锚点与当前可用因子对齐对比。

## 界面

默认采用**浅色金融研究面板**，固定监测 **VOO（标普500ETF）**。顶部三块摘要分别显示 0–100 综合评分（60 / 80 标尺）、权重覆盖率与主要驱动（含脆弱度/危机压力子轴与 18 个月倒挂记忆）；中部左侧为价格与均线，右侧为贡献分解；下方展示历史趋势、读数解读与近似历史情景对比。权重、连接与手动校准收在顶部**模型设置**中，因子拆解和数据来源位于独立页面。

![VOO浅色界面示例](main.png)

截图使用标注的测试数据展示布局。实际来源受限时，应用会显示备用源、超期标记、缺失警告、演示模式和参考评分。你也可以打开 [可交互布局示意](docs/ui-proposal.html) 查看模拟数据界面。

## 快速开始

需要 Python 3.10 或更高版本。

```bash
git clone https://github.com/middletoo/US_Stock_Crash_Monitor.git
cd US_Stock_Crash_Monitor
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

在项目目录中启动后，访问 [本地面板](http://localhost:8501)。

强烈建议配置 `FRED_API_KEY`：复制 `.env.example` 为 `.env` 并填入免费申请的 FRED 密钥。完整模式依赖该密钥获取 `BAA10Y` 40 年日频历史、`T10Y2Y` 18 个月倒挂记忆、`^W5000/GDP` 估值备用及国债收益率备用。未配置密钥时，离线基线 `baseline_history.json` 提供 40 年 `BAA10Y` 分位锚点、Shiller 基准与倒挂记忆基线；信用因子在自动模式下保持缺失，可手动校准或将权重设为 0。应用从项目目录读取 `.env`，文件已被 Git 忽略。

### Telegram 定时推送

在 `.env` 填入 `TELEGRAM_BOT_TOKEN` 与 `TELEGRAM_CHAT_ID` 后，`notifier.py` 在美东时间每个工作日 10:00（可用 `.env` 的 `NOTIFY_TIME=HH:MM` 修改）按默认权重扫描一次，把评分与逐因子说明发送到 Telegram；评分 ≥80 时首行显示高风险警告。读数完整时同时写入正式历史。

```powershell
python notifier.py --now   # 立即扫描并发送一次，用于测试
docker compose up -d       # monitor 面板 + notifier 定时服务
```

主机休眠错过计划时间超过 30 分钟则跳过当天，不补发；美股休市日照常发送上一交易日数据。Linux 服务器部署见 [部署指南](docs/DEPLOY.md)。

## v2.0 升级要点

- **双轴六因子模型**：将因子拆分为脆弱度（巴菲特、席勒、均线过热半轴、情绪贪婪半轴，合计 40%）与危机压力（BAA10Y 信用利差、美债利差、均线破位半轴、情绪恐慌半轴，合计 60%），对外仍输出单一 0–100 风险评分。
- **长期定投校准与 60 / 80 单调标尺**：内部双轴原始分在 `45 / 65` 校准后，通过连续分段线性函数无损单调映射至熟悉的 `<60` 较低评分、`60–<80` 风险累积、`≥80` 高风险档位（排序精度零损耗）。
- **连续评分与仅压力轴托底**：用分段线性插值替代阶梯跳变；取消旧版共振加分与单因子估值红线，仅在压力轴覆盖率 ≥50% 且信用因子在场时触发压力托底（下限 `0.90 × 危机压力`），估值与贪婪不会触发托底。
- **缺失阻尼保护**：缺失因子不再把剩余权重直接放大至 100%，而是按 50% 阻尼向中性先验 `35` 收敛；核心压力因子（`信用利差 (BAA10Y)`）缺失时禁用托底并给出明确警示。
- **40年 BAA10Y 替代 3 年 HY OAS**：修复 FRED `BAMLH0A0HYM2` 短期分位漂移问题，改用 1986 年至今的 `BAA10Y` 全历史分位叠加 63 日扩阔速度（65% 水平 + 35% 速度）；3 年 HY OAS 保留在数据来源页作参考展示，不参与评分。
- **18 个月倒挂记忆**：自动拉取 `T10Y2Y` 识别近 18 个月是否跌破 `-0.1%`，区分高风险的「倒挂后解挂」与低风险的无倒挂平坦曲线。
- **自动降级链与过期检测**：新增 `^W5000 / FRED GDP` 巴菲特自动备用和基于 `baseline_history.json` 的 Shiller CAPE 缩放备用；所有数据项带结构化 ISO `as_of` 日期，超过阈值（行情/信用/美债/情绪 7 天，席勒 65 天，巴菲特 180 天）时在告警与来源表显式标出。
- **基线刷新脚本**：提供 `scripts/update_baseline.py`，可随时用最新 FRED 与 Yale Shiller 数据更新 `baseline_history.json`。

## 数据源与降级链

| 指标 | 主来源 | 降级与处理 | 过期阈值 |
|---|---|---|---|
| VOO 复权日线 / 200 日均线 | yfinance | 标记为演示行情，不计入技术评分或正式历史 | 7 天 |
| 信用利差 (`BAA10Y`) | FRED `BAA10Y`（1986 年起） | 无 key 或失败时缺失/手动；手动或短历史使用 `baseline_history.json` 40 年锚点 | 7 天 |
| 10Y 收益率 | yfinance `^TNX` | CNBC → 东方财富 → FRED `DGS10` → 缺失/手动 | 7 天 |
| 2Y 收益率 | CNBC | 东方财富 → FRED `DGS2` → 缺失/手动 | 7 天 |
| 美债 18 个月倒挂记忆 | FRED `T10Y2Y` | 回退至 `baseline_history.json` 基线 | — |
| 巴菲特指标 | GuruFocus | 自动回退 `^W5000 / FRED GDP` → 缺失/手动（`NCBEILQ027S/GDP` 仅作非评分参考） | 180 天 |
| 席勒市盈率 (CAPE) | Multpl | 自动回退 `baseline_history.json` 按 `^GSPC` 收盘价缩放估算 → 缺失/手动 | 65 天 |
| 恐慌贪婪指数 | CNN dataviz | 缺失/手动 | 7 天 |

第三方站点可能限流、拒绝访问或改版。数据源状态反映当次抓取结果，不保证不同来源处于同一观测时刻；VOO 为复权日线，不是盘中实时报价。

## 使用与记录规则

1. 打开顶部**模型设置**调整因子权重；权重自动归一化，设为 0 禁用该因子，全部设为 0 时恢复默认权重。
2. 每个指标均可勾选**手动校准**；手动覆盖信用或美债时不会混用自动历史序列或自动倒挂记忆。
3. 仅行情真实、已启用因子完整且无手动覆盖时写入 `risk_history.csv`。自动降级备用源属于完整自动获取，仍正常记录；数据超期会显示提醒但不阻断查看。
4. 同一行情日期、模型版本、归一化权重与信用口径（`baa10y_expanding` / `baa10y_baseline`）只保留最新记录，不同版本与配置的历史相互隔离。
5. 点击**刷新数据**仅清除本项目的行情与宏观缓存（各 30 分钟 TTL）。

默认权重：巴菲特指标 10%、席勒市盈率 15%、信用利差 (`BAA10Y`) 25%、美债利差 20%、趋势与乖离 20%、恐慌贪婪 10%（估值合计 25%，脆弱度 40% / 危机压力 60%）。

风险区间统一为 `<60` 较低评分、`60–<80` 风险累积、`≥80` 高风险（由内部 `45 / 65` 校准档位单调映射）。

## 刷新离线历史基线

仓库内置的 `baseline_history.json` 保存了 40 年 `BAA10Y` 101 点分位网格、Shiller CAPE 基准价以及 `T10Y2Y` 倒挂记忆。配置好 `.env` 中的 `FRED_API_KEY` 后，运行以下命令即可刷新：

```bash
python scripts/update_baseline.py
```

如果网络无法直连 Yale Shiller 表格，可先手工下载 `ie_data.xls`，再通过本地路径参数更新：

```bash
python scripts/update_baseline.py --shiller-xls path/to/ie_data.xls
```

## 项目结构

| 文件 | 职责 |
|---|---|
| `app.py` | 侧边栏导航、缓存、数据质量与超期提示、双轴面板渲染 |
| `risk_model.py` | v2.0 双轴六因子连续评分、缺失阻尼、压力托底与近似历史情景 |
| `data_fetcher.py` | 并发抓取、代理隔离、多级降级链、结构化 `as_of` 与过期检测 |
| `baseline_history.json` | 40 年 `BAA10Y` 分位锚点、Shiller 基准与 `T10Y2Y` 倒挂基线 |
| `scripts/update_baseline.py` | 从 FRED 与 Yale Shiller 刷新 `baseline_history.json` 的维护脚本 |
| `risk_history.py` | 按模型版本与配置隔离的历史持久化、文件锁与原子写入 |
| `notifier.py` | 工作日定时扫描与 Telegram 推送 |
| `charts.py` / `ui_theme.py` | VOO 行情图与统一浅色图表主题 |
| `tests/` | 模型、数据源、历史持久化、图表与面板交互自动化测试 |

## 开发验证

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest -v
python -m ruff check .
```

检查真实数据源连通性（从本地 `.env` 读取密钥，不通过命令行传参）：

```powershell
python data_fetcher.py
```

## 模型边界

- 模型输出规则风险信号，不是崩盘概率，也不构成择时或买卖指令。
- 即使处于低分区间，市场仍可能因外生冲击快速下跌；负乖离和恐慌在 v2.0 中计入危机压力轴，但低分依然不能证明安全。
- 近似历史情景对比统一采用 `baseline_history.json` 40 年基线锚点与构造参数，用于理解规则行为，不是严格点时回测。
- 监测标的固定为 VOO；估值、信用与情绪反映美国市场整体背景。
- 历史在面板打开或 notifier 定时扫描且数据完整时写入；推送不含交易日历，休市日照常发送。

本项目用于编程学习与量化研究，不构成投资建议。许可证：[MIT](LICENSE)。

## 路线与贡献

后续可选方向见 [待选功能清单](docs/FEATURE_OPTIONS.md) 与 [界面设计说明](docs/UI_REDESIGN.md)。

欢迎提交 Issue 或 Pull Request。报告问题时请附上复现步骤、预期与实际行为及依赖版本；提交前运行 `pytest` 与 `ruff`。请勿将密钥写入 Issue、日志或提交记录。

提交时请使用 GitHub 提供的 `noreply` 匿名邮箱，并在 [GitHub 邮件设置](https://github.com/settings/emails) 开启邮箱隐私和阻止暴露私人邮箱的推送。

## 品牌资源

Logo 将雷达环与市场折线结合，图像位于 [assets/logo.png](assets/logo.png)，使用说明见 [品牌文档](assets/BRAND.md)。
