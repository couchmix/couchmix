"""Run the generated completion scripts with their native shell."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


DEV = Path(__file__).resolve().parents[1]
NAME = "Player's Living Room"


@unittest.skipIf(os.name == "nt", "Unix shells")
class ShellCompletion(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        store = self.root / "couchmix-dev"
        store.mkdir()
        (store / "consoles.json").write_text(json.dumps({"consoles": {"010203040506": {"name": NAME}}}))
        self.env = {**os.environ, "PATH": str(DEV) + os.pathsep + os.environ["PATH"],
                    "XDG_CONFIG_HOME": tmp.name}

    def run_shell(self, shell, command):
        script = self.root / "completions"
        script.write_bytes(subprocess.check_output([sys.executable, DEV / "couchmix-dev", "completion", shell]))
        proc = subprocess.run([shell, "-c", "source ./completions\n" + command],
                              cwd=self.root, env=self.env, capture_output=True, text=True, check=True)
        self.assertEqual(proc.stderr, "")
        return proc.stdout.splitlines()

    @unittest.skipUnless(shutil.which("bash"), "requires bash")
    def test_bash(self):
        (self.root / "demo project").mkdir()
        matches = self.run_shell("bash", r"""
candidate() {
    COMP_WORDS=(couchmix-dev "$@")
    COMP_CWORD=$(("${#COMP_WORDS[@]}" - 1))
    _couchmix_dev_completions
    printf '%s\n' "${COMPREPLY[@]}"
}
candidate --console = 010203040506 ru
candidate new --agen
candidate fla
candidate upd
candidate flash --board ro
candidate flash --no-p
candidate completion ba
candidate use Play
candidate use 'Player\'\''s\ L'
candidate -C dem
""")
        self.assertEqual([s.rstrip() for s in matches],
                         ["run", "--agents", "flash", "update", "rock5c", "--no-prepare", "bash", r"Player\'s\ Living\ Room",
                          r"Player\'s\ Living\ Room", r"demo\ project/"])

    @unittest.skipUnless(shutil.which("zsh"), "requires zsh")
    def test_zsh(self):
        script = self.root / "_couchmix-dev"
        script.write_bytes(subprocess.check_output([sys.executable, DEV / "couchmix-dev", "completion", "zsh"]))
        harness = r"""
zmodload zsh/zpty
zpty -b z 'PS1="__READY__> " zsh -f -i'
zpty -r z _ '*__READY__> *'
zpty -w z 'fpath=('"$PWD"' $fpath); autoload -Uz compinit && compinit -i -d '"$PWD"'/zcompdump'
zpty -r z _ '*__READY__> *'
zpty -w z 'zle-accept-line() { print -r -- "LINE=$BUFFER"; BUFFER=""; zle .accept-line; }; zle -N accept-line zle-accept-line'
zpty -r z _ '*__READY__> *'
for input in \
    $'couchmix-dev ch\t\n' \
    $'couchmix-dev upd\t\n' \
    $'couchmix-dev --console 010203040506 ch\t\n' \
    $'couchmix-dev new --agen\t\n' \
    $'couchmix-dev --console=010\t\n' \
    $'couchmix-dev use Play\t\n'
do
    zpty -w -n z "$input"
    zpty -r z out '*__READY__> *'
    print -r -- "$out"
done
zpty -d z
"""
        proc = subprocess.run(["zsh", "-c", harness], cwd=self.root, env=self.env,
                              capture_output=True, text=True, check=True)
        lines = [line.split("LINE=", 1)[1].strip() for line in proc.stdout.splitlines() if "LINE=" in line]
        self.assertEqual(lines, [
            "couchmix-dev check",
            "couchmix-dev update",
            "couchmix-dev --console 010203040506 check",
            "couchmix-dev new --agents",
            "couchmix-dev --console=010203040506",
            r"couchmix-dev use Player\'s\ Living\ Room",
        ])

    @unittest.skipUnless(shutil.which("fish"), "requires fish")
    def test_fish(self):
        matches = self.run_shell("fish", """
for line in 'couchmix-dev ch' 'couchmix-dev upd' 'couchmix-dev --console 010203040506 ru' 'couchmix-dev run --console 010' \
            'couchmix-dev forget Play' 'couchmix-dev completion bash '
    complete -C "$line"
end
""")
        self.assertEqual([s.partition("\t")[0] for s in matches], ["check", "update", "run", "010203040506", NAME])


if __name__ == "__main__":
    unittest.main()
