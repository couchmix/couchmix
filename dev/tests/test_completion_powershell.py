"""Run the packaged CLI's completer through PowerShell's tab-expansion engine."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


DEV = Path(__file__).resolve().parents[1]
POWERSHELL = shutil.which("pwsh") or shutil.which("powershell")


@unittest.skipUnless(POWERSHELL, "requires PowerShell")
class PowerShellCompletion(unittest.TestCase):
    def test_tab_expansion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            executable = root / "couchmix"
            if os.name == "nt":
                executable = executable.with_suffix(".pyz")
                (root / "couchmix.cmd").write_text(
                    '@"%COUCHMIX_TEST_PYTHON%" "%~dp0couchmix.pyz" %*\n', encoding="ascii")
            subprocess.run([sys.executable, DEV / "build-zipapp.py", "-o", executable], check=True)
            executable.chmod(0o755)
            (root / "completions.ps1").write_bytes(subprocess.check_output(
                [sys.executable, executable, "completion", "powershell"]))
            config = root / "couchmix-dev"
            config.mkdir()
            (config / "consoles.json").write_text(json.dumps(
                {"consoles": {"010203040506": {"name": "Player's テレビ"}}}), encoding="utf-8")

            expected = {
                "couchmix --console 010203040506 ch": "check",
                "couchmix new --agen": "--agents",
                "couchmix fla": "flash",
                "couchmix upd": "update",
                "couchmix flash --board pi": "pi5",
                "couchmix flash --no-p": "--no-prepare",
                "couchmix completion po": "powershell",
                "couchmix use Play": "'Player''s テレビ'",
                "couchmix --console='Play": "'--console=Player''s テレビ'",
                "couchmix forget 010": "010203040506",
                "couchmix input up ri": "right",
            }
            if os.name == "nt":
                expected["couchmix.cmd de"] = "dev"
            # Passing the lines in JSON keeps partially typed quotes literal.
            (root / "commands.json").write_text(json.dumps(list(expected)), encoding="ascii")
            check = root / "check.ps1"
            check.write_text("""
. ./completions.ps1
$results = @{}
foreach ($line in (Get-Content ./commands.json -Raw | ConvertFrom-Json)) {
    $results[$line] = @((TabExpansion2 $line $line.Length).CompletionMatches |
        ForEach-Object { $_.CompletionText })
}
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
ConvertTo-Json $results -Compress
""", encoding="ascii")
            result = subprocess.run(
                [POWERSHELL, "-NonInteractive", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", check],
                cwd=root, env={**os.environ, "PATH": tmp + os.pathsep + os.environ["PATH"],
                               "XDG_CONFIG_HOME": tmp, "COUCHMIX_TEST_PYTHON": sys.executable},
                check=True, capture_output=True)
            matches = json.loads(result.stdout)
            for line, candidate in expected.items():
                with self.subTest(command=line):
                    self.assertIn(candidate, matches[line])
