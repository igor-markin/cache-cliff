"""Build the dev-only recorder plugin in a directory outside the repo and print its path.

The recorder is not kept as a plugin inside this repository: Claude Desktop rejects a repository
that contains a second .claude-plugin/plugin.json ("found nested").

  DIR=$(python3 scripts/dev/make_recorder.py)
  CACHE_CLIFF_RECORD=/tmp/rec.jsonl claude --plugin-dir "$DIR" ...
"""
import json, os, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
EVENTS = ('SessionStart', 'UserPromptSubmit', 'PostToolUse', 'Stop')


def build(dst=None):
    dst = dst or tempfile.mkdtemp(prefix='cache-cliff-recorder-')
    os.makedirs(os.path.join(dst, '.claude-plugin'), exist_ok=True)
    os.makedirs(os.path.join(dst, 'hooks'), exist_ok=True)
    manifest = {'name': 'cache-cliff-recorder', 'version': '0.0.0',
                'description': 'Dev only: records raw hook payloads to $CACHE_CLIFF_RECORD (JSONL) for fixtures. Never install.'}
    cmd = 'python3 "%s"' % os.path.join(HERE, 'record_hook.py')
    hooks = {'hooks': {e: [{'hooks': [{'type': 'command', 'command': cmd, 'timeout': 5}]}] for e in EVENTS}}
    with open(os.path.join(dst, '.claude-plugin', 'plugin.json'), 'w') as f: json.dump(manifest, f, indent=1)
    with open(os.path.join(dst, 'hooks', 'hooks.json'), 'w') as f: json.dump(hooks, f, indent=1)
    return dst


if __name__ == '__main__':
    print(build(sys.argv[1] if len(sys.argv) > 1 else None))
