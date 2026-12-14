# Couchmix development

## Testing

Run tests from the repository root. The launcher suite works without a
console and skips the Qt tests if PySide6 is missing.

```sh
./scripts/test.py --list
./scripts/test.py launcher
```

Run `./scripts/test.py` for all suites or `./scripts/test.py runner-c --sanitize`
for the native runner with sanitizers. [CI](.github/workflows/ci.yml) lists
the Linux dependencies. Before deploying to the shared Raspberry Pi or
running hardware tests on it, [claim the Pi](console/README.md#sharing-the-pi).
