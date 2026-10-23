# 构建与发布

Windows 便携版由 GitHub Actions 的 Windows 2022 x64 环境构建，使用 Python 3.12 与 `requirements-build.txt` 中固定版本的依赖。PyInstaller 的目录模式包含主界面、后台计算程序、Python、Tk、SQLite 和瑞士时区资料。

在 Windows 源码目录复现：

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements-build.txt
.venv\Scripts\python -m unittest discover -s tests -p "test_*.py" -q
.venv\Scripts\python -m PyInstaller --clean --noconfirm BaselSunset.spec
$p = Start-Process dist\BaselSunset\BaselSunset.exe -ArgumentList "--smoke-test", "release-smoke.json" -PassThru -Wait
Get-Content release-smoke.json
.venv\Scripts\python scripts\package_release.py
```

仅打包 Python 源码可在任意支持 Python 的系统运行：

```bash
python scripts/package_release.py --source-only
```

下载包位于 `release-assets/`。源码包使用明确的文件清单，避免误收集天气缓存、历史比较数据和个人记录。Windows 包从新构建的 `dist/BaselSunset/` 生成，附带依赖许可。

维护者更新 `release-version.txt` 与 `RELEASE_NOTES.md` 并提交到 main，会触发构建、测试和发布；也可在 Actions 页面手动运行。必须通过离线回归检查和实际打包程序的启动检查，才会创建 Release。上传完成后才将草稿公开；已公开版本不会覆盖。

Windows 检查会实际构造八个界面标签页、启动三个打包后的后台入口，并验证离线缺失数据不会编造评分。它不访问天气接口，也不等同于人工视觉验收或预报准确性验证。

打包依据：[PyInstaller 运行时文档](https://pyinstaller.org/en/stable/runtime-information.html)、[Windows 控制台与子进程说明](https://pyinstaller.org/en/stable/common-issues-and-pitfalls.html)、[GitHub Release CLI](https://cli.github.com/manual/gh_release_create)。
