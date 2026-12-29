#!/usr/bin/env bash
set -euo pipefail
umask 022
target=/opt/pysufler-tinyasr-39021c5
unit=pysufler-tinyasr.service
port=8018
test "$(id -u)" -eq 0
test ! -e "$target"
test ! -e "/etc/systemd/system/$unit"
if ss -H -ltn "sport = :$port" | grep -q .; then echo PORT_IN_USE; exit 1; fi
command -v ffmpeg
command -v cc
mkdir -m 755 "$target"
cd "$target"
tar -xf -
sha256sum --check <<'HASHES'
5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53  en-ru-uk.tzf.gz
4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13  silero_vad.onnx.gz
HASHES
gzip -dc en-ru-uk.tzf.gz > en-ru-uk.tzf
gzip -dc silero_vad.onnx.gz > silero_vad.onnx
cargo_bin="$(command -v cargo || true)"
if [[ -z "$cargo_bin" ]] || ! "$cargo_bin" --version | grep -Eq 'cargo 1\.(8[5-9]|9[0-9])\.'; then
    export CARGO_HOME="$target/rust-cargo" RUSTUP_HOME="$target/rust-toolchains"
    curl -fsSL --max-time 120 https://sh.rustup.rs | sh -s -- -y --profile minimal --default-toolchain 1.95.0 --no-modify-path
    cargo_bin="$CARGO_HOME/bin/cargo"
fi
"$cargo_bin" build --manifest-path upstream/Cargo.toml --release --offline --locked --features c-api
install -m 644 upstream/target/release/libtinyasr.so libtinyasr.so
ffmpeg_path="$(command -v ffmpeg)"
cat > "/etc/systemd/system/$unit" <<UNIT
[Unit]
Description=PySufler optional TinyASR CPU
After=network.target

[Service]
Type=simple
DynamicUser=yes
NoNewPrivileges=yes
PrivateDevices=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
WorkingDirectory=$target
ExecStart=/usr/bin/python3 $target/server.py --library $target/libtinyasr.so --model $target/en-ru-uk.tzf --vad $target/silero_vad.onnx --port $port --threads 2 --ffmpeg $ffmpeg_path
MemoryMax=768M
CPUQuota=150%
TasksMax=32
Nice=10
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl start "$unit"
for i in {1..20}; do
    if curl -fsS "http://127.0.0.1:$port/health"; then break; fi
    sleep 1
done
curl -fsS "http://127.0.0.1:$port/v1/models"
curl -fsS --max-time 90 -F model=tinyasr-en-ru-uk -F language=ru -F response_format=verbose_json \
    -F file=@stt-probe.wav "http://127.0.0.1:$port/v1/audio/transcriptions" |
    python3 -c 'import json,sys; p=json.load(sys.stdin); assert p["text"] and p["words"]; print("SMOKE_OK", len(p["words"]))'
systemctl enable "$unit"
systemctl is-active "$unit"
systemctl is-enabled "$unit"
