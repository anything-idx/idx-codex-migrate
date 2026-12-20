import json
from pathlib import Path
from unittest import mock

from codex_migrate import paths
from codex_migrate.errors import BlockedError, UsageError
from codex_migrate.profiles import doctor, list_profiles

from ..support import Lab


class Profiles(Lab):
    def configure(self, **config) -> None:
        self.config.write_text(json.dumps(config))

    def names(self) -> dict:
        return {item.name: item for item in list_profiles(self.paths, home_root=self.root)}

    def test_sources_are_merged_by_priority(self):
        aliases = self.root / "aliases"
        aliases.write_text(
            f"alias codex1='CODEX_HOME={self.home1} codex --yolo'\n"
            "alias codex9='CODEX_HOME=/elsewhere codex'\nalias ls='ls -l'\n"
        )
        (self.root / ".codex").mkdir()
        (self.root / ".codex7").mkdir()
        (self.root / ".codex-other").mkdir()
        self.configure(profiles={"codex1": {"codex_home": str(self.home1)}}, alias_file=str(aliases))
        found = self.names()
        self.assertEqual(sorted(found), ["codex", "codex1", "codex7", "codex9"])
        self.assertTrue(found["codex1"].alias_matches)
        self.assertEqual((found["codex1"].source, found["codex7"].source), ("config", "discovered"))
        self.assertFalse(found["codex9"].exists)

    def test_symlinked_home_does_not_hide_other_profiles(self):
        link = self.root / "linked"
        link.symlink_to(self.home1)
        self.configure(
            discover_homes=False,
            profiles={
                "codex2": {"codex_home": str(self.home2)},
                "linked": {"codex_home": str(link)},
            },
        )
        self.assertEqual(self.profile("codex2").codex_home, str(self.home2))
        with self.assertRaisesRegex(BlockedError, "symlink"):
            self.profile("linked")

    def test_unknown_and_missing_profiles(self):
        self.configure(discover_homes=False, profiles={"gone": {"codex_home": "/no/such"}})
        for name in ("gone", "unknown"):
            with self.subTest(name=name), self.assertRaises(UsageError):
                self.profile(name)

    def test_invalid_config(self):
        for content in ("{", "[]", '{"profiles": []}', '{"profiles": {"a": {}}}',
                        '{"profiles": {"a": {"codex_home": null}}}'):
            self.config.write_text(content)
            with self.subTest(content=content), self.assertRaises(UsageError):
                self.names()

    def test_doctor_uses_home_root_and_survives_missing_codex(self):
        self.configure(profiles={})
        (self.root / ".codex7").mkdir()
        with mock.patch.dict("os.environ", PATH=""):
            report = doctor(self.paths, home_root=self.root)
        self.assertEqual([item["name"] for item in report["profiles"]], ["codex7"])
        self.assertIn("not found", report["codex_version_error"])

    def test_runtime_path_selection(self):
        with mock.patch.object(paths, "DEFAULT_STATE", self.root / "absent"):
            with mock.patch.dict("os.environ", clear=True):
                self.assertEqual(paths.runtime_paths().state_dir, paths.REPO_ROOT / ".runtime")
            with mock.patch.dict("os.environ", {"CODEX_MIGRATE_RUNTIME": "1"}, clear=True):
                self.assertEqual(paths.runtime_paths().config_file, Path(paths.DEFAULT_CONFIG))
