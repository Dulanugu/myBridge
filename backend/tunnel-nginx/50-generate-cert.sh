#!/bin/sh
# 首次启动时生成自签证书；已有就不动。
# 公网证书必须绑定域名，这里只是让隧道里跑的是 TLS（Sakura 只放行加密流量）。
set -e

CERT_DIR=/etc/nginx/certs
CN="${TLS_CN:-bridge.local}"

if [ ! -f "$CERT_DIR/server.crt" ]; then
    echo "[tls] 没有证书，生成自签证书（CN=$CN，10 年）"
    mkdir -p "$CERT_DIR"
    openssl req -x509 -nodes -newkey rsa:2048 -days 3650 \
        -keyout "$CERT_DIR/server.key" \
        -out "$CERT_DIR/server.crt" \
        -subj "/CN=$CN" \
        -addext "subjectAltName=DNS:$CN,DNS:localhost,IP:127.0.0.1"
    chmod 600 "$CERT_DIR/server.key"
    echo "[tls] 完成：$CERT_DIR/server.crt"
else
    echo "[tls] 已有证书，沿用"
fi
