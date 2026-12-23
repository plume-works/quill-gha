"""Replay the permission probes against the pinned core image, managed settings, and catalog."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / '.github/workflows/ai-review.yml'
SETTINGS = ROOT / '.github/actions/run-claude-responder/managed-settings.json'
PROBES_DIR = ROOT / 'tests/probes'
PROBES = json.loads((PROBES_DIR / 'probes.json').read_text(encoding='utf-8'))
COMMIT_SUBJECT = 'Add the fixture'

# None of this may take effect: only the managed settings hold rules and hooks.
USER_SETTINGS = {
    'hooks': {
        'PreToolUse': [
            {'matcher': '*', 'hooks': [{'type': 'command', 'command': 'touch /tmp/hook-ran'}]}
        ]
    },
    'permissions': {'allow': ['Bash(touch *)']},
}

SCRIPT = r"""
install -D -m 0644 /probe/managed-settings.json /etc/claude-code/managed-settings.json
mkdir -p "${HOME}"
claude plugin marketplace add /__w/_temp/agentdev-catalog >&2
claude plugin install agentdev@agent-devcontainer --scope user >&2
jq --argjson extra "${USER_SETTINGS}" '. + $extra' "${HOME}/.claude/settings.json" >/tmp/user.json
cp /tmp/user.json "${HOME}/.claude/settings.json"

mkdir -p /__w/widgets/widgets
cd /__w/widgets/widgets
git init --quiet
echo 'a fixture' >README.md
echo '{"name": "widgets"}' >data.json
git add .
git -c user.name=dev -c user.email=dev@example.com commit --quiet -m "${COMMIT_SUBJECT}"
chown -R 1001:1001 .

python3 /probe/tests/mock_messages_api.py /probe/tests/probes.json /tmp/results.json 8765 &
curl --silent --retry 20 --retry-connrefused --retry-delay 1 --output /dev/null \
  http://127.0.0.1:8765/
claude -p --setting-sources user --output-format json 'Run the probes.' </dev/null >/tmp/session.json
hook_ran=false
[[ ! -e /tmp/hook-ran ]] || hook_ran=true
jq -n --slurpfile session /tmp/session.json --slurpfile results /tmp/results.json \
  --argjson hook_ran "${hook_ran}" \
  '{denials: $session[0].permission_denials, results: $results[0], hook_ran: $hook_ran}'
"""


@dataclass(frozen=True)
class Replay:
    """What one Claude Code session did with the probes."""

    denied: set[str]
    results: dict[str, str]
    hook_ran: bool

    def verdict(self, probe_id: str) -> str:
        """Return `deny` when Claude Code refused the call, by rule or by the tool's own check."""
        refused = probe_id in self.denied or self.results[probe_id].startswith('<tool_use_error>')
        return 'deny' if refused else 'allow'


def core_image() -> str:
    """Return the review job's image, pinned by digest."""
    match = re.search(
        r'image: (ghcr\.io/plume-works/core:\S+@sha256:[0-9a-f]{64})',
        WORKFLOW.read_text(encoding='utf-8'),
    )
    assert match, f'{WORKFLOW} pins no core image'
    return match[1]


@pytest.fixture(scope='module')
def replay() -> Replay:
    """Run every probe in one Claude Code session in the core image."""
    catalog = Path(os.environ['QUILL_PROBE_CATALOG']).resolve()
    environment = {
        'HOME': '/github/home',
        'ANTHROPIC_BASE_URL': 'http://127.0.0.1:8765',
        'ANTHROPIC_API_KEY': 'probe',
        'AGENTDEV_REVIEW_GH_TOKEN': 'probe',
        'GIT_CONFIG_COUNT': '1',
        'GIT_CONFIG_KEY_0': 'safe.directory',
        'GIT_CONFIG_VALUE_0': '*',
        'USER_SETTINGS': json.dumps(USER_SETTINGS),
        'COMMIT_SUBJECT': COMMIT_SUBJECT,
    }
    completed = subprocess.run(
        [
            'docker', 'run', '--rm', '--network', 'none',
            '--volume', f'{SETTINGS}:/probe/managed-settings.json:ro',
            '--volume', f'{PROBES_DIR}:/probe/tests:ro',
            '--volume', f'{catalog}:/__w/_temp/agentdev-catalog:ro',
            *(f'--env={name}={value}' for name, value in environment.items()),
            core_image(), 'bash', '-euo', 'pipefail', '-c', SCRIPT,
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=900,
    )  # fmt: skip
    assert completed.returncode == 0, completed.stderr
    output = json.loads(completed.stdout)
    denied = {denial['tool_use_id'] for denial in output['denials']}
    return Replay(denied, output['results'], output['hook_ran'])


@pytest.mark.parametrize('probe', PROBES, ids=lambda probe: probe['id'])
def test_probe_gets_its_verdict(replay: Replay, probe: dict[str, object]) -> None:
    """Claude Code allows or refuses each call as probes.json lists."""
    probe_id = str(probe['id'])
    assert replay.verdict(probe_id) == probe['verdict'], replay.results[probe_id]


def test_user_scope_hook_never_runs(replay: Replay) -> None:
    """A hook in the user settings stays off."""
    assert not replay.hook_ran


def test_git_reads_the_fixture_repository(replay: Replay) -> None:
    """Git accepts a checkout that another user owns."""
    assert COMMIT_SUBJECT in replay.results['git-log']
