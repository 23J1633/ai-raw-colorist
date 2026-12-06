# AI RAW 调色师 · RAW Studio

一个给摄影师用的 Codex skill。把 RAW 文件夹和调色想法交给它，打开本地工作台比较原图与成片，最后把可编辑的 XMP 带回 Lightroom Classic。

[实拍样片与安装说明](https://www.23j1633.xyz/ai-raw-colorist/) · [下载最新技能包](https://github.com/23J1633/ai-raw-colorist/releases/latest/download/ai-raw-colorist.zip) · [GitHub 发行版](https://github.com/23J1633/ai-raw-colorist/releases)

## 实拍对比

《檐下折线》摄于深圳大芬油画村。这次调色想留住照在墙上的阳光，同时让天空的蓝色更干净。两张图使用同一张 RAW 和相同取景，点图可放大。

| 原图 · 中性显影 | 调色后 |
| :---: | :---: |
| <a href="https://www.23j1633.xyz/ai-raw-colorist/images/eaves-neutral-900.jpg"><img src="https://www.23j1633.xyz/ai-raw-colorist/images/eaves-neutral-480.jpg" width="210" alt="原图，暗蓝天空和阴影中的墙面"></a> | <a href="https://www.23j1633.xyz/ai-raw-colorist/images/eaves-sun-900.jpg"><img src="https://www.23j1633.xyz/ai-raw-colorist/images/eaves-sun-480.jpg" width="210" alt="调色后，蓝天映衬着阳光照亮的金色墙面"></a> |

官网还收录了窗影里的 ONE LOVE 挂画、室内的斜阳和街边的窗景。[查看实拍样片](https://www.23j1633.xyz/ai-raw-colorist/#photos)

## 安装

准备 Python 3.10+ 和 Codex。下载 ZIP，将压缩包内的整个 `ai-raw-colorist` 文件夹解压到 Windows 的 `%USERPROFILE%\.codex\skills\`，或 macOS/Linux 的 `~/.codex/skills/`。安装完成后应能看到 `skills/ai-raw-colorist/SKILL.md`。重新打开 Codex，进入照片所在目录。

也可以直接在 Codex 中发送以下一句话。

```text
使用 $skill-installer 安装 https://github.com/23J1633/ai-raw-colorist/tree/main/ai-raw-colorist
```

首次运行会联网下载 LibRaw 显影和视频解析所需的 Python 依赖。自动调色与评审需要已登录、支持看图的 Codex CLI，或自己配置的兼容视觉模型 API。使用远程模型时，送评的两张预览图会发给所选模型服务。

## 拿几张照片试试

```text
用 $ai-raw-colorist 给当前目录的 RAW 调色。保留直射阳光，
让天空干净一些，亮墙和阴影有明显分层。每张到 85 分就停，打开前后对比。
```

- 可以给文字、参考图、教程链接或本地视频。有明确风格时，独立调研角色会查找公开配方。教程可解析字幕、抽帧和可选语音转写，受访问限制的视频也可改用本地文件。
- 每轮先把参数应用到 RAW，渲染成 JPG。新的独立评审会看到本轮成片，以及保留裁切外景物的遮罩全图。它会给出百分制评分、逐项理由和修改建议。每张首次达到目标就停止自动返修，默认目标为 85 分。
- 调色期间，本地 RAW Studio 提供前后并排、上下或滑动对比，滑块实时预览，底部胶片栏可切换照片。点击评分节点查看历史版本，在「最高分详评」中查看对应报告。
- 最终同名 XMP 写在 RAW 旁，裁切和透视仍可在 Lightroom Classic 中调整。JPG/JPEG 和 PNG 在原路径写回定稿。每批归档保留一个工作台入口。双击进入 RAW Studio 的「图库」，继续查看原图对比、调色历史和评审报告，双击照片即可进入「修改照片」。已有调色可保存为固定滤镜，再用于其他照片。

默认预览由 LibRaw 和自带显影管线生成。Adobe 的相机配置文件、色调映射等与其有差异，最终颜色请在自己的 Lightroom 环境确认。如果 Lightroom 已经导入过照片，可在「元数据 → 从文件读取元数据」载入旁车；已有手调时，先建立虚拟副本保留原版本。

## 工作台实拍

这张绿色楼房首轮得了 84 分，第二轮达到目标 85 分后定稿。右侧可以查看调色参数，下方的评分节点可以切回各轮成片。[查看这张照片的评审截图](https://www.23j1633.xyz/ai-raw-colorist/images/photographic-review-1080.webp)

[![RAW Studio 中并排显示的原图与成片、右侧参数和两轮评分轨迹](https://www.23j1633.xyz/ai-raw-colorist/images/workbench-840.webp)](https://www.23j1633.xyz/ai-raw-colorist/images/workbench-1800.webp)

## 文档与源码

[工作流与命令](ai-raw-colorist/references/workflow.md) · [显影与 Lightroom 参数](ai-raw-colorist/references/rendering.md) · [视频教程](ai-raw-colorist/references/video.md) · [摄影评审规则](ai-raw-colorist/references/critic.md)

官网展示页的前端位于 [website](website/)。在仓库根目录运行 `python -m http.server --bind 127.0.0.1 --directory website 8000`，打开 `http://127.0.0.1:8000/` 即可预览。样片来自项目官网，安装包从 GitHub 最新正式发行版下载。

项目源自 [AIxmpGenerator](https://github.com/23J1633/AIxmpGenerator)，按 [GNU GPL v3](LICENSE) 发布。
