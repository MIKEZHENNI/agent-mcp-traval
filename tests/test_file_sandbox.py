"""Behavioral checks for the user-visible export boundary; no external APIs."""

from __future__ import annotations

import uuid

import pytest

from app.file_sandbox import FileSandbox


def new_session() -> str:
    return str(uuid.uuid4())


@pytest.mark.parametrize(
    "filename",
    [
        "../secret.txt",
        "..\\secret.txt",
        "/outside.txt",
        "C:\\Windows\\outside.txt",
        "nested/report.txt",
        "nested\\report.txt",
        "report.txt:secret",
        "CON.txt",
        "nul.md",
        "AUX.json",
        "LPT1.csv",
        "report.exe",
        ".env",
        "report.txt.",
        "report.txt ",
    ],
)
def test_exports_reject_paths_and_unsafe_windows_names(tmp_path, filename):
    sandbox = FileSandbox(tmp_path / "exports")
    with pytest.raises((ValueError, PermissionError, FileNotFoundError)):
        sandbox.write_file(new_session(), filename, "私人旅行计划")
    assert not (tmp_path / "secret.txt").exists()


def test_exports_preserve_utf8_and_prevent_unrequested_overwrite(tmp_path):
    sandbox = FileSandbox(tmp_path / "exports")
    session_id = new_session()
    content = "北京至上海\n出发时间：08:30\n天气：晴 ☀"
    sandbox.write_file(session_id, "行程.md", content)
    assert sandbox.resolve_file(session_id, "行程.md").read_text(encoding="utf-8") == content
    with pytest.raises((ValueError, FileExistsError)):
        sandbox.write_file(session_id, "行程.md", "被覆盖的行程")
    assert sandbox.resolve_file(session_id, "行程.md").read_text(encoding="utf-8") == content


def test_exports_are_isolated_between_sessions(tmp_path):
    sandbox = FileSandbox(tmp_path / "exports")
    first, second = new_session(), new_session()
    sandbox.write_file(first, "行程.md", "杭州专属行程")
    sandbox.write_file(second, "行程.md", "成都专属行程")
    assert sandbox.resolve_file(first, "行程.md").read_text(encoding="utf-8") == "杭州专属行程"
    assert sandbox.resolve_file(second, "行程.md").read_text(encoding="utf-8") == "成都专属行程"
    assert len(sandbox.list_files(first)) == 1
    assert len(sandbox.list_files(second)) == 1


@pytest.mark.parametrize("session_id", ["../escape", "not-a-uuid", "", "C:\\Windows"])
def test_exports_reject_invalid_session_directory(tmp_path, session_id):
    sandbox = FileSandbox(tmp_path / "exports")
    with pytest.raises((ValueError, PermissionError, FileNotFoundError)):
        sandbox.write_file(session_id, "report.md", "不得越界")
