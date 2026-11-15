#!/usr/bin/env bash
# 在 Mac Studio (M3 Ultra 512GB) 上训练 TravelGen 的 ZJLV 风格 LoRA。
# 用法（在 ~/travelgen_train 下）：
#   bash train.sh --smoke     # 20 步冒烟，验证命令行/权重/显存
#   bash train.sh             # 正式训练，默认 1000 步
#   STEPS=600 bash train.sh   # 少步数试一版
set -euo pipefail

LTX=${LTX_BIN:-ltx-video}
DATASET=${DATASET:-dataset}
TRIGGER=${TRIGGER:-ZJLV}
mkdir -p runs

if [[ "${1:-}" == "--smoke" ]]; then
  "$LTX" train "$DATASET" -o runs/smoke \
    --model dev --rank 8 --steps 20 --save-every 10 \
    -w 256 -h 256 -f 9 --transformer-quant qint8 --lora-blocks 4 \
    --trigger-word "$TRIGGER"
  exit 0
fi

# bf16 底模在 512GB 上放得下，比 qint8 快且质量好；若显存紧张改 qint8 或加 --lora-blocks 32。
# 512×512 是长边预算：9:16 的片段会被等比缩到 288×512，不会拉伸。
# 小规模试训：W=256 H=256 FRAMES=9 STEPS=200 RANK=16 OUT=runs/zjlv-test
"$LTX" train "$DATASET" -o "${OUT:-runs/zjlv-v1}" \
  --model dev --rank "${RANK:-32}" --alpha "${RANK:-32}" --lr "${LR:-2e-4}" \
  --steps "${STEPS:-1000}" --save-every "${SAVE_EVERY:-100}" \
  -w "${W:-512}" -h "${H:-512}" -f "${FRAMES:-121}" \
  --transformer-quant "${QUANT:-bf16}" --lora-blocks "${BLOCKS:-0}" \
  --trigger-word "$TRIGGER" \
  --grad-accum 1 --max-grad-norm 1.0 --warmup-steps 100 --lr-schedule cosine \
  --beacon 2>&1 | tee "runs/train-$(date +%m%d-%H%M).log"
