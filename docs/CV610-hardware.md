# 板级适配与构建

目标为 Hi3516CV610、四通道 MIPI SC835HAI、27 MHz 输入时钟、线性 RAW10 的已验证板型。相机应用依赖原有驱动和内存布局。其他板型需先核对传感器、接线、时钟、媒体内存及散热。仅在可恢复的测试设备上迁移。

## 已验证范围

本板使用百兆网口、512 MiB DDR 和 16 MiB Flash。录像队列使用 DDR。512 MiB 包含系统、ISP、编码及其他媒体工作区。相机向电脑发送已编码的视频，电脑负责时间对齐、封装与归档。

实测 4K25 H.265 和中心裁切 1440p60 H.264、1080p60 H.265。4K40 RAW10 仅有效像素就需要 3.318 Gbps，超过原线性四通道合计 2.835 Gbps。更高帧率还需验证传感器时序、MIPI 接收、ISP 和编码器吞吐。80 Mbps 是压缩输出目标，当前没有可用的 4K40 档位。

## 本地依赖

已验证 Windows、Python 3.12 和 Zig 0.13。按自己的路径设置以下环境变量。

- `AC_ZIG` 指向 zig.exe。
- `AC_SENSOR` 指向已授权的 smart_sc835hai_driver，包含 sc835hai_cmos.c、sc835hai_sensor_ctrl.c、sc835hai_cfg.h 和对应头文件。参考驱动需具有线性及双曝光寄存器表。
- `AC_DEPS` 指向依赖根目录。其下 SDK/out/include 和 SDK/out/lib 提供 CV610 MPP 头文件及静态库，SDK/mpp/sample/common 提供 sample_comm 系列源码，SDK/mpp/cbb/isp/user 提供 ISP 和 sensor/hi3516cv610/common。测试板 MPP 版本为 V1.0.2.0 B051。
- 同一根目录的 sysroot/include 和 sysroot/lib/a7_softfp_neon-vfpv4 来自匹配的 ARM musl 工具链。根目录另需该工具链的 crtbeginT.o、crtend.o、libgcc.a 和 libgcc_eh.a。完整链接列表见 build.py。

在仓库根目录运行 `python build.py`，得到静态 ARM 程序 bin/agent。构建器只读取外部依赖，在 camera 生成本地 include 文件。不要提交这些文件。不同驱动版本的符号、寄存器表或初始化顺序可能不同，请先复核构建脚本。温控回归可在本机用 C 编译器构建并运行 tests/policy.c。

## 部署边界

1. 保存并校验每台设备的可读分区、网络身份、启动脚本和配置，准备可用恢复通道。不要跨机覆盖分区。
2. 保留本板原有媒体模块加载流程和网络初始化。停止旧采集应用并禁用其自动拉起，避免两个程序同时占用 ISP。确认温度寄存器映射和采样方式与 camera/therm_hw.h 一致。
3. 将 bin/agent 安装为 /root/arraycam，权限 0755。将电脑 IPv4 和端口以空格分隔写入 /etc/arraycam.conf，例如 `192.0.2.10 9860`。示例地址必须替换。保持设备 MAC 唯一。
4. 将 camera/start-service.sh 作为媒体模块加载完成后的启动步骤，使用 LF 行尾和可执行权限。现有板级启动脚本须先完成驱动加载。只安装这个脚本无法配置板级驱动。
5. 重启后核对接入、温度、待机、取景、曝光和实拍。回退时停用新服务，恢复本机原有程序与启动项，再正常重启。

协议仅按配置地址和机位编号限制访问，缺少加密及强身份认证。只在隔离、可信的采集网使用。电脑默认接收 TCP/UDP 9860，访问相机 UDP 9861 和 TCP 9862。管理服务请自行加固。不要将相机或控制台暴露至公网。

## 采集限制

60 fps 采用中心裁切。照片和 4K 录像使用全幅。主控温度来自 SoC 片内传感器，不能代表镜头、CMOS 或环境温度。保护阈值与散热验证见[操作说明](CV610.md)。长录需留足网络上联、磁盘吞吐和散热余量。录像时避免备份分区或并发大文件传输。
