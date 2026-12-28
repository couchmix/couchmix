"""The launcher's Debian packages cover what it imports.

launcher/packages.txt is the launcher's whole runtime: the image builder installs
it on the console, and the launcher test image (sim/Dockerfile.launcher)
installs it over the sim image for the Qt and QML tests. A PySide6 module,
a QML module or another library the launcher starts importing without a
line there works where it happens to be installed and fails on the
console at import, or in the test image as a skip. No Docker needed.
"""

import ast
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
LAUNCHER = os.path.join(REPO, "launcher")
PACKAGES = os.path.join(LAUNCHER, "packages.txt")
DOCKERFILE = os.path.join(REPO, "console", "sim", "Dockerfile.launcher")

# Python modules outside PySide6 and the standard library, by the Debian
# package that has them.
MODULES = {"evdev": "python3-evdev"}


def packages():
    with open(PACKAGES) as f:
        return {line.strip() for line in f if re.match(r"[a-z0-9]", line)}


def python_imports():
    """Every absolute import in couchmix_launcher (lazy ones too), with a file that makes it."""
    found = {}
    for root, _, files in os.walk(os.path.join(LAUNCHER, "couchmix_launcher")):
        for name in files:
            if not name.endswith(".py"):
                continue
            path = os.path.join(root, name)
            with open(path) as f:
                tree = ast.parse(f.read(), path)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    if node.module == "PySide6":
                        names = [f"PySide6.{alias.name}" for alias in node.names]
                    else:
                        names = [node.module]
                else:
                    continue
                for mod in names:
                    found.setdefault(mod, os.path.relpath(path, REPO))
    return found


def qml_imports():
    found = {}
    for root, _, files in os.walk(os.path.join(LAUNCHER, "qml")):
        for name in files:
            if not name.endswith(".qml"):
                continue
            path = os.path.join(root, name)
            with open(path) as f:
                for mod in re.findall(r"^\s*import\s+([A-Za-z][\w.]*)", f.read(), re.M):
                    found.setdefault(mod, os.path.relpath(path, REPO))
    return found


class LauncherPackages(unittest.TestCase):
    def test_every_pyside6_module_imported_is_installed(self):
        have = packages()
        for mod, path in sorted(python_imports().items()):
            parts = mod.split(".")
            if parts[0] != "PySide6" or len(parts) < 2:
                continue
            self.assertIn(f"python3-pyside6.{parts[1].lower()}", have,
                          f"{path} imports {mod}; launcher/packages.txt doesn't install it")

    def test_every_other_library_imported_is_installed(self):
        have = packages()
        for mod, path in sorted(python_imports().items()):
            top = mod.split(".")[0]
            if top in sys.stdlib_module_names or top in ("PySide6", "couchmix_launcher"):
                continue
            self.assertIn(top, MODULES, f"{path} imports {mod}: say which Debian package has it "
                                        f"(test_launcher_image.MODULES) and add that to launcher/packages.txt")
            self.assertIn(MODULES[top], have, f"{path} imports {mod}; launcher/packages.txt doesn't install "
                                              f"{MODULES[top]}")

    def test_every_qml_module_imported_is_installed(self):
        have = packages()
        imports = qml_imports()
        self.assertIn("QtQuick", imports)
        for mod, path in sorted(imports.items()):
            package = "qml6-module-" + mod.lower().replace(".", "-")
            self.assertIn(package, have, f"{path} imports {mod}; launcher/packages.txt doesn't install {package}")

    def test_console_sim_copies_from_its_build_context(self):
        context = os.path.join(REPO, "console")
        with open(os.path.join(context, "sim", "Dockerfile")) as dockerfile:
            copies = re.findall(r"^COPY\s+(.+)\s+\S+$", dockerfile.read(), re.M)
        self.assertTrue(copies)
        for src in " ".join(copies).split():
            self.assertTrue(os.path.exists(os.path.join(context, src)), src)

    def test_the_test_image_is_the_sim_image_plus_packages_txt(self):
        with open(DOCKERFILE) as f:
            lines = [l.strip() for l in f.read().replace("\\\n", " ").splitlines()]
        self.assertIn("ARG BASE=couchmix-sim", lines)
        self.assertIn("FROM ${BASE}", lines)
        copies = [l.split() for l in lines if l.startswith("COPY ")]
        self.assertEqual([c[1] for c in copies], ["packages.txt"],
                         "the image's build context is launcher/, and packages.txt is all it takes from it")
        installs = [l for l in lines if l.startswith("RUN ") and "apt-get install" in l]
        self.assertTrue(installs and copies[0][2] in installs[0], "the image installs what it copied")


if __name__ == "__main__":
    unittest.main()
