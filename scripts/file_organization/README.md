# 文件整理脚本

从仓库根目录运行以下命令。统一使用 `python -m`，不要直接运行子目录中的 Python 文件。
示例使用 `uv run python`；已有虚拟环境时可替换为 `.venv/bin/python`。

| 入口 / 模块 | 职责 |
|---|---|
| `read_doc_sections` | 列出标题、按完整标题路径读取章节 |
| `split_document` | 预览文档拆分、保存计划、应用和验证 |
| `relocate_modules` | 原模块搬迁工具，更新 Python 导入 |
| `markdown_document.py` | 标题、章节边界和本地链接解析 |
| `document_split.py` | 拆分计划、链接改写、备份、回滚和记录 |

## 1. 读取标题与指定章节

```bash
uv run python -m scripts.file_organization.read_doc_sections docs/architecture.md --list
uv run python -m scripts.file_organization.read_doc_sections docs/architecture.md --list --json
uv run python -m scripts.file_organization.read_doc_sections docs/architecture/agent-flow.md --section 'Agent 运行流程 > 调用链'
```

输出包含完整标题路径、级别、行范围与锚点。`--section` 可重复指定，返回内容包含子章节。
先使用 `--list` 取得准确路径；同名完整路径存在多处时拒绝选择，需先消除歧义。
支持 ATX（`#`）与单行 Setext（下划线式）标题，忽略代码块、注释和 YAML frontmatter 中的伪标题。

文档拆分按以下顺序操作，完整说明见 [文档拆分指南](document-splitting.md)。

## 2. 编写拆分清单

见 [清单格式、路径与扫描范围](document-splitting.md#2-编写拆分清单)。

## 3. 预览并保存计划

见 [预览命令与检查规则](document-splitting.md#3-预览并保存计划)。预览不修改文档。

## 4. 应用已审阅的计划

见 [应用命令、备份与回滚边界](document-splitting.md#4-应用已审阅的计划)。只有显式 `--apply` 才修改文档。

## 5. 验证与保留记录

见 [验证命令与产物归档](document-splitting.md#5-验证与保留记录)。

## 支持范围

见 [Markdown 支持范围与路径限制](document-splitting.md#支持范围)。拆分前请阅读。

## Python 模块搬迁

原 `scripts/relocate_modules.py` 已集中到本目录，清单格式与搬迁行为保留。

```bash
uv run python -m scripts.file_organization.relocate_modules artifacts/checks/relocation.json
uv run python -m scripts.file_organization.relocate_modules artifacts/checks/relocation.json --apply
```

清单格式为 `{"moves": {"sqlmate/agent/foo.py": "sqlmate/agent/feature/foo.py"}}`。
仅搬迁普通模块并更新 `sqlmate/`、`tests/`、`scripts/` 下的导入，不提取函数。
文档引用、动态路径与资源路径仍需核对；此入口不使用文档拆分的计划/备份机制。
结构搬迁后按项目规则运行测试。
