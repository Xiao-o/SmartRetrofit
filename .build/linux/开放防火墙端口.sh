#!/usr/bin/env bash
# 放行手机端需要的入站端口：MQTT 1883 + 视频服务 8808~8817
# 用法： ./开放防火墙端口.sh          （Ubuntu 默认用 ufw，会要求输密码）
#        ./开放防火墙端口.sh 1883 8808
set -euo pipefail

if [ "$#" -gt 0 ]; then
  PORTS="$*"
else
  PORTS="1883"
  for p in $(seq 8808 8817); do PORTS="$PORTS $p"; done
fi

echo "=============================================="
echo " 放行入站 TCP 端口：$PORTS"
echo "=============================================="

if ! command -v ufw >/dev/null 2>&1; then
  echo "没有装 ufw。若使用 firewalld，请执行："
  for p in $PORTS; do echo "   sudo firewall-cmd --permanent --add-port=$p/tcp"; done
  echo "   sudo firewall-cmd --reload"
  echo ""
  echo "若系统根本没开防火墙（Ubuntu 桌面版默认 ufw 未启用），则无需任何操作。"
  exit 0
fi

if ufw status | grep -qi "inactive"; then
  echo "ufw 当前未启用 → 本机不拦入站，无需放行。"
  echo "（如果手机仍连不上，请检查路由/AP 隔离，或本机是否在另一个网段）"
  exit 0
fi

for p in $PORTS; do
  echo "→ 放行 $p/tcp"
  sudo ufw allow "$p/tcp" >/dev/null
done

echo ""
echo "✓ 完成。当前规则："
sudo ufw status numbered | tail -n 20
