# SmartRetrofit 在 NVIDIA Jetson 上的部署手册

**适用机型**：Jetson Orin NX 16GB（含 Super 模式）/ Orin Nano / AGX Orin
**适用系统**：JetPack 6.x（Ubuntu 22.04 LTS，aarch64，glibc 2.35，Python 3.10，CUDA 12.6）
**程序版本**：v1.8.9 起原生支持 aarch64（同一份源码，打包脚本自动识别架构）
**产物**：`SmartRetrofit_1.8.9_ubuntu_arm64_ai.tar.gz`

> 一句话结论：**Jetson 上必须在板子里现场打包**，不要用 GitHub Actions 出的 arm64 包。
> 原因见第 3 节——运行器的 Ubuntu 版本不同，PySide6 的 aarch64 轮子和 glibc 版本对不上。

---

## 1. 和 x86_64 版的差别一览

| 项目 | x86_64 | Jetson（aarch64） | 说明 |
|---|---|---|---|
| 界面框架 | PySide6 6.11 | **PySide6 6.8.0.2** | 6.9 起 aarch64 轮子要求 glibc 2.39（Ubuntu 24.04），22.04 装不上 |
| 识别后端 | DirectML / CUDA / CPU | **CPU 或 NVIDIA CUDA** | ARM64 没有 DirectML；GPU 必须装 NVIDIA 专用 onnxruntime-gpu |
| onnxruntime | 1.24.4 | **1.23.2** | 1.24+ 的 aarch64 轮子只到 cp311，系统 Python 是 3.10 |
| numpy | 2.4.6 | **2.2.6** | 2.3 起不再提供 cp310 的 aarch64 轮子 |
| llama.cpp | CPU 包 23 MB | **CPU / Vulkan 包** | 官方 CUDA 包基于 CUDA 13.x，JetPack 6 是 12.6，不能直接用 |
| 内存 | 独显显存独立 | **统一内存（16 GB 共用）** | 识别 + VLM + 录像抢同一块内存，路数要压 |

---

## 2. 快速上手（板子上操作，约 15 分钟）

```bash
# 1) 取源码（已改公开后可直接 clone）
git clone https://github.com/Xiao-o/SmartRetrofit.git && cd SmartRetrofit

# 2) 一键装依赖（Qt 运行库 + Python 包 + llama.cpp CPU 版）
sudo bash .build/linux/jetson_setup.sh

# 3) 打包
bash .build/build_linux.sh

# 4) 跑
cd dist_linux/SmartRetrofit && ./SmartRetrofit.sh
```

脚本结束会打印体检表，重点看三行：

```
providers   ['CPUExecutionProvider']          ← 只有 CPU，正常
cuDNN       已装 / 缺失                        ← 要 GPU 推理必须"已装"
llama.cpp   version: ...                       ← 有版本号说明后端可用
```

国内网络慢时给 pip 换源：

```bash
sudo PIP_INDEX=https://mirrors.aliyun.com/pypi/simple/ bash .build/linux/jetson_setup.sh
```

---

## 3. 为什么必须在板子上打包

PySide6 的 aarch64 轮子随版本换了 glibc 基线：

| PySide6 版本 | aarch64 的 manylinux 标签 | 最低系统 |
|---|---|---|
| 6.5.3 ~ **6.8.0.2** | `manylinux_2_31_aarch64` | Ubuntu 20.04+（**JetPack 6 可用**） |
| 6.9.0 ~ 6.12.x | `manylinux_2_39_aarch64` | **Ubuntu 24.04+**（JetPack 6 装不上） |

GitHub 的 arm64 运行器是 `ubuntu-24.04-arm`，glibc 2.39。上面打出来的包在 Jetson
（glibc 2.35）会直接报 `version 'GLIBC_2.39' not found`，连界面都起不来。

所以：**CI 的 arm64 产物只给 Ubuntu 24.04 arm64 服务器用；Jetson 一律现场打包。**
`build_linux.sh` 会自动判断架构与 JetPack，产出 `..._ubuntu_arm64_ai.tar.gz`，
`requirements-linux-arm64.txt` 里的版本也已按 glibc 2.35 固定。

---

## 4. 启动与自启

首次运行会进向导（选模型、画通道、设规则）。启动脚本：

