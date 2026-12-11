#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 1 || ! -d "$1" ]]; then
  echo "用法：bash $0 <含 11 个必需预训练权重的目录>" >&2
  exit 2
fi

training_dir="$(cd "$(dirname "$0")" && pwd)"
weights_dir="$(cd "$1" && pwd)"
required=(rf-detr-large-2026.pth rf-detr-xxlarge.pth yolo26x.pt yolo11x-cls.pt
          yolo26n-cls.pt yolo26x-cls.pt yolo11{n,s,m,l,x}-pose.pt)
for weight in "${required[@]}"; do
  if [[ ! -f "$weights_dir/$weight" || ! -r "$weights_dir/$weight" || ! -s "$weights_dir/$weight" ]]; then
    echo "必需权重缺失、不可读或为空：$weights_dir/$weight" >&2
    exit 2
  fi
done
awk '$2 ~ /^yolo11[nsmlx]-pose\.pt$/ {print $1 "  " $2; count++} END {if (count != 5) exit 1}' "$training_dir/weight-sources.txt" |
  (cd "$weights_dir" && sha256sum --check --strict -)
compat_dir="$(cd "$training_dir/../../backend/backend/services" && pwd)"
docker build --build-context "weights=$weights_dir" --build-context "training_compat=$compat_dir" -f "$training_dir/Dockerfile" \
  -t aisfh5.com:9091/ai/jashan_train:unified "$training_dir"
