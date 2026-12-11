SmartRetrofit v1.7.5  Ubuntu 64 位 构建输入包
================================================

这个包是「构建输入」，不是可直接运行的程序。
跑一次构建才会产出真正能部署的
  dist/SmartRetrofit_1.7.5_ubuntu_x64_ai.tar.gz

两条路，任选其一：
  A. 有 Ubuntu 机器        → 看第二节，三条命令
  B. 没有，但有 GitHub 账号 → 看第六节，云端构建，不用装环境


一、系统要求
------------------------------------------------
Ubuntu 20.04 / 22.04 / 24.04，x86_64，内存 4 GB 以上
磁盘：本包 30 MB + 构建产物约 1.2 GB + VLM 权重 2.9 GB（可选）


二、三条命令出包
------------------------------------------------
tar -xzf SmartRetrofit_1.7.5_ubuntu_build_src.tar.gz
cd SmartRetrofit_src

# 1) 系统库（Qt 在 Linux 上必需，缺了会报 could not load the Qt platform plugin "xcb"）
sudo apt update
sudo apt install -y python3 python3-venv python3-pip build-essential \
    libxcb-cursor0 libxkbcommon-x11-0 libxcb-icccm4 libxcb-image0 \
    libxcb-keysyms1 libxcb-randr0 libxcb-render-util0 libxcb-shape0 \
    libxcb-xinerama0 libxcb-xkb1 libgl1 libegl1 \
    libglib2.0-0 libdbus-1-3 libfontconfig1 ffmpeg

# 2) 打包（会自动装 Python 依赖、拉 Linux 版 llama.cpp、跑 8 秒冒烟自检）
bash .build/build_linux.sh

产物：
  dist_linux/SmartRetrofit/                            运行目录，直接可跑
  dist/SmartRetrofit_1.7.5_ubuntu_x64_ai.tar.gz        分发用压缩包


三、AI 值班员（VLM）权重
------------------------------------------------
包里不含 Qwen3VL 的 gguf（2.9 GB，压缩收益接近 0）。
需要 AI 值班员时，从 Windows 机器把这两个文件拷到
  models/vlm/
即可，Ubuntu 版和 Windows 版共用同一份权重：

  Qwen3VL-4B-Instruct-Q4_K_M.gguf      2.4 GB
  mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf  433 MB

不拷也能用：识别、报警、手机推送全部正常，只是「AI 值班员」不可用。
也可在程序里「系统设置 → AI 大脑 → 补齐 AI 组件」由向导下载。

注意：models/vlm/bin/ 里不要拷 Windows 的 .exe，构建脚本会自己拉
Linux 版 llama-server 与 libggml*.so。


四、目标机器怎么部署
------------------------------------------------
把生成 tar.gz 拷过去：

  tar -xzf SmartRetrofit_1.7.5_ubuntu_x64_ai.tar.gz
  cd SmartRetrofit
  ./SmartRetrofit.sh

目标机同样需要第二节那批 apt 库。首次启动会出向导，
选工作目录、选模型、填摄像头。

带桌面图标的安装（可选，装到 /opt）：
  sudo cp -r SmartRetrofit /opt/
  sudo cp /opt/SmartRetrofit/SmartRetrofit.desktop /usr/share/applications/
  sudo chmod +x /usr/share/applications/SmartRetrofit.desktop


五、常见问题
------------------------------------------------
Q: 报 "could not load the Qt platform plugin xcb"
A: 缺 libxcb-* 库，照第二节 apt install 一遍。构建脚本也会提示缺哪个。

Q: 没有图形界面（纯 SSH 服务器）
A: 本程序是桌面 Qt 程序，需要 X11 或 Wayland。远程用
   ssh -X 转发，或装 xfce4 后 xrdp 登录。

Q: 手机连不上
A: 关掉 ufw 或放行端口：sudo ./开放防火墙端口.sh
   （Ubuntu 默认不自带 ufw 规则，多数情况是本机没开端口）

Q: 显卡加速
A: NVIDIA 装闭源驱动 + CUDA，onnxruntime-gpu 会自动用 CUDAExecutionProvider。
   检验：程序内「系统设置 → 运行环境自检」看 acceleration 一行。

Q: 构建脚本最后 exit 2
A: 表示 offscreen 冒烟启动即退出，日志就在上面几行。常见是缺 Qt xcb 库，
   或磁盘空间不足（需 3 GB 以上空余）。


六、没有 Ubuntu 机器？用 GitHub 云端构建
------------------------------------------------
包里已带 .github/workflows/build-ubuntu.yml，推上去点一下就行，
本机什么都不用装。

1. 在 GitHub 新建一个空仓库（Private 也可以，Actions 免费额度够用）

2. 把本包解压后推上去：
     cd SmartRetrofit_src
     git init && git add -A && git commit -m "v1.7.5"
     git branch -M main
     git remote add origin https://github.com/<你的账号>/<仓库名>.git
     git push -u origin main

   注意：models/vlm 的 gguf 已被 .gitignore 排除，不会上传。
   如果 git 提示文件超 100 MB，说明 .gitignore 没生效，检查它是否在根目录。

3. 打开仓库 → Actions → 左侧 build-ubuntu-x64 → Run workflow
   约 6~10 分钟跑完。

4. 在运行详情页底部 Artifacts 下载 SmartRetrofit-ubuntu-x64，
   里面就是 SmartRetrofit_1.7.5_ubuntu_x64_ai.tar.gz。

云端构建的限制：
  · runner 是 Ubuntu 22.04，产物要求目标机 glibc ≥ 2.35
    （Ubuntu 22.04 / 24.04 / Debian 12 都可以；20.04 需把
     runs-on 改成 ubuntu-20.04 重跑）
  · AI 后端只有 CPU 版（fetch_llama_linux.sh cpu）。
    要用独显，在本机 Ubuntu 上跑 `bash .build/fetch_llama_linux.sh vulkan`
    再重新打包
  · 云端产物同样不含 2.9 GB gguf，按第三节单独拷