```bash
./SmartRetrofit.sh              # 正常启动
./SmartRetrofit.sh --reset-wizard   # 重新走向导
```

开机自启（桌面环境）：

```bash
mkdir -p ~/.config/autostart
cat > ~/.config/autostart/smartretrofit.desktop <<'EOF'
[Desktop Entry]
Type=Application
Name=SmartRetrofit
Exec=/opt/SmartRetrofit/SmartRetrofit.sh
X-GNOME-Autostart-enabled=true
EOF
```

无桌面（headless）时只能用 VNC / x11vnc 连进去看界面，程序本身是 Qt 桌面应用，
没有 Web 界面。现场建议装轻量桌面：`sudo apt install xfce4 x11vnc`。

---

## 5. 打开 GPU 识别加速（可选）

CPU 已经能跑（yolov8n 640 约 30~45 ms/帧，够 2~4 路）。要更快再开 GPU：

```bash
# 1) 确认 cuDNN 在（JetPack 6 自带，若提示缺就补）
sudo apt install libcudnn9-cuda-12

# 2) 装 NVIDIA 的 Jetson 专用 wheel（含 Orin 的 sm_87 内核）
pip install onnxruntime-gpu --index-url https://pypi.jetson-ai-lab.io/jp6/cu126

# 3) 验证：必须看到 CUDAExecutionProvider
python3 -c "import onnxruntime as o; print(o.get_available_providers())"

# 4) 在 设置 → AI 识别模型 → 计算设备 里选「NVIDIA CUDA」
```

**别装 PyPI 上的 `onnxruntime-gpu` aarch64 包**——它是通用 aarch64 CUDA 构建，
不含 sm_87 内核，会话创建时报：

```
no kernel image is available for execution on the device
```

程序会把这个错误翻成中文提示并自动退回 CPU，不会崩，但等于白装。

开了 CUDA 之后「高分辨率增强」才会生效（切片推理只在显卡后端启用）：
1080P 用 `auto`，4K 用 `3x2`，看着卡就退回 `2x2`。

---

## 6. llama.cpp（AI 值班员）后端怎么选

| 后端 | 体积 | Jetson 可用 | 说明 |
|---|---|---|---|
| CPU (`llama-*-ubuntu-arm64`) | 19.5 MB | ✅ 推荐 | 最稳，Qwen3-VL-2B 约 6~10 tok/s |
| Vulkan (`-vulkan-arm64`) | 29.7 MB | ✅ 可用 | 走 Orin 的 GPU，比 CPU 快 1.5~2×，但显存与识别抢 |
| CUDA (`-cuda-13.5-arm64`) | 229 MB | ❌ 不可用 | JetPack 6 是 CUDA 12.6，cudart 对不上 |
| 自编译 CUDA | — | ✅ 最佳 | 见下，耗时约 30 分钟 |

```bash
# CPU 版（默认）
bash .build/fetch_llama_linux.sh cpu

# Vulkan 版（想省 CPU）
bash .build/fetch_llama_linux.sh vulkan
```

自编译 CUDA 版（Orin 的算力是 8.7）：

```bash
sudo apt install -y cmake
git clone --depth 1 https://github.com/ggml-org/llama.cpp && cd llama.cpp
cmake -B build -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=87 -DLLAMA_CURL=OFF
cmake --build build -j"$(nproc)" --target llama-server
# 拷到程序目录（打包脚本只认这个目录）
cp build/bin/llama-server build/bin/lib*.so* /path/to/SmartRetrofit/models/vlm/bin/
```

**权重**：3.5 GB 的 Qwen3-VL-4B 不进包（16 GB 统一内存里它和识别模型抢空间）。
Jetson 建议用 **Qwen3-VL-2B**（约 1.8 GB，量化 Q4），在向导里选小模型，或手动拷进
`models/vlm/`。首次启动 `llama-server` 会加载 30~60 秒，属正常。

---

## 7. 性能参考（Orin NX 16GB Super，MAXN）

