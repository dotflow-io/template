import compileall
import itertools
import json
import os
import subprocess
import sys
import tomllib
from importlib.metadata import version
from pathlib import Path

import jinja2
import pytest
from cookiecutter.main import cookiecutter

ROOT = Path(__file__).resolve().parents[1]
CHOICES = json.loads((ROOT / "cookiecutter.json").read_text(encoding="utf-8"))
REGISTRY = json.loads(
    (ROOT / "cloud" / "registry.json").read_text(encoding="utf-8")
)["platforms"]
OPTIONS = ["storage", "scheduler", "execution_mode", "retry", "checkpoint"]
COMBINATIONS = [
    dict(zip(OPTIONS, values, strict=True))
    for values in itertools.product(*(CHOICES[name] for name in OPTIONS))
]
HANDLERS = sorted(ROOT.glob("cloud/*/handler.py"))


def render(tmp_path: Path, **context: str) -> Path:
    return Path(
        cookiecutter(
            str(ROOT),
            no_input=True,
            output_dir=str(tmp_path),
            extra_context={"cloud": "none", **context},
            default_config=True,
        )
    )


def run(project: Path, *args: str) -> None:
    result = subprocess.run(
        [sys.executable, *args],
        cwd=project,
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "context", COMBINATIONS, ids=lambda c: "-".join(c.values())
)
def test_every_option_renders_valid_python(tmp_path, context):
    project = render(tmp_path, **context)

    for source in project.rglob("*.py"):
        compile(source.read_text(encoding="utf-8"), str(source), "exec")
    tomllib.loads((project / "pyproject.toml").read_text(encoding="utf-8"))


def test_rendered_projects_pass_pyflakes(tmp_path):
    for index, context in enumerate(COMBINATIONS):
        render(tmp_path / str(index), **context)

    run(
        tmp_path,
        "-m",
        "ruff",
        "check",
        "--isolated",
        "--select=E9,F",
        ".",
    )


@pytest.mark.parametrize("retry", CHOICES["retry"])
def test_generated_test_suite_passes(tmp_path, retry):
    project = render(tmp_path, retry=retry)

    run(project, "-m", "pytest", "-q", "tests")


@pytest.mark.parametrize("storage", ["default", "file"])
@pytest.mark.parametrize("checkpoint", CHOICES["checkpoint"])
def test_generated_workflow_runs(tmp_path, storage, checkpoint):
    project = render(tmp_path, storage=storage, checkpoint=checkpoint)

    run(project, "-m", "my_pipeline.workflow")


def test_tested_dotflow_is_the_one_the_template_installs(tmp_path):
    project = render(tmp_path)
    metadata = tomllib.loads(
        (project / "pyproject.toml").read_text(encoding="utf-8")
    )

    assert metadata["project"]["dependencies"] == [
        f"dotflow=={version('dotflow')}"
    ]


@pytest.mark.parametrize("handler", HANDLERS, ids=lambda p: p.parent.name)
def test_cloud_handler_renders_valid_python(handler):
    source = handler.read_text(encoding="utf-8")
    rendered = jinja2.Template(source, undefined=jinja2.StrictUndefined)

    compile(rendered.render(MODULE_NAME="my_pipeline"), str(handler), "exec")


def test_registry_lists_only_files_that_exist():
    missing = [
        f"{platform}/{name}"
        for platform, entry in REGISTRY.items()
        for name in entry["files"]
        if not (ROOT / "cloud" / platform / name).is_file()
    ]

    assert not missing


def test_every_cloud_choice_is_registered():
    assert set(CHOICES["cloud"]) - {"none"} <= set(REGISTRY)


def test_hooks_compile():
    assert compileall.compile_dir(ROOT / "hooks", quiet=1, force=True)


class Response:
    def __init__(self, content: bytes):
        self.content = content

    def read(self) -> bytes:
        return self.content


def local_urlopen(url: str, **_: float) -> Response:
    """Serve the files the hook downloads from this checkout."""
    relative = url.split("/master/cloud/", 1)[1]
    return Response((ROOT / "cloud" / relative).read_bytes())


@pytest.mark.parametrize("cloud", [c for c in CHOICES["cloud"] if c != "none"])
def test_hook_writes_the_cloud_files(tmp_path, monkeypatch, cloud):
    source = (ROOT / "hooks" / "post_gen_project.py").read_text(
        encoding="utf-8"
    )
    hook = jinja2.Template(source).render(
        cookiecutter={
            "cloud": cloud,
            "project_name": "my_pipeline",
            "module_name": "my_pipeline",
        }
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("urllib.request.urlopen", local_urlopen)
    monkeypatch.setattr("builtins.input", lambda _: "")

    exec(compile(hook, "post_gen_project.py", "exec"), {})

    for name in REGISTRY[cloud]["files"]:
        content = (tmp_path / name).read_text()
        assert "{{MODULE_NAME}}" not in content
        assert "{{PROJECT_NAME}}" not in content
