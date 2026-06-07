from pathlib import Path

from icer_agent.cic_flow import CicFlowController, _looks_like_dc_error
from icer_agent.eda_runner import EdaRunResult
from icer_agent.llm import Message
from icer_agent.pdf_reader import PdfExtraction


class FakePdfReader:
    def extract(self, pdf_path: Path) -> PdfExtraction:
        return PdfExtraction(
            text="CIC filters use integrators, decimation, and comb stages.",
            manifest={
                "source_path": str(pdf_path),
                "allowed_pages": [22, 23, 24, 25],
                "blocked_pages": [27, 28, 29, 30, 31, 32, 33],
                "extracted_pages": [22],
            },
        )


class FakeCicProvider:
    def complete(self, messages: list[Message], *, temperature: float = 0.1) -> str:
        content = "\n".join(message["content"] for message in messages)
        if "Generate a CIC design specification" in content:
            return "N=3, R=64 CIC. Input is 1-bit. Output is 19-bit. Uses clk and rst_n synchronous datapath."
        if "microarchitecture notes" in content:
            return "Three integrators at input clock, decimate every 64 cycles, three comb stages."
        if "Generate synthesizable Verilog RTL" in content:
            return "```verilog\nmodule cic_filter(input clk, input rst_n, input in, output [18:0] out); assign out = 19'd0; endmodule\n```"
        if "Generate a SystemVerilog testbench" in content:
            return "```systemverilog\nmodule tb_cic_filter; logic clk; logic rst_n; logic in; wire [18:0] out; cic_filter dut(.clk(clk), .rst_n(rst_n), .in(in), .out(out)); initial begin $display(\"PASS\"); end initial if (0) $fatal(1); endmodule\n```"
        if "Generate a Python reference model" in content:
            return "```python\nprint('reference')\n```"
        if "Generate an SDC" in content:
            return "```tcl\ncreate_clock -period 10 [get_ports clk]\n```"
        raise AssertionError(content)


def test_cic_flow_dry_run_generates_artifacts_without_eda(tmp_path):
    controller = CicFlowController(
        provider=FakeCicProvider(),
        run_root=tmp_path / "runs",
        pdf_reader=FakePdfReader(),
    )

    record = controller.run(pdf_path=tmp_path / "guide.pdf", run_eda=False)
    run_dir = Path(record["run_dir"])

    assert (run_dir / "source_manifest.json").exists()
    assert (run_dir / "spec" / "cic_spec.md").exists()
    assert (run_dir / "rtl" / "cic_filter.v").exists()
    assert (run_dir / "tb" / "tb_cic_filter.sv").exists()
    assert (run_dir / "models" / "cic_reference.py").exists()
    assert (run_dir / "constraints" / "cic_filter.sdc").exists()
    assert (run_dir / "scripts" / "run_vcs.sh").exists()
    assert (run_dir / "design_passport.json").exists()
    assert record["final_status"] == "artifacts_generated"


def test_cic_flow_writes_shell_scripts_with_lf(tmp_path):
    controller = CicFlowController(
        provider=FakeCicProvider(),
        run_root=tmp_path / "runs",
        pdf_reader=FakePdfReader(),
    )

    record = controller.run(pdf_path=tmp_path / "guide.pdf", run_eda=False)
    script = Path(record["run_dir"]) / "scripts" / "run_vcs.sh"

    assert b"\r\n" not in script.read_bytes()


def test_cic_flow_falls_back_to_agent_rtl_when_llm_rtl_is_empty(tmp_path):
    class EmptyRtlProvider(FakeCicProvider):
        def complete(self, messages: list[Message], *, temperature: float = 0.1) -> str:
            content = "\n".join(message["content"] for message in messages)
            if "Generate synthesizable Verilog RTL" in content:
                raise RuntimeError("Model returned an empty response.")
            return super().complete(messages, temperature=temperature)

    controller = CicFlowController(
        provider=EmptyRtlProvider(),
        run_root=tmp_path / "runs",
        pdf_reader=FakePdfReader(),
    )

    record = controller.run(pdf_path=tmp_path / "guide.pdf", run_eda=False)
    run_dir = Path(record["run_dir"])
    rtl = (run_dir / "rtl" / "cic_filter.v").read_text()
    passport = (run_dir / "design_passport.json").read_text()

    assert "decim_count == 6'd63" in rtl
    assert "rtl_llm_fallback" in passport


def test_dc_error_detector_catches_nonfatal_dc_error_lines():
    assert _looks_like_dc_error("Error: Cannot find the specified driving cell in memory. (UID-993)")
    assert not _looks_like_dc_error("Warning: timing report contains estimated data")


def test_cic_flow_records_runtime_metrics_from_eda(tmp_path):
    class FakeEdaRunner:
        def upload_project(self, *, local_dir: Path, remote_workdir: str) -> None:
            pass

        def run_remote_script(self, *, remote_workdir: str, script_path: str, log_path: Path, stage: str) -> EdaRunResult:
            if stage == "front_sim":
                text = "PASS checks=1280 final_out=42\n$finish at simulation time 99\n"
            elif stage == "lint":
                text = "Reported Messages:         0 Fatals,    0 Errors,      0 Warnings,      2 Infos\n"
            else:
                text = "Optimization Complete\n"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text(text, encoding="utf-8")
            return EdaRunResult(stage=stage, passed=True, command=f"run {stage}", log_path=log_path, stdout=text, stderr="", returncode=0)

        def download_project_results(self, *, local_dir: Path, remote_workdir: str) -> None:
            reports = local_dir / "reports"
            outputs = local_dir / "outputs"
            reports.mkdir(exist_ok=True)
            outputs.mkdir(exist_ok=True)
            (reports / "area.rpt").write_text("Number of cells: 10\nTotal cell area: 20.5\n", encoding="utf-8")
            (reports / "timing.rpt").write_text("slack (MET) 1.25\n", encoding="utf-8")
            (outputs / "cic_filter_mapped.v").write_text("module cic_filter; endmodule\n", encoding="utf-8")
            (outputs / "cic_filter.sdc").write_text("create_clock\n", encoding="utf-8")
            (outputs / "cic_filter.sdf").write_text("(DELAYFILE)\n", encoding="utf-8")

    controller = CicFlowController(
        provider=FakeCicProvider(),
        run_root=tmp_path / "runs",
        pdf_reader=FakePdfReader(),
        eda_runner=FakeEdaRunner(),
    )

    record = controller.run(pdf_path=tmp_path / "guide.pdf", run_eda=True)
    passport = (Path(record["run_dir"]) / "design_passport.json").read_text(encoding="utf-8")

    assert '"checks": 1280' in passport
    assert '"warnings": 0' in passport
    assert '"cell_area": 20.5' in passport
    assert '"wns_ns": 1.25' in passport
    assert '"passed": true' in passport
