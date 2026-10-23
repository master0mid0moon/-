首次提供两种下载方式：

| 下载文件 | 适合谁 | 如何启动 |
| --- | --- | --- |
| `BaselSunset-v2.5.0-Windows-x64.zip` | Windows 10/11，64 位 Intel/AMD 电脑 | 完整解压后双击 `BaselSunset.exe`，不需要安装 Python |
| `BaselSunset-v2.5.0-Python.zip` | 已安装 Python，或想查看、修改代码 | 完整解压；Windows 双击 `start_windows.bat`，其他系统运行 `python3 launch_gui.py` |

**普通 Windows 用户选第一个下载包。** 请保留包内的后台程序和 `_internal` 文件夹。

包含多模型晚霞指数、一周趋势、时段参考、集合成员、DIY 参数、观察反馈和历史记录。主界面采用简洁版布局；完整公式及资料来源随包提供。

本次新增 Windows 打包支持，评分公式不变。Windows 版的缓存和结果也存入用户数据目录，更新程序不会覆盖个人记录。

不包含历史日期对比数据、天气缓存或个人观察记录。`SHA256SUMS.txt` 可用于核对下载文件；`build-info.json` 记录构建环境和软件检查结果。

程序需要联网查询天气。Windows 程序未做商业代码签名。评分为条件指数，不是发生概率；时段/颜色提示尚未经过独立本地准确性验证。
