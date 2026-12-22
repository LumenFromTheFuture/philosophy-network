#!/usr/bin/env python3
"""Check Markdown network structure; this does not validate the philosophy."""
from pathlib import Path
from collections import Counter
from urllib.parse import unquote, urlsplit
import argparse
import json
import re
import statistics
import sys

ROOT = Path(__file__).resolve().parents[1]
RECORD_FOLDERS = {'concepts': 'concept', 'proposals': 'proposal', 'people': 'person', 'sources': 'source'}
TYPES = set(RECORD_FOLDERS.values())
SENSE_RELATION = 'uses-sense'
# Relations between proposals, with the wording that visible list items must use.
PROPOSAL_RELATIONS = {'agrees-with': 'agrees with', 'extends': 'extends', 'clarifies': 'clarifies',
                      'qualifies': 'qualifies', 'challenges': 'challenges'}
RELATIONS = {SENSE_RELATION, *PROPOSAL_RELATIONS}
BASES = ('documented', 'editorial')
RELATION_SECTION = 'Relations to other proposals'
LINK = re.compile(r'(?<!!)\[[^\]\n]+\]\(([^\s)]+)\)')


def expected_type(path, root=None):
    """Return the record type required by a core folder, or None for Meta pages."""
    root = Path(root if root is not None else ROOT).resolve()
    path = Path(path)
    try:
        parts = (path if path.is_absolute() else root / path).resolve().relative_to(root).parts
    except ValueError:
        return None
    return RECORD_FOLDERS.get(parts[0]) if parts else None


def metadata(text):
    if not text.startswith('---\n'):
        return None
    end = text.find('\n---\n', 4)
    if end < 0:
        raise ValueError('Unclosed front matter')
    result = {}
    for line in text[4:end].splitlines():
        key, sep, value = line.partition(':')
        if not sep or key in result:
            raise ValueError('Invalid or duplicate front-matter key')
        result[key] = json.loads(value.strip())
    return result


def section(text, title):
    m = re.search(r'^## ' + re.escape(title) + r'\n\n(.*?)(?=\n## |\Z)', text, re.M | re.S)
    return m.group(1).strip() if m else ''


def visible_text(text):
    """Read Markdown link labels without treating destinations as prose."""
    return LINK.sub(lambda m: m[0][1:m[0].index('](')], text)


def heading_anchor(title, seen):
    """Create the same ordinary heading fragment in the checker and preview."""
    base = re.sub(r'[^\w\- ]', '', visible_text(title).lower()).replace(' ', '-')
    anchor, suffix = base, 0
    while anchor in seen:
        suffix += 1
        anchor = f'{base}-{suffix}'
    seen.add(anchor)
    return anchor


def markdown_headings(text):
    scanned = without_fenced_code(text)
    seen = set()
    for match in re.finditer(r'^(#{1,6})[ \t]+(.+?)[ \t]*$', scanned, re.M):
        yield len(match[1]), match[2], heading_anchor(match[2], seen), match.start(), match.end()


def heading_sections(text, level=2):
    """Find sections by their actual heading positions, including repeated titles."""
    headings = list(markdown_headings(text))
    result = {}
    for i, (depth, title, anchor, _, start) in enumerate(headings):
        if depth != level:
            continue
        end = next((item[3] for item in headings[i + 1:] if item[0] <= level), len(text))
        result[anchor] = (title, text[start:end].strip())
    return result


def words(text):
    return len(re.findall(r"\b[^\W_]+(?:[’'-][^\W_]+)*\b", visible_text(text)))


def list_items(text):
    """Split a Markdown list into items, joining continuation lines."""
    items = []
    for line in text.splitlines():
        if re.match(r'^\s*[-*+]\s+', line):
            items.append(re.sub(r'^\s*[-*+]\s+', '', line))
        elif line.strip() and items:
            items[-1] += ' ' + line.strip()
    return items


def relation_item_states(item, label, basis, explained=False):
    """Check that a visible list item names the relation and its basis, outside link labels."""
    rest = LINK.sub(' ', item).lower()
    if label not in rest or (basis and f'({basis})' not in rest):
        return False
    if explained:
        _, colon, explanation = rest.partition(':')
        return bool(colon) and words(explanation) >= 5
    return True


