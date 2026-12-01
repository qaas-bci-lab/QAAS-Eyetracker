# QAAS-Eyetracker 当前源码

当前采集端为原生 Android 平板应用，处理端为 Windows / Python 桌面程序。源码保持原有 `source/` 扁平模块布局；安卓工程位于 [android/python_client/native_app](android/python_client/native_app)。旧 Windows 采集入口不属于本次公开范围，部分 `capture`、相机及设置模块仍被处理端共享调用，因此保留。

## 本轮更新

处理端统一了工作台、侧栏和设置页，支持保存 11–18 号字体设置；视频处理入口默认隐藏，可在额外功能中开启。实验分析窗口提供按空间稳定性、时频和前后校准归组的数值总览及统计口径说明。个人 PDF 新增量化表、屏内／含屏外分布和两段对比，并保留完整频谱、校准图表与明细。

## 运行处理端

使用 Python 3.12，在 G 盘项目的本目录创建独立环境。安装前将依赖缓存和临时文件也设置到项目内：

```powershell
$env:PIP_CACHE_DIR = Join-Path $PWD ".cache/pip"
$env:TEMP = Join-Path $PWD ".tmp"
$env:TMP = $env:TEMP
New-Item -ItemType Directory -Force $env:PIP_CACHE_DIR, $env:TEMP | Out-Null
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -X utf8 processor_app.py
```

也可运行 `start_processor.bat`。PyTorch 与 torchvision 的 CPU / CUDA 安装包须匹配，按 [PyTorch 官方安装说明](https://pytorch.org/get-started/locally/) 选择；`requirements-lock.txt` 保留项目依赖版本记录，不包含 Python 环境或显卡驱动。

实验和测试均可选择完整记录目录或 ZIP，也可从“数据”页登记和选取；ZIP 导入后保留原始压缩包，不会自动开始模型推理。数据支持按人员／记录多选并从多个文件夹或 ZIP 送入实验／测试处理；后台扫描会按记录的实际路径去重。移除时可选仅移除条目，或同时把文件暂存到回收站。两种操作均可在 7 天内恢复；回收站支持永久删除与清空，到期清理在启动或读取回收站时执行。仅移除条目的记录不会因回收站清理而删除原文件。

## 模型文件

本仓库只提供 [models/manifest.json](models/manifest.json) 的相对路径、模型身份和 SHA256，不上传模型权重、校准材料或个人采集数据。运行推理或打包前，按清单取得与 SHA256 一致的文件并放到：

```text
models/face_landmarker.task
models/gc_full/backbone.pt
models/foundation_gaze_dinov2/backbone.pt
models/affnet_mixed/backbone.pt
models/affnet_mixed/model_cpu.ts
```

默认处理模型为 `gc_full`，另外提供 `foundation_gaze_dinov2` 和 `affnet_mixed`。人脸关键点资源需单独取得 MediaPipe Face Landmarker task。没有这些外置文件时不能运行完整推理或生成完整安装包；不要用其他权重冒充清单身份。模型清单公开副本省略训练机绝对路径，校验用模型 ID、资源相对路径及 SHA256 保持不变。

## 平板传输

处理端后台接收原始 ZIP，优先使用可写的程序目录 `data/uploads`，无写权限时回退到既有处理端数据目录；接收状态会显示实际位置。导入使用同一安全解压逻辑，实验和测试可直接扫描准备分析。

USB 需要在平板开启 USB 调试并确认电脑授权。从 [Android 官方 SDK Platform-Tools](https://developer.android.com/tools/releases/platform-tools) 获取 Windows 版本，将 `adb.exe`、`AdbWinApi.dll`、`AdbWinUsbApi.dll` 放入 `tools/adb/`，并保留该发行包的 `NOTICE.txt`。源码运行也支持 `QAAS_ADB_PATH` 或 PATH 中的 adb；不提交整个 Android SDK。

局域网使用 UDP 45871 搜索、TCP 45872 接收，仅限本机及私有网络。使用完整打包版时，可显式点击“允许局域网接收”配置本程序的专用网络防火墙规则；USB 无需该防火墙授权。不要公开设备授权文件、接收 token 或个人目录索引。

## 构建 Windows 处理端安装包

先补齐上述模型和 ADB 文件，安装 PyInstaller、Pillow 以及 Inno Setup 6（放在项目 `packaging/tools/inno/ISCC.exe`，或从 G 盘工具目录加入 PATH）。在本目录运行现有打包脚本的真实 CLI：

```powershell
.\.venv\Scripts\python.exe -m pip install pyinstaller pillow
.\.venv\Scripts\python.exe build_tool.py --edition processor --project . --output ..\dist\processor --python .\.venv\Scripts\python.exe
```

打包默认选择 `processor`，上述命令显式写出以便复现。本地历史 Windows 采集版仅在完整历史源码中保留打包兼容分支，当前公开源码使用处理端入口。脚本会创建独立快照、校验模型、运行冻结程序自检，再调用 Inno Setup 生成安装包；输出目录不能位于模型、数据或 Python 环境内部。打包模板和中文语言文件位于 `packaging/`，出厂示例只保留 `schemes/example.png` 与 `schemes/example.json`。

本目录不包含机器路径配置、人员历史、录制文件、模型权重、签名密钥、工具链、构建缓存或旧安装包。第三方代码与资源许可保留在 `licenses/`、`vendor/LICENSE` 及 `tools/adb/NOTICE.txt`。
