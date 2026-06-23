# AudioNote_Tool 打包说明

## macOS — 生成 `.app` 包

在项目目录执行：

```bash
cd "/Users/ws/project/memotalk_APP+SDK/PC蓝牙工具/AudioNote_Tool" && pyinstaller AINote.spec --noconfirm
```

生成结果：

```bash
dist/AINote.app
```

## 打包后自动打开

```bash
cd "/Users/ws/project/memotalk_APP+SDK/PC蓝牙工具/AudioNote_Tool" && pyinstaller AINote.spec --noconfirm && open dist/AINote.app
```

## 蓝牙权限说明

`.app` 包必须在 `Info.plist` 中声明蓝牙用途，否则 macOS 会拒绝扫描蓝牙设备。`AINote.spec` 已包含：

- `NSBluetoothAlwaysUsageDescription`
- `NSBluetoothPeripheralUsageDescription`

如果之前拒绝过权限，请到「系统设置 → 隐私与安全性 → 蓝牙」中允许 `AINote` 访问。

## 启动“闪一下再打开”的原因

旧版使用 PyInstaller **onefile** 模式：每次启动都要把约 28MB 资源解压到系统临时目录，Dock 图标会先出现再消失，几秒后窗口才真正显示，看起来像闪退。

当前 `AINote.spec` 已改为 **onedir** 模式，依赖直接放在 `.app/Contents/` 内，启动会快很多。若仍感觉慢，多半是 PyQt6 / bleak 首次加载耗时，属正常现象。

---

## Windows — 生成 `AINote.exe`

> **注意**：PyInstaller 不能跨平台编译，必须在 **Windows 电脑**上执行打包（macOS 无法直接生成 `.exe`）。

### 一键打包

双击或在 cmd 中运行项目目录下的：

```bat
build_win.bat
```

### 手动打包

```bat
cd AudioNote_Tool
pip install -r requirements.txt pyinstaller
pyinstaller AINote-win.spec --noconfirm
```

生成结果：

```bat
dist\AINote.exe
```

Windows 使用独立的 `AINote-win.spec`，采用 **onefile** 单文件模式，方便直接分发一个 exe。首次启动会有解压过程，属正常现象。
