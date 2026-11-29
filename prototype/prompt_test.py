#!/usr/bin/env python3
"""
Prompt test: the production instructions (classify_llm.SYSTEM_PROMPT) against a candidate
that separates ordinary evictions from removals in informal settlements.

Candidates (CANDIDATES, chosen with --candidate; default c3):
c1 (2026-11-23):
  - "no" also covers housing news with no informal settlement involved: tenant or mortgage
    evictions, squatters removed from a single house or apartment, demolition of heritage or
    private buildings, buildings evacuated because they are unsafe;
  - removal is only the removal of homes in an informal settlement: shacks, squatter or
    irregular settlements, camps where people live (including homeless encampments) and
    buildings occupied by many families; housing protest camps are not settlements.
c2 (2026-11-29): c1, plus what counts: slums, favelas, jhuggis, shacks, illegal or unauthorized
    settlements, encroachments where people live, land occupied by many families, and the
    demolition or anti-encroachment drives that remove them.
c3 (2026-11-29): after an audit of the stored history, one "no" list for each edge case family
    found (word coincidences, non-favela communities, home invasions, formal housing news,
    evacuations, punitive demolitions, mining or drug camps, protest camps), and removal only
    when homes are taken down or residents moved out.

Sets (--sets, default reviewed,recent,edge), each classified with both prompts by the same
model, batches and order:
  reviewed  stories reviewed blind (prototype/data/input_scope/reviewed.json): agreement,
            precision and recall against the human answers;
  targeted  eviction stories from the history (--build-targeted): all placed in the Global
            North, where most ordinary evictions are, plus a random sample from the rest.
            No human labels: the output lists every story whose answer changed, for review.
  recent    eviction stories collected after the targeted set was built (--build-recent):
            a random sample plus stories named in RECENT_MUST (false removals seen on the map).
  edge      174 stories from the history picked in the 2026-11-29 audit, with expected answers
            read from the headlines and an edge case family in "group": scored like reviewed,
            plus right answers by family.

Usage:
  python prototype/prompt_test.py --build-targeted          # writes the targeted set
  python prototype/prompt_test.py --build-recent            # writes the recent set
  python prototype/prompt_test.py --out <dir> [--candidate c3] [--sets reviewed,recent,edge] [--model qwen2.5:7b] [--limit N]
"""

import argparse
import csv
import glob
import json
import os
import random
import sys
import time
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, '..')
sys.path.insert(0, HERE)
from classify_llm import DEFAULT_ENDPOINT, PROMPT_VERSION, SYSTEM_PROMPT, call_model, normalize_answer  # noqa: E402
from input_scope_experiment import HUMAN, kept, scores  # noqa: E402,F401

DATA = os.path.join(HERE, 'data', 'prompt_test')
REVIEWED = os.path.join(HERE, 'data', 'input_scope', 'reviewed.json')
GKG_META = os.path.join(HERE, 'data', 'input_scope', 'gkg_metadata.json')

# Last part of the model's place; UN M49 developed regions, as on the map
NORTH = {'United States', 'Canada', 'United Kingdom', 'Ireland', 'Spain', 'Portugal', 'France', 'Germany',
         'Italy', 'Netherlands', 'Belgium', 'Luxembourg', 'Switzerland', 'Austria', 'Denmark', 'Norway',
         'Sweden', 'Finland', 'Iceland', 'Greece', 'Poland', 'Czechia', 'Czech Republic', 'Slovakia', 'Hungary',
         'Slovenia', 'Croatia', 'Romania', 'Bulgaria', 'Estonia', 'Latvia', 'Lithuania', 'Malta', 'Cyprus',
         'Japan', 'Australia', 'New Zealand', 'Israel'}


NO_ANCHOR = 'or another unrelated meaning of the word.'
NO_RULE = ('  "no"  only if the matching word is a coincidence: a person, band or brand name, a sports\n'
           '        club, a US or planned "township", a generic "community", an ordinary neighbourhood\n'
           '        called "barriada", or another unrelated meaning of the word.')
