"""Generated contracts are deterministic and current (SPEC-01 acceptance, `make gen-check`)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from lanyard_contracts.codegen import SCHEMA_FILE, ZOD_FILE, find_drift, render_all, write_all
from lanyard_contracts.codegen.__main__ import main
from lanyard_contracts.codegen.registry import exported_models
from lanyard_contracts.common import ContractModel
from pydantic import create_model

REPO_ROOT = Path(__file__).resolve().parents[3]

_RENDER_SCHEMA = (
    "import sys\n"
    "from lanyard_contracts.codegen import SCHEMA_FILE, render_all\n"
    "sys.stdout.write(render_all()[SCHEMA_FILE])\n"
)


def _repo_layout(root: Path) -> None:
    (root / "packages" / "contracts").mkdir(parents=True)


def test_committed_generated_files_are_current() -> None:
    drift = find_drift(REPO_ROOT, render_all())
    assert not drift, f"run `make gen`: stale generated files {[str(p) for p in drift]}"


def test_schema_export_is_deterministic() -> None:
    first, second = render_all(), render_all()
    assert first == second
    for seed in ("0", "12345"):
        result = subprocess.run(  # noqa: S603 - the current interpreter, fixed arguments
            [sys.executable, "-c", _RENDER_SCHEMA],
            capture_output=True,
            text=True,
            check=True,
            env={**os.environ, "PYTHONHASHSEED": seed},
        )
        assert result.stdout == first[SCHEMA_FILE]


def test_changing_a_model_without_regenerating_is_drift(tmp_path: Path) -> None:
    write_all(tmp_path, render_all())
    assert find_drift(tmp_path, render_all()) == []

    changed = create_model("SurpriseModel", __base__=ContractModel, added=(int, ...))
    drift = find_drift(tmp_path, render_all([*exported_models(), changed]))
    assert SCHEMA_FILE in drift
    assert ZOD_FILE in drift


def test_gen_check_command_fails_on_drift_and_passes_after_gen(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _repo_layout(tmp_path)
    root = ["--root", str(tmp_path)]
    assert main(["--check", *root]) == 1
    assert "make gen" in capsys.readouterr().err

    assert main(root) == 0
    assert main(["--check", *root]) == 0

    stale = tmp_path / ZOD_FILE
    stale.write_text(stale.read_text(encoding="utf-8") + "// edited by hand\n", encoding="utf-8")
    leftover = tmp_path / SCHEMA_FILE.parent / "old.schema.json"
    leftover.write_text("{}\n", encoding="utf-8")
    assert main(["--check", *root]) == 1
    err = capsys.readouterr().err
    assert str(ZOD_FILE) in err
    assert "old.schema.json" in err

    assert main(root) == 0
    assert not leftover.exists()
    assert main(["--check", *root]) == 0


def test_gen_refuses_a_directory_that_is_not_the_repository(tmp_path: Path) -> None:
    assert main(["--root", str(tmp_path)]) == 2
