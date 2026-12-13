"""Local advisory scope check; PR mode evaluates API file paths using base-branch policy."""
import argparse
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

def load_policy():
    return json.loads((ROOT / '.github/module-owners.json').read_text(encoding='utf-8'))

def allowed(path, lane):
    return path in lane['files'] or any(path.startswith(prefix) for prefix in lane['prefixes'])

def violations(paths, lane):
    return sorted(set(p for p in paths if not allowed(p, lane)))

def author_lane(author, policy):
    if author.casefold() == policy['lead'].casefold():
        return 'lead'
    matches = [name for name, value in policy['lanes'].items()
               if value['github'] and value['github'].casefold() == author.casefold()]
    if len(matches) != 1:
        raise ValueError('PR author must be registered to exactly one lane by the lead')
    return matches[0]

def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT)

def local_paths(base):
    merge_base = git('merge-base', base, 'HEAD').decode().strip()
    # Includes staged, unstaged and committed changes; report both sides of renames.
    tracked = git('diff', '--name-only', '-z', '--no-renames', merge_base)
    untracked = git('ls-files', '--others', '--exclude-standard', '-z')
    return [os.fsdecode(x) for x in (tracked + untracked).split(b'\0') if x]

def pr_paths(event):
    pr = event['pull_request']
    repo = event['repository']['full_name']
    expected = int(pr['changed_files'])
    if expected > 3000:
        raise ValueError('PR exceeds GitHub files API limit; split it')
    paths, seen = [], 0
    for page in range(1, 32):
        url = f"{os.environ['GITHUB_API_URL']}/repos/{repo}/pulls/{int(pr['number'])}/files?per_page=100&page={page}"
        req = urllib.request.Request(url, headers={'Authorization': 'Bearer '+os.environ['GH_TOKEN'],
             'Accept':'application/vnd.github+json','User-Agent':'swarm-scope-check'})
        with urllib.request.urlopen(req, timeout=30) as response:
            data = json.load(response)
        for f in data:
            paths.append(f['filename'])
            if f.get('previous_filename'):
                paths.append(f['previous_filename'])
        seen += len(data)
        if len(data) < 100:
            break
    if seen != expected:
        raise ValueError('PR changed-file count differs from event; rerun for current head')
    # Ensure the file list still represents the event head, not a newer push.
    req = urllib.request.Request(f"{os.environ['GITHUB_API_URL']}/repos/{repo}/pulls/{int(pr['number'])}", headers={
        'Authorization':'Bearer '+os.environ['GH_TOKEN'], 'Accept':'application/vnd.github+json', 'User-Agent':'swarm-scope-check'})
    with urllib.request.urlopen(req, timeout=30) as response:
        current = json.load(response)
    if current['head']['sha'] != pr['head']['sha'] or current['base']['sha'] != pr['base']['sha']:
        raise ValueError('PR changed during check; update/re-run on latest event')
    return paths

def main():
    policy = load_policy()
    parser = argparse.ArgumentParser()
    parser.add_argument('--lane', choices=['lead', *policy['lanes']])
    parser.add_argument('--base', default='origin/main')
    parser.add_argument('--pr', action='store_true')
    args = parser.parse_args()
    try:
        if args.pr:
            event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text(encoding='utf-8'))
            lane = author_lane(event['pull_request']['user']['login'], policy)
            paths = pr_paths(event) if lane != 'lead' else []
        elif args.lane:
            lane, paths = args.lane, local_paths(args.base)
        else:
            parser.error('use --lane or --pr')
        bad = [] if lane == 'lead' else violations(paths, policy['lanes'][lane])
        if bad:
            print('Outside assigned module (ask lead; do not delete work):')
            for item in bad:
                print(repr(item))
            return 1
        print(f'Module scope passed: {lane}')
        return 0
    except (ValueError, OSError, subprocess.CalledProcessError, KeyError) as exc:
        print(f'Scope check failed: {exc}', file=sys.stderr)
        return 1

if __name__ == '__main__':
    sys.exit(main())
