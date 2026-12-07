#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 1 || ! -d "$1" ]]; then
  echo "用法：bash $0 <含六个预训练权重的目录>" >&2
  exit 2
fi

training_dir="$(cd "$(dirname "$0")" && pwd)"
weights_dir="$(cd "$1" && pwd)"
compat_dir="$(cd "$training_dir/../../backend/backend/services" && pwd)"
docker build --build-context "weights=$weights_dir" --build-context "training_compat=$compat_dir" -f "$training_dir/Dockerfile" \
  -t aisfh5.com:9091/ai/jashan_train:yolo-rfdetr-cls "$training_dir"