def without_fenced_code(text):
    """Mask fenced examples while preserving offsets into the source text."""
    return re.sub(r'^```[^\n]*\n.*?(?:^```[^\n]*(?:\n|$)|\Z)',
                  lambda m: re.sub(r'[^\n]', ' ', m[0]), text, flags=re.M | re.S)


def anchor_counts(text):
    return Counter(heading[2] for heading in markdown_headings(text))


def anchors(text):
    return set(anchor_counts(text))


def run(report=False, min_proposals_per_concept=1):
    errors = []
    files = {p.resolve(): p.read_text(encoding='utf-8') for p in ROOT.rglob('*.md') if '.git' not in p.parts}
    records, by_id = {}, {}

    def error(p, msg):
        errors.append(f'{p.relative_to(ROOT)}: {msg}')

    for p, text in files.items():
        expected = expected_type(p)
        try:
            meta = metadata(text)
        except ValueError as exc:
            error(p, str(exc))
            continue
        if meta is None:
            if expected:
                error(p, f'Missing front matter for {expected} record')
            continue
        records[p] = meta
        for key in ('id', 'type', 'status'):
            if not isinstance(meta.get(key), str) or not meta[key]:
                error(p, f'Missing or invalid {key}')
        kind = meta.get('type')
        if not isinstance(kind, str) or kind not in TYPES:
            error(p, 'Unknown record type')
        if expected and kind != expected:
            error(p, f'Folder requires type {expected}')
        ident = meta.get('id')
        if not isinstance(ident, str) or not ident:
            continue
        if ident in by_id:
            error(p, f'Duplicate ID {ident}')
        else:
            by_id[ident] = p

    def target(p, ref):
        parsed = urlsplit(ref)
        if parsed.scheme or parsed.netloc:
            return None
        q = (p.parent / unquote(parsed.path)).resolve() if parsed.path else p
        if not q.is_relative_to(ROOT):
            error(p, f'Link escapes repository: {ref}')
            return None
        if not q.is_file():
            error(p, f'Missing link target: {ref}')
            return None
        if parsed.fragment and (q not in files or unquote(parsed.fragment) not in anchors(files[q])):
            error(p, f'Missing anchor: {ref}')
        return q

    link_count = 0
    for p, text in files.items():
        if re.search(r'</?[A-Za-z][^>]*>', without_fenced_code(text)):
            error(p, 'Raw HTML is not allowed in Markdown; use ordinary headings and links')
        for anchor, count in anchor_counts(text).items():
            if count > 1:
                error(p, f'Duplicate anchor: {anchor}')
        for ref in LINK.findall(text):
            if not urlsplit(ref).scheme:
                link_count += 1
            target(p, ref)

    def require_id(p, meta, key, expected):
        ident = meta.get(key)
        q = by_id.get(ident) if isinstance(ident, str) else None
        if q is None or records[q].get('type') != expected:
            error(p, f'{key} must reference an existing {expected} ID')
            return None
        return q

    def linked_targets(p, text):
        return {(q, unquote(urlsplit(ref).fragment))
                for ref in LINK.findall(without_fenced_code(text)) if (q := target(p, ref)) is not None}

    bodies = {p: text.split('\n---\n', 1)[1] if text.startswith('---\n') and '\n---\n' in text else text
              for p, text in files.items()}
    visible_links = {p: LINK.findall(without_fenced_code(body)) for p, body in bodies.items()}
    visible_targets = {p: linked_targets(p, body) for p, body in bodies.items()}
    mapped_senses = {}
    proposal_relations = {}
    for p, meta in records.items():
        mapped_senses[p] = set()
        proposal_relations[p] = {}
        relations = meta.get('relations', [])
        if not isinstance(relations, list):
            error(p, 'Relations must be a list')
            continue
        for relation in relations:
            if (not isinstance(relation, dict)
                    or any(not isinstance(relation.get(k), str) or not relation[k]
                           for k in ('type', 'target', 'status'))):
                error(p, 'Invalid relation: type, target, and status must be nonempty strings')
                continue
            if relation['type'] not in RELATIONS:
                error(p, 'Unknown relation type')
                continue
            if meta.get('type') != 'proposal':
                error(p, 'Relations must originate from a proposal')
            q = target(p, relation['target'])
            if relation['target'] not in visible_links[p]:
                error(p, 'Machine-readable relation lacks visible link')
            fragment = unquote(urlsplit(relation['target']).fragment)
            if relation['type'] in PROPOSAL_RELATIONS:
                if relation.get('basis') not in BASES:
                    error(p, 'Relation between proposals needs basis "documented" or "editorial"')
                if fragment or q is None or records.get(q, {}).get('type') != 'proposal':
                    error(p, f'{relation["type"]} must target a whole proposal: {relation["target"]}')
                    continue
                if q == p:
                    error(p, 'A proposal cannot relate to itself')
                    continue
                if q in proposal_relations[p]:
                    error(p, f'More than one relation to the same proposal: {q.relative_to(ROOT)}')
                    continue
                proposal_relations[p][q] = (relation['type'], relation.get('basis'))
                continue
            if 'basis' in relation:
                error(p, 'Only relations between proposals have a basis')
            senses = records.get(q, {}).get('senses', {})
            if (records.get(q, {}).get('type') != 'concept' or not isinstance(senses, dict)
                    or fragment not in senses.values()):
                error(p, 'Sense mapping has no declared target')
                continue
            mapped_senses[p].add((q, fragment))
            content = heading_sections(files[q]).get(fragment, ('', ''))[1]
            if not any(back == p for back, _ in linked_targets(q, content)):
                error(p, 'Concept sense lacks a backlink to proposal')

    incoming = {p: {} for p in records}
    for p, related in proposal_relations.items():
        for q, value in related.items():
            incoming[q][p] = value

    assignments = {}
    for p, meta in records.items():
        kind = meta.get('type')
        keys = ('contributor', 'source') if kind == 'proposal' else ('contributor',) if kind == 'source' else ()
        for key in keys:
            q = require_id(p, meta, key, 'person' if key == 'contributor' else 'source')
            if q is not None:
                assignments[p, key] = q

    def require_visible_attribution(p, key, content, label):
        q = assignments.get((p, key))
        if q is not None and not any(link == q for link, _ in linked_targets(p, content)):
            error(p, f'{label} must link to declared {key}: {q.relative_to(ROOT)}')

    def check_list(p, title, expected):
        actual = {q for q, _ in linked_targets(p, section(bodies[p], title)) if q in records}
        for q in sorted(expected - actual):
            error(p, f'{title} list is missing assigned record: {q.relative_to(ROOT)}')
        for q in sorted(actual - expected):
            error(p, f'{title} list contains unassigned record: {q.relative_to(ROOT)}')

    counts = Counter()
    short_counts, with_context_counts = [], []
    sense_count = 0
    for p, meta in records.items():
        kind = meta.get('type')
        if isinstance(kind, str):
            counts[kind] += 1
        if kind == 'proposal':
            if meta.get('attribution') != 'editorial-reconstruction':
                error(p, 'Proposal attribution must be explicit')
            short = section(files[p], 'Short version')
            context = section(files[p], 'Context and limits')
            if not short or not context:
                error(p, 'Missing Short version or Context and limits')
            short_counts.append(words(short))
            with_context_counts.append(words(short) + words(context))
            if not mapped_senses[p]:
                error(p, 'Proposal has no concept mappings')
            attribution = section(bodies[p], 'Source and attribution')
            for key in ('contributor', 'source'):
                require_visible_attribution(p, key, attribution, 'Source and attribution')
            sense_links = linked_targets(p, section(bodies[p], 'Concept senses'))
            for q, fragment in sorted(mapped_senses[p] - sense_links):
                error(p, f'Concept senses section is missing mapped sense: {q.relative_to(ROOT)}#{fragment}')
            for q, fragment in sense_links:
                if records.get(q, {}).get('type') == 'concept' and (q, fragment) not in mapped_senses[p]:
                    error(p, f'Concept senses link lacks a uses-sense relation: {q.relative_to(ROOT)}#{fragment}')
            items = [(item, {q for q, _ in linked_targets(p, item)})
                     for item in list_items(section(bodies[p], RELATION_SECTION))]
            for direction, related in (('outgoing', proposal_relations[p]), ('incoming', incoming[p])):
                for q, (kind_, basis) in sorted(related.items()):
                    label, name = PROPOSAL_RELATIONS[kind_], q.relative_to(ROOT)
                    candidates = [item for item, linked in items if q in linked]
                    if not candidates:
                        error(p, f'{RELATION_SECTION} section is missing '
                                 f'{"related proposal" if direction == "outgoing" else "reciprocal link"}: {name}')
                    elif direction == 'outgoing' and not any(
                            relation_item_states(item, label, basis, explained=True) for item in candidates):
                        error(p, f'{RELATION_SECTION} item for {name} must say “{label}” and “({basis})”, '
                                 'then explain the relation after a colon')
                    elif direction == 'incoming' and not any(
                            relation_item_states(item, label, basis) for item in candidates):
                        error(p, f'{RELATION_SECTION} reciprocal item for {name} must say “{label}” and “({basis})”')
            expected = set(proposal_relations[p]) | set(incoming[p])
            for q in sorted({q for _, linked in items for q in linked}):
                if records.get(q, {}).get('type') == 'proposal' and q not in expected:
                    error(p, f'{RELATION_SECTION} links a proposal without a relation: {q.relative_to(ROOT)}')
        elif kind == 'concept':
            senses = meta.get('senses')
            if (not isinstance(senses, dict) or not senses
                    or any(not isinstance(s, str) or not s or not isinstance(a, str) or not a for s, a in senses.items())):
                error(p, 'Senses must map stable IDs to Markdown heading fragments')
                continue
            if len(senses.values()) != len(set(senses.values())):
                error(p, 'Different senses must link to distinct headings')
            sense_count += len(senses)
            declared_sections = heading_sections(files[p])
            if set(declared_sections) != set(senses.values()):
                error(p, 'Sense mappings and Markdown headings differ')
            for sense, anchor in senses.items():
                heading, content = declared_sections.get(anchor, ('', ''))
                if not heading or heading.startswith('sense-'):
                    error(p, f'Missing readable sense heading for {anchor}')
                proposals = {q for q, _ in linked_targets(p, content) if records.get(q, {}).get('type') == 'proposal'}
                if not proposals:
                    error(p, f'Sense {sense} has no proposal link')
                for q in proposals:
                    if (p, anchor) not in mapped_senses[q]:
                        error(p, f'Sense {sense} proposal link lacks a reciprocal uses-sense relation: {q.relative_to(ROOT)}')
                    if (p, anchor) not in visible_targets[q]:
                        error(p, f'Sense {sense} proposal lacks a visible link to this sense: {q.relative_to(ROOT)}')
        elif kind == 'source':
            url = meta.get('url')
            if not isinstance(url, str) or urlsplit(url).scheme != 'https':
                error(p, 'Source needs an HTTPS URL')
            require_visible_attribution(p, 'contributor', bodies[p], 'Source')
            check_list(p, 'Selected passages', {q for (q, key), source in assignments.items() if key == 'source' and source == p})
        elif kind == 'person':
            for title, expected_kind in (('Proposals', 'proposal'), ('Sources', 'source')):
                assigned = {q for (q, key), contributor in assignments.items()
                            if key == 'contributor' and contributor == p and records[q].get('type') == expected_kind}
                check_list(p, title, assigned)

    concept_proposals = {p: set() for p, meta in records.items() if meta.get('type') == 'concept'}
    for proposal, mappings in mapped_senses.items():
        if records[proposal].get('type') == 'proposal':
            for concept, _ in mappings:
                if concept in concept_proposals:
                    concept_proposals[concept].add(proposal)
    for concept, proposals in concept_proposals.items():
        if len(proposals) < min_proposals_per_concept:
            error(concept, f'Needs at least {min_proposals_per_concept} distinct proposals; found {len(proposals)}')

    if errors:
        print('\n'.join(errors))
        return 1

    def stats(values):
        return {'min': min(values), 'median': statistics.median(values), 'max': max(values)}
    coverage = list(map(len, concept_proposals.values()))
    sense_users = {}
    for proposal, mappings in mapped_senses.items():
        for mapping in mappings:
            sense_users.setdefault(mapping, set()).add(records[proposal].get('contributor'))
    shared_senses = sum(len(users) > 1 for users in sense_users.values())
    relation_counts = Counter(value for related in proposal_relations.values() for value in related.values())
    relation_total = sum(relation_counts.values())
    between = sum(records[p].get('contributor') != records[q].get('contributor')
                  for p, related in proposal_relations.items() for q in related)
    summary = {'records': dict(sorted(counts.items())), 'senses': sense_count, 'local_links': link_count,
               'proposals_per_concept': {**stats(coverage),
                   'at_least_two': sum(n >= 2 for n in coverage),
                   'at_least_three': sum(n >= 3 for n in coverage)},
               'senses_used_by_several_contributors': shared_senses,
               'proposal_relations': {'total': relation_total,
                   'by_type': {kind: sum(n for (k, _), n in relation_counts.items() if k == kind)
                               for kind in PROPOSAL_RELATIONS},
                   **{basis: sum(n for (_, b), n in relation_counts.items() if b == basis) for basis in BASES},
                   'between_contributors': between},
               'short_version_words': stats(short_counts), 'with_context_words': stats(with_context_counts)}
    if report:
        out = '# Structural check\n\nStatus: passed. Generated by `python3 tools/check_network.py --report`.\n\n'
        out += 'Checks cover record-folder requirements, metadata and IDs, local links and anchors, reciprocal sense mappings, reciprocal relations between proposals, visible citations, and contributor/source lists. External URLs are not checked by this script.\n\n'
        out += '| Record type | Count |\n| --- | ---: |\n'
        for kind, count in sorted(counts.items()):
            out += f'| {kind} | {count} |\n'
        out += f'\nDeclared senses: {sense_count}.\n\n'
        out += '| Text counted | Minimum words | Median words | Maximum words |\n| --- | ---: | ---: | ---: |\n'
        for title, values in [('Short version', short_counts), ('Short version with context and limits', with_context_counts)]:
            out += f'| {title} | {min(values)} | {statistics.median(values):g} | {max(values)} |\n'
        out += '\nCounts cover only the named sections, excluding metadata, source excerpts, reasoning, concept pages, and other linked context. They do not measure reader effort or show that meaning has been preserved.\n\n'
        out += '## Concept coverage\n\n'
        out += 'Each proposal is counted once per concept, even when it uses several senses. Contributor counts use the declared contributor of each proposal. These counts measure coverage, not the quality or independence of perspectives.\n\n'
        out += '| Concept | Distinct proposals | Contributors |\n| --- | ---: | ---: |\n'
        for concept, proposals in sorted(concept_proposals.items(), key=lambda item: item[0].name):
            title = re.search(r'^# (.+)$', bodies[concept], re.M)
            label = visible_text(title[1]) if title else concept.stem
            contributors = {records[p].get('contributor') for p in proposals}
            out += f'| {label} | {len(proposals)} | {len(contributors)} |\n'
        out += f'\nSenses used by proposals from more than one contributor: {shared_senses} of {sense_count}.\n\n'
        out += '## Relations between proposals\n\n'
        out += 'Each relation states what one proposal’s passage does to another proposal’s claim. A documented relation rests on a passage that itself addresses the other author or position; an editorial relation is a comparison made by the editors. These counts do not show that either interpretation is correct.\n\n'
        out += '| Relation | Documented | Editorial |\n| --- | ---: | ---: |\n'
        for kind in PROPOSAL_RELATIONS:
            out += f'| {kind} | {relation_counts[(kind, "documented")]} | {relation_counts[(kind, "editorial")]} |\n'
        out += f'\nRelations between proposals by different contributors: {between} of {relation_total}.\n\n'
        out += 'Structural checks do not assess philosophical accuracy.\n'
        (ROOT / 'STRUCTURAL-CHECK.md').write_text(out, encoding='utf-8')
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', action='store_true')
    parser.add_argument('--min-proposals-per-concept', type=int, default=1,
                        help='require this many distinct proposals for every concept (default: 1)')
    args = parser.parse_args()
    if args.min_proposals_per_concept < 1:
        parser.error('--min-proposals-per-concept must be at least 1')
    sys.exit(run(args.report, args.min_proposals_per_concept))
