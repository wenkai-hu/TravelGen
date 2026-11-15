# 第一次微调：先跑通，不碰项目

这份文档只做一件事：**在这台 Mac 上把一个视频模型装好、生成一条片、再用 8 段素材训一个小的"风格插件"，看看前后差别。** 暂时不管 TravelGen 后端。

---

> **先查版本**：本文的命令针对 Swift 版，要求 **macOS 26.3+**。如果 `sw_vers` 低于 26.3（例如 15.x），**不要升级系统**，改走 Python 版（同一个 LTX-2.3 模型、另一套运行时，要求 macOS 14+）：
>
> - 生成：[Acelogic/LTX-2-MLX](https://github.com/Acelogic/LTX-2-MLX)
> - 带训练脚本的分支：[dgrauet/ltx-2-mlx](https://github.com/dgrauet/ltx-2-mlx)
> - 依赖：Python 3.11+、`uv`、ffmpeg；权重同样约 40GB，需要能访问 HuggingFace
>
> 国内直连 huggingface.co 一般不通，用镜像（已确认 `Lightricks/LTX-2.3`、`dgrauet/ltx-2.3-mlx` 都在）：
>
> ```bash
> export HF_ENDPOINT=https://hf-mirror.com      # 下载权重前必须设置
> curl -I https://hf-mirror.com                 # 应返回 200
> # pip 也慢的话：
> export UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple
> ```
>
> 连上 Mac 后先跑 `df -h ~`、`python3 --version`、`curl -I https://hf-mirror.com` 确认磁盘、Python 和网络。

## 0. 用大白话说清楚

**文生视频模型**：像一个看过海量视频的"会画动画的人"。你给它一句描述，它生成一段 5 秒的小视频。它并不知道"西湖"具体长什么样，只能按自己见过的画面去猜。

**微调（fine-tune）**：给它看十几段同一风格的视频，让它专门练这一种风格。就像让一个厨师只看川菜视频练一周，之后他做菜会自然偏川味。

**LoRA**：微调练出来的"风格插件"，通常只有几十 MB。底模（那个 30GB 的大模型）一个字都不改，只在旁边挂一个小插件。好处：

- 不破坏原模型，想关就关；
- 文件小，好保存、好展示；
- 一个底模可以挂很多个不同风格的插件。

**为什么用这台 Mac**：Apple 芯片的内存和显存是同一块（512GB），30GB 的模型放得下，还能训练。普通笔记本 16GB 内存放都放不下。

**几个数字的含义**：视频是 24 帧/秒，所以 5 秒 = 121 帧；模型要求帧数是 9、17、25…121 这种"8 的倍数加 1"；宽度高度要是 64 的倍数，所以竖屏我们用 512×896。

---

## 1. 测试目标（三个里程碑）

| # | 做什么 | 成功标志 | 预计耗时 |
|---|---|---|---|
| 1 | 装模型，生成第一条视频 | 得到一个能正常播放的 mp4 | 下载 30GB，看网速 |
| 2 | 用 8 段素材训练 LoRA | 出现 `lora-final.safetensors` 和训练曲线 | 20–40 分钟 |
| 3 | 同一提示词出两条片（有/无 LoRA） | 两条片的风格肉眼可辨 | 每条几分钟 |

先只追求"跑通"，不追求画质。跑通之后再谈数据和效果。

---

## 2. 需要你先做的一步：免密登录

现在我只能看到 Mac 在线，但每次连接都要密码，我没法替你敲。请在 Windows 的 Git Bash 里执行一次（会让你输一次 Mac 密码）：

```bash
ssh-copy-id -i ~/.ssh/id_ed25519.pub -p 2202 macsuper@100.64.110.46
```

之后告诉我一声，剩下的安装、下载、训练、对比我都可以直接连上去做。你也可以自己照着下面的命令做。

---

## 3. 第一步：在 Mac 上装好并生成第一条视频

```bash
ssh -p 2202 macsuper@100.64.110.46
sw_vers                 # 必须 macOS 26.3+，低了先升级系统
xcodebuild -version     # 必须 Xcode 26+
```

装命令行工具（推荐直接下预编译版，省得编译）：到
<https://github.com/VincentGourbin/ltx-video-swift-mlx/releases>
下载 macOS arm64 的包，解压后确认 `ltx-video` 和 `mlx-swift_Cmlx.bundle` 在同一个文件夹。

```bash
mkdir -p ~/ltx && cd ~/ltx
./ltx-video info
```

第一次生成会自动下载约 30GB 模型（要能访问 huggingface.co，Mac 上不通就挂代理）：

```bash
./ltx-video generate "清晨的西湖，薄雾贴着湖面，镜头从荷叶上方缓慢向前推，写实画质，暖金色阳光" \
  -w 512 -h 896 -f 121 --model dev --transformer-quant bf16 -o test1.mp4
```

**成功标志**：`test1.mp4` 能播放，能看到水面和镜头运动。画得不完美很正常。

再试两条我准备的提示词（都适合竖屏）：

```bash
# 2. 古镇雨夜
./ltx-video generate "江南古镇的雨夜，青石板路反光，屋檐下红灯笼轻轻摇晃，镜头缓慢横移，电影感" \
  -w 512 -h 896 -f 121 --model dev -o test2.mp4

# 3. 海边小城航拍
./ltx-video generate "航拍一座海边小城，白色房子沿山坡而建，蓝色海面，傍晚，镜头缓慢升高并旋转" \
  -w 512 -h 896 -f 121 --model dev -o test3.mp4
```

---

## 4. 第二步：准备 8 段训练素材

不用重新拍，直接拿仓库里已有的成片，抽 8 段（Windows 上执行）：

```bash
cd /d/code/TravelGen-main
.venv/Scripts/python model_train/build_dataset.py --db --limit 10 --holdout 2 \
  --out model_train/dataset_test --eval-out model_train/dataset_test_eval
```

得到 `dataset_test/`：8 个 mp4 + 8 个同名 txt（每段画面的一句话描述）。把这两个文件夹传到 Mac：

```bash
scp -P 2202 -r model_train/dataset_test model_train/dataset_test_eval \
  macsuper@100.64.110.46:~/travelgen_train/
```

---

## 5. 第三步：训一个小 LoRA

先冒烟 20 步，确认不报错（几分钟）：

```bash
cd ~/travelgen_train
DATASET=dataset_test bash train.sh --smoke
```

再正式跑 200 步（256×256、9 帧，小规模试训）：

```bash
DATASET=dataset_test OUT=runs/zjlv-test STEPS=200 RANK=16 \
  W=256 H=256 FRAMES=9 QUANT=bf16 bash train.sh
```

**成功标志**：

- `runs/zjlv-test/lora-final.safetensors`（几十 MB 的小插件）
- `runs/zjlv-test/learning_curve.svg`（loss 曲线，用浏览器打开）
- 日志里 loss 有下降趋势（不用降到底，试训而已）

---

## 6. 第四步：看差别

同一个提示词、同一个随机种子，各生成一条：

```bash
ltx-video generate "ZJLV 写实地面平视全景，清晨西湖，湖面薄雾，远处苏堤，镜头缓慢前推" \
  -w 512 -h 896 -f 121 --seed 42 --model dev --transformer-quant bf16 -o base.mp4

ltx-video generate "ZJLV 写实地面平视全景，清晨西湖，湖面薄雾，远处苏堤，镜头缓慢前推" \
  -w 512 -h 896 -f 121 --seed 42 --model dev --transformer-quant bf16 \
  --lora runs/zjlv-test/lora-final.safetensors -o lora.mp4
```

**怎么看效果**：别盯细节，看整体——颜色是不是更接近训练素材、取景和光线有没有那个味道。200 步只是"能看出方向"，不是成品。

---

## 7. 常见问题

| 现象 | 原因 / 处理 |
|---|---|
| `metallib not found` | 用了 `swift build`；必须用 `xcodebuild` 或预编译包 |
| 下载模型卡住/失败 | Mac 访问不了 HF；挂代理，`curl -I https://huggingface.co` 验证 |
| 系统版本不够 | 必须 macOS 26.3+，`sw_vers` 确认 |
| 训练 loss 完全不动 | 数据太少或字幕和画面对不上；先确认 8 个 txt 内容正确 |
| 生成很慢 | 正常，5 秒片按分钟计；这是本地模型，不是云端秒出 |
| 显存/内存告警 | 把 `QUANT=qint8` 或加 `BLOCKS=16`，再不行降 `W/H` |

---

## 8. 跑通之后

再回到 [README.md](README.md)：扩大数据、正式训练 1000 步、评估、接 TravelGen 后端。**先把这条最小链路跑通，再谈别的。**
