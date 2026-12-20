#!/usr/bin/env python3
"""Check Codex plugin discovery without starting a model turn or trusting hooks."""
import argparse
import json
import os
from pathlib import Path
import select
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
ID = 'token-shunt@token-shunt-local'
EVENTS = {'sessionStart', 'preToolUse', 'postToolUse', 'subagentStop', 'stop'}
SKILLS = {'token-shunt:bulk-reader', 'token-shunt:code-writer'}


def discover(cwd, env):
    with subprocess.Popen(['codex', 'app-server'], cwd=cwd, env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        buf = b''
        deadline = time.monotonic() + 20

        def request(number, method, params):
            nonlocal buf
            msg = {'jsonrpc': '2.0', 'method': method, 'params': params}
            if number:
                msg['id'] = number
            proc.stdin.write(json.dumps(msg).encode() + b'\n')
            proc.stdin.flush()
            while number:
                while b'\n' not in buf:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not select.select([proc.stdout], [], [], remaining)[0]:
                        raise TimeoutError(method)
                    chunk = os.read(proc.stdout.fileno(), 65536)
                    if not chunk:
                        raise RuntimeError('app-server closed during ' + method)
                    buf += chunk
                line, buf = buf.split(b'\n', 1)
                response = json.loads(line)
                if response.get('id') == number:
                    if 'error' in response:
                        raise RuntimeError(str(response['error']))
                    return response['result']

        try:
            request(1, 'initialize', {'clientInfo': {'name': 'token_shunt_doctor', 'version': '1'},
                                      'capabilities': {'experimentalApi': True}})
            request(None, 'initialized', {})
            params = {'cwds': [str(cwd)]}
            hooks = request(2, 'hooks/list', params)['data'][0]
            skills = request(3, 'skills/list', params)['data'][0]
            return hooks['hooks'], skills['skills']
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()


def verify(cwd, env, installed):
    hooks, skills = discover(cwd, env)
    ours = [h for h in hooks if h.get('pluginId') == ID and h.get('enabled')]
    events = {h['eventName'] for h in ours}
    names = {s['name'] for s in skills if s.get('enabled') and s['name'] in SKILLS}
    print('skills', ', '.join(sorted(names)) or 'missing')
    for hook in ours:
        print(hook['eventName'], hook.get('trustStatus', 'unknown'))
    if events != EVENTS or len(ours) != len(EVENTS) or names != SKILLS:
        raise RuntimeError('incomplete or duplicate Codex registration')
    if any(h.get('trustStatus') not in ('trusted', 'managed') for h in ours):
        if installed:
            raise RuntimeError('review token-shunt in /hooks before use')
        print('Isolated registration confirmed. Hook trust has not been granted.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--installed', action='store_true',
                        help='inspect current Codex settings and require trusted hooks in the current project')
    args = parser.parse_args()
    for cmd in ('codex', 'bash', 'jq', 'python3'):
        if not shutil.which(cmd):
            raise RuntimeError('missing ' + cmd)
    subprocess.run(['bash', '-c', '((BASH_VERSINFO[0] >= 4))'], check=True)
    subprocess.run(['python3', '-c', 'import fcntl, time; time.monotonic_ns()'], check=True)
    if args.installed:
        return verify(Path.cwd(), os.environ, True)
    with tempfile.TemporaryDirectory(prefix='token-shunt-doctor-') as tmp:
        cwd = Path(tmp)
        home = cwd / 'home'
        codex = home / '.codex'
        codex.mkdir(parents=True)
        env = dict(PATH=os.environ['PATH'], HOME=str(home), CODEX_HOME=str(codex))
        subprocess.run([sys.executable, str(ROOT/'scripts/build-codex.py'), '--check'], check=True)
        subprocess.run(['unzip', '-q', str(ROOT/'token-shunt-codex.zip'), '-d', str(cwd/'market')], check=True)
        for command in (['--version'], ['plugin', 'marketplace', 'add', str(cwd/'market')],
                        ['plugin', 'add', ID]):
            result = subprocess.run(['codex'] + command, cwd=cwd, env=env, text=True,
                                    timeout=30, capture_output=True)
            if result.returncode:
                raise RuntimeError(result.stderr.strip() or 'codex command failed')
            print(result.stdout.strip())
        verify(cwd, env, False)


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError) as exc:
        sys.exit('Codex check failed: ' + str(exc))