REMOVAL_ANCHOR = 'removal: "none" unless the article is about removing homes in an informal settlement. Then:'
CANDIDATES = {
    # c1 (2026-11-23): cut most false evictions in the Global North, but also lost about 10
    # removals in informal settlements, mostly demolition drives in the South
    'c1': ('2026-11-23.c1', [
        (NO_ANCHOR,
         'or another unrelated meaning of the word. Also "no" for housing news with no informal\n'
         '        settlement involved: a tenant or family evicted from a rented or mortgaged home,\n'
         '        squatters removed from a single house or apartment, a heritage or private building\n'
         '        demolished, or a building evacuated because it is unsafe.'),
        (REMOVAL_ANCHOR,
         'removal: "none" unless homes in an informal settlement are removed: shacks, a squatter or\n'
         '  irregular settlement, or a camp or occupied building where many families live (homeless\n'
         '  encampments count; housing protest camps do not). Ordinary evictions (tenants, mortgages,\n'
         '  squatters in a single house) and demolitions of formal buildings are "none". Then:'),
    ]),
    # c2 (2026-11-29): the c1 cuts, plus what does count, so demolition drives against
    # encroachments and occupied land are kept
    'c2': ('2026-11-29.c2', [
        (NO_ANCHOR,
         'or another unrelated meaning of the word. Also "no" for housing news with no informal\n'
         '        settlement involved: a tenant or family evicted from a rented or mortgaged home,\n'
         '        squatters removed from a single house or apartment, a heritage or private building\n'
         '        demolished or sold to make way for a new development, or a building evacuated\n'
         '        because it is unsafe. Shacks, huts or homes\n'
         '        built without permission on occupied land are informal settlements, not this list.'),
        (REMOVAL_ANCHOR,
         'removal: "none" unless homes in an informal settlement are removed. Informal settlements\n'
         '  include slums, favelas, jhuggis, shacks or huts, squatter, illegal or unauthorized\n'
         '  settlements, encroachments where people live, camps where people live (homeless\n'
         '  encampments count; housing protest camps do not), and land or buildings occupied by many\n'
         '  families. Demolition or anti-encroachment drives that remove such homes count, even when\n'
         '  the article calls them illegal structures. Ordinary evictions (tenants, mortgages,\n'
         '  squatters in a single house) and demolitions of formal buildings or of one person\'s house\n'
         '  are "none". Then:'),
    ]),
    # c3 (2026-11-29): after the audit of the stored history (prototype/data/prompt_test/
    # edge_2026-11-29.json): one "no" list for every edge case family found, and a removal
    # needs homes taken down or people moved out
    'c3': ('2026-11-29.c3', [
        (NO_RULE,
         '  "no"  when no informal settlement is involved, including:\n'
         '        - the matching word is a coincidence: a person, band, brand or place name (Basti\n'
         '          district, Barracas), a sports club, a US or planned "township", "su bastı" (Turkish,\n'
         '          flooded), a garden ("bašti"), a stall or beach shack, an ordinary neighbourhood or village;\n'
         '        - a "comunidade", "comunidad" or "community" that is not a favela: rural, indigenous,\n'
         '          quilombola, riverside, peasant, religious, ethnic, school or online communities. In\n'
         '          Brazilian news a "comunidade" in a city where police operate or residents live is\n'
         '          usually a favela: "yes";\n'
         '        - an "invasão" or "invasion" of a house by robbers (home invasion); land occupations are "yes";\n'
         '        - housing news about formal homes: a tenant or family evicted from a rented, mortgaged or\n'
         '          family home, squatters in a single house or apartment, a heritage, private or public\n'
         '          building demolished or sold for a new development, a building evacuated after a fire,\n'
         '          gas leak, explosion, bomb threat or structural damage ("desalojo" often means evacuation);\n'
         '        - the house of an accused person, criminal or politician demolished as punishment;\n'
         '        - mining, guerrilla or drug camps dismantled; housing protest camps.\n'
         '        Shacks, huts or homes built without permission on occupied land are informal settlements.'),
        (REMOVAL_ANCHOR,
         'removal: "none" unless homes in an informal settlement are taken down or their residents moved\n'
         '  out. Informal settlements include slums, favelas, jhuggis, shacks or huts, squatter, illegal\n'
         '  or unauthorized settlements, encroachments where people live, camps where people live\n'
         '  (homeless and migrant encampments count) and land or buildings occupied by many families.\n'
         '  Demolition or anti-encroachment drives that remove such homes count, even when the article\n'
         '  calls them illegal structures. Fires, floods, crime, police raids or a demolished drug bunker\n'
         '  inside a settlement are relevant but removal "none". Then:'),
    ]),
}


def candidate_prompt(name='c3'):
    """The production prompt with a candidate's edits; fails loudly if the base text changed."""
    p = SYSTEM_PROMPT
    for old, new in CANDIDATES[name][1]:
        if p.count(old) != 1:
            sys.exit(f'base prompt changed, edit not applied: {old!r}')
        p = p.replace(old, new)
    return p


RECENT_FROM, RECENT_TO = '2026-11-22', '2026-11-28'
RECENT_N = 50
RECENT_MUST = {'2026-11-26-0385'}  # Perdizes house where a private school stands, demolished for a building


