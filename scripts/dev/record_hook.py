import os, sys
p = os.environ.get('CACHE_CLIFF_RECORD')
if p:
    data = sys.stdin.read().replace('\n', ' ')
    with open(p, 'a', encoding='utf-8') as f: f.write(data + '\n')
