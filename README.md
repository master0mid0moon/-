# 巴塞尔晚霞 · Basel Sunset

桌面程序，用天气预报辅助判断巴塞尔的晚霞观赏条件。当前版本 **v2.5.0**，界面为中文，时间统一使用 **Europe/Zurich**。

## 快速开始

**[打开下载页面 →](https://github.com/master0mid0moon/-/releases/latest)**

| 版本 | 下载 | 启动 |
| --- | --- | --- |
| Windows 便携版（推荐） | `BaselSunset-v2.5.0-Windows-x64.zip` | 完整解压，双击 `BaselSunset.exe`；无需 Python |
| Python 源码版 | `BaselSunset-v2.5.0-Python.zip` | 安装 Python 后，按下方说明启动 |

Windows 便携版适用于 Windows 10/11、64 位 Intel/AMD 电脑。请保留后台程序和 `_internal` 文件夹。两个版本查询天气都需要联网。

### Python 源码版 · Windows

1. 下载上面的 Python 包，完整解压；也可使用仓库的 **Code → Download ZIP**。
2. 安装 **Python 3.10 或更新版本**，保留安装器中的 Tcl/Tk 支持。
3. 双击 **`start_windows.bat`**。脚本会安装时区数据并启动界面。

也可以在程序目录打开终端：

```powershell
py -3 -m pip install -r requirements.txt
py -3 launch_gui.py
```

### Python 源码版 · macOS / Linux

```bash
python3 -m pip install -r requirements.txt
python3 launch_gui.py
```

若提示没有 `tkinter`，请安装与你的 Python 版本配套的 Tk 支持，例如 Debian/Ubuntu 的 `python3-tk`。

## 怎么用

1. 选择日期，点击 **查看预报**。顶部 **模型** 菜单可切换天气输入。
2. 点击模型，查看简短判断和主要原因。
3. **未来一周** 提供 ECMWF IFS 趋势；**时段** 提供太阳阶段、假设云高和集合分歧。
4. **DIY** 可调整、保存并应用评分权重；公式和来源在 **模型说明** 中。
5. 实际观看后，在 **观察反馈** 记录质量、开始/最盛/结束时间、颜色及观看方向。未知项目可以留空。
6. **历史** 可查看预报和反馈、修正观察、导出 CSV。

默认短期输入为 ICON-D2、ICON-EU、ICON-CH2；ICON-CH1 为可选的近期精细输入。一周趋势使用 ECMWF IFS。集合页支持 CH1、CH2、IFS 和 AIFS，按各自可用时效读取成员。

## 结果怎么看

- **0–100 是观赏条件指数，不是晚霞发生概率。** 它侧重云彩着色，低分时仍可能有好看的晴空渐变。
- 每个模型使用相同的评分规则；细网格、较高评分或更多成员，都不能单独证明更准确。
- 时段和色调是条件性参考；每 5 分钟展示的天气曲线来自插值，不是原生分钟级颜色预报。
- 集合中的“成员”是一种可能的天气情景；P10/P50/P90 表示成员指数分布，不是校准后的成功率。
- 缺关键资料时不评分。远期结果适合筛选日期，临近日落需要重新查看。

详细计算、系数和物理依据见 [完整公式说明](MODEL_FORMULAS_中文.md) 与 [资料来源](SOURCES.txt)。本程序没有训练或复现文献中的暮光机器学习模型，也没有经过独立的本地颜色/时段准确性验证。

## 文件与记录

| 文件 | 用途 |
| --- | --- |
| `launch_gui.py` | 中文桌面界面 |
| `basel_sunset.py` | 天气读取、短期评分及历史回测入口 |
| `weekly_forecast.py` | 一周趋势 |
| `ensemble_forecast.py` | 真实集合成员评分 |
| `twilight_timing.py` | 太阳阶段和假设云高几何分析 |
| `history_store.py` | 预报与观察记录 |
| `scoring_profiles.py` | 可保存的 DIY 参数方案 |
| `model_explanations.py` | 模型判断说明 |
| `formula_reference.py` | 界面中的完整公式与来源 |
| `tests/` | 使用合成数据的离线软件测试 |
| `test1.py` | 仓库原有的旧版 METAR 程序，新版不依赖它 |

预报及反馈默认保存在用户数据目录下的 `BaselSunset/history.sqlite3`；Windows 通常为 `%LOCALAPPDATA%\BaselSunset\`，DIY 方案保存在同目录的 `profiles/`。Windows 便携版的结果与天气缓存也放在该目录，更新程序会保留记录；源码版的结果与缓存按需创建在程序目录中。

记录保存在本机，不会自动上传到 GitHub。如需备份，请先关闭程序，再复制记录目录。仓库不包含历史日期对比数据、天气缓存、个人观察记录或生成的预报文件；`.gitignore` 会排除这些内容。

## 命令行

以下在程序目录运行；macOS/Linux 将 `py -3` 换成 `python3`。

```bash
# 未来一周（默认明天起）
py -3 weekly_forecast.py

# 今天的真实集合成员
py -3 ensemble_forecast.py --model meteoswiss_icon_ch2

# 查看指定日期、模型、DIY 参数等选项
py -3 basel_sunset.py predict --help
py -3 basel_sunset.py backtest --help
py -3 ensemble_forecast.py --help
```

## 软件检查

```bash
python -m unittest discover -s tests -p "test_*.py" -q
```

共 **196 项离线检查**，覆盖评分、数据缺失、时区、参数保存、历史反馈、界面操作逻辑和打包后的启动命令。发布流程还会在 Windows 中实际启动打包程序，检查八个界面标签页及后台计算入口；结果随 Release 的 `build-info.json` 提供。检查不需要历史天气对比文件，不代表人工视觉验收或预报准确性验证。

复现构建及维护 Release 的方法见 [构建说明](BUILDING.md)。

## 数据来源

天气资料通过 [Open-Meteo](https://open-meteo.com/) 获取，原始提供机构包括 DWD、MeteoSwiss 和 ECMWF。使用数据时请遵循 [Open-Meteo 的许可和署名要求](https://open-meteo.com/en/licence)。接口时效、变量及服务条款可能调整。

本地评分系数为程序的经验设定，并非这些气象机构发布的官方晚霞评分。