def eviction_stories(first='0000', last='9999'):
    """Eviction stories (one face per story) from the saved history between two days."""
    stories = {}
    for path in sorted(glob.glob(os.path.join(ROOT, 'data', 'gkg', '*', '*', '*.jsonl'))):
        if not first <= os.path.basename(path)[:10] <= last:
            continue
        with open(path, encoding='utf-8') as f:
            for line in f:
                r = json.loads(line)
                if r.get('removal') and r['story_id'] not in stories:
                    stories[r['story_id']] = r
    items = []
    for sid, r in sorted(stories.items()):
        country = (r.get('place') or '').split(',')[-1].strip()
        items.append({'id': sid, 'title': r['title'], 'url': r['url'], 'language': r['language'],
                      'gdelt_locations': '; '.join(l['name'] for l in r['locations'][:3]),
                      'place': r.get('place', ''), 'stored_relevant': r['relevant'], 'stored_removal': r['removal'],
                      'stored_prompt': r.get('prompt_version'), 'group': 'north' if country in NORTH else 'south'})
    return items


def build_recent(seed=1):
    items = eviction_stories(RECENT_FROM, RECENT_TO)
    must = [i for i in items if i['id'] in RECENT_MUST]
    rest = [i for i in items if i['id'] not in RECENT_MUST]
    sample = must + random.Random(seed).sample(rest, min(RECENT_N - len(must), len(rest)))
    out = os.path.join(DATA, f'recent_{RECENT_TO}.json')
    with open(out, 'w', encoding='utf-8') as f:
        json.dump(sample, f, ensure_ascii=False, indent=0)
    print(f'{len(items)} eviction stories from {RECENT_FROM} to {RECENT_TO}: {len(sample)} kept '
          f'({len(must)} named) -> {out}')


def build_targeted(seed=1, south_n=60):
    """All eviction stories in the Global North up to 2026-11-21, plus a sample of the rest."""
    items = eviction_stories(last='2026-11-21')
    north = [i for i in items if i['group'] == 'north']
    south = [i for i in items if i['group'] == 'south']
    rng = random.Random(seed)
    sample = rng.sample(south, min(south_n, len(south)))
    os.makedirs(DATA, exist_ok=True)
    out = os.path.join(DATA, 'targeted_2026-11-23.json')
    with open(out, 'w', encoding='utf-8') as f:
        json.dump(north + sample, f, ensure_ascii=False, indent=0)
    print(f'{len(stories)} eviction stories: {len(north)} in the Global North (all kept), '
          f'{len(south)} elsewhere ({len(sample)} sampled) -> {out}')


