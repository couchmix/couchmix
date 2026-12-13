"""Offline release and installer checks. PowerShell tests also run with pwsh on Unix."""
import hashlib
import io
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import venv
import zipapp
import zipfile
from unittest.mock import patch


DEV = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEV))
render = runpy.run_path(str(DEV / "render-installers.py"))["render"]
install_smoke = runpy.run_path(str(DEV / "tests/install-smoke.py"))
POWERSHELL = shutil.which("pwsh") or shutil.which("powershell")

# Stand in for the Windows API when running the installer offline, including on Unix.
WINDOWS_API = r"""
Add-Type -Namespace Couchmix -Name NativeHost -MemberDefinition @'
public static bool IsWow64Process2(System.IntPtr handle, out ushort process, out ushort native) {
    process = ushort.Parse(System.Environment.GetEnvironmentVariable("FIXTURE_PROCESS"));
    native = ushort.Parse(System.Environment.GetEnvironmentVariable("FIXTURE_MACHINE"));
    return true;
}
'@
"""


class Installers(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "game developer"
        self.root.mkdir()
        self.dist = self.root / "dist"
        self.dist.mkdir()
        src = self.root / "src"
        src.mkdir()
        (src / "__main__.py").write_text("print('Couchmix fixture')\n")
        self.app = self.dist / "couchmix.pyz"
        zipapp.create_archive(src, self.app, interpreter="/usr/bin/env python3")
        render("v1.2.3", self.dist)

    def test_pins(self):
        digest = hashlib.sha256(self.app.read_bytes()).hexdigest()
        installers = {"install.sh", "install.ps1"}
        self.assertEqual({p.name for p in self.dist.iterdir()}, installers | {self.app.name})
        for name in installers:
            installer = (self.dist / name).read_text()
            self.assertIn(digest, installer)
            self.assertIn("v1.2.3", installer)
            self.assertNotIn("@COUCHMIX_", installer)
        with self.assertRaises(ValueError):
            render("latest", self.dist)
        with self.assertRaisesRegex(ValueError, "OWNER/REPO"):
            render("v1.2.3", self.dist, "company/../private")

    @unittest.skipUnless(os.name == "posix", "requires sh")
    def test_website_installer(self):
        script = (DEV.parent / "sites/couchmix.gg/public/install.sh").read_bytes()
        curl = self.root / "curl"
        curl.write_text(
            '#!/bin/sh\nset -eu\n'
            'test "$6" = "https://github.com/couchmix/couchmix/releases/latest/download/install.sh"\n'
            'test "$7" = "-o"\n'
            'cp "$COUCHMIX_ARTIFACT_DIR/install.sh" "$8"\n'
            'exit "$DOWNLOAD_STATUS"\n'
        )
        curl.chmod(0o755)
        env = dict(HOME=str(self.root), TMPDIR=str(self.root), COUCHMIX_ARTIFACT_DIR=str(self.dist),
                   PATH=os.pathsep.join([str(self.root), str(Path(sys.executable).parent), os.defpath]))
        cli = self.root / ".local/bin/couchmix"
        # A failed curl can leave a file on disk. It must never reach sh.
        failed = subprocess.run(["sh"], input=script, env=dict(env, DOWNLOAD_STATUS="18"))
        self.assertEqual(failed.returncode, 18)
        self.assertFalse(cli.exists())
        self.assertFalse(list(self.root.glob("couchmix-install.*")))
        subprocess.run(["sh"], input=script, env=dict(env, DOWNLOAD_STATUS="0"),
                       check=True, stdout=subprocess.PIPE)
        self.assertEqual(subprocess.check_output([cli], env=env), b"Couchmix fixture\n")
        self.assertFalse(list(self.root.glob("couchmix-install.*")))

    @unittest.skipUnless(os.name == "posix", "requires sh")
    def test_unix_install_update_and_checksums(self):
        curl = self.root / "curl"
        curl.write_text(
            '#!/bin/sh\nset -eu\n'
            'test "$1" = "-fsSL"\n'
            'test "$2" = "--proto"\n'
            'test "$3" = "=https"\n'
            'test "$4" = "--proto-redir"\n'
            'test "$5" = "=https"\n'
            'test "$6" = "https://github.com/couchmix/couchmix/releases/download/v1.2.3/couchmix.pyz"\n'
            'test "$7" = "-o"\ncp "$FIXTURE" "$8"\n'
        )
        curl.chmod(0o755)
        env = dict(os.environ, HOME=str(self.root), SHELL="/bin/bash", FIXTURE=str(self.app),
                   COUCHMIX_ARTIFACT_DIR="", XDG_DATA_HOME="",
                   PATH=os.pathsep.join([str(self.root), str(Path(sys.executable).parent), os.defpath]))
        installer = ["sh", str(self.dist / "install.sh")]
        for _ in range(2):
            run = subprocess.run(installer, env=env, check=True, capture_output=True, text=True)
            self.assertIn('export PATH="$HOME/.local/bin:$PATH"', run.stdout)
            self.assertIn("    couchmix new my-game\n    cd my-game\n", run.stdout)
            self.assertIn("    https://developer.couchmix.gg/docs/start/pair/\n", run.stdout)
            self.assertIn("    couchmix dev\n", run.stdout)
            self.assertIn("    couchmix --help\n", run.stdout)
            self.assertNotIn("# ", run.stdout)
        cli = self.root / ".local/bin/couchmix"
        stored = self.root / ".local/share/couchmix/couchmix.pyz"
        self.assertEqual(stored.read_bytes(), self.app.read_bytes())
        self.assertEqual(install_smoke["installed_app"](cli), stored.resolve())
        self.assertEqual(subprocess.check_output([cli], env=env), b"Couchmix fixture\n")
        profile = (self.root / ".bashrc").read_text()
        self.assertEqual(profile.count("export PATH="), 1)
        self.assertEqual((self.root / ".profile").read_text(), profile)
        self.assertFalse((self.root / ".zshrc").exists())

        # If ~/.local/bin is already on PATH, do not print the PATH snippet.
        on_path = dict(env, PATH=os.pathsep.join([str(cli.parent), env["PATH"]]))
        run = subprocess.run(installer, env=on_path, check=True, capture_output=True, text=True)
        self.assertNotIn("export PATH=", run.stdout)

        # A failed download must leave the existing working CLI intact.
        self.app.write_bytes(b"broken download")
        result = subprocess.run(installer, env=env, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"SHA-256", result.stderr)
        self.assertEqual(subprocess.check_output([cli], env=env), b"Couchmix fixture\n")

    @unittest.skipUnless(os.name == "posix", "requires sh")
    def test_unix_standalone_python_fallback_and_xcode_clt_skip(self):
        # Build a fixture standalone Python archive matching python-build-standalone's layout.
        archive = self.root / "standalone-python.tar.gz"
        wrapper_body = f"#!/bin/sh\nexec '{sys.executable}' \"$@\"\n".encode("utf-8")
        with tarfile.open(archive, "w:gz") as tar:
            info = tarfile.TarInfo("python/bin/python3")
            info.size = len(wrapper_body)
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(wrapper_body))
        archive_sha = hashlib.sha256(archive.read_bytes()).hexdigest()

        darwin_pin = "268742d897c489ab565f7d6d00079ddf27cf5960abae4901dfb9abe51a774474"
        rendered = (self.dist / "install.sh").read_text()
        self.assertIn(darwin_pin, rendered)
        script = self.root / "pinned-install.sh"
        script.write_text(rendered.replace(darwin_pin, archive_sha))

        tools = self.root / "tools"
        tools.mkdir()
        # Fake macOS arm64 host with no Xcode CLT installed, even when /usr/bin/python3 exists.
        (tools / "uname").write_text(
            '#!/bin/sh\n'
            'if [ "${1:-}" = "-m" ]; then echo arm64; else echo Darwin; fi\n'
        )
        (tools / "uname").chmod(0o755)
        (tools / "xcode-select").write_text("#!/bin/sh\nexit 2\n")
        (tools / "xcode-select").chmod(0o755)
        (tools / "curl").write_text(
            '#!/bin/sh\nset -eu\n'
            'url=$6; out=$8\n'
            'case "$url" in\n'
            '  */couchmix.pyz) cp "$FIXTURE" "$out";;\n'
            '  *cpython-3.13.18%2B20261201-aarch64-apple-darwin-install_only_stripped.tar.gz)\n'
            '    cp "$PY_FIXTURE" "$out"; if [ -n "${CORRUPT_PY:-}" ]; then printf "\\0" >> "$out"; fi;;\n'
            '  *) echo "unexpected url: $url" >&2; exit 1;;\n'
            'esac\n'
        )
        (tools / "curl").chmod(0o755)

        home = self.root / "clean mac"
        home.mkdir()
        # Pre-seed an incomplete runtime directory to verify atomic replacement.
        runtime = home / ".local/share/couchmix/python-3.13.18-aarch64-apple-darwin"
        (runtime / "bin").mkdir(parents=True)
        (runtime / "bin/python3").write_text("#!/bin/sh\nexit 99\n")
        (runtime / "bin/python3").chmod(0o755)

        env = dict(os.environ, HOME=str(home), SHELL="/bin/zsh",
                   FIXTURE=str(self.app), PY_FIXTURE=str(archive),
                   COUCHMIX_ARTIFACT_DIR="", XDG_DATA_HOME="",
                   PATH=os.pathsep.join([str(tools), "/usr/bin", "/bin"]))

        # The mismatched archive is still extractable. Bash normally clears
        # errexit inside command substitution, so the verifier must propagate
        # its own failure before extracting or running the interpreter.
        for shell in ("sh", "bash"):
            if shutil.which(shell):
                bad = subprocess.run([shell, str(script)], env=dict(env, CORRUPT_PY="1"), capture_output=True)
                self.assertNotEqual(bad.returncode, 0)
                self.assertIn(b"SHA-256", bad.stderr)
                self.assertFalse((home / ".local/bin/couchmix").exists())
                self.assertIn("exit 99", (runtime / "bin/python3").read_text())

        # Valid download installs standalone Python and runs the CLI through it.
        ok = subprocess.run(["sh", str(script)], env=env, check=True, capture_output=True, text=True)
        self.assertIn("Installing standalone Python 3.13.18 (aarch64-apple-darwin)", ok.stderr)
        cli = home / ".local/bin/couchmix"
        self.assertIn(str(runtime / "bin/python3"), cli.read_text())
        self.assertEqual((runtime / ".couchmix-archive-sha256").read_text(), archive_sha)
        self.assertEqual(subprocess.check_output([cli], env=env), b"Couchmix fixture\n")
        self.assertIn('export PATH="$HOME/.local/bin:$PATH"', (home / ".zshrc").read_text())

        # Second install reuses the verified standalone Python without downloading it again.
        archive.unlink()
        rerun = subprocess.run(["sh", str(script)], env=env, check=True, capture_output=True, text=True)
        self.assertNotIn("Installing standalone Python", rerun.stderr)
        self.assertEqual(subprocess.check_output([cli], env=env), b"Couchmix fixture\n")

    @unittest.skipUnless(os.name == "posix" and sys.platform != "darwin", "requires sh off macOS")
    def test_unix_intel_mac_rejected_before_download(self):
        tools = self.root / "tools"
        tools.mkdir()
        (tools / "uname").write_text('#!/bin/sh\nif [ "${1:-}" = "-m" ]; then echo x86_64; else echo Darwin; fi\n')
        (tools / "curl").write_text('#!/bin/sh\necho unexpected download >&2\nexit 1\n')
        for tool in tools.iterdir():
            tool.chmod(0o755)
        home = self.root / "intel mac"
        home.mkdir()
        env = dict(os.environ, HOME=str(home), COUCHMIX_ARTIFACT_DIR="", XDG_DATA_HOME="",
                   PATH=os.pathsep.join([str(tools), "/usr/bin", "/bin"]))
        result = subprocess.run(["sh", str(self.dist / "install.sh")], env=env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Couchmix on macOS requires Apple Silicon.", result.stderr)
        self.assertNotIn("unexpected download", result.stderr)
        self.assertFalse((home / ".local").exists())

    @unittest.skipUnless(os.name == "posix", "requires sh")
    def test_unix_venv_unwraps_base_python_and_quotes_home(self):
        home = self.root / "dev's home"
        home.mkdir()
        (home / ".zshrc").write_text("# existing zshrc\n")
        venv_dir = self.root / "ephemeral venv"
        venv.create(venv_dir, with_pip=False)
        env = dict(os.environ, HOME=str(home), SHELL="/bin/bash",
                   COUCHMIX_ARTIFACT_DIR=str(self.dist), XDG_DATA_HOME="",
                   PATH=os.pathsep.join([str(venv_dir / "bin"), os.defpath]))
        subprocess.run(["sh", str(self.dist / "install.sh")], env=env, check=True, capture_output=True)
        cli = home / ".local/bin/couchmix"
        self.assertNotIn(str(venv_dir), cli.read_text())
        self.assertIn('export PATH="$HOME/.local/bin:$PATH"', (home / ".zshrc").read_text())
        # Deleting the temporary venv must not break the installed CLI.
        shutil.rmtree(venv_dir)
        self.assertEqual(subprocess.check_output([cli], env=env), b"Couchmix fixture\n")
        expected_app = (home / ".local/share/couchmix/couchmix.pyz").resolve()
        self.assertEqual(install_smoke["installed_app"](cli), expected_app)

    @unittest.skipUnless(os.name == "posix", "requires sh")
    def test_unix_wrapper_falls_back_when_pinned_python_is_removed(self):
        home = self.root / "upgrade home"
        home.mkdir()
        pinned_dir = self.root / "pyenv-python"
        pinned_dir.mkdir()
        pinned_py = pinned_dir / "python3"
        pinned_py.write_text(f"#!/bin/sh\nexec '{sys.executable}' \"$@\"\n")
        pinned_py.chmod(0o755)
        # Make probe report pinned_py itself (simulating a standalone/pyenv install later removed).
        install_env = dict(os.environ, HOME=str(home), SHELL="/bin/bash",
                           COUCHMIX_ARTIFACT_DIR=str(self.dist), XDG_DATA_HOME="",
                           PATH=os.pathsep.join([str(pinned_dir), os.defpath]))
        subprocess.run(["sh", str(self.dist / "install.sh")], env=install_env, check=True, capture_output=True)
        cli = home / ".local/bin/couchmix"
        # Point COUCHMIX_PY directly at pinned_py, then delete pinned_py.
        cli.write_text(cli.read_text().replace(
            f"COUCHMIX_PY='{sys._base_executable}'", f"COUCHMIX_PY='{pinned_py}'"))
        self.assertEqual(subprocess.check_output([cli], env=install_env), b"Couchmix fixture\n")
        pinned_py.unlink()

        # Falls back to python3 on PATH when COUCHMIX_PY is gone.
        fallback_env = dict(install_env, PATH=os.pathsep.join([str(Path(sys.executable).parent), os.defpath]))
        self.assertEqual(subprocess.check_output([cli], env=fallback_env), b"Couchmix fixture\n")

        # Fails with a clear repair message when no Python is available.
        empty_bin = self.root / "no-python"
        empty_bin.mkdir()
        for cmd in ("sh", "uname"):
            os.symlink(shutil.which(cmd), empty_bin / cmd)
        missing = subprocess.run([cli], env=dict(install_env, PATH=str(empty_bin)), capture_output=True, text=True)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("Re-run install.sh", missing.stderr)

    @unittest.skipUnless(os.name == "posix", "requires sh")
    def test_unix_standalone_python_rejects_unrunnable_binary(self):
        # Simulate a musl/incompatible-libc host where the glibc standalone Python cannot run.
        archive = self.root / "broken-python.tar.gz"
        bad_py = b"#!/bin/sh\nexit 127\n"
        with tarfile.open(archive, "w:gz") as tar:
            info = tarfile.TarInfo("python/bin/python3")
            info.size = len(bad_py)
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(bad_py))
        archive_sha = hashlib.sha256(archive.read_bytes()).hexdigest()

        linux_pin = "6b9a3ca15bd1a14613d89ad374d7bd2e020e7a5ac7df2ad0159fd10d8605a182"
        rendered = (self.dist / "install.sh").read_text()
        self.assertIn(linux_pin, rendered)
        script = self.root / "musl-install.sh"
        script.write_text(rendered.replace(linux_pin, archive_sha))

        tools = self.root / "musl-tools"
        tools.mkdir()
        for cmd in ("sh", "mkdir", "mktemp", "cp", "mv", "chmod", "rm", "grep", "cat", "dirname", "awk", "sed", "tar", "gzip", "sha256sum"):
            os.symlink(shutil.which(cmd), tools / cmd)
        (tools / "uname").write_text('#!/bin/sh\nif [ "${1:-}" = "-m" ]; then echo x86_64; else echo Linux; fi\n')
        (tools / "uname").chmod(0o755)
        (tools / "curl").write_text(
            '#!/bin/sh\nset -eu\n'
            'case "$6" in\n'
            '  */couchmix.pyz) cp "$FIXTURE" "$8";;\n'
            '  *x86_64-unknown-linux-gnu-install_only_stripped.tar.gz) cp "$PY_FIXTURE" "$8";;\n'
            '  *) exit 1;;\n'
            'esac\n'
        )
        (tools / "curl").chmod(0o755)

        home = self.root / "alpine"
        home.mkdir()
        env = dict(os.environ, HOME=str(home), SHELL="/bin/sh",
                   FIXTURE=str(self.app), PY_FIXTURE=str(archive),
                   COUCHMIX_ARTIFACT_DIR="", XDG_DATA_HOME="", PATH=str(tools))
        result = subprocess.run(["sh", str(script)], env=env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Standalone Python could not run", result.stderr)
        self.assertFalse((home / ".local/bin/couchmix").exists())
        self.assertFalse((home / ".local/share/couchmix/python-3.13.18-x86_64-unknown-linux-gnu").exists())

    @unittest.skipUnless(POWERSHELL, "requires Windows PowerShell or pwsh")
    def test_powershell_install_and_fallback(self):
        archive = self.root / "fixture.zip"
        with zipfile.ZipFile(archive, "w") as f:
            f.writestr("python.exe", "fixture embedded runtime")
        installer = self.dist / "install.ps1"
        pin = "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38"
        script = self.root / "pinned.ps1"
        contents = installer.read_text()
        self.assertIn(pin, contents)
        script.write_text(contents.replace(pin, hashlib.sha256(archive.read_bytes()).hexdigest()))
        env = dict(os.environ, LOCALAPPDATA=str(self.root / "amd64"), FIXTURE=str(self.app), COUCHMIX_ARTIFACT_DIR="",
                   PYTHON_FIXTURE=sys.executable, ZIP_FIXTURE=str(archive),
                   FIXTURE_MACHINE=str(0x8664), FIXTURE_PROCESS="0",
                   SCRIPT_FIXTURE=str(script), WEBSITE_SCRIPT=str(DEV.parent / "sites/couchmix.gg/public/install.ps1"))
        harness = WINDOWS_API + r"""
$ErrorActionPreference = 'Stop'
$userPathBefore = [Environment]::GetEnvironmentVariable('Path', 'User')
function Invoke-WebRequest($Uri, $OutFile, [switch]$UseBasicParsing) {
    if ($Uri -eq 'https://github.com/couchmix/couchmix/releases/latest/download/install.ps1') {
        $global:download = $OutFile
        Copy-Item -LiteralPath $env:SCRIPT_FIXTURE -Destination $OutFile
        if ($env:FAIL_INSTALLER) { throw 'Incomplete installer download' }
    } elseif ($Uri -eq 'https://github.com/couchmix/couchmix/releases/download/v1.2.3/couchmix.pyz') {
        Copy-Item $env:FIXTURE $OutFile
    } elseif ($Uri -eq 'https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-amd64.zip') {
        if ($env:CORRUPT) { [IO.File]::WriteAllText($OutFile, 'invalid archive') }
        else { Copy-Item $env:ZIP_FIXTURE $OutFile }
    } else { throw "unexpected URL $Uri" }
}
function Get-Command($Name, $CommandType, $ErrorAction, [switch]$All) {
    if ($Name -eq 'py.exe' -and $env:STORE_LAUNCHER) {
        [pscustomobject]@{ Source = $env:STORE_LAUNCHER }
    } elseif ($Name -eq 'python.exe' -and !$env:NO_PYTHON) {
        [pscustomobject]@{ Source = 'C:\Users\fixture\Microsoft\WindowsApps\python.exe' }
        if ($All) { [pscustomobject]@{ Source = $env:PYTHON_FIXTURE } }
    }
}
try {
    (Get-Item -LiteralPath $env:FIXTURE).IsReadOnly = $true
    $previous = Join-Path $env:LOCALAPPDATA 'couchmix/couchmix.pyz'
    if (Test-Path -LiteralPath $previous) { (Get-Item -LiteralPath $previous).IsReadOnly = $true }
    & $env:WEBSITE_SCRIPT
    if (($env:Path -split ';') -notcontains (Join-Path $env:LOCALAPPDATA 'couchmix')) {
        throw 'Couchmix missing from the current session path'
    }
    if ((Get-Item -LiteralPath $previous).IsReadOnly) { throw 'Installed CLI inherited the fixture read-only attribute' }
}
finally {
    (Get-Item -LiteralPath $env:FIXTURE).IsReadOnly = $false
    [Environment]::SetEnvironmentVariable('Path', $userPathBefore, 'User')
    if ($global:download -and (Test-Path -LiteralPath $global:download)) { throw 'Installer was not removed' }
}
"""
        cmd = [POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", harness]
        failed = subprocess.run(cmd, env=dict(env, FAIL_INSTALLER="1"), text=True, capture_output=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("Incomplete installer download", failed.stderr)
        self.assertFalse((Path(env["LOCALAPPDATA"]) / "couchmix").exists())
        result = subprocess.run(cmd, env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("couchmix new my-game", result.stdout)
        self.assertIn("https://developer.couchmix.gg/docs/start/pair/", result.stdout)
        self.assertIn("couchmix dev", result.stdout)
        self.assertIn("couchmix --help", result.stdout)
        dst = Path(env["LOCALAPPDATA"]) / "couchmix"
        shim_text = (dst / "couchmix.cmd").read_text()
        self.assertIn(f'"{sys._base_executable}" -I "%~dp0couchmix.pyz"', shim_text)
        self.assertIn("endlocal\nexit /b !errorlevel!", shim_text)
        env["NO_PYTHON"] = env["CORRUPT"] = "1"
        result = subprocess.run(cmd, env=env, text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SHA-256 verification failed", result.stderr)
        self.assertEqual((dst / "couchmix.pyz").read_bytes(), self.app.read_bytes())
        del env["CORRUPT"]
        incomplete = dst / "python-3.13.17-amd64"
        incomplete.mkdir()
        (incomplete / "python.exe").write_bytes(b"partial")
        # A system py.exe can delegate to a Store interpreter. The base path
        # exists and passes the probe, but is unsuitable for a persistent shim.
        store = self.root / "WindowsApps" / "PythonSoftwareFoundation.Python" / "python.exe"
        store.parent.mkdir(parents=True)
        store.touch()
        launcher = self.root / "py-fixture.ps1"
        launcher.write_text("[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($env:STORE_BASE))\n"
                            "$global:LASTEXITCODE = 0\n")
        env.update(STORE_BASE=str(store), STORE_LAUNCHER=str(launcher))
        result = subprocess.run(cmd, env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("couchmix new my-game", result.stdout)
        self.assertIn("https://developer.couchmix.gg/docs/start/pair/", result.stdout)
        self.assertIn("couchmix dev", result.stdout)
        self.assertIn("couchmix --help", result.stdout)
        runtime = "python-3.13.17-amd64"
        self.assertIn(runtime, (dst / "couchmix.cmd").read_text())
        self.assertEqual((dst / runtime / "python.exe").read_text(), "fixture embedded runtime")

    @unittest.skipUnless(POWERSHELL, "requires Windows PowerShell or pwsh")
    def test_arm64_embedded_python_in_native_and_emulated_powershell(self):
        archive = self.root / "fixture.zip"
        with zipfile.ZipFile(archive, "w") as f:
            f.writestr("python.exe", "fixture arm64 runtime")
        pin = "7b58787a047b400edbfcb539aa3cdb4e2ed77bf0f22cae42b7c01cedd7dd6614"
        script = self.root / "pinned.ps1"
        contents = (self.dist / "install.ps1").read_text()
        self.assertIn(pin, contents)
        script.write_text(contents.replace(pin, hashlib.sha256(archive.read_bytes()).hexdigest()))
        harness = WINDOWS_API + r"""
$ErrorActionPreference = 'Stop'
$userPathBefore = [Environment]::GetEnvironmentVariable('Path', 'User')
function Get-Command {}
function Invoke-WebRequest($Uri, $OutFile, [switch]$UseBasicParsing) {
    if ($Uri -eq 'https://github.com/couchmix/couchmix/releases/download/v1.2.3/couchmix.pyz') {
        Copy-Item $env:FIXTURE $OutFile
    } elseif ($Uri -eq 'https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-arm64.zip') {
        Copy-Item $env:ZIP_FIXTURE $OutFile
    } else { throw "unexpected URL $Uri" }
}
try { & $env:SCRIPT_FIXTURE }
finally { [Environment]::SetEnvironmentVariable('Path', $userPathBefore, 'User') }
"""
        # An emulated x64 PowerShell still gets the native ARM64 runtime.
        for shell, machine in (("ARM64", 0), ("AMD64", 0x8664)):
            with self.subTest(shell=shell):
                local = self.root / shell
                env = dict(os.environ, LOCALAPPDATA=str(local), SCRIPT_FIXTURE=str(script), FIXTURE=str(self.app),
                           ZIP_FIXTURE=str(archive), COUCHMIX_ARTIFACT_DIR="",
                           FIXTURE_MACHINE=str(0xaa64), FIXTURE_PROCESS=str(machine),
                           PROCESSOR_ARCHITECTURE=shell, PROCESSOR_ARCHITEW6432="")
                result = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", harness],
                                        env=env, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                dst = local / "couchmix"
                self.assertIn('"%~dp0python-3.13.17-arm64\\python.exe"', (dst / "couchmix.cmd").read_text())
                self.assertEqual((dst / "python-3.13.17-arm64/python.exe").read_text(), "fixture arm64 runtime")

    @unittest.skipUnless(os.name == "posix", "requires sh")
    def test_unix_install_then_builtin_uninstall_end_to_end(self):
        real_dist = self.root / "real-dist"
        real_dist.mkdir()
        real_app = real_dist / "couchmix.pyz"
        subprocess.run([sys.executable, DEV / "build-zipapp.py", "-o", real_app], check=True)
        render("v1.2.3", real_dist)

        home = self.root / "end-to-end home"
        home.mkdir()
        bashrc = home / ".bashrc"
        zshrc = home / ".zshrc"
        bashrc_before = "# existing bashrc\n"
        zshrc_before = "# existing zshrc\n"
        bashrc.write_text(bashrc_before)
        zshrc.write_text(zshrc_before)
        (home / ".config/fish").mkdir(parents=True)

        env = dict(os.environ, HOME=str(home), SHELL="/bin/bash",
                   COUCHMIX_ARTIFACT_DIR=str(real_dist),
                   XDG_DATA_HOME="", XDG_CONFIG_HOME="", XDG_CACHE_HOME="", XDG_STATE_HOME="", ZDOTDIR="",
                   PATH=os.pathsep.join([str(Path(sys.executable).parent), os.defpath]))

        installer = ["sh", str(real_dist / "install.sh")]
        first = subprocess.run(installer, env=env, check=True, capture_output=True, text=True)
        self.assertIn("Completions  bash, zsh, fish", first.stdout)
        self.assertNotIn("Installed bash completions in ", first.stdout)
        self.assertNotIn("\x1b[", first.stdout)
        profiles = {p: p.read_bytes() for p in (bashrc, zshrc, home / ".profile")}
        # couchmix upgrade runs the new installer, which regenerates the
        # completions, so commands a release removed drop out of them.
        stale = home / ".local/share/bash-completion/completions/couchmix"
        stale.write_text("# Installed by couchmix completion --install\ncomplete -W 'removed-command' couchmix\n")
        subprocess.run(installer, env=env, check=True, capture_output=True)
        self.assertEqual({p: p.read_bytes() for p in profiles}, profiles)
        self.assertNotIn("removed-command", stale.read_text())
        self.assertIn("uninstall", stale.read_text())
        cli = home / ".local/bin/couchmix"
        install_dir = home / ".local/share/couchmix"
        self.assertTrue(cli.is_file())
        self.assertTrue((install_dir / "couchmix.pyz").is_file())
        self.assertIn('export PATH="$HOME/.local/bin:$PATH"', bashrc.read_text())
        self.assertIn('export PATH="$HOME/.local/bin:$PATH"', zshrc.read_text())
        completions = [home / ".local/share/bash-completion/completions/couchmix",
                       install_dir / "completions/_couchmix", home / ".config/fish/completions/couchmix.fish"]
        for path in completions:
            self.assertTrue(path.is_file(), path)
        subprocess.run(["sh", "-c", '. "$HOME/.profile"'], env=env, check=True, capture_output=True)
        subprocess.run(["bash", "--norc", "-ic", '. "$HOME/.bashrc"; complete -p couchmix'],
                       env=env, check=True, capture_output=True)
        if shutil.which("zsh"):
            subprocess.run(["zsh", "-f", "-ic", 'source "$HOME/.zshrc"; [[ "${_comps[couchmix]}" == "_couchmix" ]]'],
                           env=env, check=True, capture_output=True)

        # Populate runtime directories (cache, paired config, state, standalone runtime marker).
        (install_dir / "python-3.13.18-x86_64-unknown-linux-gnu/bin").mkdir(parents=True)
        (install_dir / "python-3.13.18-x86_64-unknown-linux-gnu/bin/python3").write_text(
            f"#!/bin/sh\nexec '{sys.executable}' \"$@\"\n"
        )
        (install_dir / "python-3.13.18-x86_64-unknown-linux-gnu/bin/python3").chmod(0o755)
        # Point the installed wrapper at the bundled runtime inside install_dir so self-deletion
        # exercises removing the running interpreter's directory on POSIX.
        bundled_py = install_dir / "python-3.13.18-x86_64-unknown-linux-gnu/bin/python3"
        updated, replacements = re.subn(
            r"^COUCHMIX_PY=.*$",
            f"COUCHMIX_PY='{bundled_py}'",
            cli.read_text(),
            count=1,
            flags=re.MULTILINE,
        )
        self.assertEqual(replacements, 1)
        cli.write_text(updated)
        self.assertIn(str(bundled_py), cli.read_text())
        (home / ".config/couchmix-dev").mkdir(parents=True)
        (home / ".config/couchmix-dev/consoles.json").write_text("{}\n")
        (home / ".local/state/couchmix/build-locks").mkdir(parents=True)
        (home / ".local/state/couchmix/build-locks/x").touch()
        fish_path = home / ".config/fish/conf.d/couchmix-path.fish"
        fish_path.parent.mkdir(parents=True)
        fish_path.write_text('contains -- "$HOME/.local/bin" $PATH; or set -gx PATH "$HOME/.local/bin" $PATH\n')

        uninstalled = subprocess.run([cli, "uninstall", "--yes"], env=env, capture_output=True, text=True)
        self.assertEqual(uninstalled.returncode, 0, uninstalled.stderr)
        self.assertIn("Uninstalled Couchmix.", uninstalled.stdout)
        self.assertIn("PATH changes to take effect", uninstalled.stdout)
        self.assertFalse(cli.exists())
        self.assertFalse(install_dir.exists())
        self.assertFalse((home / ".config/couchmix-dev").exists())
        self.assertFalse((home / ".local/state/couchmix").exists())
        self.assertFalse(fish_path.exists())
        for path in completions:
            self.assertFalse(path.exists(), path)
        self.assertNotIn("completion", (home / ".profile").read_text())
        self.assertEqual(bashrc.read_text(), bashrc_before)
        self.assertEqual(zshrc.read_text(), zshrc_before)

    def test_windows_completion_preserves_unicode_profiles(self):
        from kit import completion
        from kit import uninstall
        import codecs

        appdata = self.root / "AppData/Local"
        docs = self.root / "OneDrive/Documents"
        profiles = [docs / shell / "profile.ps1" for shell in ("WindowsPowerShell", "PowerShell")]
        original = codecs.BOM_UTF16_LE + "# café\r\n".encode("utf-16-le")
        for profile in profiles:
            profile.parent.mkdir(parents=True)
            profile.write_bytes(original)
        spec = completion.ParserSpec("couchmix")
        with patch.dict(os.environ, LOCALAPPDATA=str(appdata)), patch.object(sys, "platform", "win32"), \
                patch.object(completion, "powershell_profile_paths", return_value=profiles):
            for _ in range(2):
                completion.install_completions(spec)
            script = appdata / "couchmix/completions/couchmix.ps1"
            self.assertTrue(script.read_bytes().startswith(codecs.BOM_UTF8))
            for profile in profiles:
                self.assertEqual(profile.read_bytes().decode("utf-16").count(completion.POWERSHELL_COMPLETION_HOOK), 1)
            plan = uninstall.UninstallPlan(install_dir=appdata / "couchmix")
            plan.completion_files, plan.completion_hooks = completion.discover_installed_completions(plan.warnings)
            with patch.object(uninstall, "_schedule_windows_self_delete"):
                uninstall.execute_uninstall(plan)
            for profile in profiles:
                self.assertEqual(profile.read_bytes(), original)

    def test_custom_shell_completion_file_survives_install_and_uninstall(self):
        from kit import completion
        env = dict(HOME=str(self.root), USERPROFILE=str(self.root), SHELL="/bin/bash",
                   XDG_DATA_HOME=str(self.root / "data"), XDG_CONFIG_HOME=str(self.root / "config"),
                   ZDOTDIR=str(self.root))
        with patch.dict(os.environ, env), patch.object(sys, "platform", "linux"):
            path = completion.bash_completion_path()
            path.parent.mkdir(parents=True)
            path.write_text("# my bash completion\n")
            completion.fish_completion_path().parent.mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, "existing completion file"):
                completion.install_completions(completion.ParserSpec("couchmix"))
            files, _ = completion.discover_installed_completions([])
            self.assertNotIn(path, files)
            self.assertIn(completion.fish_completion_path(), files)
            self.assertEqual(path.read_text(), "# my bash completion\n")

            # Symlinked .bash_profile -> .profile must not produce duplicate hooks.
            profile = self.root / ".profile"
            profile.write_text(completion.BASH_COMPLETION_HOOK + "\n")
            (self.root / ".bash_profile").symlink_to(profile)
            _, hooks = completion.discover_installed_completions([])
            bash_hooks = [p for p, h in hooks if h == completion.BASH_COMPLETION_HOOK]
            self.assertEqual(len(bash_hooks), 1)
