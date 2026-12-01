# Android 原生构建

当前入口为 `native_app`：Kotlin 2.0.21、Android Gradle Plugin 8.7.3、Gradle 8.9、SDK 35，最低 API 26，ABI 为 `arm64-v8a`。版本由 `native_app/app/build.gradle.kts` 定义。

## 工具与缓存位置

将工具准备在当前项目内；本机全部位于 G 盘：

```text
.packaging/toolchains/windows/
  jdk/                    # JDK 21，包含 bin/java.exe
  sdk/                    # platforms/android-35、build-tools、platform-tools
  gradle-8.9/              # bin/gradle.bat
```

工具安装文件不进入 Git。使用 Android SDK command-line tools 安装 `platforms;android-35`、`build-tools;35.0.0` 和 `platform-tools`，SDK 根目录指定为上面的项目目录；新电脑需接受 Android SDK 许可。

## 开发构建

从当前目录运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\build_android.ps1
```

脚本将 HOME、TEMP、Gradle、Android 用户目录和 Java 临时目录设在项目内 `.packaging`。默认执行 `:app:assembleDebug`；可用 `-Task ':app:assembleRelease'` 构建未签名 release，或用 `-Task ':app:lintRelease'` 检查。可通过 `-JavaHome`、`-AndroidSdk`、`-GradleBin` 指定工具。本项目禁止将构建环境放在 C 盘。

APK 位于 `native_app/app/build/outputs/apk/`。开发签名与正式签名不同，不能覆盖正式安装版；安装开发包前请先导出重要数据。

正式发布沿用本地保留的构建和签名流程。发布密钥、密码及签名配置只保留本地。Release 上传签名 APK，构建 JSON 报告放在本地 `releases/reports/`。

## LSL 原生依赖

`app/src/main/jniLibs/arm64-v8a/` 的 `liblsl.so` 与 `libqaas_lsl.so` 是应用实际使用的运行依赖，随源码保留；许可证位于 `app/src/main/assets/licenses/liblsl_LICENSE.txt`，不要把它们当作构建缓存删除。

当前 Gradle 使用预编译库，不自动调用 CMake。`app/src/main/cpp/` 保留 JNI 桥接源代码；重编时需把 liblsl 1.16.2 源码放到 `native_app/third_party/liblsl`，使用 Android NDK、ARM64 和 16 KB 页面对齐设置构建，再更新两个库。采集、编码和界面不依赖 Python。

## 源码入口

Kotlin 文件均在 `native_app/app/src/main/java/org/qaas/eyetracker/`：

| 文件 | 功能 |
|---|---|
| `MainActivity.kt`、`CaptureDashboard.kt`、`NativeStyle.kt`、`NativeLineIcon.kt` | 首页布局、人员、设置、历史、样式与线条图标 |
| `SchemeEditor.kt`、`NativeColorPalette.kt`、`NativeMarkerSizeControl.kt` | 分区编辑、调色板、像素尺寸 |
| `NativeFlow.kt`、`ExperimentView.kt`、`StimulusDrawing.kt` | 实验、测试、倒计时与刺激播放 |
| `CameraEngine.kt`、`CameraOrientation.kt`、`RecordingBoundary.kt` | 相机、方向、编码与时间边界 |
| `CaptureRepository.kt`、`SessionStore.kt`、`CaptureSnapshots.kt` | 配置与处理端兼容数据 |
| `HistoryZipExporter.kt`、`CaptureTransferClient.kt`、`CaptureUploadDialog.kt` | 按次 ZIP、连接发现、上传及进度 |
| `CaptureQuietMode.kt` | 前台免打扰与权限状态 |

公开源码不包含开发测试会话、视频、人员信息及机器配置。本机数据、历史 Windows 采集端和现用打包工具独立保留。
