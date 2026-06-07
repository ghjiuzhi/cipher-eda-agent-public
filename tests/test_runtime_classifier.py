from icer_agent.runtime.classifier import FailureClass, classify_failure
from icer_agent.runtime.repair import RepairAction, choose_repair_action
from icer_agent.runtime.stage import RepairPolicy, StageSpec


def test_classifier_distinguishes_tool_failures():
    assert classify_failure("front_sim", "Syntax error token is wire") == FailureClass.SYNTAX_ERROR
    assert classify_failure("front_sim", "FAIL Mismatch output 3 expected=1 got=0") == FailureClass.FUNCTIONAL_MISMATCH
    assert classify_failure("lint", "Reported Messages: 0 Fatals, 2 Errors, 1 Warnings") == FailureClass.LINT_ERROR
    assert classify_failure("dc_synth", "slack (VIOLATED) -0.13") == FailureClass.TIMING_VIOLATION
    assert classify_failure("dc_synth", "Error: Cannot find the specified driving cell") == FailureClass.CONSTRAINT_ERROR
    assert classify_failure("front_sim", "Failed to obtain license") == FailureClass.LICENSE_FAILURE
    assert classify_failure("vivado_synth", "Vivado batch timed out after 7s") == FailureClass.TOOL_TIMEOUT


def test_repair_policy_maps_failure_to_editable_artifacts():
    front_sim = StageSpec(
        name="front_sim",
        inputs=[],
        outputs=[],
        allowed_reads=[],
        allowed_writes=["rtl", "tb"],
        gate="vcs_pass",
        repair_policy=RepairPolicy(max_attempts=2, editable_artifacts=["rtl", "tb"]),
    )
    dc = StageSpec(
        name="dc_synth",
        inputs=[],
        outputs=[],
        allowed_reads=[],
        allowed_writes=["rtl", "constraints"],
        gate="dc_pass",
        repair_policy=RepairPolicy(max_attempts=1, editable_artifacts=["rtl", "constraints"]),
    )

    assert choose_repair_action(front_sim, FailureClass.SYNTAX_ERROR).kind == "repair_rtl"
    assert choose_repair_action(front_sim, FailureClass.FUNCTIONAL_MISMATCH).kind == "protocol_repair_same_direction"
    assert choose_repair_action(dc, FailureClass.CONSTRAINT_ERROR).kind == "repair_constraints"
    assert choose_repair_action(dc, FailureClass.TIMING_VIOLATION).kind == "qor_repair_rtl_or_constraints"
    assert choose_repair_action(dc, FailureClass.LICENSE_FAILURE) == RepairAction(kind="stop_infrastructure", editable_artifacts=[])
    assert choose_repair_action(dc, FailureClass.TOOL_TIMEOUT) == RepairAction(kind="stop_infrastructure", editable_artifacts=[])


def test_classify_vivado_project_setup_error_as_infrastructure_failure():
    log = "ERROR: [Common 17-53] User Exception: The current project is in-memory."

    assert classify_failure("front_sim", log) == FailureClass.INFRASTRUCTURE_FAILURE


def test_classify_vivado_elaboration_errors_as_repairable_rtl_failures():
    assert classify_failure("front_sim", "ERROR: [VRFC 10-2063] Module <aes_state_reg> not found") == FailureClass.ELABORATION_ERROR
    assert classify_failure("front_sim", "ERROR: [VRFC 10-3180] cannot find port 'ready_o' on this module") == FailureClass.INTERFACE_ERROR
    assert classify_failure("front_sim", "ERROR: [XSIM 43-3322] Static elaboration of top level Verilog design unit(s) failed") == FailureClass.ELABORATION_ERROR


def test_classify_differential_testbench_errors_as_functional_mismatch():
    assert classify_failure("front_sim", "$error AES differential mismatch") == FailureClass.FUNCTIONAL_MISMATCH
    assert classify_failure("front_sim", "candidate timeout waiting for ready_o") == FailureClass.FUNCTIONAL_MISMATCH
    assert classify_failure("front_sim", "candidate output contains X/Z") == FailureClass.FUNCTIONAL_MISMATCH


def test_classify_xsim_run_all_timeout_as_functional_timeout():
    log = "INFO: [USF-XSim-97] XSim simulation ran for 1000ns\n# run all\nVivado batch timed out after 1800s"

    assert classify_failure("front_sim", log) == FailureClass.FUNCTIONAL_TIMEOUT


def test_classify_differential_mismatch_before_launch_simulation_wrapper_error():
    log = "ERROR: [Common 17-39] 'launch_simulation' failed due to earlier errors.\nFatal: AES differential mismatch decrypt=0 expected=1 got=2"

    assert classify_failure("front_sim", log) == FailureClass.FUNCTIONAL_MISMATCH


def test_repair_policy_maps_vivado_elaboration_errors_to_rtl_repair():
    front_sim = StageSpec(
        name="front_sim",
        inputs=[],
        outputs=[],
        allowed_reads=[],
        allowed_writes=["rtl", "tb", "models"],
        gate="simulation_pass",
        repair_policy=RepairPolicy(max_attempts=2, editable_artifacts=["rtl", "tb", "models"]),
    )

    assert choose_repair_action(front_sim, FailureClass.ELABORATION_ERROR).kind == "repair_rtl"
    assert choose_repair_action(front_sim, FailureClass.INTERFACE_ERROR).kind == "repair_rtl"


def test_repair_policy_maps_functional_timeout_to_rtl_tb_audit():
    front_sim = StageSpec(
        name="front_sim",
        inputs=[],
        outputs=[],
        allowed_reads=[],
        allowed_writes=["rtl", "tb", "models"],
        gate="simulation_pass",
        repair_policy=RepairPolicy(max_attempts=2, editable_artifacts=["rtl", "tb", "models"]),
    )

    assert choose_repair_action(front_sim, FailureClass.FUNCTIONAL_TIMEOUT).kind == "protocol_repair_same_direction"
