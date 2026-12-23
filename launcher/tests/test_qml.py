"""Check shared QML text, animation, and binding conventions."""

import glob
import os
import re
import unittest

LAUNCHER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _strip_qml_comments(src):
    lines = []
    for line in src.splitlines():
        in_str = None
        out = []
        i = 0
        while i < len(line):
            c = line[i]
            if in_str:
                out.append(c)
                if c == "\\" and i + 1 < len(line):
                    out.append(line[i + 1])
                    i += 2
                    continue
                if c == in_str:
                    in_str = None
            else:
                if c in ('"', "'"):
                    in_str = c
                    out.append(c)
                elif line[i:i + 2] == "//":
                    break
                else:
                    out.append(c)
            i += 1
        lines.append("".join(out))
    return "\n".join(lines)


class QmlConventionsTest(unittest.TestCase):
    def test_every_qml_text_item_uses_plain_text(self):
        qml_files = sorted(glob.glob(os.path.join(LAUNCHER_DIR, "qml", "*.qml")))
        self.assertGreaterEqual(len(qml_files), 30)
        total = 0
        for path in qml_files:
            with open(path, encoding="utf-8") as f:
                code = _strip_qml_comments(f.read())
            for m in re.finditer(r"(?<![A-Za-z0-9_.])Text\s*\{", code):
                total += 1
                d, pos, in_s, top = 1, m.end(), None, []
                while pos < len(code) and d > 0:
                    ch = code[pos]
                    if in_s:
                        if ch == "\\":
                            if d == 1:
                                top.append(code[pos:pos + 2])
                            pos += 2
                            continue
                        if ch == in_s:
                            in_s = None
                        if d == 1:
                            top.append(ch)
                    else:
                        if ch in ('"', "'"):
                            in_s = ch
                            if d == 1:
                                top.append(ch)
                        elif ch == "{":
                            d += 1
                        elif ch == "}":
                            d -= 1
                        elif d == 1:
                            top.append(ch)
                    pos += 1
                self.assertEqual(d, 0, f"unclosed Text block in {path}")
                self.assertRegex(
                    "".join(top),
                    r"\btextFormat\s*:\s*Text\.PlainText\b",
                    f"Text item missing textFormat: Text.PlainText in {os.path.basename(path)}",
                )
        self.assertGreaterEqual(total, 100)

    def test_qml_animation_cleanup_and_utf16_before_bindings(self):
        def read_qml(name):
            with open(os.path.join(LAUNCHER_DIR, "qml", name), encoding="utf-8") as f:
                return _strip_qml_comments(f.read())

        all_qml = read_qml("AllGames.qml")
        self.assertIn("TileHints", all_qml)

        whos_qml = read_qml("WhosPlaying.qml")
        self.assertIn("transform: FocusLift", whos_qml)
        lift_qml = read_qml("FocusLift.qml")
        self.assertIn("if (motion.running) backend.anim(\"focus\", false)", lift_qml)
        self.assertIn("onAnimateChanged: if (!animate && motion.running) motion.complete()", lift_qml)

        padtest_qml = read_qml("PadTest.qml")
        self.assertIn("function onLiveChanged()", padtest_qml)
        self.assertIn("Component.onDestruction: if (fill.running) backend.anim(\"hold\", false)", padtest_qml)

        toast_qml = read_qml("Toast.qml")
        self.assertIn("function onFrozenChanged()", toast_qml)
        self.assertIn("if (root.frozen)", toast_qml)

        for name, prop in (("ProfileForm.qml", "form.f.before"),
                           ("WifiPassword.qml", "pw.info.before")):
            self.assertIn(prop, read_qml(name))


if __name__ == "__main__":
    unittest.main()
