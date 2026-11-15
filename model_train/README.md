# LTX-2 微调实验：TravelGen 浙江文旅风格 LoRA

> 目标：在 Mac Studio（M3 Ultra / 512GB）上对 LTX-2.3 做 LoRA 微调，产出一版“浙江文旅竖屏短视频”风格适配器，并作为比赛材料留下**数据 → 训练 → 评估 → 接入**的完整证据链。
>
> **第一次接触，先看 [QUICKSTART.md](QUICKSTART.md)**：不碰项目，只跑通“生成一条 → 训 8 段 → 前后对比”。这份 README 是正式方案和比赛材料清单。

## 0. 结论先行

| 项 | 结论 |
|---|---|
| 训练方案 | QLoRA / LoRA（仓库原生 `ltx-video train`，Beta，已验证可跑） |
| 基座 | LTX-2.3 **dev**（22B 视频 Transformer + Gemma-3-12B 文本编码器） |
| 本机优势 | 512GB 统一内存 → 底模可用 **bf16**、全部 48 层可训、512×512×121 帧，不必用 int4 换显存 |
| 数据 | 复用 TravelGen 已有 44 段 Seedance 成片及其分镜提示词（脚本自动抽） |
| 接入 | Mac 上跑一个**方舟协议兼容**的生成服务，后端只改 `experiments/config.json`，**零代码改动** |
| 主要缺口 | 训练只有 `video + caption`，LoRA 学不到“参考图/音色遵循”；旁白音色仍依赖云端 Seedance |

## 1. 这个开源模型是什么

