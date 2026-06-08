from __future__ import annotations

from typing import Any


FROM_SCRATCH_CANDIDATE_CAPABILITIES: dict[str, dict[str, Any]] = {
    "from_scratch_aes_iterative_core": {
        "algorithmic_frontier": "from_scratch_aes",
        "microarchitecture_family": "round_iterative",
        "sbox_ports": 16,
        "key_schedule_mode": "expanded_round_keys",
        "mixcolumns_mode": "round_parallel",
        "resource_backend": "case_lutrom",
    },
    "from_scratch_aes_keyseq_core": {
        "algorithmic_frontier": "from_scratch_aes",
        "microarchitecture_family": "key_sequential",
        "sbox_ports": 16,
        "key_schedule_mode": "sequential_expansion",
        "mixcolumns_mode": "round_parallel",
        "resource_backend": "case_lutrom",
    },
    "from_scratch_aes_wordserial_core": {
        "algorithmic_frontier": "from_scratch_aes",
        "microarchitecture_family": "word_serial_sbox",
        "sbox_ports": 4,
        "key_schedule_mode": "sequential_expansion",
        "mixcolumns_mode": "round_parallel",
        "resource_backend": "case_lutrom",
    },
    "from_scratch_aes_rolling_key_core": {
        "algorithmic_frontier": "from_scratch_aes",
        "microarchitecture_family": "rolling_key",
        "sbox_ports": 16,
        "key_schedule_mode": "rolling_live_key",
        "mixcolumns_mode": "round_parallel",
        "resource_backend": "case_lutrom",
    },
    "from_scratch_aes_rolling_wordserial_core": {
        "algorithmic_frontier": "from_scratch_aes",
        "microarchitecture_family": "rolling_key_word_serial_sbox",
        "sbox_ports": 4,
        "key_schedule_mode": "rolling_live_key",
        "mixcolumns_mode": "round_parallel",
        "resource_backend": "case_lutrom",
    },
    "from_scratch_aes_rolling_byteserial_core": {
        "algorithmic_frontier": "from_scratch_aes",
        "microarchitecture_family": "rolling_key_byte_serial_sbox",
        "sbox_ports": 1,
        "key_schedule_mode": "rolling_live_key",
        "mixcolumns_mode": "round_parallel",
        "resource_backend": "case_lutrom",
    },
    "from_scratch_aes_rolling_wordserial_colserial_core": {
        "algorithmic_frontier": "from_scratch_aes",
        "microarchitecture_family": "rolling_key_word_serial_sbox",
        "sbox_ports": 4,
        "key_schedule_mode": "rolling_live_key",
        "mixcolumns_mode": "column_serial",
        "resource_backend": "case_lutrom",
    },
    "from_scratch_aes_single_sbox_core": {
        "algorithmic_frontier": "from_scratch_aes",
        "microarchitecture_family": "single_sbox",
        "sbox_ports": 1,
        "key_schedule_mode": "shared_single_sbox",
        "mixcolumns_mode": "round_parallel",
        "resource_backend": "case_lutrom",
    },
    "from_scratch_aes_single_sbox_colserial_core": {
        "algorithmic_frontier": "from_scratch_aes",
        "microarchitecture_family": "single_sbox",
        "sbox_ports": 1,
        "key_schedule_mode": "shared_single_sbox",
        "mixcolumns_mode": "column_serial",
        "resource_backend": "case_lutrom",
    },
    "from_scratch_aes_true_single_sbox_core": {
        "algorithmic_frontier": "from_scratch_aes",
        "microarchitecture_family": "true_single_sbox",
        "sbox_ports": 1,
        "key_schedule_mode": "shared_single_sbox",
        "mixcolumns_mode": "round_parallel",
        "resource_backend": "dual_table_lutrom",
    },
    "from_scratch_aes_true_single_sbox_mode_core": {
        "algorithmic_frontier": "from_scratch_aes",
        "microarchitecture_family": "true_single_sbox",
        "sbox_ports": 1,
        "key_schedule_mode": "shared_single_sbox",
        "mixcolumns_mode": "round_parallel",
        "resource_backend": "mode_addressed_lutrom",
    },
    "from_scratch_aes_true_single_sbox_mode_split_core": {
        "algorithmic_frontier": "from_scratch_aes",
        "microarchitecture_family": "true_single_sbox",
        "sbox_ports": 1,
        "key_schedule_mode": "shared_single_sbox",
        "mixcolumns_mode": "round_parallel",
        "resource_backend": "split_decode_lutrom",
    },
    "from_scratch_aes_composite_field_sbox_core": {
        "algorithmic_frontier": "from_scratch_aes",
        "microarchitecture_family": "true_single_sbox",
        "sbox_ports": 1,
        "key_schedule_mode": "shared_single_sbox",
        "mixcolumns_mode": "round_parallel",
        "resource_backend": "composite_field_logic",
    },
    "from_scratch_aes_true_single_sbox_mode_rolling_prune_core": {
        "algorithmic_frontier": "from_scratch_aes",
        "microarchitecture_family": "true_single_sbox",
        "sbox_ports": 1,
        "key_schedule_mode": "rolling_pruned_live_key",
        "mixcolumns_mode": "round_parallel",
        "resource_backend": "mode_addressed_lutrom",
    },
    "from_scratch_aes_single_sbox_mode_core": {
        "algorithmic_frontier": "from_scratch_aes",
        "microarchitecture_family": "single_sbox",
        "sbox_ports": 1,
        "key_schedule_mode": "shared_single_sbox",
        "mixcolumns_mode": "round_parallel",
        "resource_backend": "mode_addressed_lutrom",
    },
    "from_scratch_aes_single_sbox_mode_split_core": {
        "algorithmic_frontier": "from_scratch_aes",
        "microarchitecture_family": "single_sbox",
        "sbox_ports": 1,
        "key_schedule_mode": "shared_single_sbox",
        "mixcolumns_mode": "round_parallel",
        "resource_backend": "split_decode_lutrom",
    },
}


