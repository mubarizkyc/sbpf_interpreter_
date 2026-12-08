"""End-to-end regression tests for the SBPF debugger wrapper."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))

from sbpf_debugger import SbpfDebugger


FIXTURES = Path(__file__).resolve().parent / "fixtures"
PROGRAM = str(FIXTURES / "tessera_v.so")
ACCOUNTS = str(FIXTURES / "tessera_v_swap.json")
TRACE_PROGRAM = "TessVdML9pBGgG9yGks7o4HewRaXVAMuoVj4x83GLQH"


@pytest.fixture(scope="module")
def dbg() -> SbpfDebugger:
    binary_name = "sbpf_interpreter_.exe" if os.name == "nt" else "sbpf_interpreter_"
    release_binary = Path(__file__).resolve().parents[1] / "target" / "release" / binary_name
    return SbpfDebugger(binary_path=os.environ.get("SBPF_INTERPRETER_BIN", str(release_binary)))


def assert_success(result) -> None:
    assert result.success, result.error


class TestCliValidation:
    def test_no_trace_data_without_flags(self, dbg: SbpfDebugger) -> None:
        result = dbg.execute(program=PROGRAM, accounts=ACCOUNTS)

        assert_success(result)
        assert result.syscall_trace == []
        assert result.mem_trace == []
        assert result.insn_trace == []

    def test_invalid_program_path(self, dbg: SbpfDebugger) -> None:
        result = dbg.execute(
            program=str(FIXTURES / "does-not-exist.so"), accounts=ACCOUNTS
        )

        assert result.success is False
        assert result.error is not None

    def test_invalid_accounts_path(self, dbg: SbpfDebugger) -> None:
        result = dbg.execute(
            program=PROGRAM, accounts=str(FIXTURES / "does-not-exist.json")
        )

        assert result.success is False
        assert result.error is not None

    def test_syscalls_requires_trace_program(self, dbg: SbpfDebugger) -> None:
        with pytest.raises(ValueError, match="--trace-program is required"):
            dbg.execute(program=PROGRAM, accounts=ACCOUNTS, trace_syscalls=True)


class TestSyscallsAndCpi:
    def test_has_known_syscalls(self, dbg: SbpfDebugger) -> None:
        result = dbg.trace_syscalls(PROGRAM, ACCOUNTS, TRACE_PROGRAM)

        assert_success(result)
        assert "sol_memcpy_" in {entry.name for entry in result.syscall_trace}

    def test_known_cpi_count(self, dbg: SbpfDebugger) -> None:
        result = dbg.decode_cpi(PROGRAM, ACCOUNTS)

        assert_success(result)
        assert result.cpi_decode_trace is not None
        assert len(result.cpi_decode_trace) == 3


class TestMemoryFilters:
    def test_read_plus_write_equals_all(self, dbg: SbpfDebugger) -> None:
        all_accesses = dbg.trace_memory(PROGRAM, ACCOUNTS, TRACE_PROGRAM)
        reads = dbg.trace_memory(PROGRAM, ACCOUNTS, TRACE_PROGRAM, mem_read=True)
        writes = dbg.trace_memory(PROGRAM, ACCOUNTS, TRACE_PROGRAM, mem_write=True)

        for result in (all_accesses, reads, writes):
            assert_success(result)
        assert len(reads.mem_trace) + len(writes.mem_trace) == len(
            all_accesses.mem_trace
        )

    def test_combined_write_size_account(self, dbg: SbpfDebugger) -> None:
        unfiltered = dbg.trace_memory(PROGRAM, ACCOUNTS, TRACE_PROGRAM)
        result = dbg.trace_memory(
            PROGRAM,
            ACCOUNTS,
            TRACE_PROGRAM,
            mem_write=True,
            mem_size=[8],
            mem_account=0,
        )

        assert_success(unfiltered)
        assert_success(result)
        assert any(
            entry.op == "store" and entry.size == 8 for entry in unfiltered.mem_trace
        )
        assert any(entry.account_idx == 0 for entry in unfiltered.mem_trace)
        expected = [
            entry
            for entry in unfiltered.mem_trace
            if entry.op == "store" and entry.size == 8 and entry.account_idx == 0
        ]
        assert result.mem_trace == expected
        assert all(
            entry.op == "store"
            and entry.size == 8
            and entry.account_idx == 0
            for entry in result.mem_trace
        )


class TestInstructionFilters:
    def test_insn_categories_sum(self, dbg: SbpfDebugger) -> None:
        all_categories = dbg.trace_instructions(PROGRAM, ACCOUNTS, TRACE_PROGRAM)
        call = dbg.trace_instructions(
            PROGRAM, ACCOUNTS, TRACE_PROGRAM, categories=["call"]
        )
        jump = dbg.trace_instructions(
            PROGRAM, ACCOUNTS, TRACE_PROGRAM, categories=["jump"]
        )
        alu = dbg.trace_instructions(
            PROGRAM, ACCOUNTS, TRACE_PROGRAM, categories=["alu"]
        )

        for result in (all_categories, call, jump, alu):
            assert_success(result)
        assert len(call.insn_trace) + len(jump.insn_trace) + len(alu.insn_trace) == len(
            all_categories.insn_trace
        )

    def test_filters_insn_by_pc_range(self, dbg: SbpfDebugger) -> None:
        result = dbg.trace_instructions(
            PROGRAM,
            ACCOUNTS,
            TRACE_PROGRAM,
            categories=["call", "jump", "alu"],
            trace_pc_range=(327, 360),
        )

        assert_success(result)
        assert len(result.insn_trace) == 22
        assert all(327 <= entry.pc <= 360 for entry in result.insn_trace)

    def test_filters_syscalls_by_pc_range(self, dbg: SbpfDebugger) -> None:
        result = dbg.trace_syscalls(
            PROGRAM,
            ACCOUNTS,
            TRACE_PROGRAM,
            trace_pc_range=(20000, 21000),
        )

        assert_success(result)
        assert len(result.syscall_trace) == 1
        assert result.syscall_trace[0].pc == 20351
        assert result.syscall_trace[0].name == "sol_get_clock_sysvar"

    def test_filters_insn_by_function(self, dbg: SbpfDebugger) -> None:
        result = dbg.trace_instructions(
            PROGRAM,
            ACCOUNTS,
            TRACE_PROGRAM,
            categories=["call", "jump", "alu"],
            trace_function=327,
        )

        assert_success(result)
        assert len(result.insn_trace) == 74
        assert sum(entry.function_pc == 327 for entry in result.insn_trace) == 64


class TestAdvancedAnalysis:
    def test_returns_data_flow_for_r0(self, dbg: SbpfDebugger) -> None:
        result = dbg.execute(PROGRAM, ACCOUNTS, trace_data_flow=0)

        assert_success(result)
        assert result.data_flow is not None
        # The historical baseline omitted LDDW instructions. The current
        # tracer includes six LDDW writes to r0 in addition to those 2771.
        assert len(result.data_flow) == 2777
        assert sum(entry.opcode_name == "lddw" for entry in result.data_flow) == 6
        assert sum(entry.opcode_name != "lddw" for entry in result.data_flow) == 2771
        assert all(entry.reg == 0 for entry in result.data_flow)

    def test_opcode_names_are_valid(self, dbg: SbpfDebugger) -> None:
        result = dbg.execute(PROGRAM, ACCOUNTS, trace_data_flow=0)

        assert_success(result)
        assert result.data_flow
        assert all(
            re.fullmatch(r"[a-z][a-z0-9_]*", entry.opcode_name)
            for entry in result.data_flow
        )

    def test_divergence_with_modified_baseline(
        self, dbg: SbpfDebugger, tmp_path: Path
    ) -> None:
        baseline_run = dbg.trace_syscalls(PROGRAM, ACCOUNTS, TRACE_PROGRAM)
        assert_success(baseline_run)
        baseline = {"syscall_trace": baseline_run.raw["syscall_trace"]}
        assert baseline["syscall_trace"]
        baseline["syscall_trace"][0]["result"] = 999999
        modified_baseline = tmp_path / "modified-baseline.json"
        modified_baseline.write_text(json.dumps(baseline), encoding="utf-8")

        result = dbg.execute(
            PROGRAM,
            ACCOUNTS,
            trace_program=TRACE_PROGRAM,
            trace_syscalls=True,
            diff_trace=str(modified_baseline),
        )

        assert_success(result)
        assert result.diff_result is not None
        assert result.diff_result.diverged is True
        assert result.diff_result.first_divergence_index == 0
        assert result.diff_result.trace_type == "syscall"


class TestRegisterSnapshots:
    def test_returns_reg_snapshots(self, dbg: SbpfDebugger) -> None:
        result = dbg.trace_regs_at_pc(PROGRAM, ACCOUNTS, [17300])

        assert_success(result)
        assert result.reg_snapshots is not None
        assert len(result.reg_snapshots) == 1
        snapshot = result.reg_snapshots[0]
        assert len(snapshot.regs) == 12
        assert snapshot.regs[11] == 17300
        assert snapshot.regs[10] > 0