| 场景 | 配置 | 参考值 |
|---|---|---|
| 识别（CPU） | yolov8n 640 / 5 帧 | 30~45 ms/帧，单路 CPU 占用约 45% |
| 识别（CPU） | yolov8s 640 / 5 帧 | 100~130 ms/帧，**建议 Jetson 上把模型换成 yolov8n** |
| 识别（CUDA） | yolov8n 640 | 10~15 ms/帧 |
| 路数 | 1080P 解码 + 识别 | 4 路以内稳（H.264 硬解走 NVDEC） |
| VLM | Qwen3-VL-2B Q4（CPU） | 首 token 3~6 s，适合"报警后复核"，不适合逐帧 |
| 内存 | 4 路 + 2B VLM | 约 9~11 GB / 15.6 GB |

配置建议（设置页）：

- **模型**：Jetson 用 `yolov8n.onnx`；x86 上的 `yolov8s` 在这会拖慢
- **推理帧率**：`5`（再高 CPU 吃不消，且 5 fps 对抓拍足够）
- **CPU 线程数**：`6`（8 核留 2 核给解码/推流；程序会自动建议）
- **高分辨率增强**：CPU 档自动关闭（切了也无效）；开了 CUDA 才设 `auto`
- **VLM 轮询**：间隔 ≥ 8 秒，别和识别抢

---

## 8. 散热与功耗

Orin NX 16GB 满血 40 W 级别，官方散热片只够 25 W：

```bash
sudo nvpmodel -m 0        # MAXN，全核全频（注意散热）
sudo nvpmodel -m 2        # 15 W 档，性能降约 25%，更凉
sudo jetson_clocks        # 锁最高频（退出该状态重启即可）
nvpmodel -q               # 看当前模式
```

- 现场机柜内温度高时用 **15 W 档**，识别帧率不变（yolov8n 本来就不吃满），
  VLM 会慢一些；
- 必须装风扇 + 导热硅脂，`tegrastats` 看温度持续 >85 ℃ 会降频；
- 掉电重启（`dmesg` 里有 `soctherm` 或 `OC` 报警）= 供电不足，换 5V/4A 以上电源。

---

## 9. 常见错误对照

| 现象 / 报错 | 原因 | 处理 |
|---|---|---|
| `version 'GLIBC_2.39' not found` | 用了 Ubuntu 24.04 上打的包 | 在板子上重新 `bash .build/build_linux.sh` |
| `No module named PySide6` / pip 装不上 | 装成了 6.9+ 的 aarch64 轮子 | `pip install PySide6==6.8.0.2` |
| `could not load the Qt platform plugin "xcb"` | 缺 Qt 依赖库 | `sudo bash .build/linux/jetson_setup.sh` |
| `libcudnn.so.9: cannot open shared object file` | 缺 cuDNN | `sudo apt install libcudnn9-cuda-12` |
| `no kernel image is available` | 装了 PyPI 通用 aarch64 CUDA 包 | 改装 NVIDIA Jetson 专用 wheel（第 5 节） |
| `unknown model architecture` | llama.cpp 版本太老，不支持 Qwen3-VL | `bash .build/fetch_llama_linux.sh cpu` 拉最新 |
| llama-server 启动即退，日志里有 `GLIBC_` | 预编译包 glibc 基线过高 | 按第 6 节自编译 |
| 识别框整体偏移/放大 | 老版本（<1.8.6）降采样坐标 bug | 升级到 1.8.9 |
| 切 MAXN 后自动重启 | 供电或散热不足 | 降到 15 W 档，检查电源 |
| 界面能开但画面黑 | 摄像头 rtsp 解码失败 | `ffmpeg -i rtsp://...` 单独验证；Jetson 走硬解需要 `libnvv4l2`（JetPack 自带） |

---

## 10. 验收清单

- [ ] `uname -m` → `aarch64`
- [ ] `bash .build/linux/jetson_setup.sh --check` 无 ✗
- [ ] `python3 -c "import PySide6;print(PySide6.__version__)"` → `6.8.0.2`
- [ ] `bash .build/build_linux.sh` 冒烟自检「通过」
- [ ] 程序里 设置 → 环境自检：Jetson 平台行显示机型、CUDA、cuDNN 状态
- [ ] 接一路 1080P，画面正常、框贴准、无立柱误报
- [ ] 触发一次报警：缩略图不是黑图、录像有内容
- [ ] `tegrastats` 温度稳定 <85 ℃，内存留 2 GB 余量

---

*文档版本 v1.8.9（2026-12-13）　对应程序 v1.8.9　适用 JetPack 6.x*
