# Ubuntu 64 位部署与构建说明（v1.7.5）

> 适用：Ubuntu 22.04 / 24.04 LTS，x86_64。桌面版默认可用；服务器版需额外装 X11 或改用远程桌面。
> 与 Windows 版功能一致：监控接入、目标识别、车牌与测速、报警与手机推送、AI 值班员。

---

## 一、三种拿包方式

| 方式 | 你需要 | 产物 | 适合 |
|---|---|---|---|
| **A. 现成压缩包** | 无（拿 `SmartRetrofit_1.7.5_ubuntu_x64*.tar.gz`） | 解压即用 | 现场部署 |
| **B. 本机构建** | Ubuntu + Python 3.9+ | 同上 | 要在自己机器上改代码/换模型 |
| **C. 源码直跑** | Ubuntu + 依赖 | 无 | 开发调试 |

---

## 二、系统依赖（一次装好）

```bash
# 1) 基础
sudo apt update
sudo apt install -y python3 python3-venv python3-pip unzip curl \
                    libgl1 libegl1 libglib2.0-0 libgomp1 libstdc++6

# 2) Qt6（PySide6）在 Linux 上必需的 xcb 运行库，缺一个就报
#    "could not load the Qt platform plugin xcb"
sudo apt install -y libxcb-cursor0 libxkbcommon-x11-0 libxcb-icccm4 \
                    libxcb-image0 libxcb-keysyms1 libxcb-randr0 \
                    libxcb-render-util0 libxcb-shape0 libxcb-xinerama0 \
                    libxcb-xkb1 libxcb-sync1 libxcb-util1

# 3) 中文字体（否则界面全是方框）
sudo apt install -y fonts-noto-cjk
#   或： sudo apt install fonts-wqy-microhei

# 4) 视频解码（RTSP / H.264 硬解更稳）
sudo apt install -y ffmpeg gstreamer1.0-libav gstreamer1.0-plugins-good

# 5) 可选：报警提示音播放器（没有也能跑，只是不响）
sudo apt install -y pulseaudio-utils        # 提供 paplay
```

**显卡加速（可选，强烈建议有独显时装）**

```bash
# NVIDIA：先装官方驱动，再换成 GPU 版推理库
nvidia-smi                     # 能出表说明驱动 OK
python3 -m pip uninstall -y onnxruntime
python3 -m pip install onnxruntime-gpu==1.24.4

# llama.cpp 的 GPU 后端走 Vulkan，需要：
sudo apt install -y libvulkan1 mesa-vulkan-drivers
vulkaninfo --summary | head        # 能看到显卡即正常
```

---

## 三、方式 A：用现成压缩包

```bash
tar -xzf SmartRetrofit_1.7.5_ubuntu_x64_ai.tar.gz
cd SmartRetrofit
./SmartRetrofit.sh
```

首次启动会进向导：

1. **保存位置**：默认是程序目录下的 `SmartRetrofit_Data/`，可改成任意可写目录
   （例如 `~/SmartRetrofit_Data`）。配置、数据库、抓图、录像、日志、AI 权重都放这里。
2. **选择组件**：填缺的 AI 权重（约 2.8 GB，可跳过）
3. **完成**：进入主界面，演示通道开箱可看

> 装到 `/opt` 或 `/usr/local` 时程序目录通常不可写，向导会自动退到
> `~/.local/share/SmartRetrofit`，也可以在向导里直接改成自己的目录。

**做成桌面图标**

```bash
sudo mv SmartRetrofit /opt/
sudo cp /opt/SmartRetrofit/SmartRetrofit.desktop /usr/share/applications/
sudo sed -i "s#/opt/SmartRetrofit#$PWD/SmartRetrofit#g" /usr/share/applications/SmartRetrofit.desktop
sudo update-desktop-database
```

---

## 四、方式 B：在自己机器上构建

```bash
cd <项目根目录>

# 1) 依赖
python3 -m pip install -r requirements-linux.txt

# 2) Linux 版 llama.cpp 运行时（AI 值班员必需；不想要 AI 就跳到第 3 步）
bash .build/fetch_llama_linux.sh cpu        # CPU 版，约 12 MB
# 有独显且已装 Vulkan 时用：
bash .build/fetch_llama_linux.sh vulkan     # 约 25 MB，-ngl 才有意义
# 指定版本（Qwen3-VL 要 b6xxx 以上）：
bash .build/fetch_llama_linux.sh b7123 vulkan

# 3) 打包
bash .build/build_linux.sh
#    --no-ai     不带 AI 后端（体积小一半）
#    --no-fetch  不联网，只用已有文件
```

产物：

```
dist_linux/SmartRetrofit/                            运行目录
dist/SmartRetrofit_1.7.5_ubuntu_x64_ai.tar.gz        压缩包（约 700 MB）
```

脚本最后会自动做一次无头冒烟（offscreen 跑 8 秒），启动即退会直接打印日志并
返回码 2 —— 依赖没装齐在这一步就能看出来。

**AI 权重（3.5 GB）不进压缩包**，目标机器由向导下载，或从 Windows 版目录直接拷：

```bash
scp -r 旧机器:.../models/vlm/*.gguf  新机器:SmartRetrofit/models/vlm/
```

---

## 五、方式 C：源码直跑