[VincentGourbin/ltx-video-swift-mlx](https://github.com/VincentGourbin/ltx-video-swift-mlx) 是 Lightricks LTX-2 视频模型的 **Swift + MLX 原生移植**，纯本地跑在 Apple Silicon 上。

- **架构**：22B DiT Transformer + Gemma-3-12B 文本编码器；两阶段蒸馏管线（Stage 1 半分辨率 8 步 → 空间上采样 → Stage 2 全分辨率 3 步细化 → VAE 解码）。
- **输出**：24fps MP4；帧数必须 `8n+1`（9、17、…、121=5s、241=10s、481=20s）；宽高必须是 64 的倍数。
- **训练**：`ltx-video train`，LoRA/QLoRA，数据集就是一对一对的 `xxx.mp4 + xxx.txt`。支持 rank、alpha、lr、grad-accum、warmup、cosine、`--lora-blocks N`（只训最后 N 层，省显存）、`--trigger-word`。训练时自动生成 `learning_curve.svg`。
- **官方验证过的规模**：69 个片段、1500 步，在 M3 Max 96GB 上跑了 4h45，峰值 61GB。我们 512GB + 更强的 GPU，余量很大。
- **官方内存预设**（都是 int4 底模）：compact 32GB / balanced 64GB / quality 96GB / max 192GB+。我们不用预设，直接给显式参数，用 bf16。
- **推理 LoRA**：`ltx-video generate ... --lora xxx.safetensors --lora-scale 1.0`（2.3 的 LoRA 在 2.5 上也能融合）。

> LTX-2.5（~70GB）是 gated 仓库，且训练 CLI 只接受 `dev` / `distilled`（2.3）。**微调用 2.3，推理可以先在 2.3 上验收，再试 2.5。**

## 2. 把代码、权重、数据放到 Mac 上

### 2.1 连上 Mac

你现在的连接方式已经可用：

```bash
ssh -p 2202 macsuper@100.64.110.46
```

建议配一次公钥，后面 `scp` 不用反复输密码：

```bash
# Windows Git Bash
ssh-keygen -t ed25519          # 一路回车，已有 key 可跳过
ssh-copy-id -p 2202 macsuper@100.64.110.46
# 若 Windows 没有 ssh-copy-id：
# type ~/.ssh/id_ed25519.pub | ssh -p 2202 macsuper@100.64.110.46 \
#   "mkdir -p ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys"
```

### 2.2 在 Mac 上先验环境

```bash
sw_vers                 # 必须 macOS 26.3+（Tahoe）
xcodebuild -version     # 必须 Xcode 26+
xcrun metal --version   # 缺了就 sudo xcodebuild -downloadComponent MetalToolchain
```

`sw_vers` 低于 26.3 就先升级系统——这个移植用了新版 Metal/MLX API，低版本直接跑不起来。

### 2.3 安装（二选一）

**方案 A（推荐，最快）：下载预编译 CLI**

到 <https://github.com/VincentGourbin/ltx-video-swift-mlx/releases> 拿最新的 macOS arm64 包，解压后确认 `ltx-video` 和 `mlx-swift_Cmlx.bundle` 在**同一目录**：

```bash
mkdir -p ~/ltx && cd ~/ltx
# 用浏览器下载 release zip 后 scp 上来，或直接在 Mac 上 curl 下载地址
unzip ltx-video-*.zip
./ltx-video info
./ltx-video train --help      # 确认训练子命令存在
```

**方案 B：源码构建**

```bash
git clone https://github.com/VincentGourbin/ltx-video-swift-mlx.git
cd ltx-video-swift-mlx
xcodebuild -scheme ltx-video -configuration Release -derivedDataPath .xcodebuild \
  -destination 'platform=macOS' -skipPackagePluginValidation -skipMacroValidation build
.xcodebuild/Build/Products/Release/ltx-video info
```

必须用 `xcodebuild`，`swift build` 出来的二进制会报 `metallib not found`。想全局调用：

```bash
echo 'export PATH="$HOME/ltx-video-swift-mlx/.xcodebuild/Build/Products/Release:$PATH"' >> ~/.zshrc
```

### 2.4 模型权重：在 Mac 上直接下，不要从 Windows 传

权重是首次 `generate` / `train` 时自动下载的：

- LTX-2.3：约 30GB，开放仓库（`Lightricks/LTX-2.3`）+ 文本编码器 `mlx-community/gemma-3-12b-it-qat-4bit`。
- 2.5：约 70GB，gated，需要先接受 license 并提供 `HF_TOKEN`。

Mac 如果连不上 huggingface.co，先确认：

```bash
curl -I https://huggingface.co          # 通了再训练
export HTTPS_PROXY=http://<你的代理>:<端口>   # 不通就挂代理再跑
```

> 为什么不从 Windows 上传？30–70GB 走 SSH 又慢又容易断；Mac 直接下载还能复用 HF 缓存。真正需要从 Windows 传的是**数据集**（几十 MB）。

### 2.5 传本目录的代码和数据集

在 Windows 上先生成数据集（见 §4），再传：

```bash
cd /d/code/TravelGen-main
scp -P 2202 -r model_train/build_dataset.py model_train/serve.py \
    model_train/train.sh model_train/eval.sh macsuper@100.64.110.46:~/travelgen_train/
scp -P 2202 -r model_train/dataset model_train/dataset_eval \
    macsuper@100.64.110.46:~/travelgen_train/
```

Mac 上的目录布局：

```
~/travelgen_train/
├── dataset/            # 训练集  <id>.mp4 + <id>.txt
├── dataset_eval/       # 留出集
├── build_dataset.py serve.py train.sh eval.sh
├── runs/               # 训练产物（lora-final.safetensors / checkpoint / learning_curve.svg）
├── outputs/            # 服务生成的视频（后端从这里下载）
└── eval/               # base vs lora 对比片
```

## 3. 微调方案设计

### 3.1 先看 TravelGen 的视频链路

后端当前链路（[backend/pipeline/pipeline.py](backend/pipeline/pipeline.py)）：

```
规划 outline → 文案 → 分镜 shots（每镜头自带 prompt）
      → visual_rag 绑定参考图并编译片段 prompt
      → ark_client 逐 Segment 调 Seedance（带参考图 + 音色参考，generate_audio）
      → 下载 + 归一化（normalized_av.mp4 + native_audio.wav，音频质检）
      → composer 拼接 / BGM 混音
```

微调就是把中间那一步的**视频生成器**换成本地 LTX-2 + LoRA。它不是孤立实验：训练数据正是过去这些 Seedance 成片及其分镜 prompt，属于“用生产数据蒸馏一个本地风格模型”。

### 3.2 这次微调能学到什么、学不到什么

**能学到（和训练数据直接相关）**

- 浙江文旅的视觉风格：西湖/园林/古建/荷花的取景、青绿与暖金的调色倾向、写实质感。
- 竖屏 9:16 构图与运镜习惯（训练片段本身就是竖屏，等比缩放不拉伸）。
- 固定触发词 → 风格的稳定绑定。

**学不到（必须诚实写进报告）**

- **参考图遵循**：训练样本只有 `video + caption`，没有“首帧图 + 视频”配对，LoRA 不会提升 I2V 对参考图的保真度。
- **音色/旁白**：LTX-2 不能以参考音色为条件。接入后旁白音色仍要云端 Seedance，或接 LipDub/后配音。
- 文字/地标精确还原：生成模型通病，靠知识库与参考图约束，不靠 LoRA。

因此定位是：**风格一致性与本地可控生成**，而不是替换 Seedance 的全部能力。比赛答辩时这条边界主动讲清楚，比夸大更可信。

### 3.3 数据

来源（[build_dataset.py](model_train/build_dataset.py) 自动扫描，DB 优先）：

1. `experiments/results/05_pipeline/projects/*.json` + MySQL 项目表里的 Segment 成片；
2. 旧契约成片 `assets/videos/vt_*.mp4`，按 video_task → project → shot 找回提示词。

实测可抽 **44 段 / 68 个项目（40 训练 + 4 留出）**，全部有 `normalized_av.mp4` 和分镜 prompt。

清洗规则：

- 字幕 = `segment.shot_ids` 对应 `shot.prompt` 拼接（用分镜原始 prompt，不用发给 Seedance 的编译版，避免“严格保持参考图…”这类对训练无意义的指令）。
- **语言要和推理一致**：TravelGen 线上提示词是中文，所以默认保留中文 caption。`--rewrite` 可改写成 ≤60 词英文（Gemma-3 是文本编码器，英文通常更稳），但那会引入“训练英文 / 推理中文”的分布差。先在 Mac 上用中文 prompt 跑一条底模（见 §4 探测步骤）：中文出片正常就用中文数据集；明显不听提示再考虑 `--rewrite` 并在接入层加翻译。
- 每片裁到前 6 秒（≥121 帧），避免训练时长度策略不确定；裁切用 imageio-ffmpeg，无 ffmpeg 时回退原片并告警。
- 固定 seed 留出 4 段，只用于评估，不参与训练。

产出 `model_train/dataset_report.json`：每段的 id、来源路径、字幕——这就是“数据例证”。

### 3.4 超参

| 参数 | 值 | 理由 |
|---|---|---|
| base | `dev` | 官方推荐质量更好；LoRA 训练在 dev 上，推理也必须 dev |
| rank / alpha | 32 / 32 | 数据只有 40 段，rank 16–32 足够，再大会过拟合 |
| lr | 2e-4，cosine，warmup 100 | 官方默认，已验证 |
| steps | 1000 | 40 段约 25 epoch，接近官方 69 段/1500 步的配比 |
| 分辨率 | 512×512 预算，f=121 | 9:16 自动缩成 288×512；官方在 96GB 上验证过的档位 |
| 底模精度 | bf16 | 512GB 放得下；bf16 比 qint8 快、质量好 |
| lora-blocks | 0（全部 48 层） | 显存充足；若 OOM 改 32 或 16（只训后段，官方说风格够用） |
| trigger | `ZJLV` | 训练自动前置到 caption，推理时手动前置 |

> 不确定项：`-f 121` 对更长/更短片段的取帧策略，README 未写死。所以数据集统一裁到 6s（≥121 帧），两种情况都成立。

### 3.5 三阶段执行（别一上来就跑 1000 步）

1. **冒烟**（10 分钟）：`bash train.sh --smoke`，20 步 256×256 f9，确认权重加载、loss 下降、显存正常。
2. **试跑**（约 30–60 分钟）：`STEPS=200 bash train.sh`，看 `learning_curve.svg` 是否平滑、出片是否已有风格倾向。
3. **正式**：`STEPS=1000 bash train.sh`，`--save-every 100` 留 checkpoint，最后按评估挑版本（不一定 final 最好）。

M3 Ultra 预计比官方的 M3 Max 快 ~2 倍，正式训练大致 1.5–3 小时；以实际日志为准，把耗时写进实验记录。

### 3.6 产物

- `runs/zjlv-v1/lora-final.safetensors`：最终 LoRA（提交物）。
- `runs/zjlv-v1/checkpoint-stepN.safetensors`：中间版本，用于选优。
- `runs/zjlv-v1/learning_curve.svg`：训练曲线（截图进答辩 PPT）。
- `runs/train-*.log`：完整训练日志。

## 4. 执行命令（按顺序）

**Windows：生成数据集**

```bash
cd /d/code/TravelGen-main
.venv/Scripts/python model_train/build_dataset.py --db --holdout 4
# 只统计、不落盘：加 --dry-run
# 想试英文 caption：追加 --rewrite（会用 config.json 里的 kimi provider）
```

**传到 Mac 并训练**

```bash
scp -P 2202 -r model_train/dataset model_train/dataset_eval macsuper@100.64.110.46:~/travelgen_train/
ssh -p 2202 macsuper@100.64.110.46
cd ~/travelgen_train
# 0) 底模中文提示词探测：中文出片正常才用中文数据集
ltx-video generate "ZJLV 写实地面平视全景，清晨西湖，湖面薄雾，远处苏堤" \
  -w 512 -h 896 -f 121 --model dev --transformer-quant bf16 -o probe.mp4
bash train.sh --smoke
STEPS=200 bash train.sh
STEPS=1000 bash train.sh
```

## 5. 评估

留出 4 段（不参与训练），同一提示词、同一 seed，出两组片：

```bash
bash eval.sh
```

产物 `eval/<id>_base.mp4` 与 `eval/<id>_lora.mp4`。评估维度建议：

| 维度 | 怎么看 |
|---|---|
| 风格一致性 | 是否稳定呈现浙江文旅的青绿/暖金、园林水景质感 |
| 提示词遵循 | 主体、镜头、光线是否对得上 caption |
| 时序稳定性 | 有无闪烁、形变、镜头跳变 |
| 参考图保真（仅接入后） | 首帧构图相似度，用于说明 LoRA 不改善这一项 |

主观 pairwise 可以直接复用仓库已有的 [experiments/judge_pairwise.py](experiments/judge_pairwise.py)，把 base/lora 两组片作为两个候选喂给评审模型，输出胜率表。

**记录模板**（放进答辩材料）：

| 版本 | steps | rank | 分辨率 | 耗时 | 峰值内存 | 留出集胜率 | 备注 |
|---|---|---|---|---|---|---|---|
| v0 base | – | – | 512×896 | – | – | 基线 | 未微调 |
| zjlv-v1 | 200 | 32 | 288×512 | | | | 试跑 |
| zjlv-v1 | 1000 | 32 | 288×512 | | | | 正式 |

## 6. 接回 TravelGen 后端

### 6.1 启动本地服务（Mac）

```bash
cd ~/travelgen_train
python3 serve.py --port 8008 \
  --lora runs/zjlv-v1/lora-final.safetensors --trigger ZJLV \
  > serve.log 2>&1 &
curl http://127.0.0.1:8008/health
```

`serve.py` 只依赖标准库，暴露的是**和火山方舟一样的协议**：

- `POST /contents/generations/tasks` → `{"id": ...}`
- `GET /contents/generations/tasks/<id>` → `{"status", "content": {"video_url"}}`
- `GET /files/<name>` → mp4

内部把方舟请求翻译成 `ltx-video generate`：`ratio + resolution → 宽高`（都取 64 的倍数）、`duration → 8n+1 帧`、第一张参考图 → `--image`、`generate_audio → --audio`；单 worker 串行排队，任务日志落在 `outputs/<id>.log`。

### 6.2 后端配置（Windows，零代码）

`experiments/config.json` 里把 `seedance` 这一块换成：

```json
{
  "name": "seedance",
  "base_url": "http://100.64.110.46:8008",
  "api_key": "local",
  "model": "ltx-2.3-zjlv",
  "duration": 5,
  "resolution": "720p",
  "note": "本地 LTX-2.3 + ZJLV LoRA（model_train/README.md）"
}
```

原来的方舟配置**改名为 `seedance_cloud` 保留**，随时切回。`model_client.load_seedance_config()` 只按 `name == "seedance"` 取，所以后端不需要改一行代码；`ark_client` 的提交/轮询/下载逻辑原样复用。

连通性先在 Windows 上验：

```bash
curl http://100.64.110.46:8008/health
```

### 6.3 参数映射

| 方舟请求 | LTX 服务 |
|---|---|
| `ratio=9:16` + `resolution=720p` | 512×896 |
| `ratio=9:16` + `resolution=1080p` | 576×1024 |
| `ratio=16:9` + 720p / 1080p | 896×512 / 1024×576 |
| `ratio=1:1` + 720p / 1080p | 640×640 / 768×768 |
| `duration=5` | 121 帧（5.04s） |
| `duration=6` | 145 帧（6.04s） |
| `duration>20` | 截到 481 帧并告警 |
| TravelGen 编译版 prompt（含【声音身份参考】等段落） | 只抽 `Shot N（…）：<画面描述>`，旁白/声音规则全部丢掉 |
| `images=[...]` | 只用第一张作首帧，其余忽略 |
| `audio=音色 data-uri` | 忽略（LTX 不支持音色条件） |
| `generate_audio=true` | 加 `--audio`（生成环境音，不是旁白） |

### 6.4 已知限制（写进报告，别踩坑）

1. **旁白/音色**：Composer 需要每段有音轨；`--audio` 只给环境音。真要旁白，继续用云端 Seedance 出带音色的片段，或接 LipDub/后配音。
2. **参考图**：只能首帧，TravelGen 一次会送多张参考图，服务只用第一张。
3. **速度**：单张 512×896×121f 的 bf16 生成预计数分钟（官方 10s/1024×576 约 19 分钟），后端轮询上限 20 分钟；并发是 1，多 Segment 会排队，长项目可能超时，建议先用 1–2 个 Segment 的项目演示。
4. **时长**：每镜 ≤20s；>20s 会被截断导致 Composer 时长校验失败。
5. **安全**：服务无鉴权，只绑在 NetBird 内网，别暴露公网。

### 6.5 回滚

`config.json` 把 `name` 改回云端块即可，无需重启后端代码（`runner` 在启动时加载配置，改完重启 `app.py`）。

## 7. 比赛材料清单

- [ ] `model_train/dataset_report.json` + `dataset/*.txt`：数据与字幕示例
- [ ] `runs/zjlv-v1/learning_curve.svg`：训练曲线
- [ ] `runs/train-*.log`：训练日志（含每步 loss/lr/耗时）
- [ ] `runs/zjlv-v1/lora-final.safetensors` + 训练超参（本文 §3.4）
- [ ] `eval/*_base.mp4` vs `*_lora.mp4`：同 seed 对比
- [ ] 接入后的端到端样片（TravelGen 前端直接播放）
- [ ] 一页实验小结：目的、数据、超参、耗时/内存、结论与局限

## 8. 风险与未知（提前说）

- `ltx-video train` 官方标注 **Beta**，参数/行为可能随版本变动；训练前先 `ltx-video train --help` 对一遍本文命令。
- 40 段数据偏少，过拟合风险真实存在：宁可 800 步、rank 16，也不要 3000 步。用留出集选 checkpoint。
- bf16 全层 512×512×121 的实际峰值内存没有官方数字，第一次跑用 Activity Monitor 看一眼；超预期就降 `lora-blocks`。
- 若 macOS 低于 26.3，一切免谈，先升级系统。
