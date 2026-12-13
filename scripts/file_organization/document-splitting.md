# 文档拆分指南

[返回文件整理脚本入口](README.md)。以下命令均从仓库根目录运行；
章节选择方法见 [读取标题与指定章节](README.md#1-读取标题与指定章节)。
本指南接续入口中的第 1 步，说明拆分清单、预览、应用、验证及支持范围。

## 2. 编写拆分清单

例如将以下内容保存为 `docs/maintenance/manifests/architecture-flow.json`。
这是未来拆分的示例，不代表这些文档已拆分。先核对标题、目标文件和扫描范围。

```json
{
  "source": "docs/architecture.md",
  "outputs": [
    {
      "path": "docs/agent-flow.md",
      "title": "Agent 运行流程",
      "sections": ["架构 > 调用链"]
    }
  ],
  "source_replacement": "link",
  "update_links_in": ["docs", "AGENTS.md"],
  "record": "docs/maintenance/records/architecture-flow.md"
}
```

所有路径相对仓库根目录。`outputs` 可有多个目标，每个目标可选择多个不重叠的章节，
按清单顺序组合。目标文件必须不存在。新文件以 `title` 生成 H1，每个选中章节变为 H2，
其子标题保持相对层级；超过 H6 时拒绝执行。原文保留章节标题和迁移链接。
正文除标题和链接目标的必要调整外保留原内容。

`update_links_in` 明确指定需要检查、更新的 Markdown 文件或目录，目录递归扫描 `*.md`。
应包含所有可能引用旧章节的文档；范围外的入站链接无法自动修复。
`record` 可省略，默认写入 `docs/maintenance/records/<清单文件名>.md`。

## 3. 预览并保存计划

```bash
uv run python -m scripts.file_organization.split_document docs/maintenance/manifests/architecture-flow.json --plan artifacts/doc-splits/architecture-flow.plan.json
```

输出包括正文、链接和拆分记录的 diff，只写计划，不修改文档。
省略 `--plan` 时只打印预览。计划记录输入哈希、章节映射、锚点映射和预期文件内容。
计划文件不允许覆盖；重新预览请换一个计划文件名。

预览会检查扫描范围内的全部本地链接，已有断链也会阻止生成计划；先修复断链，或调整合理的扫描范围。
选中章节相互包含、目标已存在、标题无法唯一定位等情况都会报错。

## 4. 应用已审阅的计划

```bash
uv run python -m scripts.file_organization.split_document --apply artifacts/doc-splits/architecture-flow.plan.json
```

工具重新核对清单、输入哈希、扫描文件列表及链接依赖，并重建计划验证一致性。
预览之后修改了相关文档或清单，需重新生成计划。
应用前将原文件、计划及 diff 保存到 `artifacts/doc-splits/<计划指纹>/`，随后写入文档和记录。
每个文件使用原子替换；进程内捕获到写入或验证异常时回滚已写文件，保留备份以便排查。
这不是跨文件的崩溃事务：断电或强制终止后，应依据备份与 Git diff 检查和恢复。

## 5. 验证与保留记录

```bash
uv run python -m scripts.file_organization.split_document --verify artifacts/doc-splits/architecture-flow.plan.json
git diff --check
git diff --stat
```

验证检查计划中的内容哈希、本地链接/标题锚点与拆分记录。
它验证的是应用完成时的快照；后续正常编辑也会导致哈希不一致。
记录包含迁移章节、原行范围、前后哈希、锚点映射、备份位置和验证命令。
建议提交清单、拆分后的文档和 Markdown 记录；`artifacts/` 内计划、diff、备份沿用仓库忽略规则，
需要跨机器重放时另行归档这些产物。

## 支持范围

- 面向普通 Markdown 文档，不是完整 CommonMark/GFM 渲染器；复杂标题内嵌语法应人工核对锚点。
- 支持行内链接、图片、扫描文档中的引用式链接定义；移动章节中的相对链接会按新位置重算。
- 源文档含引用式链接 / 脚注定义或 HTML 标题 / `<a>` 锚点时拒绝拆分，避免定义跨章节失效。
  可先独立改成普通标题和行内链接，再生成计划。
- 不访问网络链接；不支持站点根路径链接，不保证站点生成器的自定义锚点规则。
- 拒绝越界路径、符号链接、`.git`、`.env*` 和 `data/raw` 路径，不覆盖已有输出或记录。
- 工具不会提交 Git，也不会自动拆分任何文件；只有显式 `--apply` 才修改文档。

