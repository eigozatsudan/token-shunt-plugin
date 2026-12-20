#!/usr/bin/env python3
"""Build a self-contained local Codex marketplace from the shared hooks."""
import argparse
import json
from pathlib import Path
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'codex'
PLUGIN = 'plugins/token-shunt/'
SHARED = ('check-bash-read', 'check-file-size', 'check-intake-budget', 'write-hook-log',
          'cost_prediction.py', 'delegated_paths.py', 'hook_event.py', 'hook_log.py', 'intake_ledger.py',
          'reader_scope.py', 'sendback_retention.py', 'sendback_session.py',
          'sendback_stop.py', 'session_state.py', 'worker_launch.py')


def encoded(data):
    return (json.dumps(data, indent=2, ensure_ascii=False) + '\n').encode()


def members():
    version = json.loads((ROOT / 'plugin/.claude-plugin/plugin.json').read_bytes())['version']
    manifest = dict(name='token-shunt', version=version,
                    description='Bound shell reads and delegate large-file questions or boilerplate in Codex.',
                    skills='./skills/', hooks='./hooks/hooks.json')
    marketplace = dict(name='token-shunt-local', plugins=[dict(
        name='token-shunt', source=dict(source='local', path='./plugins/token-shunt'),
        policy=dict(installation='AVAILABLE', authentication='ON_INSTALL'),
        category='Productivity')])
    yield '.agents/plugins/marketplace.json', encoded(marketplace), 0o644
    yield PLUGIN + '.codex-plugin/plugin.json', encoded(manifest), 0o644
    for name in SHARED:
        source = ROOT / 'plugin/hooks' / name
        yield PLUGIN + 'hooks/' + name, source.read_bytes(), 0o644 if name.endswith('.py') else 0o755
    for pattern in ('README.md', 'hooks/*', 'skills/*/SKILL.md', 'agents/*.toml'):
        for source in sorted(SOURCE.glob(pattern)):
            if not source.is_file() or source.suffix in ('.pyc', '.pyo') or source.name.startswith('.'):
                continue
            name = source.relative_to(SOURCE).as_posix()
            # Agent TOML files are optional project configuration.
            prefix = '' if name.startswith('agents/') else PLUGIN
            yield prefix + name, source.read_bytes(), 0o644
    yield 'README.md', (SOURCE / 'README.md').read_bytes(), 0o644


def verify(archive):
    with zipfile.ZipFile(archive) as z:
        expected = list(members())
        if z.namelist() != [name for name, _, _ in expected]:
            raise ValueError('Codex ZIP file list changed')
        for name, data, mode in expected:
            if z.read(name) != data or z.getinfo(name).external_attr >> 16 != mode | 0o100000:
                raise ValueError('stale Codex ZIP member: ' + name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='compare the existing ZIP to the sources')
    parser.add_argument('--output', type=Path, default=ROOT / 'token-shunt-codex.zip')
    args = parser.parse_args()
    if args.check:
        verify(args.output)
        return
    with tempfile.TemporaryDirectory(dir=args.output.parent) as tmp:
        archive = Path(tmp) / args.output.name
        with zipfile.ZipFile(archive, 'w') as z:
            for name, data, mode in members():
                info = zipfile.ZipInfo(name)
                info.create_system = 3
                info.external_attr = (mode | 0o100000) << 16
                z.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
        verify(archive)
        archive.replace(args.output)
    print('wrote', args.output)


if __name__ == '__main__':
    main()
