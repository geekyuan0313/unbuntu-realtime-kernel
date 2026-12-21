# Ubuntu 实时内核与 Franka 工作站一键部署

自动检测 Ubuntu 版本、内核、显卡和网卡驱动，按需配置 Ubuntu Pro 实时内核和实时调度权限。通过分核延迟测试为 Franka 控制线程选择 CPU，支持备份和恢复工作区配置。工具不修改 GRUB 内核参数。

## 快速开始

```bash
git clone https://github.com/geekyuan0313/unbuntu-realtime-kernel.git
cd unbuntu-realtime-kernel
./franka-rt.sh detect
```

以上命令只下载项目并检查环境。若使用 GitHub 下载的 ZIP，请解压并进入含有 `franka-rt.sh` 的目录。确认机器适合部署后再运行下方命令。

**以日常普通用户运行**，不在命令前加 `sudo`。工具按需申请管理员权限，测试、写入工程时始终使用普通用户。不要在机器人运行期间测试。接上电源，先停掉控制程序和高负载任务。

```bash
./franka-rt.sh
```

如果复制文件时丢失了执行权限，用 `bash ./franka-rt.sh`。没有 Ubuntu Pro 订阅绑定时，先完成 `sudo pro attach`。程序不读取或保存订阅令牌。

1. 查看探测结果，在控制台确认部署。首次可能出现 sudo 密码、Livepatch 冲突或 MOK 注册提示。需要确认时请阅读实际提示。
2. 若已在 RT 内核且权限已生效，会直接测试。若刚安装内核，先保存工作，重启并在 Ubuntu 高级选项中确认进入提示的 `-realtime` 版本。若仅配置了权限，完整注销桌面并重新登录，或重启。
3. 在新会话**再次执行相同命令**，工具会检查跨重启驱动记录、普通用户权限，自动测量和选核。不会在开机时自动运行压力测试，也不会替你重启。
4. 查看最终结果。同步控制代码要通过 `franka_lab::control` 入口调用，ROS 2 要加载更新后的配置。重新编译相关 C++ 目标及配置包，再检查实际线程。部署器不会联网控制设备。

## 常用命令

| 命令 | 行为 |
|---|---|
| `./franka-rt.sh detect` | 只读检查系统、显卡、网卡、DKMS、核心拓扑、Pro 和实时权限 |
| `./franka-rt.sh test --quick` | 快速验证测量链路，结果仅用于检查流程 |
| `./franka-rt.sh test` | 标准 CPU 测试和排名，保留现有工作区配置 |
| `./franka-rt.sh deploy` | 默认操作，按需配置系统、执行标准测试、更新控制线程绑核 |
| `./franka-rt.sh deploy --long --gpu` | 长测并添加 NVIDIA OpenCL 负载，成功后写入 |
| `./franka-rt.sh restore` | 恢复上一次改动前的工程文件，保留系统安装、权限和测试数据 |
| `./franka-rt.sh --help` | 查看参数 |

`test` 和 `deploy` 均支持 `--long`、`--gpu`。`--quick` 只能用于 `test`，不能与 `--long` 同用。已有本项目新版完整工作区时，也可使用 `cd ~/franka_ws` 后的 `./franka.sh rt detect`、`./franka.sh rt test` 或 `./franka.sh rt deploy`。

**Bash 补全**　在解压目录运行 `source ./completion.bash`。旧终端再次 source 即可覆盖此前缓存的补全。输入 `./franka-rt.sh ` 后双 Tab 列出入口，`dep` 加 Tab 补全为 `deploy`，`test --` 后双 Tab 列出选项。补全只读取本地规则。

## 自动安装的边界

