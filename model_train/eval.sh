#!/usr/bin/env bash
# 同一提示词、同一 seed，分别用底模和 LoRA 出片，给评委看微调前后对比。
# 用法：bash eval.sh    （先跑完 build_dataset.py，dataset_eval/ 里有留出片段字幕）
set -euo pipefail

LTX=${LTX_BIN:-ltx-video}
LORA=${LORA:-runs/zjlv-v1/lora-final.safetensors}
TRIGGER=${TRIGGER:-ZJLV}
EVAL=${EVAL:-dataset_eval}
OUT=${OUT:-eval}

mkdir -p "$OUT"
while IFS= read -r caption_file; do
  name=$(basename "$caption_file" .txt)
  prompt=$(tr '\n' ' ' < "$caption_file")
  for mode in base lora; do
    extra=()
    [[ "$mode" == "lora" ]] && extra=(--lora "$LORA" --lora-scale 1.0)
    "$LTX" generate "$TRIGGER $prompt" -w 512 -h 896 -f 121 --seed 42 \
      --model dev --transformer-quant bf16 "${extra[@]}" -o "$OUT/${name}_${mode}.mp4"
  done
done < <(find "$EVAL" -maxdepth 1 -name '*.txt' | sort)

echo "对比片在 $OUT/：<name>_base.mp4 vs <name>_lora.mp4"
