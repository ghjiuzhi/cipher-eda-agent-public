from pathlib import Path

from icer_agent.passport import DesignPassport


def test_passport_records_step_and_writes_json(tmp_path):
    passport = DesignPassport(run_dir=tmp_path, flow="cic")

    passport.record_step(
        stage="spec",
        status="passed",
        inputs=["principle_excerpt.txt"],
        outputs=["spec/cic_spec.md"],
        command=None,
        log_path=None,
        summary="Spec generated from allowed PDF pages.",
        metrics={"required_items": 5},
        failure_class=None,
        repair_action=None,
        stage_policy={"human_gate": True},
    )
    path = passport.write()

    assert path == tmp_path / "design_passport.json"
    text = path.read_text(encoding="utf-8")
    assert '"flow": "cic"' in text
    assert '"stage": "spec"' in text
    assert '"status": "passed"' in text
    assert '"metrics"' in text
    assert '"required_items": 5' in text
    assert '"human_gate": true' in text
