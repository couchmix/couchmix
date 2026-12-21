"""Check the published JSON schemas and documentation against the kit offline.

Run with jsonschema>=4.18 in the website CI environment. The CLI and its
standard-library tests do not need a JSON Schema implementation.
"""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from jsonschema import Draft202012Validator
from test_tool import REPO, TOOL, cmdev
from kit import itch_target
from library import catalog, itch_catalog
from runner import hardware, manifest, oars

ROOT = Path(REPO)
SITE = ROOT / "sites/developer.couchmix.gg"
SCHEMAS = SITE / "public/schemas"
BASE = "https://developer.couchmix.gg/schemas/"
FENCE = re.compile(r'^ *```json\b([^\n]*)\n(.*?)^ *``` *$', re.M | re.S)


def validator(name):
    schema = json.loads((SCHEMAS / name).read_text())
    Draft202012Validator.check_schema(schema)
    if schema["$id"] != BASE + "v1/" + name:
        raise ValueError(f"Unexpected schema ID for {name}")
    return Draft202012Validator(schema)


MANIFEST = validator("couchmix.schema.json")
CONFIG = validator("couchmix-dev.schema.json")


def check_manifest(document):
    for slug, entry in manifest.games(json.dumps(document).encode()).items():
        # The CLI checks the vocabulary and rejects deprecated hardware.tier.
        # The runner tolerates older declarations on installed games.
        oars.validate(slug, entry)
        manifest.validate_hardware_authoring(entry, slug=slug)


def check_hardware_snapshot(document):
    """Validate a /run/couchmix/hardware.json runtime snapshot example against game_snapshot()."""
    ref = hardware.game_snapshot(
        {"arch": "arm64", "memory_total_mb": 4096, "graphics": {"gles": "3.1"}, "gpu_tier": 1, "cpu_tier": 1},
        memory_max_bytes=2048 << 20, vram_budget_bytes=1024 << 20, form_factor="tv", mode="default",
    )
    if set(document) != set(ref):
        raise ValueError(f"Unexpected hardware.json keys: {sorted(document)}")
    if document["version"] != ref["version"]:
        raise ValueError("hardware.json version mismatch")
    for key in ("gpu_tier", "cpu_tier"):
        if type(document[key]) is not int or document[key] < 1:
            raise ValueError(f"hardware.json {key} must be a positive integer")
    mem = document["memory"]
    if set(mem) != set(ref["memory"]):
        raise ValueError("Invalid hardware.json memory object")
    if mem["total_mb"] is not None and (type(mem["total_mb"]) is not int or mem["total_mb"] < 0):
        raise ValueError("Invalid hardware.json memory.total_mb")
    if type(mem["game_max_mb"]) is not int or mem["game_max_mb"] < 0:
        raise ValueError("Invalid hardware.json memory.game_max_mb")
    if mem["vram_budget_mb"] is not None and (type(mem["vram_budget_mb"]) is not int or mem["vram_budget_mb"] < 0):
        raise ValueError("Invalid hardware.json memory.vram_budget_mb")
    cpu = document["cpu"]
    if set(cpu) != set(ref["cpu"]) or cpu["arch"] not in ("arm64", "amd64") or type(cpu["cores"]) is not int or cpu["cores"] < 1:
        raise ValueError("Invalid hardware.json cpu object")
    gfx = document["graphics"]
    if set(gfx) != set(ref["graphics"]) or gfx["preferred"] not in ("gles", "vulkan"):
        raise ValueError("Invalid hardware.json graphics object")
    if not isinstance(gfx["apis"], dict) or not all(
        isinstance(k, str) and isinstance(v, str) and re.fullmatch(r"[0-9]+\.[0-9]+", v)
        for k, v in gfx["apis"].items()
    ):
        raise ValueError("Invalid hardware.json graphics.apis")
    if gfx["max_texture_size"] is not None and (type(gfx["max_texture_size"]) is not int or gfx["max_texture_size"] < 1):
        raise ValueError("Invalid hardware.json graphics.max_texture_size")
    if document["form_factor"] not in ("tv", "handheld"):
        raise ValueError("Invalid hardware.json form_factor")
    if document["mode"] not in ("default", "performance"):
        raise ValueError("Invalid hardware.json mode")


def check_config(document):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "couchmix-dev.json").write_text(json.dumps(document))
        config = cmdev.LocalConfig(root, publishing=True)
        # Supply a matching game for each destination. Selecting one exercises
        # the real publish settings parser without running builds or uploading.
        for slug, row in config.cfg.get("publish", {}).items():
            game = {"entry": "index.html"} if row.get("targets") == ["web"] else {"exec": ["game"]}
            (root / "couchmix.json").write_text(json.dumps({"games": {slug: game}}))
            itch_target.selected(cmdev.Project.for_publish(root, slug))


