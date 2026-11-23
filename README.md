# AI RAW 调色师 · RAW Studio

一个给摄影师用的 Codex skill。把 RAW 文件夹和调色想法交给它，打开本地工作台比较原图与成片，最后把可编辑的 XMP 带回 Lightroom Classic。

[独立下载页](https://raw-colorist-23j1633.ooakloo.chatgpt.site/) · [GitHub 直下最新版 ZIP](https://github.com/23J1633/ai-raw-colorist/releases/latest/download/ai-raw-colorist.zip) · [版本记录](https://github.com/23J1633/ai-raw-colorist/releases)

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
- 本地 RAW Studio 提供前后并排、上下或滑动对比，滑块实时预览，底部胶片栏可切换照片。点击评分节点查看历史版本，在「最高分详评」中查看对应报告。
- 最终同名 XMP 写在 RAW 旁，裁切和透视仍可在 Lightroom Classic 中调整。工作 JPG 和版本记录在单独的本地任务目录。已有调色可保存为固定滤镜，再用于其他照片。

默认预览由 LibRaw 和自带显影管线生成。Adobe 的相机配置文件、色调映射等与其有差异，最终颜色请在自己的 Lightroom 环境确认。如果 Lightroom 已经导入过照片，可在「元数据 → 从文件读取元数据」载入旁车；已有手调时，先建立虚拟副本保留原版本。

## 文档与源码

[工作流与命令](ai-raw-colorist/references/workflow.md) · [显影与 Lightroom 参数](ai-raw-colorist/references/rendering.md) · [视频教程](ai-raw-colorist/references/video.md) · [摄影评审规则](ai-raw-colorist/references/critic.md)

项目源自 [AIxmpGenerator](https://github.com/23J1633/AIxmpGenerator)，按 [GNU GPL v3](LICENSE) 发布。