```bash
python3 -m pip install -r requirements-linux.txt
bash .build/fetch_llama_linux.sh cpu
./SmartRetrofit.sh
```

无显示器的服务器上调试界面：

```bash
QT_QPA_PLATFORM=offscreen ./SmartRetrofit.sh      # 只验证能不能起来
# 或装虚拟显示： sudo apt install xvfb && xvfb-run -s "-screen 0 1600x900x24" ./SmartRetrofit.sh
```

---

## 六、装完之后要做的三件事

1. **放行端口**（手机端连不上八成在这）

   ```bash
   ./开放防火墙端口.sh
   # 或手动： sudo ufw allow 1883/tcp && sudo ufw allow 8808/tcp
   sudo ufw status
   ```

   Ubuntu 桌面版默认 ufw 未启用，此时不需要任何操作。

2. **确认本机局域网地址**

   主界面底栏会显示 `http://<本机IP>:8808`；手机和本机必须在同一网段。
   虚拟机/容器要注意网卡是不是 NAT（NAT 下手机连不进来，改桥接）。

3. **手机端扫码配置**

   桌面端「系统设置 → 手机端接入」出示二维码，手机 APK 里点「扫码配置」直接填好地址。

---

## 七、Linux 与 Windows 的差异（须知）

| 项目 | Windows | Ubuntu |
|---|---|---|
| 显卡加速（YOLO） | DirectML（DX12） | CUDA（onnxruntime-gpu）；核显可加装 OpenVINO |
| 显卡加速（大模型） | Vulkan / CUDA | Vulkan（`fetch_llama_linux.sh vulkan`） |
| AI 后端启动器 | 需要 `vlm_launcher.exe`（脱壳） | 不需要，直接拉起 `llama-server` |
| 后端进程管理 | taskkill / tasklist | pkill / pgrep + 进程组信号 |
| 防火墙 | netsh + UAC | ufw（未启用则免操作）/ firewalld |
| 报警提示音 | winsound | paplay / aplay / ffplay |
| 界面字体 | 微软雅黑 | Noto Sans CJK SC → 文泉驿 → DejaVu |
| 运行库 | 需 VC++ 2015–2022 | 系统自带，无需安装 |

---

## 八、常见问题

**Q1：双击没反应 / 终端里报 `could not load the Qt platform plugin "xcb"`**
缺 Qt 的 xcb 运行库。按第二节第 2 步装齐；装完仍报错时看 `QT_DEBUG_PLUGINS=1` 的输出，
里面会直接写缺哪个 `libxcb-*.so`。

**Q2：界面中文全是方框**
缺中文字体：`sudo apt install fonts-noto-cjk`，然后重开程序。
程序会按 Noto Sans CJK SC → Source Han Sans SC → 文泉驿 的顺序自动挑。

**Q3：主界面正常，但「AI 值班员」一直起不来**
按顺序查：

```bash
ls -l models/vlm/bin/llama-server              # 有没有、可执行位
ldd models/vlm/bin/llama-server | grep "not found"   # 缺哪个 .so
cat SmartRetrofit_Data/data/logs/vlm-server.log      # 后端自己的日志
```

最常见三条：① 没跑 `fetch_llama_linux.sh`；② 缺 `libgomp1`；③ 版本太老不认 Qwen3-VL。

**Q4：YOLO 只用 CPU，速度慢**
`onnxruntime` 换成 `onnxruntime-gpu`，且 NVIDIA 驱动装好；程序会自动识别
`CUDAExecutionProvider`，「系统设置 → AI 识别模型」里能看到当前后端。

**Q5：手机端提示「连接失败 … after 8000ms」**
① 防火墙没放行（第六节第 1 条）；② 不在同一网段；③ 虚拟机 NAT。
先在手机上用浏览器打开 `http://<本机IP>:8808/` 试试，能出登录页说明网络通了。

**Q6：程序目录不可写 / 提示「目录不可写」**
装到了 `/opt`、`/usr` 这类系统目录。用向导的「更改保存位置」换到
`~/SmartRetrofit_Data`，或在「系统设置 → 关于与自检 → 更改存储位置」里改。

**Q7：能不能做成单个可执行文件（像 Windows 的 338 MB 单文件版）？**
Linux 上不推荐。PyInstaller onefile 在 Linux 同样解包到 `/tmp/_MEIxxxx`，
而本程序要带的 `llama-server` 依赖同目录的 `libggml*.so`，解包目录被清理或
`/tmp` 挂载为 `noexec` 时整个 AI 后端都起不来。**Linux 用目录版 + tar.gz**，
解压即用，效果等同绿色版。真要单文件可自行 `appimagetool` 打 AppImage（未内置）。

**Q8：服务器版（无桌面）能跑吗？**
程序是 Qt 桌面应用，必须有 X11/Wayland。两种办法：
① 装轻量桌面 `sudo apt install ubuntu-desktop-minimal` 后用 VNC/RDP 连；
② 只用它的服务能力（MQTT、HTTP 抓图、ONVIF）—— 但主界面仍需显示，建议第一种。

---

## 九、卸载

```bash
# 程序本体
rm -rf /opt/SmartRetrofit
sudo rm -f /usr/share/applications/SmartRetrofit.desktop

# 数据（配置、数据库、抓图、日志、AI 权重）
rm -rf ~/SmartRetrofit_Data ~/.local/share/SmartRetrofit
```
