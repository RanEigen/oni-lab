"""Single-host queue. Only the installed snapshot and fixed commands execute."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

REPO = 'RanEigen/oni-lab-control'
OWNER = 153046887
ROOT = Path(__file__).resolve().parents[1]
STATE = Path.home() / '.local/state/oni-lab'
KINDS = ('smoke', 'interfaces', 'serial')
PREFIX = '[oni-v1] '
REV = os.getenv('ONI_REVISION', 'local')


def github_error(stderr):
    message = stderr.lower()
    if 'rate limit' in message or 'http 429' in message:
        return 'GitHub rate limit reached'
    if 'http 401' in message or 'gh auth login' in message:
        return 'authentication required'
    if 'http 403' in message:
        return 'access forbidden (HTTP 403)'
    if 'http 404' in message:
        return 'resource missing or inaccessible (HTTP 404)'
    if any(term in message for term in ('timeout', 'timed out', 'dial tcp', 'tls:',
                                        'connection reset', 'eof', 'no such host')):
        return 'network or TLS failure'
    return 'GitHub CLI request failed'


def api(path, method='GET', **data):
    args = ['gh', 'api', '--hostname', 'github.com', '--method', method, path]
    if data:
        args += ['--input', '-']
    try:
        p = subprocess.run(args, input=json.dumps(data) if data else '', text=True,
                           capture_output=True, timeout=45)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f'GitHub {method} {path}: request timed out') from None
    if p.returncode:
        raise RuntimeError(f'GitHub {method} {path}: {github_error(p.stderr)}')
    return json.loads(p.stdout)


def check():
    if api('user')['id'] != OWNER:
        raise RuntimeError('Expected RanEigen on github.com')
    repo = api('repos/' + REPO)
    if not (repo['private'] and repo['owner']['id'] == OWNER and repo['has_issues']
            and repo['full_name'] == REPO and not repo['archived']):
        raise RuntimeError('Expected private control repository with Issues enabled')
    return f"repos/{REPO}/issues"


def pages(url):
    for page in range(1, 101):
        chunk = api(f"{url}{'&' if '?' in url else '?'}per_page=100&page={page}")
        yield from chunk
        if len(chunk) < 100:
            return
    raise RuntimeError('Queue pagination limit reached')


def kind(item):
    if ('pull_request' in item or item['user']['id'] != OWNER or
            item.get('body') not in ('oni-v1', None, '')):
        return None
    return next((k for k in KINDS if item['title'] == PREFIX + k), None)


def summarize(raw):
    libs = raw['simulation_libraries']
    rows = raw.get('sim_import_matches', [])
    result = {'libraries': [lib['sha256'] for lib in libs],
              'imports': len(rows), 'missing': [s for s in raw['missing'] if s != 'initial_save'],
              'unparsed': sum('entry' not in row for row in rows)}
    if 'managed_assembly' in raw:
        result['assembly'] = raw['managed_assembly']['sha256']
    build = raw.get('steam_build_id', '')
    if re.fullmatch('[0-9]{1,20}', build):
        result['steam_build'] = build
    result['matched_per_library'] = [
        sum(row.get('by_library', {}).get(lib['relative_path']) == 'exported'
            for row in rows) for lib in libs]
    result['status'] = ('passed' if rows and not result['missing'] and
                        len(rows) in result['matched_per_library'] else 'blocked')
    return result


def execute(job, folder):
    env = {k: os.environ[k] for k in ('HOME', 'PATH', 'TMPDIR', 'LANG', 'NIX_CC',
           'NIX_CFLAGS_COMPILE', 'NIX_LDFLAGS', 'NIX_BINTOOLS') if k in os.environ}
    env.update(PYTHONDONTWRITEBYTECODE='1', PYTHONNOUSERSITE='1')

    def run(name, args):
        with (folder / name).open('wb') as out, (folder / 'stderr').open('ab') as err:
            return subprocess.run(args, cwd=ROOT, env=env, timeout=600,
                                  stdout=out, stderr=err).returncode

    if job == 'interfaces':
        args = [sys.executable, 'preflight.py', '--interfaces']
        if os.getenv('ONI_GAME_DIR'):
            args += ['--game-dir', os.environ['ONI_GAME_DIR']]
        if run('raw.json', args) in (0, 1):
            return summarize(json.loads((folder / 'raw.json').read_text()))
        return {'status': 'failed', 'stage': 'preflight'}
    if job == 'serial':
        binary = str(folder / 'cell-serial')
        if run('build', ['rustc', '--edition=2021', '-O', 'cell_serial.rs', '-o', binary]):
            return {'status': 'failed', 'stage': 'rustc'}
        env['ONI_SERIAL'] = binary
        tests = ['test_serial_bits']
    elif job == 'smoke':
        tests = ['test_preflight', 'test_oni_lab']
    else:
        raise ValueError('Unknown experiment')
    code = run('tests', [sys.executable, '-m', 'unittest', '-v', *tests])
    return {'status': 'passed' if not code else 'failed', 'stage': 'tests', 'exit': code}


def advise(folder, report):
    # No remote text, raw logs or GitHub tokens in the input. Output stays local.
    prompt = ('仅根据以下实验摘要，用中文给出排查建议。不要读取文件、调用工具或更改系统。'
              + json.dumps(report))
    env = {k: os.environ[k] for k in ('HOME', 'PATH', 'LANG', 'CODEX_HOME',
           'XDG_RUNTIME_DIR', 'SSL_CERT_FILE') if k in os.environ}
    with (folder / 'advice.txt').open('w') as out, (folder / 'codex.log').open('w') as err:
        subprocess.run(['codex', 'exec', '--ephemeral', '--skip-git-repo-check',
                        '--sandbox', 'read-only', prompt], cwd=folder, env=env,
                       stdout=out, stderr=err, timeout=180, check=True)


def tick(db, seed=False):
    base = check()
    if seed:
        seen = {kind(i) for i in pages(base + '?state=all')}
        for k in KINDS:
            if k not in seen:
                api(base, 'POST', title=PREFIX + k, body='oni-v1')
        return
    for i in pages(base + '?state=open&sort=created&direction=asc'):
        job = kind(i)
        if not job:
            continue
        n = int(i['number'])
        url = f'{base}/{n}'
        marker = f'<!-- oni-v1:{n} -->'
        if any(c['user']['id'] == OWNER and (c['body'] or '').startswith(marker)
               for c in pages(url + '/comments')):
            api(url, 'PATCH', state='closed')
            return
        row = db.execute('select job, attempts, result from runs where id=?', (n,)).fetchone()
        if row and row[0] != job:
            continue
        attempts, body = row[1:] if row else (0, None)
        if not body:
            summary = {'status': 'failed', 'stage': 'interrupted'}
            if attempts < 3:
                attempts += 1
                with db:
                    db.execute('insert or replace into runs values (?, ?, ?, null)', (n, job, attempts))
                folder = STATE / str(n) / str(attempts)
                folder.mkdir(parents=True, exist_ok=True)
                try:
                    summary = execute(job, folder)
                except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                    summary = {'status': 'failed', 'stage': type(exc).__name__}
                if summary['status'] == 'failed' and attempts < 3:
                    print(n, job, 'retry next tick', attempts)
                    return
            report = dict(summary, task=job, revision=REV, attempts=attempts)
            body = marker + '\n```json\n' + json.dumps(report, indent=2) + '\n```'
            with db:
                db.execute('update runs set result=? where id=?', (body, n))
            if summary['status'] != 'passed' and os.getenv('ONI_ADVISE') == '1':
                try:
                    advise(STATE / str(n) / str(attempts), report)
                except (OSError, subprocess.SubprocessError):
                    print('Local Codex advice unavailable')
        if check() != base:
            raise RuntimeError('Repository changed')
        api(url + '/comments', 'POST', body=body)
        api(url, 'PATCH', state='closed')
        print(n, job, 'reported')
        return


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--seed', action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (STATE / 'lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        db = sqlite3.connect(STATE / 'runs.sqlite')
        db.execute('create table if not exists runs(id integer primary key, job text, attempts int, result text)')
        tick(db, args.seed)


if __name__ == '__main__':
    main()
