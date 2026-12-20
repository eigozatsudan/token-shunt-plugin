"""Exercise the exact build verifier with Python and zipinfo-only PATHs."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import warnings
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def missing_hook_files(zip_path, hooks_dir):
    """Hook files present in `hooks_dir` but absent from `zip_path`.

    The basis is the real file set, not `hooks.json`: that file names only
    the entry points, so a missing imported module (`intake_ledger.py`,
    `delegated_paths.py`, `grep_bounds.py`) leaves the command-based check
    reporting nothing while the shipped plugin fails on import. `be4c0d3`
    shipped exactly that way.

    Compares by the path under `hooks/` so a file dropped into a
    subdirectory is not silently matched by a same-named file elsewhere.
    """
    hooks_dir = Path(hooks_dir)
    required = {
        str(path.relative_to(hooks_dir))
        for path in hooks_dir.rglob('*')
        if path.is_file() and '__pycache__' not in path.parts
    }
    with zipfile.ZipFile(zip_path) as archive:
        shipped = {
            name[len('hooks/'):] for name in archive.namelist()
            if name.startswith('hooks/') and not name.endswith('/')
        }
    return required - shipped


def hooks_json_command_names(hooks_json_path):
    """Every hook basename `hooks.json` registers a `command` for.

    Walks the whole structure rather than a fixed set of matcher keys, so a
    new PreToolUse/PostToolUse block (or a new hook added to an existing
    one) is picked up without this helper needing to change too.
    """
    names = set()

    def walk(node):
        if isinstance(node, dict):
            command = node.get('command')
            if isinstance(command, str):
                names.add(command.rsplit('/', 1)[-1])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(json.loads(Path(hooks_json_path).read_text()))
    return names


HOOKS = sorted(hooks_json_command_names(ROOT / 'plugin/hooks/hooks.json'))


class ZipVerificationTests(unittest.TestCase):
    def test_shipped_archive_matches_plugin_contents(self):
        plugin = ROOT / 'plugin'
        files = {path.relative_to(plugin).as_posix(): path for path in plugin.rglob('*')
                 if path.is_file() and '__pycache__' not in path.parts
                 and path.suffix not in ('.pyc', '.pyo')}
        with zipfile.ZipFile(ROOT / 'token-shunt.zip') as archive:
            for hook in HOOKS:
                self.assertTrue(archive.getinfo('hooks/' + hook).external_attr >> 16 & 0o111, hook)
            self.assertEqual(set(files), {f.filename for f in archive.infolist() if not f.is_dir()})
            for name, source in files.items():
                with self.subTest(name=name):
                    self.assertTrue(archive.read(name) == source.read_bytes(),
                                    f'Stale archive member {name}; run scripts/build-zip.sh')
                    self.assertEqual(archive.getinfo(name).external_attr >> 16 & 0o111,
                                     source.stat().st_mode & 0o111)

    def test_dirty_tree_build_excludes_caches_both_backends(self):
        for backend in ('zip', 'python3'):
            with self.subTest(backend=backend), tempfile.TemporaryDirectory() as tmp:
                if not shutil.which(backend):
                    self.fail(f'{backend} required to test builder')
                root = Path(tmp)
                (root / 'scripts').mkdir()
                shutil.copy2(ROOT / 'scripts/build-zip.sh', root / 'scripts/build-zip.sh')
                shutil.copytree(ROOT / 'plugin', root / 'plugin')
                for hook in HOOKS:
                    (root / 'plugin/hooks' / hook).chmod(0o644)
                for name in ('__pycache__/root.pyc', 'hooks/__pycache__/nested.pyc',
                             'hooks/loose.pyc', 'hooks/legacy.pyo'):
                    path = root / 'plugin' / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(b'stale bytecode')
                bindir = root / 'bin'
                bindir.mkdir()
                # The zip branch also exercises verification without Python.
                for tool in ('bash', 'dirname', 'chmod', 'rm', 'mv', 'mktemp', 'awk', backend,
                             *(['zipinfo'] if backend == 'zip' else [])):
                    os.symlink(shutil.which(tool), bindir / tool)
                result = subprocess.run(['/bin/bash', str(root / 'scripts/build-zip.sh')],
                                        env={**os.environ, 'PATH': str(bindir)}, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                with zipfile.ZipFile(root / 'token-shunt.zip') as archive:
                    names = archive.namelist()
                    self.assertIn('.claude-plugin/plugin.json', names)
                    self.assertFalse(any('__pycache__' in n.split('/') or n.endswith(('.pyc', '.pyo'))
                                         for n in names), names)
                    for hook in HOOKS:
                        self.assertTrue(archive.getinfo('hooks/' + hook).external_attr >> 16 & 0o111)

    def test_archive_contract_both_backends(self):
        source = (ROOT / 'scripts/build-zip.sh').read_text()
        verifier = source[source.index('verify() {'):source.index('\nverify "$ZIP"')]
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            for backend in ('python3', 'zipinfo'):
                if not shutil.which(backend):
                    self.fail(f'{backend} required to test verifier')
                bindir = tmp / backend
                bindir.mkdir()
                for tool in (backend, 'awk'):
                    os.symlink(shutil.which(tool), bindir / tool)
                for prefix in ('', 'plugin/'):
                    for defect in ('none', 'missing', 'not_executable', 'duplicate', 'wrong_directory', 'extra_manifest', 'mode_without_type',
                                   'cache_dir', 'root_cache', 'pyc', 'pyo'):
                        with self.subTest(backend=backend, prefix=prefix, defect=defect):
                            archive = tmp / 'test.zip'
                            with warnings.catch_warnings():
                                warnings.simplefilter('ignore', UserWarning)
                                with zipfile.ZipFile(archive, 'w') as z:
                                    z.writestr(prefix + '.claude-plugin/plugin.json', '{}')
                                    for hook in HOOKS:
                                        if hook == 'record-intake' and defect == 'missing':
                                            continue
                                        path = prefix + 'hooks/' + hook
                                        if hook == 'record-intake' and defect == 'wrong_directory':
                                            path = prefix + 'elsewhere/' + hook
                                        entry = zipfile.ZipInfo(path)
                                        mode = 0o100644 if hook == 'record-intake' and defect == 'not_executable' else 0o100755
                                        if defect == 'mode_without_type':
                                            mode = 0o755
                                        entry.external_attr = mode << 16
                                        z.writestr(entry, '#!/bin/sh\n')
                                        if hook == 'record-intake' and defect == 'duplicate':
                                            z.writestr(entry, '#!/bin/sh\n')
                                    if defect == 'extra_manifest':
                                        z.writestr('other/.claude-plugin/plugin.json', '{}')
                                    cache_paths = {'cache_dir': 'hooks/__pycache__/data',
                                                   'root_cache': '__pycache__/', 'pyc': 'hooks/stale.pyc',
                                                   'pyo': 'hooks/stale.pyo'}
                                    if defect in cache_paths:
                                        z.writestr(prefix + cache_paths[defect], 'stale')
                            result = subprocess.run(['/bin/bash', '-c', verifier + '\nverify "$@"', 'test', str(archive), *HOOKS],
                                                    env={**os.environ, 'PATH': str(bindir), 'LC_ALL': 'C'}, capture_output=True, text=True)
                            self.assertEqual(result.returncode == 0, defect in ('none', 'mode_without_type'), result.stderr)

    def test_a_missing_non_command_module_is_caught(self):
        """`hooks.json` names only the entry points. The modules they import
        -- `intake_ledger.py`, `delegated_paths.py`, `grep_bounds.py` -- are
        not `command` values, so a basis built from `hooks.json` reports an
        empty `missing` set while the shipped plugin is broken on import.
        The basis has to be the real file set of `plugin/hooks/`.
        """
        with tempfile.TemporaryDirectory() as tmp:
            defective = Path(tmp) / 'defective.zip'
            dropped = 'hooks/intake_ledger.py'
            with zipfile.ZipFile(ROOT / 'token-shunt.zip') as src, \
                    zipfile.ZipFile(defective, 'w') as dst:
                for item in src.infolist():
                    if item.filename == dropped:
                        continue
                    dst.writestr(item, src.read(item.filename))
            missing = missing_hook_files(defective, ROOT / 'plugin/hooks')
        self.assertEqual(sorted(missing), ['intake_ledger.py'])

    def test_shipped_zip_has_every_hook_file(self):
        """Catches the shape of be4c0d3: a file present in `plugin/hooks/`
        but missing from the committed token-shunt.zip, with no build step
        run in between. `be4c0d3` itself lost `delegated_paths.py`, which no
        `command` names. This does not rebuild the zip -- it checks the
        committed one, so it fails the moment someone adds a hook file
        without re-running scripts/build-zip.sh.
        """
        missing = missing_hook_files(ROOT / 'token-shunt.zip',
                                     ROOT / 'plugin/hooks')
        self.assertFalse(
            missing,
            f'token-shunt.zip is missing hook files: {sorted(missing)}')

    def test_shipped_zip_has_every_hooks_json_command(self):
        """Catches the shape of be4c0d3: a hook registered in hooks.json but
        missing from the committed token-shunt.zip, with no build step run
        in between to catch it. This does not rebuild the zip -- it checks
        the committed one, so it fails the moment someone commits a hooks.json
        change without also re-running scripts/build-zip.sh (or edits the
        zip's contents directly and drops an entry).
        """
        zip_path = ROOT / 'token-shunt.zip'
        with zipfile.ZipFile(zip_path) as archive:
            shipped = {name.rsplit('/', 1)[-1] for name in archive.namelist()}
        required = hooks_json_command_names(ROOT / 'plugin/hooks/hooks.json')
        missing = required - shipped
        self.assertFalse(
            missing,
            f'{zip_path} is missing hooks.json commands: {sorted(missing)}')


if __name__ == '__main__':
    unittest.main()
