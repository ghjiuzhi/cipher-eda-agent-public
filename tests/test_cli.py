from pathlib import Path

from icer_agent import __main__ as cli


def test_cli_cic_flow_invokes_controller(monkeypatch, tmp_path, capsys):
    calls = {}

    class FakeProvider:
        pass

    class FakeController:
        def __init__(self, *, provider, run_root, eda_runner=None):
            calls["provider"] = provider
            calls["run_root"] = run_root
            calls["eda_runner"] = eda_runner

        def run(self, *, pdf_path, run_eda):
            calls["pdf_path"] = pdf_path
            calls["run_eda"] = run_eda
            return {"final_status": "artifacts_generated", "run_dir": "runs/cic/test"}

    monkeypatch.setattr(cli, "MockCicProvider", lambda: FakeProvider())
    monkeypatch.setattr(cli, "CicFlowController", FakeController)

    code = cli.main(["cic-flow", "--pdf", str(tmp_path / "guide.pdf"), "--provider", "mock", "--skip-eda"])

    assert code == 0
    assert calls["pdf_path"] == tmp_path / "guide.pdf"
    assert calls["run_eda"] is False
    assert "artifacts_generated" in capsys.readouterr().out


def test_cli_run_project_invokes_project_controller(monkeypatch, tmp_path, capsys):
    calls = {}

    class FakeProjectController:
        def __init__(self, *, config_path, provider=None, focus_candidates=None):
            calls["config_path"] = config_path
            calls["provider"] = provider
            calls["focus_candidates"] = focus_candidates

        def run(self, *, dry_run):
            calls["dry_run"] = dry_run
            return {"final_status": "dry_run_ready", "run_dir": "runs/aes/test"}

    class FakeProvider:
        pass

    monkeypatch.setattr(cli, "ProjectFlowController", FakeProjectController)
    monkeypatch.setattr(cli, "MockAesProvider", lambda: FakeProvider())

    config = tmp_path / "project.yaml"
    code = cli.main(["run-project", str(config), "--provider", "mock", "--dry-run", "--focus-candidate", "bramdrv_top_output_keyext_serial"])

    assert code == 0
    assert calls["config_path"] == config
    assert isinstance(calls["provider"], FakeProvider)
    assert calls["focus_candidates"] == ["bramdrv_top_output_keyext_serial"]
    assert calls["dry_run"] is True
    assert "dry_run_ready" in capsys.readouterr().out


def test_cli_run_project_completed_status_is_success(monkeypatch, tmp_path):
    class FakeProjectController:
        def __init__(self, *, config_path, provider=None, focus_candidates=None):
            pass

        def run(self, *, dry_run):
            return {"final_status": "completed", "run_dir": "runs/aes/test"}

    monkeypatch.setattr(cli, "ProjectFlowController", FakeProjectController)

    code = cli.main(["run-project", str(tmp_path / "project.yaml")])

    assert code == 0
