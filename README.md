# codex-deepseek-repair

**Windows · 预发布版 v0.1.0-beta.1 · 第三方社区 Skill**

[下载安装包](https://github.com/normalyounger/codex-deepseek-repair/releases/download/v0.1.0-beta.1/codex-deepseek-repair.zip) · [版本说明与 SHA-256](https://github.com/normalyounger/codex-deepseek-repair/releases/tag/v0.1.0-beta.1) · [MIT 许可证](LICENSE)

在 Codex 里使用过 DeepSeek，换回 OpenAI 后，新会话能用，旧会话一发消息就报下面的错误？

```text
Invalid 'input[n].content': array too long.
Expected an array with maximum length 0, but got an array with length 1 instead.
```

这个 Skill 用于排查一种具体情况。旧会话已绑定内置 `openai` 提供商，但重放时仍携带不兼容的 DeepSeek 推理项。它不导入 DeepSeek 网页聊天，不切换供应商，也不修复账号、网络超时或其他所有 HTTP 400 错误。

> **第一次使用只做扫描。** 写入会修改本机历史文件。请先保存独立备份，在副本中验证。工具依赖 Codex 对未知记录类型的处理，当前适配的行为可能随版本变化。

## 快速开始

1. 确认有 Windows、Python 3.10+ 和支持内置 Zstandard 的 Node.js 24+。先阅读 [SKILL.md](SKILL.md) 与 [修复脚本](scripts/repair.py)。
2. 从本仓库的 **Releases** 下载附件 `codex-deepseek-repair.zip`。解压后，将其中的 `codex-deepseek-repair` 文件夹放到用户目录下的 `.agents\skills\`。检查目录只有一层技能名，最终路径应为 `%USERPROFILE%\.agents\skills\codex-deepseek-repair\SKILL.md`。已经在其他技能目录安装过同名版本的用户请避免重复安装。参见 [Codex 技能文档](https://learn.chatgpt.com/docs/build-skills)。
3. 重新打开 Codex，新建一个空白会话。把故障会话链接或完整的 UUID 连同报错发给 Skill。例如：

> 请用 $codex-deepseek-repair 检查我提供的旧会话。只运行 scan，报告是否命中、是否存在无法确认来源的记录。不要写入、不要上传历史。

若使用 PowerShell，也可以在仓库根目录直接扫描。把下方占位内容换成真实的本地会话 UUID，不要把它发到公开 Issue。

```powershell
python -B -X utf8 .\scripts\repair.py scan --id "替换为会话UUID"
```

| 结果字段 | 如何理解 |
| --- | --- |
| `new` | 这次发现的候选条目数量。没有命中时不要强行修改。 |
| `prior` | 已带本工具标记的条目数量。 |
| `ambiguous` | 无法可靠判定或不符合预期的条目。非零时请停止并核对。 |

## 从扫描到验证

- **prepare** 在用户指定的全新私有目录生成原件、副本与校验清单。运行目录应位于 Codex 数据目录之外，不能放入 Git 仓库、公开云盘或同步目录。
- **副本验证** 需要独立进行。先确认旧项不会被重放、消息与工具调用仍然可用。联网试回时，旧会话上下文会发送到所选模型服务，只有在明确授权后才做。脚本自身不联网，也不会自动调用模型。
- **apply / verify** 在完整备份、退出相关客户端、确认没有活动写入之后，针对核准清单执行并核验。数据库快照需要另行备份，脚本没有自动备份整个 Codex 数据目录。
- **undo** 只用于能与修复后校验值完全匹配的文件。请保留运行目录。若已有新消息，切勿用整份旧备份覆盖当前历史。

完整命令、分支与归档注意事项见 [操作说明](SKILL.md)。请不要在受影响的会话中修复它自己。

## 修复原理与边界

脚本按会话 ID 和轮次来源检查本地 `.jsonl` 与 `.jsonl.zst`，仅处理已确认来自 DeepSeek 且结构匹配的推理项。把对应类型值从 `reasoning` 等长改为 `ds_legacy`，原始字段内容仍在文件内。现有客户端在构造模型输入时跳过这些项。解压后的行长和字节位置保持不变，压缩文件本身的大小可能改变。

`ds_legacy` 是本项目自定义标记。它不代表 OpenAI 标准字段，也不会让不同服务之间的内部推理状态变得可互用。模型仍受上下文窗口和摘要机制影响。更新 Codex 后请先在副本上重新验证。

## 已验证范围

- 本机 Windows 环境，配套 CLI `0.180.0-alpha.5.1`、Python `3.10.5`、Node.js `24.23.0`。
- 29 条真实会话通过文件校验和本地请求结构检查。其中 1 条的隔离副本收到 OpenAI 模型的预期回复。没有对 29 条逐一做云端测试。
- 15 组合成测试覆盖分段、压缩、混合提供商、父子会话、并发变化、备份校验和回滚。可在 Windows 上从仓库根目录运行：

```powershell
python -B -X utf8 .\tests\test_windows.py
```

测试使用临时构造的数据目录，不需要真实账号。若复现失败，先查 [隐私与故障反馈](SECURITY.md)。

## 相关讨论与致谢

本项目由作者结合实际故障，借助 Codex 开发。排障参考了 [CC Switch #7333](https://github.com/farion1231/cc-switch/issues/7333) 和 [Codex #36551](https://github.com/openai/codex/issues/36551)，设计参考见 [SKILL.md](SKILL.md)。本项目与 OpenAI、DeepSeek、CC Switch 无官方隶属关系。