class Schemas(unittest.TestCase):
    def test_examples_in_repository(self):
        for project in [*ROOT.glob("console/carts/*"), ROOT / "console/web-runtime/probe", ROOT / "dev/kit/starter"]:
            path = project / "couchmix.json"
            if path.is_file():
                with self.subTest(path=path):
                    document = manifest.loads(path.read_bytes())
                    MANIFEST.validate(document)
                    check_manifest(document)
        config = catalog.load_json((ROOT / "dev/kit/starter/couchmix-dev.json").read_bytes())
        CONFIG.validate(config)
        check_config(config)

    def test_generated_projects(self):
        for command in ("new", "init"):
            with self.subTest(command=command), tempfile.TemporaryDirectory() as directory:
                project = Path(directory) / "example"
                project.mkdir()
                if command == "init":
                    (project / "index.html").write_text("<canvas>")
                args = ["new", "."] if command == "new" else ["init"]
                subprocess.run([sys.executable, TOOL, *args], cwd=project, check=True, capture_output=True)
                for name, schema, check in (("couchmix", MANIFEST, check_manifest),
                                            ("couchmix-dev", CONFIG, check_config)):
                    document = catalog.load_json((project / f"{name}.json").read_bytes())
                    self.assertEqual(document["$schema"], BASE + name + ".schema.json")
                    schema.validate(document)
                    check(document)
                packed = json.loads(cmdev.Project(project).game_files()["couchmix.json"])
                self.assertEqual(set(packed), {"games"})

    def test_json_in_docs(self):
        examples = 0
        for path in (SITE / "src/content/docs").rglob("*.md*"):
            source = path.read_text()
            for match in FENCE.finditer(source):
                examples += 1
                with self.subTest(path=path, line=source.count("\n", 0, match.start()) + 1):
                    info, raw = match.groups()
                    document = catalog.load_json(raw)
                    if 'title="itch/' in info:
                        itch_catalog.validate_approval(document)
                    elif 'title="repos/' in info:
                        catalog.validate_approval(document)
                    elif 'hardware.json' in info:
                        check_hardware_snapshot(document)
                    elif "couchmix-dev.json" in info or "build" in document or "watch" in document:
                        CONFIG.validate(document)
                        check_config(document)
                    else:
                        if "entry" in document or "exec" in document:
                            # Several examples show only one game inside games.
                            document = {"games": {"example": document}}
                        MANIFEST.validate(document)
                        check_manifest(document)
        self.assertGreater(examples, 0, "No JSON examples found in the docs")

    def test_manifest_limits_and_vocabulary(self):
        game = MANIFEST.schema["$defs"]["game"]["properties"]
        self.assertEqual(MANIFEST.schema["properties"]["games"]["maxProperties"], manifest.MAX_GAMES)
        self.assertEqual(game["exec"]["maxItems"], manifest.MAX_ARGS)
        self.assertEqual(game["env"]["maxProperties"], manifest.MAX_ENV)
        self.assertEqual(game["entry"]["maxLength"], manifest.MAX_ARG_LEN)
        tier_spec = MANIFEST.schema["$defs"]["tierSpec"]["properties"]
        for bound in ("min", "best"):
            self.assertEqual(tier_spec[bound]["minimum"], manifest.MIN_HARDWARE_TIER)
            self.assertEqual(tier_spec[bound]["maximum"], manifest.MAX_HARDWARE_TIER)
        for field in manifest.HARDWARE_TIER_FIELDS:
            self.assertEqual(game["hardware"]["properties"][field]["$ref"], "#/$defs/tierSpec")
        ratings = game["content_rating"]["properties"][oars.VERSION]
        self.assertCountEqual(ratings["propertyNames"]["enum"], oars.LABELS)
        self.assertCountEqual(ratings["additionalProperties"]["enum"], oars.VALUES)
        for name in [*manifest.ENV_KEYS, *(prefix + "TEST" for prefix in manifest.ENV_PREFIXES)]:
            with self.subTest(reserved=name):
                self.assertFalse(MANIFEST.is_valid({"games": {"g": {"exec": ["play"], "env": {name: "a"}}}}))

    def test_invalid_manifests(self):
        bad_games = [
            {}, {"-bad": {"entry": "index.html"}}, {"a" * 129: {"exec": ["game"]}},
            {str(i): {"exec": ["play"]} for i in range(manifest.MAX_GAMES + 1)},
        ]
        bad_entries = [
            {}, {"entry": "play.htm"}, {"entry": "../play.html"}, {"entry": "a//b.html"},
            {"entry": "index.html", "exec": ["game"]}, {"entry": "index.html", "env": {}},
            {"exec": []}, {"exec": ["/bin/game"]}, {"exec": ["./game"]}, {"exec": ["game", 1]},
            {"exec": ["game", "x" * 4097]}, {"exec": ["game"] * 33},
            {"exec": ["game"], "path": "games/../demo"}, {"exec": ["game"], "env": {"HOME": "x"}},
            {"exec": ["game"], "players": 9}, {"exec": ["game"], "internet": 1},
            {"exec": ["game"], "players": 2, "multi_profile": 1},
            {"exec": ["game"], "multi_profile": True},
            {"entry": "index.html", "players": 1, "multi_profile": True},
            {"entry": "__couchmix/index.html", "players": 2, "multi_profile": True},
            {"exec": ["game"], "prepare_shaders": 5},
            {"exec": ["game"], "prepare_shaders": []},
            {"exec": ["game"], "prepare_shaders": "prepare.html"},
            {"exec": ["game"], "prepare_shaders": ["../prep"]},
            {"entry": "index.html", "prepare_shaders": ["bin/prep"]},
            {"entry": "index.html", "prepare_shaders": "prepare.js"},
            {"entry": "index.html", "prepare_shaders": "__couchmix/prepare.html", "players": 2, "multi_profile": True},
            {"exec": ["game"], "entry": "index.html", "prepare_shaders": ["game"]},
            {"exec": ["game"], "entry": "index.html", "prepare_shaders": "p.html"},
            {"exec": ["game"], "hardware": {"graphics": {"gles": "3"}}},
            {"exec": ["game"], "hardware": {"tier": "standard"}},
            {"exec": ["game"], "hardware": {"gpu_tier": {}}},
            {"exec": ["game"], "hardware": {"gpu_tier": {"min": 0}}},
            {"exec": ["game"], "hardware": {"cpu_tier": {"min": 11}}},
            {"exec": ["game"], "hardware": {"gpu_tier": {"max": 3}}},
            {"exec": ["game"], "content_rating": {"oars-1.1": {"unknown": "mild"}}},
            {"exec": ["game"], "content_rating": {"oars-1.1": {"social-chat": "severe"}}},
        ]
        for games in [*bad_games, *({"g": entry} for entry in bad_entries)]:
            with self.subTest(games=games):
                document = {"games": games}
                self.assertFalse(MANIFEST.is_valid(document))
                with self.assertRaises((manifest.Refused, ValueError)):
                    check_manifest(document)

        valid_prepare = [
            {"exec": ["game"], "prepare_shaders": ["bin/prep", "--warmup"]},
            {"entry": "index.html", "prepare_shaders": "prepare.html"},
            {"exec": ["game"], "players": 2, "multi_profile": True, "prepare_shaders": ["bin/prep"]},
            {"entry": "index.html", "players": 2, "multi_profile": True, "prepare_shaders": "prepare.html"},
        ]
        for entry in valid_prepare:
            with self.subTest(valid_prepare=entry):
                document = {"games": {"g": entry}}
                MANIFEST.validate(document)
                check_manifest(document)

    def test_development_settings(self):
        target = {"target": "itch:alice/star-hop", "game_id": 123456, "mode": "actions",
                  "targets": ["web"], "exports": {"full": "dist/full"}}
        valid = {"publish": {"star-hop": target}}
        CONFIG.validate(valid)
        check_config(valid)
        unicode_folder = {"publish": {"star-hop": {**target, "exports": {"full": "dist/été/{arch}"}}}}
        CONFIG.validate(unicode_folder)
        check_config(unicode_folder)
        bad_targets = [
            {"mode": "remote"}, {"target": "alice/star-hop"}, {"game_id": 0}, {"targets": []},
            {"targets": ["arm64", "web"]}, {"targets": ["amd64", "amd64"]}, {"targets": ["arm64", "amd64"]},
            {"exports": {"full": "../game"}}, {"exports": {"full": "{cpu}"}}, {"exports": {"demo": "dist"}},
        ]
        invalid = [{"build": []}, {"watch": [1]}, {"console": {}}, {"publish": {"UPPER": target}}]
        invalid.extend({"publish": {"star-hop": {**target, **bad}}} for bad in bad_targets)
        for document in invalid:
            with self.subTest(document=document):
                self.assertFalse(CONFIG.is_valid(document))
                with self.assertRaises((cmdev.Fail, ValueError)):
                    check_config(document)


if __name__ == "__main__":
    unittest.main()
