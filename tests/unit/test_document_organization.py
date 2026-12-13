"""文件整理工具的无损搬迁、链接、过期计划与失败回滚契约。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.file_organization import document_split, read_doc_sections, split_document
from scripts.file_organization.document_split import apply_plan, build_plan, verify_plan
from scripts.file_organization.markdown_document import links, sections, select_section


def write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def fixture(root: Path):
    source = (
        "# 架构\n\n简介。\n\n## 流程\n\n运行正文。\n"
        "[数据](../data.md#数据)\n[子节](#子节)\n"
        "![图](image.png)\n`[代码](missing.md)`\n\n"
        "### 子节\n\n子节正文。\n\n## 边界\n\n保留正文。\n"
    )
    write(root, "docs/source.md", source)
    write(root, "data.md", "# 数据\n\n数据说明。\n")
    write(root, "docs/image.png", "image-placeholder")
    write(root, "docs/guide.md", "# 指南\n\n[入口](source.md#子节)\n[引用][flow]\n\n[flow]: source.md#流程\n")
    manifest = {
        "source": "docs/source.md",
        "outputs": [{"path": "docs/agent/flow.md", "title": "运行流程", "sections": ["架构 > 流程"]}],
        "source_replacement": "link",
        "update_links_in": ["docs"],
    }
    write(root, "split.json", json.dumps(manifest, ensure_ascii=False))
    return manifest, source


def test_headings_ignore_fences_and_keep_ranges_and_duplicate_anchors():
    text = "# 根\n\n~~~md\n# 伪标题\n~~~\n\n## `代码` 标题\n正文\n\n下划线\n---\n内容\n\n## 重复\nA\n## 重复\nB\n"
    found = sections(text)
    assert [s.path for s in found] == ["根", "根 > `代码` 标题", "根 > 下划线", "根 > 重复", "根 > 重复"]
    assert found[1].anchor == "代码-标题"
    assert found[-2].anchor == "重复"
    assert found[-1].anchor == "重复-1"
    assert "".join(text.splitlines(keepends=True)[found[1].start:found[1].end]) == "## `代码` 标题\n正文\n\n"
    with pytest.raises(ValueError, match="唯一"):
        select_section(text, "根 > 重复")


def test_indented_code_and_fence_length_are_not_headings():
    text = "# Root\n\n    # code\n\n````\n```\n# still code\n````\n## Real\n"
    assert [s.title for s in sections(text)] == ["Root", "Real"]


def test_frontmatter_is_not_a_setext_heading():
    text = "---\ntitle: example\n---\n# Root\n\n## Part\ntext\n"
    assert [s.path for s in sections(text)] == ["Root", "Root > Part"]


def test_links_keep_parentheses_titles_and_exclude_code():
    text = '[one](a(b).md#x "title") [two](<space name.md>)\n`[no](bad.md)`\n```\n[no](bad.md)\n```\n[r]: other.md#head\n'
    assert [link.target for link in links(text)] == ["a(b).md#x", "space name.md", "other.md#head"]


def test_plan_is_read_only_and_apply_rewrites_incoming_and_outgoing_links(tmp_path):
    manifest, original = fixture(tmp_path)
    plan = build_plan(tmp_path, manifest, "split.json")
    assert (tmp_path / "docs/source.md").read_text() == original
    assert not (tmp_path / "docs/agent").exists()
    apply_plan(tmp_path, plan, "artifacts/plan.json")
    verify_plan(tmp_path, plan, "artifacts/plan.json")
    moved = (tmp_path / "docs/agent/flow.md").read_text()
    assert "运行正文。" in moved and "子节正文。" in moved
    assert "保留正文。" not in moved
    assert "[数据](../../data.md#%E6%95%B0%E6%8D%AE)" in moved
    assert "![图](../image.png)" in moved
    assert "`[代码](missing.md)`" in moved
    retained = (tmp_path / "docs/source.md").read_text()
    assert "保留正文。" in retained and "运行正文。" not in retained
    assert "迁移后的章节" in retained
    guide = (tmp_path / "docs/guide.md").read_text()
    assert "agent/flow.md#%E5%AD%90%E8%8A%82" in guide
    assert "[flow]: agent/flow.md#%E6%B5%81%E7%A8%8B" in guide
    record = (tmp_path / plan["record"]).read_text()
    assert "架构 > 流程" in record and "SHA256" in record and "--verify" in record


@pytest.mark.parametrize("change", ["source", "guide", "dependency", "manifest", "inventory"])
def test_stale_plan_rejected_before_writing(tmp_path, change):
    manifest, _ = fixture(tmp_path)
    plan = build_plan(tmp_path, manifest, "split.json")
    names = {"source": "docs/source.md", "guide": "docs/guide.md", "dependency": "data.md",
             "manifest": "split.json", "inventory": "docs/new.md"}
    path = tmp_path / names[change]
    if change == "manifest":
        manifest["outputs"][0]["title"] = "不同标题"
        path.write_text(json.dumps(manifest))
    else:
        path.write_text((path.read_text() if path.exists() else "") + "\nchanged\n")
    before = (tmp_path / "docs/source.md").read_bytes()
    with pytest.raises(ValueError, match="变化"):
        apply_plan(tmp_path, plan, "plan.json")
    assert (tmp_path / "docs/source.md").read_bytes() == before
    assert not (tmp_path / "docs/agent").exists()


def test_tampered_plan_cannot_change_body(tmp_path):
    manifest, _ = fixture(tmp_path)
    plan = build_plan(tmp_path, manifest, "split.json")
    plan["changes"]["docs/source.md"]["content"] = "tampered"
    with pytest.raises(ValueError, match="计划已变化"):
        apply_plan(tmp_path, plan, "plan.json")
    assert not (tmp_path / "docs/agent").exists()


@pytest.mark.parametrize("requested", [["架构 > 流程", "架构 > 流程 > 子节"], ["不存在"], ["架构 > 流程", "架构 > 流程"]])
def test_invalid_selection_rejected(tmp_path, requested):
    manifest, _ = fixture(tmp_path)
    manifest["outputs"][0]["sections"] = requested
    with pytest.raises(ValueError):
        build_plan(tmp_path, manifest, "split.json")


@pytest.mark.parametrize("target", ["../escape.md", "/absolute.md", ".git/file.md", ".env/file.md", "data/raw/file.md", "docs/source.md", "docs//new.md"])
def test_unsafe_or_existing_destinations_rejected(tmp_path, target):
    manifest, _ = fixture(tmp_path)
    manifest["outputs"][0]["path"] = target
    with pytest.raises(ValueError):
        build_plan(tmp_path, manifest, "split.json")


def test_symlink_parent_rejected(tmp_path):
    manifest, _ = fixture(tmp_path)
    (tmp_path / "docs/agent").symlink_to(tmp_path / "docs", target_is_directory=True)
    with pytest.raises(ValueError, match="符号链接"):
        build_plan(tmp_path, manifest, "split.json")


@pytest.mark.parametrize("link", ["[bad](missing.md)", "[bad](source.md#missing)"])
def test_broken_local_links_block_plan(tmp_path, link):
    manifest, _ = fixture(tmp_path)
    write(tmp_path, "docs/guide.md", "# Guide\n\n" + link)
    with pytest.raises(ValueError, match="断链|锚点"):
        build_plan(tmp_path, manifest, "split.json")


def test_shared_reference_definition_in_source_is_not_silently_stranded(tmp_path):
    manifest, original = fixture(tmp_path)
    write(tmp_path, "docs/source.md", original + "\n[ref]: ../data.md\n")
    with pytest.raises(ValueError, match="引用式"):
        build_plan(tmp_path, manifest, "split.json")


def test_duplicate_anchors_are_remapped_after_heading_relevel(tmp_path):
    write(tmp_path, "source.md", "# Root\n\n## Same\nA\n\n### Same\nB\n\n## Keep\n[inner](#same-1)\n")
    manifest = {"source": "source.md", "outputs": [{"path": "moved.md", "title": "Same", "sections": ["Root > Same"]}]}
    write(tmp_path, "split.json", json.dumps(manifest))
    plan = build_plan(tmp_path, manifest, "split.json")
    apply_plan(tmp_path, plan, "plan.json")
    assert "moved.md#same-2" in (tmp_path / "source.md").read_text()


def test_setext_heading_is_releveled_without_changing_body(tmp_path):
    write(tmp_path, "source.md", "Root\n====\n\nPart\n----\n\n正文\r\n")
    manifest = {"source": "source.md", "outputs": [{"path": "new.md", "title": "New", "sections": ["Root > Part"]}]}
    plan = build_plan(tmp_path, manifest, "split.json")
    assert "## Part\n\n正文\r\n" in plan["changes"]["new.md"]["content"]


@pytest.mark.parametrize("failed_write", [2, 3, 4])
def test_write_failure_rolls_back_bytes_modes_and_created_directories(tmp_path, monkeypatch, failed_write):
    manifest, _ = fixture(tmp_path)
    (tmp_path / "docs/source.md").chmod(0o640)
    plan = build_plan(tmp_path, manifest, "split.json")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    original_write = document_split.atomic_write
    calls = 0

    def fail_second(path, content, mode=None):
        nonlocal calls
        calls += 1
        if calls == failed_write:
            raise OSError("disk failure")
        original_write(path, content, mode)

    monkeypatch.setattr(document_split, "atomic_write", fail_second)
    with pytest.raises(OSError, match="disk failure"):
        apply_plan(tmp_path, plan, "plan.json")
    assert {p: p.read_bytes() for p in tmp_path.rglob("*")
            if p.is_file() and "artifacts" not in p.relative_to(tmp_path).parts} == before
    assert not (tmp_path / "docs/agent").exists()
    assert (tmp_path / "docs/source.md").stat().st_mode & 0o777 == 0o640
    assert list((tmp_path / "artifacts/doc-splits").rglob("diff.patch"))


def test_verify_detects_modified_result(tmp_path):
    manifest, _ = fixture(tmp_path)
    plan = build_plan(tmp_path, manifest, "split.json")
    apply_plan(tmp_path, plan, "plan.json")
    write(tmp_path, "docs/agent/flow.md", "# changed\n")
    with pytest.raises(ValueError, match="不一致"):
        verify_plan(tmp_path, plan, "plan.json")


def test_verify_rechecks_link_dependencies(tmp_path):
    manifest, _ = fixture(tmp_path)
    plan = build_plan(tmp_path, manifest, "split.json")
    apply_plan(tmp_path, plan, "plan.json")
    write(tmp_path, "data.md", "# 不同标题\n")
    with pytest.raises(ValueError, match="依赖已变化"):
        verify_plan(tmp_path, plan, "plan.json")


def test_apply_rejects_newly_occupied_output(tmp_path):
    manifest, original = fixture(tmp_path)
    plan = build_plan(tmp_path, manifest, "split.json")
    write(tmp_path, "docs/agent/flow.md", "user work")
    with pytest.raises(ValueError):
        apply_plan(tmp_path, plan, "plan.json")
    assert (tmp_path / "docs/agent/flow.md").read_text() == "user work"
    assert (tmp_path / "docs/source.md").read_text() == original


def test_cli_list_select_plan_apply_verify(tmp_path, monkeypatch, capsys):
    _, original = fixture(tmp_path)
    prefix = ["cmd", "--root", str(tmp_path)]
    monkeypatch.setattr("sys.argv", prefix + ["docs/source.md", "--list", "--json"])
    assert read_doc_sections.main() == 0
    assert json.loads(capsys.readouterr().out)[1]["path"] == "架构 > 流程"
    monkeypatch.setattr("sys.argv", prefix + ["docs/source.md", "--section", "架构 > 边界"])
    assert read_doc_sections.main() == 0
    assert "保留正文。" in capsys.readouterr().out
    monkeypatch.setattr("sys.argv", prefix + ["split.json", "--plan", "artifacts/plan.json"])
    assert split_document.main() == 0
    assert (tmp_path / "docs/source.md").read_text() == original
    capsys.readouterr()
    monkeypatch.setattr("sys.argv", prefix + ["--apply", "artifacts/plan.json"])
    assert split_document.main() == 0
    monkeypatch.setattr("sys.argv", prefix + ["--verify", "artifacts/plan.json"])
    assert split_document.main() == 0


def test_setext_inline_code_title_is_preserved() -> None:
    result = sections("`AgentState`\n============\n\n正文\n")
    assert len(result) == 1
    assert result[0].path == "`AgentState`"
    assert result[0].anchor == "agentstate"
