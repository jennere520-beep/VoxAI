# VoxAI r45

VoxAI 是一款 Windows 桌面语音输入与本地助手工具。它可以把语音转成文字，并在配置允许时输入到当前应用；也可以整理听写、翻译或处理电脑管家指令。

- [中文使用说明](USER-GUIDE.zh-CN.md)
- [English user guide](USER-GUIDE.en.md)

VoxAI is a Windows desktop voice-input and assistant tool. It can transcribe speech into the current application and provides editing, translation, and desktop-assistant modes.

本说明对应 **VoxAI v2.0.0 r45** (`20261204-v2-r45-orb-icons`)，不适用于之后的 r46–r48。/ This guide is for **VoxAI v2.0.0 r45** (`20261204-v2-r45-orb-icons`), not later r46–r48 builds.

## 源码仓库 / Source repository

本仓库只发布 r45 应用源码、依赖声明和说明书。不会下载或分发安装程序、APK、模型权重和第三方运行时；完整离线发行版依赖另行获取的兼容资源。本机设置、录音和密钥不在仓库里。

This repository contains r45 application source, dependency declarations and documentation. It does not distribute installers, APKs, model weights or third-party runtime binaries. The full offline distribution requires separately obtained, compatible assets. User settings, recordings and credentials are not included.

### 开发入口 / Development entry point

在 Windows 10/11 x64 上使用带 Tk 的 Python 3.12；在虚拟环境安装依赖。/ On Windows 10/11 x64, use Python 3.12 with Tk and install the dependencies in a virtual environment.

    py -3.12 -m venv .venv
    .\.venv\Scripts\python.exe -m pip install -r requirements.txt
    .\.venv\Scripts\python.exe src\main.py

第三方依赖或另行取得的模型和运行时仍适用各自许可证；它们不会因为本项目使用 MIT 而变成 MIT。/ Third-party dependencies and separately obtained assets retain their respective licensing terms. The [MIT license](LICENSE) applies to the VoxAI code published here.
