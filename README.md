# QAAS-Eyetracker

使用 Android 平板前置摄像头采集眼动实验与交互测试，在 Windows 处理端完成校准、模型推理、结果回放与报告导出。

**当前采集端仅维护原生 Android 平板版。** [下载最新平板 APK](https://github.com/qaas-bci-lab/QAAS-Eyetracker/releases/latest)。Release 只发布平板安装包，Windows 处理端安装包不上传。

## 当前结构

| 内容 | 路径 |
|---|---|
| 平板采集源码 | [source/android/python_client/native_app](source/android/python_client/native_app) |
| 平板使用与构建 | [采集端说明](source/android/python_client/README.md)、[Android 构建](source/android/python_client/BUILD_ANDROID_NATIVE_G.md) |
| Windows 数据处理入口 | [source/processor_app.py](source/processor_app.py) |
| 处理端运行与打包 | [source/README.md](source/README.md)、[source/build_tool.py](source/build_tool.py) |
| 模型身份与文件校验 | [source/models/manifest.json](source/models/manifest.json) |

源码按当前项目的 `source/` 结构组织。处理端继续使用若干 `capture`、相机和方案共享模块；这些模块不代表另一个桌面采集应用。旧 Windows 采集端仅作为本地历史版本保留，不再作为当前下载入口。

## 数据流程

平板选择人员与方案，完成校准、实验／测试和视频采集；同一人员的同次实验一起导出 ZIP。可手动复制 ZIP，也可在“数据上传”中多选人员或记录，直接传到已打开的处理端。系统自动检测 USB 和局域网，两者可用时优先 USB，并显示上传进度。

处理端接收后自动解压、记录路径，并在“数据”页面统一管理。实验／测试导入支持选择文件夹、导入 ZIP 或“从数据中选择”；路径失效的记录会变灰，仍可移除。数据支持多来源选择、按实际记录路径去重，以及仅移除条目或连同文件移入回收站；7 天内可恢复，也可确认后永久清理。选择处理模型后启动分析，查看回放并导出数据或 PDF。

支持当前 FAZE GazeCapture、FoundationGaze DINOv2 和 AFF-Net 混合模型。权重不随 Git 仓库分发，需要按模型清单放入处理端 `models/`。采集数据、人员信息、本机配置、模型权重、签名材料、环境和缓存均不提交。

所有开发环境、下载工具及构建缓存应放在项目所在盘的项目目录内，本项目在 G 盘维护。
