"""The PhaseGrid CI summary must not hide a benchmark failure."""

import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("bash") and shutil.which("tee"), "requires Bash and tee")
class PhaseGridBenchmarkWorkflowTests(unittest.TestCase):
    def test_summary_pipeline_preserves_benchmark_exit_status(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/ci.yml").read_text(
            encoding="utf-8"
        )
        lines = workflow.splitlines()
        pipeline_indexes = [
            i for i, line in enumerate(lines) if "python -m tools.benchmark_phasegrid " in line
        ]
        self.assertEqual(len(pipeline_indexes), 1)
        index = pipeline_indexes[0]
        self.assertIn('--require-7z --require-zstd | tee -a "$GITHUB_STEP_SUMMARY"', lines[index])
        # Include the benchmark's immediately preceding command, if it is the shell setting.
        start = index - (lines[index - 1].strip() == "set -o pipefail")
        script = "\n".join(line.strip() for line in lines[start : index + 1])
        for producer_status in (0, 23):
            with self.subTest(producer_status=producer_status):
                result = subprocess.run(
                    [
                        "bash", "--noprofile", "--norc", "-e", "-c",
                        'GITHUB_STEP_SUMMARY=/dev/null\n'
                        f'python() {{ printf "%s\\n" benchmark-output; return {producer_status}; }}\n'
                        + script,
                    ],
                    capture_output=True,
                    check=False,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(result.stdout.strip(), "benchmark-output")
                self.assertEqual(result.returncode, producer_status, result.stderr)


class PhasePackStructuredCorpusTests(unittest.TestCase):
    def test_v2_is_deterministic_structured_and_satisfies_benchmark_limits(self):
        import hashlib
        import json

        from tools.phasepack_benchmark_json import CORPUS_VERSION, RECORD_COUNT, corpus_bytes

        payload = corpus_bytes()
        self.assertEqual(CORPUS_VERSION, "phasepack-structured-json-v2")
        self.assertEqual(3106538, len(payload))
        self.assertEqual(
            "bde41d7ba1ced74dae294c1db88b9a1b66c1392948f80dab74c6b90bc06bcc6b",
            hashlib.sha256(payload).hexdigest(),
        )
        parsed = json.loads(payload)
        self.assertEqual(CORPUS_VERSION, parsed["schema"])
        self.assertEqual(RECORD_COUNT, len(parsed["records"]))
        self.assertEqual(RECORD_COUNT, len({row["id"] for row in parsed["records"]}))


class PhaseGridBenchmarkInputsTests(unittest.TestCase):
    def test_default_and_explicit_large_single_file_reach_the_benchmark(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from tools import benchmark_phasegrid as benchmark

        with TemporaryDirectory() as work:
            source = Path(work, "input.bin")
            with source.open("wb") as stream:
                stream.truncate(benchmark.phase_archive.SINGLE_LIMIT)
            with patch("sys.argv", ["benchmark", str(source)]), \
                 patch.object(benchmark.shutil, "which", return_value="/tools/fake"), \
                 patch.object(benchmark, "sample") as sample, patch("builtins.print"):
                benchmark.main()
        samples = {call.args[1]: len(call.args[2]) for call in sample.call_args_list}
        self.assertEqual(samples["large-motif.bin"], 5 * benchmark.MIB)
        self.assertEqual(samples["input.bin"], benchmark.phase_archive.SINGLE_LIMIT)
        self.assertEqual(benchmark.phase_archive.LIMIT, 4 * benchmark.MIB)

    def test_external_input_over_the_single_limit_is_rejected(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from tools import benchmark_phasegrid as benchmark

        with TemporaryDirectory() as work:
            source = Path(work, "input.bin")
            with source.open("wb") as stream:
                stream.truncate(benchmark.phase_archive.SINGLE_LIMIT + 1)
            with patch("sys.argv", ["benchmark", str(source)]), \
                 patch.object(benchmark.shutil, "which", return_value="/tools/fake"), \
                 patch.object(benchmark, "sample") as sample, patch("sys.stderr"):
                with self.assertRaises(SystemExit) as error:
                    benchmark.main()
                self.assertEqual(error.exception.code, 2)
                sample.assert_not_called()
