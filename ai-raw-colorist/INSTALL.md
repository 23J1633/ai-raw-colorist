# 安装 AI RAW 调色师

1. 准备 Python 3.10+ 和 Codex。
2. 将整个 `ai-raw-colorist` 文件夹放在 Windows 的 `%USERPROFILE%\.codex\skills\`，或 macOS/Linux 的 `~/.codex/skills/`。
3. 重新打开 Codex，在照片所在目录发送下面的例句。首次运行会联网安装依赖。

```text
用 $ai-raw-colorist 调整当前文件夹的 RAW，保留阳光和阴影的层次，每张达到 85 分就停。
```

自动评审需要可看图的 Codex CLI 或兼容视觉模型 API。可以把配置方法、文件存放位置和全部命令交给 Codex 从本目录的 `SKILL.md` 与 `references/workflow.md` 读取。

[项目主页与更新](https://github.com/23J1633/ai-raw-colorist)
