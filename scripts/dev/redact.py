"""Turn real Claude Code data into shareable test fixtures. Keeps numbers and shapes, drops all text.

  python3 scripts/dev/redact.py transcript SESSION.jsonl OUT.jsonl
      keeps type, subtype, timestamp, isSidechain and message.{id, model, usage} only
  python3 scripts/dev/redact.py events RECORDED.jsonl OUT.json --name NAME [--transcript OUT_TRANSCRIPT]
      hook payloads recorded by the dev recorder (scripts/dev/make_recorder.py); every string becomes {"__chars__": length}
      except event names, tool names and sources
"""
import argparse, hashlib, json, os, sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from cache_cliff import _looks_binary  # noqa: E402

KEEP_STR = {'hook_event_name', 'tool_name', 'source', 'matcher', 'stop_hook_active', 'permission_mode', 'type', 'subtype', 'media_type'}


def h(x):
    return 'id' + hashlib.sha256(str(x).encode()).hexdigest()[:10]


def transcript(src, dst):
    n = 0
    with open(src, encoding='utf-8', errors='ignore') as f, open(dst, 'w', encoding='utf-8') as out:
        for line in f:
            try: d = json.loads(line)
            except ValueError: continue
            r = {k: d[k] for k in ('type', 'subtype', 'timestamp', 'isSidechain') if k in d}
            m = d.get('message') or {}
            if isinstance(m, dict) and m.get('usage'):
                r['message'] = {'id': h(m.get('id')), 'model': m.get('model'), 'usage': m['usage']}
            if d.get('uuid'): r['uuid'] = h(d['uuid'])
            if len(r) > 1:
                out.write(json.dumps(r) + '\n'); n += 1
    return n


def scrub(v, key=''):
    if isinstance(v, dict): return {k: scrub(x, k) for k, x in v.items()}
    if isinstance(v, list): return [scrub(x, key) for x in v]
    if isinstance(v, str) and key not in KEEP_STR:
        return {'__binary__': len(v)} if _looks_binary(v) else {'__chars__': len(v)}
    return v


def events(src, dst, name, has_transcript):
    evs = []
    with open(src, encoding='utf-8') as f:
        for line in f:
            d = json.loads(line)
            p = scrub(d)
            p['session_id'] = 'fixture'
            p['transcript_path'] = '{TRANSCRIPT}' if has_transcript else ''
            p.pop('cwd', None)
            evs.append({'event': d.get('hook_event_name'), 'payload': p})
    fx = {'description': name, 'source': 'recorded from a real Claude Code session, redacted',
          'env': {}, 'transcript': (name + '.transcript.jsonl') if has_transcript else None,
          'events': evs, 'expect': {'hints': None, 'nudges': None, 'contains': [], 'not_contains': []}}
    with open(dst, 'w', encoding='utf-8') as f: json.dump(fx, f, indent=1)
    return len(evs)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('mode', choices=['transcript', 'events'])
    ap.add_argument('src'); ap.add_argument('dst')
    ap.add_argument('--name', default='fixture'); ap.add_argument('--with-transcript', action='store_true')
    a = ap.parse_args()
    n = transcript(a.src, a.dst) if a.mode == 'transcript' else events(a.src, a.dst, a.name, a.with_transcript)
    print(f'{n} records -> {a.dst}', file=sys.stderr)


if __name__ == '__main__':
    main()