FROM_SCRATCH_AXIS_CAPABILITIES: dict[str, dict[str, Any]] = {
    "from_scratch_composite_field_sbox": {
        "algorithmic_frontier": "from_scratch_aes",
        "runnable": True,
        "candidate_kind": "from_scratch_aes_composite_field_sbox_core",
        "nearest_existing_generators": [
            "from_scratch_aes_true_single_sbox_mode_core",
            "from_scratch_aes_true_single_sbox_core",
        ],
    },
    "from_scratch_key_schedule_register_prune": {
        "algorithmic_frontier": "from_scratch_aes",
        "runnable": True,
        "candidate_kind": "from_scratch_aes_true_single_sbox_mode_rolling_prune_core",
        "nearest_existing_generators": [
            "from_scratch_aes_rolling_key_core",
            "from_scratch_aes_true_single_sbox_mode_core",
        ],
    },
    "from_scratch_datapath_word_serial_sbox": {
        "algorithmic_frontier": "from_scratch_aes",
        "runnable": True,
        "candidate_kind": "from_scratch_aes_rolling_wordserial_core",
        "nearest_existing_generators": [
            "from_scratch_aes_rolling_wordserial_core",
            "from_scratch_aes_wordserial_core",
        ],
    },
    "from_scratch_datapath_byte_serial_sbox": {
        "algorithmic_frontier": "from_scratch_aes",
        "runnable": True,
        "candidate_kind": "from_scratch_aes_rolling_byteserial_core",
        "nearest_existing_generators": [
            "from_scratch_aes_rolling_byteserial_core",
            "from_scratch_aes_rolling_wordserial_core",
        ],
    },
    "from_scratch_mixcolumns_column_serial": {
        "algorithmic_frontier": "from_scratch_aes",
        "runnable": True,
        "candidate_kind": "from_scratch_aes_rolling_wordserial_colserial_core",
        "nearest_existing_generators": [
            "from_scratch_aes_rolling_wordserial_colserial_core",
            "from_scratch_aes_single_sbox_colserial_core",
        ],
    },
}


def candidate_capability(kind_or_name: str) -> dict[str, Any]:
    kind = _normalize_candidate_kind(kind_or_name)
    capability = dict(FROM_SCRATCH_CANDIDATE_CAPABILITIES.get(kind) or {})
    if not capability:
        return {"kind": kind, "runnable": False}
    capability["kind"] = kind
    capability["runnable"] = True
    return capability


def recommended_axis_capability(axis: str) -> dict[str, Any]:
    capability = dict(FROM_SCRATCH_AXIS_CAPABILITIES.get(axis) or {})
    if not capability:
        return {"axis": axis, "runnable": False, "missing_generator_kind": ""}
    capability["axis"] = axis
    return capability


def runnable_from_scratch_kinds() -> set[str]:
    return set(FROM_SCRATCH_CANDIDATE_CAPABILITIES)


def _normalize_candidate_kind(kind_or_name: str) -> str:
    value = str(kind_or_name or "")
    if value.startswith("controller_"):
        return value[len("controller_") :]
    return value
