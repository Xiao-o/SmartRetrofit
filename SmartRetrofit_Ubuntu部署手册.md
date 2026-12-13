# 老旧监控智能化改造平台 · Ubuntu 64 位部署与运维手册

**版本** v1.7.9　**适用系统** Ubuntu 22.04 / 24.04 LTS（x86_64，glibc ≥ 2.35）  
**产物** `SmartRetrofit_1.7.9_ubuntu_x64_ai.tar.gz`

> **跑在 NVIDIA Jetson / ARM64 上？** 看[《Jetson 部署手册》](SmartRetrofit_Jetson部署手册.md)。
> v1.8.9 起同一份源码支持 aarch64：把 `requirements-linux.txt` 换成
> `requirements-linux-arm64.txt`，`bash .build/build_linux.sh` 会自动产出
> `..._ubuntu_arm64_ai.tar.gz`。Jetson 必须**在板子上**打包（GLIBC 基线不同），
> 不要用 CI 出的 arm64 包。

---

## 目录

- [〇、三分钟跑起来](#〇三分钟跑起来)
- [一、拿到的是什么](#一拿到的是什么)
- [二、部署前检查](#二部署前检查)
- [三、部署](#三部署)
- [四、首次启动向导](#四首次启动向导)
- [五、目录结构与配置文件](#五目录结构与配置文件)
- [六、网络配置](#六网络配置)
- [七、手机端连接](#七手机端连接)
- [八、摄像头接入](#八摄像头接入)
- [九、模型配置](#九模型配置)
- [十、AI 值班员](#十ai-值班员)
- [十一、调试与排错](#十一调试与排错)
- [十二、性能调优](#十二性能调优)
- [十三、开机自启](#十三开机自启)
- [十四、升级与卸载](#十四升级与卸载)
- [附录 A 路径速查](#附录-a-路径速查)
- [附录 B 端口速查](#附录-b-端口速查)
- [附录 C 命令速查](#附录-c-命令速查)

---

## 〇、三分钟跑起来

已有 tar.gz 的前提下，四步：

```bash
# 1 解压
tar -xzf SmartRetrofit_1.7.9_ubuntu_x64_ai.tar.gz

# 2 补依赖（只需一次）
sudo apt update
sudo apt install -y libxcb-cursor0 libxkbcommon-x11-0 libxcb-icccm4 libxcb-image0 \
    libxcb-keysyms1 libxcb-randr0 libxcb-render-util0 libxcb-shape0 \
    libxcb-xinerama0 libxcb-xkb1 libgl1 libegl1 libglib2.0-0 libdbus-1-3 \
    libfontconfig1 libgomp1 ffmpeg fonts-noto-cjk

# 3 启动
cd SmartRetrofit
./SmartRetrofit.sh

# 4 AI 权重（可选，2.9 GB）
#    把 Qwen3VL-4B-Instruct-Q4_K_M.gguf 与 mmproj-*.gguf 放进 models/vlm/
```

首次启动会弹配置向导。不想配就点「跳过，直接使用」，主界面立刻可用（识别、报警、手机推送都不依赖 AI 权重）。

---

## 一、拿到的是什么

### 1.1 产物清单

解压后是一个 `SmartRetrofit/` 目录：

| 文件 / 目录 | 说明 |
|---|---|
| `SmartRetrofit` | 主程序（ELF 可执行，约 15 MB） |
| `SmartRetrofit.sh` | 启动脚本，**用这个启动**，不要直接双击主程序 |
| `_internal/` | PyInstaller 运行时：Python 解释器、Qt、onnxruntime、OpenCV、模型（只读，勿改） |
| `_internal/models/vlm/bin/` | llama.cpp 运行时：`llama-server` + `libggml*.so` + `libllama*.so` |
| `models/` | 业务模型：`yolov8n.onnx`、`plate/`（车牌） |
| `models/vlm/` | AI 权重目录，**初始为空**，需要自己放 `.gguf` |
| `使用手册.md` | 功能使用手册（界面操作） |
| `模型说明.md` | 三个 YOLO 模型的精度/速度对比 |
| `监控告警客户端.apk` | 手机端（约 309 KB，Android 6.0+，含扫码配置） |
| `开放防火墙端口.sh` | 一键放行 1883 / 8808 |
| `SmartRetrofit.desktop` | 桌面快捷方式模板 |

### 1.2 两种产物怎么选

| 产物名 | AI 值班员 | 适用 |
|---|---|---|
| `..._ubuntu_x64_ai.tar.gz` | **含**（llama.cpp `b13171` CPU 版，22.8 MB） | 推荐，开箱即用 |
| `..._ubuntu_x64.tar.gz` | 不含 | 只要识别/报警/推送，不需要自然语言问答 |

判断方法：`ls models/vlm/bin/llama-server`，有就是 `_ai` 版。

### 1.3 不含什么

| 缺的东西 | 体积 | 补法 |
|---|---|---|
| `Qwen3VL-4B-Instruct-Q4_K_M.gguf` | 2.3 GB | 见 [十、AI 值班员](#十ai-值班员) |
| `mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf` | 0.42 GB | 同上 |
| `yolov8s.onnx` / `yolov8m.onnx` | 44 / 100 MB | 可选，见 [九、模型配置](#九模型配置) |

**权重跨平台通用**，Windows 版那两个 `.gguf` 原样拷过来即可。

### 1.3.1 v1.7.9 修复说明（2026-12-12）

本版只修打包与路径判断缺陷，界面与功能与 v1.7.7 完全一致：

1. **AI 推理库混版**：随包的 `onnxruntime.dll` 曾是旧版本，自检报
   `cannot import name set_default_logger_callback`，AI 降级为运动检测。
   已在干净环境重建（`onnxruntime==1.24.4`）。
2. **AI 值班员误报"缺少模型权重"**：程序首次启动会把 106 MB 的 llama.cpp 运行时
   释放到 `SmartRetrofit_Data/models/vlm/bin`；旧代码判断权重目录时**先看有没有 bin**，
   于是把那个只有运行时、没有权重的目录当成了权重目录，而权重明明在 `models/vlm`。
   现改为**先认 `.gguf` 权重、再看 bin**。

3. **首次运行向导误报"未安装"**：向导的下载清单是另一套判断，写死只认
   `SmartRetrofit_Data/models/vlm`，权重放在 `models/vlm` 时第 2 步仍标
   「未安装（需下载 2.3 GB）」，会诱导用户重复下载。现已与自检统一，三处候选目录都会查。

> 因此本版**权重放在 `models/vlm/` 或 `SmartRetrofit_Data/models/vlm/` 都能认**，
> 两个位置任选其一即可，向导与自检都不会再要求下载。

### 1.4 v1.7.7 带来什么

| 新能力 | 位置 | 要不要额外资源 |
|---|---|---|
| 智能问答 | 侧栏「智能问答」，问「刚才过了几个人 / 今天报警几次」直接出答案 | 复用同一个 llama-server 跑纯文本，**不额外占显存**；不装权重也能答（统计直答） |
| 通行计数 | 后台自动累积，落 `traffic` 表 | 每帧多几毫秒 CPU；同一目标只计 1 次 |
| 外观主题 | 侧栏左下角或「系统设置 → 外观与主题」 | 浅色 / 深色 / 跟随系统 + 6 种强调色，`Ctrl+Shift+L` 切换 |
| 新增接口 | `GET /api/ask?q=&llm=`、`GET /api/traffic?start=&end=` | 手机端与第三方系统都能调 |

> 计数从 1.7.7 才开始累积，**查不到 1.7.5 时期的通行数**；「设备管理」里关掉「识别」的通道也不计数。

---

## 二、部署前检查

### 2.1 硬件

| 项 | 最低 | 推荐 |
|---|---|---|
| CPU | 4 核 x86_64 | 8 核（VLM 推理吃 CPU） |
| 内存 | 8 GB | 16 GB |
| 磁盘 | 6 GB 空闲 | 10 GB（录像和抓图会长） |
| 显卡 | 不需要 | NVIDIA（CUDA EP 提速 5–10 倍） |

内存测算：YOLO CPU 推理约 1.2 GB；VLM 4B 模型 Q4 量化加载后约 3.5 GB。两者同时跑，8 GB 是紧线。

### 2.2 系统依赖

```bash
sudo apt update
sudo apt install -y \
  libxcb-cursor0 libxkbcommon-x11-0 libxcb-icccm4 libxcb-image0 \
  libxcb-keysyms1 libxcb-randr0 libxcb-render-util0 libxcb-shape0 \
  libxcb-xinerama0 libxcb-xkb1 \
  libgl1 libegl1 libglib2.0-0 libdbus-1-3 libfontconfig1 \
  libgomp1 ffmpeg fonts-noto-cjk
```

逐项为什么需要：

| 包 | 缺了会怎样 |
|---|---|
| `libxcb-cursor0` | Qt 6 加载 xcb 插件失败，程序起不来（**最常见**） |
| `libxkbcommon-x11-0` | 同上，键盘初始化失败 |
| `libxcb-icccm4` / `image0` / `keysyms1` / `randr0` / `render-util0` / `shape0` / `xinerama0` / `xkb1` | 窗口能开但拖动/最大化时报 xcb 错误 |
| `libgl1` / `libegl1` | OpenGL 初始化失败，画面黑屏 |
| `libfontconfig1` + `fonts-noto-cjk` | **中文显示成方框** |
| `libgomp1` | llama-server 启动报 `libgomp.so.1: cannot open` |
| `ffmpeg` | 视频文件通道打不开、告警录像导出失败 |
| `libdbus-1-3` | 托盘图标/通知异常 |

一键自检缺哪些：

```bash
for lib in libxcb-cursor.so.0 libxkbcommon-x11.so.0 libxcb-icccm.so.4 \
           libxcb-image.so.0 libxcb-keysyms.so.1 libxcb-randr.so.0 \
           libxcb-render-util.so.0 libxcb-shape.so.0 libxcb-xinerama.so.0 \
           libxcb-xkb.so.1 libGL.so.1 libEGL.so.1 libgomp.so.1; do
  ldconfig -p | grep -q "$lib" || echo "缺 $lib"
done
echo "检查完毕"
```

### 2.3 报警声音（可选）

程序用 `paplay` → `aplay` → `ffplay` 依次尝试播放 WAV。都没有就静音报警（不影响弹窗和推送）。

```bash
sudo apt install -y pulseaudio-utils   # 提供 paplay，桌面版通常已有
# 或
sudo apt install -y alsa-utils         # 提供 aplay
```

---

## 三、部署

### 3.1 解压位置

推荐 `/opt` 或用户主目录。**不要放 `/tmp`。**

```bash
sudo mkdir -p /opt
sudo tar -xzf SmartRetrofit_1.7.9_ubuntu_x64_ai.tar.gz -C /opt
sudo chown -R "$USER":"$USER" /opt/SmartRetrofit
sudo chmod +x /opt/SmartRetrofit/SmartRetrofit /opt/SmartRetrofit/SmartRetrofit.sh
```

为什么改属主：程序要在同级目录写 `SmartRetrofit_Data/`。放 `/opt` 而属主是 root 时，程序会退到 `~/.local/share/SmartRetrofit`（见 [5.2](#52-存储位置三条规则)）。

### 3.2 首次启动

**必须在图形桌面里启动**，纯 SSH 终端跑不起来（Qt 需要 X11/Wayland）。

```bash
cd /opt/SmartRetrofit
./SmartRetrofit.sh
```

`SmartRetrofit.sh` 做的事：切到脚本所在目录 → 设 `QT_AUTO_SCREEN_SCALE_FACTOR=1` → `exec ./SmartRetrofit`。它保证工作目录正确，直接双击 `SmartRetrofit` 二进制可能因工作目录不对而找不到资源。

### 3.3 桌面快捷方式

```bash
cp /opt/SmartRetrofit/SmartRetrofit.desktop ~/桌面/     # 中文系统
# 或 cp 到 ~/Desktop/
chmod +x ~/桌面/SmartRetrofit.desktop
```

若双击提示「不受信任的启动器」：右键 → **允许启动**（GNOME 需要这一步）。

`SmartRetrofit.desktop` 默认 `Exec=/opt/SmartRetrofit/SmartRetrofit.sh`。装在别处要改这一行：

```bash
sed -i 's#/opt/SmartRetrofit#你的实际路径#' ~/桌面/SmartRetrofit.desktop
```

### 3.4 权限修正

从 Windows 拷过来时可能丢了可执行位：

```bash
cd /opt/SmartRetrofit
chmod +x SmartRetrofit SmartRetrofit.sh 开放防火墙端口.sh
chmod +x models/vlm/bin/llama-server
chmod 644 models/vlm/bin/lib*.so*
```

`llama-server` 没有可执行位时，AI 值班员报「后端启动失败」，日志里是 `Permission denied`。

---

## 四、首次启动向导

向导共 4 页，只有第 2 页需要动手。

| 步骤 | 页面 | 要做什么 |
|---|---|---|
| 1 | 欢迎 | 看一眼版本号，下一步 |
| 2 | 选择组件 | 勾选要补的组件；可改「保存位置」 |
| 3 | 下载 | 显示进度，可跳过 |
| 4 | 完成 | 显示存储位置等摘要 |

### 4.1 「选择组件」页

| 组件 | 建议 |
|---|---|
| AI 权重（2.9 GB） | **有就勾**；网络差就取消，之后从 Windows 拷 |
| VC++ 运行库 | Linux 下**不会出现这一项** |
| llama.cpp 运行时 | `_ai` 包里已自带，显示为已就绪 |

### 4.2 改「保存位置」

默认是 exe 同级 `SmartRetrofit_Data/`。点「更改…」可选别处，页面上会实时显示：

```
共需 2.7 GB，该盘剩余 10.9 GB
```

空间不足会标红提示换盘；目录不可写显示 `⚠ 目录 不可写，请换位置`。

改完点完成，程序会问「存储位置已更改，是否重启」，选**是**。

### 4.3 跳过向导

点左下「跳过，直接使用」。之后想再进：删标记文件后重启。

```bash
rm -f /opt/SmartRetrofit/SmartRetrofit_Data/data/config.json   # 谨慎：也会清掉配置
```

更安全的办法是「系统设置 → 关于与自检 → 补齐 AI 组件」，只补组件不动配置。

---

## 五、目录结构与配置文件

### 5.1 两个目录，别搞混

```
/opt/SmartRetrofit/                  ← 程序目录（只读为宜）
├── SmartRetrofit
├── SmartRetrofit.sh
├── _internal/                       运行时
├── models/                          随包模型
└── SmartRetrofit_Data/              ← 数据目录（可写）
    ├── data/
    │   ├── camsys.db                SQLite：事件、设备、报警记录
    │   ├── config.json              全部配置
    │   ├── snapshots/               抓图（报警帧）
    │   └── logs/
    │       ├── startup.log          启动自检记录
    │       ├── engine.log           引擎/通道/推理
    │       └── vlm-server.log       llama-server 原始输出
    └── models/
        └── vlm/                     AI 权重（放这里也认）
```

### 5.2 存储位置三条规则

`storage.json`（放程序同级）是唯一指针文件，决定数据目录在哪。查找顺序：

1. 读 `storage.json` → 用它指定的路径
2. 发现旧版痕迹（`data/config.json` 或 `data/camsys.db`）→ 沿用旧位置
3. 否则用程序同级 `SmartRetrofit_Data/`
4. 该位置不可写 → 退到 `~/.local/share/SmartRetrofit`

改位置的两个入口：

| 入口 | 路径 |
|---|---|
| 向导 | 第 2 页「保存位置」→ 更改 |
| 正常运行中 | 系统设置 → 关于与自检 → **更改存储位置** |

**改位置不会搬旧数据**，只是换了个空目录。要保留历史，自己搬：

```bash
cp -a 旧目录/data 新目录/
```

### 5.3 config.json 关键字段

程序退出时写盘。手工改建议先备份。

```bash
cp config.json config.json.bak
```

| 字段 | 含义 |
|---|---|
| `mqtt.port` | MQTT 端口，默认 1883 |
| `http.port` | 手机访问的 HTTP 端口，默认 8808 |
| `mqtt.host` / `http.host` | 对外通告的局域网 IP（二维码里的地址） |
| `mqtt.user` / `mqtt.pass` | 连接凭据，手机端要一致 |
| `models.*` | 置信度、NMS IoU、输入尺寸、推理帧率、CPU 线程 |

改完必须重启程序才生效。

---

## 六、网络配置

### 6.1 需要开放的端口

| 端口 | 协议 | 用途 | 谁来连 |
|---|---|---|---|
| **1883** | TCP | MQTT，报警推送 | 手机 App |
| **8808** | TCP | HTTP，实时画面 / 事件查询 | 手机浏览器、App |

端口被别的服务占用时改 `config.json` 里的 `mqtt.port` / `http.port`，手机端同步改。

查占用：

```bash
ss -lntp | grep -E ':1883|:8808'
```

### 6.2 查本机局域网 IP

```bash
ip route get 1.1.1.1 | awk '{print $7; exit}'
```

或

```bash
hostname -I
```

多网卡时以 `ip route get` 那条为准（它是默认路由出口）。

### 6.3 防火墙放行

**ufw**（Ubuntu 默认）：

```bash
sudo ufw allow 1883/tcp
sudo ufw allow 8808/tcp
sudo ufw status
```

**firewalld**：

```bash
sudo firewall-cmd --permanent --add-port=1883/tcp
sudo firewall-cmd --permanent --add-port=8808/tcp
sudo firewall-cmd --reload
sudo firewall-cmd --list-ports
```

**懒得敲命令**：

```bash
sudo ./开放防火墙端口.sh
```

### 6.4 放行验证

在本机：

```bash
curl -s -o /dev/null -w "HTTP %{http_code}\n" http://127.0.0.1:8808/
```

在**另一台机器**（手机最容易）：

```bash
curl -s -o /dev/null -w "HTTP %{http_code}\n" http://<服务器IP>:8808/
```

本机通、外部不通 ⇒ 100% 是防火墙或路由器隔离。

### 6.5 程序内自检

**系统设置 → 关于与自检 → 运行环境自检**，会逐项打分：

| 结果 | 含义 |
|---|---|
| 防火墙放行 ✔ | 端口可外部访问 |
| 防火墙放行 ✖ 入站端口未放行 | 点「一键放行端口」，或执行 6.3 |
| 操作系统 / 显卡 / 模型 / 存储位置 | 各自独立判定 |

Linux 下防火墙检测看 `firewalld` 是否启用；`ufw` 请用 `ufw status` 人工确认。

---

## 七、手机端连接

### 7.1 装 APK

把 `监控告警客户端.apk` 传到手机安装（QQ / 微信 / 数据线都行，需允许「未知来源」）。

要求：Android 6.0 以上，**需要相机权限**（扫码配置用）。

### 7.2 扫码配置（最快）

1. 桌面端：**系统设置** → 找二维码区域（标题为「二维码（APK 内可扫码自动配置）」）
2. 手机 App：**连接配置** 页右上角 **「扫码配置」**
3. 对准二维码，识别成功会震动一下，并自动填入：
   - 局域网 IP
   - MQTT 端口（1883）
   - HTTP 端口（8808）
   - 用户名 / 密码
4. 回到 App 点「保存并连接」

二维码载荷是一段 JSON：

```json
{"h":"192.168.1.20","p":1883,"hp":8808,"u":"admin","w":"密码","t":60,"s":1,"a":"http://192.168.1.20:8808"}
```

`h` 是程序**自己报的**局域网 IP。多网卡机器上可能报错网卡，此时用手动填写。

### 7.3 手动填写

App 的 **连接配置** 页逐项填：

| 字段 | 填什么 |
|---|---|
| 服务器地址 | 桌面端局域网 IP，如 `192.168.1.20` |
| MQTT 端口 | 1883（或 config 里改过的值） |
| HTTP 端口 | 8808 |
| 用户名 / 密码 | 与桌面端一致，默认 `admin` |

点「保存并连接」，状态变「已连接」即成功。

### 7.4 连不上对照

| 手机表现 | 原因 | 处理 |
|---|---|---|
| `Connection refused` | 端口没起或防火墙拦 | 本机 `curl 127.0.0.1:8808` 先确认服务活着 |
| `after 8000ms` 超时 | 防火墙 / 不在同一网段 | 见 6.3；确认手机和服务器同一路由器 |
| 能连但没画面 | HTTP 端口对、MQTT 端口错 | 检查两处端口是否写反 |
| 二维码扫不出 | 屏幕亮度低 / 反光 | 提高亮度，距离 15–25 cm，别贴太近 |
| 扫码后仍连不上 | 二维码里 IP 是 127.0.0.1 | 说明程序没识别到网卡，改用手动填 |

---

## 八、摄像头接入

### 8.1 三种通道

| 类型 | 地址写法 | 依赖 |
|---|---|---|
| USB 摄像头 | `0`、`1`、`2`（设备序号） | V4L2，见下 |
| 网络摄像机 | `rtsp://user:pass@IP:554/...` | 网络可达 |
| 视频文件 | 本地 `.mp4` 绝对路径 | `ffmpeg` |

### 8.2 USB 摄像头

查设备：

```bash
ls /dev/video*
v4l2-ctl --list-devices        # sudo apt install v4l-utils
```

权限：普通用户要在 `video` 组里。

```bash
sudo usermod -aG video "$USER"
# 重新登录后生效（或 newgrp video）
```

验证能出图：

```bash
sudo apt install -y ffmpeg
ffplay -f v4l2 /dev/video0
```

程序里填设备序号（`/dev/video0` → 填 `0`）。

### 8.3 RTSP

先单独验证流能解：

```bash
ffplay -rtsp_transport tcp "rtsp://user:pass@192.168.1.100:554/Streaming/Channels/101"
```

能播再填进程序。海康默认路径 `/Streaming/Channels/101`，大华 `/cam/realmonitor?channel=1&subtype=0`。

卡顿时把地址加 `-rtsp_transport tcp` 的效果在程序里由后端自动处理；仍卡就改用**子码流**（101 → 102）。

### 8.4 演示通道

没有摄像头也能先看效果：主界面有演示通道，用随包的示例视频跑通整条链路（检测 → 报警 → 推送 → 抓图）。

---

## 九、模型配置

### 9.1 三个 YOLO 模型

| 文件 | 体积 | 速度 | 精度 | 场景 |
|---|---|---|---|---|
| `yolov8n.onnx` | 12 MB | 最快 | 够用 | **随包默认**，CPU 也流畅 |
| `yolov8s.onnx` | 44 MB | 中 | 更好 | 8 核以上 |
| `yolov8m.onnx` | 100 MB | 慢 | 最好 | 有独显 |

`yolov8s/m` 不在包里（控制体积）。需要就单独拷进 `models/`。

### 9.2 推理参数

**系统设置** 里可调：

| 参数 | 默认值 | 说明 |
|---|---|---|
| 置信度 `conf` | **0.35** | 调低=更敏感但误报多，调高=漏报 |
| NMS IoU `iou` | **0.45** | 重叠框抑制阈值 |
| 输入尺寸 `imgsz` | **640** | 降到 416 明显提速，精度略降 |
| 推理帧率 `max_fps` | **5** | 每秒最多推理 5 帧，不是每帧都推 |
| CPU 线程 `threads` | **4** | CPU 推理时给到物理核数（4 核机=4，8 核可给 6–8） |

调参顺序建议：先降输入尺寸 → 再降帧率 → 最后动置信度。

### 9.3 类别过滤

「全局：模型只识别勾选的类别（省算力）」。只勾需要的类别（如 person、car），没勾的类别不参与后处理，CPU 占用直接下降。

---

## 十、AI 值班员

自然语言问答（「今天有什么异常」「刚才那辆车什么颜色」）。**不装也能用**，识别/报警/推送/手机端全部独立。

### 10.1 两个文件必须都到位

放到 `models/vlm/`（程序目录或 `SmartRetrofit_Data/models/vlm/` 都认）：

```
Qwen3VL-4B-Instruct-Q4_K_M.gguf      2.3 GB   主模型
mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf 0.42 GB  视觉投影（多模态必需）
```

少 `mmproj` 的表现：能加载、能对话，但**看不了图**，一给画面就报错。

跨平台通用，从 Windows 版的 `models\vlm\` 直接拷。

### 10.2 后端是否就绪

```bash
ls -l models/vlm/bin/llama-server
LD_LIBRARY_PATH=models/vlm/bin ldd models/vlm/bin/llama-server | grep "not found"
```

第二条**无输出**才算齐全。有输出就按提示装包（通常是 `libgomp1`、`libvulkan1`）。

### 10.3 启动与验证

进「AI 值班员」页 → 点启动 → 底部状态变「AI 服务：就绪」。

看日志：

```bash
tail -f SmartRetrofit_Data/data/logs/vlm-server.log
```

正常会看到模型加载、`server is listening on http://127.0.0.1:8080`。

### 10.4 后端起不来怎么查

程序有 3 条自动重试路径（换端口 / 绕开启动器 / 纯 CPU），全失败才报错。

| 日志特征 | 原因 |
|---|---|
| `error while loading shared libraries: libllama.so.1` | `.so` 软链丢失，重跑 `fetch_llama_linux.sh` 或重解压 |
| `libgomp.so.1: cannot open` | `sudo apt install libgomp1` |
| `unknown model architecture` | llama-server 太旧，需 b6xxx 以上 |
| `failed to load model` + 显存/内存不足 | 4B 模型 CPU 需 ≥4 GB 空闲内存 |
| 日志只有横幅、无正文 | 进程被系统 OOM killer 干掉，`dmesg \| tail` 确认 |

手动验证后端本身：

```bash
cd models/vlm/bin
LD_LIBRARY_PATH=. ./llama-server -m ../Qwen3VL-4B-Instruct-Q4_K_M.gguf \
  --mmproj ../mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf -c 4096 --port 18080
```

能起来说明包没问题，问题在程序侧；起不来按上面报错对照。

---

## 十一、调试与排错

### 11.1 从终端启动（关键习惯）

桌面图标双击时，错误信息只闪一下就没了。排错一律从终端起：

```bash
cd /opt/SmartRetrofit
./SmartRetrofit.sh 2>&1 | tee /tmp/sr-run.log
```

Qt 插件问题加环境变量看详细：

```bash
QT_DEBUG_PLUGINS=1 ./SmartRetrofit.sh 2>&1 | head -60
```

### 11.2 三个日志文件

| 文件 | 记什么 | 什么时候看 |
|---|---|---|
| `data/logs/startup.log` | 启动自检逐项结果 | 程序起不来 |
| `data/logs/engine.log` | 通道、推理、报警、推送 | 画面没出来 / 不报警 / 手机收不到 |
| `data/logs/vlm-server.log` | llama-server 原始 stdout | AI 值班员问题 |

路径都在 `SmartRetrofit_Data/data/logs/` 下（若改过存储位置则在新的位置）。

```bash
cd /opt/SmartRetrofit/SmartRetrofit_Data/data/logs
tail -n 80 engine.log
tail -f vlm-server.log
```

### 11.3 常见故障对照

**启动即退**

| 报错 | 原因 | 修法 |
|---|---|---|
| `could not load the Qt platform plugin "xcb"` | 缺 xcb 库 | 装 2.2 节全套 `libxcb-*` |
| `qt.qpa.xcb: could not connect to display` | 在纯终端跑 | 必须在图形桌面里启动 |
| `No module named ...` | `_internal` 被删/被改 | 重新解压，别动 `_internal` |
| `Permission denied` | 没有可执行位 | `chmod +x SmartRetrofit SmartRetrofit.sh` |
| 段错误且无输出 | 内存不足 | 查 `dmesg \| tail`，加内存或关 VLM |

**界面问题**

| 现象 | 原因 | 修法 |
|---|---|---|
| 中文全是方框 | 缺中文字体 | `sudo apt install fonts-noto-cjk` 后重启程序 |
| 界面模糊/过大 | 缩放 | 设 `QT_AUTO_SCREEN_SCALE_FACTOR=1`（`.sh` 已设）；HiDPI 试 `QT_SCALE_FACTOR=1.5` |
| 窗口全黑 | OpenGL | `sudo apt install libgl1 libegl1`；虚拟机需启用 3D 加速 |

**功能问题**

| 现象 | 原因 | 修法 |
|---|---|---|
| 无画面 | 通道地址错 / 设备序号错 | `ffplay` 单独验证源 |
| USB 相机打不开 | 不在 video 组 | `usermod -aG video $USER` 后重新登录 |
| 不报警 | 置信度过高 / 类别没勾 | 降置信度，检查类别过滤 |
| 没声音 | 无 paplay/aplay | 装 `pulseaudio-utils` 或 `alsa-utils` |
| 手机收不到 | 端口/防火墙 | 见 6.3、7.4 |
| 抓图不生成 | 存储目录不可写 | 检查 `SmartRetrofit_Data` 属主 |
| 录像导出失败 | 缺 ffmpeg | `sudo apt install ffmpeg` |

### 11.4 崩溃取栈

```bash
sudo apt install -y gdb
gdb --args ./SmartRetrofit
# (gdb) run
# 崩溃后 (gdb) bt
```

### 11.5 完全重置（配置丢失，数据保留）

```bash
cd /opt/SmartRetrofit/SmartRetrofit_Data/data
mv config.json config.json.bak
# 重启程序，会重新走向导
```

全清（**连事件库一起删**）：

```bash
mv /opt/SmartRetrofit/SmartRetrofit_Data /opt/SmartRetrofit/SmartRetrofit_Data.bak
```

---

## 十二、性能调优

### 12.1 先量后调

```bash
top -b -n1 | head -15
nvidia-smi                       # 有独显时
```

看是 CPU 打满、内存吃紧，还是 GPU 闲着。

### 12.2 显卡加速

`onnxruntime-gpu`（CUDA）由打包时的 wheel 决定。当前 CI 产物是 **CPU 版 onnxruntime**。

判断：

```bash
./SmartRetrofit.sh 2>&1 | grep -i "provider"
```

只有 `CPUExecutionProvider` 就是 CPU 版。要 CUDA：

```bash
pip install onnxruntime-gpu        # 需要与 CUDA/cuDNN 版本匹配
```

或在本机构建时换 `requirements-linux.txt` 里的 onnxruntime 版本重打包。

### 12.3 无独显时的三档降级

| 措施 | 效果 | 代价 |
|---|---|---|
| 输入尺寸 640 → 416 | 速度 +40% | 小目标漏检增加 |
| 推理帧率减半 | CPU 占用减半 | 报警延迟 1–2 秒 |
| 类别只勾必要项 | 后处理省 10–20% | 无 |

### 12.4 VLM 内存控制

4B 模型 CPU 推理约占 3.5 GB。8 GB 机器上与 YOLO 同跑会紧张：

- 降低 `-c` 上下文（程序默认值，必要时手工改 `vlm.py` 的 `-c 4096` → `2048`）
- 不用 AI 值班员时在界面里点停止，内存立刻释放

---

## 十三、开机自启

### 13.1 图形会话自启（推荐）

```bash
mkdir -p ~/.config/autostart
cp /opt/SmartRetrofit/SmartRetrofit.desktop ~/.config/autostart/
```

登录桌面后自动启动，不需要 root。

### 13.2 systemd 用户服务

```bash
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/smartretrofit.service <<'EOF'
[Unit]
Description=SmartRetrofit
After=graphical-session.target

[Service]
Type=simple
WorkingDirectory=/opt/SmartRetrofit
Environment=DISPLAY=:0
Environment=QT_AUTO_SCREEN_SCALE_FACTOR=1
ExecStart=/opt/SmartRetrofit/SmartRetrofit.sh
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now smartretrofit.service
systemctl --user status smartretrofit.service
```

日志：`journalctl --user -u smartretrofit -f`

注意：`DISPLAY=:0` 只对第一个本地会话有效。无人值守机器建议在 BIOS 里设自动登录。

---

## 十四、升级与卸载

### 14.1 升级（保留数据）

```bash
# 1 备份数据
cp -a /opt/SmartRetrofit/SmartRetrofit_Data ~/sr-data-backup

# 2 解压新版本到临时目录
tar -xzf SmartRetrofit_1.7.6_ubuntu_x64_ai.tar.gz -C /tmp

# 3 替换程序文件，保留数据目录和权重
cd /opt/SmartRetrofit
mv models/vlm/*.gguf /tmp/gguf-bak/ 2>/dev/null
rm -rf _internal SmartRetrofit SmartRetrofit.sh models
cp -a /tmp/SmartRetrofit/{_internal,SmartRetrofit,SmartRetrofit.sh,models} .
mv /tmp/gguf-bak/*.gguf models/vlm/ 2>/dev/null
chmod +x SmartRetrofit SmartRetrofit.sh
```

关键：**别删 `SmartRetrofit_Data/`**，配置和事件库都在里面。

### 14.2 卸载

```bash
systemctl --user disable --now smartretrofit.service 2>/dev/null
rm -f ~/.config/systemd/user/smartretrofit.service ~/.config/autostart/SmartRetrofit.desktop
rm -rf /opt/SmartRetrofit
```

数据若在别处，单独删。

---

## 附录 A 路径速查

| 内容 | 路径 |
|---|---|
| 程序 | `/opt/SmartRetrofit/SmartRetrofit` |
| 启动脚本 | `/opt/SmartRetrofit/SmartRetrofit.sh` |
| 存储指针 | `/opt/SmartRetrofit/storage.json` |
| 配置 | `SmartRetrofit_Data/data/config.json` |
| 事件库 | `SmartRetrofit_Data/data/camsys.db` |
| 抓图 | `SmartRetrofit_Data/data/snapshots/` |
| 启动日志 | `SmartRetrofit_Data/data/logs/startup.log` |
| 引擎日志 | `SmartRetrofit_Data/data/logs/engine.log` |
| VLM 日志 | `SmartRetrofit_Data/data/logs/vlm-server.log` |
| VLM 权重 | `models/vlm/*.gguf` |
| llama.cpp | `models/vlm/bin/llama-server` |
| YOLO | `models/yolov8n.onnx` |

## 附录 B 端口速查

| 端口 | 协议 | 用途 | 需要放行 |
|---|---|---|---|
| 1883 | TCP | MQTT 报警推送 | ✅ |
| 8808 | TCP | HTTP 画面/事件 | ✅ |
| 8080+ | TCP | llama-server 内部（仅本机） | ❌ |

## 附录 C 命令速查

```bash
# 启动 / 看错误
cd /opt/SmartRetrofit && ./SmartRetrofit.sh 2>&1 | tee /tmp/sr-run.log

# 依赖自检
ldconfig -p | grep -c libxcb

# 端口的占用与监听
ss -lntp | grep -E ':1883|:8808'

# 本机 IP
ip route get 1.1.1.1 | awk '{print $7; exit}'

# 放行端口
sudo ./开放防火墙端口.sh

# 本机连通性
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8808/

# 看日志
tail -f SmartRetrofit_Data/data/logs/engine.log

# VLM 后端自测
cd models/vlm/bin && LD_LIBRARY_PATH=. ./llama-server --version

# 摄像头列表
v4l2-ctl --list-devices

# 内存与负载
free -h; top -b -n1 | head -12
```

---

**出厂前自检 6 项**

1. `./SmartRetrofit.sh` 能出主界面，中文不是方框
2. 实时监控有画面，检测框正常
3. 系统设置 → 运行环境自检，防火墙两项全绿
4. 手机 App 扫码 → 保存并连接 → 显示「已连接」
5. 触发一次报警，手机收到推送，snapshots 目录有图
6. AI 值班员页显示「AI 服务：就绪」（未装权重可跳过）