- 自动装内核适用于 Ubuntu amd64、可用的 generic 回退项、Ubuntu GRUB 和已绑定的 Ubuntu Pro。22.04 优先选择 6.8 HWE 路线，24.04 先查 HWE 再查发行版 RT，26.04 查发行版 RT。启动前以当前 APT 依赖解析出的实际版本为准。其他机器可自行准备 RT 内核后运行测试。需要系统 Python 3.10 以上和 Ubuntu 常规管理工具。参考 [Ubuntu Pro RT 指南](https://ubuntu.com/pro-client/docs/en/latest/howtoguides/enable_realtime_kernel/) 和 [版本表](https://ubuntu.com/real-time/docs/reference/releases/)。
- 从 PCI、sysfs、实际网卡和 DKMS 列表识别驱动，不绑定特定硬件型号、接口名、用户名或代理端口。无 NVIDIA 时不要求安装 NVIDIA 软件。检测到 NVIDIA 但驱动不可用、仅有预编译模块而需新装内核、驱动明确排除目标版本时，停止并提示核实。
- 保留当前 NVIDIA 驱动版本。只在本次 NVIDIA DKMS 构建时传递 `IGNORE_PREEMPT_RT_PRESENCE=1`，跳过检查不能保证兼容。升级显卡驱动或内核后重新核实。见 [Franka 实时内核文档](https://frankarobotics.github.io/docs/doc/libfranka/docs/real_time_kernel.html)。
- 预演 APT 方案，拒绝卸载、替换既有包或改动 NVIDIA/CUDA 栈。包索引过旧、待升级依赖冲突或软件源异常时，解决后再运行。用系统已有的网络和 APT 配置。不会修改 GRUB 内核参数、默认项配置、系统调频策略或 CPU 隔离设置。内核软件包自身可能刷新菜单并改变排序。
- 安装后检查新旧镜像、initramfs、目标头文件、PREEMPT_RT、DKMS 及模块版本，Secure Boot 开启时核对签名。还要在启动时按系统提示完成 MOK 注册。工具不关闭 Secure Boot。若失败，停止重启计划，保留 generic。若 RT 下异常，启动菜单选择原 generic，检查 `dpkg --audit`、`dkms status` 和 `/var/lib/dkms/` 对应日志。
- 安装前的驱动摘要保存在 `/var/lib/franka-rt/pending.json`，复核通过后由部署器清除。复核期间保持外接网卡等设备连接。设备发生变化时请先人工核实差异。
- 现有权限足够时复用。需要时在 `/etc/security/limits.d/91-franka-rt-用户名.conf` 只给调用用户设置 `rtprio 99`。不扩大共享组权限，不修改已有 memlock。若 `ulimit -r` 仍为 0，完整注销等待 20 秒再登录。锁内存失败时检查 `ulimit -l` 和实际 PAM 限制。撤销权限时只移除本工具新增的对应用户文件并重新登录。

## 选核依据

程序取在线 CPU 与当前线程允许 CPU 的交集，按 `thread_siblings_list` 分组，支持非连续编号、SMT 关闭及混合核。至少需要两个可用物理核。每批最多 8 个测量线程，同一物理核只测一个逻辑 CPU，背景负载避开测量核和其 SMT 同胞。

| 模式 | 每批无附加载荷 / 带载 | 候选复测 |
|---|---|---|
| 快速 | 各 2 秒 | 1 × 3 秒 |
| 标准 | 各 15 秒 | 3 × 60 秒 |
| 长测 | 各 60 秒 | 6 × 300 秒 |

标准模式在 16 核 32 线程机器约 5 分钟，长测约 38 分钟，编译、等待冷却和加载时间另计。两物理核机器会轮流复测两个候选。每轮通过 `cyclictest` 测量 1 ms 周期、FIFO 80、锁定内存的唤醒延迟，并核对运行中线程的调度策略、CPU 掩码、数据单位、直方图和样本数。

先按全部筛选数据排序，每个物理核只保留一个逻辑 CPU。选出最多六个候选，留出后台核心，再做带载复测。复测依次比较 ≥1 ms 比例、最大延迟、≥100 µs 比例、P99.9、均值，完全相同才按逻辑编号排序。若首选核初筛或复测出现 ≥1 ms 延迟，部署会停止写入。**推荐只对本次环境和负载有效**。真机还需要确认 FCI 通信、控制计算及视觉并发下的完整周期。

背景 CPU 负载最多两个进程，每个根据温度在 1%、4%、10% 目标占空比间切换。`--gpu` 还要求单张可用 NVIDIA、唯一的 `nvidia.icd`、OpenCL 运行时、gcc 和 OpenCL 头文件。部署模式可按需安装编译器及头文件。测试使用校验计算结果的 OpenCL 负载，不能代表 CUDA 训练或真实推理。

**停测保护**　没有可信 CPU 温度、笔记本未确认外接电源、锁内存失败、后台负载异常、拓扑变化或测量不完整时停止。CPU 取 88 °C 和检测到的临界温度减 10 °C 中较低值，混合测试 GPU 停测线为 78 °C。按 Ctrl+C 或在当次输出目录创建 `STOP` 文件可停止测量。温度保护依赖传感器采样，可能出现瞬时超调。请按设备自身限制评估，不能视为满载稳定性认证。

## 结果和恢复

- 输出在 `~/.local/state/franka-rt/run-*/`。`machine.json` 记录环境，`temperature.csv` 记录温度及目标占空比，`screening.json` 记录全核筛选，`result.json` 记录复测排名、首选、同胞和备选。原始每轮数据为 `*.json` 和 `*.hist`。不要把本机报告当作另一台机器的配置。
- 部署在 `~/franka_ws/include/franka_lab/` 写入或更新 `control.hpp` 和 `scoped_cpu.hpp`。无工程时只创建这两个可集成头文件。模板随工具附带。使用 C++17，在执行同步控制的线程中将原 `robot.control(callback)` 换为 `franka_lab::control(robot, callback)`，并包含 `<franka_lab/control.hpp>`。原生调用不会自动经过封装。
- 对现有 `~/franka_ws/handeye_ros2/src/moveit2_handeye_calib/Franka_ros2/` 下的 `franka_bringup/config/controllers.yaml` 和 `franka_fr3_moveit_config/config/fr3_ros_controllers.yaml`，只更新识别出的 1000 Hz 管理器参数。缺少配置包时跳过，输出目录另存 `cpu_affinity.yaml` 片段。未知结构停止自动覆盖。工程外安装的 ROS 包不会自动改变。
- 写入前备份至该次目录 `backup.json`，出错时回退。`restore` 遇到用户后续修改会拒绝覆盖。恢复后仍要重新编译。旧工程若在测试中硬编码了原 CPU 编号，需要让测试从头文件读取实际编号。
- 离线自检运行 `/usr/bin/python3 -B test_offline.py`。完整新版工作区可运行 `./franka.sh check`。在模拟环境确认目标 TID 的 `chrt -p TID` 和 `taskset -pc TID`，后者应只显示所选 CPU。绑核不会独占该 CPU，也不改变实际控制程序的实时优先级。