def run(items, prompt, model, endpoint, batch, label):
    answers, tokens, t0 = {}, Counter(), time.perf_counter()
    for i in range(0, len(items), batch):
        group = items[i:i + batch]
        got, usage = call_model(endpoint, model, group, system_prompt=prompt)
        tokens.update({k: v for k, v in usage.items() if isinstance(v, int)})
        by_id = {str(a.get('id')): a for a in got if isinstance(a, dict)}
        for j, it in enumerate(group):
            a = by_id.get(it['id']) or (got[j] if len(got) == len(group) and isinstance(got[j], dict) else {})
            answers[it['id']] = {**normalize_answer(a), 'answered': bool(a)}
        done = min(i + batch, len(items))
        print(f'  {label}: {done}/{len(items)} ({(time.perf_counter() - t0) / done:.1f}s per item)', flush=True)
    return answers, dict(tokens), round(time.perf_counter() - t0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--build-targeted', action='store_true')
    ap.add_argument('--build-recent', action='store_true')
    ap.add_argument('--targeted', default=os.path.join(DATA, 'targeted_2026-11-23.json'))
    ap.add_argument('--recent', default=os.path.join(DATA, f'recent_{RECENT_TO}.json'))
    ap.add_argument('--edge', default=os.path.join(DATA, 'edge_2026-11-29.json'))
    ap.add_argument('--out')
    ap.add_argument('--model', default='qwen2.5:7b')
    ap.add_argument('--endpoint', default=DEFAULT_ENDPOINT)
    ap.add_argument('--batch', type=int, default=5)
    ap.add_argument('--limit', type=int, help='first N items of each set (quick check)')
    ap.add_argument('--candidate', default='c3', choices=sorted(CANDIDATES))
    ap.add_argument('--sets', default='reviewed,recent,edge',
                    help='comma list of reviewed, targeted, recent, edge')
    ap.add_argument('--show-prompt', action='store_true')
    args = ap.parse_args()
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    if args.build_targeted:
        return build_targeted()
    if args.build_recent:
        return build_recent()
    cand = candidate_prompt(args.candidate)
    if args.show_prompt:
        print(cand)
        return
    if not args.out:
        sys.exit('--out is required')
    os.makedirs(args.out, exist_ok=True)

    with open(REVIEWED, encoding='utf-8') as f:
        reviewed = json.load(f)
    with open(GKG_META, encoding='utf-8') as f:
        meta = json.load(f)
    for it in reviewed:
        it['gdelt_locations'] = '; '.join((meta.get(it['url']) or {}).get('locations', [])[:3])
    with open(args.targeted, encoding='utf-8') as f:
        targeted = json.load(f)
    with open(args.recent, encoding='utf-8') as f:
        recent = json.load(f)
    with open(args.edge, encoding='utf-8') as f:
        edge = json.load(f)
    chosen = args.sets.split(',')
    sets = [(n, items) for n, items in (('reviewed', reviewed), ('targeted', targeted), ('recent', recent),
                                         ('edge', edge)) if n in chosen]
    if args.limit:
        sets = [(n, items[:args.limit]) for n, items in sets]

    res = {'model': args.model, 'base_prompt': PROMPT_VERSION, 'candidate_prompt': CANDIDATES[args.candidate][0],
           'run_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'sets': {}}
    rows = []
    for name, items in sets:
        base = run(items, SYSTEM_PROMPT, args.model, args.endpoint, args.batch, f'{name} base')
        new = run(items, cand, args.model, args.endpoint, args.batch, f'{name} candidate')
        b, c = base[0], new[0]
        s = {'items': len(items), 'seconds': {'base': base[2], 'candidate': new[2]},
             'tokens': {'base': base[1], 'candidate': new[1]},
             'unanswered': {'base': sum(not a['answered'] for a in b.values()),
                            'candidate': sum(not a['answered'] for a in c.values())}}
        if name in ('reviewed', 'edge'):  # sets with expected answers
            s['base'] = scores(items, b)
            s['candidate'] = scores(items, c)
            ok = lambda ans, i: kept(ans[i['id']]) == (i['human_relevant'] == 'yes')  # noqa: E731
            s['only_base_right'] = sum(ok(b, i) and not ok(c, i) for i in items)
            s['only_candidate_right'] = sum(ok(c, i) and not ok(b, i) for i in items)
            rem_ok = lambda ans, i: (ans[i['id']]['removal'] is not None) == bool(i['human_removal'])  # noqa: E731
            if name == 'edge':  # right answers by edge case family: kept or dropped, and removal
                s['by_family'] = {g: {'items': len(sub),
                                      'kept_right_base': sum(ok(b, i) for i in sub),
                                      'kept_right_candidate': sum(ok(c, i) for i in sub),
                                      'removal_right_base': sum(rem_ok(b, i) for i in sub),
                                      'removal_right_candidate': sum(rem_ok(c, i) for i in sub)}
                                  for g in sorted({i['group'] for i in items})
                                  for sub in [[i for i in items if i['group'] == g]]}
        else:
            for g in sorted({i['group'] for i in items}):
                sub = [i for i in items if i['group'] == g]
                s[g] = {'items': len(sub),
                        'removal_base': sum(b[i['id']]['removal'] is not None for i in sub),
                        'removal_candidate': sum(c[i['id']]['removal'] is not None for i in sub),
                        'relevant_base': sum(b[i['id']]['relevant'] == 'yes' for i in sub),
                        'relevant_candidate': sum(c[i['id']]['relevant'] == 'yes' for i in sub)}
        res['sets'][name] = s
        for i in items:
            x, y = b[i['id']], c[i['id']]
            if (x['relevant'], x['removal']) != (y['relevant'], y['removal']):
                rows.append([name, i.get('group', ''), i['id'], i['language'], i['title'], i['url'],
                             i.get('human_relevant', ''), i.get('human_removal', ''),
                             x['relevant'], x['removal'] or '', x['reason'], y['relevant'], y['removal'] or '', y['reason']])

    with open(os.path.join(args.out, 'prompt_test_result.json'), 'w', encoding='utf-8') as f:
        json.dump(res, f, ensure_ascii=False, indent=2)
    with open(os.path.join(args.out, 'prompt_test_changed.csv'), 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(['set', 'group', 'id', 'language', 'title', 'url', 'human_relevant', 'human_removal',
                    'base_relevant', 'base_removal', 'base_reason', 'cand_relevant', 'cand_removal', 'cand_reason'])
        w.writerows(rows)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    print(f'{len(rows)} stories changed answer -> prompt_test_changed.csv')


if __name__ == '__main__':
    main()
