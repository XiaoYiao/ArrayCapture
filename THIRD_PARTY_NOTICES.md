# 第三方说明

控制台基于 [HECATE-ydtooth/action-console](https://github.com/HECATE-ydtooth/action-console) 的 MIT 许可代码，保留原版权声明。此仓库仅包含阵列控制所需的部分。

Python 依赖见 scripts/cv610-requirements.txt，网页依赖见 frontend/package-lock.json。React、Vite、Lucide 等按各自许可提供。用户自行安装 FFmpeg、FFprobe 和构建工具。分发带二进制的版本时，须按所选构建、编解码器和依赖履行相应许可义务。

板级 Linux、海思或 Shenshu 媒体 SDK、思特威传感器驱动、校准数据和交叉编译环境均由使用者自行提供。构建时生成的适配文件包含本地厂商代码，受原许可约束。仓库的 MIT 许可只覆盖有权按此许可发布的源码。

0.9 增加 OpenCV、NumPy 和 rawpy（含所选构建提供的 LibRaw 组件）。相机维护认证和校验使用 Zig 0.13 标准库。重新分发时请核对具体依赖版本、授权和声明要求。公开仓库仅提供源码与构建说明。
